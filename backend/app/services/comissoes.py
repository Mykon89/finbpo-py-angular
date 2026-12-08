"""Grava extratos de seguradoras como ExtratoComissao + linhas de Comissao, com vínculo pelo histórico."""

import re
from collections import defaultdict
import unicodedata
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Comissao, ExtratoComissao, Pendencia, PropostaFechamento, Transacao
from app.services import decisoes
from app.services.fechamento import norm_seguradora
from app.services.extratos_seguradoras import Extrato, parcela_texto
from app.services.planilha import chave_comissao

SEM_VINCULO = "VERIFICAR: SEM VÍNCULO"


@dataclass
class ResultadoExtrato:
    arquivo: str
    codigo: str
    seguradora: str
    data: str
    bruto: Decimal
    iss: Decimal
    liquido: Decimal
    linhas: int
    gravadas: int = 0
    ja_importado: bool = False
    sem_vinculo: list[str] = field(default_factory=list)
    divergencias: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    descricao: str = ""  # ex.: PORTO GERAIS · 29/07/2026 · ordem 57454367
    resumo: str = ""  # o que foi feito com o arquivo


_FORA = {"LTDA", "ME", "EPP", "EIRELI", "SA", "S", "A", "DE", "DA", "DO", "DOS", "DAS", "E", "EM"}
PRODUTORES_VALIDOS = re.compile(r"^(FABIANA|GIOVANNA)\b", re.I)
REGEX_BONIFICACAO = re.compile(r"^(PAGTO PROG|BONIFIC|PREMIA|PROGRAMA DE)", re.I)
PARCEIRO_COCORRETAGEM = "TRUST CCC"
CLIENTES_SOMADOS = [re.compile(r"AMMO BURG"), re.compile(r"^ADECON\b")]  # uma linha só por extrato


def _sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn")


def _nome_chave(nome: str | None) -> str:
    t = _sem_acento(nome).upper()
    t = re.sub(r"^[A-Z]{1,3}\d{2,4}\s*/\s*\d+\s*-\s*\d+\s*[A-Z\u00aa\u00b0\u00ba]?\s*-\s*", "", t)
    t = re.sub(r"\b\d+\b", " ", re.sub(r"[^A-Z0-9 ]", " ", re.sub(r"\(.*?\)", " ", t)))
    return " ".join(w for w in t.split() if w not in _FORA)


def nomes_batem(a: str, b: str) -> bool:
    """Tolera nome cortado ("ANA CAROLINA ALVES PINTO MARTINS" x "... DE MELLO") e sobrenome abreviado."""
    if not a or not b:
        return False
    if a == b:
        return True
    curto, longo = (a, b) if len(a) <= len(b) else (b, a)
    if len(curto) >= 12 and len(curto.split()) >= 2 and longo.startswith(curto):
        return True
    tc, tl = curto.split(), longo.split()
    if len(tc) >= 2:
        ult = tc[-1]
        inteiras = all(w in tl for w in tc[:-1])
        ult_ok = any(w == ult or (len(ult) >= 3 and w.startswith(ult)) for w in tl)
        return inteiras and ult_ok and tc[0] == tl[0]
    return False


def cat_ramo(r: str | None) -> str:
    s = _sem_acento(r).upper()
    for padrao, cat in ((r"ODONTO", "ODONTO"), (r"VIDA|ACID", "VIDA"), (r"SAUDE|PME|ADESAO", "SAUDE"), (r"AUTO", "AUTO"),
                        (r"CONSORCIO", "CONSORCIO"), (r"^RE$|RESID|EMPRES|CONDOM", "RE")):
        if re.search(padrao, s):
            return cat
    return s


def _cat_ok(a: str, b: str) -> bool:
    return not a or not b or a == b or {a, b} == {"SAUDE", "ODONTO"}


def produtor_valido(p: str | None) -> str | None:
    p = (p or "").strip()
    return p.upper() if PRODUTORES_VALIDOS.match(p) else None


ORIGENS = ("KETTE", "ISADORA", "ATUALPREV")


def normalizar_vinculo(origem: str | None, produtor: str | None, parceiro: str | None) -> tuple:
    """Regras do vínculo da comissão: origem só KETTE, ISADORA ou ATUALPREV.

    ISADORA → nunca tem produtor nem parceiro. Produtor/parceiro → origem KETTE. Produtor "KETTE" = sem produtor.
    Origem com nome de produtora (indicação dela) → KETTE, com ela em produtor e parceiro. ATUALPREV segue a base.
    """
    o = _sem_acento((origem or "").strip()).upper() or None
    pr = (produtor or "").strip().upper() or None
    pa = (parceiro or "").strip().upper() or None
    if o and re.fullmatch(r"ATUAL\s*PREV", o):
        o = "ATUALPREV"
    pr = None if pr in ORIGENS else pr
    pa = None if pa in ORIGENS else pa
    if o == "ISADORA":
        return o, None, None
    if o == "ATUALPREV":
        return o, pr, pa
    if o and o != "KETTE":
        if produtor_valido(o):
            pr, pa = pr or produtor_valido(o), pa or produtor_valido(o)
        o = "KETTE"
    if not o and (pr or pa):
        o = "KETTE"
    return o, pr, pa


@dataclass
class _Hist:
    data: object
    id: int
    apol: str
    nome: str
    cliente: str
    cat: str
    ramo: str | None
    v: tuple


