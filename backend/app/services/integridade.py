"""Verificação dos dados: confere o que o sistema gravou contra as regras que precisam valer sempre (banco x contas,
contas x baixas, comissões x créditos, parceiros x contas pagas). Só lê: não muda nada.

Cada verificação devolve o que está errado ou precisa de conferência, com o caminho para corrigir na tela.
`resumo()` devolve só contagens e totais (sem nomes, sem descrições) para mandar a quem dá suporte."""

import re
import unicodedata
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Baixa,
    Comissao,
    ContaFinanceira,
    ExtratoComissao,
    Parceiro,
    Pendencia,
    RepasseParceiro,
    StatusTitulo,
    TipoTitulo,
    Titulo,
    Transacao,
)

TOL = Decimal("0.05")
LIMITE = 300  # itens mostrados por verificação (o total é contado inteiro)
CONFERIDO = "verificacao_conferida"  # tipo da RegraAprendida: item que o usuário conferiu e disse que está certo
# verificações de "conferir" cujo item pode ser marcado como certo (erro de dado se corrige; Central se responde lá)
CONFERIVEIS = {"banco_sem_vinculo", "conciliado_sem_vinculo", "banco_duplicado", "baixa_sem_banco", "baixa_antecipada",
               "vencida_aberta", "conta_duplicada", "extrato_sem_credito", "extrato_so_planilha", "extrato_valor",
               "comissao_sem_vinculo", "parceiro_sem_repasse",
               "comissao_sem_repasse", "repasse_pendente_antigo"}
_IDS = ("titulo_id", "transacao_id", "extrato_id", "comissao_id", "repasse_id", "igual_a")
_conferidos: ContextVar[set[str]] = ContextVar("_conferidos", default=set())


def chave(codigo: str, item: dict) -> str | None:
    """Identifica o item pelo que ele liga (conta + lançamento, as duas contas repetidas...): se o vínculo mudar, o item
    é outro e volta a aparecer."""
    partes = [f"{k}={item[k]}" for k in _IDS if item.get(k) is not None]
    return f"{codigo}:" + ";".join(partes) if partes else None


@dataclass
class Verificacao:
    codigo: str
    titulo: str
    gravidade: str  # erro (dado errado) / conferir (provável erro, precisa de olho humano)
    como_corrigir: str
    itens: list[dict] = field(default_factory=list)
    total: int = 0
    valor: Decimal = Decimal("0")
    conferidos: list[dict] = field(default_factory=list)  # marcados como certos pelo usuário (fora da contagem)

    def add(self, item: dict, valor: Decimal | None = None) -> None:
        if self.gravidade == "conferir" and self.codigo in CONFERIVEIS:  # erro não se marca: corrige-se
            item["chave"] = chave(self.codigo, item)
            if item["chave"] and item["chave"] in _conferidos.get():
                if len(self.conferidos) < LIMITE:
                    self.conferidos.append(item)
                return
        self.total += 1
        if valor is not None:
            self.valor += abs(valor)
        if len(self.itens) < LIMITE:
            self.itens.append(item)


def _norm(t: str | None) -> str:
    t = unicodedata.normalize("NFD", (t or "").upper())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", t).split())


def _desc_base(t: str | None) -> str:
    """Descrição sem mês/ano/parcela: "ALUGUEL 11/2026" e "ALUGUEL 12/2026" são a mesma conta."""
    t = re.sub(r"\b(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)[A-Z]*\b", " ", _norm(t))
    return " ".join(re.sub(r"\d+", " ", t).split())


def _tr(t: Transacao) -> dict:
    return {"transacao_id": t.id, "data": t.data.isoformat(), "valor": str(t.valor),
            "descricao": " ".join(x for x in (t.descricao, t.complemento) if x)[:140], "favorecido": t.contraparte_nome}


def _tit(t: Titulo) -> dict:
    return {"titulo_id": t.id, "tipo": t.tipo.value, "descricao": t.descricao, "vencimento": t.vencimento.isoformat(),
            "valor": str(t.valor), "status": t.status.value}


def verificar(db: Session, eid: int, desde: date | None = None, hoje: date | None = None) -> list[Verificacao]:
    hoje = hoje or date.today()
    desde = desde or (hoje.replace(day=1) - timedelta(days=62)).replace(day=1)  # padrão: 3 meses
    vs: list[Verificacao] = []
    from app.models import RegraAprendida

    token = _conferidos.set(set(db.scalars(select(RegraAprendida.chave).where(
        RegraAprendida.entidade_id == eid, RegraAprendida.tipo == CONFERIDO, RegraAprendida.ativa.is_(True)))))
    try:
        return _verificar(db, eid, desde, hoje, vs)
    finally:
        _conferidos.reset(token)


