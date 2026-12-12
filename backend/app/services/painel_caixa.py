"""Painel: o que é caixa da corretora de verdade.

Na data-base (hoje, ou o último dia do mês escolhido):
- saldo em banco (contas correntes/poupança/investimento, sem cartão);
- a receber: extratos de comissão que ainda não caíram no banco e contas a receber em aberto;
- recebido no mês: pelos relatórios de comissão das seguradoras (linhas com data no mês, como na tela Comissões);
- esperado x recebido: a previsão como era no 1º dia do mês contra os relatórios de comissão do mês;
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
    Parceiro,
    RepasseParceiro,
    StatusTitulo,
    TipoConta,
    TipoTitulo,
    Titulo,
    Transacao,
)
from app.services.fechamento_mensal import inicio_extrato
from app.services.planilha import resumo_por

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
    corte_antigo = (ini_banco - FOLGA_EXTRATO) if ini_banco else None
    receber_ext, antigos = [], []
    for e in extratos:
        if _recebido_ate(e, base):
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

    # --- recebido no mês: pelos relatórios de comissão (data do extrato no mês, até a data-base), como na tela Comissões
    por_seg = resumo_por(db, eid, Comissao.seguradora, ini_mes, base + timedelta(days=1))
    rec = {k: sum((g[k] for g in por_seg.values()), Z) for k in ("bruta", "imposto", "liquida")}
    rec_linhas = sum((g["qtd"] for g in por_seg.values()), 0)
    # parte desses relatórios que ainda não caiu no banco (também aparece no a receber)
    ids_a_receber = [e.id for e, _ in receber_ext if e.data >= ini_mes]
    rec_pendente = Decimal(str(db.scalar(select(func.coalesce(func.sum(Comissao.liquida), 0)).where(
        Comissao.extrato_id.in_(ids_a_receber))) or 0)) if ids_a_receber else Z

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

    esperado = esperado_x_recebido(db, eid, ini_mes, base)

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
        },
        "recebido": {
            "bruta": _q(rec["bruta"]),
            "imposto": _q(rec["imposto"]),
            "liquida": _q(rec["liquida"]),
            "linhas": rec_linhas,
            "ainda_a_receber": _q(rec_pendente),
            "por_seguradora": sorted(({"seguradora": k, "bruta": _q(g["bruta"]), "liquida": _q(g["liquida"]),
                                       "linhas": g["qtd"]} for k, g in por_seg.items()),
                                     key=lambda x: -x["bruta"]),
        },
        "esperado": esperado,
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


def esperado_x_recebido(db, eid: int, ini_mes: date, base: date) -> dict:
    """Comissão esperada no mês (a previsão como era no 1º dia dele: parcelas, recorrentes e propostas fechadas)
    contra a recebida pelos relatórios de comissão até a data-base. Valores brutos, como na tela Previsão."""
    from app.services.comissoes import _nome_chave, nomes_batem
    from app.services.fechamento import norm_seguradora
    from app.services.previsao import _chave, prever

    itens = [i for i in prever(db, eid, meses=1, hoje=ini_mes, corte=ini_mes).itens if i.mes == f"{ini_mes:%Y-%m}"]
    linhas = db.scalars(select(Comissao).where(
        Comissao.entidade_id == eid, Comissao.data >= ini_mes, Comissao.data <= base)).all()
    por_seg_linhas: dict[str, list] = defaultdict(list)
    for c in linhas:
        por_seg_linhas[norm_seguradora(c.seguradora)].append(c)
    usadas: set[int] = set()
    veio, falta = [], []
    for i in sorted(itens, key=lambda i: -i.valor):
        seg = norm_seguradora(i.seguradora)
        chave, nome = _chave(i.seguradora, i.apolice, i.cliente), _nome_chave(i.cliente)
        achou = [c for c in por_seg_linhas.get(seg, []) if c.id not in usadas and (
            _chave(c.seguradora, c.apolice, c.cliente) == chave or nomes_batem(nome, _nome_chave(c.cliente)))]
        if achou:
            usadas.update(c.id for c in achou)
            veio.append(i)
        else:
            falta.append(i)

    tab: dict[str, dict] = defaultdict(lambda: {"esperado": Z, "recebido": Z, "falta": Z})
    for i in itens:
        tab[norm_seguradora(i.seguradora)]["esperado"] += Decimal(i.valor)
    for i in falta:
        tab[norm_seguradora(i.seguradora)]["falta"] += Decimal(i.valor)
    for c in linhas:
        tab[norm_seguradora(c.seguradora)]["recebido"] += Decimal(c.bruta)
    esp = sum((Decimal(i.valor) for i in itens), Z)
    rec = sum((Decimal(c.bruta) for c in linhas), Z)
    return {
        "esperado": _q(esp),
        "recebido": _q(rec),
        "diferenca": _q(rec - esp),
        "pct": round(float(rec / esp * 100), 1) if esp > 0 else None,
        "veio_qtd": len(veio),
        "veio_valor": _q(sum((Decimal(i.valor) for i in veio), Z)),
        "falta_qtd": len(falta),
        "falta_valor": _q(sum((Decimal(i.valor) for i in falta), Z)),
        "fora_previsao": _q(sum((Decimal(c.bruta) for c in linhas if c.id not in usadas), Z)),
        "por_tipo": [{"tipo": t, "esperado": _q(sum((Decimal(i.valor) for i in itens if i.tipo == t), Z)),
                      "veio": _q(sum((Decimal(i.valor) for i in veio if i.tipo == t), Z)),
                      "falta": _q(sum((Decimal(i.valor) for i in falta if i.tipo == t), Z))}
                     for t in ("proposta", "parcela", "recorrente") if any(i.tipo == t for i in itens)],
        "por_seguradora": sorted(({"seguradora": k, "esperado": _q(v["esperado"]), "recebido": _q(v["recebido"]),
                                   "falta": _q(v["falta"])} for k, v in tab.items()),
                                 key=lambda x: -max(x["esperado"], x["recebido"])),
        "faltando": [{"seguradora": i.seguradora, "cliente": i.cliente, "tipo": i.tipo, "detalhe": i.detalhe,
                      "valor": _q(i.valor)} for i in falta[:30]],
    }
