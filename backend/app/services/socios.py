"""Sócios e retiradas (antecipação/distribuição de lucros).

Não há cadastro de "sócio": é sócio o favorecido que já recebeu retirada (antecipação ou distribuição de lucros,
despesas pessoais dos sócios) ou pró-labore. Assim vale para qualquer sócio de qualquer empresa sem configurar nada.

`conferir` (roda na revisão geral da Central de decisões) limpa o que ficou classificado errado:
- retirada sem favorecido (criada por uma regra antiga a partir do Pix) ganha o sócio cujo nome está no texto;
- lançamento do banco cuja categoria diz "retirada de sócio" e a conta que ele pagou diz outra coisa (ou o contrário).
  Se a categoria do lançamento veio de regra/IA, passa a valer a da conta paga; se foi escolhida à mão, pergunta.
"""

import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Baixa, Categoria, ContaFinanceira, Contraparte, GrupoDRE as G, Titulo, Transacao
from app.services import decisoes

_RETIRADA = re.compile(r"antecipa..o de lucro|distribui..o de lucro|retirada|pessoais dos s.cios", re.I)
_PRO_LABORE = re.compile(r"pr.[- ]?labore", re.I)
TIPO = "categoria_socio"


def e_retirada(c: Categoria | None) -> bool:
    """Categoria de retirada de sócio: antecipação/distribuição de lucros, despesas pessoais dos sócios."""
    return bool(c) and c.grupo_dre == G.NAO_OPERACIONAL and bool(_RETIRADA.search(c.nome))


def _norm(t: str | None) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().upper()
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", t).split())


def _cats(db, eid: int) -> dict[int, Categoria]:
    return {c.id: c for c in db.scalars(select(Categoria).where(Categoria.entidade_id == eid))}


def socios(db: Session, eid: int, cats: dict | None = None) -> dict[int, str]:
    """{contraparte_id: nome} dos sócios: quem já recebeu retirada ou pró-labore."""
    cats = cats if cats is not None else _cats(db, eid)
    ids_cat = [c.id for c in cats.values() if e_retirada(c) or _PRO_LABORE.search(c.nome)]
    if not ids_cat:
        return {}
    ids = set(db.scalars(select(Titulo.contraparte_id).where(Titulo.entidade_id == eid, Titulo.categoria_id.in_(ids_cat),
                                                             Titulo.contraparte_id.is_not(None))))
    ids |= set(db.scalars(select(Transacao.contraparte_id).join(ContaFinanceira).where(
        ContaFinanceira.entidade_id == eid, Transacao.categoria_id.in_(ids_cat), Transacao.contraparte_id.is_not(None))))
    return {c.id: c.nome for c in db.scalars(select(Contraparte).where(Contraparte.id.in_(ids)))} if ids else {}


def socio_pelo_texto(texto: str | None, socs: dict[int, str]) -> int | None:
    """O sócio cujos dois primeiros nomes aparecem no texto; só quando é um único (na dúvida, nenhum)."""
    t = f" {_norm(texto)} "
    achados = []
    for i, nome in socs.items():
        partes = _norm(nome).split()
        if len(partes) >= 2 and f" {partes[0]} {partes[1]} " in t:
            achados.append(i)
    return achados[0] if len(achados) == 1 else None


def _texto(t: Transacao) -> str:
    return " ".join(x for x in (t.contraparte_nome, t.descricao, t.complemento) if x)


