"""Central de decisões: o sistema pergunta o que não sabe e aprende com cada resposta.

Fluxo: uma rotina automática chama `regra()` (já aprendi?) -> se não, `perguntar()` cria uma pendência com
opções e sugestão. Quando o usuário responde (`responder()`), a ação é executada e, com "sempre fazer assim",
vira uma `RegraAprendida` que resolve sozinha os próximos casos iguais.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import (
    Categoria,
    Comissao,
    ContaFinanceira,
    Entidade,
    ExtratoComissao,
    Pendencia,
    RegraAprendida,
    Segmento,
    Transacao,
)
from app.services import extrato_creditos

RAMOS =["AUTO", "RE", "VIDA", "SAUDE", "ODONTO", "CONSORCIO", "VIAGEM", "FIANCA", "RC PROFISSIONAL", "PET", "OUTRO"]
TIPOS = {
    "categoria": "Lançamento sem categoria",
    "pagador": "Crédito de quem?",
    "credito_sem_extrato": "Crédito sem extrato de comissão",
    "vinculo": "Comissão sem origem/produtor/parceiro",
    "ramo": "Ramo desconhecido",
    "ramo_detalhe": "Qual o ramo (RE)?",
    "ramo_codigo": "Ramo pelo código do extrato",
    "pagamento_multiplo": "Pagamento que quita vários títulos",
    "divergencia": "Extrato com diferença",
    "arquivo": "Arquivo não reconhecido",
    "negativo": "Comissão negativa",
    "novo_negocio": "Cliente novo?",
    "iss_fora": "ISS fora do extrato",
    "credito_manual": "Comissão sem extrato (lançada pelo crédito)",
    "pagos_juntos": "Vários extratos num crédito só",
}


def _norm(t: str | None) -> str:
    t = "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn").upper()
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", t).split())


# ----------------------------------------------------------------- regras
def regra(db: Session, entidade_id: int, tipo: str, chave: str) -> RegraAprendida | None:
    r = db.scalar(select(RegraAprendida).where(RegraAprendida.entidade_id == entidade_id, RegraAprendida.tipo == tipo,
                                               RegraAprendida.chave == chave[:255], RegraAprendida.ativa.is_(True)))
    if r:
        r.vezes_aplicada += 1
        r.ultima_aplicacao = datetime.now(UTC)
    return r


def aprender(db: Session, entidade_id: int, tipo: str, chave: str, descricao: str, acao: dict, usuario_id: int | None) -> RegraAprendida:
    r = db.scalar(select(RegraAprendida).where(RegraAprendida.entidade_id == entidade_id, RegraAprendida.tipo == tipo,
                                               RegraAprendida.chave == chave[:255]))
    if not r:
        r = RegraAprendida(entidade_id=entidade_id, tipo=tipo, chave=chave[:255], criada_por=usuario_id)
        db.add(r)
    r.descricao, r.acao, r.ativa = descricao[:255], acao, True
    db.flush()
    return r


def recusar_vinculo(db: Session, entidade_id: int, transacao_id: int, alvo: str, descricao: str,
                    usuario_id: int | None = None) -> None:
    """Vínculo desfeito pelo usuário (lançamento do banco x conta/extrato): a conciliação automática não refaz esse par.
    `alvo`: "tit:<id>" (conta a pagar/receber) ou "ext:<id>" (extrato de comissão)."""
    t = db.get(Transacao, transacao_id)
    # conta+hash identificam o lançamento mesmo se o extrato for apagado e importado de novo (o id muda)
    acao = {"conta_id": t.conta_id, "hash": t.hash} if t else {}
    aprender(db, entidade_id, "nao_vincular", f"{transacao_id}:{alvo}", descricao, acao, usuario_id)


def vinculos_recusados(db: Session, entidade_id: int) -> set[str]:
    """Pares "<transacao_id>:tit:<id>" / "<transacao_id>:ext:<id>" que não podem ser ligados sozinhos. Lançamento
    reimportado (id novo, mesmo conta+hash) continua recusado."""
    regras = db.scalars(select(RegraAprendida).where(
        RegraAprendida.entidade_id == entidade_id, RegraAprendida.tipo == "nao_vincular", RegraAprendida.ativa.is_(True))).all()
    saida = {r.chave for r in regras}
    por_hash = {(r.acao["conta_id"], r.acao["hash"]): r.chave.split(":", 1)[1] for r in regras
                if (r.acao or {}).get("hash") and (r.acao or {}).get("conta_id")}
    if por_hash:
        for tid, cid, h in db.execute(select(Transacao.id, Transacao.conta_id, Transacao.hash).where(
                Transacao.hash.in_({h for _, h in por_hash}))):
            alvo = por_hash.get((cid, h))
            if alvo:
                saida.add(f"{tid}:{alvo}")
    return saida


def perguntar(db: Session, entidade_id: int, tipo: str, chave: str, titulo: str, descricao: str, contexto: dict,
              opcoes: list[dict], sugestao: str | None = None) -> Pendencia:
    """Cria a pendência ou soma a ocorrência na que já está aberta (mesmo tipo e chave)."""
    p = db.scalar(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == tipo,
                                          Pendencia.chave == chave[:255], Pendencia.status == "aberta"))
    if p:
        ctx = dict(p.contexto or {})
        for k, v in contexto.items():
            if isinstance(v, list) and isinstance(ctx.get(k), list):
                ctx[k] = list(dict.fromkeys(ctx[k] + v))
            else:
                ctx[k] = v
        p.contexto, p.opcoes, p.titulo, p.descricao = ctx, opcoes, titulo[:255], descricao
        p.sugestao = sugestao  # recalculada junto com as opções (sugestão antiga podia ser de uma regra pior)
        p.ocorrencias = len(ctx.get("ids", [])) or p.ocorrencias + 1
        return p
    p = Pendencia(entidade_id=entidade_id, tipo=tipo, chave=chave[:255], titulo=titulo[:255], descricao=descricao,
                  contexto=contexto, opcoes=opcoes, sugestao=sugestao, ocorrencias=len(contexto.get("ids", [])) or 1)
    db.add(p)
    db.flush()
    return p


# ----------------------------------------------------------------- 1) categoria de lançamento
def _grupo_antigo(t: Transacao) -> str:
    if t.contraparte_id:
        return f"cp:{t.contraparte_id}"
    texto = _norm(re.sub(r"\d", " ", t.complemento or t.descricao))[:60]
    return f"tx:{'+' if t.valor > 0 else '-'}{texto}"


def _fmt_doc(d: str) -> str:
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}" if len(d) == 14 else d


def _grupo_transacao(t: Transacao) -> tuple[str, str]:
    """Agrupa por quem pagou/recebeu: contraparte, senão o CNPJ do texto, senão a descrição principal do banco
    (o complemento costuma ser só um código, como "CODIGO TED: T110...")."""
    from app.services.complemento import extrair_documento

    sinal = "+" if t.valor > 0 else "-"
    doc = extrair_documento(f"{t.descricao} {t.complemento or ''}")
    nome = t.contraparte_nome or t.descricao
    if t.contraparte_id:
        return f"cp:{t.contraparte_id}", nome
    if doc and len(doc) == 14:  # CNPJ (CPF não aparece no texto da pergunta)
        return f"doc:{sinal}{doc}", f"{nome} (CNPJ {_fmt_doc(doc)})"
    texto = _norm(re.sub(r"\d", " ", t.descricao))[:60]
    return f"tx:{sinal}{texto}", nome


def _brl(v: Decimal) -> str:
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def gerar_categorias(db: Session, entidade_id: int, dias: int = 120) -> int:
    """Lançamentos que as regras não categorizaram viram uma pergunta por contraparte (ou texto)."""
    from app.services import estornos
    from app.services.categorizacao import sugerir

    estornos.parear(db, entidade_id)  # estorno e o pagamento que ele devolve não são receita nem despesa
    sug = {s.transacao_id: s for s in sugerir(db, entidade_id)}
    trs = db.scalars(
        select(Transacao).join(ContaFinanceira).where(
            ContaFinanceira.entidade_id == entidade_id, Transacao.categoria_id.is_(None), Transacao.conciliada.is_(False),
            Transacao.data >= date.today() - timedelta(days=dias))
    ).all()
    grupos: dict[str, list[Transacao]] = defaultdict(list)
    rotulo: dict[str, str] = {}
    from app.models import Titulo, TipoTitulo

    controla_pagar = db.scalar(select(Titulo.id).where(Titulo.entidade_id == entidade_id, Titulo.tipo == TipoTitulo.PAGAR).limit(1))
    for t in trs:
        if controla_pagar and t.valor < 0:
            continue  # débito sem conta é perguntado pela conciliação do PAGAR (já pede a categoria)
        k, r = _grupo_transacao(t)
        if regra(db, entidade_id, "ignorar_lancamento", k) or regra(db, entidade_id, "ignorar_lancamento", _grupo_antigo(t)):
            t.conciliada = True
            continue
        grupos[k].append(t)
        rotulo[k] = r
    objs = db.scalars(select(Categoria).where(Categoria.entidade_id == entidade_id, Categoria.ativo.is_(True))).all()
    cats = {c.id: c.nome for c in objs}
    from app.services.conciliacao_pagar import categoria_pelo_nome

    for k, ts in grupos.items():
        votos = Counter(sug[t.id].categoria_id for t in ts if t.id in sug)
        pelo_nome = categoria_pelo_nome(objs, " ".join(x for x in (ts[0].contraparte_nome, ts[0].complemento, ts[0].descricao) if x)) \
            if ts[0].valor < 0 else None
        sugeridas = list(dict.fromkeys([c for c, _ in votos.most_common(3) if c in cats] + ([pelo_nome.id] if pelo_nome else [])))
        opcoes = [{"id": f"cat:{c}", "rotulo": f"Categorizar como {cats[c]}"} for c in sugeridas]
        opcoes += [{"id": "outra", "rotulo": "Escolher outra categoria", "campos": ["categoria_id"]},
                   {"id": "ignorar", "rotulo": "Não é receita nem despesa (transferência entre contas, aplicação)"}]
        total = sum((t.valor for t in ts), Decimal(0))
        entrada = total > 0
        perguntar(db, entidade_id, "categoria", k,
                  f"{'Entrada' if entrada else 'Saída'} de {_brl(abs(total))}: {rotulo[k][:110]}",
                  f"{'Dinheiro que ENTROU na conta (receita, reembolso, aporte...)' if entrada else 'Dinheiro que SAIU da conta (despesa, pagamento, retirada...)'}"
                  f" · {len(ts)} lançamento(s). Os lançamentos aparecem abaixo para você identificar.",
                  {"ids": [t.id for t in ts], "sinal": "+" if entrada else "-", "categorias_sugeridas": sugeridas}, opcoes,
                  opcoes[0]["id"] if sugeridas else None)
    # perguntas abertas no formato antigo (agrupadas pelo código do TED): saem, a nova já cobre os lançamentos
    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "categoria",
                                                Pendencia.status == "aberta")):
        if p.chave not in grupos:
            p.status, p.resolvida_em = "resolvida", datetime.now(UTC)
            p.resposta = {"opcao": "automatico", "valores": {}, "sempre": False}
    db.commit()
    return len(grupos)


def _resp_categoria(db, p: Pendencia, opcao: str, valores: dict, sempre: bool, uid):
    from app.services.categorizacao import criar_regra_de

    ids = p.contexto.get("ids", [])
    trs = db.scalars(select(Transacao).where(Transacao.id.in_(ids))).all()
    if opcao == "ignorar":
        for t in trs:
            t.conciliada = True
        if sempre and trs:
            k, r = _grupo_transacao(trs[0])
            return aprender(db, p.entidade_id, "ignorar_lancamento", k, f"Ignorar lançamentos de {r[:80]} (não é receita/despesa)", {}, uid)
        return None
    cat_id = int(opcao.split(":")[1]) if opcao.startswith("cat:") else int(valores.get("categoria_id") or 0)
    cat = db.get(Categoria, cat_id)
    if not cat or cat.entidade_id != p.entidade_id:
        raise HTTPException(422, "Escolha uma categoria")
    for t in trs:
        t.categoria_id, t.categoria_origem = cat.id, "manual"
    if sempre and trs:
        rc = criar_regra_de(db, p.entidade_id, trs[0], cat.id)
        k, r = _grupo_transacao(trs[0])
        return aprender(db, p.entidade_id, "categoria", k, f"{r[:80]} → {cat.nome}", {"categoria_id": cat.id, "regra_categorizacao_id": rc.id}, uid)
    return None


# ----------------------------------------------------------------- 2) créditos x extratos de comissão
_PALAVRAS_SEGURADORA = re.compile(r"SEGUR|SAUDE|UNIMED|PREVID|CAPITALIZ|ODONTO|ASSIST|VIDA\b|CONSORCIO")


def _pagador(t: Transacao) -> tuple[str, str]:
    from app.services.cnpj import so_digitos

    doc = so_digitos(t.contraparte_documento or "")
    nome = _norm(t.contraparte_nome or t.complemento or t.descricao)
    return (f"doc:{doc}" if len(doc) == 14 else f"nome:{nome[:60]}"), (t.contraparte_nome or t.descricao)


# como a seguradora aparece no extrato do banco quando o nome é outro (nomes ou CNPJ-raiz, só dígitos)
NOMES_NO_BANCO: dict[str, list[str]] = {
    "YOUSE": ["CAIXA"],
    "MAG": ["MONGERAL", "AEGON"],
    "SULAMERICA": ["SUL AMERICA"],
    "METLIFE": ["METROPOLITAN"],
    "YELUM": ["LIBERTY"],
    "CNU": ["UNIMED CNU", "CENTRAL NACIONAL UNIMED", "02812468"],
}
# seguradoras que o sistema lê: sempre aparecem como opção em "Crédito de quem?"
SEGURADORAS_CONHECIDAS = ["AKAD", "ALLIANZ", "AMIL", "AZOS", "BRADESCO", "CNU", "EZZE", "HDI", "MAG", "MAPFRE", "METLIFE",
                          "ODONTOPREV", "PETLOVE", "PIER", "PORTO", "SULAMERICA", "SUHAI", "SURA", "TOKIO", "UNITY", "YELUM",
                          "YOUSE", "ZURICH"]


def seguradora_no_texto(texto_banco: str, segs) -> str | None:
    """Seguradora citada no texto do banco: apelidos e CNPJ primeiro (mais específicos), depois o nome."""
    texto, digitos = _norm(texto_banco), re.sub(r"\D", "", texto_banco or "")
    for s in sorted(segs):
        for n in NOMES_NO_BANCO.get(s.split()[0], []):
            if (n.isdigit() and n in digitos) or (not n.isdigit() and re.search(rf"\b{re.escape(n)}\b", texto)):
                return s
    return next((s for s in sorted(segs) if re.search(rf"\b{re.escape(s.split()[0])}\b", texto)), None)


def seguradora_do_credito(db: Session, entidade_id: int, t: Transacao, segs: set[str]) -> str | None:
    """Seguradora de um crédito: regra aprendida do pagador, senão o nome da seguradora no texto do banco."""
    chave, _ = _pagador(t)
    r = db.scalar(select(RegraAprendida).where(RegraAprendida.entidade_id == entidade_id, RegraAprendida.tipo == "pagador",
                                               RegraAprendida.chave == chave[:255], RegraAprendida.ativa.is_(True)))
    if r and r.acao.get("seguradora"):
        return r.acao["seguradora"]
    return seguradora_no_texto(f"{t.contraparte_nome or ''} {t.descricao} {t.complemento or ''}", segs)


def fechar_pergunta(db: Session, entidade_id: int, tipo: str, chave: str, motivo: str = "resolvido sozinho") -> bool:
    p = db.scalar(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == tipo,
                                          Pendencia.chave == chave[:255], Pendencia.status == "aberta"))
    if p:
        p.status, p.resolvida_em, p.resposta = "resolvida", datetime.now(UTC), {"automatico": motivo}
    return p is not None


def _fechar_pergunta_pagador(db: Session, entidade_id: int, chave: str, seg: str) -> None:
    """O pagador agora é reconhecido sozinho (ex.: o extrato da seguradora chegou): a pergunta aberta sai da Central."""
    p = db.scalar(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "pagador",
                                          Pendencia.chave == chave[:255], Pendencia.status == "aberta"))
    if p:
        p.status, p.resolvida_em, p.resposta = "resolvida", datetime.now(UTC), {"automatico": f"seg:{seg}"}


def _limpar_perguntas_pagador(db: Session, entidade_id: int) -> None:
    """Perguntas "Crédito de quem?" que já não fazem sentido saem da Central: o crédito já foi conciliado
    ou o nome do pagador é de uma seguradora conhecida (ex.: MAPFRE SEGUROS GERAIS)."""
    vinculados = extrato_creditos.ids_ligados(db)
    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "pagador",
                                                Pendencia.status == "aberta")).all():
        ts = [t for t in (db.get(Transacao, i) for i in (p.contexto or {}).get("ids", [])) if t]
        if not ts:
            continue
        if all(t.conciliada or t.id in vinculados for t in ts):
            p.status, p.resolvida_em, p.resposta = "resolvida", datetime.now(UTC), {"automatico": "conciliado"}
            continue
        bruto = f"{ts[0].contraparte_nome or ''} {ts[0].descricao} {ts[0].complemento or ''}"
        seg = seguradora_no_texto(bruto, SEGURADORAS_CONHECIDAS) if _PALAVRAS_SEGURADORA.search(_norm(bruto)) else None
        if seg:
            p.status, p.resolvida_em, p.resposta = "resolvida", datetime.now(UTC), {"automatico": f"seg:{seg}"}


def _porto_a_pagar(db: Session, entidade_id: int) -> None:
    """Versão anterior guardava no líquido da Porto o valor antes dos débitos PORTOSEG (ex.: 2.524,65 − 722,50):
    o banco recebe o "A pagar" (1.802,15). Acerta os extratos ainda sem crédito ligado."""
    for e in db.scalars(select(ExtratoComissao).where(
            ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.seguradora == "PORTO",
            ExtratoComissao.transacao_id.is_(None), ExtratoComissao.debitos < 0,
            ExtratoComissao.arquivo.is_distinct_from("planilha"))):
        if e.liquido == e.bruto - (e.iss or 0):
            e.liquido += e.debitos


def conciliar_receber(db: Session, entidade_id: int) -> dict:
    """Casa créditos do banco com extratos de comissão (1 crédito = 1 extrato, ou soma de até 4 extratos),
    com tolerância de R$ 0,05. Pagador desconhecido ou crédito sem extrato vira pergunta."""
    from app.services.fechamento import norm_seguradora

    extrato_creditos.completar_antigos(db, entidade_id)  # extrato pago em partes ligado só ao 1º crédito (versão anterior)
    _limpar_perguntas_pagador(db, entidade_id)
    _porto_a_pagar(db, entidade_id)
    recusados = vinculos_recusados(db, entidade_id)
    ent = db.get(Entidade, entidade_id)
    # livres: ainda não recebidos, ou marcados como recebidos só pela planilha (sem crédito do banco ligado)
    abertos = db.scalars(select(ExtratoComissao).where(
        ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.transacao_id.is_(None),
        or_(ExtratoComissao.recebido_valor.is_(None), ExtratoComissao.arquivo == "planilha"))).all()
    for e in abertos:
        if e.recebido_valor is None and e.liquido <= 0:
            # nada a receber (ex.: Bradesco com devolução que come o crédito da fatura): não espera crédito no banco
            e.recebido_valor, e.recebido_em = Decimal("0"), e.data
    abertos = [e for e in abertos if not (e.recebido_valor == 0 and e.liquido <= 0)]
    sem_receber = [e for e in abertos if e.recebido_valor is None]
    if not abertos or ent.segmento != Segmento.CORRETORA:
        db.commit()
        return {"conciliados": 0, "perguntas": 0}
    inicio = min(e.data for e in abertos) - timedelta(days=5)
    # perguntas só para créditos a partir do extrato em aberto mais antigo (não reabre o histórico da planilha)
    inicio_perguntas = (min(e.data for e in sem_receber) - timedelta(days=5)) if sem_receber else date.max
    vinculados = extrato_creditos.ids_ligados(db)
    creditos = db.scalars(
        select(Transacao).join(ContaFinanceira).where(
            ContaFinanceira.entidade_id == entidade_id, Transacao.valor > 0, Transacao.conciliada.is_(False), Transacao.data >= inicio)
        .order_by(Transacao.data)
    ).all()
    por_seg: dict[str, list[ExtratoComissao]] = defaultdict(list)
    for e in abertos:
        por_seg[norm_seguradora(e.seguradora)].append(e)
    conciliados = perguntas = 0
    sobra: list = []
    for t in creditos:
        if t.id in vinculados:
            continue
        chave, nome = _pagador(t)
        r = regra(db, entidade_id, "pagador", chave)
        seg = None
        if r:
            if r.acao.get("nao_comissao"):
                continue
            seg = r.acao.get("seguradora")
        else:
            bruto = f"{t.contraparte_nome or ''} {t.descricao} {t.complemento or ''}"
            texto = _norm(bruto)
            seg = seguradora_no_texto(bruto, por_seg)
            if seg is None and _PALAVRAS_SEGURADORA.search(texto):  # "MAPFRE SEGUROS…" sem extrato importado ainda
                seg = seguradora_no_texto(bruto, SEGURADORAS_CONHECIDAS)
            if seg is not None:
                _fechar_pergunta_pagador(db, entidade_id, chave, seg)
            if seg is None:
                if chave.startswith("doc:") or _PALAVRAS_SEGURADORA.search(texto):
                    todas = set(por_seg) | set(SEGURADORAS_CONHECIDAS) | {norm_seguradora(x) for x in db.scalars(
                        select(ExtratoComissao.seguradora).where(ExtratoComissao.entidade_id == entidade_id).distinct())}
                    provavel = seguradora_no_texto(bruto, todas)
                    opcoes = [{"id": f"seg:{s}", "rotulo": f"É da {s}"} for s in sorted(todas)]
                    opcoes.append({"id": "nao", "rotulo": "Não é seguradora (não perguntar mais deste pagador)"})
                    perguntar(db, entidade_id, "pagador", chave, f"De quem é o crédito de {nome[:80]}?",
                              f"R$ {t.valor} em {t.data:%d/%m/%Y}. Respondendo, os próximos créditos dele são reconhecidos sozinhos.",
                              {"ids": [t.id], "nome": nome[:80]}, opcoes, f"seg:{provavel}" if provavel else None)
                    perguntas += 1
                continue
        cands = sorted((e for e in por_seg.get(seg, []) if e.transacao_id is None and f"{t.id}:ext:{e.id}" not in recusados
                        and e.data - timedelta(days=3) <= t.data <= e.data + timedelta(days=20)),
                       key=lambda e: (abs((t.data - e.data).days), e.id))  # combinações entre os mais próximos
        par = _casar(t.valor, cands)
        if par:
            for e in par:
                e.recebido_valor, e.recebido_em, e.transacao_id = e.liquido, t.data, t.id
            t.conciliada = True
            conciliados += 1
        elif (feito := _iss_aprendido(db, entidade_id, seg, t, cands)):
            por_seg[seg] = [e for e in por_seg[seg] if e is not feito]
            conciliados += 1
        elif regra(db, entidade_id, "pagos_juntos", seg) and (js := [x for x in _juntos(cands, t) if abs(t.valor - x[1]) <= sum(
                (e.bruto for e in x[0]), Decimal(0)) * JUNTOS_AUTO]):
            pagar_juntos(db, js[0][0], t)
            conciliados += 1
        else:
            sobra.append((t, seg, nome))
    # um extrato pago em mais de um crédito (ex.: Bradesco R$ 853,18 = R$ 810,82 + R$ 42,36 no mesmo dia)
    conciliados += _varios_creditos(db, sobra, por_seg)
    for t, seg, nome in sobra:
        if t.conciliada:
            continue
        if regra(db, entidade_id, "credito_manual", seg):  # seguradora que não manda extrato (ex.: Unimed carteira)
            lancar_manual(db, entidade_id, t, seg)
            conciliados += 1
            continue
        if t.data < inicio_perguntas:
            continue
        cands = [e for e in por_seg.get(seg, []) if e.transacao_id is None and e.data - timedelta(days=3) <= t.data <= e.data + timedelta(days=20)]
        if cands or por_seg.get(seg):
            iss_opc = []
            for e in _sem_iss(cands, t):
                dif = e.liquido - t.valor
                iss_opc += [{"id": f"iss:{e.id}", "rotulo": f"{e.codigo} — a diferença de R$ {dif} ({dif / e.bruto:.2%} da bruta) é o ISS "
                                                             "(o sistema confere sozinho nas próximas)"},
                            {"id": f"issv:{e.id}", "rotulo": f"{e.codigo} — o ISS é outro valor (informar)", "campos": ["iss"]}]
            juntos = [{"id": "varios:" + ",".join(str(e.id) for e in comb),
                       "rotulo": " + ".join(e.codigo for e in comb) + f" — pagos juntos: líquido somado R$ {soma} "
                                 f"(diferença R$ {t.valor - soma}: o ISS é acertado nas linhas)"}
                      for comb, soma in _juntos(cands, t)]
            opcoes = juntos + iss_opc + [{"id": f"ext:{e.id}", "rotulo": f"{e.codigo} — líquido R$ {e.liquido} ({e.data:%d/%m})"}
                                for e in sorted(por_seg.get(seg, []), key=lambda e: (abs((e.data - t.data).days) > 25, abs(e.liquido - t.valor)))[:6]
                                if e.transacao_id is None]
            opcoes += [{"id": "manual", "rotulo": "Não tem extrato: lançar como comissão da CARTEIRA, origem KETTE "
                                                  "(marque 'sempre' para lançar sozinho as próximas)"},
                       {"id": "nao_extrato", "rotulo": "Não é de extrato (outro recebimento)"},
                       {"id": "aguardar", "rotulo": "Ainda não importei o extrato (perguntar de novo depois)"}]
            perguntar(db, entidade_id, "credito_sem_extrato", f"tr:{t.id}", f"Crédito de R$ {t.valor} da {seg} sem extrato que bata",
                      f"{nome[:80]} em {t.data:%d/%m/%Y}. Escolha o extrato (pode ser pago com diferença) ou diga o que é.",
                      {"ids": [t.id], "seguradora": seg}, opcoes,
                      opcoes[0]["id"] if opcoes and opcoes[0]["id"].startswith(("ext:", "varios:")) else None)
            perguntas += 1
    db.commit()
    return {"conciliados": conciliados, "perguntas": perguntas}


def _varios_creditos(db: Session, sobra: list, por_seg: dict) -> int:
    """Extrato livre cujo líquido é a soma de 2 a 4 créditos da mesma seguradora em dias próximos."""
    from itertools import combinations

    feitos = 0
    tol = Decimal("0.05")
    for seg in {s for _, s, _ in sobra}:
        for e in sorted((e for e in por_seg.get(seg, []) if e.transacao_id is None), key=lambda e: e.data):
            livres = [t for t, s, _ in sobra if s == seg and not t.conciliada
                      and e.data - timedelta(days=3) <= t.data <= e.data + timedelta(days=20)][:12]
            for n in (2, 3, 4):
                comb = next((c for c in combinations(livres, n)
                             if abs(sum((t.valor for t in c), Decimal(0)) - e.liquido) <= tol), None)
                if comb:
                    extrato_creditos.ligar(db, e, list(comb))  # todos os créditos ficam ligados (não só o 1º)
                    feitos += 1
                    break
    return feitos


def _casar(valor: Decimal, cands: list[ExtratoComissao]) -> list[ExtratoComissao] | None:
    from itertools import combinations

    tol = Decimal("0.05")
    um = sorted((e for e in cands if abs(e.liquido - valor) <= tol), key=lambda e: abs(e.liquido - valor))
    if um:
        return [um[0]]
    cands = cands[:12]
    for n in (2, 3, 4):
        for comb in combinations(cands, n):
            if abs(sum((e.liquido for e in comb), Decimal(0)) - valor) <= tol:
                return list(comb)
    return None


def _resp_pagador(db, p, opcao, valores, sempre, uid):
    chave = p.chave
    if opcao == "nao":
        return aprender(db, p.entidade_id, "pagador", chave, f"{p.contexto.get('nome', chave)}: não é seguradora", {"nao_comissao": True}, uid)
    seg = opcao.split(":", 1)[1]
    r = aprender(db, p.entidade_id, "pagador", chave, f"Créditos de {p.contexto.get('nome', chave)} são da {seg}", {"seguradora": seg}, uid)
    db.flush()
    conciliar_receber(db, p.entidade_id)
    return r


ISS_MAX = Decimal("0.10")  # diferença de até 10% da bruta pode ser ISS retido fora do extrato
ISS_TOL = Decimal("0.002")  # alíquota aprendida confere com folga de 0,2 ponto (arredondamento)


def _sem_iss(cands: list[ExtratoComissao], t: Transacao) -> list[ExtratoComissao]:
    """Extratos sem ISS em que o crédito veio menor numa proporção que pode ser o ISS (ex.: MAG: ISS em outro relatório)."""
    return [e for e in cands if not e.iss and e.bruto > 0 and Decimal("0") < e.liquido - t.valor <= e.bruto * ISS_MAX]


JUNTOS_AUTO = Decimal("0.005")  # aprendido: concilia sozinho se a diferença for até 0,5% da bruta somada


def _juntos(cands, t: Transacao) -> list[tuple]:
    """Extratos da mesma seguradora pagos num crédito só, com diferença pequena de ISS (ex.: Youse: 2 extratos no
    mesmo dia, ISS recalculado pela seguradora). Mais próximos do valor primeiro."""
    from itertools import combinations

    livres = [e for e in cands if e.transacao_id is None and e.bruto > 0][:10]
    achados = []
    for n in (2, 3, 4):
        for comb in combinations(livres, n):
            if max(e.data for e in comb) - min(e.data for e in comb) > timedelta(days=5):
                continue
            soma = sum((e.liquido for e in comb), Decimal(0))
            if Decimal("0.05") < abs(t.valor - soma) <= sum((e.bruto for e in comb), Decimal(0)) * ISS_MAX:
                achados.append((comb, soma))
    return sorted(achados, key=lambda x: abs(t.valor - x[1]))[:3]


def pagar_juntos(db, exts, t: Transacao) -> None:
    """Concilia os extratos com o crédito e acerta o ISS (bruta - crédito), rateado pela bruta de cada um."""
    bruta = sum((e.bruto for e in exts), Decimal(0))
    iss_total = sum((e.liquido + (e.iss or 0) for e in exts), Decimal(0)) - t.valor  # mantém débitos/outros descontos
    resto = iss_total
    for i, e in enumerate(exts):
        parte = resto if i == len(exts) - 1 else (iss_total * e.bruto / bruta).quantize(Decimal("0.01"))
        resto -= parte
        aplicar_iss(db, e, t, parte)
        e.recebido_valor = e.liquido


def aplicar_iss(db, e: ExtratoComissao, t: Transacao, iss: Decimal) -> None:
    """ISS retido informado fora do extrato: rateia nas linhas (proporcional à bruta) e concilia com o crédito."""
    iss = Decimal(iss).quantize(Decimal("0.01"))
    linhas = db.scalars(select(Comissao).where(Comissao.extrato_id == e.id).order_by(Comissao.bruta)).all()
    pos = [c for c in linhas if c.bruta > 0]
    total = sum((c.bruta for c in pos), Decimal("0")) or Decimal("1")
    resto = iss
    for i, c in enumerate(pos):
        parte = resto if i == len(pos) - 1 else (iss * c.bruta / total).quantize(Decimal("0.01"))
        resto -= parte
        c.imposto, c.liquida = parte, c.bruta - parte
    e.liquido, e.iss = e.liquido - (iss - (e.iss or Decimal("0"))), iss
    e.recebido_valor, e.recebido_em, e.transacao_id = t.valor, t.data, t.id
    t.conciliada = True


def _iss_aprendido(db, entidade_id: int, seg: str, t: Transacao, cands) -> ExtratoComissao | None:
    """Seguradora que manda o ISS fora do extrato (aprendido): se a diferença bate com a alíquota de sempre, aplica sozinho."""
    r = db.scalar(select(RegraAprendida).where(RegraAprendida.entidade_id == entidade_id, RegraAprendida.tipo == "iss_fora",
                                               RegraAprendida.chave == seg, RegraAprendida.ativa.is_(True)))
    if not r:
        return None
    pct = Decimal(r.acao["pct"])
    for e in _sem_iss(cands, t):
        dif = e.liquido - t.valor
        if abs(dif / e.bruto - pct) <= ISS_TOL or abs(dif - e.bruto * pct) <= Decimal("0.05"):
            aplicar_iss(db, e, t, dif)
            r.vezes_aplicada += 1
            r.ultima_aplicacao = datetime.now(UTC)
            return e
    return None


def _resp_credito(db, p, opcao, valores, sempre, uid):
    t = db.get(Transacao, p.contexto["ids"][0])
    if opcao == "aguardar":
        raise _Manter()
    if opcao == "nao_extrato":
        t.conciliada = True
        return None
    if opcao == "manual":
        seg = p.contexto.get("seguradora") or "?"
        lancar_manual(db, p.entidade_id, t, seg)
        if sempre:
            return aprender(db, p.entidade_id, "credito_manual", seg,
                            f"{seg}: sem extrato — cada crédito vira comissão da CARTEIRA, origem KETTE", {"cliente": "CARTEIRA"}, uid)
        return None
    if opcao.startswith("varios:"):
        exts = [db.get(ExtratoComissao, int(x)) for x in opcao.split(":")[1].split(",")]
        if any(e is None or e.transacao_id is not None for e in exts):
            raise HTTPException(409, "Um desses extratos já foi conciliado")
        pagar_juntos(db, exts, t)
        if sempre:
            seg = p.contexto.get("seguradora") or exts[0].seguradora
            return aprender(db, p.entidade_id, "pagos_juntos", seg,
                            f"{seg}: vários extratos pagos num crédito só, com ISS recalculado (até 0,5% de diferença)", {}, uid)
        return None
    if opcao.startswith(("iss:", "issv:")):
        e = db.get(ExtratoComissao, int(opcao.split(":")[1]))
        if opcao.startswith("issv:"):
            txt = str(valores.get("iss") or "").replace("R$", "").strip()
            try:
                iss = Decimal(txt.replace(".", "").replace(",", ".") if "," in txt else txt)
            except Exception as x:  # noqa: BLE001
                raise HTTPException(422, "Informe o valor do ISS (ex.: 12,34)") from x
            if iss <= 0 or iss >= e.bruto:
                raise HTTPException(422, "ISS fora do esperado")
        else:
            iss = e.liquido - t.valor
        aplicar_iss(db, e, t, iss)
        if sempre and e.bruto:
            seg = p.contexto.get("seguradora") or e.seguradora
            return aprender(db, p.entidade_id, "iss_fora", seg, f"{seg}: ISS fora do extrato, {iss / e.bruto:.2%} da bruta (confere a cada crédito)",
                            {"pct": str((iss / e.bruto).quantize(Decimal("0.000001")))}, uid)
        return None
    e = db.get(ExtratoComissao, int(opcao.split(":")[1]))
    e.recebido_valor, e.recebido_em, e.transacao_id = t.valor, t.data, t.id
    t.conciliada = True
    return None


def lancar_manual(db: Session, entidade_id: int, t: Transacao, seg: str) -> ExtratoComissao:
    """Seguradora que paga sem extrato (ex.: Unimed carteira): o crédito do banco vira um extrato com uma linha
    CARTEIRA, origem KETTE, já conciliado. O ramo segue o que a seguradora costuma ter."""
    from app.services import comissoes
    from app.services.extratos_seguradoras import Extrato, Grupo

    codigo = f"{seg}-{t.data:%d%m%Y}-M{t.id}"
    ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.codigo == codigo))
    if ext is None:
        ramo = db.scalar(select(Comissao.ramo).where(Comissao.entidade_id == entidade_id, Comissao.seguradora == seg,
                                                     Comissao.ramo.not_in(("?", "BONIFICACAO")))
                         .group_by(Comissao.ramo).order_by(func.count().desc()).limit(1)) or "?"
        g = Grupo("", ramo, "CARTEIRA", bruta=t.valor, origem_fixa="KETTE")
        e = Extrato(codigo, seg, t.data, f"{seg} · crédito de {t.data:%d/%m/%Y} sem extrato (lançamento manual)",
                    t.valor, Decimal("0"), t.valor, grupos=[g], linhas=1)
        comissoes.gravar(db, entidade_id, [e], "manual")
        ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.codigo == codigo))
        if ext is None:  # o mesmo valor já estava na planilha: as linhas foram ligadas ao extrato dela
            return None
    ext.recebido_valor, ext.recebido_em, ext.transacao_id = t.valor, t.data, t.id
    t.conciliada = True
    return ext


class _Manter(Exception):
    """A resposta mantém a pendência aberta (ex.: aguardar o extrato)."""


# ----------------------------------------------------------------- 3..5, 7) comissões
def combos_vinculo(db, entidade_id: int) -> list[tuple]:
    linhas = db.execute(select(Comissao.origem, Comissao.produtor, Comissao.parceiro).where(
        Comissao.entidade_id == entidade_id, Comissao.origem.is_not(None))).all()
    from app.services.comissoes import normalizar_vinculo

    return [c for c, _ in Counter(normalizar_vinculo(*l) for l in linhas).most_common(5)]


def revisar_vinculos(db: Session, entidade_id: int) -> int:
    """Perguntas de "quem vendeu" abertas: tenta de novo pelo e-mail; as que se resolvem são fechadas."""
    from app.services import email_busca

    if not email_busca.configurado():
        return 0
    fechadas = 0
    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "vinculo",
                                                Pendencia.status == "aberta")).all():
        ids = (p.contexto or {}).get("ids", [])
        perguntar_vinculo(db, entidade_id, p.chave, p.contexto.get("cliente") or "", p.contexto.get("seguradora") or "", ids,
                          combos_vinculo(db, entidade_id))
        db.flush()
        cs = db.scalars(select(Comissao).where(Comissao.id.in_(ids))).all()
        if cs and all(c.origem for c in cs):
            p.status, p.resolvida_em = "resolvida", datetime.now(UTC)
            p.resposta = {"opcao": "email", "valores": {}, "sempre": True}
            fechadas += 1
    fechadas += _vinculos_soltos(db, entidade_id)
    db.commit()
    return fechadas


def _vinculos_soltos(db: Session, entidade_id: int, meses: int = 4) -> int:
    """Comissões recentes sem origem/produtor/parceiro e sem pergunta aberta (pergunta descartada, extrato refeito,
    linha da planilha): tenta pelo e-mail; o que não resolver vira pergunta."""
    from app.services.comissoes import chave_vinculo

    abertas = set(db.scalars(select(Pendencia.chave).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "vinculo",
                                                           Pendencia.status == "aberta")))
    desde = date.today().replace(day=1) - timedelta(days=31 * (meses - 1))
    grupos: dict[str, list[Comissao]] = defaultdict(list)
    for c in db.scalars(select(Comissao).where(Comissao.entidade_id == entidade_id, Comissao.data >= desde, Comissao.bruta > 0,
                                               Comissao.origem.is_(None), Comissao.produtor.is_(None), Comissao.parceiro.is_(None))):
        k = chave_vinculo(c.seguradora, c.cliente or "", c.ramo)
        if k not in abertas:
            grupos[k].append(c)
    resolvidas = 0
    combos = combos_vinculo(db, entidade_id) if grupos else []
    # os mais recentes primeiro; no máximo 30 por vez (cada um é uma busca no e-mail)
    for k, cs in sorted(grupos.items(), key=lambda x: max(c.data for c in x[1]), reverse=True)[:30]:
        r = regra(db, entidade_id, "vinculo", k)
        if r:  # já respondido antes: aplica
            for c in cs:
                c.origem, c.produtor, c.parceiro = r.acao.get("origem"), r.acao.get("produtor"), r.acao.get("parceiro")  # normalizado ao gravar
            resolvidas += 1
            continue
        perguntar_vinculo(db, entidade_id, k, cs[0].cliente or "", cs[0].seguradora, [c.id for c in cs], combos)
        db.flush()
        resolvidas += all(c.origem for c in cs)
    return resolvidas


def _origem_no_fechamento(db, entidade_id: int, cliente: str) -> str | None:
    """Origem do cliente na planilha FECHAMENTO (linha mais recente), em qualquer seguradora."""
    from app.models import PropostaFechamento
    from app.services.comissoes import _nome_chave, nomes_batem

    nome = _nome_chave(cliente)
    cands = [p for p in db.scalars(select(PropostaFechamento).where(PropostaFechamento.entidade_id == entidade_id,
                                                                    PropostaFechamento.origem.is_not(None)))
             if nomes_batem(nome, _nome_chave(p.cliente))]
    return max(cands, key=lambda p: (p.ano, p.mes, p.linha)).origem.strip().upper() if cands else None


def perguntar_vinculo(db, entidade_id: int, chave: str, cliente: str, seguradora: str, ids: list[int], combos: list[tuple]):
    from app.services import email_busca

    opcoes = [{"id": "c:" + "|".join(x or "" for x in c), "rotulo": " / ".join(x or "—" for x in c)} for c in combos]
    opcoes.append({"id": "informar", "rotulo": "Informar origem, produtor e parceiro", "campos": ["origem", "produtor", "parceiro"]})
    # a proposta no e-mail diz o parceiro (PARCEIRO - TRUST / Indicação: Bob / INDICAÇÃO MINHA)
    achados = email_busca.consultar(db, entidade_id, cliente, seguradora)
    # a proposta do e-mail resolve sozinha? (remetente = produtora; INDICAÇÃO MINHA / PARCEIRO - X)
    origens: dict[tuple, str] = {}
    for o, pr, pa, _n in db.execute(select(Comissao.origem, Comissao.produtor, Comissao.parceiro, func.count(Comissao.id)).where(
            Comissao.entidade_id == entidade_id, Comissao.origem.is_not(None), Comissao.produtor.is_not(None),
            Comissao.parceiro.is_not(None)).group_by(Comissao.origem, Comissao.produtor, Comissao.parceiro)
            .order_by(func.count(Comissao.id))).all():
        origens[(pr.upper(), pa.upper())] = o  # o mais usado fica por último
    achou = email_busca.vinculo(achados, origens, _origem_no_fechamento(db, entidade_id, cliente))
    if achou:
        (o, pr, pa), a = achou
        for c in db.scalars(select(Comissao).where(Comissao.id.in_(ids))):
            c.origem, c.produtor, c.parceiro = o, pr, pa
            c.observacao = _sem_obs(c.observacao, "VERIFICAR: SEM VÍNCULO")
        aprender(db, entidade_id, "vinculo", chave,
                 f"{cliente} ({seguradora}) → {o} / {pr} / {pa} · pelo e-mail {email_busca.citar(a)}"[:255],
                 {"origem": o, "produtor": pr, "parceiro": pa, "fonte": "email"}, None)
        return
    nota, sugestao = "", None
    if achados:
        partes = []
        for a in achados[:3]:
            quem = a["parceiro"] or ("indicação da própria produtora" if a["indicacao_propria"] else "sem parceiro no texto")
            partes.append(f"{email_busca.citar(a)} → {quem}")
        nota = " No e-mail: " + "; ".join(partes) + "."
        parceiros, _ = email_busca.melhor(achados, "parceiro")
        if len(parceiros) == 1:
            par = _norm(next(iter(parceiros)))
            cand = [o["id"] for o, c in zip(opcoes, combos) if _norm(c[2] or "") == par]
            sugestao = cand[0] if len(cand) == 1 else None
    por_que = email_busca.motivo(achados, origens, _origem_no_fechamento(db, entidade_id, cliente))
    perguntar(db, entidade_id, "vinculo", chave, f"Quem vendeu {cliente[:90]} ({seguradora})?",
              f"Cliente não encontrado na BASE nem no FECHAMENTO.{nota} E-mail: {por_que} "
              "Responda uma vez e marque 'sempre' para os próximos extratos.",
              {"ids": ids, "cliente": cliente, "seguradora": seguradora}, opcoes, sugestao)


def _resp_vinculo(db, p, opcao, valores, sempre, uid):
    if opcao.startswith("c:"):
        o, pr, pa = (x or None for x in opcao[2:].split("|"))
    else:
        o, pr, pa = ((valores.get(k) or "").strip().upper() or None for k in ("origem", "produtor", "parceiro"))
    from app.services.comissoes import ORIGENS, normalizar_vinculo

    if not o:
        raise HTTPException(422, "Informe pelo menos a origem")
    o, pr, pa = normalizar_vinculo(o, pr, pa)
    if o not in ORIGENS:
        raise HTTPException(422, "Origem só pode ser KETTE, ISADORA ou ATUALPREV")
    for c in db.scalars(select(Comissao).where(Comissao.id.in_(p.contexto.get("ids", [])))):
        c.origem, c.produtor, c.parceiro = o, pr, pa
        c.observacao = _sem_obs(c.observacao, "VERIFICAR: SEM VÍNCULO")
    if sempre:
        return aprender(db, p.entidade_id, "vinculo", p.chave, f"{p.contexto.get('cliente')} ({p.contexto.get('seguradora')}) → {o} / {pr or '—'} / {pa or '—'}",
                        {"origem": o, "produtor": pr, "parceiro": pa}, uid)
    return None


def _sem_obs(obs: str | None, tirar: str) -> str | None:
    partes = [x for x in (obs or "").split(" | ") if x and not x.startswith(tirar)]
    return " | ".join(partes) or None


def _resp_ramo(db, p, opcao, valores, sempre, uid):
    ramo = (valores.get("ramo") or "").strip().upper() if opcao == "OUTRO" else opcao
    if not ramo:
        raise HTTPException(422, "Informe o ramo")
    from app.services.comissoes import _nome_chave, chave_ramo, nomes_batem
    from app.services.fechamento import norm_seguradora

    seg, cli = p.contexto.get("seguradora") or "", p.contexto.get("cliente") or ""
    ids = set(p.contexto.get("ids", []))
    # as outras linhas do mesmo cliente nessa seguradora ainda sem ramo (outra apólice, sem apólice, planilha) também
    mesmas = [c for c in db.scalars(select(Comissao).where(Comissao.entidade_id == p.entidade_id, Comissao.ramo.in_(["?", ""])))
              if norm_seguradora(c.seguradora) == norm_seguradora(seg) and nomes_batem(_nome_chave(c.cliente or ""), _nome_chave(cli))]
    for c in [*db.scalars(select(Comissao).where(Comissao.id.in_(ids))), *(c for c in mesmas if c.id not in ids)]:
        c.ramo = ramo
        c.observacao = _sem_obs(c.observacao, "VERIFICAR RAMO")
    if sempre:
        k_nome = chave_ramo(seg, None, cli)
        if k_nome != p.chave:
            aprender(db, p.entidade_id, "ramo", k_nome, f"{cli} ({seg}) → {ramo}", {"ramo": ramo}, uid)
        return aprender(db, p.entidade_id, "ramo", p.chave, f"{cli} ({seg}) → {ramo}", {"ramo": ramo}, uid)
    return None


def _resp_ramo_detalhe(db, p, opcao, valores, sempre, uid):
    det = (valores.get("ramo_detalhe") or "").strip() if opcao == "OUTRO" else opcao
    if not det:
        raise HTTPException(422, "Informe o ramo")
    det = det if det != det.upper() else det.title()
    auto = det in ("Automóvel", "Frota")
    for c in db.scalars(select(Comissao).where(Comissao.id.in_(p.contexto.get("ids", [])))):
        c.ramo_detalhe = det
        if auto:
            c.ramo = "AUTO"  # o extrato tinha vindo como RE, mas é automóvel
    # sempre aprende: a chave é a apólice, então as próximas parcelas dela saem com o mesmo ramo
    from app.services.comissoes import _nome_chave
    from app.services.fechamento import norm_seguradora

    cod = p.contexto.get("ramo_codigo")
    ck = f"{norm_seguradora(p.contexto.get('seguradora') or '')}|{_nome_chave(p.contexto.get('cliente') or '')}"
    r = aprender(db, p.entidade_id, "ramo_detalhe", p.chave,
                 f"{p.contexto.get('cliente')} ({p.contexto.get('seguradora')}) → {det}",
                 {"ramo_detalhe": det, "cliente_chave": ck, "ramo_codigo": cod}, uid)
    if cod and valores.get("por_codigo"):
        # vale para todo esse código de ramo da seguradora (ex.: Porto 114 = Residencial)
        aprender(db, p.entidade_id, "ramo_codigo", f"{p.contexto.get('seguradora')}|{cod}",
                 f"{p.contexto.get('seguradora')}, código do ramo {cod} → {det}", {"ramo_detalhe": det}, uid)
        db.flush()
        from app.services import ramos

        ramos.detalhar(db, p.entidade_id, perguntar=False)  # aplica aos outros e fecha as perguntas do mesmo código
    else:
        db.flush()
        from app.services import ramos

        ramos.detalhar(db, p.entidade_id, perguntar=False)  # as outras linhas do mesmo cliente saem na hora
    return r


TRATAMENTO_NEGATIVO = {"ESTORNO": "Estorno", "CANCELAMENTO": "Cancelamento", "COCORRETAGEM": "Cocorretagem (TRUST CCC)", "AJUSTE": "Ajuste"}


def aplicar_negativo(c: Comissao, tratamento: str):
    c.observacao = _sem_obs(c.observacao, "NEGATIVO:")
    c.observacao = " | ".join(x for x in (c.observacao, tratamento) if x)
    if tratamento == "COCORRETAGEM":
        c.parceiro = "TRUST CCC"


def _resp_negativo(db, p, opcao, valores, sempre, uid):
    for c in db.scalars(select(Comissao).where(Comissao.id.in_(p.contexto.get("ids", [])))):
        aplicar_negativo(c, opcao)
    if sempre:
        seg = p.contexto.get("seguradora", "")
        return aprender(db, p.entidade_id, "negativo", seg, f"Negativos da {seg} → {TRATAMENTO_NEGATIVO[opcao]}", {"tratamento": opcao}, uid)
    return None


def _resp_divergencia(db, p, opcao, valores, sempre, uid):
    e = db.get(ExtratoComissao, p.contexto.get("extrato_id"))
    if opcao == "excluir" and e:
        for c in db.scalars(select(Comissao).where(Comissao.extrato_id == e.id)):
            db.delete(c)
        db.delete(e)
        return None
    if sempre:
        seg = p.contexto.get("seguradora", "")
        return aprender(db, p.entidade_id, "aceitar_divergencia", seg, f"Aceitar diferenças nos extratos da {seg}", {}, uid)
    return None


def _resp_arquivo(db, p, opcao, valores, sempre, uid):
    if opcao == "ignorar":
        return aprender(db, p.entidade_id, "ignorar_arquivo", p.chave, f"Ignorar arquivos como {p.contexto.get('exemplo', p.chave)}", {}, uid)
    return None


def _resp_novo(db, p, opcao, valores, sempre, uid):
    from app.services.previsao import classificar_novos

    r = aprender(db, p.entidade_id, "novo_negocio", p.chave, f"{p.titulo[:-1]}: {'sim' if opcao == 'sim' else 'não'}",
                 {"novo": opcao == "sim"}, uid)
    db.flush()
    classificar_novos(db, p.entidade_id)
    return r


RESPONDER = {
    "categoria": _resp_categoria, "pagador": _resp_pagador, "credito_sem_extrato": _resp_credito, "vinculo": _resp_vinculo,
    "ramo": _resp_ramo, "ramo_detalhe": _resp_ramo_detalhe, "negativo": _resp_negativo, "divergencia": _resp_divergencia, "arquivo": _resp_arquivo,
    "novo_negocio": _resp_novo,
}


def responder(db: Session, p: Pendencia, opcao: str, valores: dict | None, sempre: bool, usuario_id: int | None) -> Pendencia:
    _carregar_extensoes()
    if p.status != "aberta":
        raise HTTPException(409, "Esta pendência já foi resolvida")
    validas = {o["id"] for o in p.opcoes}
    if opcao not in validas:
        raise HTTPException(422, "Opção inválida")
    try:
        r = RESPONDER[p.tipo](db, p, opcao, valores or {}, sempre, usuario_id)
    except _Manter:
        db.commit()
        return p
    p.status, p.resposta, p.resolvida_em, p.resolvida_por = "resolvida", {"opcao": opcao, "valores": valores or {}, "sempre": sempre}, datetime.now(UTC), usuario_id
    p.regra_id = r.id if r else None
    db.commit()
    return p


def _carregar_extensoes():
    import app.services.conciliacao_pagar  # noqa: F401  (registra os tipos de pergunta do PAGAR)
    import app.services.documentos_pagar  # noqa: F401  (boletos e recibos)
    import app.services.parceiros  # noqa: F401  (comissão que continua o seguro de um parceiro)
    import app.services.apolice_nova  # noqa: F401  (apólice nova de cliente da BASE: é de parceiro?)
    import app.services.socios  # noqa: F401  (retirada de sócio ou despesa?)


def apos_importar_banco(db: Session, entidade_id: int) -> None:
    """Depois de um extrato bancário: conciliar créditos de comissão e perguntar o que ficou sem categoria."""
    conciliar_receber(db, entidade_id)
    gerar_categorias(db, entidade_id)


def descartar_arquivos_mensagem_antiga(db: Session, entidade_id: int) -> int:
    """Perguntas de "arquivo não reconhecido" criadas antes da lista de formatos aceitos (mensagem "aceitos hoje: ...")."""
    from datetime import UTC, datetime

    velhas = db.scalars(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "arquivo",
                                                Pendencia.status == "aberta", Pendencia.descricao.like("%aceitos hoje%"))).all()
    for p in velhas:
        p.status, p.resolvida_em = "descartada", datetime.now(UTC)
    if velhas:
        db.commit()
    return len(velhas)
