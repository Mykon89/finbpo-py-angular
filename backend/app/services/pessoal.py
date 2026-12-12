"""Despesas com pessoal: o 13º salário fica em categoria própria, separado do salário do mês.

Sem isso, o mês em que se paga o 13º parece ter um salto em "Salários" no fechamento (ex.: novembro com o salário
de outubro + a 1ª parcela do 13º). `separar_decimo_terceiro` roda na importação da planilha e na revisão geral da
Central de decisões, e também limpa o que versões anteriores deixaram em "Salários".

Só sai de uma categoria de salário ("Salários", "Salários e encargos") ou de conta sem categoria: INSS, FGTS e IRRF
do 13º continuam nas categorias de imposto, que já são separadas.
"""

import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Baixa, Categoria, GrupoDRE as G, TipoTitulo, Titulo, Transacao

NOME = "13º Salário"
# "13º SAL", "13° salário", "13 SALARIO", "décimo terceiro", "13º 1/2"
_DECIMO = re.compile(r"(?<![\d/.,])13\s*[ºª°o]?\s*sal|decimo\s*terceiro|(?<![\d/.,])13\s*[ºª°](?!\d)", re.I)


def _sem_acento(t: str | None) -> str:
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()


def e_decimo_terceiro(texto: str | None) -> bool:
    t = texto or ""
    return bool(_DECIMO.search(t) or _DECIMO.search(_sem_acento(t)))


def _e_salario(c: Categoria | None) -> bool:
    return bool(c) and c.grupo_dre == G.DESPESAS_PESSOAL and _sem_acento(c.nome).lower().startswith("salario")


def _e_categoria_13(c: Categoria) -> bool:
    n = _sem_acento(c.nome).lower()
    return bool(re.search(r"\b13\s*o?\s*sal|decimo\s*terceiro", n))


def categoria_13(db: Session, eid: int, cats: dict[int, Categoria]) -> Categoria:
    c = next((c for c in cats.values() if _e_categoria_13(c)), None)
    if not c:
        c = Categoria(entidade_id=eid, nome=NOME, grupo_dre=G.DESPESAS_PESSOAL)
        db.add(c)
        db.flush()
        cats[c.id] = c
    return c


def separar_decimo_terceiro(db: Session, eid: int) -> int:
    """Passa para "13º Salário" as contas a pagar de 13º que estão em salário (ou sem categoria) e os lançamentos do
    banco que as pagaram. Devolve quantas contas mudaram."""
    cats = {c.id: c for c in db.scalars(select(Categoria).where(Categoria.entidade_id == eid))}
    alvo = None
    feitos = 0
    for t in db.scalars(select(Titulo).where(Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR)).all():
        if not e_decimo_terceiro(t.descricao):
            continue
        if t.categoria_id is not None and not _e_salario(cats.get(t.categoria_id)):
            continue
        alvo = alvo or categoria_13(db, eid, cats)
        t.categoria_id = alvo.id
        feitos += 1
    if alvo is None:
        alvo = next((c for c in cats.values() if _e_categoria_13(c)), None)
    if alvo is None:
        return feitos
    db.flush()  # a sessão não descarrega sozinha antes das consultas abaixo
    # lançamento do banco que pagou só conta(s) de 13º e ainda está como salário (ou sem categoria);
    # Pix que pagou salário e 13º juntos fica como está
    for tr in db.scalars(select(Transacao).join(Baixa, Baixa.transacao_id == Transacao.id).join(Titulo).where(
            Titulo.entidade_id == eid, Titulo.categoria_id == alvo.id)).unique().all():
        pagas = db.scalars(select(Titulo.categoria_id).join(Baixa).where(Baixa.transacao_id == tr.id)).all()
        if all(c == alvo.id for c in pagas) and (tr.categoria_id is None or _e_salario(cats.get(tr.categoria_id))):
            tr.categoria_id = alvo.id
    db.flush()
    return feitos