class Vinculos:
    """Mesma regra do script (buscarVinculo, parte BASE): na mesma seguradora, entre linhas com
    ORIGEM/PRODUTOR/PARCEIRO preenchidos, procura por apólice; senão por nome no mesmo ramo; senão
    por nome em outro ramo (marca VERIFICAR). Vale a linha mais recente."""

    def __init__(self, db: Session, entidade_id: int):
        self.por_seg: dict[str, list[_Hist]] = {}
        linhas = db.execute(
            select(
                Comissao.id, Comissao.data, Comissao.seguradora, Comissao.apolice, Comissao.cliente, Comissao.ramo,
                Comissao.origem, Comissao.produtor, Comissao.parceiro,
            ).where(Comissao.entidade_id == entidade_id)
        ).all()
        for id_, data, seg, apol, cli, ramo, *v in linhas:
            if not any(v):
                continue
            self.por_seg.setdefault(norm_seguradora(seg), []).append(
                _Hist(data, id_, re.sub(r"\D", "", apol or ""), _nome_chave(cli), cli or "", cat_ramo(ramo), ramo, tuple(v))
            )

    def buscar(self, seguradora: str, apolice: str, cliente: str, ramo: str) -> tuple[_Hist | None, str | None]:
        pool = self.por_seg.get(norm_seguradora(seguradora), [])
        apol, nome, cat = re.sub(r"\D", "", apolice or ""), _nome_chave(cliente), cat_ramo(ramo)
        consorcio = cat == "CONSORCIO"
        achados, motivo = [], None
        if len(apol) >= 5 and not consorcio:
            achados = [h for h in pool if h.apol == apol]
        if not achados:
            achados = [h for h in pool if nomes_batem(nome, h.nome) and _cat_ok(cat, h.cat)]
        if not achados and not consorcio:
            achados = [h for h in pool if nomes_batem(nome, h.nome)]
            if achados:
                motivo = f"VERIFICAR VÍNCULO: nome existe em outro ramo ({achados[0].cat})"
        if not achados:
            return None, None
        b = max(achados, key=lambda h: (h.data, h.id))
        mes = (b.data.year, b.data.month)
        combos = {h.v for h in achados if (h.data.year, h.data.month) == mes}
        if len(combos) > 1:
            motivo = "VERIFICAR VÍNCULO: mesmo cliente no mesmo mês com informações diferentes"
        return b, motivo


@dataclass
class _Fech:
    chave: tuple  # (ano, mes, linha): ordem de "mais recente"
    nome: str
    cat: str
    tipo: str
    v: tuple  # origem, produtor, parceiro
    ref: str


class Fechamento:
    """Planilha FECHAMENTO DE PROPOSTAS sincronizada (passo 2 do buscarVinculo do script)."""

    def __init__(self, db: Session, entidade_id: int):
        self.por_seg: dict[str, list[_Fech]] = {}
        for p in db.scalars(select(PropostaFechamento).where(PropostaFechamento.entidade_id == entidade_id)):
            orig, prod, parc = normalizar_vinculo(p.origem, p.produtor, p.parceiro)
            self.por_seg.setdefault(p.seguradora, []).append(
                _Fech((p.ano, p.mes, p.linha), _nome_chave(p.cliente), cat_ramo(p.ramo), _sem_acento(p.tipo or "").upper(),
                      (orig, prod, parc), f"FECHAMENTO {p.aba} linha {p.linha}")
            )

    def __bool__(self):
        return bool(self.por_seg)

    def candidatos(self, seguradora: str, cliente: str, ramo: str) -> tuple[list[_Fech], bool]:
        pool = self.por_seg.get(norm_seguradora(seguradora), [])
        nome, cat = _nome_chave(cliente), cat_ramo(ramo)
        achados = [f for f in pool if nomes_batem(nome, f.nome) and _cat_ok(cat, f.cat)]
        if achados:
            return achados, False
        return [f for f in pool if nomes_batem(nome, f.nome)], True

    def buscar(self, seguradora: str, cliente: str, ramo: str) -> tuple[_Fech | None, str | None]:
        achados, outro_ramo = self.candidatos(seguradora, cliente, ramo)
        if not achados:
            return None, None
        f = max(achados, key=lambda x: x.chave)
        motivo = f"VERIFICAR VÍNCULO: nome existe no FECHAMENTO em outro ramo ({f.cat})" if outro_ramo else None
        if len({x.v for x in achados if x.chave[:2] == f.chave[:2]}) > 1:
            motivo = "VERIFICAR VÍNCULO: FECHAMENTO com informações diferentes no mesmo mês"
        return f, motivo

    def mais_novo_que(self, h: "_Hist", seguradora: str, cliente: str, ramo: str) -> _Fech | None:
        """FECHAMENTO do mesmo mês da BASE ou mais novo, com produtor ou parceiro diferente, manda (regra do script)."""
        if cat_ramo(ramo) == "CONSORCIO":
            return None
        achados = [f for f in self.candidatos(seguradora, cliente, ramo)[0] if f.v[1] or f.v[2]]
        achados = [f for f in achados if _cat_ok(cat_ramo(ramo), f.cat)]
        if not achados:
            return None
        f = max(achados, key=lambda x: x.chave)
        if f.chave[:2] < (h.data.year, h.data.month):
            return None
        prod_b, parc_b = (h.v[1] or "").upper(), (h.v[2] or "").upper()
        if (f.v[1] and f.v[1] != prod_b) or (f.v[2] and f.v[2] != parc_b):
            return f
        return None


