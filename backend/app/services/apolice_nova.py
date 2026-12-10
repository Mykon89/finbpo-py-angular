"""Apólice nova de cliente que já está na BASE sem parceiro.

Na importação do extrato a BASE acha o cliente pelo nome e copia o vínculo da linha antiga (sem parceiro). Só que a
apólice é outra (renovação ou venda nova) e quem indicou essa venda pode ser um parceiro: a proposta no e-mail e a
planilha FECHAMENTO dizem isso. Aqui o sistema consulta as duas fontes e, se alguma indicar um parceiro, pergunta na
Central de decisões (não decide sozinho: o parceiro do e-mail pode ser de outra venda do mesmo cliente).
"""

import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Comissao, Pendencia

TIPO = "apolice_nova"
_SEM_PARCEIRO = "PARCEIRO: NÃO"  # mesma marca da pergunta de continuação (parceiros.py)
INICIO = date(2026, 12, 10)  # só comissões novas: o que já estava consolidado na base não é reaberto
_FECH_ANTES, _FECH_DEPOIS = 12, 2  # FECHAMENTO: propostas de até 12 meses antes da 1ª comissão até 2 meses depois
_EMAIL_ANTES, _EMAIL_DEPOIS = 180, 45  # e-mail: dias antes/depois da 1ª comissão da apólice


def _apol(a: str | None) -> str:
    return re.sub(r"\D", "", a or "").lstrip("0")


def _chave(seg: str, apol: str) -> str:
    from app.services.fechamento import norm_seguradora

    return f"{norm_seguradora(seg)}|{apol}"[:255]


MAX_BUSCAS = 10  # buscas novas no e-mail por importação (as já guardadas não contam): cada uma leva ~15 s


def _email_guardado(db: Session, eid: int, c: Comissao, inicio: date) -> list[dict] | None:
    """E-mails do cliente já consultados que bastam para esta apólice: consulta recente ou feita depois da época da
    proposta (e-mail que chega depois não muda a venda). None = precisa buscar de novo."""
    from app.models import ConsultaEmail
    from app.services import email_busca
    from app.services.fechamento import norm_seguradora

    if not email_busca.configurado():
        return []
    chave = f"{norm_seguradora(c.seguradora)}|{email_busca.nome_para_busca(c.cliente or '')}"[:255]
    q = db.scalar(select(ConsultaEmail).where(ConsultaEmail.entidade_id == eid, ConsultaEmail.chave == chave))
    if not q:
        return None
    quando = q.consultado_em if q.consultado_em.tzinfo else q.consultado_em.replace(tzinfo=UTC)
    if (datetime.now(UTC) - quando).days < email_busca.REVALIDAR_DIAS or quando.date() > inicio + timedelta(days=_EMAIL_DEPOIS):
        return q.resultado or []
    return None


def _parceiro_de_verdade(v: tuple) -> tuple | None:
    """Só parceiro de fora. 'CLIENTE CORRETORA' é cliente da casa; produtora no lugar do parceiro (FABIANA C. =
    indicação da FABIANA) não gera repasse e a comissão dela já conta a indicação direto do FECHAMENTO."""
    from app.services.comissoes import produtor_valido
    from app.services.fechamento import MAPA_PRODUTOR

    o, pr, pa = v
    pa = MAPA_PRODUTOR.get((pa or "").strip().upper(), pa)
    if not pa or "CORRETORA" in pa.upper() or produtor_valido(pa) or pa.strip().upper() in MAPA_PRODUTOR.values():
        return None
    return o, pr, pa


def _no_assunto(assunto: str, cliente: str) -> bool:
    """A busca no Gmail acha o nome em qualquer parte do texto (dependente, outro cliente citado): só vale a proposta
    com o nome do cliente no assunto."""
    from app.services import email_busca

    nome = email_busca.nome_para_busca(cliente).split()
    palavras = set(email_busca.nome_para_busca(assunto).split())
    return len(nome) >= 2 and all(x in palavras for x in nome[:2])


def _meses(d: date) -> int:
    return d.year * 12 + d.month


def _sugestoes(db: Session, eid: int, fech, c0: Comissao, inicio: date, achados: list[dict]) -> dict[tuple, str]:
    """(origem, produtor, parceiro) com parceiro que o FECHAMENTO e o e-mail indicam → de onde veio."""
    from app.services import decisoes, email_busca
    from app.services.comissoes import normalizar_vinculo

    achou: dict[tuple, list[str]] = defaultdict(list)
    if fech:
        cands, outro_ramo = fech.candidatos(c0.seguradora, c0.cliente or "", c0.ramo)
        for f in cands:
            m = f.chave[0] * 12 + f.chave[1]
            v = _parceiro_de_verdade(f.v)
            if v and _meses(inicio) - _FECH_ANTES <= m <= _meses(inicio) + _FECH_DEPOIS:
                achou[normalizar_vinculo(*v)].append(f"{f.ref} ({f.chave[1]:02d}/{f.chave[0]}"
                                                       + (", outro ramo" if outro_ramo else "") + ")")
    if achados:
        o_fech = decisoes._origem_no_fechamento(db, eid, c0.cliente or "")
        for a in achados:
            try:
                d = date.fromisoformat(a.get("data") or "")
            except ValueError:
                continue
            if not (inicio - timedelta(days=_EMAIL_ANTES) <= d <= inicio + timedelta(days=_EMAIL_DEPOIS)):
                continue
            if not _no_assunto(a.get("assunto") or "", c0.cliente or ""):
                continue
            v = email_busca.vinculo([a], {}, o_fech)
            v = _parceiro_de_verdade(v[0]) if v else None
            if v:
                achou[normalizar_vinculo(*v)].append(f"e-mail {email_busca.citar(a)}")
    return {v: "; ".join(dict.fromkeys(fontes))[:300] for v, fontes in achou.items()}


