"""Boletos e recibos de salário enviados antes do pagamento: acertam a previsão (conta a pagar) e ficam anexados.

Lê o PDF (recibo de pagamento de salário: funcionário, competência e líquido; boleto: beneficiário/sacador, CNPJ,
vencimento e valor, ou a linha digitável) e o nome do arquivo no padrão do escritório
("04-12-2026_GIOVANNA_SAL_11-2026_AP_2025_93.pdf": data, quem, AP = a pagar, valor). Acha a previsão em aberto
(regra aprendida > CNPJ do fornecedor > nome na descrição) e passa a valer o valor e o vencimento do documento.
Sem previsão certa: pergunta na Central de decisões e aprende.
"""

import base64
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.cripto import cifrar_bytes
from app.models import Categoria, Contraparte, Natureza, StatusTitulo, TipoTitulo, Titulo
from app.services import boleto, decisoes

MESES = {"JANEIRO": 1, "FEVEREIRO": 2, "MARCO": 3, "ABRIL": 4, "MAIO": 5, "JUNHO": 6, "JULHO": 7, "AGOSTO": 8,
         "SETEMBRO": 9, "OUTUBRO": 10, "NOVEMBRO": 11, "DEZEMBRO": 12}
_IGNORAR = {"SAL", "SALARIO", "AP", "AR", "BOLETO", "RECIBO", "PAGTO", "PAGAMENTO", "LTDA", "S/A", "SA", "DE", "DA", "DO",
            "DOS", "DAS", "E", "ME", "EIRELI", "PAGAMENTOS",
            # palavras de razão social que não dizem quem é (senão "SERV" casa com qualquer "SERVICOS")
            "SERV", "SERVICO", "SERVICOS", "COMERCIO", "COM", "LOCACAO", "EQUIP", "EQUIPAMENTOS", "INFORMATICA", "TECNOLOGIA",
            "SOLUCOES", "CONSULTORIA", "ASSESSORIA", "ADMINISTRADORA", "ADMINISTRACAO", "EMPRESA", "GRUPO", "CIA", "COMPANHIA",
            "PARTICIPACOES", "BRASIL", "INDUSTRIA", "IMP", "EXP", "REPRESENTACOES", "NACIONAL", "LIMITADA"}
ANEXO_MAX = 5 * 1024 * 1024


@dataclass
class Documento:
    arquivo: str
    tipo: str = "boleto"  # boleto | salario
    nome: str = ""  # funcionário ou fornecedor
    cnpj: str | None = None
    valor: Decimal | None = None
    vencimento: date | None = None
    competencia: date | None = None
    barra: str | None = None  # código de barras (44 dígitos) do boleto
    unidade: str | None = None  # "Unidade: 102" do boleto de condomínio
    numeros_arquivo: list[str] = field(default_factory=list)  # "TX_COND_SL_102" no nome do arquivo
    avisos: list[str] = field(default_factory=list)

    @property
    def refs(self) -> list[str]:
        """Números que separam contas do mesmo fornecedor: sala/unidade 102 x 104, apto, contrato."""
        nums = re.findall(r"(?<!\d)\d{1,6}(?!\d)", self.nome or "")
        return list(dict.fromkeys(nums + self.numeros_arquivo + ([self.unidade] if self.unidade else [])))

    @property
    def chave_antiga(self) -> str:
        if self.cnpj:
            return f"cnpj:{self.cnpj}"
        return f"{self.tipo}:" + " ".join(_tokens(self.nome)[:3])

    @property
    def chave(self) -> str:
        """Quem é, estável mês a mês (para a regra aprendida); com a unidade, cada sala tem a sua regra."""
        return self.chave_antiga + (" #" + "-".join(self.refs) if self.refs else "")


@dataclass
class Resultado:
    arquivo: str
    tipo: str
    nome: str
    valor: Decimal | None
    vencimento: date | None
    situacao: str  # ajustado | igual | pergunta | erro
    mensagem: str
    titulo_id: int | None = None


def _sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn").upper()


