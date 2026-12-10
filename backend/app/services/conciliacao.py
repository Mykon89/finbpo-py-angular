"""Conciliação automática: casa transações do extrato com títulos em aberto.

Critério: mesmo valor (saída = pagar, entrada = receber) e vencimento dentro da
tolerância. Só concilia quando existe exatamente um candidato; empates ficam
para revisão manual.
"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.models import (
    Baixa,
    ContaFinanceira,
    StatusTitulo,
    TipoTitulo,
    Titulo,
    Transacao,
)


@dataclass
class ResultadoConciliacao:
    conciliadas: int
    ambiguas: int
    sem_candidato: int


def atualizar_status(titulo: Titulo) -> None:
    if titulo.status == StatusTitulo.CANCELADO:
        return
    saldo = titulo.saldo
    if saldo <= 0:
        titulo.status = StatusTitulo.PAGO
    elif saldo < titulo.valor:
        titulo.status = StatusTitulo.PARCIAL
    else:
        titulo.status = StatusTitulo.ABERTO


def vincular(db: Session, transacao: Transacao, titulo: Titulo, valor: Decimal | None = None) -> Baixa:
    baixa = Baixa(
        titulo=titulo,
        transacao_id=transacao.id,
        data=transacao.data,
        valor=valor if valor is not None else abs(transacao.valor),
    )
    db.add(baixa)
    titulo.baixas.append(baixa)
    if transacao.categoria_id is None and titulo.categoria_id is not None:
        transacao.categoria_id = titulo.categoria_id
    transacao.conciliada = True
    atualizar_status(titulo)
    return baixa


def candidatos(db: Session, entidade_id: int, transacao: Transacao, tolerancia: int) -> list[Titulo]:
    tipo = TipoTitulo.PAGAR if transacao.valor < 0 else TipoTitulo.RECEBER
    titulos = db.scalars(
        select(Titulo)
        .options(selectinload(Titulo.baixas))
        .where(
            Titulo.entidade_id == entidade_id,
            Titulo.tipo == tipo,
            Titulo.status.in_([StatusTitulo.ABERTO, StatusTitulo.PARCIAL]),
            Titulo.vencimento.between(
                transacao.data - timedelta(days=tolerancia),
                transacao.data + timedelta(days=tolerancia),
            ),
        )
    ).all()
    valor = abs(transacao.valor)
    return [t for t in titulos if t.saldo == valor]


def abertos_para(db: Session, entidade_id: int, transacao: Transacao, dias: int = 45) -> tuple[list[Titulo], list[int]]:
    """Títulos em aberto do mesmo tipo perto da data (para escolher um ou vários) e, se achar, a combinação que
    soma exatamente o valor do lançamento (ex.: Caju = VA + VT de duas pessoas)."""
    from itertools import combinations

    tipo = TipoTitulo.PAGAR if transacao.valor < 0 else TipoTitulo.RECEBER
    titulos = db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
        Titulo.entidade_id == entidade_id, Titulo.tipo == tipo, Titulo.status.in_([StatusTitulo.ABERTO, StatusTitulo.PARCIAL]),
        Titulo.vencimento.between(transacao.data - timedelta(days=dias), transacao.data + timedelta(days=dias)))).all()
    valor = abs(transacao.valor)

    def ordem(t: Titulo):
        return (t.saldo != valor, t.categoria_id != transacao.categoria_id or transacao.categoria_id is None,
                abs((t.vencimento - transacao.data).days))

    titulos.sort(key=ordem)
    sugestao: list[int] = []
    exato = [t for t in titulos if t.saldo == valor]
    if exato:
        sugestao = [exato[0].id]
    else:  # combinação: primeiro dentro da mesma categoria ou do mesmo vencimento, depois entre os 12 mais próximos
        grupos: dict = {}
        for t in titulos:
            grupos.setdefault(("c", t.categoria_id), []).append(t)
            grupos.setdefault(("v", t.vencimento), []).append(t)
        tentativas = sorted(grupos.values(), key=len) + [titulos[:12]]
        for g in tentativas:
            g = g[:12]
            achou = next((c for n in range(2, min(6, len(g)) + 1) for c in combinations(g, n)
                          if abs(sum((x.saldo for x in c), Decimal("0")) - valor) <= Decimal("0.05")), None)
            if achou:
                sugestao = [x.id for x in achou]
                break
    return titulos[:60], sugestao


def casar_ja_baixados(db: Session, entidade_id: int, dias: int = 3) -> int:
    """O que a planilha já deu como pago/recebido, mas sem ligar ao banco: liga o lançamento do extrato à baixa
    (ou ao extrato de comissão) de mesmo valor, até `dias` de diferença; soma de até 4 no mesmo dia também vale."""
    from itertools import combinations

    from app.models import Baixa, ExtratoComissao

    tol = Decimal("0.05")
    pend = db.scalars(select(Transacao).join(ContaFinanceira).where(
        ContaFinanceira.entidade_id == entidade_id, Transacao.conciliada.is_(False)).order_by(Transacao.data)).all()
    if not pend:
        return 0
    baixas = db.scalars(select(Baixa).join(Titulo).where(
        Titulo.entidade_id == entidade_id, Baixa.transacao_id.is_(None))).all()
    exts = db.scalars(select(ExtratoComissao).where(
        ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.recebido_valor.is_not(None),
        ExtratoComissao.transacao_id.is_(None))).all()
    from app.services.decisoes import vinculos_recusados

    recusados = vinculos_recusados(db, entidade_id)
    feitos = 0
    for t in pend:
        alvo = abs(t.valor)
        if t.valor < 0:
            pool = [b for b in baixas if b.titulo.tipo == TipoTitulo.PAGAR and abs((b.data - t.data).days) <= dias]
            val = lambda b: b.valor  # noqa: E731
        else:
            pool = [b for b in baixas if b.titulo.tipo == TipoTitulo.RECEBER and abs((b.data - t.data).days) <= dias]
            pool += [e for e in exts if e.recebido_em and abs((e.recebido_em - t.data).days) <= dias]
            val = lambda x: x.valor if isinstance(x, Baixa) else x.recebido_valor  # noqa: E731
        pool = [x for x in pool if (f"{t.id}:tit:{x.titulo_id}" if isinstance(x, Baixa) else f"{t.id}:ext:{x.id}") not in recusados]
        pool.sort(key=lambda x: abs(((x.data if isinstance(x, Baixa) else x.recebido_em) - t.data).days))
        par = next(([x] for x in pool if abs(val(x) - alvo) <= tol), None)
        if par is None:
            for n in (2, 3, 4):
                par = next((list(c) for c in combinations(pool[:12], n) if abs(sum((val(x) for x in c), Decimal(0)) - alvo) <= tol), None)
                if par:
                    break
        if not par:
            continue
        for x in par:
            if isinstance(x, Baixa):
                x.transacao_id = t.id
                baixas.remove(x)
                if t.categoria_id is None and x.titulo.categoria_id:
                    t.categoria_id = x.titulo.categoria_id
            else:
                x.transacao_id = t.id
                exts.remove(x)
        t.conciliada = True
        feitos += 1
    db.commit()
    return feitos


def planilha_vence_palpite(db: Session, entidade_id: int, dias: int = 3) -> int:
    """Conta paga pela planilha (baixa sem banco) cujo débito do banco a conciliação automática ligou a OUTRA conta do
    mesmo fornecedor e mesmo valor: o mesmo pagamento contava duas vezes. A planilha é o registro de quem pagou: o débito
    passa para a baixa da planilha e a conta do palpite volta a ficar em aberto (aparece como vencida, se for o caso).
    Só mexe em vínculo automático (marca "conciliado (...)"); vínculo feito à mão ou recusado pelo usuário fica."""
    from app.models import Baixa
    from app.services.conciliacao_pagar import _AUTO, desfazer_baixa
    from app.services.decisoes import vinculos_recusados

    tol = Decimal("0.05")
    manuais = db.scalars(select(Baixa).join(Titulo).options(selectinload(Baixa.titulo)).where(
        Titulo.entidade_id == entidade_id, Titulo.tipo == TipoTitulo.PAGAR, Titulo.status != StatusTitulo.CANCELADO,
        Baixa.transacao_id.is_(None))).all()
    if not manuais:
        return 0
    recusados = vinculos_recusados(db, entidade_id)
    feitos = 0
    for x in manuais:
        tit = x.titulo
        if not tit.contraparte_id:
            continue
        ts = db.scalars(select(Transacao).join(ContaFinanceira).where(
            ContaFinanceira.entidade_id == entidade_id, Transacao.valor < 0, Transacao.conciliada.is_(True),
            Transacao.data.between(x.data - timedelta(days=dias), x.data + timedelta(days=dias)))).all()
        ts = sorted((t for t in ts if abs(-t.valor - x.valor) <= tol and f"{t.id}:tit:{tit.id}" not in recusados),
                    key=lambda t: abs((t.data - x.data).days))
        for t in ts:
            bs = db.scalars(select(Baixa).options(selectinload(Baixa.titulo)).where(Baixa.transacao_id == t.id)).all()
            if len(bs) != 1:
                continue
            outra = bs[0].titulo
            if (outra.id == tit.id or outra.contraparte_id != tit.contraparte_id or abs(bs[0].valor - x.valor) > tol
                    or not _AUTO.search(outra.observacao or "")):
                continue
            desfazer_baixa(db, outra, bs[0])
            outra.observacao = ((outra.observacao or "") + f" · baixa automática desfeita: o débito de {t.data:%d/%m/%Y} "
                                f"pagou {tit.descricao} (baixa da planilha)").strip(" ·")[:2000]
            x.transacao_id = t.id
            t.conciliada = True
            feitos += 1
            break
    if feitos:
        db.commit()
    return feitos


def conciliar_entidade(db: Session, entidade_id: int, tolerancia: int | None = None) -> ResultadoConciliacao:
    from app.services import estornos
    from app.services.conciliacao_pagar import _desfazer_antecipados, _limpar_desfeitos

    # antes de ligar o que a planilha já pagou: pagamento estornado pelo banco não paga conta (Pix que voltou no mesmo
    # dia), e os débitos que a versão anterior ligou a contas que só vencem depois ficam soltos (senão o débito solto só
    # acha a baixa da planilha na conciliação seguinte)
    estornos.parear(db, entidade_id)
    _desfazer_antecipados(db, entidade_id)
    _limpar_desfeitos(db, entidade_id)
    db.flush()
    ja = casar_ja_baixados(db, entidade_id)  # planilha já deu baixa: só liga ao banco
    ja += planilha_vence_palpite(db, entidade_id)
    ja += estornos.pagar_refeitos(db, entidade_id)  # Pix devolvido e enviado de novo: o refeito paga a conta reaberta
    tol = settings.conciliacao_tolerancia_dias if tolerancia is None else tolerancia
    pendentes = db.scalars(
        select(Transacao)
        .join(ContaFinanceira)
        .where(ContaFinanceira.entidade_id == entidade_id, Transacao.conciliada.is_(False))
        .order_by(Transacao.data)
    ).all()

    from app.services.decisoes import vinculos_recusados

    recusados = vinculos_recusados(db, entidade_id)
    res = ResultadoConciliacao(0, 0, 0)
    usados: set[int] = set()
    for trn in pendentes:
        if trn.valor < 0:
            continue  # débitos: conciliacao_pagar (6 passadas do script, com aprendizado)
        cands = [t for t in candidatos(db, entidade_id, trn, tol) if t.id not in usados and f"{trn.id}:tit:{t.id}" not in recusados]
        if len(cands) > 1 and trn.contraparte_id:
            # Vários títulos com o mesmo valor: desempata por quem pagou/recebeu
            mesmos = [t for t in cands if t.contraparte_id == trn.contraparte_id]
            if mesmos:
                cands = mesmos
        if len(cands) == 1:
            vincular(db, trn, cands[0])
            usados.add(cands[0].id)
            res.conciliadas += 1
        elif cands:
            res.ambiguas += 1
        else:
            res.sem_candidato += 1
    db.commit()
    from app.services.conciliacao_pagar import conciliar_pagar

    pg = conciliar_pagar(db, entidade_id)
    res.conciliadas += pg["conciliados"] + pg["lancados_automaticamente"]
    res.sem_candidato += pg["sem_conta"]
    from app.services import decisoes

    rc = decisoes.conciliar_receber(db, entidade_id)  # créditos de seguradora x extratos de comissão (corretora)
    res.conciliadas += rc["conciliados"] + ja
    from app.services.revalidar import revalidar

    revalidar(db, entidade_id)  # perguntas que a conciliação acabou de resolver saem da Central
    return res
