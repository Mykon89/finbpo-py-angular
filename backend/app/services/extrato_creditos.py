"""Extrato de comissão pago em mais de um crédito do banco (ex.: Bradesco R$ 853,18 = R$ 810,82 + R$ 42,36 no mesmo dia).

O 1º crédito fica em `ExtratoComissao.transacao_id` (como sempre) e os outros em `ExtratoCredito`. Assim cada crédito
aparece ligado ao extrato, a soma confere e "Desvincular" em qualquer um solta o extrato inteiro."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from itertools import combinations

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.models import Baixa, ContaFinanceira, ExtratoComissao, ExtratoCredito, Transacao

TOL = Decimal("0.05")


def ligar(db: Session, e: ExtratoComissao, ts: list[Transacao]) -> None:
    """Dá o extrato como recebido pelos créditos `ts` (um ou vários)."""
    ts = sorted(ts, key=lambda t: (t.data, t.id))
    e.recebido_valor = sum((t.valor for t in ts), Decimal(0))
    e.recebido_em = max(t.data for t in ts)
    e.transacao_id = ts[0].id
    db.flush()
    for t in ts[1:]:
        db.add(ExtratoCredito(extrato_id=e.id, transacao_id=t.id))
    for t in ts:
        t.conciliada = True


def extratos_por_transacao(db: Session, tx_ids: list[int]) -> dict[int, list[ExtratoComissao]]:
    """Créditos a mais (não o 1º) -> extratos que eles ajudaram a pagar."""
    por: dict[int, list[ExtratoComissao]] = defaultdict(list)
    for i in range(0, len(tx_ids), 1000):
        lote = tx_ids[i:i + 1000]
        for r, e in db.execute(select(ExtratoCredito, ExtratoComissao).join(
                ExtratoComissao, ExtratoComissao.id == ExtratoCredito.extrato_id).where(ExtratoCredito.transacao_id.in_(lote))):
            por[r.transacao_id].append(e)
    return por


def creditos_do_extrato(db: Session, ext_ids: list[int]) -> dict[int, list[int]]:
    """Extrato -> créditos a mais (ids), sem o 1º."""
    por: dict[int, list[int]] = defaultdict(list)
    for i in range(0, len(ext_ids), 1000):
        for r in db.scalars(select(ExtratoCredito).where(ExtratoCredito.extrato_id.in_(ext_ids[i:i + 1000]))):
            por[r.extrato_id].append(r.transacao_id)
    return por


def ids_ligados(db: Session) -> set[int]:
    """Créditos ligados a algum extrato (o 1º e os a mais)."""
    return set(db.scalars(select(ExtratoComissao.transacao_id).where(ExtratoComissao.transacao_id.is_not(None)))) | set(
        db.scalars(select(ExtratoCredito.transacao_id)))


def _tem_vinculo(db: Session, tid: int) -> bool:
    return bool(db.scalar(select(
        exists().where(Baixa.transacao_id == tid) | exists().where(ExtratoComissao.transacao_id == tid)
        | exists().where(ExtratoCredito.transacao_id == tid))))


def soltar(db: Session, e: ExtratoComissao) -> list[Transacao]:
    """Tira os créditos a mais do extrato (voltam para a conciliação). O 1º crédito fica por conta de quem chamou."""
    rows = db.scalars(select(ExtratoCredito).where(ExtratoCredito.extrato_id == e.id)).all()
    ts = [t for t in (db.get(Transacao, r.transacao_id) for r in rows) if t]
    for r in rows:
        db.delete(r)
    db.flush()
    for t in ts:
        t.conciliada = _tem_vinculo(db, t.id)
    return ts


def completar_antigos(db: Session, entidade_id: int) -> int:
    """Versões anteriores ligavam o extrato pago em vários créditos só ao 1º e deixavam os outros "conciliados" sem nada
    ligado (a verificação acusava soma diferente). Completa com os créditos soltos do mesmo pagador que fecham a soma."""
    from app.services.decisoes import _pagador

    exts = db.scalars(select(ExtratoComissao).where(
        ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.transacao_id.is_not(None),
        ExtratoComissao.recebido_valor.is_not(None),
        ~exists().where(ExtratoCredito.extrato_id == ExtratoComissao.id))).all()
    feitos = 0
    for e in exts:
        prim = db.get(Transacao, e.transacao_id)
        if prim is None or e.recebido_valor - prim.valor <= TOL:
            continue
        if db.scalar(select(exists().where(ExtratoComissao.transacao_id == prim.id, ExtratoComissao.id != e.id))):
            continue  # crédito que paga vários extratos: não é este caso
        chave = _pagador(prim)[0]
        orfaos = [t for t in db.scalars(select(Transacao).join(ContaFinanceira).where(
            ContaFinanceira.entidade_id == entidade_id, Transacao.valor > 0, Transacao.conciliada.is_(True),
            Transacao.id != prim.id, Transacao.data.between(e.data - timedelta(days=3), e.data + timedelta(days=20))))
            if _pagador(t)[0] == chave and not _tem_vinculo(db, t.id)]
        orfaos.sort(key=lambda t: (abs((t.data - prim.data).days), t.id))
        falta = e.recebido_valor - prim.valor
        comb = next((c for n in (1, 2, 3) for c in combinations(orfaos[:12], n)
                     if abs(sum((t.valor for t in c), Decimal(0)) - falta) <= TOL), None)
        if comb:
            ligar(db, e, [prim, *comb])
            feitos += 1
    if feitos:
        db.flush()
    return feitos