def _tokens(t: str) -> list[str]:
    return [x for x in re.findall(r"[A-Z]{3,}", _sem_acento(t)) if x not in _IGNORAR]


def _br(t: str) -> Decimal:
    return Decimal(t.replace(".", "").replace(",", "."))


def _dmy(t: str) -> date:
    d, m, a = (int(x) for x in re.split(r"[/\-.]", t))
    return date(a, m, d)


def _padrao(nome: str | None) -> str:
    """'05-12-2026 TX COND SL 104 AP 590,00.pdf' (espaços, como o Windows/navegador às vezes deixa) = com '_'."""
    return re.sub(r"\s+", "_", (nome or "").strip())


def e_documento(nome: str) -> bool:
    """Arquivo no padrão do escritório para contas a pagar: ..._AP_<valor>.pdf"""
    return bool(re.search(r"_AP_\d+[_,.]\d{2}\.\w+$", _padrao(nome), re.I))


def _numeros_do_arquivo(arquivo: str) -> list[str]:
    m = re.match(r"^\d{2}[-_.]\d{2}[-_.]\d{4}_(.+?)_AP_\d+[_,.]\d{2}\.\w+$", _padrao(arquivo), re.I)
    if not m:
        return []
    meio = re.sub(r"\d{2}[-_.]\d{4}", " ", m.group(1)).replace("_", " ")  # tira a competência (SAL_11-2026)
    return re.findall(r"(?<!\d)\d{1,6}(?!\d)", meio)


def _do_nome(doc: Documento) -> None:
    m = re.match(r"^(\d{2})[-_.](\d{2})[-_.](\d{4})_(.+?)_AP_(\d+)[_,.](\d{2})\.\w+$", _padrao(doc.arquivo), re.I)
    if not m:
        return
    data = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    valor = Decimal(f"{m.group(5)}.{m.group(6)}")
    meio = m.group(4)
    comp = re.search(r"(\d{2})[-_.](\d{4})", meio)
    if re.search(r"(^|_)SAL(ARIO)?(_|$)", meio, re.I):
        doc.tipo = "salario"
    if comp and not doc.competencia:
        doc.competencia = date(int(comp.group(2)), int(comp.group(1)), 1)
    doc.numeros_arquivo = _numeros_do_arquivo(doc.arquivo)
    if not doc.nome:
        doc.nome = " ".join(re.sub(r"(\d{2}[-_.]\d{4})|SAL(ARIO)?", " ", meio.replace("_", " "), flags=re.I).split())
    if doc.valor is None:
        doc.valor = valor
    elif abs(doc.valor - valor) > Decimal("0.01"):
        doc.avisos.append(f"Valor no nome do arquivo (R$ {valor}) diferente do documento (R$ {doc.valor}): usei o do documento.")
    if doc.vencimento is None:
        doc.vencimento = data


