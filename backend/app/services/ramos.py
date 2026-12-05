"""Ramo detalhado: abre "RE" em Residencial, Empresarial, Condomínio... e "AUTO" em Automóvel ou Frota.

O campo `ramo` continua com a categoria (AUTO, RE...) usada nas regras de vínculo, meta e PL; `ramo_detalhe` é o que
aparece nas telas e relatórios. Ordem: resposta dada na Central de decisões > FECHAMENTO > texto do próprio extrato >
padrão da categoria. RE sem detalhe vira pergunta (aprende por apólice).
"""

import re
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Comissao, PropostaFechamento
from app.services import decisoes
from app.services.comissoes import _nome_chave, _sem_acento, cat_ramo, nomes_batem
from app.services.fechamento import norm_seguradora

# (padrão no texto do ramo, nome padronizado, família)
_DETALHES = [
    (r"FROTA", "Frota", "AUTO"),
    (r"AUTO|MOTO|CAMINH", "Automóvel", "AUTO"),
    (r"RESID|^RD$", "Residencial", "RE"),
    (r"EMPRES", "Empresarial", "RE"),
    (r"CONDOM", "Condomínio", "RE"),
    (r"RC\s*PROF|RESP\w*\s+CIVIL\s+PROF", "RC Profissional", "RE"),
    (r"RC\s*OBRA|OBRAS", "RC Obras", "RE"),
    (r"RESP\w*\s+CIVIL|^RC\b", "Responsabilidade Civil", "RE"),
    (r"EVENTO", "Evento", "RE"),
    (r"CELULAR|SMARTPHONE", "Celular", "RE"),
    (r"EQUIPAMENTO", "Equipamentos", "RE"),
    (r"FRANQUIA", "Franquia", "RE"),
    (r"FIAN", "Fiança", "RE"),
]
DETALHES_RE = [n for _, n, f in _DETALHES if f == "RE"]
_FAMILIA = {n: f for _, n, f in _DETALHES}
_ROTULOS = {"AUTO": "Automóvel", "VIDA": "Vida", "SAUDE": "Saúde", "ODONTO": "Odonto", "CONSORCIO": "Consórcio",
            "VIAGEM": "Viagem", "PET": "Pet", "BONIFICACAO": "Bonificação", "FIANCA": "Fiança",
            "RC PROFISSIONAL": "RC Profissional", "CARTAO": "Cartão", "DEBITO": "Débito", "SALDO": "Saldo"}


def nomear(texto: str | None) -> str | None:
    """Nome padronizado quando o texto já diz o ramo específico (Residencial, Frota...); senão None."""
    s = _sem_acento(texto or "").upper().strip()
    for padrao, nome, _ in _DETALHES:
        if re.search(padrao, s):
            return nome
    return None


def familia(texto: str | None) -> str:
    n = nomear(texto)
    if n:
        return _FAMILIA[n]
    c = cat_ramo(texto)
    return "RE" if c in ("RE", "RC PROFISSIONAL", "FIANCA") else c


def rotulo(cat: str | None) -> str:
    """Ramo de exibição quando não há detalhe (nunca "AUTO": sempre "Automóvel")."""
    c = (cat or "").upper()
    return nomear(c) or _ROTULOS.get(c) or (c.title() if c else "—")


def _chave(c: Comissao) -> str:
    return f"{norm_seguradora(c.seguradora)}|{(c.apolice or '').strip() or _nome_chave(c.cliente)}"


