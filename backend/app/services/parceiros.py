"""Comissões dos parceiros (planilha PARCEIROS): cada comissão da base com PARCEIRO preenchido vira um repasse
calculado pela regra do parceiro — % direto sobre a comissão bruta (30%, 50%, 70%...). Só regra diferenciada
desconta encargos antes: TRUST SCC = (bruta - 15%) / 2. TRUST tem regra por tipo: SCC a corretora paga; CCC é cocorretagem (a seguradora já paga a parte dela),
só acompanha.

A regra só vale para as comissões recentes (depois do que a planilha PARCEIROS já trouxe). As antigas ficam como
histórico para consulta (busca), sem gerar repasse.

`sincronizar` é idempotente e roda na revisão geral: comissão nova gera repasse, reimportada religa (pelo hash),
apagada ou com parceiro trocado some se ainda estava pendente. Repasse quitado ou com valor digitado não muda.
"""

import difflib
import io
import re
import unicodedata
from collections import Counter, defaultdict
from itertools import combinations
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import (AcordoParceiro, Categoria, Comissao, Contraparte, Entidade, Parceiro, PlanoComissao, RepasseParceiro,
                        StatusTitulo, TipoTitulo, Titulo)
from app.services.comissoes import PRODUTORES_VALIDOS, _nome_chave, cat_ramo, nomes_batem

C2 = Decimal("0.01")
MESES = {"JANEIRO": 1, "FEVEREIRO": 2, "MARCO": 3, "ABRIL": 4, "MAIO": 5, "JUNHO": 6, "JULHO": 7, "AGOSTO": 8,
         "SETEMBRO": 9, "OUTUBRO": 10, "NOVEMBRO": 11, "DEZEMBRO": 12}
# texto no PARCEIRO que é anotação, não nome de parceiro
_NAO_NOME = re.compile(r"\d|%|ENDOSSO|CANCEL|RECUP|VENDEU|PARCELA|COMISS|VITALIC|CARTEIRA|^-+$|^\?+$|ESTORNO")
_PCT_NO_TEXTO = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*%\s*(?:DA\s+|DE\s+)?COMISS")


def norm(t: str | None) -> str:
    t = "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn")
    return " ".join(t.upper().split())


def calcular(bruta: Decimal, pct: Decimal, encargos: Decimal | None = None) -> Decimal:
    return (Decimal(bruta) * (1 - Decimal(encargos or 0)) * Decimal(pct)).quantize(C2, ROUND_HALF_UP)


TRUST_ENCARGOS = Decimal("0.15")  # regra diferenciada da TRUST: (bruta - 15%) x %


def _apelidos(p: Parceiro) -> list[tuple[str, dict | None]]:
    """Todos os nomes que levam ao parceiro, com a regra específica (ou None = regra geral)."""
    r = [(norm(p.nome), None)] + [(norm(a), None) for a in (p.apelidos or []) if norm(a)]
    r += [(norm(x.get("apelido")), x) for x in (p.regras or []) if norm(x.get("apelido"))]
    return r


class Casador:
    def __init__(self, parceiros: list[Parceiro]):
        self.lista = [(a, p, regra) for p in parceiros for a, regra in _apelidos(p)]
        self.lista.sort(key=lambda x: -len(x[0]))  # "TRUST SCC" antes de "TRUST"

    def __call__(self, texto: str | None) -> tuple[Parceiro, dict] | None:
        t = norm(texto)
        if not t:
            return None
        for a, p, regra in self.lista:
            if t == a or t.startswith(a + " "):
                r = {"pct": p.pct, "encargos": p.encargos or Decimal("0"), "repassa": p.repassa}
                if regra:
                    r.update({k: (Decimal(str(regra[k])) if k != "repassa" else bool(regra[k]))
                              for k in ("pct", "encargos", "repassa") if regra.get(k) is not None})
                m = _PCT_NO_TEXTO.search(t)  # "FABI ANJOS 50% COMISSÃO": vale o % escrito na linha
                if m:
                    r["pct"] = Decimal(m.group(1).replace(",", ".")) / 100
                return p, r
        return None


def _indicacoes_das_produtoras(db, eid) -> set[str]:
    """Nomes no PARCEIRO que são indicação da própria produtora (contam no plano dela, não aqui)."""
    s = set()
    for pl in db.scalars(select(PlanoComissao).where(PlanoComissao.entidade_id == eid)):
        s |= {norm(pl.produtor)} | {norm(a) for a in (pl.aliases_indicacao or [])}
    return {x for x in s if x}


def _aplicar_regra(r: RepasseParceiro, regra: dict) -> None:
    r.pct, r.encargos = regra["pct"], regra["encargos"] or None
    r.valor = calcular(r.bruta, r.pct, r.encargos)
    if not regra["repassa"]:
        r.situacao = "sem_repasse"
        return
    if r.situacao == "sem_repasse":
        r.situacao = "pendente"


def _data_corrigida(d: date, pago_em: date | None) -> date:
    """'22/12/2026' pago em 05/02/2026: a comissão é de 22/12/2025 (ano digitado errado na planilha)."""
    if d and pago_em and d > pago_em + timedelta(days=31):
        try:
            ant = d.replace(year=d.year - 1)
        except ValueError:
            ant = d - timedelta(days=365)
        if ant <= pago_em:
            return ant
    return d


_NM = re.compile(r"^\s*0*(\d{1,2})\s*/\s*0*(\d{1,2})\s*$")


def _chave_ano_corrigido(chave: str, d: date, ja: set) -> str | None:
    """Chave da mesma linha importada antes com o ano da data digitado errado (um ano a mais ou a menos)."""
    for dy in (1, -1):
        try:
            outra = d.replace(year=d.year + dy)
        except ValueError:
            continue
        alt = chave.replace(f"|{d.isoformat()}|", f"|{outra.isoformat()}|", 1)
        if alt != chave and alt in ja:
            return alt
    return None


def _clientes_encerrados(db, eid: int) -> list[tuple[int, str, int, date, Decimal]]:
    """(parceiro, cliente, M, 1ª data, maior bruta) cujas parcelas da planilha '01/03', '02/03', '03/03' estão todas lá: o combinado
    terminou e a planilha já tem tudo. Comissões seguintes do cliente (ex.: saúde 2,5% vitalício) não geram repasse."""
    grupos: dict[tuple[int, str], list] = defaultdict(list)
    # todas as linhas da planilha, também as já ligadas à base (JC BOMBAS: 01/03 e 02/03 ligadas, 03/03 não); a
    # parcela apagada ao ligar (versão anterior) volta pela chave da planilha
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, RepasseParceiro.origem == "planilha",
                                                      RepasseParceiro.acordo_id.is_(None))):
        m = _NM.match(r.parcela or "") or _NM.match(_parcela_da_chave(r.chave_planilha))
        k = _nome_chave(r.cliente)
        if m and k:  # 'JC BOMBAS INJETORAS E OLEOS' e '... LUBRIFICANTES LTD' são o mesmo cliente
            k = next((k2 for p2, k2 in grupos if p2 == r.parceiro_id and nomes_batem(k, k2)), k)
            grupos[(r.parceiro_id, k)].append((int(m[1]), int(m[2]), r.data, r.bruta or Decimal("0")))
    out = []
    for (pid, k), lst in grupos.items():
        for tot in {t for _n, t, _d, _b in lst}:
            ns = {n for n, t, _d, _b in lst if t == tot}
            if 1 < tot <= 24 and set(range(1, tot + 1)) <= ns:
                out.append((pid, k, tot, min(d for _n, t, d, _b in lst if t == tot),
                            max(b for _n, t, _d, b in lst if t == tot)))
    return out


def _parcela_da_chave(chave: str | None) -> str:
    partes = (chave or "").split("|")
    return partes[6].strip() if len(partes) > 7 else ""


def _do_encerrado(c, pid: int, encerrados) -> Decimal | None:
    """Maior bruta da planilha do combinado encerrado que cobre a comissão (None: não é de combinado encerrado)."""
    k = _nome_chave(c.cliente)
    if not k:
        return None
    for p2, k2, tot, ini, ref in encerrados:
        if p2 == pid and nomes_batem(k, k2):
            n = _parcela_num(c)
            if n and n > tot or not n and c.data < mais_meses(ini, 13):
                return ref
    return None


def inicio_regras(db, eid: int, hoje: date | None = None) -> date:
    """Data a partir da qual a regra gera repasse: o dia seguinte ao último lançamento trazido da planilha
    (o que veio antes já está lá, pago ou não). Sem planilha: começo do mês anterior."""
    hoje = hoje or date.today()
    d = db.scalar(select(func.max(RepasseParceiro.data)).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.origem == "planilha", RepasseParceiro.tipo == "comissao",
        RepasseParceiro.data <= hoje))
    if d:
        return d + timedelta(days=1)
    m = date(hoje.year, hoje.month, 1) - timedelta(days=1)
    return date(m.year, m.month, 1)


def _limpar_versao_anterior(db, eid: int) -> int:
    """Cartão Porto (campanha encerrada) e parceiros que só existiam por ele saem."""
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, RepasseParceiro.origem == "planilha",
                                                      RepasseParceiro.comissao_id.is_(None), RepasseParceiro.pago_em.is_not(None),
                                                      RepasseParceiro.data > RepasseParceiro.pago_em)):
        r.data = _data_corrigida(r.data, r.pago_em)  # ano digitado errado na planilha
    for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)):  # TRUST: versão anterior tirou os 15%
        if p.trust_ajustado:
            continue
        if norm(p.nome).startswith("TRUST") and not p.encargos:
            p.encargos = TRUST_ENCARGOS
        p.regras = [{**x, "encargos": float(TRUST_ENCARGOS)} if norm(x.get("apelido")).startswith("TRUST")
                    and not x.get("encargos") else x for x in p.regras or []]
        p.trust_ajustado = True
    # resumo do consórcio (1ª..12ª) virou acordo mensal: a linha única importada antes contava em dobro
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, RepasseParceiro.tipo == "consorcio",
                                                      RepasseParceiro.origem == "planilha", RepasseParceiro.acordo_id.is_(None),
                                                      RepasseParceiro.parcela.like("1ª %"))):
        db.delete(r)
    # produtora (FABIANA, GIOVANNA) não é parceira: a comissão dela é do plano dela
    nomes_prod = set(_produtoras(db, eid)[0])
    for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)):
        if any(norm(a) in nomes_prod for a in p.apelidos or []):
            p.apelidos = [a for a in p.apelidos if norm(a) not in nomes_prod]
        if norm(p.nome) not in nomes_prod:
            continue
        pagos = 0
        for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == p.id)):
            if r.situacao == "quitado":
                pagos += 1
            else:
                db.delete(r)
        if pagos:
            p.ativo = False
        else:
            db.delete(p)
    db.flush()
    n = 0
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, RepasseParceiro.tipo == "campanha",
                                                      RepasseParceiro.origem == "planilha")):
        db.delete(r)
        n += 1
    if n:
        db.flush()
        textos = {norm(t) for t in db.scalars(select(Comissao.parceiro).distinct().where(
            Comissao.entidade_id == eid, Comissao.parceiro.is_not(None)))}
        for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)):
            tem = db.scalar(select(RepasseParceiro.id).where(RepasseParceiro.parceiro_id == p.id).limit(1))
            if not tem and not any(a in textos for a, _ in _apelidos(p)):
                db.delete(p)
        db.flush()
    return n


CONTINUA = "parceiro_continua"
_SEM_PARCEIRO = "PARCEIRO: NÃO"  # respondido na Central: essa comissão não tem parceiro
_CONFIRMADO = "PARCEIRO: CONFIRMADO"  # aplicado pela regra 'sempre' da Central


def _chave_continua(c: Comissao) -> str:
    return f"{norm(c.seguradora)}|{_nome_chave(c.cliente)}"[:255]


def perguntar_continuacoes(db: Session, eid: int, casar, corte: dict, inicio: date, produtoras: set) -> int:
    """Comissão sem parceiro na base que continua um seguro do parceiro (mesmo cliente e seguradora, até 1 ano antes:
    TIAGO 7 a 12/12 depois do 1 A 6/12 da BRENDA). Não decide sozinho (parcela mensal pode não ser do parceiro: RAMON
    recebe só as 3 primeiras): pergunta na Central; resposta com 'sempre' vale para as próximas do mesmo cliente."""
    from app.services import decisoes

    com_rep = dict(db.execute(select(RepasseParceiro.comissao_id, RepasseParceiro.parceiro_id).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.comissao_id.is_not(None))).all())
    limite = date.today() - timedelta(days=400)
    cs = db.scalars(select(Comissao).where(Comissao.entidade_id == eid, Comissao.data >= limite - timedelta(days=365))).all()
    donos: dict[str, list[tuple[date, int, str]]] = defaultdict(list)
    sem: list[Comissao] = []
    for c in cs:
        pid = com_rep.get(c.id)
        if not pid and c.parceiro and norm(c.parceiro) not in produtoras:
            achou = casar(c.parceiro)
            pid = achou[0].id if achou else None
        if pid:
            donos[_chave_continua(c)].append((c.data, pid, _apolice(c.apolice)))
        elif (not c.parceiro and c.data >= limite and c.bruta and c.origem != "ISADORA"
              and _SEM_PARCEIRO not in (c.observacao or "")):
            sem.append(c)
    if not sem:
        return 0
    ativos = {p.id: p for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid, Parceiro.ativo.is_(True),
                                                                 Parceiro.repassa.is_(True)))}
    grupos: dict[str, tuple[list[Comissao], set[int]]] = {}
    aplicadas = 0
    for c in sem:
        k = _chave_continua(c)
        ap = _apolice(c.apolice)
        # outra apólice não é continuação (MUNDIAL: estorno -118,59 da apólice 2025/endosso de maio, sem parceiro;
        # a da TRUST é a renovação de 2026)
        cands = {pid for d, pid, ap2 in donos.get(k, []) if pid in ativos and 0 < (c.data - d).days <= 365
                 and (not ap or not ap2 or ap == ap2)
                 and c.data >= corte.get(pid, inicio)}
        if not cands:
            continue
        r = decisoes.regra(db, eid, CONTINUA, k)
        if r:  # já respondido com 'sempre'
            if r.acao.get("parceiro"):
                c.parceiro = r.acao["parceiro"]
                c.observacao = " | ".join(x for x in (c.observacao, _CONFIRMADO) if x)[:255]
                aplicadas += 1
            continue
        g = grupos.setdefault(k, ([], set()))
        g[0].append(c)
        g[1].update(cands)
    for k, (lst, cands) in grupos.items():
        c0 = max(lst, key=lambda c: c.data)
        nomes = [ativos[pid].nome for pid in sorted(cands, key=lambda i: ativos[i].nome)]
        opcoes = [{"id": f"p:{pid}", "rotulo": f"Sim, é de {ativos[pid].nome}"} for pid in sorted(cands, key=lambda i: ativos[i].nome)]
        opcoes.append({"id": "nao", "rotulo": "Não, essa comissão não tem parceiro"})
        parcelas = ", ".join(sorted({c.parcela_texto or c.data.strftime("%d/%m/%Y") for c in lst}))[:120]
        decisoes.perguntar(
            db, eid, CONTINUA, k, f"{c0.cliente[:80]} ({c0.seguradora}) é de {' ou '.join(nomes)}?",
            f"{len(lst)} comissão(ões) deste cliente sem parceiro na base ({parcelas}), mas o mesmo seguro já era de "
            f"{' / '.join(nomes)}. Se for, o repasse é gerado. Marque 'sempre' para valer nas próximas parcelas.",
            {"ids": [c.id for c in lst], "cliente": c0.cliente, "seguradora": c0.seguradora}, opcoes,
            opcoes[0]["id"] if len(cands) == 1 else None)
    # perguntas abertas que já se resolveram (parceiro preenchido na base) fecham
    from app.models import Pendencia
    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == eid, Pendencia.tipo == CONTINUA,
                                                Pendencia.status == "aberta")):
        if p.chave not in grupos:
            p.status = "resolvida"
            p.resposta = {"opcao": "base", "valores": {}, "sempre": False}
    return aplicadas