def ler(conteudo: bytes, arquivo: str, excluir: set[str] | None = None) -> Documento:
    from app.services.extratos_seguradoras import texto_de_pdf

    doc = Documento(arquivo=arquivo)
    txt = ""
    pdf = arquivo.lower().endswith(".pdf")
    if pdf:
        try:
            txt = texto_de_pdf(conteudo)
        except Exception:  # noqa: BLE001 - PDF ilegível: fica só o nome do arquivo
            doc.avisos.append("Não consegui ler o PDF; usei o nome do arquivo.")
    up = _sem_acento(txt)
    if "VALOR LIQUIDO" in up and "FUNCIONARIO" in up:
        doc.tipo = "salario"
        try:  # o leitor "cru" (pypdf) dá outra ordem do texto: os dois juntos cobrem os modelos de recibo
            import io

            import pypdf

            txt += "\n" + "\n".join((pg.extract_text() or "") for pg in pypdf.PdfReader(io.BytesIO(conteudo)).pages)
        except Exception:  # noqa: BLE001
            pass
        mn = (re.search(r"Nome do Funcion[^\n]*\n\s*\d*\s*([^\d\n]{5,}?)\s+\d", txt)
              or re.search(r"\n\s*([^\d\n]{5,}?)\s*\n\s*Nome do Funcion", txt))
        if mn:
            doc.nome = " ".join(mn.group(1).split()).upper()
        ml = re.search(r"Valor L[ií]quido\s*\n?\s*([\d.]+,\d{2})", txt)
        if ml:
            doc.valor = _br(ml.group(1))
        mc = re.search(r"(JANEIRO|FEVEREIRO|MARCO|ABRIL|MAIO|JUNHO|JULHO|AGOSTO|SETEMBRO|OUTUBRO|NOVEMBRO|DEZEMBRO) DE (\d{4})", up)
        if mc:
            doc.competencia = date(int(mc.group(2)), MESES[mc.group(1)], 1)
        vals = [_br(x) for x in re.findall(r"^\s*(\d{1,3}(?:\.\d{3})*,\d{2})\s*$", txt, re.M)]
        for a, b, c in zip(vals, vals[1:], vals[2:]):  # total de vencimentos, de descontos e o líquido
            if doc.valor is None and a > 0 and c > 0 and a - b == c:
                doc.valor = c
                break
    else:
        # código de barras: linha digitável no texto ou, se só houver a imagem, lido do desenho
        doc.barra = boleto.do_texto(txt) or (boleto.da_imagem(conteudo, pdf) if pdf or re.search(r"\.(png|jpe?g)$", arquivo, re.I) else None)
        if doc.barra:
            doc.valor, doc.vencimento = boleto.dados(doc.barra)
    if doc.tipo == "boleto" and txt:
        mv = (re.search(r"Data de Vencimento[\s\S]{0,150}?(\d{2}/\d{2}/\d{4})", txt)
              or re.search(r"(\d{2}/\d{2}/\d{4})\s*\n\s*Data de Vencimento", txt))
        if mv and not doc.vencimento:
            doc.vencimento = _dmy(mv.group(1))
        mval = (re.search(r"Valor do Documento[\s\S]{0,60}?(\d{1,3}(?:\.\d{3})*,\d{2})", txt)
                or re.search(r"(\d{1,3}(?:\.\d{3})*,\d{2})\s*\n\s*\(=\)\s*Valor do Documento", txt))
        if mval and doc.valor is None:
            doc.valor = _br(mval.group(1))
        mu = re.search(r"Unidade(?:\(s\))?\s*:\s*(\d{1,6})(?!\d)", txt)
        if mu:
            doc.unidade = mu.group(1)
        # quem vende é o sacador/avalista quando há intermediário de cobrança (ex.: Segfy via Pagar.me)
        padroes = (
            r"Sacador/Avalista:\s*(.+?)\s+CNPJ/CPF:\s*([\d./-]+)",
            r"Benefici[aá]rio[^\n]*\n(?:[^\n]*\n)??\s*([^\n]+?)\s+CNPJ\s*:?\s*([\d./-]{14,18})",
            r"Benefici[aá]rio\s+([^\n]+?)\s*-?\s*CNPJ\s*:?\s*([\d./-]{14,18})",  # "Beneficiário NOME LTDA - CNPJ 00.000..."
            r"CPF/CNPJ do Benefici[aá]rio[^\n]*\n\s*([^\n]+?)\s+(\d{14}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})",  # cabeçalho e linha abaixo
        )
        for pad in padroes:
            achou = False
            for m in re.finditer(pad, txt):
                cnpj = re.sub(r"\D", "", m.group(2))
                if len(cnpj) != 14 or cnpj in (excluir or ()):  # o CNPJ do pagador (a própria empresa) não é o fornecedor
                    continue
                doc.nome, doc.cnpj = " ".join(m.group(1).split()).strip(" -"), cnpj
                achou = True
                break
            if achou:
                break
    _do_nome(doc)
    if doc.valor is None:
        raise ValueError(f"{arquivo}: não achei o valor (nem no PDF nem no nome do arquivo ..._AP_123_45.pdf)")
    return doc


def _bate_nome(doc_toks: list[str], texto: str) -> bool:
    ts = _tokens(texto)
    return any(a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))) for a in doc_toks for b in ts)