def consolidar(grupos):
    """CLIENTES_SOMADOS: soma em uma linha (mesmo sinal), com a apólice do primeiro."""
    vistos, saida = {}, []
    for g in grupos:
        nm = _sem_acento(g.cliente).upper()
        ix = next((i for i, rx in enumerate(CLIENTES_SOMADOS) if rx.search(nm)), None)
        if ix is None:
            saida.append(g)
            continue
        k = (ix, g.bruta < 0)
        if k not in vistos:
            vistos[k] = g
            saida.append(g)
            continue
        a = vistos[k]
        a.bruta += g.bruta
        a.parcelas += [p for p in g.parcelas if p not in a.parcelas]
    return saida


def _qtd_linhas(grupos) -> int:
    """Quantas linhas o extrato vira depois de consolidar (sem alterar os grupos)."""
    somados = set()
    n = 0
    for g in grupos:
        if not g.bruta or g.debito:
            continue
        nm = _sem_acento(g.cliente).upper()
        ix = next((i for i, rx in enumerate(CLIENTES_SOMADOS) if rx.search(nm)), None)
        if ix is None:
            n += 1
        elif (ix, g.bruta < 0) not in somados:
            somados.add((ix, g.bruta < 0))
            n += 1
    return n


def _imposto(bruta: Decimal) -> Decimal:
    if bruta <= 0:
        return Decimal("0")
    return (bruta * Decimal(str(settings.aliquota_imposto_comissao))).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _sem_obs_vinculo(obs: str | None) -> str | None:
    partes = [x for x in (obs or "").split(" | ") if x and not x.startswith(SEM_VINCULO)]
    return " | ".join(partes) or None


def _completar_codigos(db: Session, extrato_id: int, e) -> None:
    por_apolice = {(g.apolice or "").strip(): g for g in e.grupos if g.ramo_codigo}
    if not por_apolice:
        return
    for c in db.scalars(select(Comissao).where(Comissao.extrato_id == extrato_id)):
        g = por_apolice.get((c.apolice or "").strip())
        if not g:
            continue
        c.ramo_codigo = c.ramo_codigo or g.ramo_codigo
        if g.ramo == "AUTO" and c.ramo in ("RE", "?"):  # ex.: Azul, que agora é sempre automóvel
            c.ramo = "AUTO"


def _apol(a: str | None) -> str:
    return re.sub(r"\D", "", a or "").lstrip("0")


def _bate_apol(a: str, b: str) -> bool:  # "0114 2248826" x "2248826": um termina com o outro
    return a == b or (min(len(a), len(b)) >= 5 and (a.endswith(b) or b.endswith(a)))


def mesma_comissao(ap1, nome1, ap2, nome2) -> bool:
    """Mesmo segurado e, quando os dois lados têm apólice, mesma apólice (cartão sem apólice: só o segurado).
    Mês, seguradora e valor são conferidos por quem chama."""
    if not (nome1 and nome2 and nomes_batem(_nome_chave(nome1), _nome_chave(nome2))):
        return False
    a, b = _apol(ap1), _apol(ap2)
    return not (a and b) or _bate_apol(a, b)


def gemeas(db: Session, entidade_id: int, seguradora: str, data, itens: list[tuple],
           excluir_extrato: int | None = None) -> list:
    """Para cada (apólice, valor, segurado) do extrato, a comissão já gravada igual ou None.

    Igual = mesmo mês, seguradora, valor e segurado, e mesma apólice quando os dois lados têm (cartão: sem apólice). Reconhece o extrato que
    já entrou pela planilha com outro código e outra data (ex.: "PORTO GERAIS 06-2026", lançado uma vez no mês).
    """
    import calendar

    ini = data.replace(day=1)
    fim = data.replace(day=calendar.monthrange(data.year, data.month)[1])
    seg = norm_seguradora(seguradora)
    cand = [c for c in db.scalars(select(Comissao).where(
        Comissao.entidade_id == entidade_id, Comissao.data >= ini, Comissao.data <= fim,
        *([Comissao.extrato_id.is_distinct_from(excluir_extrato)] if excluir_extrato else []))).all()
        if norm_seguradora(c.seguradora) == seg]
    livres: dict[Decimal, list] = defaultdict(list)
    for c in sorted(cand, key=lambda c: abs((c.data - data).days)):  # a mais próxima da data do extrato primeiro
        livres[c.bruta].append(c)

    saida = []
    for item in itens:
        ap, valor, nome = (list(item) + [None])[:3]
        lst = livres.get(valor, [])
        k = next((n for n, c in enumerate(lst) if mesma_comissao(ap, nome, c.apolice, c.cliente)), None)
        saida.append(lst.pop(k) if k is not None else None)
    return saida