def _confirmadas(db, eid: int) -> set[int]:
    """Comissões que o usuário disse na Central serem do parceiro (a pergunta e as aplicadas depois pela regra 'sempre').
    Só elas passam do combinado da planilha (01/03..03/03): a 3ª parcela cheia, já paga pela planilha, não volta."""
    from app.models import Pendencia, RegraAprendida

    # resposta com 'sempre' vale enquanto a regra aprendida estiver ligada: desligada/excluída em "O que o sistema
    # aprendeu" (RAMON: CM e JC só as 3 primeiras), as parcelas confirmadas por ela voltam ao combinado da planilha
    vale = {r.chave for r in db.scalars(select(RegraAprendida).where(
        RegraAprendida.entidade_id == eid, RegraAprendida.tipo == CONTINUA, RegraAprendida.ativa.is_(True)))
        if (r.acao or {}).get("parceiro")}
    ids = {c.id for c in db.scalars(select(Comissao).where(Comissao.entidade_id == eid,
                                                           Comissao.observacao.like(f"%{_CONFIRMADO}%")))
           if _chave_continua(c) in vale}
    for pd in db.scalars(select(Pendencia).where(Pendencia.entidade_id == eid, Pendencia.tipo == CONTINUA,
                                                 Pendencia.status == "resolvida")):
        if str((pd.resposta or {}).get("opcao", "")).startswith("p:") and (
                not (pd.resposta or {}).get("sempre") or pd.chave in vale):
            ids.update((pd.contexto or {}).get("ids", []))
    return ids


def _apolice(a: str | None) -> str:
    return re.sub(r"\D", "", a or "").lstrip("0")


def _resp_continua(db, p, opcao, valores, sempre, uid):
    from app.services import decisoes

    nome = None
    if opcao.startswith("p:"):
        par = db.get(Parceiro, int(opcao[2:]))
        if not par or par.entidade_id != p.entidade_id:
            raise HTTPException(422, "Parceiro inválido")
        nome = par.nome
    for c in db.scalars(select(Comissao).where(Comissao.id.in_(p.contexto.get("ids", [])),
                                               Comissao.entidade_id == p.entidade_id)):
        if nome:
            c.parceiro = nome
        else:
            c.observacao = " | ".join(x for x in (c.observacao, _SEM_PARCEIRO) if x)[:255]
    r = None
    if sempre:
        r = decisoes.aprender(db, p.entidade_id, CONTINUA, p.chave,
                              f"{p.contexto.get('cliente')} ({p.contexto.get('seguradora')}) → {nome or 'sem parceiro'}",
                              {"parceiro": nome}, uid)
    db.flush()
    sincronizar(db, p.entidade_id)
    return r


def _adotar_historico(c: Comissao, livres: list, regra: dict | None) -> RepasseParceiro | None:
    """Linha da planilha que a importação não ligou (cliente escrito diferente, data do extrato trocada): mesma pessoa,
    mesma comissão (bruta) ou mesmo repasse (valor pela regra), em até 120 dias. Na dúvida (duas iguais), nenhuma."""
    k = _nome_chave(c.cliente)
    if not k or not livres:
        return None
    pct = Decimal(str((regra or {}).get("pct") or 0))
    cands = []
    for r in livres:
        if abs((r.data - c.data).days) > 120 or not nomes_batem(k, _nome_chave(r.cliente)):
            continue
        if (r.bruta and abs(r.bruta - c.bruta) <= Decimal("0.02")) or (
                pct and abs(r.valor - calcular(c.bruta, pct, (regra or {}).get("encargos"))) <= TOL):
            cands.append(r)
    if not cands:
        return None
    cands.sort(key=lambda r: abs((r.data - c.data).days))
    if len(cands) > 1 and abs((cands[0].data - c.data).days) == abs((cands[1].data - c.data).days):
        return None
    r = cands[0]
    r.comissao_id, r.comissao_hash = c.id, c.hash
    return r


def sincronizar(db: Session, eid: int, hoje: date | None = None) -> dict:
    _limpar_versao_anterior(db, eid)
    inicio = inicio_regras(db, eid, hoje)
    com_acordo = sincronizar_acordos(db, eid, hoje or date.today(), inicio)
    encerrados = _clientes_encerrados(db, eid)
    parceiros = db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid, Parceiro.ativo.is_(True))).all()
    casar = Casador(parceiros)
    # parceiro inativo não recebe mais (RAMON abriu a própria corretora): comissão nova com o nome dele é 100% da
    # corretora; não gera repasse nem aparece como "sem cadastro" (o histórico pago continua)
    inativo = Casador(db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid, Parceiro.ativo.is_(False))).all())
    produtoras = _indicacoes_das_produtoras(db, eid) | set(_produtoras(db, eid)[0])
    existentes = db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid,
                                                          RepasseParceiro.tipo == "comissao")).all()
    por_comissao = {r.comissao_id: r for r in existentes if r.comissao_id}
    orfaos: dict[str, list[RepasseParceiro]] = defaultdict(list)
    for r in existentes:
        if not r.comissao_id and r.comissao_hash:
            orfaos[r.comissao_hash].append(r)
    novos = religados = removidos = 0
    apagados: set[int] = set()
    sem_cadastro: dict[str, dict] = {}
    # a base de comissões é a fonte; a planilha PARCEIROS é o histórico de cada parceiro: até a última linha dele vale
    # o que ela diz (pago / pendente); depois disso toda comissão da base com o nome dele gera repasse
    fim_hist = dict(db.execute(select(RepasseParceiro.parceiro_id, func.max(RepasseParceiro.data)).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.origem == "planilha", RepasseParceiro.tipo == "comissao",
        RepasseParceiro.acordo_id.is_(None)).group_by(RepasseParceiro.parceiro_id)).all())
    corte = {pid: d + timedelta(days=1) for pid, d in fim_hist.items()}
    historico: dict[int, list[RepasseParceiro]] = defaultdict(list)  # linhas da planilha ainda sem a comissão da base
    for r in existentes:
        if r.origem == "planilha" and not r.comissao_id and not r.acordo_id:
            historico[r.parceiro_id].append(r)
    perguntar_continuacoes(db, eid, casar, corte, inicio, produtoras)
    db.flush()
    # respondido na Central que as próximas parcelas do cliente são do parceiro: vale mesmo depois do combinado
    # da planilha ('01/03..03/03' completas)
    confirmados = _confirmadas(db, eid)
    from app.models import RegraAprendida
    sempre = {r.chave for r in db.scalars(select(RegraAprendida).where(
        RegraAprendida.entidade_id == eid, RegraAprendida.tipo == CONTINUA, RegraAprendida.ativa.is_(True)))
        if (r.acao or {}).get("parceiro")}
    q = select(Comissao).where(Comissao.entidade_id == eid, Comissao.parceiro.is_not(None))
    for c in db.scalars(q.order_by(Comissao.data, Comissao.id)):
        achou = None if norm(c.parceiro) in produtoras else casar(c.parceiro)  # indicação da produtora: plano dela
        r = por_comissao.get(c.id)
        if not r and orfaos.get(c.hash):
            r = orfaos[c.hash].pop(0)
            r.comissao_id = c.id
            religados += 1
        if achou and not r:
            r = _adotar_historico(c, historico.get(achou[0].id, []), achou[1])
            if r:
                historico[achou[0].id].remove(r)
                por_comissao[c.id] = r
                religados += 1
        if not achou and c.data < inicio:
            continue  # nome sem cadastro em comissão antiga: só histórico
        if achou and not r and c.data < corte.get(achou[0].id, inicio):
            continue  # período coberto pelo histórico do parceiro (ou anterior ao controle): não gera repasse
        if not achou:
            t = norm(c.parceiro)
            if t not in produtoras and not _NAO_NOME.search(t) and not inativo(c.parceiro):
                s = sem_cadastro.setdefault(t, {"texto": t, "linhas": 0, "bruta": Decimal("0")})
                s["linhas"] += 1
                s["bruta"] += c.bruta or 0
            if r and r.situacao != "quitado" and not r.manual:
                db.delete(r)  # parceiro tirado da comissão
                apagados.add(r.id)
                removidos += 1
            continue
        p, regra = achou
        ref = _do_encerrado(c, p.id, encerrados) if encerrados else None
        # combinado da planilha encerrado: a parcela cheia (metade ou mais da bruta da planilha) já foi paga por ela
        # (JC BOMBAS 4.878,53 em 24/03 = a 03/03 paga em 27/03); as pequenas seguintes (2,5% vitalício) só são do
        # parceiro se o usuário disse na Central
        if ref is not None and (c.bruta >= ref / 2 or (c.id not in confirmados and _chave_continua(c) not in sempre)):
            if r and not r.manual and (r.situacao != "quitado" or r.pago_auto):
                db.delete(r)  # já pago pela planilha (parcelas N/M completas); o resto não é do parceiro
                apagados.add(r.id)
                removidos += 1
            continue
        if com_acordo and _cota_com_acordo(c, p.id, com_acordo):
            if r and r.situacao != "quitado" and not r.manual:
                db.delete(r)  # o parceiro recebe o valor fixo do acordo, não a % dessa cota
                apagados.add(r.id)
                removidos += 1
            continue
        if not r:
            r = RepasseParceiro(entidade_id=eid, parceiro_id=p.id, comissao_id=c.id, tipo="comissao", origem="sistema",
                                situacao="pendente", manual=False)
            db.add(r)
            novos += 1
        r.comissao_hash = c.hash
        r.data, r.seguradora, r.ramo, r.cliente = c.data, c.seguradora, c.ramo_detalhe or c.ramo, c.cliente
        nova = c.parcela_texto or (str(c.parcela) if c.parcela else None)
        if nova or r.origem != "planilha":  # a linha da planilha guarda o '02/03' dela se a base não diz a parcela
            r.parcela = nova
        if r.situacao != "quitado" and not r.manual:
            r.parceiro_id, r.bruta = p.id, c.bruta
            _aplicar_regra(r, regra)
    # parceiro "só registro" (indicação sem comissão: aparece, sem conta a pagar): nada dele fica pendente,
    # nem o que veio da planilha ou foi lançado à mão
    so_registro = {p.id for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid, Parceiro.repassa.is_(False)))}
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid,
                                                      RepasseParceiro.situacao.in_(("pendente", "aguardando")),
                                                      RepasseParceiro.parceiro_id.in_(so_registro))):
        r.situacao = "sem_repasse"
    # comissão antiga (antes do histórico/controle do parceiro): vira só histórico; repasse automático pendente sai
    for r in existentes:
        if (r.data < corte.get(r.parceiro_id, inicio) and r.origem == "sistema" and r.situacao != "quitado"
                and not r.manual and r.id not in apagados):
            db.delete(r)
            apagados.add(r.id)
            removidos += 1
    # comissão apagada e não reimportada: pendente sai; quitado fica (é histórico de pagamento)
    for lst in orfaos.values():
        for r in lst:
            if r.situacao != "quitado" and not r.manual and r.origem == "sistema" and r.id not in apagados:
                db.delete(r)
                removidos += 1
    db.flush()
    pag = abater_pagamentos(db, eid)
    return {"novos": novos, "religados": religados, "removidos": removidos, "inicio_regras": inicio,
            "pagamentos": pag,
            "sem_cadastro": sorted(({**s, "bruta": float(s["bruta"])} for s in _sugerir(db, eid, sem_cadastro, parceiros)),
                                   key=lambda s: -s["linhas"])}


def _sugerir(db, eid: int, sem_cadastro: dict, parceiros) -> list[dict]:
    """Nome sem cadastro que provavelmente é de um parceiro: apelido curto que começa o nome (MANU → MANUELA) ou
    nome do próprio parceiro como cliente da cota dele (consórcio do parceiro)."""
    clientes = defaultdict(set)
    for a in db.scalars(select(AcordoParceiro).where(AcordoParceiro.entidade_id == eid)):
        clientes[a.parceiro_id] |= set(_nome_chave(a.cliente).split())
    out = []
    for item in sem_cadastro.values():
        palavras = item["texto"].split()
        cands = set()
        for p in parceiros:
            nomes = [a for a, _r in _apelidos(p) if " " not in a and len(a) >= 4]
            if palavras and any(palavras[0].startswith(n) for n in nomes):
                cands.add(p.id)
            elif palavras and len(palavras[0]) >= 4 and palavras[0] in clientes[p.id]:
                cands.add(p.id)
        out.append({**item, "sugestao": next(iter(cands)) if len(cands) == 1 else None})
    return out


# ------------------------------------------------------------------------------------------------ acordos fixos

_GC = re.compile(r"([A-Z]*)\s*0*(\d+)\s*/\s*0*(\d+)")
# começo do CLIENTE do consórcio na base: 'I0512/211 - 5ª - ', 'I0512|211 - ', 'I0442 -25 - 6º - ', 'AF462/ 79- '
_GC_CLIENTE = re.compile(r"^\s*([A-Z]*)\s*0*(\d+)\s*[/|\-]\s*0*(\d+)")


def grupo_cota(texto: str | None) -> tuple[str, int, int] | None:
    """'I0572/136', 'I0442 /25', 'AF418/324' -> (letras, grupo, cota); também no começo do CLIENTE do consórcio."""
    m = _GC.search(norm(texto))
    return (m[1], int(m[2]), int(m[3])) if m else None


def _gc_do_cliente(texto: str | None) -> tuple[str, int, int] | None:
    m = _GC_CLIENTE.match(norm(texto))
    return (m[1], int(m[2]), int(m[3])) if m else grupo_cota(texto)


def _gc_bate(a, b) -> bool:
    return bool(a and b and a[1:] == b[1:] and (not a[0] or not b[0] or a[0] == b[0]))


