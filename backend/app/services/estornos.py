"""Estorno: o banco devolve um pagamento (Pix devolvido, TED estornada). A saída e a entrada de mesmo valor se anulam:
as duas vão para a categoria "Estorno" (fora do resultado) e saem da conciliação e da Central de decisões.

Ex.: dois Pix de R$ 226,18 para o posto e um "Estorno Pix ... Auto Posto" de R$ 226,18: um Pix anula o estorno,
o outro continua sendo o abastecimento.
"""

import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Categoria, ContaFinanceira, GrupoDRE, Transacao

TEXTO_ESTORNO = re.compile(r"ESTORN|DEVOLU|DEVOLVID", re.I)
NOME_CATEGORIA = "Estorno (pagamento devolvido)"


def _so_digitos(t: str | None) -> str:
    return re.sub(r"\D", "", t or "")


def _categoria(db: Session, eid: int) -> Categoria:
    cat = db.scalar(select(Categoria).where(Categoria.entidade_id == eid, Categoria.nome.ilike("estorno%")))
    if not cat:
        cat = Categoria(entidade_id=eid, nome=NOME_CATEGORIA, grupo_dre=GrupoDRE.NAO_OPERACIONAL)
        db.add(cat)
        db.flush()
    return cat


def _texto(t: Transacao) -> str:
    return " ".join(x for x in (t.descricao, t.complemento, t.contraparte_nome) if x)


def _mesmo_favorecido(e: Transacao, s: Transacao) -> bool:
    """Mesmo CNPJ/CPF (no campo ou escrito na descrição do estorno), mesma contraparte ou nome em comum."""
    from app.services.categorizacao import palavras

    doc_s = _so_digitos(s.contraparte_documento)
    if doc_s and len(doc_s) in (11, 14) and (doc_s == _so_digitos(e.contraparte_documento) or doc_s in _so_digitos(_texto(e))):
        return True
    if e.contraparte_id and e.contraparte_id == s.contraparte_id:
        return True
    genericas = {"estorno", "pix", "emitido", "enviado", "devolvido", "devolucao", "ted", "transferencia", "outra"}
    return bool((palavras(e.contraparte_nome or "") - genericas) & (palavras(_texto(s)) - genericas))


def parear(db: Session, eid: int, dias: int = 180) -> int:
    """Acha cada entrada de estorno e a saída que ela devolve. Devolve quantos pares fechou."""
    from datetime import date

    trs = db.scalars(select(Transacao).join(ContaFinanceira).where(
        ContaFinanceira.entidade_id == eid, Transacao.data >= date.today() - timedelta(days=dias),
        Transacao.conciliada.is_(False))).all()
    entradas = [t for t in trs if t.valor > 0 and not t.categoria_id and TEXTO_ESTORNO.search(_texto(t))]
    if not entradas:
        return 0
    saidas = [t for t in trs if t.valor < 0]
    usados: set[int] = set()
    cat = None
    feitos = 0
    for e in sorted(entradas, key=lambda t: t.data):
        cands = [s for s in saidas if s.id not in usados and s.conta_id == e.conta_id and -s.valor == e.valor
                 and timedelta(0) <= e.data - s.data <= timedelta(days=15) and _mesmo_favorecido(e, s)]
        if not cands:
            continue
        s = min(cands, key=lambda s: (s.categoria_id is not None, e.data - s.data))  # a mais recente, sem categoria
        cat = cat or _categoria(db, eid)
        for t in (e, s):
            t.categoria_id, t.categoria_origem, t.conciliada = cat.id, "estorno", True
        usados.add(s.id)
        feitos += 1
    if feitos:
        db.flush()
    return feitos
