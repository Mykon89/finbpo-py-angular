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


def conciliar_entidade(db: Session, entidade_id: int, tolerancia: int | None = None) -> ResultadoConciliacao:
    tol = settings.conciliacao_tolerancia_dias if tolerancia is None else tolerancia
    pendentes = db.scalars(
        select(Transacao)
        .join(ContaFinanceira)
        .where(ContaFinanceira.entidade_id == entidade_id, Transacao.conciliada.is_(False))
        .order_by(Transacao.data)
    ).all()

    res = ResultadoConciliacao(0, 0, 0)
    usados: set[int] = set()
    for trn in pendentes:
        if trn.valor < 0:
            continue  # débitos: conciliacao_pagar (6 passadas do script, com aprendizado)
        cands = [t for t in candidatos(db, entidade_id, trn, tol) if t.id not in usados]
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
    res.conciliadas += rc["conciliados"]
    return res