def _gc_acordo(a: AcordoParceiro):
    return grupo_cota(f"{a.grupo}/{a.cota}") if a.grupo and a.cota else None


def _gc_comissao(c) -> tuple | None:
    if cat_ramo(c.ramo) != "CONSORCIO":
        return None
    return grupo_cota(c.apolice) or _gc_do_cliente(c.cliente)


def _cota_com_acordo(c, pid: int, com_acordo: list) -> bool:
    gc = _gc_comissao(c)
    return bool(gc) and any(p == pid and _gc_bate(g, gc) for p, g in com_acordo)


def mais_meses(d: date, n: int) -> date:
    import calendar

    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _parcela_num(c) -> int | None:
    m = re.match(r"\s*(\d+)", c.parcela_texto or "") or re.search(r"-\s*(\d+)\s*[ªº°]", c.cliente or "")
    return int(m[1]) if m else (c.parcela or None)


def _cliente_limpo(t: str | None) -> str | None:
    return re.sub(r"^\s*[A-Z]*\d+\s*[/|\-]\s*\d+\s*-?\s*(\d+\s*\S?\s*-\s*)?", "", t or "").strip()[:200] or None


def _consorcios(db, eid: int) -> list[tuple[tuple, Comissao]]:
    out = []
    for c in db.scalars(select(Comissao).where(Comissao.entidade_id == eid, Comissao.bruta > 0, or_(
            Comissao.ramo.ilike("%CONSORCIO%"), Comissao.ramo.ilike("%CONSÓRCIO%")))):
        gc = _gc_comissao(c)
        if gc:
            out.append((gc, c))
    return out


def _texto_gc(c) -> str | None:
    m = re.search(r"([A-Z]*\d+)\s*/\s*(\d+)", norm(c.apolice)) or re.match(r"\s*([A-Z]*\d+)\s*[/|\-]\s*(\d+)", norm(c.cliente)) \
        or re.search(r"([A-Z]*\d+)\s*/\s*(\d+)", norm(c.cliente))
    return f"{m[1]}/{m[2]}" if m else None


def _cotas_da_base(db, eid: int, acordos, cons) -> None:
    """Grupo/cota de cada consórcio dos parceiros conforme a base: acordo sem grupo/cota (ou com um que a base não
    conhece) pega o do cliente quando ele tem uma só cota; lançamento de consórcio mostra o grupo/cota."""
    por_cli: dict[str, dict[tuple, str]] = defaultdict(dict)
    for gc, c in cons:
        k = _nome_chave(c.cliente)
        if k:
            por_cli[k].setdefault(gc, _texto_gc(c))

    def cota_do(cliente) -> tuple[tuple, str] | None:
        k = _nome_chave(cliente)
        if not k:
            return None
        achados: dict[tuple, str] = {}
        for kc, gcs in por_cli.items():
            if nomes_batem(k, kc):
                achados.update(gcs)
        return next(iter(achados.items())) if len(achados) == 1 else None

    for a in acordos:
        gc = _gc_acordo(a)
        if gc and any(_gc_bate(g, gc) for g, _c in cons):
            continue
        achou = cota_do(a.cliente)
        if achou and achou[1]:
            a.grupo, a.cota = achou[1].split("/", 1)
    for a in acordos:  # o grupo/cota do acordo (planilha/cadastro) também identifica os lançamentos do cliente
        gc, k = _gc_acordo(a), _nome_chave(a.cliente)
        if gc and k:
            por_cli[k].setdefault(gc, f"{a.grupo}/{a.cota}")
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid)):
        if not (r.tipo in ("consorcio", "mensal", "indicacao") or cat_ramo(r.ramo) == "CONSORCIO"):
            continue
        if any(re.search(r"[A-Z]*\d{3,}\s*/\s*\d+", norm(x)) for x in (r.parcela, r.cliente)):
            continue  # já mostra (3/12 é parcela, não cota)
        achou = cota_do(r.cliente)
        if achou and achou[1]:
            r.parcela = f"{achou[1]} · {r.parcela}"[:60] if r.parcela else achou[1]


def _parcelas(a: AcordoParceiro, cons) -> dict[int, Comissao]:
    """Parcelas do grupo/cota já recebidas na base (nº da parcela do extrato; sem nº, a ordem)."""
    gc = _gc_acordo(a)
    if not gc:
        return {}
    out: dict[int, Comissao] = {}
    lst = sorted((c for g, c in cons if _gc_bate(g, gc)), key=lambda c: (c.data, c.id))
    for i, c in enumerate(lst, 1):
        out.setdefault(_parcela_num(c) or i, c)
    return out


def _desejados(a: AcordoParceiro, parc: dict, hoje: date, inicio_reg: date) -> dict[int, tuple[date, str]]:
    """seq -> (data, situação) que o acordo deve ter hoje."""
    pagos = {int(x) for x in a.pagos or []}  # já resolvidas fora do sistema (planilha): não geram lançamento
    if a.tipo == "indicacao":
        if 0 in pagos:
            return {}
        if a.condicao == "imediato":
            due = a.inicio
        elif a.condicao == "mes_seguinte":
            due = mais_meses(a.inicio, 1).replace(day=1)
        else:
            due = next((c.data for n, c in sorted(parc.items()) if n >= (a.parcela_n or 1)), None)
        if a.origem == "base" and due and due < inicio_reg.replace(day=1):
            return {}  # indicação anterior ao controle dos parceiros: já resolvida fora do sistema
        if due and due <= hoje:
            return {0: (due, "pendente")}
        return {0: (due or a.inicio, "aguardando")}
    itens: dict[int, date] = {}
    if a.condicao == "por_parcela" or a.origem == "planilha" and pagos and parc:
        # planilha com a base do grupo/cota: parcela em aberto só depois que a comissão dela foi recebida
        itens = {n: c.data for n, c in parc.items() if n >= 1}
    else:
        k = 1
        while (not a.meses or k <= a.meses) and mais_meses(a.inicio, k - 1).replace(day=1) <= hoje:
            itens[k] = mais_meses(a.inicio, k - 1)
            k += 1
    corte = inicio_reg.replace(day=1)
    out = {}
    for n, d in itens.items():
        if a.meses and n > a.meses or n in pagos:
            continue
        if a.origem in ("planilha", "base") and not pagos and d.replace(day=1) < corte:
            continue  # antes do sistema, sem as marcas PG: o que valia está na planilha
        out[n] = (d, "pendente")  # parcela sem PG no resumo do consórcio: em aberto
    return out


_DUP = "Repetida na planilha: mesma parcela em aberto do consórcio"


_VALOR_TXT = re.compile(r"(?<![\d/,.%])(\d{1,3}(?:\.\d{3})*(?:,\d{2})?)(?![\d/%,])")


def _valor_escrito(c) -> Decimal | None:
    """Valor fixo escrito na base junto do parceiro: 'NATHALIA 250,00', OBS '250', 'PASSAR 250,00 PARA O VINI'."""
    for t in (norm(c.parceiro), norm(c.observacao)):
        if not t or "/" in t or "%" in t:
            continue  # '30/01' é data; '50%' é regra de %
        m = _VALOR_TXT.search(t)
        if m:
            v = Decimal(m[1].replace(".", "").replace(",", "."))
            if v >= 10:
                return v
    return None


def _primeiro_nome(cliente: str | None) -> str | None:
    """Como a conta cita a cota: 'MAYRON', 'ANA CAROLINA' (nome curto vai com o segundo)."""
    ws = [w for w in norm(_cliente_limpo(cliente) or cliente or "").split() if w.isalpha()]
    if not ws:
        return None
    return ws[0] if len(ws[0]) >= 4 or len(ws) == 1 else f"{ws[0]} {ws[1]}"


def _derivar_acordos(db: Session, eid: int, cons) -> int:
    """Consórcio da base com PARCEIRO preenchido vira acordo fixo sozinho (sem reimportar a planilha): grupo/cota e
    cliente da base; valor = o que a planilha já repassava ao parceiro por aquele cliente, senão o que sobra das contas
    pagas que citam a cota ('COTA MAYRON E ANA CAROLINA'), senão o valor escrito na base (indicação). Sem valor: fica
    na % como antes."""
    parceiros = db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid, Parceiro.ativo.is_(True))).all()
    if not parceiros or not cons:
        return 0
    casar = Casador(parceiros)
    produtoras = _indicacoes_das_produtoras(db, eid) | set(_produtoras(db, eid)[0])
    acordos = db.scalars(select(AcordoParceiro).where(AcordoParceiro.entidade_id == eid)).all()
    grupos: dict[tuple, dict] = {}
    for gc, c in sorted(cons, key=lambda x: (x[1].data, x[1].id)):
        if not c.parceiro or norm(c.parceiro) in produtoras:
            continue
        achou = casar(c.parceiro)
        if not achou:
            continue
        p = achou[0]
        g = grupos.setdefault((p.id, gc[1], gc[2]), {"p": p, "gc": gc, "cs": [], "texto": _texto_gc(c)})
        g["cs"].append(c)
    if not grupos:
        return 0

    def tem_acordo(pid, gc, k) -> AcordoParceiro | None:
        for a in acordos:
            if a.parceiro_id != pid:
                continue
            ga = _gc_acordo(a)
            if ga and _gc_bate(ga, gc):
                return a
            # planilha/cadastro sem a cota (ou com uma que a base não tem): o nome do cliente identifica
            if k and a.cliente and nomes_batem(k, _nome_chave(a.cliente)) and not (ga and any(_gc_bate(ga, x) for x, _c in cons)):
                return a
        return None

    pend = []
    for (pid, _g, _c), g in grupos.items():
        g["cliente"] = _cliente_limpo(g["cs"][0].cliente)
        g["k"] = _nome_chave(g["cliente"])
        a = tem_acordo(pid, g["gc"], g["k"])
        if not a or a.origem == "base":  # o da base (não editado) se atualiza com as contas novas
            g["acordo"] = a
            pend.append(g)
    if not pend:
        return 0
    # valor pelo que a planilha já lançava para o parceiro por esse cliente (o mais comum)
    linhas = db.scalars(select(RepasseParceiro).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.origem.in_(("planilha", "manual")),
        RepasseParceiro.comissao_id.is_(None), RepasseParceiro.valor > 0)).all()
    for g in pend:
        g["tipo"], g["meses"], g["fim"] = "mensal", None, None
        if g["acordo"]:
            g["tipo"], g["valor"] = g["acordo"].tipo, g["acordo"].valor
            continue
        g["valor"] = next((x for x in map(_valor_escrito, g["cs"]) if x), None)
        if g["valor"]:
            g["tipo"] = "indicacao"  # valor escrito na base junto do parceiro: indicação
            continue
        vs = Counter(r.valor for r in linhas if r.parceiro_id == g["p"].id and g["k"]
                     and nomes_batem(g["k"], _nome_chave(r.cliente)))
        g["valor"] = vs.most_common(1)[0][0] if vs else None
    # conta paga que cita as cotas: 'PARCEIRO HUGO 5/12 E 3/12 COTA MAYRON E ANA CAROLINA' = 708,33
    conhecidos: dict[int, list[tuple[str, Decimal]]] = defaultdict(list)
    for a in acordos:
        n = _primeiro_nome(a.cliente)
        if n and a.valor and a.origem != "base":
            conhecidos[a.parceiro_id].append((n, a.valor))
    for g in pend:
        n = _primeiro_nome(g["cliente"])
        g["nome"] = n
        if n and g["valor"]:
            conhecidos[g["p"].id].append((n, g["valor"]))
    faltam = [g for g in pend if not g["valor"] and g["nome"]]
    mensais = [g for g in pend if g["tipo"] == "mensal" and g["nome"]]
    if mensais:
        cats = dict(db.execute(select(Categoria.id, Categoria.nome).where(Categoria.entidade_id == eid)).all())
        cps = dict(db.execute(select(Contraparte.id, Contraparte.nome).where(Contraparte.entidade_id == eid)).all())
        sugest: dict[int, Counter] = defaultdict(Counter)
        citacoes: dict[int, list[tuple[date, set]]] = defaultdict(list)  # parceiro -> (data, cotas citadas)
        for t in db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
                Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR, Titulo.descricao.ilike("%COTA%"))):
            pg = _pagamento(t)
            p = parceiro_da_conta(t, parceiros, cats, cps) if pg else None
            if not p:
                continue
            antes, texto = norm(t.descricao).split("COTA", 1)
            # '05/05 E 07/12 COTA JESLISSA E DANILO': cada N/M é da cota citada na mesma ordem (M = total de parcelas)
            nomes = {n for n, _v in conhecidos[p.id]} | {g["nome"] for g in mensais if g["p"].id == p.id}
            ordem = sorted((texto.find(n), n) for n in nomes if _tem_nome(texto, n))
            citacoes[p.id].append((pg[1], {n for _pos, n in ordem}))
            pares = re.findall(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\d)", antes)
            if ordem and len(pares) == len(ordem):
                for (_pos, n), (_x, tot) in zip(ordem, pares):
                    for g in mensais:
                        if g["p"].id == p.id and g["nome"] == n and 0 < int(tot) <= 120:
                            g["meses"] = max(g["meses"] or 0, int(tot))
            citados = [g for g in faltam if g["p"].id == p.id and _tem_nome(texto, g["nome"])]
            if len(citados) != 1:
                continue
            outros = {n: v for n, v in conhecidos[p.id] if _tem_nome(texto, n) and n != citados[0]["nome"]}
            resto = pg[0] - sum(outros.values(), Decimal("0"))
            if resto > TOL:
                sugest[id(citados[0])][resto.quantize(Decimal("0.01"))] += 1
        for g in faltam:
            if sugest.get(id(g)):
                g["valor"] = sugest[id(g)].most_common(1)[0][0]
        # cota que some das contas enquanto o parceiro segue recebendo as outras: terminou no último pagamento dela
        # ('5/12 E 3/12 COTA MAYRON E ANA CAROLINA' em 06/03 e depois só 'COTA MAYRON': Ana fechou ali)
        for g in mensais:
            cit = citacoes.get(g["p"].id, [])
            ult = max((d for d, ns in cit if g["nome"] in ns), default=None)
            if ult and any(d > ult and ns and g["nome"] not in ns for d, ns in cit):
                nums = [_parcela_num(c) for gc2, c in cons if _gc_bate(gc2, g["gc"]) and c.data <= ult]
                if any(nums):
                    g["meses"] = max(n for n in nums if n)
    novos = 0
    for g in pend:
        a = g["acordo"]
        if a:
            if a.tipo == "mensal" and g["meses"] and a.meses != g["meses"]:
                a.meses = g["meses"]
            continue
        if not g["valor"]:
            continue  # sem como saber o valor: segue na % do parceiro
        grupo, cota = (g["texto"] or f"{g['gc'][0]}{g['gc'][1]}/{g['gc'][2]}").split("/", 1)
        db.add(AcordoParceiro(entidade_id=eid, parceiro_id=g["p"].id, tipo=g["tipo"], grupo=grupo, cota=cota,
                              cliente=g["cliente"], valor=g["valor"], inicio=g["cs"][0].data, meses=g["meses"],
                              condicao="apos_parcela" if g["tipo"] == "indicacao" else "por_parcela", parcela_n=1,
                              pagos=[], origem="base", ativo=True,
                              observacao="Criado da base (grupo/cota e parceiro da comissão)"))
        novos += 1
    db.flush()
    return novos