def _pela_unidade(doc: Documento, cs: list[Titulo]) -> list[Titulo]:
    """Mesmo fornecedor e valor (condomínio das salas 102 e 104): fica a conta cuja descrição tem o número do documento."""
    if not doc.refs or len(cs) < 2:
        return cs
    def tem(l: Titulo, n: str) -> bool:
        return bool(re.search(rf"(?<!\d)0*{n.lstrip('0') or '0'}(?!\d)", l.descricao or ""))
    com = [l for l in cs if any(tem(l, n) for n in doc.refs)]
    return com or cs


def _candidatos(db: Session, eid: int, doc: Documento) -> tuple[list[Titulo], str]:
    """Contas em aberto que o documento pode acertar e como foram achadas (regra | cnpj | nome)."""
    from app.services.conciliacao_pagar import chave_titulo

    ref = doc.vencimento or (doc.competencia + timedelta(days=36) if doc.competencia else date.today())
    abertos = db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
        Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR, Titulo.status.in_([StatusTitulo.ABERTO, StatusTitulo.PARCIAL]),
        Titulo.vencimento.between(ref - timedelta(days=40), ref + timedelta(days=40)))).all()
    perto = lambda l: abs((l.vencimento - ref).days)  # noqa: E731
    # regra aprendida antes da unidade entrar na chave só vale para documento sem número (senão 104 cairia na 102)
    r = decisoes.regra(db, eid, "documento_pagar", doc.chave) or (
        None if doc.refs else decisoes.regra(db, eid, "documento_pagar", doc.chave_antiga))
    if r and r.acao.get("titulo"):
        cs = [l for l in abertos if chave_titulo(l) == r.acao["titulo"] and perto(l) <= 25]
        if cs:
            return [min(cs, key=perto)], "regra"
    if doc.cnpj:
        cps = {c.id for c in db.scalars(select(Contraparte).where(Contraparte.entidade_id == eid, Contraparte.documento == doc.cnpj))}
        cs = _pela_unidade(doc, [l for l in abertos if l.contraparte_id in cps and perto(l) <= 25])
        if cs:
            return sorted(cs, key=lambda l: (perto(l), abs(l.saldo - doc.valor))), "cnpj"
    nomes_cp = {c.id: c.nome for c in db.scalars(select(Contraparte).where(Contraparte.entidade_id == eid))}
    # o nome do PDF (beneficiário/sacador) ou o que o escritório escreveu no nome do arquivo (TX_COND_SL_102)
    m = re.match(r"^\d{2}[-_.]\d{2}[-_.]\d{4}_(.+?)_AP_", _padrao(doc.arquivo), re.I)
    nomes = [t for t in (_tokens(doc.nome), _tokens(m.group(1).replace("_", " ")) if m else []) if t]
    na_desc = [l for l in abertos if perto(l) <= 25 and any(_bate_nome(t, l.descricao) for t in nomes)]
    cs = na_desc or [l for l in abertos if perto(l) <= 25 and any(_bate_nome(t, nomes_cp.get(l.contraparte_id, "")) for t in nomes)]
    if doc.tipo == "salario":
        cs = [l for l in cs if re.search(r"SAL", _sem_acento(l.descricao))
              and (not doc.competencia or not re.search(r"\d{2}/\d{4}", l.descricao)
                   or f"{doc.competencia:%m/%Y}" in l.descricao)]
    cs = _pela_unidade(doc, cs)
    return sorted(cs, key=lambda l: (perto(l), abs(l.saldo - doc.valor))), "nome"


