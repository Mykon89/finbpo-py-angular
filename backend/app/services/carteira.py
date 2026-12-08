"""Previsão de recebimentos: cada proposta do FECHAMENTO x as comissões que já chegaram nos extratos.

Para cada proposta calcula o recebido até hoje, o que falta, a situação do pagamento e a vigência.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Comissao, ExtratoComissao, PropostaFechamento
from app.services.comissoes import _cat_ok, _nome_chave, cat_ramo, nomes_batem
from app.services.fechamento import norm_seguradora

Z = Decimal("0")
QUITADO = Decimal("0.98")  # tolera arredondamento / diferença de imposto
ATRASO_DIAS = 60  # sem nenhuma comissão depois de 60 dias do início da vigência
RECORRENTES = {"SAUDE", "ODONTO", "VIDA"}
_FORA = {"DEBITO", "AJUSTE", "BONIFICACAO", "BONUS", "SALDO"}


@dataclass
class Lancamento:
    id: int
    data: date
    extrato: str | None
    apolice: str | None
    parcela: str | None
    bruta: Decimal
    liquida: Decimal


@dataclass
class ItemCarteira:
    id: int
    ano: int
    mes: int
    aba: str
    data_email: date | None
    vigencia_inicio: date | None
    vigencia_fim: date | None
    tipo: str | None
    seguradora: str
    ramo: str | None
    descricao: str | None
    cliente: str
    produtor: str | None
    origem: str | None
    parceiro: str | None
    premio: Decimal | None
    comissao_pct: Decimal | None
    com_bruta: Decimal | None
    com_corretora: Decimal | None
    emissao: str | None
    recebido: Decimal = Z  # na mesma base da Com. Corretora
    recebido_bruto: Decimal = Z  # soma da comissão bruta dos extratos
    falta: Decimal = Z
    pct: Decimal | None = None  # recebido / previsto
    primeiro_pagto: date | None = None
    ultimo_pagto: date | None = None
    parcela: str | None = None  # última parcela recebida (ex.: 3/10)
    situacao: str = "AGUARDANDO"  # QUITADO / PARCIAL / AGUARDANDO / ATRASADO / ESTORNADO / CANCELADO / RECORRENTE
    dias_sem_pagar: int | None = None
    dias_vencer: int | None = None
    renovada: bool = False
    planilha_pago: str | None = None
    planilha_primeiro_pagto: date | None = None
    planilha_recebido: Decimal | None = None
    divergente: bool = False
    lancamentos: list[Lancamento] = field(default_factory=list)


@dataclass
class Carteira:
    itens: list[ItemCarteira]
    vencimentos: list[ItemCarteira]


def _inicio(p: PropostaFechamento) -> date:
    return p.vigencia_inicio or p.data_email or date(p.ano, p.mes, 1)


def _digitos(t: str | None) -> str:
    return re.sub(r"\D", "", t or "")


def _apolice_bate(a: str, b: str) -> bool:
    return len(a) >= 5 and len(b) >= 5 and (a.endswith(b) or b.endswith(a))


_MARGEM = timedelta(days=45)


def _preparar(p: PropostaFechamento) -> None:
    p._nome, p._cat, p._ini = _nome_chave(p.cliente), cat_ramo(p.ramo), _inicio(p)
    p._fim = (p.vigencia_fim or p._ini + timedelta(days=380)) + _MARGEM
    p._dig = _digitos(p.descricao)


def _distribuir(propostas: list[PropostaFechamento], comissoes: list[Comissao]) -> dict[int, list[Comissao]]:
    """Cada comissão vai para uma única proposta: mesma seguradora, cliente e ramo, dentro da vigência
    (a de início mais recente que já começou; apólice/placa igual desempata)."""
    # índice por seguradora + primeiro nome: nomes_batem só aceita nomes com o mesmo primeiro nome
    por_seg: dict[tuple[str, str], list[PropostaFechamento]] = defaultdict(list)
    for p in propostas:
        _preparar(p)
        if p._nome:
            por_seg[(p.seguradora, p._nome.split()[0])].append(p)
    saida: dict[int, list[Comissao]] = defaultdict(list)
    seg_norm: dict[str, str] = {}
    for c in comissoes:
        if c.bruta == 0 or (c.ramo or "") in _FORA:
            continue
        nome = _nome_chave(c.cliente)
        if not nome:
            continue
        seg = seg_norm.get(c.seguradora) or seg_norm.setdefault(c.seguradora, norm_seguradora(c.seguradora))
        lista = por_seg.get((seg, nome.split()[0]))
        if not lista:
            continue
        cat, dig, d = cat_ramo(c.ramo), _digitos(c.apolice), c.data
        cands = [p for p in lista
                 if p._ini - _MARGEM <= d <= p._fim and _cat_ok(cat, p._cat) and nomes_batem(nome, p._nome)]
        if not cands:
            continue
        pelo_doc = [p for p in cands if _apolice_bate(dig, p._dig)]
        cands = pelo_doc or cands
        ja = [p for p in cands if p._ini <= c.data + timedelta(days=45)]
        p = max(ja or cands, key=lambda x: (x._ini, x.linha))
        saida[p.id].append(c)
    return saida


def _situacao(i: ItemCarteira, p: PropostaFechamento, hoje: date) -> str:
    teve_positivo = any(l.bruta > 0 for l in i.lancamentos)
    if "CANCEL" in (p.emissao or "").upper():
        return "CANCELADO"
    if teve_positivo and i.recebido_bruto <= 0:
        return "ESTORNADO"
    if i.recebido_bruto > 0 and cat_ramo(p.ramo) in RECORRENTES:
        return "RECORRENTE"
    if i.pct is not None and i.pct >= QUITADO:
        return "QUITADO"
    if i.recebido_bruto > 0:
        return "PARCIAL"
    return "ATRASADO" if (hoje - p._ini).days > ATRASO_DIAS else "AGUARDANDO"


def montar(db: Session, entidade_id: int, ano: int, mes: int | None = None, hoje: date | None = None) -> Carteira:
    hoje = hoje or date.today()
    propostas = db.scalars(select(PropostaFechamento).where(PropostaFechamento.entidade_id == entidade_id)
                           .order_by(PropostaFechamento.ano, PropostaFechamento.mes, PropostaFechamento.linha)).all()
    if not propostas:
        return Carteira([], [])
    inicio = min(_inicio(p) for p in propostas) - timedelta(days=60)
    # só as colunas usadas (linhas leves; milhares de comissões a cada troca de mês)
    comissoes = db.execute(select(Comissao.id, Comissao.data, Comissao.extrato_id, Comissao.apolice, Comissao.parcela_texto,
                                  Comissao.parcela, Comissao.bruta, Comissao.liquida, Comissao.ramo, Comissao.cliente,
                                  Comissao.seguradora)
                           .where(Comissao.entidade_id == entidade_id, Comissao.data >= inicio, Comissao.bruta != 0)
                           .order_by(Comissao.data, Comissao.id)).all()
    codigos = dict(db.execute(select(ExtratoComissao.id, ExtratoComissao.codigo)
                              .where(ExtratoComissao.entidade_id == entidade_id)).all())
    dist = _distribuir(propostas, comissoes)

    por_nome: dict[str, list[PropostaFechamento]] = defaultdict(list)
    for q in propostas:
        if q._nome:
            por_nome[q._nome.split()[0]].append(q)

    def renovada(p: PropostaFechamento) -> bool:
        """Há outra proposta do mesmo cliente (qualquer seguradora) começando perto do fim desta."""
        return bool(p.vigencia_fim) and bool(p._nome) and any(
            q.id != p.id and q._ini > p._ini and q._ini >= p.vigencia_fim - timedelta(days=60)
            and _cat_ok(q._cat, p._cat) and nomes_batem(q._nome, p._nome) for q in por_nome[p._nome.split()[0]])

    itens, vencimentos = [], []
    for p in propostas:
        no_periodo = p.ano == ano and (not mes or p.mes == mes)
        perto_do_fim = p.vigencia_fim and -30 <= (p.vigencia_fim - hoje).days <= 90 and "CANCEL" not in (p.emissao or "").upper()
        if not no_periodo and not perto_do_fim:
            continue
        com_corr = p.com_corretora if p.com_corretora is not None else (
            p.com_bruta - (p.imposto or Z) if p.com_bruta is not None else None)
        i = ItemCarteira(
            id=p.id, ano=p.ano, mes=p.mes, aba=p.aba, data_email=p.data_email, vigencia_inicio=p.vigencia_inicio,
            vigencia_fim=p.vigencia_fim, tipo=p.tipo, seguradora=p.seguradora, ramo=p.ramo, descricao=p.descricao,
            cliente=p.cliente, produtor=p.produtor, origem=p.origem, parceiro=p.parceiro, premio=p.premio,
            comissao_pct=p.comissao_pct, com_bruta=p.com_bruta, com_corretora=com_corr, emissao=p.emissao,
            planilha_pago=p.pago, planilha_primeiro_pagto=p.primeiro_pagto, planilha_recebido=p.recebido,
        )
        ls = dist.get(p.id, [])
        i.lancamentos = [Lancamento(c.id, c.data, codigos.get(c.extrato_id), c.apolice,
                                    c.parcela_texto or (str(c.parcela) if c.parcela is not None else None), c.bruta, c.liquida)
                         for c in ls]
        i.recebido_bruto = sum((c.bruta for c in ls), Z)
        liquida = sum((c.liquida for c in ls), Z)
        if p.com_bruta and p.com_bruta > 0:
            i.pct = (i.recebido_bruto / p.com_bruta).quantize(Decimal("0.0001"))
            i.recebido = (com_corr * i.recebido_bruto / p.com_bruta).quantize(Decimal("0.01")) if com_corr is not None else liquida
        else:
            i.recebido = liquida
        i.falta = max((com_corr or Z) - i.recebido, Z) if "CANCEL" not in (p.emissao or "").upper() else Z
        positivos = [c for c in ls if c.bruta > 0]
        if positivos:
            i.primeiro_pagto, i.ultimo_pagto = positivos[0].data, positivos[-1].data
            i.parcela = positivos[-1].parcela_texto or (str(positivos[-1].parcela) if positivos[-1].parcela else None)
        i.situacao = _situacao(i, p, hoje)
        if i.situacao == "RECORRENTE":
            i.falta = Z
        if i.situacao in ("AGUARDANDO", "ATRASADO"):
            i.dias_sem_pagar = (hoje - p._ini).days
        if p.vigencia_fim:
            i.dias_vencer = (p.vigencia_fim - hoje).days
        if p.recebido is not None and abs(p.recebido - i.recebido) > Decimal("1"):
            i.divergente = True
        if no_periodo:
            itens.append(i)
        if perto_do_fim:
            i.renovada = renovada(p)
            if not i.renovada:
                vencimentos.append(i)
    vencimentos.sort(key=lambda x: x.dias_vencer)
    return Carteira(itens, vencimentos)