def sincronizar_acordos(db: Session, eid: int, hoje: date, inicio_reg: date) -> list[tuple[int, tuple]]:
    """Gera os repasses dos acordos fixos (idempotente). Devolve [(parceiro, grupo/cota)] que não geram %."""
    acordos = db.scalars(select(AcordoParceiro).where(AcordoParceiro.entidade_id == eid)).all()
    rs = db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, or_(
        RepasseParceiro.acordo_id.is_not(None), RepasseParceiro.origem == "acordo"))).all()
    for r in rs:  # acordo apagado: o que não foi pago sai
        if r.acordo_id is None and r.situacao != "quitado" and not r.manual:
            db.delete(r)
    cons = _consorcios(db, eid)
    if _derivar_acordos(db, eid, cons):
        acordos = db.scalars(select(AcordoParceiro).where(AcordoParceiro.entidade_id == eid)).all()
    _cotas_da_base(db, eid, acordos, cons)
    if not acordos:
        db.flush()
        return []
    por: dict[int, dict[int, RepasseParceiro]] = defaultdict(dict)
    for r in rs:
        if r.acordo_id and r.origem != "conta":
            if r.seq in por[r.acordo_id] and r.situacao != "quitado" and r.origem == "acordo":
                db.delete(r)  # duplicado
                continue
            por[r.acordo_id][r.seq] = r
    pagos_pct = set(db.execute(select(RepasseParceiro.parceiro_id, RepasseParceiro.comissao_id).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.situacao == "quitado", RepasseParceiro.comissao_id.is_not(None))).all())
    soltos = None  # linhas da planilha/manuais do mesmo cliente no mês (adota em vez de duplicar)
    com_acordo = []
    for a in acordos:
        meus = por.get(a.id, {})
        gc = _gc_acordo(a)
        if gc and a.ativo:
            com_acordo.append((a.parceiro_id, gc))
        if not a.ativo:
            for r in meus.values():
                if r.situacao != "quitado" and not r.manual:
                    db.delete(r) if r.origem == "acordo" else setattr(r, "acordo_id", None)
            continue
        parc = _parcelas(a, cons)
        base = next(iter(parc.values()), None)
        cliente = a.cliente or (_cliente_limpo(base.cliente) if base else None)
        desejo = _desejados(a, parc, hoje, inicio_reg)
        if a.tipo == "mensal":  # parcela já paga pela % (antes do acordo existir): não cobra de novo
            desejo = {n: v for n, v in desejo.items() if not (parc.get(n) and (a.parceiro_id, parc[n].id) in pagos_pct)}
        elif desejo and any((a.parceiro_id, c.id) in pagos_pct for c in parc.values()):
            desejo = {}
        pagos_a = bool(a.pagos)
        if soltos is None:
            soltos = [x for x in db.scalars(select(RepasseParceiro).where(
                RepasseParceiro.entidade_id == eid, RepasseParceiro.acordo_id.is_(None),
                RepasseParceiro.origem.in_(("planilha", "manual")), RepasseParceiro.comissao_id.is_(None)))]
        k = _nome_chave(cliente)
        if pagos_a and k:
            # resumo com PG: as linhas da tabela mensal se redistribuem a cada vez (idempotente)
            for seq, r in list(meus.items()):
                if r.origem != "acordo" and r.situacao in ("quitado", "pendente", "sem_repasse"):
                    r.acordo_id, r.seq = None, None
                    meus.pop(seq)
                    soltos.append(r)
            meus_soltos = [x for x in soltos if x.parceiro_id == a.parceiro_id and nomes_batem(k, _nome_chave(x.cliente))]
            for x in meus_soltos:
                if x.situacao == "sem_repasse" and x.observacao == _DUP:
                    x.situacao, x.observacao = "pendente", None
            abertos = sorted((x for x in meus_soltos if x.situacao == "pendente" and x.origem == "planilha"),
                             key=lambda x: (x.data, x.id))
        usou_aberto = False
        for seq, (d, sit) in sorted(desejo.items()):
            r = meus.get(seq)
            if not r and a.tipo == "mensal" and k:
                if pagos_a:
                    # parcela em aberto = linha pendente da planilha do cliente (a mesma parcela se repete mês a mês);
                    # fica no mês em que a corretora recebeu a parcela (GISELE: a 11ª veio no extrato de 24/11, não em
                    # outubro); sem extrato dela, a mais antiga
                    rec = parc.get(seq)
                    r = next((x for x in abertos if rec and _mes(x.data) == _mes(rec.data)), abertos[0] if abertos else None)
                    if r:
                        abertos.remove(r)
                    usou_aberto = usou_aberto or r is not None
                else:
                    r = next((x for x in soltos if x.parceiro_id == a.parceiro_id and (x.data.year, x.data.month) == (d.year, d.month)
                              and nomes_batem(k, _nome_chave(x.cliente))), None)
                if r:
                    soltos.remove(r)
                    r.acordo_id, r.seq = a.id, seq
                    if r.origem == "planilha":  # mostra qual parcela está em aberto
                        r.parcela = _rotulo_parcela(a, seq)[:60]
                    meus[seq] = r
                    continue  # já lançado (planilha / à mão): vale como está
            if not r and a.tipo == "indicacao" and k:  # indicação já lançada na planilha / à mão
                r = next((x for x in soltos if x.parceiro_id == a.parceiro_id and x.valor == a.valor
                          and nomes_batem(k, _nome_chave(x.cliente))), None)
                if r:
                    soltos.remove(r)
                    r.acordo_id, r.seq = a.id, seq
                    meus[seq] = r
                    continue
            novo = not r
            if novo:
                r = RepasseParceiro(entidade_id=eid, parceiro_id=a.parceiro_id, acordo_id=a.id, seq=seq, origem="acordo",
                                    manual=False, bruta=Decimal("0"), situacao=sit)
                db.add(r)
                meus[seq] = r
            elif r.origem != "acordo" or r.manual or r.situacao == "quitado":
                continue
            ref = parc.get(seq) if a.tipo == "mensal" else None
            r.parceiro_id, r.tipo, r.valor, r.data = a.parceiro_id, a.tipo, a.valor, d
            r.cliente = cliente
            r.seguradora = (ref or base).seguradora if (ref or base) else None
            r.ramo = "CONSÓRCIO" if gc else None
            cota = f"{a.grupo}/{a.cota}" if gc else ""
            r.parcela = (f"Indicação {cota}".strip() if a.tipo == "indicacao"
                         else f"{cota} · {seq}ª{'/' + str(a.meses) if a.meses else ''}".strip(" ·"))[:60]
            r.observacao = a.observacao
            if r.situacao != "sem_repasse":
                r.situacao = sit
        if pagos_a and k:
            # a 1ª em aberto é a parcela que está devendo (ex.: antes do início das regras, a regra não a gera)
            for x in abertos[0 if usou_aberto else 1:]:  # pendente repetida no mês seguinte: não soma de novo
                x.situacao, x.observacao = "sem_repasse", _DUP
        for seq, r in list(meus.items()):
            if seq not in desejo and r.situacao != "quitado" and not r.manual:
                db.delete(r) if r.origem == "acordo" else setattr(r, "acordo_id", None)
    db.flush()
    return com_acordo


def _acordo_linha(a: AcordoParceiro) -> dict:
    return {k: getattr(a, k) for k in ("id", "parceiro_id", "tipo", "grupo", "cota", "cliente", "valor", "inicio", "meses",
                                       "condicao", "parcela_n", "pagos", "origem", "observacao", "ativo")}


def acordos(db, eid: int, parceiro_id: int) -> list[dict]:
    rs = db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, RepasseParceiro.parceiro_id == parceiro_id,
                                                  RepasseParceiro.acordo_id.is_not(None))).all()
    out = []
    for a in db.scalars(select(AcordoParceiro).where(AcordoParceiro.entidade_id == eid, AcordoParceiro.parceiro_id == parceiro_id)
                        .order_by(AcordoParceiro.ativo.desc(), AcordoParceiro.inicio.desc())):
        lst = [r for r in rs if r.acordo_id == a.id]
        out.append({**_acordo_linha(a),
                    "pago": round(sum(_f(r.valor) for r in lst if r.situacao == "quitado"), 2),
                    "pendente": round(sum(_f(r.valor) for r in lst if r.situacao == "pendente"), 2),
                    "aguardando": round(sum(_f(r.valor) for r in lst if r.situacao == "aguardando"), 2),
                    "parcelas": len(lst),
                    "finalizado": bool(a.tipo == "mensal" and a.meses and set(range(1, a.meses + 1)) <= (
                        {int(x) for x in a.pagos or []} | {r.seq for r in lst if r.situacao == "quitado" and r.seq})
                        or a.tipo == "indicacao" and any(r.situacao == "quitado" for r in lst))})
    return out


def _inicio_consorcio(mtxt: str, ano: int | None, mes_bloco: int | None, n_pg: int, hoje: date) -> date:
    """MÊS do resumo do consórcio ('AGOSTO', 'OUTUBRO 2026'). Sem ano: o mais recente em que as parcelas
    marcadas PG já teriam acontecido (AGOSTO com 11 PG não pode ser agosto deste ano)."""
    m = re.match(r"([A-Z]+)\s*(?:DE\s*)?(20\d\d)?", mtxt or "")
    mes = (MESES.get(m[1]) if m else None) or mes_bloco or 1
    if m and m[2]:
        return date(int(m[2]), mes, 1)
    y = ano or hoje.year
    while y > 2000 and mais_meses(date(y, mes, 1), max(n_pg - 1, 0)) > hoje:
        y -= 1
    return date(y, mes, 1)


# ------------------------------------------------------------------------------------------------ contas a pagar

_CAT_REPASSE = re.compile(r"PARCEIR|REPASSE|COMISS|INDICA")
# a seguradora pagou à corretora a parte do parceiro (ALEF: "70% ADESÃO PAGA PARA A CONTA ERRADA") e ela repassou
# o valor inteiro: não é comissão da base, vira lançamento avulso pago por essa conta
_PASSOU_DIRETO = re.compile(r"CONTA ERRADA|PAG[OA] (?:A|PARA A|NA) CORRETORA|REPASSE INTEGRAL|VALOR INTEGRAL")
_OBS_PASSOU = "Repasse integral: a seguradora pagou à corretora a parte do parceiro"
_OBS_ANTES = "Comissões anteriores ao histórico da planilha (pago antes do 1º pagamento registrado)"
_NAO_REPASSE = re.compile(r"REEMBOLS|\bUBER\b|SALARI|ADIANTAMENT|COMBUSTIV|GASOLINA|PASSAGE|DIARIA|ALIMENTAC|TREINAMENT")
TOL = Decimal("0.05")
# pago a menos que a planilha marcou como pago no dia (FABI: R$ 200 por R$ 205,35): até 5% / R$ 20; a falta é coberta
# por pagamentos a mais pequenos nos 30 dias seguintes (R$ 2,56 em 13/11) e pela linha "DIFERENÇA DE PAGAMENTO"
FALTA_PCT, FALTA_MAX, FALTA_DIAS = Decimal("0.05"), Decimal("20"), 30


def _mes(d: date) -> tuple[int, int]:
    return d.year, d.month


def _paga_no_mes_seguinte(rs) -> set[int]:
    """Parceiros cujo histórico recente (planilha / marcado à mão: os 20 últimos pagamentos) mostra o repasse no mês
    seguinte ao da comissão. Recente porque o costume muda (Brenda pagava no mês; hoje, todo dia 10 do mês seguinte)."""
    por: dict[int, list] = defaultdict(list)
    for r in rs:
        if r.situacao == "quitado" and r.pago_em and not r.pago_auto and r.origem in ("planilha", "manual") and r.data:
            por[r.parceiro_id].append(r)
    out = set()
    for pid, lst in por.items():
        ult = sorted(lst, key=lambda r: (r.pago_em, r.id))[-20:]
        if len(ult) >= 5 and sum(_mes(r.pago_em) > _mes(r.data) for r in ult) >= 0.8 * len(ult):
            out.add(pid)
    return out


_CITA = re.compile(r"(?<!\d)0*(\d{1,2})\s*/\s*0*(\d{1,2})(?!\d)\s+([A-Z][A-Z0-9 .&]*?)(?=\s+E\s+\d|\s*$)")


def _citados_na_conta(t, livres: list, resta: Decimal) -> list:
    """'PARCEIRO RAMON 02/03 JC BOMBAS E 03/03 CM COMERCIO': cada 'N/M CLIENTE' é uma linha do parceiro com essa
    parcela e esse cliente (pago ou em aberto). Vale quando todas são achadas e a soma fecha o valor."""
    out = []
    for n, tot, nome in _CITA.findall(norm(t.descricao)):
        k = _nome_chave(nome)
        if not k:
            return []
        achou = None
        for r in livres:
            m = _NM.match(r.parcela or "")
            if r not in out and m and (int(m[1]), int(m[2])) == (int(n), int(tot)) and (
                    nomes_batem(k, _nome_chave(r.cliente)) or norm(r.cliente).startswith(norm(nome))):
                achou = r
                break
        if not achou:
            return []
        out.append(achou)
    if not out or abs(sum((r.valor for r in out), Decimal("0")) - resta) > Decimal("1"):
        return []
    d = _pagamento(t)[1]
    for r in out:
        if r.situacao != "quitado":
            r.situacao, r.pago_em, r.pago_auto = "quitado", d, True
    return out


def _unico_grupo(rs: list, alvo: Decimal, maximo: int = 14) -> list:
    """O grupo de linhas que soma exatamente o valor, se for o único possível (na dúvida, nenhum)."""
    if not 1 < len(rs) <= maximo:
        return []
    achados = []
    for n in range(1, len(rs)):
        for comb in combinations(rs, n):
            if abs(sum(r.valor for r in comb) - alvo) <= TOL:
                achados.append(list(comb))
                if len(achados) > 1:
                    return []
    return achados[0] if achados else []


def _unico_proximo(rs: list, alvo: Decimal, tol: Decimal = Decimal("1"), maximo: int = 16) -> list:
    """O único grupo (qualquer tamanho) que soma o valor com diferença até `tol`; dois ou mais possíveis: nenhum."""
    if not rs or len(rs) > maximo:
        return []
    achado = None
    for n in range(1, len(rs) + 1):
        for comb in combinations(rs, n):
            if abs(sum(r.valor for r in comb) - alvo) <= tol:
                if achado:
                    return []
                achado = list(comb)
    return achado or []