def aplicar(db: Session, doc: Documento, tit: Titulo, conteudo: bytes | None) -> str:
    from app.services.conciliacao_pagar import ajustar_ao_pago

    antes, venc_antes = tit.saldo, tit.vencimento
    ajustar_ao_pago(tit, doc.valor)
    if doc.tipo == "boleto" and doc.vencimento:
        tit.vencimento = doc.vencimento
    if conteudo and len(conteudo) <= ANEXO_MAX:
        tit.anexo, tit.anexo_nome = cifrar_bytes(conteudo), doc.arquivo[:255]
        tit.linha_digitavel = boleto.linha_digitavel(doc.barra) if doc.barra else ""
    if abs(antes - doc.valor) <= Decimal("0.05"):
        return f"{tit.descricao}: valor já era R$ {doc.valor}; documento anexado"
    return (f"{tit.descricao}: previsão R$ {antes} → R$ {doc.valor}"
            + (f", vencimento {tit.vencimento:%d/%m/%Y}" if tit.vencimento != venc_antes else "") + "; documento anexado")


def _valor_parecido(previsto: Decimal, documento: Decimal) -> bool:
    """Reajuste, salário com hora extra, conta de consumo: até 50% de diferença ainda é a mesma conta."""
    maior = max(abs(previsto), abs(documento))
    return not maior or abs(previsto - documento) <= maior * Decimal("0.5")


def processar(db: Session, eid: int, conteudo: bytes, arquivo: str) -> Resultado:
    from app.models import Entidade

    ent = db.get(Entidade, eid)
    try:
        doc = ler(conteudo, arquivo, {ent.documento} if ent and ent.documento else None)
    except ValueError as e:
        return Resultado(arquivo, "?", "", None, None, "erro", str(e))
    cs, como = _candidatos(db, eid, doc)
    r = Resultado(arquivo, doc.tipo, doc.nome, doc.valor, doc.vencimento, "ajustado", "")
    unico = len(cs) == 1 or (len(cs) > 1 and abs(cs[0].saldo - doc.valor) <= Decimal("0.05")
                             and abs(cs[1].saldo - doc.valor) > Decimal("0.05"))
    if unico and como != "regra" and not _valor_parecido(cs[0].saldo, doc.valor):
        unico = False  # achou pelo nome/CNPJ mas o valor é outro (R$ 590 x R$ 175): pergunta antes de mexer
    if cs and unico:
        r.titulo_id = cs[0].id
        r.mensagem = aplicar(db, doc, cs[0], conteudo)
        decisoes.fechar_pergunta(db, eid, "documento_pagar", _chave_pergunta(doc))
        _fechar_do_mesmo_arquivo(db, eid, doc)
    elif not cs and (regra := decisoes.regra(db, eid, "documento_pagar", doc.chave)) and regra.acao.get("criar"):
        c = regra.acao["criar"]
        tit = _criar(db, eid, doc, c["categoria_id"], c["descricao"], conteudo)
        r.titulo_id, r.situacao = tit.id, "criado"
        r.mensagem = f"Conta a pagar criada (regra aprendida): {tit.descricao} R$ {doc.valor}; documento anexado"
    else:
        r.situacao = "pergunta"
        r.mensagem = "Não achei a previsão com certeza: virou pergunta na Central de decisões."
        _perguntar(db, eid, doc, conteudo, cs)
    if doc.avisos:
        r.mensagem += " · " + " ".join(doc.avisos)
    db.commit()
    return r


def _fechar_do_mesmo_arquivo(db: Session, eid: int, doc: Documento) -> None:
    """Pergunta aberta por versão anterior para este mesmo boleto (outra chave): sai da Central quando ele é resolvido."""
    from datetime import UTC, datetime

    from app.models import Pendencia

    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == eid, Pendencia.tipo == "documento_pagar",
                                                Pendencia.status == "aberta")).all():
        ctx = p.contexto or {}
        if ctx.get("arquivo") == doc.arquivo or (doc.barra and ctx.get("barra") == doc.barra):
            p.status, p.resolvida_em, p.resposta = "resolvida", datetime.now(UTC), {"automatico": "documento reenviado e resolvido"}
            p.contexto = {k: v for k, v in ctx.items() if k != "anexo"}


def _chave_pergunta(doc: Documento) -> str:
    # o código de barras separa dois boletos iguais (mesmo condomínio, valor e dia): cada um é uma pergunta
    return f"{doc.chave}|{doc.valor}|{doc.vencimento or doc.competencia}" + (f"|{doc.barra}" if doc.barra else "")


