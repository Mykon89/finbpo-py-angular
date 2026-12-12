"""Painel: o que é caixa da corretora de verdade.

Na data-base (hoje, ou o último dia do mês escolhido):
- saldo em banco (contas correntes/poupança/investimento, sem cartão);
- a receber: extratos de comissão que ainda não caíram no banco e contas a receber em aberto;
- recebido no mês: extratos de comissão recebidos, separando o que tem o crédito do banco ligado;
- parceiros: repasses devidos (em aberto e pagos no mês);
- caixa da corretora = saldo em banco − o que é dos parceiros e ainda não foi repassado − contas a pagar vencidas.

Tudo é reconstruído na data-base (pagamentos e recebimentos depois dela ainda contam como em aberto), para o mês
passado mostrar como estava no fim dele. Só lê: não altera nada.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.models import (
    Baixa,
    Comissao,
    ContaFinanceira,
    ExtratoComissao,
    ExtratoCredito,
    Parceiro,
    RepasseParceiro,
    StatusTitulo,
    TipoConta,
    TipoTitulo,
    Titulo,
    Transacao,
)
from app.services.fechamento_mensal import inicio_extrato

Z = Decimal("0")
C2 = Decimal("0.01")
# extrato um pouco anterior ao 1º dia do extrato bancário ainda pode cair no banco depois (a seguradora paga dias depois)
FOLGA_EXTRATO = timedelta(days=10)


def _q(v) -> Decimal:
    return Decimal(v or 0).quantize(C2)


def _a_receber_do_extrato(e: ExtratoComissao) -> Decimal:
    """O que deve cair no banco: líquido menos os débitos que a seguradora desconta (débitos vêm negativos)."""
    return max(Decimal(e.liquido or 0) + min(Decimal(e.debitos or 0), Z), Z)


def _recebido_ate(e: ExtratoComissao, base: date) -> bool:
    return e.recebido_valor is not None and (e.recebido_em or e.data) <= base


def _saldo_titulo(t: Titulo, base: date) -> Decimal:
    pago = sum((b.valor for b in t.baixas if b.data <= base), Z)
    return Decimal(t.valor) - Decimal(t.desconto or 0) - pago


def calcular(db, eid: int, base: date | None = None) -> dict:
    base = base or date.today()
    ini_mes = base.replace(day=1)
    ini_banco = inicio_extrato(db, eid)

    # --- saldo em banco na data-base
    contas = db.scalars(select(ContaFinanceira).where(
        ContaFinanceira.entidade_id == eid, ContaFinanceira.tipo != TipoConta.CARTAO)).all()
    somas = dict(db.execute(
        select(Transacao.conta_id, func.sum(Transacao.valor))
        .where(Transacao.conta_id.in_([c.id for c in contas]), Transacao.data <= base)
        .group_by(Transacao.conta_id)).all()) if contas else {}
    saldo_banco = sum((Decimal(c.saldo_inicial or 0) + Decimal(str(somas.get(c.id) or 0)) for c in contas), Z)

    # --- extratos de comissão
    extratos = db.scalars(select(ExtratoComissao).where(
        ExtratoComissao.entidade_id == eid, ExtratoComissao.data <= base)).all()
    com_credito_extra = set(db.scalars(select(ExtratoCredito.extrato_id).where(
        ExtratoCredito.extrato_id.in_([e.id for e in extratos])))) if extratos else set()
    corte_antigo = (ini_banco - FOLGA_EXTRATO) if ini_banco else None
    receber_ext, antigos, recebidos = [], [], []
    for e in extratos:
        if _recebido_ate(e, base):
            if (e.recebido_em or e.data) >= ini_mes:
                recebidos.append(e)
            continue
        valor = _a_receber_do_extrato(e)
        if valor <= 0:
            continue
        (antigos if corte_antigo and e.data < corte_antigo else receber_ext).append((e, valor))
    receber_ext.sort(key=lambda x: (x[0].data, x[0].seguradora))

    tit_receber = db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
        Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.RECEBER, Titulo.status != StatusTitulo.CANCELADO,
        Titulo.competencia <= base)).all()
    tit_receber = [(t, s) for t in tit_receber if (s := _saldo_titulo(t, base)) > 0]

    # --- recebido no mês, por seguradora
    por_seg: dict[str, dict] = defaultdict(lambda: {"valor": Z, "extratos": 0, "no_banco": Z})
    for e in recebidos:
        g = por_seg[e.seguradora]
        g["valor"] += Decimal(e.recebido_valor)
        g["extratos"] += 1
        if e.transacao_id or e.id in com_credito_extra:
            g["no_banco"] += Decimal(e.recebido_valor)
    rec_total = sum((g["valor"] for g in por_seg.values()), Z)
    rec_banco = sum((g["no_banco"] for g in por_seg.values()), Z)
    bruto_mes = sum((Decimal(e.bruto or 0) for e in recebidos), Z)

    # --- parceiros: o que era devido na data-base
    parceiros = {p.id: p for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid))}
    reps = db.scalars(select(RepasseParceiro).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.situacao.in_(("pendente", "quitado")),
        RepasseParceiro.data <= base)).all()
    abertos = [r for r in reps if r.situacao == "pendente" or (r.pago_em and r.pago_em > base)]
    pagos_mes = [r for r in reps if r.situacao == "quitado" and r.pago_em and ini_mes <= r.pago_em <= base]
    # repasse de comissão que ainda não caiu no banco: o dinheiro do parceiro também não está no caixa
    ext_de = dict(db.execute(select(Comissao.id, Comissao.extrato_id).where(
        Comissao.id.in_([r.comissao_id for r in abertos if r.comissao_id]))).all()) if abertos else {}
    ext_por_id = {e.id: e for e in extratos}
    nao_recebido = {e.id for e, _ in receber_ext} | {e.id for e, _ in antigos}

    def em_caixa(r: RepasseParceiro) -> bool:
        x = ext_de.get(r.comissao_id) if r.comissao_id else None
        if x is None:
            return True  # consórcio, acordo mensal, avulso: devido sem esperar extrato
        e = ext_por_id.get(x)
        return not (e and e.id in nao_recebido)

    por_parc: dict[int, dict] = defaultdict(lambda: {"em_caixa": Z, "a_receber": Z, "linhas": 0, "desde": None})
    for r in abertos:
        d = por_parc[r.parceiro_id]
        d["em_caixa" if em_caixa(r) else "a_receber"] += Decimal(r.valor)
        d["linhas"] += 1
        d["desde"] = min(d["desde"] or r.data, r.data)
    parc_em_caixa = sum((d["em_caixa"] for d in por_parc.values()), Z)
    parc_a_receber = sum((d["a_receber"] for d in por_parc.values()), Z)

    # --- contas a pagar vencidas na data-base
    vencidas = db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
        Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR, Titulo.status != StatusTitulo.CANCELADO,
        Titulo.vencimento < base)).all()
    vencidas = [(t, s) for t in vencidas if (s := _saldo_titulo(t, base)) > 0]
    # conta a pagar de um parceiro é o mesmo dinheiro dos repasses dele: só entra o que passar dos repasses em aberto
    parc_da_cp = {p.contraparte_id: p.id for p in parceiros.values() if p.contraparte_id}
    contas_parc: dict[int, Decimal] = defaultdict(Decimal)
    vencidas_outras = Z
    for t, s in vencidas:
        pid = parc_da_cp.get(t.contraparte_id)
        if pid:
            contas_parc[pid] += s
        else:
            vencidas_outras += s
    excedente_parc = sum((max(v - por_parc[pid]["em_caixa"], Z) if pid in por_parc else v
                          for pid, v in contas_parc.items()), Z)
    vencidas_total = sum((s for _, s in vencidas), Z)
    vencidas_no_caixa = vencidas_outras + excedente_parc

    caixa_antes = saldo_banco - parc_em_caixa
    caixa = caixa_antes - vencidas_no_caixa

    receber_total = sum((v for _, v in receber_ext), Z) + sum((s for _, s in tit_receber), Z)

    lista_parc = []
    for pid, d in por_parc.items():
        p = parceiros.get(pid)
        lista_parc.append({"parceiro_id": pid, "nome": p.nome if p else str(pid), "ativo": bool(p and p.ativo),
                           "em_caixa": _q(d["em_caixa"]), "a_receber": _q(d["a_receber"]), "linhas": d["linhas"],
                           "desde": d["desde"], "conta_vencida": _q(contas_parc.get(pid, Z))})
    for pid, v in contas_parc.items():  # parceiro só com conta vencida (sem repasse em aberto no sistema)
        if pid not in por_parc:
            p = parceiros[pid]
            lista_parc.append({"parceiro_id": pid, "nome": p.nome, "ativo": p.ativo, "em_caixa": Z, "a_receber": Z,
                               "linhas": 0, "desde": None, "conta_vencida": _q(v)})
    lista_parc.sort(key=lambda x: -(x["em_caixa"] + x["a_receber"] + x["conta_vencida"]))

    # previsão do resto do mês (só no mês atual: em mês passado, o que não veio não é mais previsão)
    previsto_mes = None
    if (base.year, base.month) == (date.today().year, date.today().month):
        from app.services.previsao import prever

        try:
            m = prever(db, eid, meses=1, hoje=base).meses
            previsto_mes = _q(m[0]["total"]) if m else Z
        except Exception:  # previsão é só informativa: não derruba o painel
            previsto_mes = None

    return {
        "data_base": base,
        "inicio_extrato": ini_banco,
        "saldo_banco": _q(saldo_banco),
        "contas_banco": len(contas),
        "a_receber": {
            "total": _q(receber_total),
            "extratos": [{"id": e.id, "codigo": e.codigo, "seguradora": e.seguradora, "data": e.data,
                          "valor": _q(v)} for e, v in receber_ext],
            "titulos": [{"id": t.id, "descricao": t.descricao, "vencimento": t.vencimento, "valor": _q(s)}
                        for t, s in sorted(tit_receber, key=lambda x: x[0].vencimento)],
            "dos_parceiros": _q(parc_a_receber),
            "liquido_corretora": _q(receber_total - parc_a_receber),
            "antigos_qtd": len(antigos),
            "antigos_valor": _q(sum((v for _, v in antigos), Z)),
            "previsto_mes": previsto_mes,
        },
        "recebido": {
            "total": _q(rec_total),
            "bruto": _q(bruto_mes),
            "no_banco": _q(rec_banco),
            "sem_banco": _q(rec_total - rec_banco),
            "extratos": len(recebidos),
            "por_seguradora": sorted(({"seguradora": k, "valor": _q(g["valor"]), "extratos": g["extratos"],
                                       "no_banco": _q(g["no_banco"])} for k, g in por_seg.items()),
                                     key=lambda x: -x["valor"]),
        },
        "parceiros": {
            "em_caixa": _q(parc_em_caixa),
            "a_receber": _q(parc_a_receber),
            "em_aberto": _q(parc_em_caixa + parc_a_receber),
            "pago_mes": _q(sum((Decimal(r.valor) for r in pagos_mes), Z)),
            "pagos_mes_qtd": len(pagos_mes),
            "lista": lista_parc,
        },
        "contas_vencidas": {
            "total": _q(vencidas_total),
            "qtd": len(vencidas),
            "de_parceiros": _q(sum(contas_parc.values(), Z)),
            "no_caixa": _q(vencidas_no_caixa),
        },
        "caixa_antes_vencidas": _q(caixa_antes),
        "caixa": _q(caixa),
    }