def _primeiro_grupo(rs: list, alvo: Decimal, maximo: int = 16) -> list:
    if not rs or len(rs) > maximo:
        return []
    for n in range(1, len(rs) + 1):
        for comb in combinations(rs, n):
            if abs(sum(r.valor for r in comb) - alvo) <= TOL:
                return list(comb)
    return []


def _grupo_em_varias_contas(contas: list, por_parc: dict, usado: dict) -> None:
    """A planilha dá um grupo como pago num dia, mas foi pago em dois ou mais Pix (ex.: 3.304,99 em 11/09 = 1.621,09
    em 11/09 + 1.683,89 em 15/09). Quando só um conjunto de Pix do parceiro (até 7 dias depois) fecha o grupo, cada Pix
    fica com as comissões que fecham o seu valor."""
    por_p: dict[int, list] = defaultdict(list)
    for d, _i, t, p, pago in contas:
        por_p[p.id].append((d, t, pago))
    for pid, cs in por_p.items():
        pago_de = {t.id: pago for _d, t, pago in cs}
        ja: dict[date, list] = defaultdict(list)  # grupo já dividido entre vários Pix numa rodada anterior
        for r in por_parc.get(pid, []):
            if r.titulo_id in pago_de and r.situacao == "quitado" and r.pago_em:
                ja[r.pago_em].append(r)
        for g in ja.values():
            tids = {r.titulo_id for r in g}
            if len(tids) > 1 and abs(sum(r.valor for r in g) - sum(pago_de[t] for t in tids)) <= TOL:
                for t in tids:
                    usado[t] = pago_de[t]
        livres = [r for r in por_parc.get(pid, []) if not r.titulo_id and r.situacao == "quitado" and r.pago_em]
        dias: dict[date, list] = defaultdict(list)
        for r in livres:
            dias[r.pago_em].append(r)
        for dia, grupo in sorted(dias.items()):
            total = sum(r.valor for r in grupo)
            perto = sorted(((d, t, pago) for d, t, pago in cs if not usado[t.id] and -3 <= (d - dia).days <= 7), key=lambda x: (x[0], x[1].id))
            achados = [comb for n in range(2, min(5, len(perto)) + 1) for comb in combinations(perto, n)
                       if abs(sum(x[2] for x in comb) - total) <= TOL]
            if len(achados) != 1:
                continue
            resto, plano = sorted(grupo, key=lambda r: (r.data, r.id)), []
            for _d, t, pago in achados[0][:-1]:
                g = _primeiro_grupo(resto, pago)
                if not g:
                    break
                plano.append((t, g))
                resto = [r for r in resto if r not in g]
            else:
                plano.append((achados[0][-1][1], resto))
                for t, g in plano:
                    for r in g:
                        r.titulo_id = t.id
                    usado[t.id] += sum(r.valor for r in g)
                continue
            # os Pix não seguem a divisão por comissão (ex.: 1.621,09 + 1.683,89), mas juntos pagam o grupo:
            # as comissões vão em ordem para cada Pix e todos ficam explicados
            resto = sorted(grupo, key=lambda r: (r.data, r.id))
            if len(resto) < len(achados[0]):
                continue
            for i, (_d, t, pago) in enumerate(achados[0]):
                faltam = len(achados[0]) - i - 1  # Pix seguintes: cada um fica com ao menos uma comissão
                soma = Decimal("0")
                while resto and (not faltam or (soma < pago - TOL or not soma) and len(resto) > faltam):
                    r = resto.pop(0)
                    r.titulo_id = t.id
                    soma += r.valor
                usado[t.id] += pago


def _quitados_do_pagamento(livres: list, d: date, resta: Decimal) -> list:
    """Quitados (planilha / à mão) que formam este pagamento: os do mesmo dia; senão, dias próximos (até 7) somados
    do mais perto para o mais longe, parando quando fecha o valor."""
    por_dia: dict[date, list] = defaultdict(list)
    for r in livres:
        if r.situacao == "quitado" and r.pago_em and abs((r.pago_em - d).days) <= 7:
            por_dia[r.pago_em].append(r)
    dias = sorted(por_dia, key=lambda x: (abs((x - d).days), x))
    for x in dias:  # um dia só
        if abs(sum(r.valor for r in por_dia[x]) - resta) <= Decimal("1"):
            return por_dia[x]
    for x in dias:  # parte do dia (dois Pix no mesmo dia): só se um único grupo fecha o valor exato
        g = _unico_grupo(por_dia[x], resta)
        if g:
            return g
    acum: list = []
    for x in dias:
        acum += por_dia[x]
        if abs(sum(r.valor for r in acum) - resta) <= Decimal("1"):
            return acum
    return []


def _pagamento(t: Titulo) -> tuple[Decimal, date] | None:
    """Quanto da conta já saiu e quando (última baixa; conta marcada paga sem baixa: vencimento)."""
    if t.status == StatusTitulo.CANCELADO:
        return None
    if t.baixas:
        return sum((b.valor for b in t.baixas), Decimal("0")), max(b.data for b in t.baixas)
    if t.status == StatusTitulo.PAGO:
        return t.valor - (t.desconto or 0), t.vencimento
    return None


def _tem_nome(texto: str, apelido: str) -> bool:
    return bool(apelido) and (len(apelido) >= 4 or " " in apelido) and re.search(rf"(?<![A-Z]){re.escape(apelido)}(?![A-Z])", texto) is not None


def parceiro_da_conta(t: Titulo, parceiros: list[Parceiro], cats: dict[int, str], contrapartes: dict[int, str]) -> Parceiro | None:
    """Conta a pagar de repasse a parceiro: contraparte ligada ao parceiro, ou nome do parceiro na descrição/
    contraparte de uma conta de repasse/comissão (categoria ou texto)."""
    if _NAO_REPASSE.search(norm(t.descricao)):
        return None  # reembolso (uber do treinamento), salário, adiantamento: não é comissão
    cat = norm(cats.get(t.categoria_id, ""))
    if cat and not _CAT_REPASSE.search(cat):
        return None  # categoria de despesa (SARAH: fone do escritório em Materiais de Escritório): reembolso, não repasse
    por_cp = [p for p in parceiros if p.contraparte_id and p.contraparte_id == t.contraparte_id]
    if len(por_cp) == 1:
        return por_cp[0]
    texto = norm(f"{t.descricao} {contrapartes.get(t.contraparte_id, '')}")
    if not (_CAT_REPASSE.search(norm(cats.get(t.categoria_id, ""))) or _CAT_REPASSE.search(texto)):
        return None
    achados = {p.id: p for p in parceiros for a, _r in _apelidos(p) if _tem_nome(texto, a)}
    return next(iter(achados.values())) if len(achados) == 1 else None


def _produtoras(db, eid: int) -> tuple[list[str], set[int], set[int]]:
    """Nomes, contrapartes e categorias das produtoras (FABIANA, GIOVANNA): a conta paga a elas (por volta do dia 20)
    é a comissão do plano delas, nunca repasse de parceiro."""
    nomes, cps, cats = set(), set(), set()
    for pl in db.scalars(select(PlanoComissao).where(PlanoComissao.entidade_id == eid)):
        nomes |= {norm(pl.produtor), norm(pl.nome), *(norm(a) for a in pl.aliases_indicacao or [])}
        cps |= {pl.contraparte_id} if pl.contraparte_id else set()
        cats |= {pl.categoria_id} if pl.categoria_id else set()
    nomes |= set(re.findall(r"[A-Z]{3,}", PRODUTORES_VALIDOS.pattern))
    return sorted(x for x in nomes if x), cps, cats


def _conta_da_produtora(t: Titulo, texto: str, prod: tuple) -> bool:
    nomes, cps, cats = prod
    # a categoria (Comissões de Vendedores) é a mesma dos parceiros: só contraparte ou nome identificam a produtora
    return t.contraparte_id in cps or any(_tem_nome(texto, n) for n in nomes)


def _abater_acordos(db, t: Titulo, d: date, p: Parceiro, resta: Decimal, acordos: list, rs: list, usado) -> int:
    from itertools import combinations_with_replacement

    vals = [a for a in acordos if a.valor and a.valor > 0][:16]
    escolha = None
    # a mesma cota pode vir mais de uma vez (HUGO: parcelas 3 e 4 da AF418 + parcela 2 da I0512 numa conta só);
    # só vale se uma única combinação fecha, com o menor número de parcelas
    for n in range(1, 5):
        fecham = {tuple(sorted(a.id for a in c)): c for c in combinations_with_replacement(vals, n)
                  if abs(sum(a.valor for a in c) - resta) <= TOL}
        if fecham:
            escolha = next(iter(fecham.values())) if len(fecham) == 1 else None
            break
    if not escolha:
        return 0
    n = 0
    for a in escolha:
        k = _nome_chave(a.cliente)
        livres = [r for r in rs if not r.titulo_id and r.situacao != "sem_repasse" and abs(r.valor - a.valor) <= TOL]
        # parcela em aberto do acordo (a mais antiga) ou linha da planilha do mesmo cliente perto da data
        cands = sorted((r for r in livres if r.acordo_id == a.id and r.situacao == "pendente" and r.data <= d + timedelta(days=31)),
                       key=lambda r: r.data)
        # linha que a planilha dá como paga em outro dia não é desta conta; comissão de mês seguinte ainda não foi
        # recebida pela corretora, não pode ser paga por ela (GISELE: a conta de 30/01 pegava a cota de março)
        cands += sorted((r for r in livres if abs((r.data - d).days) <= 45 and (r.acordo_id == a.id or (
            r.acordo_id is None and k and nomes_batem(k, _nome_chave(r.cliente))))
            and (abs((r.pago_em - d).days) <= 7 if r.situacao == "quitado" and r.pago_em else _mes(r.data) <= _mes(d))),
            key=lambda r: abs((r.data - d).days))
        if cands:
            r = cands[0]
            if r.situacao != "quitado":
                r.situacao, r.pago_em, r.pago_auto = "quitado", d, True
            r.titulo_id = t.id
        else:
            gc = f"{a.grupo}/{a.cota}" if a.grupo and a.cota else ""
            feitas = {r.seq for r in rs if r.acordo_id == a.id and r.seq}
            livres_seq = sorted({int(x) for x in a.pagos or []} - feitas)  # parcela PG da planilha que esta conta pagou
            seq = livres_seq[0] if livres_seq else None
            txt = f"{gc} · {seq}ª{'/' + str(a.meses) if a.meses else ''}" if seq else gc
            r = RepasseParceiro(entidade_id=t.entidade_id, parceiro_id=p.id, acordo_id=a.id, tipo=a.tipo, origem="conta",
                                cliente=a.cliente, data=d, valor=a.valor, bruta=Decimal("0"), manual=True, seq=seq,
                                ramo="CONSÓRCIO" if gc else None, parcela=f"{txt} · pago pela conta".strip(" ·")[:60],
                                situacao="quitado", pago_em=d, titulo_id=t.id, pago_auto=True)
            db.add(r)
            rs.append(r)
        usado[t.id] += r.valor
        n += 1
    return n


def _dica_sobra(t: Titulo, p: Parceiro, acordos: list) -> str | None:
    """Por que a conta não casou: ajuda a resolver sem adivinhar."""
    consorcio = re.search(r"COTA|CONSORC|\d+\s*/\s*12\b", norm(t.descricao))
    if consorcio and not acordos:
        return (f"Cita cota de consórcio, mas {p.nome} não tem acordo de consórcio: reimporte a planilha PARCEIROS "
                "(aba PARC. CONSÓRCIO) ou cadastre em Acordos fixos")
    if consorcio:
        vals = ", ".join(f"{a.cliente or a.grupo}: {a.valor}" for a in acordos[:6])
        return f"Os valores fixos de {p.nome} ({vals}) não fecham com o pago"
    return None


def registrar_sobra(db: Session, eid: int, titulo_id: int, observacao: str | None) -> RepasseParceiro | None:
    """Pagamento ao parceiro que não é comissão da base (ex.: a seguradora pagou à corretora a parte dele e ela só
    repassou; adiantamento): vira lançamento avulso pago por essa conta, no extrato do parceiro."""
    abater_pagamentos(db, eid)
    t = db.get(Titulo, titulo_id)
    pg = _pagamento(t) if t and t.entidade_id == eid else None
    if not pg:
        return None
    parceiros = db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)).all()
    cats = dict(db.execute(select(Categoria.id, Categoria.nome).where(Categoria.entidade_id == eid)).all())
    cps = dict(db.execute(select(Contraparte.id, Contraparte.nome).where(Contraparte.entidade_id == eid)).all())
    p = parceiro_da_conta(t, parceiros, cats, cps)
    usado = sum((r.valor for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.titulo_id == t.id))), Decimal("0"))
    resta = pg[0] - usado
    if not p or resta <= TOL:
        return None
    r = RepasseParceiro(entidade_id=eid, parceiro_id=p.id, tipo="avulso", origem="conta", manual=True, bruta=Decimal("0"),
                        cliente=(t.descricao or "")[:200], data=pg[1], valor=resta, situacao="quitado", pago_em=pg[1],
                        titulo_id=t.id, pago_auto=True, observacao=(observacao or "Pago fora da base de comissões")[:255])
    db.add(r)
    db.flush()
    return r


ANTES_MAX = 15  # dias: pago mais cedo que isso antes da comissão existir é engano de data na planilha


def _ccc(chave: str | None) -> bool:
    partes = (chave or "").split("|")
    return len(partes) > 1 and partes[1].strip().endswith("CCC")


def _pago_antes_da_comissao(rs) -> int:
    """Linha da planilha 'paga' muito antes da comissão (TRUST: SARAH de 10/11 com DATA PAG 09/10; a conta de 09/10
    fecha com as de setembro) ou num mês anterior ao dela (GISELE: cota de outubro 'paga' em 23/09; o parceiro só
    recebe depois que a corretora recebe a comissão): a data de pagamento está na linha errada. Volta a pendente (CCC sem pagamento: sem
    repasse, como na importação) e o abatimento acha a conta certa."""
    n = 0
    for r in rs:
        if (r.origem == "planilha" and r.situacao == "quitado" and not r.acordo_id and r.pago_em and r.data
                and ((r.data - r.pago_em).days > ANTES_MAX or (r.valor > 0 and _mes(r.pago_em) < _mes(r.data)))):
            r.situacao = "sem_repasse" if _ccc(r.chave_planilha) else "pendente"
            r.pago_em, r.titulo_id, r.pago_auto = None, None, False
            n += 1
    return n


_PARTE = re.compile(r"(?<![\d/])([1-9])\s*/\s*([2-6])(?![\d/])")