def _categorias_sugeridas(db: Session, eid: int, doc: Documento, cs: list[Titulo]) -> list[int]:
    """Para criar a conta: a das contas parecidas (mesmo fornecedor/nome) e a que o nome sugere (posto → Combustível)."""
    from app.services.conciliacao_pagar import categoria_pelo_nome

    cats = db.scalars(select(Categoria).where(Categoria.entidade_id == eid, Categoria.ativo.is_(True))).all()
    pelo_nome = categoria_pelo_nome(cats, doc.nome + " " + doc.arquivo)
    ids = [l.categoria_id for l in cs if l.categoria_id] + ([pelo_nome.id] if pelo_nome else [])
    if doc.cnpj:
        ids += [c for c in db.scalars(select(Titulo.categoria_id).join(Contraparte, Contraparte.id == Titulo.contraparte_id).where(
            Titulo.entidade_id == eid, Contraparte.documento == doc.cnpj, Titulo.categoria_id.is_not(None)).limit(5))]
    return list(dict.fromkeys(ids))[:5]


def _perguntar(db: Session, eid: int, doc: Documento, conteudo: bytes, cs: list[Titulo]) -> None:
    ref = doc.vencimento or (doc.competencia + timedelta(days=36) if doc.competencia else date.today())
    janela = db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
        Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR, Titulo.status.in_((StatusTitulo.ABERTO, StatusTitulo.PARCIAL)),
        Titulo.vencimento.between(ref - timedelta(days=25), ref + timedelta(days=25)))).all()
    unid = _pela_unidade(doc, janela) if doc.refs else []
    unid = unid if len(unid) < len(janela) else []  # só conta se o número realmente separou alguma conta
    # primeiro as achadas pelo nome e as com o número do documento (sala 104), depois as de valor parecido
    perto = list(dict.fromkeys(cs + sorted(unid, key=lambda l: abs(l.saldo - doc.valor))
                               + sorted(janela, key=lambda l: abs(l.saldo - doc.valor))))[:6]
    opcoes = [{"id": f"tit:{l.id}", "rotulo": f"É a conta {l.descricao[:60]} — R$ {l.saldo} (venc. {l.vencimento:%d/%m})"
               + ("" if abs(l.saldo - doc.valor) <= Decimal("0.05") else f" · passa a R$ {doc.valor}")} for l in perto]
    opcoes += [{"id": "criar", "rotulo": "Não tem previsão: criar a conta a pagar", "campos": ["categoria_id", "descricao"]},
               {"id": "ignorar", "rotulo": "Ignorar este documento"}]
    anexo = base64.b64encode(cifrar_bytes(conteudo)).decode() if conteudo and len(conteudo) <= ANEXO_MAX else None
    quem = "Recibo de salário" if doc.tipo == "salario" else "Boleto"
    decisoes.perguntar(
        db, eid, "documento_pagar", _chave_pergunta(doc), f"{quem} de {doc.nome[:60] or doc.arquivo[:60]}: R$ {doc.valor}",
        f"{doc.arquivo} · " + (f"vencimento {doc.vencimento:%d/%m/%Y}" if doc.vencimento else "")
        + (f" · competência {doc.competencia:%m/%Y}" if doc.competencia else "") + ". Qual conta a pagar ele acerta?",
        {"arquivo": doc.arquivo, "tipo": doc.tipo, "nome": doc.nome, "cnpj": doc.cnpj, "valor": str(doc.valor),
         "vencimento": doc.vencimento.isoformat() if doc.vencimento else None,
         "competencia": doc.competencia.isoformat() if doc.competencia else None, "barra": doc.barra, "unidade": doc.unidade,
         "sinal": "-", "categorias_sugeridas": _categorias_sugeridas(db, eid, doc, cs), "anexo": anexo},
        opcoes, opcoes[0]["id"] if perto and (perto[0] in cs or perto[0] in unid
                                              or (not doc.refs and abs(perto[0].saldo - doc.valor) <= doc.valor * Decimal("0.3")))
        else None)