def conferir(db: Session, eid: int) -> dict:
    """Limpa retiradas sem sócio e lançamentos em que a categoria e a conta paga discordam sobre ser retirada."""
    cats = _cats(db, eid)
    socs = socios(db, eid, cats)
    ret_ids = [c.id for c in cats.values() if e_retirada(c)]
    favorecidos = perguntas = corrigidos = 0

    # 1) retirada sem favorecido: o sócio pelo nome na descrição ou no Pix que a pagou
    if ret_ids and socs:
        for tit in db.scalars(select(Titulo).where(Titulo.entidade_id == eid, Titulo.categoria_id.in_(ret_ids),
                                                   Titulo.contraparte_id.is_(None))).all():
            textos = [tit.descricao] + [_texto(t) for t in db.scalars(
                select(Transacao).join(Baixa, Baixa.transacao_id == Transacao.id).where(Baixa.titulo_id == tit.id))]
            cp = socio_pelo_texto(" ".join(textos), socs)
            if cp:
                tit.contraparte_id = cp
                favorecidos += 1

    # 2) lançamento x conta paga: um diz retirada de sócio e o outro não
    linhas = db.execute(select(Transacao, Titulo, Baixa).join(Baixa, Baixa.transacao_id == Transacao.id).join(
        Titulo, Baixa.titulo_id == Titulo.id).where(Titulo.entidade_id == eid, Transacao.categoria_id.is_not(None),
                                                    Titulo.categoria_id.is_not(None),
                                                    Transacao.categoria_id != Titulo.categoria_id)).all()
    por_tr: dict[int, list] = {}
    for t, tit, b in linhas:
        por_tr.setdefault(t.id, []).append((t, tit, b))
    for itens in por_tr.values():
        t = itens[0][0]
        ctx_t = cats.get(t.categoria_id)
        conta_cats = {tit.categoria_id for _, tit, _ in itens}
        if len(conta_cats) != 1:
            continue  # pagou contas de categorias diferentes: não dá para dizer qual vale
        tit = itens[0][1]
        c_conta = cats.get(tit.categoria_id)
        if not ctx_t or not c_conta or e_retirada(ctx_t) == e_retirada(c_conta):
            continue
        if t.categoria_origem != "manual":
            t.categoria_id, t.categoria_origem = c_conta.id, "conta"
            corrigidos += 1
            continue
        quem = socs.get(tit.contraparte_id) or (db.get(Contraparte, tit.contraparte_id).nome if tit.contraparte_id else "")
        decisoes.perguntar(
            db, eid, TIPO, f"tr:{t.id}",
            f"Pagamento de R$ {-t.valor} em {t.data:%d/%m/%Y}: {ctx_t.nome} ou {c_conta.nome}?",
            f"O lançamento do banco está em {ctx_t.nome}, mas pagou a conta {tit.descricao[:80]}"
            + (f" ({quem})" if quem else "") + f", que está em {c_conta.nome}. "
            + ("Retirada de sócio fica fora das despesas no fechamento; o resultado do mês muda conforme a resposta."),
            {"ids": [t.id], "titulo_id": tit.id, "categoria_conta": c_conta.id, "categoria_lancamento": ctx_t.id},
            [{"id": f"cat:{c_conta.id}", "rotulo": f"Vale a da conta: {c_conta.nome}"},
             {"id": f"cat:{ctx_t.id}", "rotulo": f"Vale a do lançamento: {ctx_t.nome} (a conta também muda)"}],
            f"cat:{c_conta.id}")
        perguntas += 1
    db.flush()
    return {"favorecidos": favorecidos, "corrigidos": corrigidos, "perguntas": perguntas}


def responder(db, p, opcao, valores, sempre, uid):
    """A categoria escolhida vale para o lançamento e para a conta que ele pagou."""
    cat = db.get(Categoria, int(opcao.split(":", 1)[1]))
    if not cat or cat.entidade_id != p.entidade_id:
        from fastapi import HTTPException

        raise HTTPException(422, "Categoria não encontrada")
    t = db.get(Transacao, p.contexto["ids"][0])
    if t:
        t.categoria_id, t.categoria_origem = cat.id, "manual"
    tit = db.get(Titulo, p.contexto.get("titulo_id"))
    if tit and tit.entidade_id == p.entidade_id:
        tit.categoria_id = cat.id
    return None


def ainda_vale(db, p) -> str | None:
    """Motivo para fechar a pergunta sozinha (None = continua valendo)."""
    t = db.get(Transacao, (p.contexto or {}).get("ids", [0])[0])
    tit = db.get(Titulo, (p.contexto or {}).get("titulo_id") or 0)
    if not t or not tit:
        return "lançamento ou conta apagados"
    if t.categoria_id == tit.categoria_id:
        return "categorias já iguais"
    return None


decisoes.RESPONDER[TIPO] = responder
decisoes.TIPOS[TIPO] = "Retirada de sócio ou despesa?"