def _completar_extrato(db: Session, entidade_id: int, ext, e, r) -> None:
    """Extrato já no sistema: as linhas do arquivo que faltam nele são procuradas soltas (planilha, sem extrato) e ligadas;
    as que não existirem em lugar nenhum só são avisadas."""
    gs = [g for g in e.grupos if not g.debito and g.bruta]
    ja = db.scalars(select(Comissao).where(Comissao.extrato_id == ext.id)).all()
    pool: dict = defaultdict(list)
    for c in ja:
        pool[c.bruta].append(c)
    faltam = []
    for g in gs:
        lst = pool.get(g.bruta, [])
        k = next((i for i, c in enumerate(lst) if mesma_comissao(g.apolice, g.cliente, c.apolice, c.cliente)), None)
        if k is not None:
            lst.pop(k)
        else:
            faltam.append(g)
    if not faltam:
        return
    soltas = gemeas(db, entidade_id, e.seguradora, e.data, [(g.apolice, g.bruta, g.cliente) for g in faltam])
    ligadas = sem = Decimal("0")
    n_lig = n_sem = 0
    for g, c in zip(faltam, soltas):
        if c is not None and c.extrato_id is None:
            c.extrato_id = ext.id
            c.ramo_codigo = c.ramo_codigo or g.ramo_codigo
            ligadas += g.bruta
            n_lig += 1
        else:
            sem += g.bruta
            n_sem += 1
    if n_lig:
        r.avisos.append(f"{n_lig} linha(s) da planilha ligadas a este extrato (R$ {ligadas:,.2f}).")
    if n_sem:
        r.avisos.append(f"{n_sem} linha(s) do arquivo não estão no sistema (R$ {sem:,.2f}): confira a planilha.")


def _codigo_do_documento(db: Session, entidade_id: int, e: Extrato) -> str:
    """Dois extratos da mesma seguradora no mesmo dia (Allianz 01/12: R$ 157,11 e R$ 138,41, pagos num Pix só) têm o
    mesmo código pela data. Se as apólices não têm nada em comum com o que já está gravado, é outro documento:
    ganha "-2", "-3"... Reimportar o mesmo arquivo (ou uma versão corrigida dele) cai no código que tem as mesmas apólices."""
    novas = {_apol(g.apolice) for g in e.grupos if g.bruta and _apol(g.apolice)}
    if not novas:
        return e.codigo
    livre = None
    for n in range(1, 30):
        cod = e.codigo if n == 1 else f"{e.codigo}-{n}"
        ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.codigo == cod))
        if ext is None:
            livre = livre or cod
            if n > 1:
                break
            continue
        if ext.arquivo == "planilha":
            return cod  # da planilha (pode juntar os dois): segue a regra de sempre
        linhas = db.execute(select(Comissao.apolice, Comissao.cliente).where(Comissao.extrato_id == ext.id)).all()
        gravadas = {_apol(a) for a, _ in linhas if _apol(a)}
        # o mesmo documento: alguma apólice ou segurado em comum, ou o mesmo total (leitor antigo gravou a apólice de
        # outro jeito, ex.: Unity com o código do contrato)
        if (not linhas or any(_bate_apol(a, b) for a in novas for b in gravadas)
                or ({_nome_chave(c or "") for _, c in linhas} & {_nome_chave(g.cliente or "") for g in e.grupos if g.bruta}) - {""}
                or (e.bruto and abs((ext.bruto or Decimal("0")) - e.bruto) <= Decimal("0.05"))):
            return cod
    return livre or e.codigo


AJUSTE_DEMONSTRATIVO = "Demonstrativo mensal (sem segurado): completa o bruto e o ISS da nota fiscal"


def _ajustar_demonstrativo(db: Session, ext: ExtratoComissao, e: Extrato) -> None:
    """O demonstrativo do mês manda no total (bruto da nota fiscal e ISS). Os extratos com segurado (CSV) ficam como
    estão; este extrato guarda só a diferença (ex.: MAG: taxa administrativa VGBL e o ISS que o CSV não traz).
    O dinheiro já veio nos créditos dos outros extratos do mês: não espera crédito próprio no banco."""
    ini = e.data.replace(day=1)
    outros = db.scalars(select(ExtratoComissao).where(
        ExtratoComissao.entidade_id == ext.entidade_id, ExtratoComissao.seguradora == e.seguradora,
        ExtratoComissao.data >= ini, ExtratoComissao.data <= e.data, ExtratoComissao.id != ext.id)).all()
    bruto = e.bruto - sum((x.bruto or Decimal("0") for x in outros), Decimal("0"))
    iss = e.iss - sum((x.iss or Decimal("0") for x in outros), Decimal("0"))
    ext.bruto, ext.iss, ext.liquido, ext.debitos = bruto, iss, bruto - iss, Decimal("0")
    ext.recebido_valor, ext.recebido_em, ext.transacao_id = ext.liquido, e.data, None
    c = db.scalar(select(Comissao).where(Comissao.extrato_id == ext.id).limit(1))
    if not bruto and not iss:
        if c:
            db.delete(c)
        return
    iguais = [g.cliente for g in e.grupos if abs(g.bruta - bruto) <= Decimal("0.05")]
    nome = iguais[0] if len(iguais) == 1 else "DIFERENÇA"
    if c is None:
        c = Comissao(entidade_id=ext.entidade_id, extrato_id=ext.id, seguradora=e.seguradora, origem="KETTE",
                     hash=chave_comissao(ext.codigo, "DEMONSTRATIVO"))
        db.add(c)
    c.data, c.ramo, c.cliente = e.data, "VIDA", f"{nome} (DEMONSTRATIVO {e.data:%m/%Y})"[:200]
    c.bruta, c.imposto, c.liquida, c.observacao = bruto, iss, bruto - iss, AJUSTE_DEMONSTRATIVO