def _doc_do_contexto(ctx: dict) -> Documento:
    return Documento(arquivo=ctx["arquivo"], tipo=ctx["tipo"], nome=ctx.get("nome") or "", cnpj=ctx.get("cnpj"),
                     valor=Decimal(ctx["valor"]), vencimento=date.fromisoformat(ctx["vencimento"]) if ctx.get("vencimento") else None,
                     competencia=date.fromisoformat(ctx["competencia"]) if ctx.get("competencia") else None,
                     barra=ctx.get("barra"), unidade=ctx.get("unidade"), numeros_arquivo=_numeros_do_arquivo(ctx["arquivo"]))


def responder(db, p, opcao, valores, sempre, uid):
    from fastapi import HTTPException

    from app.cripto import decifrar_bytes
    from app.services.conciliacao_pagar import chave_titulo

    ctx = p.contexto or {}
    doc = _doc_do_contexto(ctx)
    conteudo = decifrar_bytes(base64.b64decode(ctx["anexo"])) if ctx.get("anexo") else None
    p.contexto = {k: v for k, v in ctx.items() if k != "anexo"}  # o arquivo vai para a conta, não fica na pergunta
    if opcao == "ignorar":
        return None
    if opcao.startswith("tit:"):
        tit = db.scalar(select(Titulo).options(selectinload(Titulo.baixas)).where(Titulo.id == int(opcao[4:]),
                                                                                    Titulo.entidade_id == p.entidade_id))
        if tit is None or tit.status not in (StatusTitulo.ABERTO, StatusTitulo.PARCIAL):
            raise HTTPException(409, "Essa conta não está mais em aberto")
        aplicar(db, doc, tit, conteudo)
        if sempre:
            return decisoes.aprender(db, p.entidade_id, "documento_pagar", doc.chave,
                                     f"Documentos de {doc.nome[:60]} acertam {tit.descricao[:60]}", {"titulo": chave_titulo(tit)}, uid)
        return None
    cat_id = int(valores.get("categoria_id") or 0) or None
    cat = db.get(Categoria, cat_id) if cat_id else None
    if not cat or cat.entidade_id != p.entidade_id:
        raise HTTPException(422, "Escolha a categoria")
    desc = (valores.get("descricao") or "").strip() or doc.nome or doc.arquivo
    tit = _criar(db, p.entidade_id, doc, cat.id, desc, conteudo)
    if sempre:
        return decisoes.aprender(db, p.entidade_id, "documento_pagar", doc.chave,
                                 f"Documentos de {doc.nome[:60]}: criar conta a pagar {desc[:50]} ({cat.nome})",
                                 {"titulo": chave_titulo(tit), "criar": {"categoria_id": cat.id, "descricao": desc[:120]}}, uid)
    return None


def _criar(db: Session, eid: int, doc: Documento, cat_id: int, desc: str, conteudo: bytes | None) -> Titulo:
    """Documento sem previsão: a conta a pagar nasce dele (valor, vencimento, fornecedor pelo CNPJ)."""
    venc = doc.vencimento or (doc.competencia + timedelta(days=36) if doc.competencia else date.today())
    cp = db.scalar(select(Contraparte).where(Contraparte.entidade_id == eid, Contraparte.documento == doc.cnpj)) if doc.cnpj else None
    comp = doc.competencia or venc.replace(day=1)
    tit = Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao=f"{desc} {comp:%m/%Y}"[:255] if not re.search(r"\d{2}/\d{4}", desc) else desc[:255],
                 contraparte_id=cp.id if cp else None, categoria_id=cat_id, competencia=comp, vencimento=venc, valor=doc.valor,
                 natureza=Natureza.VARIAVEL, observacao=f"Criada pelo documento {doc.arquivo}"[:2000])
    if conteudo and len(conteudo) <= ANEXO_MAX:
        tit.anexo, tit.anexo_nome = cifrar_bytes(conteudo), doc.arquivo[:255]
        tit.linha_digitavel = boleto.linha_digitavel(doc.barra) if doc.barra else ""
    db.add(tit)
    db.flush()
    return tit