def verificar(db: Session, eid: int, ids: list[int] | None = None, meses: int = 2, buscas_email: int = MAX_BUSCAS,
              inicio_regra: date | None = None) -> int:
    """Pergunta na Central sobre as apólices novas sem parceiro que o FECHAMENTO/e-mail ligam a um parceiro.
    ids: só essas comissões (importação); sem ids: as que entraram desde INICIO e ainda não foram conferidas no
    e-mail (a importação faz no máximo MAX_BUSCAS buscas; o resto fica para cá). O que já estava consolidado não volta.
    buscas_email: quantas buscas novas no e-mail pode fazer (0 = só FECHAMENTO e e-mails já consultados; a tarefa
    diária em segundo plano faz as demais). Devolve quantas perguntas abriu ou atualizou."""
    from app.services import decisoes, email_busca
    from app.services.comissoes import Fechamento, _nome_chave, cat_ramo, nomes_batem
    from app.services.fechamento import norm_seguradora

    desde = max(date.today().replace(day=1) - timedelta(days=31 * (meses - 1)), inicio_regra or INICIO)
    q = select(Comissao).where(Comissao.entidade_id == eid, Comissao.parceiro.is_(None), Comissao.bruta > 0)
    q = q.where(Comissao.id.in_(ids)) if ids is not None else q.where(Comissao.data >= desde)
    if ids is not None and not ids:
        return 0
    grupos: dict[str, list[Comissao]] = defaultdict(list)
    for c in db.scalars(q):
        ap = _apol(c.apolice)
        if (len(ap) < 5 or c.origem == "ISADORA" or cat_ramo(c.ramo) == "CONSORCIO" or c.ramo in ("VIAGEM", "BONIFICACAO")
                or _SEM_PARCEIRO in (c.observacao or "")):
            continue
        grupos[_chave(c.seguradora, ap)].append(c)
    if not grupos:
        return 0
    ja = set(db.scalars(select(Pendencia.chave).where(Pendencia.entidade_id == eid, Pendencia.tipo == TIPO,
                                                      Pendencia.status != "aberta")))
    hist: dict[str, list[tuple]] = defaultdict(list)  # seguradora → (data, apólice, nome, parceiro)
    for d, seg, apol, cli, parc in db.execute(select(Comissao.data, Comissao.seguradora, Comissao.apolice, Comissao.cliente,
                                                     Comissao.parceiro).where(Comissao.entidade_id == eid)):
        hist[norm_seguradora(seg)].append((d, _apol(apol), _nome_chave(cli or ""), parc))
    fech = Fechamento(db, eid)
    sem_parc: dict[str, list[Comissao]] = defaultdict(list)  # todas as parcelas da apólice ainda sem parceiro
    for c in db.scalars(select(Comissao).where(Comissao.entidade_id == eid, Comissao.parceiro.is_(None))):
        if _SEM_PARCEIRO not in (c.observacao or ""):
            sem_parc[_chave(c.seguradora, _apol(c.apolice))].append(c)
    feitas = buscas = 0
    for k, cs in sorted(grupos.items(), key=lambda x: max(c.data for c in x[1]), reverse=True):  # mais recentes primeiro
        if k in ja:  # já respondida: não pergunta de novo
            continue
        c0 = min(cs, key=lambda c: (c.data, c.id))
        seg, ap, nome = norm_seguradora(c0.seguradora), _apol(c0.apolice), _nome_chave(c0.cliente or "")
        pool = hist.get(seg, [])
        inicio = min(d for d, a, _n, _p in pool if a == ap)
        if inicio < desde and ids is None:
            continue  # apólice antiga (só mais uma parcela dela)
        if ids is not None and any(a == ap and d < c0.data for d, a, _n, _p in pool):
            continue  # na importação: parcela de apólice que já estava na base
        antes = [(d, p) for d, a, n, p in pool if a != ap and d <= inicio and nomes_batem(nome, n)]
        if not antes:
            continue  # cliente novo: a BASE não achou, quem cuida é a pergunta "Quem vendeu?"
        if any(p and (inicio - d).days <= 365 for d, p in antes):
            continue  # o cliente já tinha parceiro: a pergunta de continuação (parceiros.py) cuida
        achados = _email_guardado(db, eid, c0, inicio)
        if achados is None and buscas < buscas_email:
            buscas += 1
            achados = email_busca.consultar(db, eid, c0.cliente or "", c0.seguradora)
        # sem busca disponível: só o FECHAMENTO agora; o e-mail fica para a tarefa diária
        sug = _sugestoes(db, eid, fech, c0, inicio, achados or [])
        if not sug:
            if achados is not None:  # tudo conferido e nada indica parceiro: pergunta de versão anterior sai
                _fechar_aberta(db, eid, k)
            continue
        lst = sorted(sem_parc.get(k) or cs, key=lambda c: (c.data, c.id))
        ordem = sorted(sug.items(), key=lambda x: (x[0][2] or "", x[0][1] or ""))
        opcoes = [{"id": "v:" + "|".join(x or "" for x in v), "rotulo": f"Sim, parceiro {v[2]}" + (f" (produtor {v[1]})" if v[1] else "")}
                  for v, _f in ordem]
        opcoes.append({"id": "nao", "rotulo": "Não, essa apólice não tem parceiro"})
        opcoes.append({"id": "informar", "rotulo": "Informar origem, produtor e parceiro", "campos": ["origem", "produtor", "parceiro"]})
        fontes = " ".join(f"{v[2]}: {f}." for v, f in ordem)
        parcelas = ", ".join(sorted({c.parcela_texto or c.data.strftime("%d/%m/%Y") for c in lst}))[:120]
        decisoes.perguntar(
            db, eid, TIPO, k,
            f"Apólice nova de {(c0.cliente or '')[:70]} ({c0.seguradora}): é de {' ou '.join(v[2] for v, _ in ordem)}?",
            f"O cliente já estava na BASE sem parceiro, mas a apólice {c0.apolice} é outra (1ª comissão em "
            f"{inicio:%d/%m/%Y}; {parcelas}) e entrou com o vínculo da antiga. Indicação de parceiro em: {fontes} "
            "Se for do parceiro, as parcelas desta apólice passam para ele e o repasse é gerado.",
            {"ids": [c.id for c in lst], "cliente": c0.cliente, "seguradora": c0.seguradora, "apolice": ap},
            opcoes, opcoes[0]["id"] if len(ordem) == 1 else None)
        feitas += 1
    return feitas