def _verificar(db: Session, eid: int, desde: date, hoje: date, vs: list[Verificacao]) -> list[Verificacao]:

    contas = {c.id: c for c in db.scalars(select(ContaFinanceira).where(ContaFinanceira.entidade_id == eid))}
    trs = db.scalars(select(Transacao).where(Transacao.conta_id.in_(contas), Transacao.data >= desde)
                     .order_by(Transacao.data)).all() if contas else []
    ids_tr = [t.id for t in trs]
    baixas_tr: dict[int, list[Baixa]] = defaultdict(list)
    exts_tr: dict[int, list[ExtratoComissao]] = defaultdict(list)
    for i in range(0, len(ids_tr), 1000):
        lote = ids_tr[i:i + 1000]
        for b in db.scalars(select(Baixa).options(selectinload(Baixa.titulo)).where(Baixa.transacao_id.in_(lote))):
            baixas_tr[b.transacao_id].append(b)
        for e in db.scalars(select(ExtratoComissao).where(ExtratoComissao.transacao_id.in_(lote))):
            exts_tr[e.transacao_id].append(e)
    from app.services import extrato_creditos

    for tid, es in extrato_creditos.extratos_por_transacao(db, ids_tr).items():  # extrato pago em vários créditos
        exts_tr[tid].extend(es)
    partes = extrato_creditos.creditos_do_extrato(db, [e.id for es in exts_tr.values() for e in es])
    valor_tr = {t.id: t.valor for t in trs}
    fora = {i for e_id, tids in partes.items() for i in tids} | {
        e.transacao_id for es in exts_tr.values() for e in es if e.id in partes}
    fora -= set(valor_tr)
    if fora:  # crédito de fora do período que pagou parte do mesmo extrato
        valor_tr.update(db.execute(select(Transacao.id, Transacao.valor).where(Transacao.id.in_(fora))).tuples().all())

    def _parte(e: ExtratoComissao, t: Transacao) -> Decimal:
        """Quanto do extrato cabe a este crédito: o extrato inteiro ou, se ele foi pago em vários créditos, a parte
        proporcional (soma das partes = recebido: cada crédito confere; soma diferente: aparece nos créditos)."""
        rec = e.recebido_valor if e.recebido_valor is not None else e.liquido
        if e.id not in partes:
            return rec
        total = sum((valor_tr[i] for i in [e.transacao_id, *partes[e.id]]), Decimal(0))
        return (rec * t.valor / total).quantize(Decimal("0.01")) if total else rec

    # período coberto pelo extrato do banco: antes do 1º lançamento importado não há como a baixa estar ligada ao banco
    ini, fim = db.execute(select(func.min(Transacao.data), func.max(Transacao.data))
                          .where(Transacao.conta_id.in_(contas))).one() if contas else (None, None)
    ini = ini - timedelta(days=3) if ini else None  # 1º lançamento pode cair depois do 1º dia (fim de semana)

    def _no_extrato(d: date) -> bool:
        return ini is not None and ini <= d <= fim

    periodo = f" Extrato do banco no sistema: {ini + timedelta(days=3):%d/%m/%Y} a {fim:%d/%m/%Y}; fora disso não é " \
              "conferido." if ini else " Nenhum extrato do banco importado: nada a conferir."

    # ---------------------------------------------------------------- banco
    tits = db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
        Titulo.entidade_id == eid, Titulo.status != StatusTitulo.CANCELADO)).all()
    abertas: dict[tuple, list[Titulo]] = defaultdict(list)  # (tipo, saldo) -> contas em aberto: "possível par"
    for t in tits:
        if t.status in (StatusTitulo.ABERTO, StatusTitulo.PARCIAL):
            abertas[(t.tipo, t.saldo)].append(t)

    from app.services import decisoes

    recusados = decisoes.vinculos_recusados(db, eid)  # o usuário já disse que não é par

    def _ignorado(tr: Transacao) -> bool:
        return bool(decisoes.regra(db, eid, "ignorar_lancamento", decisoes._grupo_transacao(tr)[0]))

    def _par(tr: Transacao) -> str | None:
        tipo = TipoTitulo.PAGAR if tr.valor < 0 else TipoTitulo.RECEBER
        c = [t for t in abertas.get((tipo, abs(tr.valor)), [])
             if abs((t.vencimento - tr.data).days) <= 10 and f"{tr.id}:tit:{t.id}" not in recusados]
        return f"{c[0].descricao} (venc. {c[0].vencimento:%d/%m})" if c else None

    pend = Verificacao("banco_sem_vinculo", "Lançamentos do banco sem conta nem extrato ligado", "conferir",
                       "Banco → Conciliação: ligue cada lançamento à conta/extrato certo (ou diga o que é na Central "
                       "de decisões). Transferência entre contas próprias também aparece aqui.")
    sem = Verificacao("conciliado_sem_vinculo", "Lançamentos marcados como conciliados, mas sem nada ligado", "conferir",
                      "Normal só para o que foi marcado como 'não é de conta/extrato'. Os demais: Banco → Lançamentos, "
                      "confira e ligue à conta certa.")
    soma = Verificacao("soma_vinculos", "Valor do lançamento diferente da soma do que ele quitou", "erro",
                       "Banco → Lançamentos → Desvincular e ligar de novo às contas/extratos certos.")
    sinal = Verificacao("sinal_trocado", "Saída do banco ligada a conta a receber (ou entrada ligada a conta a pagar)",
                        "erro", "Banco → Lançamentos → Desvincular.")
    por_valor: dict[Decimal, list[Transacao]] = defaultdict(list)
    for t in trs:
        por_valor[abs(t.valor)].append(t)

    def _no_banco(valor: Decimal, saida: bool, dia: date, antes: int = 10, depois: int = 10) -> str | None:
        """Lançamento do banco de mesmo valor perto da data, e a que ele está ligado hoje: mostra por que a conta/extrato
        ficou sem banco (lançamento ligado a outra conta repetida, data diferente na planilha...)."""
        cs = sorted((t for t in por_valor.get(abs(valor), []) if (t.valor < 0) == saida
                     and -antes <= (t.data - dia).days <= depois), key=lambda t: abs((t.data - dia).days))
        if not cs:
            return None
        t = cs[0]
        lig = [b.titulo.descricao for b in baixas_tr.get(t.id, [])] + [e.codigo for e in exts_tr.get(t.id, [])]
        txt = f"{t.data:%d/%m} {(t.contraparte_nome or t.descricao)[:40]}"
        return f"{txt} — ligado a: {', '.join(lig)[:80]}" if lig else f"{txt} — livre"

    for t in trs:
        bs, es = baixas_tr.get(t.id, []), exts_tr.get(t.id, [])
        if not bs and not es:
            if t.conciliada and (_ignorado(t) or t.categoria_origem == "estorno"):
                continue  # tarifa/transferência mandada ignorar, ou pagamento e estorno que se anulam: certo não ter conta
            (sem if t.conciliada else pend).add({**_tr(t), "possivel_conta": _par(t)}, t.valor)
            continue
        ligado = sum((b.valor for b in bs), Decimal("0")) + sum((_parte(e, t) for e in es), Decimal("0"))
        if abs(ligado - abs(t.valor)) > TOL:
            soma.add({**_tr(t), "ligado": str(ligado), "diferenca": str(abs(t.valor) - ligado)}, abs(t.valor) - ligado)
        for b in bs:
            if (t.valor < 0) != (b.titulo.tipo == TipoTitulo.PAGAR):
                sinal.add({**_tr(t), "conta": b.titulo.descricao, "titulo_id": b.titulo_id}, t.valor)
        if es and t.valor < 0:
            sinal.add({**_tr(t), "conta": ", ".join(e.codigo for e in es)}, t.valor)
    dup = Verificacao("banco_duplicado", "Lançamentos do banco repetidos (mesma conta, dia, valor e descrição)", "conferir",
                      "Extrato importado duas vezes por arquivos diferentes (OFX e PDF, por exemplo). Confira no banco "
                      "se houve mesmo dois lançamentos; se não, apague o repetido.")
    grupos: dict[tuple, list[Transacao]] = defaultdict(list)
    for t in trs:
        if t.categoria_origem != "estorno":  # o Pix estornado não é cópia do que ficou (ex.: 2 Pix ao posto, 1 devolvido)
            grupos[(t.conta_id, t.data, t.valor, _norm(t.descricao))].append(t)
    for g in grupos.values():
        if len(g) > 1:
            for t in g[1:]:
                dup.add({**_tr(t), "igual_a": g[0].id}, t.valor)
    vs += [pend, sem, soma, sinal, dup]

    # ---------------------------------------------------------------- contas a pagar / receber
    status = Verificacao("status_errado", "Situação da conta não bate com as baixas (paga com saldo, aberta já quitada, "
                         "baixas maiores que o valor)", "erro",
                         "Contas a pagar/receber: abra a conta e desfaça a baixa errada (ou baixe o que falta).")
    manual = Verificacao("baixa_sem_banco", "Contas pagas/recebidas desde o início do período sem lançamento do banco",
                         "conferir", "O extrato do banco já está no sistema: a baixa devia estar ligada ao lançamento. "
                         "Desfaça a baixa e concilie pelo banco (ou ligue em Banco → Conciliação)." + periodo)
    antes = Verificacao("baixa_antecipada", "Contas quitadas por lançamento mais de 5 dias antes do vencimento", "conferir",
                        "Contas a pagar → Revisar baixas automáticas → Desfazer, se o lançamento não for desta conta.")
    atras = Verificacao("vencida_aberta", "Contas vencidas no período ainda em aberto", "conferir",
                        "Se foi paga, ligue ao lançamento do banco (Banco → Conciliação); se não, está atrasada mesmo.")
    for t in tits:
        pago = sum((b.valor for b in t.baixas), Decimal("0"))
        saldo = t.valor - (t.desconto or Decimal("0")) - pago
        if (t.status == StatusTitulo.PAGO and saldo > TOL) or (t.status == StatusTitulo.ABERTO and t.baixas) \
                or (t.status == StatusTitulo.ABERTO and saldo <= TOL) or pago - t.valor > TOL:
            status.add({**_tit(t), "baixado": str(pago), "saldo": str(saldo)}, saldo)
        for b in t.baixas:
            if b.data >= desde and not b.transacao_id and _no_extrato(b.data):
                manual.add({**_tit(t), "baixa_em": b.data.isoformat(), "valor_baixa": str(b.valor),
                            "no_banco": _no_banco(b.valor, t.tipo == TipoTitulo.PAGAR, b.data)}, b.valor)
            elif b.transacao_id and (b.data - t.vencimento).days < -5:
                antes.add({**_tit(t), "pago_em": b.data.isoformat(), "dias": (b.data - t.vencimento).days,
                           "transacao_id": b.transacao_id}, b.valor)
        if t.status in (StatusTitulo.ABERTO, StatusTitulo.PARCIAL) and desde <= t.vencimento < hoje:
            atras.add(_tit(t), saldo)
    dupt = Verificacao("conta_duplicada", "Contas repetidas (mesmo tipo, descrição, valor e mês de vencimento)", "conferir",
                       "Contas a pagar/receber: cancele a repetida (lançada à mão e também gerada pela recorrência, "
                       "ou importada duas vezes).")
    gt: dict[tuple, list[Titulo]] = defaultdict(list)
    for t in tits:
        if t.vencimento >= desde - timedelta(days=60):
            gt[(t.tipo, _desc_base(t.descricao), t.valor, t.vencimento.year, t.vencimento.month, t.parcela)].append(t)
    def _linhas_diferentes(a: Titulo, b: Titulo) -> bool:
        """Duas linhas diferentes da planilha (códigos diferentes) com vencimentos diferentes são pagamentos diferentes
        (ex.: retirada do sócio de R$ 200 várias vezes no mês), não conta repetida."""
        return bool(a.codigo_externo and b.codigo_externo and a.codigo_externo != b.codigo_externo
                    and a.vencimento != b.vencimento)

    for g0 in gt.values():
        # repetida = tem outra do grupo que não seja linha diferente da planilha; compara com a mais parecida
        g = [x for x in g0 if any(y is not x and not _linhas_diferentes(x, y) for y in g0)]
        if len(g) > 1 and len({_norm(x.descricao) for x in g}) == 1:
            def _como(x: Titulo) -> str:
                if not x.baixas:
                    return f"{x.status.value}, sem baixa"
                return f"{x.status.value}, " + ("pelo banco" if any(b.transacao_id for b in x.baixas) else "baixa sem banco")

            for t in g[1:]:
                o = next((y for y in g if y is not t and not _linhas_diferentes(t, y)), g[0])
                dupt.add({**_tit(t), "esta": _como(t), "outra": f"venc. {o.vencimento:%d/%m} · {_como(o)}",
                          "igual_a": o.id}, t.valor)
    vs += [status, manual, antes, atras, dupt]

    # ---------------------------------------------------------------- comissões
    exts = db.scalars(select(ExtratoComissao).where(ExtratoComissao.entidade_id == eid, ExtratoComissao.data >= desde)).all()
    ext_sem = Verificacao("extrato_sem_credito", "Extratos de comissão sem crédito do banco ligado", "conferir",
                          "Banco → Conciliação: ligue o crédito da seguradora ao extrato (pode ter vindo somado a outro "
                          "extrato ou com ISS descontado). Se ainda não caiu no banco, aguarde.")
    ext_pl = Verificacao("extrato_so_planilha", "Extratos dados como recebidos só pela planilha, sem o crédito do banco",
                         "conferir", "Banco → Conciliação: ligue o crédito; o extrato do banco desse período já está no sistema."
                         + periodo)
    ext_dif = Verificacao("extrato_valor", "Extrato com líquido diferente do crédito recebido", "conferir",
                          "Normal quando o ISS só aparece no banco (o sistema acerta o ISS). Diferença grande: confira se "
                          "o crédito é mesmo deste extrato.")
    for e in exts:
        if e.liquido <= 0 and (e.recebido_valor or 0) == 0:
            continue
        if e.transacao_id is None:
            if e.recebido_valor is not None and not _no_extrato(e.recebido_em or e.data):
                continue  # recebido antes do 1º extrato do banco importado: não há crédito para ligar
            (ext_pl if e.recebido_valor is not None else ext_sem).add(
                {"extrato_id": e.id, "codigo": e.codigo, "seguradora": e.seguradora, "data": e.data.isoformat(),
                 "liquido": str(e.liquido), "recebido": str(e.recebido_valor) if e.recebido_valor is not None else None,
                 "recebido_em": e.recebido_em.isoformat() if e.recebido_em else None,
                 "no_banco": _no_banco(e.recebido_valor or e.liquido, False, e.recebido_em or e.data, 5, 25)}, e.liquido)
        elif e.recebido_valor is not None and abs(e.recebido_valor - e.liquido) > max(TOL, e.bruto * Decimal("0.02")):
            ext_dif.add({"extrato_id": e.id, "codigo": e.codigo, "liquido": str(e.liquido),
                         "recebido": str(e.recebido_valor)}, e.recebido_valor - e.liquido)
    com = db.scalars(select(Comissao).where(Comissao.entidade_id == eid, Comissao.data >= desde)).all()
    sv = Verificacao("comissao_sem_vinculo", "Comissões sem vínculo (produtora/parceiro/corretora) ou sem ramo", "conferir",
                     "Central de decisões: responda as perguntas de vínculo e ramo.")
    for c in com:
        if not c.origem or c.ramo in (None, "?"):
            sv.add({"comissao_id": c.id, "data": c.data.isoformat(), "seguradora": c.seguradora, "cliente": c.cliente,
                    "bruta": str(c.bruta), "falta": "vínculo" if not c.origem else "ramo"}, c.bruta)
    vs += [ext_sem, ext_pl, ext_dif, sv]

    # ---------------------------------------------------------------- parceiros
    rep = Verificacao("repasse_conta", "Repasses de parceiro dados como pagos por uma conta que não está paga", "erro",
                      "Comissões dos parceiros → Atualizar da base (o vínculo é refeito).")
    por_id = {t.id: t for t in tits}
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid,
                                                      RepasseParceiro.titulo_id.is_not(None))):
        t = por_id.get(r.titulo_id)
        if not t or t.status not in (StatusTitulo.PAGO, StatusTitulo.PARCIAL):
            rep.add({"repasse_id": r.id, "cliente": r.cliente, "valor": str(r.valor), "titulo_id": r.titulo_id}, r.valor)
    sobras = Verificacao("parceiro_sem_repasse", "Contas pagas a parceiros sem repasse correspondente", "conferir",
                         "Comissões dos parceiros → Pagamentos sem repasse: confira se falta comissão na base, se foi "
                         "adiantamento ou se a conta é de outro parceiro.")
    sem_cad = Verificacao("parceiro_sem_cadastro", "Parceiros escritos na base de comissões sem cadastro", "conferir",
                          "Comissões dos parceiros → Importar planilha PARCEIROS, ou Cadastrar / \"É o mesmo que...\" no "
                          "quadro \"Parceiros na base sem cadastro\". Sem cadastro, a comissão não gera repasse.")
    falta = Verificacao("comissao_sem_repasse", "Comissões de parceiro cadastrado sem repasse", "conferir",
                        "Comissões dos parceiros → Atualizar da base (gera o repasse pela regra do parceiro).")
    dup_r = Verificacao("repasse_repetido", "Mais de um repasse para a mesma comissão", "erro",
                        "Comissões dos parceiros → extrato do parceiro: apague o repasse repetido.")
    antigo = Verificacao("repasse_pendente_antigo", "Repasses a parceiros pendentes há mais de 45 dias", "conferir",
                         "Comissões dos parceiros: pague, marque como pago (se já foi) ou ajuste o repasse.")
    por_com: dict[int, list[RepasseParceiro]] = defaultdict(list)
    nomes_p = {p.id: p.nome for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid))}
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid)):
        if r.comissao_id:
            por_com[r.comissao_id].append(r)
        if r.situacao == "pendente" and r.valor > 0 and r.data >= desde - timedelta(days=365) and (hoje - r.data).days > 45:
            antigo.add({"repasse_id": r.id, "parceiro": nomes_p.get(r.parceiro_id), "data": r.data.isoformat(),
                        "cliente": r.cliente, "valor": str(r.valor), "dias": (hoje - r.data).days}, r.valor)
    for cid, lst in por_com.items():
        if len(lst) > 1:
            dup_r.add({"comissao_id": cid, "parceiro": nomes_p.get(lst[0].parceiro_id), "cliente": lst[0].cliente,
                       "data": lst[0].data.isoformat(), "valor": str(lst[0].valor)}, sum(r.valor for r in lst[1:]))
    try:
        from app.services import parceiros

        # a sincronização grava; aqui só se quer saber o que ela faria (desfeito no fim)
        sp = db.begin_nested()
        try:
            antes = set(db.scalars(select(RepasseParceiro.id).where(RepasseParceiro.entidade_id == eid)))
            sinc = parceiros.sincronizar(db, eid, hoje)
            res = sinc["pagamentos"]["sobras"]
            for s in sinc["sem_cadastro"]:
                sem_cad.add({"parceiro": s["texto"], "linhas": s["linhas"], "bruta": str(s["bruta"])},
                            Decimal(str(s["bruta"])))
            for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid,
                                                              RepasseParceiro.origem == "sistema")):
                if r.id not in antes and r.data >= desde:
                    falta.add({"comissao_id": r.comissao_id, "parceiro": nomes_p.get(r.parceiro_id),
                               "data": r.data.isoformat(), "cliente": r.cliente, "bruta": str(r.bruta),
                               "valor": str(r.valor)}, r.valor)
        finally:
            sp.rollback()
        for s in res:
            d = s["data"]
            if d >= desde - timedelta(days=60):
                sobras.add({"titulo_id": s["titulo_id"], "parceiro": s["parceiro"], "descricao": s["descricao"],
                            "data": d.isoformat(), "pago": s["pago"], "sem_repasse": s["sem_repasse"]},
                           Decimal(str(s["sem_repasse"])))
    except Exception as e:  # noqa: BLE001 - a verificação não pode cair por causa de uma parte; mas avisa
        db.rollback()
        sobras.gravidade = "erro"
        sobras.add({"falha": f"Não foi possível conferir: {type(e).__name__}"})
    vs += [sem_cad, falta, dup_r, rep, sobras, antigo]

    # ---------------------------------------------------------------- Central de decisões
    cen = Verificacao("central_aberta", "Perguntas abertas na Central de decisões", "conferir",
                      "Central de decisões: responda (ou o sistema não consegue fechar sozinho).")
    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == eid, Pendencia.status == "aberta")):
        cen.add({"pendencia_id": p.id, "tipo": p.tipo, "titulo": p.titulo})
    vs.append(cen)
    return vs


def resumo(vs: list[Verificacao]) -> list[dict]:
    """Só contagens e totais: pode ser copiado para o suporte sem expor nomes ou descrições."""
    return [{"codigo": v.codigo, "gravidade": v.gravidade, "total": v.total, "valor": str(v.valor)} for v in vs]