def completar_codigos(db: Session, eid: int) -> int:
    """Boletos anexados antes de o sistema guardar o código (ou que não deram para ler): tenta de novo pelo anexo."""
    from app.cripto import decifrar_bytes

    feitos = 0
    for tit in db.scalars(select(Titulo).where(Titulo.entidade_id == eid, Titulo.anexo_nome.is_not(None),
                                               Titulo.linha_digitavel.is_(None), Titulo.status.in_((StatusTitulo.ABERTO, StatusTitulo.PARCIAL)))).all():
        try:
            doc = ler(decifrar_bytes(tit.anexo), tit.anexo_nome)
        except Exception:  # noqa: BLE001 - anexo ilegível
            doc = None
        # "" = já tentei e não há código (recibo de salário, PDF sem barras): não relê a cada revalidação
        tit.linha_digitavel = boleto.linha_digitavel(doc.barra) if doc and doc.barra else ""
        feitos += bool(tit.linha_digitavel)
    db.commit()
    return feitos


def desfazer_anexos_errados(db: Session, eid: int) -> int:
    """Versão anterior: um documento podia acertar a conta errada só por parecer no nome (boleto LOCATI na TX COND
    SALA 104). Desfaz quando o nome do arquivo não tem nada a ver com a conta e ninguém confirmou esse vínculo."""
    from app.models import Pendencia, RegraAprendida
    from app.services.conciliacao_pagar import chave_titulo

    confirmados = {(p.contexto or {}).get("arquivo") for p in db.scalars(select(Pendencia).where(
        Pendencia.entidade_id == eid, Pendencia.tipo == "documento_pagar", Pendencia.status != "aberta"))}
    ensinados = {(r.acao or {}).get("titulo") for r in db.scalars(select(RegraAprendida).where(
        RegraAprendida.entidade_id == eid, RegraAprendida.tipo == "documento_pagar"))}
    feitos = 0
    for tit in db.scalars(select(Titulo).where(Titulo.entidade_id == eid, Titulo.anexo_nome.is_not(None),
                                               Titulo.observacao.contains("ajustado ao pago"),
                                               Titulo.status.in_((StatusTitulo.ABERTO, StatusTitulo.PARCIAL)))).all():
        m = re.match(r"^\d{2}[-_.]\d{2}[-_.]\d{4}_(.+?)_AP_(\d+)[_,.](\d{2})\.\w+$", _padrao(tit.anexo_nome), re.I)
        if not m or tit.anexo_nome in confirmados or chave_titulo(tit) in ensinados:
            continue
        toks = set(_tokens(m.group(1).replace("_", " ")))
        cp = db.get(Contraparte, tit.contraparte_id) if tit.contraparte_id else None
        alvo = set(_tokens(tit.descricao)) | set(_tokens(cp.nome if cp else ""))
        valor_doc = Decimal(f"{m.group(2)}.{m.group(3)}")
        aj = re.search(r"previsto R\$ ([\d.]+), ajustado ao pago R\$ ([\d.]+)$", tit.observacao or "")
        if not toks or toks & alvo or not aj or abs(Decimal(aj.group(2)) - valor_doc) > Decimal("0.01") \
                or abs(tit.saldo - valor_doc) > Decimal("0.01"):
            continue
        tit.valor = Decimal(aj.group(1))
        tit.observacao = ((tit.observacao or "")[:aj.start()].rstrip(" ·")
                          + f" · documento {tit.anexo_nome} retirado: não era desta conta").strip(" ·")[:2000]
        tit.anexo, tit.anexo_nome, tit.linha_digitavel = None, None, None
        feitos += 1
    db.commit()
    return feitos


def hash_arquivo(conteudo: bytes) -> str:
    return hashlib.sha256(conteudo).hexdigest()


decisoes.RESPONDER["documento_pagar"] = responder
decisoes.TIPOS["documento_pagar"] = "Boleto/recibo sem conta a pagar certa"