def _fechar_aberta(db: Session, eid: int, chave: str) -> None:
    p = db.scalar(select(Pendencia).where(Pendencia.entidade_id == eid, Pendencia.tipo == TIPO, Pendencia.chave == chave,
                                          Pendencia.status == "aberta"))
    if p:
        p.status, p.resolvida_em = "resolvida", datetime.now(UTC)
        p.resposta = {"automatico": "FECHAMENTO e e-mail não indicam parceiro"}


def verificar_todas(db: Session, buscas_email: int = 40) -> None:
    """Tarefa diária (segundo plano): as apólices novas que a importação não terminou de conferir no e-mail."""
    from app.models import Entidade, Segmento

    for e in db.scalars(select(Entidade).where(Entidade.segmento == Segmento.CORRETORA)).all():
        verificar(db, e.id, buscas_email=buscas_email)
        db.commit()


def _resp(db, p, opcao, valores, sempre, uid):
    from fastapi import HTTPException

    from app.services.comissoes import ORIGENS, normalizar_vinculo
    from app.services.fechamento import norm_seguradora

    ctx = p.contexto or {}
    seg, ap = norm_seguradora(ctx.get("seguradora") or ""), ctx.get("apolice") or ""
    # todas as parcelas desta apólice, inclusive as que chegaram depois da pergunta
    cs = [c for c in db.scalars(select(Comissao).where(Comissao.entidade_id == p.entidade_id))
          if norm_seguradora(c.seguradora) == seg and _apol(c.apolice) == ap] if ap else \
        db.scalars(select(Comissao).where(Comissao.id.in_(ctx.get("ids", [])))).all()
    if opcao == "nao":
        for c in cs:
            if not c.parceiro and _SEM_PARCEIRO not in (c.observacao or ""):
                c.observacao = " | ".join(x for x in (c.observacao, _SEM_PARCEIRO) if x)[:255]
        return None
    if opcao.startswith("v:"):
        o, pr, pa = (x or None for x in opcao[2:].split("|"))
    else:
        o, pr, pa = ((valores.get(k) or "").strip().upper() or None for k in ("origem", "produtor", "parceiro"))
        if not o:
            raise HTTPException(422, "Informe pelo menos a origem")
    o, pr, pa = normalizar_vinculo(o, pr, pa)
    if o not in ORIGENS:
        raise HTTPException(422, "Origem só pode ser KETTE, ISADORA ou ATUALPREV")
    for c in cs:
        if not c.parceiro:
            c.origem, c.produtor, c.parceiro = o, pr, pa
    db.flush()
    from app.services import parceiros

    parceiros.sincronizar(db, p.entidade_id)  # o repasse da apólice sai na hora
    return None


def _registrar() -> None:
    from app.services import decisoes

    decisoes.RESPONDER[TIPO] = _resp
    decisoes.TIPOS[TIPO] = "Apólice nova: é de parceiro?"


_registrar()