def _dividir_parcelados(db, eid: int, rs: list, titulos: dict, parceiros, cats, cps) -> list:
    """Repasse pago em partes (TRUST: 'OUTUBRO MUNDIAL CENTER 1/2' e '2/2', R$ 1.706,08 cada, de um repasse de
    R$ 3.412,16 que a planilha marca quitado): divide o repasse nas M partes; a parte k fica com a conta k/M (paga:
    quitada por ela; em aberto ou ainda sem conta: pendente). Só com um único repasse do parceiro que a conta cita
    (nome do cliente na descrição) e que vale M vezes a conta."""
    novos = []
    por_chave = {r.chave_planilha: r for r in rs if r.chave_planilha}
    for t in sorted(titulos.values(), key=lambda t: t.id):
        if t.status == StatusTitulo.CANCELADO:
            continue
        desc = norm(t.descricao)
        m = _PARTE.search(desc)
        if not m or int(m[1]) > int(m[2]):
            continue
        k, mm = int(m[1]), int(m[2])
        p = parceiro_da_conta(t, parceiros, cats, cps)
        if not p:
            continue
        palavras = set(desc.split())
        tol = Decimal("0.05") * mm

        def citado(r):
            ws = [w for w in _nome_chave(r.cliente).split() if len(w) > 2][:2]
            return bool(ws) and all(w in palavras for w in ws)

        raiz = [r for r in rs if r.parceiro_id == p.id and r.origem == "planilha" and not r.acordo_id
                and r.chave_planilha and "#" not in r.chave_planilha and r.situacao != "sem_repasse" and citado(r)]
        partes_de = {r.id: [por_chave.get(f"{r.chave_planilha}#{j}/{mm}") for j in range(2, mm + 1)] for r in raiz}
        cands = [r for r in raiz if (abs(r.valor - t.valor * mm) <= tol and not any(partes_de[r.id]))
                 or (any(partes_de[r.id]) and abs((r.valor if k == 1 else (partes_de[r.id][k - 2] or r).valor) - t.valor) <= TOL)]
        if len(cands) != 1:
            continue
        r = cands[0]
        if not any(partes_de[r.id]):  # divide: a raiz fica com a 1ª parte
            total, bruta = r.valor, r.bruta or Decimal("0")
            parte = (total / mm).quantize(C2, ROUND_HALF_UP)
            for j in range(2, mm + 1):
                x = RepasseParceiro(entidade_id=eid, parceiro_id=r.parceiro_id, tipo=r.tipo, origem="planilha",
                                    manual=True, chave_planilha=f"{r.chave_planilha}#{j}/{mm}"[:255], data=r.data,
                                    seguradora=r.seguradora, ramo=r.ramo, cliente=r.cliente,
                                    parcela=f"{r.parcela or ''} · parte {j}/{mm}".strip(" ·")[:60],
                                    bruta=(bruta / mm).quantize(C2, ROUND_HALF_UP), valor=parte, situacao="pendente")
                db.add(x)
                novos.append(x)
                por_chave[x.chave_planilha] = x
            r.valor = total - parte * (mm - 1)
            r.bruta = bruta - (bruta / mm).quantize(C2, ROUND_HALF_UP) * (mm - 1)
            r.situacao, r.pago_em, r.titulo_id, r.pago_auto = "pendente", None, None, False
            db.flush()
        alvo = r if k == 1 else por_chave[f"{r.chave_planilha}#{k}/{mm}"]
        pg = _pagamento(t)
        if pg and alvo.titulo_id in (None, t.id):
            alvo.situacao, alvo.pago_em, alvo.titulo_id, alvo.pago_auto = "quitado", pg[1], t.id, True
        elif not pg and alvo.titulo_id in (None, t.id) and alvo.situacao == "quitado" and alvo.pago_auto:
            alvo.situacao, alvo.pago_em, alvo.titulo_id, alvo.pago_auto = "pendente", None, None, False
    return novos


def abater_pagamentos(db: Session, eid: int) -> dict:
    """As contas a pagar já pagas ao parceiro quitam os repasses dele: primeiro reconhece os que já estavam
    quitados naquela data (planilha / marcados à mão); depois abate os pendentes mais antigos até o valor pago
    (de preferência fechando exato). Conta reaberta ou apagada devolve os repasses para pendente."""
    rs = db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid)).all()
    titulos = {t.id: t for t in db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
        Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR))}
    cats = dict(db.execute(select(Categoria.id, Categoria.nome).where(Categoria.entidade_id == eid)).all())
    cps = dict(db.execute(select(Contraparte.id, Contraparte.nome).where(Contraparte.entidade_id == eid)).all())
    prod = _produtoras(db, eid)
    desde = db.scalar(select(Entidade.parceiros_desde).where(Entidade.id == eid))
    fora = set()  # conta das produtoras / paga antes do controle começar: não é repasse
    for t in titulos.values():
        pg = _pagamento(t)
        if pg and (desde and pg[1] < desde or _conta_da_produtora(t, norm(f"{t.descricao} {cps.get(t.contraparte_id, '')}"), prod)):
            fora.add(t.id)
    parceiros = db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)).all()
    for p in parceiros:  # versão anterior pode ter aprendido a contraparte de uma produtora
        if p.contraparte_id and (p.contraparte_id in prod[1] or any(_tem_nome(norm(cps.get(p.contraparte_id, "")), n)
                                                                    for n in prod[0])):
            p.contraparte_id = None
    for tid in fora:
        titulos.pop(tid)
    desfeitos = 0
    vivos = []
    mes_seguinte = _paga_no_mes_seguinte(rs)
    for r in rs:
        t = titulos.get(r.titulo_id) if r.titulo_id else None
        pg_t = _pagamento(t) if t else None
        if r.pago_auto and pg_t and r.origem != "conta" and r.parceiro_id in mes_seguinte and _mes(r.data) >= _mes(pg_t[1]):
            r.situacao, r.pago_em, r.titulo_id, r.pago_auto = "pendente", None, None, False  # versão anterior
            desfeitos += 1
        if r.origem == "conta" and (not t or not _pagamento(t)):
            db.delete(r)  # parcela do acordo reconhecida por uma conta que reabriu/sumiu
            desfeitos += 1
            continue
        vivos.append(r)
        if (r.origem == "planilha" and r.titulo_id and pg_t and r.situacao == "quitado" and r.pago_em and not r.pago_auto
                and abs((pg_t[1] - r.pago_em).days) > 7):  # mesma folga de _quitados_do_pagamento
            # versão anterior ligou a linha à conta de outro dia (GISELE: março, pago em 27/03, na conta de 30/01)
            r.titulo_id = None
            desfeitos += 1
        if r.titulo_id and (not t or not _pagamento(t)):
            if r.pago_auto:
                r.situacao, r.pago_em = "pendente", None
                desfeitos += 1
            r.titulo_id, r.pago_auto = None, False
        elif r.pago_auto and not r.titulo_id:
            r.situacao, r.pago_em, r.pago_auto = "pendente", None, False
            desfeitos += 1
    rs = vivos
    por_conta: dict[int, list[RepasseParceiro]] = defaultdict(list)
    for r in rs:
        if r.titulo_id:
            por_conta[r.titulo_id].append(r)
    for tid, lst in por_conta.items():
        pg_t = _pagamento(titulos[tid]) if tid in titulos else None
        autos = [r for r in lst if r.pago_auto and r.origem != "conta" and not r.acordo_id]
        if pg_t and autos and abs(sum(r.valor for r in lst) - pg_t[0]) > TOL:
            for r in autos:  # versão anterior quitou pendentes sem o valor da conta fechar: volta a pendente
                r.situacao, r.pago_em, r.titulo_id, r.pago_auto = "pendente", None, None, False
                desfeitos += 1
    desfeitos += _pago_antes_da_comissao(rs)
    # parcela do acordo criada pela conta quando a linha da planilha daquele pagamento estava presa em outra conta:
    # com a linha solta, ela é o registro desse pagamento (não conta duas vezes)
    # (ou ligada à mesma conta: o pagamento contaria duas vezes)
    soltas = [r for r in rs if r.origem == "planilha" and not r.titulo_id and r.situacao == "quitado" and r.pago_em]
    for r in [r for r in rs if r.origem == "conta" and r.acordo_id and r.pago_auto and r.titulo_id and r.pago_em]:
        mesma = [x for x in rs if x.origem == "planilha" and x.titulo_id == r.titulo_id and x.situacao == "quitado" and x.pago_em]
        x = next((x for x in mesma + soltas if x.parceiro_id == r.parceiro_id and abs(x.valor - r.valor) <= TOL
                  and abs((x.pago_em - r.pago_em).days) <= 7
                  and (norm(r.cliente) == norm(x.cliente) or nomes_batem(_nome_chave(r.cliente), _nome_chave(x.cliente)))), None)
        if x:
            if x in soltas:
                soltas.remove(x)
            db.delete(r)
            rs.remove(r)
            desfeitos += 1
    rs += _dividir_parcelados(db, eid, rs, titulos, parceiros, cats, cps)
    acordos_p: dict[int, list[AcordoParceiro]] = defaultdict(list)
    for a in db.scalars(select(AcordoParceiro).where(AcordoParceiro.entidade_id == eid)):
        acordos_p[a.parceiro_id].append(a)
    usado: dict[int, Decimal] = defaultdict(Decimal)
    for r in rs:
        if r.titulo_id:
            usado[r.titulo_id] += r.valor
    por_parc: dict[int, list[RepasseParceiro]] = defaultdict(list)
    for r in rs:
        por_parc[r.parceiro_id].append(r)
    abatidos, sobras = 0, []
    # início do histórico de cada parceiro: 1º pagamento registrado na planilha PARCEIROS
    inicio_hist: dict[int, date] = {}
    for r in rs:
        if r.origem == "planilha" and r.pago_em and r.situacao == "quitado":
            inicio_hist[r.parceiro_id] = min(inicio_hist.get(r.parceiro_id, r.pago_em), r.pago_em)
    contas = []
    for t in titulos.values():
        pg = _pagamento(t)
        if not pg:
            continue
        p = parceiro_da_conta(t, parceiros, cats, cps)
        if p and p.repassa:
            contas.append((pg[1], t.id, t, p, pg[0]))
    _grupo_em_varias_contas(contas, por_parc, usado)
    faltas: dict[int, list] = defaultdict(list)  # parceiro -> [[data, quanto faltou pagar]]
    for d, _i, t, p, pago in sorted(contas, key=lambda x: (x[0], x[1])):
        if not p.contraparte_id and t.contraparte_id:
            p.contraparte_id = t.contraparte_id  # aprende: próximas contas dessa contraparte são do parceiro
        resta = pago - usado[t.id]
        if resta < -TOL and -resta <= min(FALTA_MAX, pago * FALTA_PCT):
            faltas[p.id].append([d, -resta])
        if resta <= TOL:
            continue
        livres = [r for r in por_parc[p.id] if not r.titulo_id and r.situacao != "sem_repasse"]
        # 1) já quitados por volta da data do pagamento (histórico da planilha, marcados à mão)
        perto = _citados_na_conta(t, livres, resta) or _quitados_do_pagamento(livres, d, resta)
        if perto:
            for r in perto:
                r.titulo_id = t.id
            usado[t.id] += sum(r.valor for r in perto)
            continue
        mesmo_dia = [r for r in livres if r.situacao == "quitado" and r.pago_em == d]
        soma_dia = sum((r.valor for r in mesmo_dia), Decimal("0"))
        if mesmo_dia and not usado[t.id] and resta < soma_dia - TOL and soma_dia - resta <= min(FALTA_MAX, pago * FALTA_PCT):
            for r in mesmo_dia:  # a planilha diz que foram pagos neste dia, com a conta um pouco menor: pago a menos
                r.titulo_id = t.id
            usado[t.id] += soma_dia
            faltas[p.id].append([d, soma_dia - resta])
            continue
        if mesmo_dia and soma_dia < resta:
            for r in mesmo_dia:  # a planilha diz que foram pagos neste dia: fazem parte desta conta
                r.titulo_id = t.id
            usado[t.id] += sum(r.valor for r in mesmo_dia)
            resta = pago - usado[t.id]
            livres = [r for r in livres if r not in mesmo_dia]
        # valor fecha com as parcelas fixas do parceiro (consórcio): vale antes de abater comissões soltas
        if acordos_p.get(p.id):
            abatidos += _abater_acordos(db, t, d, p, resta, acordos_p[p.id], por_parc[p.id], usado)
            resta = pago - usado[t.id]
            if resta <= TOL:
                continue
            livres = [r for r in por_parc[p.id] if not r.titulo_id and r.situacao != "sem_repasse"]
        # 2) pendentes até a data do pagamento, mais antigos primeiro
        # parceiro que recebe no mês seguinte (ex.: dia 10): o pagamento não quita comissão do próprio mês
        pend = sorted((r for r in livres if r.situacao in ("pendente", "aguardando") and r.data <= d and r.valor
                       and (p.id not in mes_seguinte or _mes(r.data) < _mes(d))),
                      key=lambda r: (r.situacao != "pendente", r.data, r.id))
        escolha, soma = [], Decimal("0")
        exato = None
        for r in pend:
            soma += r.valor
            escolha.append(r)
            if abs(soma - resta) <= TOL:
                exato = list(escolha)
                break
        if exato is None:
            escolha, soma = [], Decimal("0")
            for r in pend:
                if soma + r.valor > resta + TOL:
                    break
                escolha.append(r)
                soma += r.valor
        else:
            escolha, soma = exato, sum(r.valor for r in exato)
        if exato is None:
            # não fecha exato: só vale o único grupo de pendentes que fecha com diferença menor que R$ 1 (arredondamento
            # da planilha / tarifa); senão não adivinha quais foram pagos (fica como sobra para o usuário dizer)
            escolha = _unico_proximo(pend, resta)
            soma = sum((r.valor for r in escolha), Decimal("0"))
        for r in escolha:
            r.situacao, r.pago_em, r.titulo_id, r.pago_auto = "quitado", d, t.id, True
            abatidos += 1
        usado[t.id] += soma
        # 3) pagamento conjunto de valores fixos (ex.: R$ 212,50 + R$ 495,83 de duas cotas): reconhece as parcelas
        if pago - usado[t.id] > TOL and acordos_p.get(p.id):
            abatidos += _abater_acordos(db, t, d, p, pago - usado[t.id], acordos_p[p.id], por_parc[p.id], usado)
        ini = inicio_hist.get(p.id)
        if (usado[t.id] <= TOL and ini and d < ini - timedelta(days=ANTES_MAX)
                and not any(r.origem == "planilha" and r.pago_em and not r.titulo_id and abs((r.pago_em - d).days) <= ANTES_MAX
                            for r in por_parc[p.id])):
            # pago antes do histórico começar (LORENA 120,76 em 20/01; 1º pagamento na planilha em 02/04): comissões de
            # antes de 2026 / sem detalhe; fica no histórico sem ligar a comissão da base
            r = RepasseParceiro(entidade_id=eid, parceiro_id=p.id, tipo="avulso", origem="conta", manual=True,
                                bruta=Decimal("0"), cliente=(t.descricao or "")[:200], data=d, valor=pago,
                                situacao="quitado", pago_em=d, titulo_id=t.id, pago_auto=True, observacao=_OBS_ANTES)
            db.add(r)
            por_parc[p.id].append(r)
            usado[t.id] = pago
        if pago - usado[t.id] > TOL and _PASSOU_DIRETO.search(norm(t.descricao)):
            r = RepasseParceiro(entidade_id=eid, parceiro_id=p.id, tipo="avulso", origem="conta", manual=True,
                                bruta=Decimal("0"), cliente=(t.descricao or "")[:200], data=d, valor=pago - usado[t.id],
                                situacao="quitado", pago_em=d, titulo_id=t.id, pago_auto=True, observacao=_OBS_PASSOU)
            db.add(r)
            por_parc[p.id].append(r)
            usado[t.id] = pago
        sobra = pago - usado[t.id]
        for f in faltas[p.id]:  # pagamento a mais pequeno completa o que faltou pagar antes
            if sobra > TOL and f[1] > TOL and 0 < (d - f[0]).days <= FALTA_DIAS and sobra <= f[1] + TOL:
                f[1] -= sobra
                usado[t.id] = pago
                sobra = Decimal("0")
        if pago - usado[t.id] > TOL:
            sobras.append({"titulo_id": t.id, "parceiro_id": p.id, "parceiro": p.nome, "descricao": t.descricao, "data": d,
                           "pago": float(pago), "sem_repasse": float(pago - usado[t.id]),
                           "dica": _dica_sobra(t, p, acordos_p.get(p.id, []))})
    _numerar_parcelas_das_contas([r for lst in por_parc.values() for r in lst], acordos_p)  # inclui as criadas agora
    db.flush()
    return {"abatidos": abatidos, "desfeitos": desfeitos, "sobras": sobras}