def detalhar(db: Session, entidade_id: int, perguntar: bool = True) -> dict:
    """Preenche ramo_detalhe de todas as comissões da entidade. Devolve contagens."""
    fech: dict[str, list] = defaultdict(list)
    for p in db.scalars(select(PropostaFechamento).where(PropostaFechamento.entidade_id == entidade_id)):
        n = nomear(p.ramo)
        if n:
            fech[p.seguradora].append(((p.ano, p.mes, p.linha), _nome_chave(p.cliente), _FAMILIA[n], n))
    regras_lst = db.scalars(select(decisoes.RegraAprendida).where(
        decisoes.RegraAprendida.entidade_id == entidade_id, decisoes.RegraAprendida.tipo == "ramo_detalhe",
        decisoes.RegraAprendida.ativa.is_(True))).all()
    regras = {r.chave: r.acao.get("ramo_detalhe") for r in regras_lst}
    # a mesma resposta vale para as outras linhas do cliente nessa seguradora (umas vêm com apólice, outras sem —
    # planilha x extrato), desde que o código do ramo não seja outro
    por_cliente = {(r.acao.get("cliente_chave"), r.acao.get("ramo_codigo")): r.acao.get("ramo_detalhe")
                   for r in regras_lst if r.acao.get("cliente_chave")}
    por_codigo = {r.chave: r.acao.get("ramo_detalhe") for r in db.scalars(select(decisoes.RegraAprendida).where(
        decisoes.RegraAprendida.entidade_id == entidade_id, decisoes.RegraAprendida.tipo == "ramo_codigo",
        decisoes.RegraAprendida.ativa.is_(True)))}
    cache: dict[tuple, str | None] = {}
    sem: dict[str, list[Comissao]] = defaultdict(list)
    cont = {"fechamento": 0, "aprendido": 0, "extrato": 0, "padrao": 0, "perguntas": 0}
    for c in db.scalars(select(Comissao).where(Comissao.entidade_id == entidade_id)):
        fam = familia(c.ramo)
        chave = _chave(c)
        det = None
        if chave in regras:
            det, origem = regras[chave], "aprendido"
        elif por_cliente and fam == "RE":
            ck = f"{norm_seguradora(c.seguradora)}|{_nome_chave(c.cliente)}"
            det = por_cliente.get((ck, c.ramo_codigo)) or por_cliente.get((ck, None))
            if not det and not c.ramo_codigo:
                det = next((v for (k, _), v in por_cliente.items() if k == ck), None)
            origem = "aprendido"
        if not det and fam in ("RE", "AUTO"):
            seg, nome = norm_seguradora(c.seguradora), _nome_chave(c.cliente)
            k = (seg, nome, fam)
            if k not in cache:
                todos = [x for x in fech.get(seg, []) if nomes_batem(nome, x[1])]
                cand = [x for x in todos if x[2] == fam]
                cache[k] = (max(cand)[3], None) if cand else None
                if not cand and fam == "RE" and todos and {x[2] for x in todos} == {"AUTO"}:
                    # o importador põe RE no que não reconhece (ex.: código de ramo novo na HDI); o FECHAMENTO manda
                    cache[k] = (max(todos)[3], "AUTO")
            achado = cache[k]
            det, origem = (achado[0] if achado else None), "fechamento"
            if achado and achado[1] and c.ramo != achado[1]:
                c.ramo = achado[1]
                cont["corrigidos"] = cont.get("corrigidos", 0) + 1
        if not det and c.ramo_codigo:
            det = por_codigo.get(f"{norm_seguradora(c.seguradora)}|{c.ramo_codigo}")
            origem = "aprendido"
            if det and _FAMILIA.get(det) == "AUTO" and c.ramo != "AUTO":
                c.ramo = "AUTO"
        if not det:
            det, origem = nomear(c.ramo), "extrato"
        if not det and fam != "RE":
            det, origem = rotulo(c.ramo), "padrao"
        if det:
            cont[origem] += 1
            if c.ramo_detalhe != det:
                c.ramo_detalhe = det
        else:
            c.ramo_detalhe = "RE"
            if c.bruta and c.bruta > 0:
                sem[chave].append(c)
    if perguntar:
        from app.services import email_busca

        opcoes = [{"id": n, "rotulo": n} for n in DETALHES_RE + ["Automóvel", "Frota"]]
        opcoes.append({"id": "OUTRO", "rotulo": "Outro", "campos": ["ramo_detalhe"]})
        for chave, cs in sem.items():
            c = cs[-1]
            # antes de perguntar: a proposta no e-mail diz o ramo?
            valores, achados = email_busca.melhor(email_busca.consultar(db, entidade_id, c.cliente or "", c.seguradora), "ramo")
            if len(valores) == 1 and _FAMILIA.get(next(iter(valores))) == "RE":
                det = next(iter(valores))
                for x in cs:
                    x.ramo_detalhe = det
                decisoes.aprender(db, entidade_id, "ramo_detalhe", chave,
                                  f"{c.cliente} ({c.seguradora}) → {det} · pelo e-mail {email_busca.citar(achados[0])}"[:255],
                                  {"ramo_detalhe": det, "fonte": "email"}, None)
                cont["email"] = cont.get("email", 0) + 1
                continue
            nota = ""
            sugestao = None
            if valores:
                nota = " No e-mail: " + "; ".join(f"{email_busca.citar(a)} → {a['ramo']}" for a in achados[:3]) + "."
                if len(valores) == 1:
                    sugestao = next(iter(valores))
                    if _FAMILIA.get(sugestao) == "AUTO":
                        nota += " Atenção: o e-mail indica Automóvel, mas o extrato veio como RE."
                    if sugestao not in {o["id"] for o in opcoes}:
                        sugestao = None
            cod = next((x.ramo_codigo for x in cs if x.ramo_codigo), None)
            seg = norm_seguradora(c.seguradora)
            decisoes.perguntar(
                db, entidade_id, "ramo_detalhe", chave,
                f"Qual o ramo de {(c.cliente or '?')[:80]} ({c.seguradora}{f', código do ramo {cod}' if cod else ''})?",
                f"Comissão de RE sem o ramo específico (apólice {c.apolice or '—'}"
                f"{f', código do ramo {cod} no extrato' if cod else ''}) e o cliente não está no FECHAMENTO.{nota} "
                "Responda uma vez: as próximas parcelas dessa apólice saem com o mesmo ramo.",
                {"ids": [x.id for x in cs], "cliente": c.cliente, "seguradora": seg, "apolice": c.apolice,
                 "ramo_codigo": cod}, opcoes, sugestao)
            cont["perguntas"] += 1
    # perguntas abertas que se resolveram sozinhas (FECHAMENTO mudou, e-mail achou...): fecha
    from datetime import UTC, datetime

    from app.models import Pendencia

    db.flush()
    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "ramo_detalhe",
                                                Pendencia.status == "aberta")):
        ids = (p.contexto or {}).get("ids", [])
        dets = {x for x in db.scalars(select(Comissao.ramo_detalhe).where(Comissao.id.in_(ids)))}
        if ids and dets and "RE" not in dets:
            p.status, p.resolvida_em = "resolvida", datetime.now(UTC)
            p.resposta = {"opcao": "automatico", "valores": {"ramo_detalhe": ", ".join(sorted(dets))}, "sempre": False}
            cont["fechadas"] = cont.get("fechadas", 0) + 1
    db.commit()
    return cont


def detalhar_todas(db: Session) -> None:
    from app.models import Entidade, Segmento

    for e in db.scalars(select(Entidade).where(Entidade.segmento == Segmento.CORRETORA, Entidade.ativo.is_(True))):
        detalhar(db, e.id)