def _gravar_demonstrativo(db: Session, entidade_id: int, e: Extrato, arquivo: str, guardado) -> ResultadoExtrato:
    r = ResultadoExtrato(arquivo, e.codigo, e.seguradora, e.data.isoformat(), e.bruto, e.iss, e.liquido, e.linhas,
                         divergencias=list(e.divergencias), avisos=list(e.avisos), descricao=e.documento)
    ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.codigo == e.codigo))
    r.ja_importado = ext is not None
    if ext is None:
        ext = ExtratoComissao(entidade_id=entidade_id, codigo=e.codigo, seguradora=e.seguradora, data=e.data)
        db.add(ext)
    ext.data, ext.documento, ext.arquivo = e.data, e.documento[:160], arquivo[:255]
    if guardado:
        ext.conteudo = guardado  # relido em ajustar_demonstrativos quando chegam/mudam os extratos do mês
    db.flush()
    _ajustar_demonstrativo(db, ext, e)
    db.flush()
    r.gravadas = 1 if ext.bruto or ext.iss else 0
    r.resumo = (f"demonstrativo do mês: bruto {e.bruto:,.2f}, ISS {e.iss:,.2f}; diferença para os extratos do mês "
                f"bruto {ext.bruto:,.2f}, ISS {ext.iss:,.2f}")
    return r


def ajustar_demonstrativos(db: Session, entidade_id: int) -> None:
    """Refaz a diferença dos demonstrativos mensais (extrato do mês importado depois, ISS acertado na conciliação)."""
    from app.cripto import decifrar_texto
    from app.services.extratos_seguradoras import ler_texto, texto_do_md

    for ext in db.scalars(select(ExtratoComissao).where(ExtratoComissao.entidade_id == entidade_id,
                                                        ExtratoComissao.codigo.like("%-NF-%"),
                                                        ExtratoComissao.conteudo.is_not(None))):
        try:
            e = next((x for x in ler_texto(texto_do_md(decifrar_texto(ext.conteudo)), ext.arquivo or "")
                      if x.resumo_mes and x.codigo == ext.codigo), None)
        except Exception:  # noqa: BLE001 - arquivo antigo ilegível não pode travar a conciliação
            continue
        if e:
            _ajustar_demonstrativo(db, ext, e)