def _rotulo_parcela(a: AcordoParceiro, seq: int) -> str:
    gc = f"{a.grupo}/{a.cota}" if a.grupo and a.cota else ""
    return f"{gc} · {seq}ª{'/' + str(a.meses) if a.meses else ''}".strip(" ·")


def _numerar_parcelas_das_contas(rs: list, acordos_p: dict) -> None:
    """Parcela reconhecida por conta a pagar: numerada pela ordem das datas entre todas as parcelas da cota que
    aparecem (planilha e contas), contando do fim da lista de pagas (as primeiras foram pagas antes do histórico).
    HUGO AF418 (5 pagas): contas de 30/01 (2) e 06/03 → 3ª, 4ª e 5ª. As linhas da planilha também mostram a parcela
    (GISELE: agosto e setembro pagos em 23/09 → 9ª e 10ª), para acompanhar qual está sendo paga."""
    for lst in acordos_p.values():
        for a in lst:
            pagos = sorted({int(x) for x in a.pagos or []})
            if not pagos:
                continue
            k = _nome_chave(a.cliente)
            da_cota = [r for r in rs if r.situacao == "quitado" and (r.acordo_id == a.id or (
                r.acordo_id is None and r.origem == "planilha" and a.grupo and a.grupo in (r.parcela or "")
                and k and nomes_batem(k, _nome_chave(r.cliente))))]  # só as pagas: as futuras do acordo não contam
            if not da_cota or len(da_cota) > len(pagos):
                continue
            fim = pagos[-len(da_cota):]
            for r, seq in zip(sorted(da_cota, key=lambda r: (r.pago_em or r.data, r.id or 10**12)), fim, strict=True):
                txt = _rotulo_parcela(a, seq) + (" · pago pela conta" if r.origem == "conta" else "")
                if r.origem in ("conta", "planilha") and (r.seq != seq or r.parcela != txt[:60]):
                    r.seq, r.parcela = seq, txt[:60]


# ------------------------------------------------------------------------------------------------ cadastro


def achar_ou_criar(db, eid: int, nome: str, cache: list[Parceiro] | None = None) -> tuple[Parceiro, bool]:
    """Parceiro pelo nome/apelido; nome parecido (WILLIAN x WILLIAM, FABY x FABI) vira apelido do existente."""
    n = norm(nome)
    lista = cache if cache is not None else db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)).all()
    base = re.sub(r"^TRUST\s+(SCC|CCC)$", "TRUST", n)
    for p in lista:
        nomes = [a for a, _ in _apelidos(p)]
        if n in nomes or base in nomes:
            return p, False
    for p in lista:
        if any(difflib.SequenceMatcher(None, base, a).ratio() >= 0.85 for a, _ in _apelidos(p)):
            p.apelidos = [*(p.apelidos or []), n]
            return p, False
    # só o primeiro nome (HUGO x HUGO HENRIQUE), quando não há outro parceiro com o mesmo primeiro nome
    mesmos = [p for p in lista if any(a.split()[0] == base.split()[0] and (" " not in a or " " not in base)
                                      for a, _ in _apelidos(p))]
    if len(mesmos) == 1 and base != "TRUST":
        p = mesmos[0]
        if " " in base and " " not in norm(p.nome):
            p.apelidos, p.nome = [*(p.apelidos or []), norm(p.nome)], base  # fica o nome completo
        else:
            p.apelidos = [*(p.apelidos or []), n]
        return p, False
    if base == "TRUST":
        p = Parceiro(entidade_id=eid, nome="TRUST", apelidos=[], pct=Decimal("0.5"), encargos=TRUST_ENCARGOS,
                     repassa=True, ativo=True, trust_ajustado=True, regras=[
                         {"apelido": "TRUST SCC", "pct": 0.5, "encargos": 0.15, "repassa": True},
                         {"apelido": "TRUST CCC", "pct": 0.5, "encargos": 0.15, "repassa": False}],
                     observacao="SCC: a corretora repassa. CCC: cocorretagem, a seguradora paga direto.")
    else:
        p = Parceiro(entidade_id=eid, nome=n, apelidos=[], pct=Decimal("0.7"), repassa=True,
                     ativo=True, regras=[])
    db.add(p)
    db.flush()
    lista.append(p)
    return p, True


def criar_da_base(db, eid: int) -> list[str]:
    """Cadastra os parceiros que aparecem na base e ainda não existem (regra padrão 70% da bruta)."""
    produtoras = _indicacoes_das_produtoras(db, eid) | set(_produtoras(db, eid)[0])
    lista = db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)).all()
    casar = Casador(lista)
    criados = []
    textos = Counter(norm(t) for t in db.scalars(select(Comissao.parceiro).where(
        Comissao.entidade_id == eid, Comissao.parceiro.is_not(None))))
    for t, _n in textos.most_common():
        if not t or t in produtoras or _NAO_NOME.search(t) or len(t) > 40 or casar(t):
            continue
        p, novo = achar_ou_criar(db, eid, t, lista)
        if novo:
            criados.append(p.nome)
        casar = Casador(lista)
    return criados


# ------------------------------------------------------------------------------------------------ painel


def _f(v) -> float:
    return float(v or 0)


def resumo(db, eid: int, hoje: date | None = None) -> dict:
    hoje = hoje or date.today()
    ps = db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid).order_by(Parceiro.nome)).all()
    rs = db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid)).all()
    por: dict[int, list[RepasseParceiro]] = defaultdict(list)
    for r in rs:
        por[r.parceiro_id].append(r)
    cartoes, tot = [], {"a_pagar": 0.0, "pago_mes": 0.0, "pago_ano": 0.0, "atrasado": 0.0, "aguardando": 0.0,
                        "proximo_mes": 0.0}
    mes_seguinte = _paga_no_mes_seguinte(rs)
    for p in ps:
        lst = por.get(p.id, [])
        pend = [r for r in lst if r.situacao == "pendente"]
        # quem recebe no mês seguinte: comissão deste mês entra no pagamento do mês que vem
        prox = [r for r in pend if p.id in mes_seguinte and _mes(r.data) >= _mes(hoje)]
        pend = [r for r in pend if r not in prox]
        pagos = [r for r in lst if r.situacao == "quitado"]
        mais_antigo = min((r.data for r in pend), default=None)
        atrasado = sum(_f(r.valor) for r in pend if (hoje - r.data).days > 30)
        c = {
            "id": p.id, "nome": p.nome, "ativo": p.ativo, "pct": _f(p.pct), "encargos": _f(p.encargos),
            "repassa": p.repassa, "regras": p.regras or [], "apelidos": p.apelidos or [], "pix": p.pix,
            "observacao": p.observacao, "contraparte_id": p.contraparte_id,
            "a_pagar": round(sum(_f(r.valor) for r in pend), 2), "pendentes": len(pend),
            "proximo_mes": round(sum(_f(r.valor) for r in prox), 2), "proximo_linhas": len(prox),
            "aguardando": round(sum(_f(r.valor) for r in lst if r.situacao == "aguardando"), 2),
            "atrasado": round(atrasado, 2), "pendente_desde": mais_antigo,
            "pago_mes": round(sum(_f(r.valor) for r in pagos if r.pago_em and (r.pago_em.year, r.pago_em.month) == (hoje.year, hoje.month)), 2),
            "pago_ano": round(sum(_f(r.valor) for r in pagos if r.pago_em and r.pago_em.year == hoje.year), 2),
            "ultimo_pagamento": max((r.pago_em for r in pagos if r.pago_em), default=None),
            "clientes": len({_nome_chave(r.cliente) for r in lst if r.data.year == hoje.year and r.cliente}),
            "linhas": len(lst),
            "indicacoes_ano": len([r for r in lst if r.data.year == hoje.year and r.situacao == "sem_repasse"]),
            "registro_ano": round(sum(_f(r.bruta) for r in lst if r.data.year == hoje.year and r.situacao == "sem_repasse"), 2),
        }
        for k in tot:
            tot[k] += c[k]
        cartoes.append(c)
    cartoes.sort(key=lambda c: (not c["ativo"], -c["a_pagar"], -c["pago_ano"], c["nome"]))
    return {"totais": {k: round(v, 2) for k, v in tot.items()}, "parceiros": cartoes}


def _linha(r: RepasseParceiro) -> dict:
    return {k: getattr(r, k) for k in ("id", "parceiro_id", "comissao_id", "data", "seguradora", "ramo", "cliente",
                                       "parcela", "tipo", "bruta", "pct", "encargos", "valor", "manual", "situacao",
                                       "pago_em", "observacao", "origem", "titulo_id", "pago_auto", "acordo_id", "seq")}


def extrato(db, eid: int, parceiro_id: int, ano: int) -> dict:
    """Repasses do parceiro no ano, por mês (competência = data do extrato) e, dentro do mês, por cliente."""
    rs = db.scalars(select(RepasseParceiro).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.parceiro_id == parceiro_id,
        RepasseParceiro.data >= date(ano, 1, 1), RepasseParceiro.data <= date(ano, 12, 31))
        .order_by(RepasseParceiro.data, RepasseParceiro.cliente)).all()
    # pendentes de anos anteriores também aparecem (ninguém esquece)
    antigos = db.scalars(select(RepasseParceiro).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.parceiro_id == parceiro_id,
        RepasseParceiro.data < date(ano, 1, 1), RepasseParceiro.situacao.in_(("pendente", "aguardando")))).all()
    meses = []
    for m in range(1, 13):
        lst = [r for r in rs if r.data.month == m]
        if not lst:
            continue
        grupos: dict[str, list] = defaultdict(list)
        for r in lst:
            grupos[_nome_chave(r.cliente) or "—"].append(r)
        meses.append({
            "mes": m, "total": round(sum(_f(r.valor) for r in lst if r.situacao != "sem_repasse"), 2),
            "pendente": round(sum(_f(r.valor) for r in lst if r.situacao == "pendente"), 2),
            "aguardando": round(sum(_f(r.valor) for r in lst if r.situacao == "aguardando"), 2),
            "pago": round(sum(_f(r.valor) for r in lst if r.situacao == "quitado"), 2),
            "bruta": round(sum(_f(r.bruta) for r in lst), 2),
            "clientes": [{"cliente": g[0].cliente, "total": round(sum(_f(r.valor) for r in g), 2),
                          "linhas": [_linha(r) for r in g]} for g in grupos.values()],
        })
    return {"ano": ano, "meses": meses, "anteriores_pendentes": [_linha(r) for r in antigos],
            "acordos": acordos(db, eid, parceiro_id)}


# ------------------------------------------------------------------------------------------------ planilha

_COLS = {
    "data_ext": ("DT EXT", "DATA EXT.", "DATA EXT", "DATA EXTRATO", "EXTRATO"),
    "vigencia": ("VIGÊNCIA", "VIGENCIA", "VIG. INI."),
    "mes": ("MÊS", "MES"),
    "seguradora": ("SEGURADORA", "SEG", "SEG.", "ADM"),
    "ramo": ("RAMO", "PRODUTO"),
    "cliente": ("CLIENTE",),
    "bruta": ("VALOR RECEBIDO", "C. BRUTA", "COMISSÃO BRUTA"),
    "valor": ("COMISSÃO PARCEIRO", "C. PARCEIRO", "C. LÍQUIDA", "C. LÍQ", "VALOR PARCEIRO"),
    "parceiro": ("PARCEIRO", "PRODUTORA"),
    "tipo": ("TIPO",),
    "resp": ("RESP. PAG.",),
    "parcela": ("PARCELA", "GRUPO/COTA"),
    "situacao": ("SITUAÇÃO", "SITUACAO"),
    "pago_em": ("DATA PAG.", "DT PAG.", "DATA DE PAG.", "DATA PAG"),
    "p1": ("1ª",), "p2": ("2ª",), "p3": ("3ª",),
}
_PULAR_ABAS = re.compile(r"_PAG|_BASE|BASE_|PAGAMENTO|CART", re.I)  # abas derivadas; cartão: sem campanha


def _cab(row) -> dict[str, int] | None:
    txt = [norm(str(x)) if isinstance(x, str) else "" for x in row]
    if "CLIENTE" not in txt:
        return None
    m = {}
    for k, nomes in _COLS.items():
        for n in nomes:
            if norm(n) in txt:
                m[k] = txt.index(norm(n))
                break
    if "valor" not in m:
        return None
    for i, x in enumerate(txt):  # parcelas do consórcio: 1ª, 2ª ... 12ª
        mm = re.fullmatch(r"(\d{1,2})\s*[ªA°º]", x)
        if mm:
            m[f"p{int(mm[1])}"] = i
    # coluna sem título logo depois da data de pagamento = observação
    if "pago_em" in m and m["pago_em"] + 1 < len(txt) and not txt[m["pago_em"] + 1]:
        m["obs"] = m["pago_em"] + 1
    return m


def _dec(v) -> Decimal | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = str(v).strip().replace("R$", "").replace(" ", "")
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})*,\d+|-?\d+,\d+", s):
        s = s.replace(".", "").replace(",", ".")
    try:
        return Decimal(s)
    except Exception:  # noqa: BLE001
        return None