def gravar(db: Session, entidade_id: int, extratos: list[Extrato], arquivo: str, conteudo: bytes | str | None = None) -> list[ResultadoExtrato]:
    """`conteudo`: o arquivo (ou o texto já lido) — guardado como .md leve e cifrado, para reler e consultar depois."""
    from app.cripto import cifrar_texto
    from app.services.extratos_seguradoras import para_md, texto_do_arquivo

    guardado = None
    if conteudo:
        texto = conteudo if isinstance(conteudo, str) else texto_do_arquivo(conteudo)
        guardado = cifrar_texto(para_md(texto, arquivo, extratos))
    saida = [_gravar_demonstrativo(db, entidade_id, e, arquivo, guardado) for e in extratos if e.resumo_mes]
    extratos = [e for e in extratos if not e.resumo_mes]
    for e in extratos:
        e.codigo = _codigo_do_documento(db, entidade_id, e)
    vinc = Vinculos(db, entidade_id)
    fech = Fechamento(db, entidade_id)
    novas: list = []
    pendentes_div: list = []
    # o que já existe vem primeiro: se a leitura antiga juntou pagamentos num extrato só (ex.: Azos do mês), ele é refeito
    # antes de gravar os novos, senão as linhas antigas seriam tomadas como "já no sistema"
    existentes = set(db.scalars(select(ExtratoComissao.codigo).where(ExtratoComissao.entidade_id == entidade_id,
                                                                     ExtratoComissao.codigo.in_([e.codigo for e in extratos]))))
    for e in sorted(extratos, key=lambda x: x.codigo not in existentes):
        r = ResultadoExtrato(arquivo, e.codigo, e.seguradora, e.data.isoformat(), e.bruto, e.iss, e.liquido, e.linhas,
                             divergencias=list(e.divergencias), avisos=list(e.avisos))
        saida.append(r)
        r.descricao = e.documento or e.codigo
        ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.entidade_id == entidade_id, ExtratoComissao.codigo == e.codigo))
        refeito: dict = {}
        n_ja = db.scalar(select(func.count(Comissao.id)).where(Comissao.extrato_id == ext.id)) if ext else 0
        valor_mudou = ext is not None and e.bruto and abs((ext.bruto or Decimal("0")) - e.bruto) > Decimal("0.05")
        # leitura mais detalhada que a gravada (ex.: Odontoprev por segurado e não por contrato; extrato que veio da
        # planilha antiga por contrato), com o mesmo total: refaz por segurado
        linhas_mudaram = False
        if ext is not None and not valor_mudou and n_ja and n_ja < _qtd_linhas(e.grupos):
            soma_ja = db.scalar(select(func.coalesce(func.sum(Comissao.bruta), 0)).where(Comissao.extrato_id == ext.id)) or 0
            linhas_mudaram = abs(Decimal(soma_ja) - sum((g.bruta for g in e.grupos if not g.debito), Decimal("0"))) <= Decimal("0.05")
        if ext is not None and not valor_mudou and n_ja and not linhas_mudaram and not e.divergencias \
                and db.scalar(select(Pendencia.id).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "divergencia",
                                                         Pendencia.chave == ext.codigo).limit(1)):
            # a leitura anterior deu diferença (perdeu linhas, ex.: Tokio "GANHO EXTRA") e a nova bate: refaz
            soma_ja = db.scalar(select(func.coalesce(func.sum(Comissao.bruta), 0)).where(Comissao.extrato_id == ext.id)) or 0
            soma_nova = sum((g.bruta for g in e.grupos if not g.debito), Decimal("0"))
            linhas_mudaram = abs(Decimal(soma_ja) - soma_nova) > Decimal("0.05")
        if ext is not None and e.seguradora == "UNITY" and not valor_mudou and n_ja:
            # 1ª leitura da Unity usava o código do contrato como apólice; agora é o código do beneficiário (como na planilha)
            antes = set(db.scalars(select(Comissao.apolice).where(Comissao.extrato_id == ext.id)))
            linhas_mudaram = antes != {g.apolice for g in e.grupos if g.bruta}
        conciliado_errado = (valor_mudou and ext.recebido_valor is not None
                             and abs(ext.recebido_valor - e.liquido) > Decimal("0.05"))
        # extrato que veio da planilha com outro valor e sem crédito do banco ligado: o arquivo da seguradora manda
        # (ex.: Odontoprev 06/11 na planilha com o total acumulado R$ 284,52; o arquivo e o banco têm R$ 8,28)
        planilha_errada = ext is not None and ext.arquivo == "planilha" and valor_mudou and ext.transacao_id is None
        if planilha_errada:
            ext.recebido_valor = ext.recebido_em = None
        if (ext and (ext.arquivo not in (None, "planilha") or planilha_errada or linhas_mudaram) and n_ja
                and ((valor_mudou and (ext.recebido_valor is None or conciliado_errado)) or linhas_mudaram)):
            if conciliado_errado:
                # a leitura antiga juntou pagamentos (ex.: Azos do mês num extrato só) e foi conciliada com o valor
                # errado: desfaz a conciliação para casar de novo com o crédito certo
                t = db.get(Transacao, ext.transacao_id) if ext.transacao_id else None
                if t:
                    t.conciliada = False
                ext.recebido_valor = ext.recebido_em = ext.transacao_id = None
                r.avisos.append(f"Conciliação do extrato {e.codigo} desfeita: o valor lido mudou; será conciliado de novo.")
            # extrato gravado por uma leitura antiga e errada (ex.: arquivo do mês lido como um dia só): refaz,
            # guardando o vínculo e o ramo que já estavam preenchidos
            for c in db.scalars(select(Comissao).where(Comissao.extrato_id == ext.id)):
                refeito[(_apol(c.apolice), _nome_chave(c.cliente or ""))] = (c.origem, c.produtor, c.parceiro, c.ramo_detalhe)
                refeito.setdefault(("", _nome_chave(c.cliente or "")), (c.origem, c.produtor, c.parceiro, c.ramo_detalhe))
                db.delete(c)
            db.flush()
            r.avisos.append(f"Extrato {e.codigo} refeito: a leitura anterior tinha R$ {ext.bruto:,.2f}, o arquivo tem R$ {e.bruto:,.2f}."
                            if valor_mudou else f"Extrato {e.codigo} refeito: leitura corrigida, agora com todas as linhas ({n_ja} → "
                            f"{len([g for g in e.grupos if g.bruta])} linhas, mesmo total).")
        if ext and not e.divergencias:  # a leitura agora bate: a pergunta de diferença aberta sai da Central
            decisoes.fechar_pergunta(db, entidade_id, "divergencia", ext.codigo)
        if ext and guardado and ext.arquivo != "planilha":
            ext.conteudo = guardado  # guarda o arquivo para reler sozinho quando um leitor for corrigido
        if ext and db.scalar(select(Comissao.id).where(Comissao.extrato_id == ext.id).limit(1)):
            r.ja_importado = True
            if ext.recebido_valor is None and not e.divergencias and (ext.bruto, ext.iss, ext.liquido) != (e.bruto, e.iss, e.liquido):
                # leitor corrigido (ex.: Mapfre líquida - ISS): o cabeçalho do extrato acompanha
                r.avisos.append(f"Extrato {e.codigo} atualizado: líquido R$ {ext.liquido:,.2f} → R$ {e.liquido:,.2f}.")
                ext.bruto, ext.iss, ext.liquido, ext.debitos = e.bruto, e.iss, e.liquido, e.debitos
            _completar_codigos(db, ext.id, e)  # reimportar preenche o código do ramo de quem veio antes dele existir
            if e.documento:
                ext.documento = e.documento[:160]
            _completar_extrato(db, entidade_id, ext, e, r)
            r.resumo = "já existia" + (": " + "; ".join(r.avisos) if r.avisos else ": nada a completar")
            continue
        if not ext:
            # o mesmo extrato pode já estar no sistema pela planilha, com outro código: só completa o código do ramo
            gs = [g for g in e.grupos if not g.debito and g.bruta]
            pares = gemeas(db, entidade_id, e.seguradora, e.data, [(g.apolice, g.bruta, g.cliente) for g in gs])
            if gs and sum(1 for x in pares if x) >= 0.8 * len(gs):
                for g, c in zip(gs, pares):
                    if c is not None:
                        c.ramo_codigo = c.ramo_codigo or g.ramo_codigo
                        if g.ramo == "AUTO" and c.ramo in ("RE", "?"):
                            c.ramo = "AUTO"
                r.ja_importado = True
                velhos = [db.get(ExtratoComissao, i) for i in {c.extrato_id for c in pares if c and c.extrato_id}]
                if all(x.arquivo == "planilha" and x.recebido_valor is None for x in velhos):
                    # a planilha juntou essas linhas num lançamento dela (ou deixou soltas) e ainda não casou com o banco:
                    # o extrato do arquivo passa a existir de verdade, para conciliar com o crédito do dia
                    ext = ExtratoComissao(entidade_id=entidade_id, codigo=e.codigo, seguradora=e.seguradora, data=e.data,
                                          documento=e.documento or None, bruto=e.bruto, iss=e.iss, liquido=e.liquido,
                                          debitos=e.debitos, arquivo=arquivo[:255], conteudo=guardado)
                    db.add(ext)
                    db.flush()
                    for c in pares:
                        if c is not None:
                            c.extrato_id = ext.id
                    db.flush()
                    for x in velhos:
                        resto = db.scalars(select(Comissao).where(Comissao.extrato_id == x.id)).all()
                        if not resto:
                            db.delete(x)
                        else:
                            x.bruto = sum((c.bruta for c in resto), Decimal("0"))
                            x.iss = sum((c.imposto or Decimal("0") for c in resto), Decimal("0"))
                            x.liquido = sum((c.liquida for c in resto), Decimal("0"))
                    _completar_extrato(db, entidade_id, ext, e, r)
                    r.avisos.append("Linhas que já estavam na planilha ligadas a este extrato (para conciliar com o banco).")
                    r.resumo = f"já estava na planilha: {sum(1 for x in pares if x)} linha(s) ligadas ao extrato {e.codigo}"
                    continue
                r.avisos.append("Extrato já estava no sistema (planilha): só completei o código do ramo.")
                r.resumo = f"já estava na planilha: código do ramo completado em {sum(1 for x in pares if x)} linha(s)"
                continue
            ext = ExtratoComissao(entidade_id=entidade_id, codigo=e.codigo, seguradora=e.seguradora, data=e.data)
            db.add(ext)
        ext.documento, ext.bruto, ext.iss, ext.liquido, ext.debitos = e.documento or None, e.bruto, e.iss, e.liquido, e.debitos
        ext.arquivo = arquivo[:255]
        if guardado:
            ext.conteudo = guardado
        db.flush()
        grupos = consolidar(e.grupos)
        # negativo e positivo da mesma apólice/parcela no mesmo extrato = cocorretagem (regra do script)
        em_par = set()
        for i, a in enumerate(grupos):
            for j, b in enumerate(grupos):
                if a.bruta < 0 < b.bruta and a.apolice and a.apolice == b.apolice and parcela_texto(e, a) == parcela_texto(e, b):
                    em_par |= {i, j}
        for n, g in enumerate(grupos, 1):
            obs = [g.obs] if g.obs else []
            if REGEX_BONIFICACAO.search(g.cliente or "") and not g.debito:
                g.ramo = "BONIFICACAO"
            if g.ramo in ("VIAGEM", "BONIFICACAO") and not g.origem_fixa:
                g.origem_fixa = "KETTE"  # viagem e bonificação: sempre Kette, sem produtora/parceiro
            if g.origem_fixa:
                origem, produtor, parceiro = g.origem_fixa, None, None
            else:
                h, motivo = vinc.buscar(e.seguradora, g.apolice, g.cliente, g.ramo)
                f = None
                if h and fech:
                    f = fech.mais_novo_que(h, e.seguradora, g.cliente, g.ramo)
                    if f:
                        motivo = None  # o FECHAMENTO é a fonte escolhida: alertas da BASE não valem
                elif fech:
                    f, motivo = fech.buscar(e.seguradora, g.cliente, g.ramo)
                if h:
                    antigo = h.cliente.upper()
                    if (
                        antigo != g.cliente
                        and not re.match(r"^[A-Z]{1,3}\d{2,4}\s*/", antigo)  # nome no formato de consórcio
                        and nomes_batem(_nome_chave(g.cliente), h.nome)
                    ):
                        g.cliente = antigo  # nome já cadastrado na BASE prevalece
                    if g.ramo == "?" and h.ramo:
                        g.ramo = h.ramo
                aprendida = None if (f or h) else decisoes.regra(db, entidade_id, "vinculo", chave_vinculo(e.seguradora, g.cliente, g.ramo))
                if f or h:
                    origem, produtor, parceiro = f.v if f else (x.upper() if x else None for x in h.v)
                    if motivo:
                        obs.insert(0, motivo)
                elif aprendida:
                    origem, produtor, parceiro = (aprendida.acao.get(k) for k in ("origem", "produtor", "parceiro"))
                else:
                    origem = produtor = parceiro = None
                    obs.insert(0, SEM_VINCULO)
                    r.sem_vinculo.append(f"{g.cliente} ({g.apolice})")
                if produtor and not produtor_valido(produtor) and not parceiro and produtor not in ("KETTE", "ISADORA"):
                    parceiro = produtor  # quem não é produtora vira parceiro (regra do script)
                produtor = produtor_valido(produtor)
                if n - 1 in em_par:
                    parceiro = PARCEIRO_COCORRETAGEM
            if g.ramo == "?":
                ra = (decisoes.regra(db, entidade_id, "ramo", chave_ramo(e.seguradora, g.apolice, g.cliente))
                      or decisoes.regra(db, entidade_id, "ramo", chave_ramo(e.seguradora, None, g.cliente)))  # mesmo cliente, outra apólice
                if ra:
                    g.ramo = ra.acao["ramo"]
            if g.ramo == "?" and g.ramo_padrao:
                g.ramo = g.ramo_padrao
            if g.ramo == "?":
                obs.insert(0, "VERIFICAR RAMO")
            if g.bruta < 0 and not g.debito and not g.obs and n - 1 not in em_par:
                obs.append("NEGATIVO: verificar o motivo (estorno/ajuste)")
            ptxt = parcela_texto(e, g)
            pnum = next((int(x) for x in re.findall(r"\d+", ptxt)), None) if ptxt else None
            imp = Decimal("0") if g.debito or g.sem_imposto else _imposto(g.bruta)
            nova = Comissao(
                    entidade_id=entidade_id,
                    extrato_id=ext.id,
                    data=g.data or e.data,
                    apolice=g.apolice or None,
                    seguradora=e.seguradora,
                    ramo=g.ramo,
                    ramo_codigo=g.ramo_codigo,
                    cliente=g.cliente,
                    bruta=g.bruta,
                    imposto=imp,
                    liquida=g.bruta - imp,
                    origem=origem,
                    produtor=produtor,
                    parceiro=parceiro,
                    observacao=" | ".join(obs)[:255] or None,
                    parcela=pnum,
                    parcela_texto=ptxt or None,
                    hash=chave_comissao(e.codigo, g.apolice, g.cliente, g.bruta, n),
                )
            antigo = refeito.get((_apol(nova.apolice), _nome_chave(nova.cliente or ""))) \
                or refeito.get(("", _nome_chave(nova.cliente or "")))
            if antigo:
                nova.origem, nova.produtor, nova.parceiro = antigo[0] or nova.origem, antigo[1] or nova.produtor, antigo[2] or nova.parceiro
                nova.ramo_detalhe = antigo[3]
                nova.observacao = _sem_obs_vinculo(nova.observacao) if (nova.origem or nova.produtor or nova.parceiro) else nova.observacao
            db.add(nova)
            novas.append((e, ext, nova))
            r.gravadas += 1
        r.resumo = f"novo: {r.gravadas} linha(s)"
        if e.divergencias:
            pendentes_div.append((e, ext))
    db.flush()
    _perguntas_da_importacao(db, entidade_id, novas, pendentes_div)
    from app.services import parceiros

    parceiros.sincronizar(db, entidade_id)  # repasse dos parceiros já sai com o extrato (e religa no reimportar)
    db.commit()
    return saida


def chave_vinculo(seguradora: str, cliente: str, ramo: str | None) -> str:
    return f"{norm_seguradora(seguradora)}|{_nome_chave(cliente)}|{cat_ramo(ramo)}"


def chave_ramo(seguradora: str, apolice: str | None, cliente: str) -> str:
    dig = re.sub(r"\D", "", apolice or "")
    return f"{norm_seguradora(seguradora)}|" + (f"A{dig}" if len(dig) >= 5 else f"N{_nome_chave(cliente)}")


def _perguntas_da_importacao(db: Session, entidade_id: int, novas: list, divergentes: list) -> None:
    """O que a importação não resolveu vira pergunta na Central de decisões (ou é resolvido por regra aprendida)."""
    combos = None
    vinc: dict[str, list] = defaultdict(list)
    ramo: dict[str, list] = defaultdict(list)
    neg: dict[str, list] = defaultdict(list)
    for e, ext, c in novas:
        obs = c.observacao or ""
        if obs.startswith(SEM_VINCULO) or f"| {SEM_VINCULO}" in obs:
            vinc[chave_vinculo(c.seguradora, c.cliente or "", c.ramo)].append(c)
        if "VERIFICAR RAMO" in obs:
            ramo[chave_ramo(c.seguradora, c.apolice, c.cliente or "")].append(c)
        if "NEGATIVO:" in obs:
            r = decisoes.regra(db, entidade_id, "negativo", c.seguradora)
            if r:
                decisoes.aplicar_negativo(c, r.acao["tratamento"])
            else:
                neg[ext.codigo].append(c)
    for k, cs in vinc.items():
        combos = combos if combos is not None else decisoes.combos_vinculo(db, entidade_id)
        decisoes.perguntar_vinculo(db, entidade_id, k, cs[0].cliente or "", cs[0].seguradora, [c.id for c in cs], combos)
    for k, cs in ramo.items():
        decisoes.perguntar(db, entidade_id, "ramo", k, f"Qual o ramo de {cs[0].cliente} ({cs[0].seguradora})?",
                           f"Apólice {cs[0].apolice or '—'}. O extrato não informa um ramo conhecido.",
                           {"ids": [c.id for c in cs], "cliente": cs[0].cliente, "seguradora": cs[0].seguradora},
                           [{"id": x, "rotulo": x.title(), **({"campos": ["ramo"]} if x == "OUTRO" else {})} for x in decisoes.RAMOS])
    for cod, cs in neg.items():
        opcoes = [{"id": k, "rotulo": v} for k, v in decisoes.TRATAMENTO_NEGATIVO.items()]
        decisoes.perguntar(db, entidade_id, "negativo", cod, f"{len(cs)} comissão(ões) negativa(s) no extrato {cod}",
                           "; ".join(f"{c.cliente}: R$ {c.bruta}" for c in cs[:5]),
                           {"ids": [c.id for c in cs], "seguradora": cs[0].seguradora}, opcoes, "ESTORNO")
    for e, ext in divergentes:
        if decisoes.regra(db, entidade_id, "aceitar_divergencia", e.seguradora):
            continue
        decisoes.perguntar(db, entidade_id, "divergencia", ext.codigo, f"Extrato {ext.codigo} com diferença",
                           "; ".join(e.divergencias), {"extrato_id": ext.id, "seguradora": e.seguradora},
                           [{"id": "aceitar", "rotulo": "Está certo assim (aceitar)"},
                            {"id": "excluir", "rotulo": "Excluir o extrato para reimportar"}], "aceitar")