def _data(v) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", v.strip())
        if m:
            d, mo, a = map(int, m.groups())
            return date(a + 2000 if a < 100 else a, mo, d)
    return None


def _inferir(pares: list[tuple[Decimal, Decimal]]) -> Decimal | None:
    """% do parceiro pelos valores da planilha (múltiplo de 5%). Linhas antigas calculadas com 15% de encargos
    descontados contam pelo % usado nelas — daqui para frente o % vale direto sobre a bruta."""
    votos = Counter()
    for bruta, valor in pares:
        if not bruta or not valor or bruta <= 0 or valor <= 0:
            continue
        for fator in (Decimal("1"), Decimal("0.85")):
            ratio = valor / (bruta * fator)
            pct = (ratio * 20).quantize(Decimal("1"), ROUND_HALF_UP) / 20
            if 0 < pct <= 1 and abs((bruta * fator * pct).quantize(C2, ROUND_HALF_UP) - valor) <= Decimal("0.02"):
                votos[pct] += 1
                break
    return votos.most_common(1)[0][0] if votos else None


def importar_planilha(db: Session, eid: int, conteudo: bytes) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(conteudo), data_only=True, read_only=True)
    _limpar_versao_anterior(db, eid)  # antes de olhar o que já foi importado
    db.flush()
    lista = db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid)).all()
    antes = {p.id for p in lista}
    ja = {k for k in db.scalars(select(RepasseParceiro.chave_planilha).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.chave_planilha.is_not(None)))}
    usados = {i for i in db.scalars(select(RepasseParceiro.comissao_id).where(
        RepasseParceiro.entidade_id == eid, RepasseParceiro.comissao_id.is_not(None), RepasseParceiro.origem != "sistema"))}
    comissoes = db.scalars(select(Comissao).where(Comissao.entidade_id == eid)).all()
    por_nome: dict[str, list[Comissao]] = defaultdict(list)
    for c in comissoes:
        por_nome[_nome_chave(c.cliente)[:6]].append(c)
    pares: dict[str, list] = defaultdict(list)  # apelido da planilha -> [(bruta, valor)]
    alvo: dict[str, Parceiro] = {}
    repetida: Counter = Counter()
    usos: Counter = Counter()
    res = {"linhas": 0, "criados": 0, "atualizados": 0, "ligados_base": 0, "ja_importados": 0, "acordos": 0, "abas": []}
    acordos_db = list(db.scalars(select(AcordoParceiro).where(AcordoParceiro.entidade_id == eid)))
    nomes_prod = set(_produtoras(db, eid)[0])
    inicios: list = []

    def ligar(cliente, bruta, d) -> Comissao | None:
        if not cliente or bruta is None or not d:
            return None
        k = _nome_chave(cliente)
        cands = [c for c in por_nome.get(k[:6], []) if c.id not in usados and nomes_batem(k, _nome_chave(c.cliente))
                 and abs((c.bruta or 0) - bruta) <= Decimal("0.02") and abs((c.data - d).days) <= 120]
        return min(cands, key=lambda c: abs((c.data - d).days)) if cands else None

    for ws in wb.worksheets:
        if _PULAR_ABAS.search(ws.title):
            continue
        aba = norm(ws.title)
        ano, mes_bloco, cab, n_aba, min_det = None, None, None, 0, None
        for row in ws.iter_rows(values_only=True):
            row = list(row)
            primeiro = next((x for x in row if x not in (None, "")), None)
            if isinstance(primeiro, str):
                t = norm(primeiro)
                m = re.search(r"\b(20\d\d)\b", t)
                if m and ano is None:
                    ano = int(m.group(1))
                if t in MESES and sum(x not in (None, "") for x in row) == 1:
                    mes_bloco = MESES[t]
                    continue
            novo = _cab(row)
            if novo:
                cab = novo
                continue
            if not cab:
                continue
            g = lambda k: row[cab[k]] if k in cab and cab[k] < len(row) else None  # noqa: E731
            cliente = g("cliente")
            if not isinstance(cliente, str) or not cliente.strip() or norm(cliente) == "CLIENTE":
                continue
            consorcio = "p1" in cab
            if "valor" not in cab:
                continue  # valor fixo por cartão (campanha): sem campanha agora
            valor = _dec(g("valor"))
            if valor is None:
                continue
            bruta = _dec(g("bruta"))
            d = _data(g("data_ext")) or _data(g("vigencia"))
            mtxt = norm(str(g("mes") or ""))
            if not d and (MESES.get(mtxt) or mes_bloco):
                d = date(ano or date.today().year, MESES.get(mtxt) or mes_bloco, 1)
            if not d:
                d = date(ano or date.today().year, 1, 1)
            nome = g("parceiro")
            tipo_trust = norm(str(g("tipo") or ""))
            if not isinstance(nome, str) or not norm(nome):
                nome = f"TRUST {tipo_trust}" if aba.startswith("TRUST") and tipo_trust in ("SCC", "CCC") else aba
            nome = norm(nome)
            if not re.search(r"[A-Z]{2}", nome) or _NAO_NOME.search(nome) or nome in nomes_prod:
                continue  # produtora: comissão do plano dela
            res["linhas"] += 1
            n_aba += 1
            dd = None if consorcio else next((_data(x) for x in row if isinstance(x, datetime)), None)
            if dd:
                min_det = min(min_det or dd, dd)
            if consorcio:  # resumo do contrato (1ª..12ª): valor fixo por mês ligado ao grupo/cota
                p, _novo = achar_ou_criar(db, eid, nome, lista)
                usos[nome] += 1
                alvo[nome] = p
                marcas = {int(k[1:]): norm(str(g(k) or "")) for k in cab if re.fullmatch(r"p\d+", k)}
                pgs = sorted(n for n, x in marcas.items() if x == "PG")
                xs = [n for n, x in marcas.items() if x == "X"]  # x: parcela que não será paga (encerrou)
                gtxt = str(g("parcela") or "")
                gc = grupo_cota(gtxt)
                grupo, cota = ([x.strip() for x in gtxt.split("/", 1)] if gc else (None, None))
                ini = (mtxt, ano, mes_bloco, len(pgs))  # resolvido no fim da aba
                a = next((x for x in acordos_db if x.parceiro_id == p.id and x.tipo == "mensal" and (
                    _gc_bate(_gc_acordo(x), gc) if gc else not _gc_acordo(x) and nomes_batem(
                        _nome_chave(x.cliente), _nome_chave(cliente)))), None)
                if not a:
                    a = AcordoParceiro(entidade_id=eid, parceiro_id=p.id, tipo="mensal", origem="planilha", ativo=True,
                                       condicao="calendario", parcela_n=1)
                    db.add(a)
                    acordos_db.append(a)
                    res["acordos"] += 1
                if a.origem == "planilha":
                    a.grupo, a.cota, a.cliente = grupo, cota, cliente.strip()[:200]
                    a.valor, a.pagos = valor.quantize(C2, ROUND_HALF_UP), pgs
                    inicios.append((a, ini))
                    if a.inicio is None:  # provisório (o certo é ajustado no fim da aba): não pode ir vazio se gravar antes
                        a.inicio = _inicio_consorcio(*ini, date.today())
                    a.meses = (min(xs) - 1) if xs else (max(marcas) if marcas else None)
                continue
            base_chave = "|".join([aba, nome, d.isoformat(), _nome_chave(cliente)[:40], str(bruta), str(valor),
                                   str(g("parcela") or "")])[:110]
            repetida[base_chave] += 1  # linha igual repetida na planilha é outra parcela, não duplicata
            chave = f"{base_chave}|{repetida[base_chave]}"
            if chave in ja:
                res["ja_importados"] += 1
                continue
            antiga = _chave_ano_corrigido(chave, d, ja)
            if antiga:  # ano da data corrigido na planilha (22/12/2026 -> 2025): é a mesma linha, não outra
                r = db.scalar(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid,
                                                            RepasseParceiro.chave_planilha == antiga))
                if r:
                    r.chave_planilha = chave
                    if not r.comissao_id:
                        r.data = d
                ja.discard(antiga)
                ja.add(chave)
                res["ja_importados"] += 1
                continue
            ja.add(chave)
            p, novo_p = achar_ou_criar(db, eid, nome, lista)
            usos[nome] += 1
            alvo[nome] = p
            if bruta:
                pares[nome].append((bruta, valor))
            sit_txt = norm(str(g("situacao") or ""))
            pago_em = _data(g("pago_em"))
            parcela = str(g("parcela")) if g("parcela") not in (None, "") else None
            if tipo_trust == "CCC" and not pago_em:
                situacao = "sem_repasse"
            elif sit_txt == "QUITADO" or pago_em:
                situacao = "quitado"
            else:
                situacao = "pendente"
            obs = g("obs") if isinstance(g("obs"), str) and len(g("obs").strip()) >= 12 else None
            c = ligar(cliente, bruta, d)
            r = None
            if c:
                usados.add(c.id)
                res["ligados_base"] += 1
                r = db.scalar(select(RepasseParceiro).where(RepasseParceiro.comissao_id == c.id))
            if r:
                res["atualizados"] += 1
            else:
                r = RepasseParceiro(entidade_id=eid, tipo="comissao")
                db.add(r)
                res["criados"] += 1
            r.parceiro_id, r.origem, r.chave_planilha, r.manual = p.id, "planilha", chave, True
            r.comissao_id, r.comissao_hash = (c.id, c.hash) if c else (r.comissao_id, r.comissao_hash)
            r.data = c.data if c else _data_corrigida(d, pago_em)
            r.seguradora = (str(g("seguradora") or "").strip() or (c.seguradora if c else None) or "")[:60] or None
            r.ramo = str(g("ramo") or (c.ramo if c else "") or "")[:60] or None
            r.cliente, r.parcela = cliente.strip()[:200], (parcela or "")[:60] or None
            r.bruta, r.valor = bruta or Decimal("0"), valor.quantize(C2, ROUND_HALF_UP)
            r.situacao, r.pago_em = situacao, pago_em if situacao == "quitado" else None
            r.observacao = (obs or "")[:255] or None
        for a, (mt, an, mb, npg) in inicios:  # sem ano no MÊS: contrato anterior aos pagamentos detalhados da aba
            a.inicio = (_inicio_consorcio(mt, an, mb, 1, min_det) if min_det and min_det <= date.today()
                        else _inicio_consorcio(mt, an, mb, npg, date.today()))
        inicios.clear()
        if n_aba:
            res["abas"].append({"aba": ws.title, "linhas": n_aba})
    # regra de cada parceiro deduzida dos valores da planilha
    regras = []
    for nome, lst in pares.items():
        inf = _inferir(lst)
        if not inf:
            continue
        p = alvo[nome]
        pct = inf
        if norm(p.nome) == nome or nome in [norm(a) for a in p.apelidos or []]:
            if p.id not in antes:
                p.pct = pct
        else:
            rs = [x for x in (p.regras or []) if norm(x.get("apelido")) != nome]
            velho = next((x for x in (p.regras or []) if norm(x.get("apelido")) == nome), {})
            p.regras = [*rs, {"apelido": nome, "pct": float(pct), "encargos": velho.get("encargos", 0),
                              "repassa": velho.get("repassa", True)}]
        enc = next((x.get("encargos") for x in p.regras or [] if norm(x.get("apelido")) == nome), None) or p.encargos
        regras.append(f"{nome}: {pct * 100:.0f}%" + (f" após {float(enc) * 100:.0f}% de encargos" if enc else " da bruta"))
    for p in lista:  # parceiro novo fica com o nome mais usado (WILLIAM, não o WILLIAN digitado uma vez)
        if p.id in antes or p.nome == "TRUST":
            continue
        nomes = [norm(p.nome), *(norm(a) for a in p.apelidos or [])]
        top = max(nomes, key=lambda x: (usos[x], len(x)))
        top = next((x for x in nomes if x.startswith(top + " ")), top)  # HUGO → HUGO HENRIQUE
        if top != norm(p.nome) and not any(norm(o.nome) == top for o in lista if o is not p):
            p.apelidos = [a for a in [*(p.apelidos or []), p.nome] if norm(a) != top]
            p.nome = top
    res["parceiros_novos"] = [p.nome for p in lista if p.id not in antes]
    res["regras"] = regras
    db.flush()
    return res


def ano_padrao(db, eid: int) -> int:
    d = db.scalar(select(RepasseParceiro.data).where(RepasseParceiro.entidade_id == eid).order_by(RepasseParceiro.data.desc()))
    return (d or date.today()).year


def buscar(db, eid: int, q: str, limite: int = 200) -> list[dict]:
    """Consulta no histórico: repasses (inclusive os da planilha) e comissões antigas da base com parceiro."""
    termos = [t for t in norm(q).split() if len(t) >= 2]
    if not termos:
        return []
    nomes = {p.id: p.nome for p in db.scalars(select(Parceiro).where(Parceiro.entidade_id == eid))}
    ids_parc = [i for i, n in nomes.items() if all(t in n for t in termos)]
    cond = [RepasseParceiro.parceiro_id.in_(ids_parc)] if ids_parc else []
    for campo in (RepasseParceiro.cliente, RepasseParceiro.seguradora):
        cond.append(func.upper(campo).like("%" + "%".join(termos) + "%"))
    out = []
    for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, or_(*cond))
                        .order_by(RepasseParceiro.data.desc()).limit(limite)):
        out.append({**_linha(r), "parceiro": nomes.get(r.parceiro_id), "fonte": "repasse"})
    ligadas = {x["comissao_id"] for x in out if x["comissao_id"]}
    cc = [func.upper(Comissao.cliente).like("%" + "%".join(termos) + "%"),
          func.upper(Comissao.parceiro).like("%" + "%".join(termos) + "%")]
    for c in db.scalars(select(Comissao).where(Comissao.entidade_id == eid, Comissao.parceiro.is_not(None), or_(*cc))
                        .order_by(Comissao.data.desc()).limit(limite)):
        if c.id in ligadas or db.scalar(select(RepasseParceiro.id).where(RepasseParceiro.comissao_id == c.id)):
            continue
        out.append({"id": None, "comissao_id": c.id, "data": c.data, "seguradora": c.seguradora,
                    "ramo": c.ramo_detalhe or c.ramo, "cliente": c.cliente, "parcela": c.parcela_texto,
                    "tipo": "comissao", "bruta": c.bruta, "pct": None, "encargos": None, "valor": None, "manual": False,
                    "situacao": "historico", "pago_em": None, "observacao": c.observacao, "origem": "base",
                    "parceiro": c.parceiro, "fonte": "base"})
    out.sort(key=lambda x: x["data"], reverse=True)
    return out[:limite]


def _registrar_pergunta() -> None:
    from app.services import decisoes

    decisoes.RESPONDER[CONTINUA] = _resp_continua
    decisoes.TIPOS[CONTINUA] = "Comissão de parceiro?"


_registrar_pergunta()
