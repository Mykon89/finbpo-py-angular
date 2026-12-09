"""Conciliação do contas a pagar com os débitos do banco (mesmas 6 passadas do script da planilha).

Passadas, em ordem (dias = data do débito - vencimento):
 1. fornecedor+valor          tolerância R$ 0,05, -45..+120 dias, até 6 contas somadas
 2. fornecedor+valor aprox.   até 25% (conta variável) ou 5% (fixa), -30..+20 dias, 1 conta
 3. fornecedor+desconto       pago até 30% a menos, -15..+3 dias, 1 conta (o resto vira desconto)
 4. descrição+desconto        texto do banco contém a descrição da conta (com número), -15..+5 dias
 5. categoria+valor           mesma categoria, -20..+30 dias, até 6 contas (ex.: Caju recarrega VA e VT)
 6. valor+data                só valor, -5..+15 dias, 1 conta (não casa com conta de outro fornecedor conhecido)
O fornecedor do débito é a contraparte do lançamento ou um "apelido" aprendido (favorecido do banco -> fornecedor).
Débito que sobra: regra aprendida (lançar como conta paga / ignorar) ou pergunta na Central de decisões.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Baixa,
    Categoria,
    ContaFinanceira,
    Contraparte,
    Natureza,
    Recorrencia,
    StatusTitulo,
    TipoTitulo,
    Titulo,
    Transacao,
)
from app.services import decisoes
from app.services.conciliacao import atualizar_status, vincular

TOL = Decimal("0.05")
# conta que ainda não venceu só é quitada sozinha por débito de até 5 dias antes do vencimento: o Pix do mês anterior
# para o mesmo favorecido (ex.: Helvis, Trust) não pode quitar a conta do mês seguinte. Pago antes disso: vira pergunta
# na Central de decisões. Atrasado continua valendo (conta vencida paga depois).
ANTECIPADO = -5
PASSADAS = [
    dict(nome="fornecedor+valor", dmin=ANTECIPADO, dmax=120, max_n=6, forn=True),
    dict(nome="fornecedor+valor aprox.", dmin=ANTECIPADO, dmax=20, max_n=1, forn=True, pct=Decimal("0.25")),
    dict(nome="fornecedor+desconto", dmin=ANTECIPADO, dmax=3, max_n=1, forn=True, pct=Decimal("0.30"), desc=True),
    dict(nome="descrição+desconto", dmin=ANTECIPADO, dmax=5, max_n=1, txt=True, pct=Decimal("0.30"), desc=True),
    dict(nome="categoria+valor", dmin=ANTECIPADO, dmax=30, max_n=6, cat=True),
    dict(nome="valor+data", dmin=-5, dmax=15, max_n=1),
]


@dataclass
class _Deb:
    t: Transacao
    valor: Decimal
    forn: int | None
    cat: int | None
    txt: str
    recusados: set = field(default_factory=set)  # contas que o usuário desvinculou deste débito


_SIN = {"SL": "SALA", "SLA": "SALA", "AP": "APTO", "APT": "APTO", "CONDOM": "COND", "TAXA": "TX", "PARC": "PARCELA"}
_GEN = {"DE", "DA", "DO", "DOS", "DAS", "E", "A", "O", "EM"}


def _toks(t: str) -> list[str]:
    return [_SIN.get(x, x) for x in decisoes._norm(t).split() if x not in _GEN]


def texto_bate(banco: str, desc_conta: str) -> bool:
    a, b = _toks(desc_conta), set(_toks(banco))
    if len(a) < 3 or not any(re.search(r"\d", x) for x in a):
        return False
    return all(x in b for x in a if not re.fullmatch(r"\d{2}/?\d{4}", x))


def _achar(itens: list[tuple[int, Decimal]], alvo: Decimal, max_n: int) -> list[tuple[int, Decimal]] | None:
    """Subconjunto de até max_n contas que soma o débito (busca limitada, como no script)."""
    ordem = sorted(itens, key=lambda x: -x[1])
    passos = [0]

    def dfs(i, soma, esc):
        passos[0] += 1
        if passos[0] > 200000:
            return None
        if esc and abs(soma - alvo) <= TOL:
            return list(esc)
        if len(esc) >= max_n or soma > alvo + TOL:
            return None
        for j in range(i, len(ordem)):
            esc.append(ordem[j])
            r = dfs(j + 1, soma + ordem[j][1], esc)
            esc.pop()
            if r:
                return r
        return None

    return dfs(0, Decimal(0), [])


def chave_favorecido(t: Transacao) -> str:
    return decisoes._pagador(t)[0]


def chave_multiplo(t: Transacao) -> str:
    """Quem recebeu o pagamento, estável mês a mês: CNPJ do texto, senão a descrição sem números
    (o complemento muda todo mês, ex.: "Pedido a63165b1")."""
    import re

    from app.services.complemento import extrair_documento

    doc = extrair_documento(f"{t.descricao} {t.complemento or ''}")
    if doc and len(doc) == 14:
        return f"doc:{doc}"
    return "tx:" + decisoes._norm(re.sub(r"\d", " ", t.descricao))[:60]


def aprender_multiplo(db: Session, entidade_id: int, t: Transacao, titulos: list[Titulo], uid: int | None) -> None:
    """Depois de juntar vários títulos num pagamento: os próximos desse favorecido quitam títulos da mesma categoria."""
    from collections import Counter

    cats = Counter(x.categoria_id for x in titulos if x.categoria_id)
    if len(titulos) < 2 or not cats:
        return
    cat_id = cats.most_common(1)[0][0]
    cat = db.get(Categoria, cat_id)
    decisoes.aprender(db, entidade_id, "pagamento_multiplo", chave_multiplo(t),
                      f"{(t.contraparte_nome or t.descricao)[:70]} → quita títulos de {cat.nome if cat else 'mesma categoria'} (soma)",
                      {"categoria_id": cat_id}, uid)


def ajustar_ao_pago(tit: Titulo, pago: Decimal) -> None:
    """Previsão com valor diferente do pago (ex.: salário que muda todo mês): o título passa a valer o que foi pago."""
    if abs(tit.saldo - pago) <= TOL:
        return
    antes = tit.valor
    tit.valor = (tit.desconto or Decimal("0")) + tit.valor_baixado + pago
    tit.observacao = ((tit.observacao or "") + f" · previsto R$ {antes}, ajustado ao pago R$ {pago}").strip(" ·")[:2000]


def chave_titulo(tit: Titulo) -> str:
    """O "mesmo" título mês a mês: a recorrência que o gera, senão fornecedor+categoria, senão a descrição sem números."""
    if tit.recorrencia_id:
        return f"rec:{tit.recorrencia_id}"
    if tit.contraparte_id:
        return f"cp:{tit.contraparte_id}|{tit.categoria_id or ''}"
    return "tx:" + decisoes._norm(re.sub(r"\d", " ", tit.descricao))[:60]


def aprender_ajuste(db: Session, entidade_id: int, t: Transacao, tit: Titulo, uid: int | None) -> None:
    nome = (t.contraparte_nome or t.complemento or t.descricao)[:60]
    desc = " ".join(re.sub(r"\d{1,2}/\d{4}|\d", " ", tit.descricao).split())[:60]
    decisoes.aprender(db, entidade_id, "pagar_ajustar", chave_favorecido(t),
                      f"Pagamentos para {nome} quitam {desc} (o valor previsto vira o pago)", {"titulo": chave_titulo(tit)}, uid)


def _por_regra_ajuste(db, entidade_id: int, livres: list, titulos: list[Titulo], saldo: dict) -> int:
    """Favorecido aprendido: quita a previsão dele mais próxima da data, com o valor que foi pago."""
    feitos = 0
    for d in list(livres):
        r = decisoes.regra(db, entidade_id, "pagar_ajustar", chave_favorecido(d.t))
        if not r:
            continue
        cand = [l for l in titulos if saldo[l.id] > TOL and l.id not in d.recusados and chave_titulo(l) == r.acao.get("titulo")
                and ANTECIPADO <= (d.t.data - l.vencimento).days <= 25]
        if not cand:
            continue
        tit = min(cand, key=lambda l: abs((d.t.data - l.vencimento).days))
        ajustar_ao_pago(tit, d.valor)
        vincular(db, d.t, tit, d.valor)
        saldo[tit.id] = Decimal(0)
        tit.observacao = ((tit.observacao or "") + " · conciliado (regra aprendida)").strip(" ·")[:2000]
        r.vezes_aplicada += 1
        livres.remove(d)
        feitos += 1
    return feitos


def _por_combinacao(db, entidade_id: int, livres: list, titulos: list[Titulo], saldo: dict) -> int:
    """Pagamento de favorecido aprendido (ex.: Caju): acha os títulos da categoria que somam o valor e quita todos."""
    feitos = 0
    for d in list(livres):
        r = decisoes.regra(db, entidade_id, "pagamento_multiplo", chave_multiplo(d.t))
        if not r:
            continue
        cand = [l for l in titulos if saldo[l.id] > TOL and l.id not in d.recusados and l.categoria_id == r.acao.get("categoria_id")
                and ANTECIPADO <= (d.t.data - l.vencimento).days <= 45]
        cand.sort(key=lambda l: abs((d.t.data - l.vencimento).days))
        hit = _achar([(l.id, saldo[l.id]) for l in cand[:16]], d.valor, 8)
        if not hit:
            continue
        por_id = {l.id: l for l in cand}
        for tid, v in hit:
            saldo[tid] -= v
            vincular(db, d.t, por_id[tid], v)
            por_id[tid].observacao = ((por_id[tid].observacao or "") + " · conciliado (pagamento de vários títulos aprendido)").strip(" ·")[:2000]
        livres.remove(d)
        feitos += 1
    return feitos


_AUTO = re.compile(r"\s*·?\s*conciliado \((fornecedor\+valor|fornecedor\+valor aprox\.|fornecedor\+desconto|descrição\+desconto|"
                   r"categoria\+valor|valor\+data|regra aprendida|pagamento de vários títulos aprendido)\)")


_ACRESC = re.compile(r"\s*·?\s*pago com acréscimo de R\$ ([\d.]+)")
_AJUSTE = re.compile(r"\s*·?\s*previsto R\$ ([\d.]+), ajustado ao pago R\$ ([\d.]+)")
LANCADO_DO_BANCO = "Lançado a partir do banco"


def _reverter_ajustes(tit: Titulo) -> None:
    """A conta ficou sem nenhum pagamento do banco: desfaz o que a conciliação mudou nela junto com a baixa (desconto,
    acréscimo de juros, valor ajustado ao pago, marca "conciliado (...)"). Conta criada só a partir do lançamento do
    banco é cancelada: ela não existia antes dele."""
    if tit.status == StatusTitulo.CANCELADO or any(b.transacao_id for b in tit.baixas):
        return
    obs = tit.observacao or ""
    if obs.startswith(LANCADO_DO_BANCO) and not tit.baixas:
        tit.status = StatusTitulo.CANCELADO
        tit.observacao = f"{obs} · cancelado: o lançamento do banco foi desvinculado"[:2000]
        return
    if _AUTO.search(obs):
        tit.desconto = Decimal(0)  # desconto (pago a menos) veio da conciliação desfeita
    for m in _ACRESC.finditer(obs):
        tit.valor -= Decimal(m.group(1))
    aj = _AJUSTE.search(obs)
    if aj and not tit.anexo_nome:  # ajuste feito por boleto/documento anexado continua valendo
        tit.valor = Decimal(aj.group(1))
        obs = _AJUSTE.sub("", obs)
    tit.observacao = _ACRESC.sub("", _AUTO.sub("", obs)).strip(" ·") or None
    atualizar_status(tit)


def desfazer_baixa(db: Session, tit: Titulo, baixa) -> None:
    """Tira uma baixa (Desfazer na conta, Desvincular no banco, limpeza automática) sem deixar resto da conciliação."""
    trn = db.get(Transacao, baixa.transacao_id) if baixa.transacao_id else None
    tit.baixas.remove(baixa)
    db.flush()
    if trn:
        outras = db.scalar(select(func.count()).select_from(Baixa).where(Baixa.transacao_id == trn.id))
        trn.conciliada = bool(outras)
    _reverter_ajustes(tit)
    atualizar_status(tit)


def _limpar_desfeitos(db: Session, entidade_id: int) -> int:
    """Versões anteriores desfaziam a baixa e deixavam a marca/desconto/acréscimo da conciliação na conta (ou a conta
    criada a partir do banco em aberto): limpa as contas sem nenhuma baixa que ainda carregam esse resto."""
    n = 0
    for tit in db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
            Titulo.entidade_id == entidade_id, Titulo.tipo == TipoTitulo.PAGAR, Titulo.observacao.is_not(None),
            Titulo.status != StatusTitulo.CANCELADO)):
        obs = tit.observacao or ""
        if tit.baixas or not (_AUTO.search(obs) or _ACRESC.search(obs) or obs.startswith(LANCADO_DO_BANCO)):
            continue
        _reverter_ajustes(tit)
        n += 1
    if n:
        db.flush()
    return n


def _desfazer_antecipados(db: Session, entidade_id: int) -> int:
    """Versão anterior conciliava sozinha débitos de até 45 dias antes do vencimento: a baixa automática que ficou fora
    do limite atual é desfeita (o débito volta a procurar a conta certa ou vira pergunta). Baixa feita à mão fica."""
    n = 0
    for tit in db.scalars(select(Titulo).options(selectinload(Titulo.baixas)).where(
            Titulo.entidade_id == entidade_id, Titulo.tipo == TipoTitulo.PAGAR, Titulo.observacao.is_not(None))):
        if not _AUTO.search(tit.observacao or ""):
            continue
        ruins = [b for b in tit.baixas if b.transacao_id and (b.data - tit.vencimento).days < ANTECIPADO]
        if not ruins:
            continue
        for b in ruins:
            desfazer_baixa(db, tit, b)
        n += 1
    if n:
        db.flush()
    return n


def conciliar_pagar(db: Session, entidade_id: int, dias: int = 180, perguntar: bool = True) -> dict:
    from app.services import estornos

    estornos.parear(db, entidade_id, dias)  # pagamento devolvido pelo banco: a saída e o estorno se anulam
    _desfazer_antecipados(db, entidade_id)
    _limpar_desfeitos(db, entidade_id)
    debitos_t = db.scalars(
        select(Transacao).join(ContaFinanceira).where(
            ContaFinanceira.entidade_id == entidade_id, Transacao.valor < 0, Transacao.conciliada.is_(False),
            Transacao.data >= date.today() - timedelta(days=dias)).order_by(Transacao.data)
    ).all()
    titulos = db.scalars(
        select(Titulo).options(selectinload(Titulo.baixas)).where(
            Titulo.entidade_id == entidade_id, Titulo.tipo == TipoTitulo.PAGAR,
            Titulo.status.in_([StatusTitulo.ABERTO, StatusTitulo.PARCIAL]))
    ).all()
    saldo = {t.id: t.saldo for t in titulos}
    por_id = {t.id: t for t in titulos}
    recusados = decisoes.vinculos_recusados(db, entidade_id)
    livres: list[_Deb] = []
    for t in debitos_t:
        if decisoes.regra(db, entidade_id, "ignorar_lancamento", decisoes._grupo_transacao(t)[0]):
            t.conciliada = True
            continue
        apelido = decisoes.regra(db, entidade_id, "favorecido", chave_favorecido(t))
        forn = apelido.acao["contraparte_id"] if apelido else t.contraparte_id
        livres.append(_Deb(t, -t.valor, forn, t.categoria_id, f"{t.descricao} {t.complemento or ''}",
                           {int(k.split(":")[2]) for k in recusados if k.startswith(f"{t.id}:tit:")}))
    feitos = _por_regra_ajuste(db, entidade_id, livres, titulos, saldo)
    feitos += _por_combinacao(db, entidade_id, livres, titulos, saldo)
    variaveis_dif: list[tuple[Titulo, Decimal]] = []
    for ps in PASSADAS:
        for d in list(livres):
            abertos = [l for l in titulos if saldo[l.id] > TOL and l.id not in d.recusados]
            cand = []
            for l in abertos:
                dd = (d.t.data - l.vencimento).days
                if dd < ps["dmin"] or dd > ps["dmax"]:
                    continue
                if ps.get("txt"):
                    ok = texto_bate(d.txt, l.descricao)
                elif ps.get("cat"):
                    ok = d.cat is not None and l.categoria_id == d.cat
                elif ps.get("forn"):
                    ok = d.forn is not None and l.contraparte_id == d.forn
                else:
                    ok = not (d.forn and l.contraparte_id and l.contraparte_id != d.forn)
                if ok:
                    cand.append(l)
            cand.sort(key=lambda l: abs((d.t.data - l.vencimento).days))
            if ps["max_n"] > 1:
                cand = cand[:16]
            if not cand:
                continue
            hit = None
            if ps.get("pct"):
                for l in cand:
                    s = saldo[l.id]
                    if ps.get("txt") and abs(s - d.valor) <= TOL:
                        ok = True
                    elif ps.get("desc"):
                        ok = d.valor < s and s - d.valor <= s * ps["pct"]
                    else:
                        lim = ps["pct"] if l.natureza == Natureza.VARIAVEL else Decimal("0.05")
                        ok = abs(s - d.valor) <= s * lim
                    if ok:
                        hit = [(l.id, d.valor)]
                        break
            else:
                hit = _achar([(l.id, saldo[l.id]) for l in cand], d.valor, ps["max_n"])
            if not hit:
                continue
            for tid, v in hit:
                tit = por_id[tid]
                if ps.get("pct"):
                    dif = saldo[tid] - v
                    if dif > 0:
                        tit.desconto = (tit.desconto or Decimal(0)) + dif  # pago a menos: desconto
                    elif dif < 0:
                        tit.valor += -dif  # pago a mais: juros/multa
                        tit.observacao = ((tit.observacao or "") + f" · pago com acréscimo de R$ {-dif}").strip(" ·")
                    if tit.recorrencia_id and abs(dif) > saldo[tid] * Decimal("0.05"):
                        variaveis_dif.append((tit, v))
                    saldo[tid] = Decimal(0)
                else:
                    saldo[tid] -= v
                vincular(db, d.t, tit, v)
                tit.observacao = ((tit.observacao or "") + f" · conciliado ({ps['nome']})").strip(" ·")[:2000]
            livres.remove(d)
            feitos += 1
    criadas = _auto_lancar(db, entidade_id, livres)
    if perguntar:
        _perguntar(db, entidade_id, [d for d in livres if not d.t.conciliada], titulos, saldo)
        for tit, v in variaveis_dif:
            _perguntar_recorrencia(db, entidade_id, tit, v)
    db.commit()
    return {"conciliados": feitos, "lancados_automaticamente": criadas, "sem_conta": sum(1 for d in livres if not d.t.conciliada)}


def _lancar_pago(db, entidade_id: int, t: Transacao, contraparte_id: int | None, categoria_id: int | None, descricao: str) -> Titulo:
    tit = Titulo(entidade_id=entidade_id, tipo=TipoTitulo.PAGAR, descricao=descricao[:255], contraparte_id=contraparte_id,
                 categoria_id=categoria_id, competencia=t.data.replace(day=1), vencimento=t.data, valor=-t.valor,
                 natureza=Natureza.VARIAVEL, observacao=LANCADO_DO_BANCO)
    db.add(tit)
    db.flush()
    vincular(db, t, tit, -t.valor)
    if categoria_id:
        t.categoria_id, t.categoria_origem = categoria_id, "regra"
    return tit


def _auto_lancar(db, entidade_id: int, livres: list[_Deb]) -> int:
    """Favorecidos aprendidos como "lançar como conta paga" (ex.: retirada de sócio, abastecimento, tarifas fixas)."""
    n = 0
    for d in livres:
        r = decisoes.regra(db, entidade_id, "criar_cap", chave_favorecido(d.t))
        if r:
            _lancar_pago(db, entidade_id, d.t, r.acao.get("contraparte_id") or d.t.contraparte_id, r.acao.get("categoria_id"),
                         r.acao.get("descricao") or d.t.descricao)
            n += 1
    return n


# Bom senso pelo nome de quem recebeu: (texto do favorecido, categorias que combinam, em ordem de preferência)
_TIPOS_GASTO = [
    (r"\bPOSTO\b|COMBUST|PETROBRAS|IPIRANGA|\bSHELL\b|\bALE\b|RAIZEN|GASOLIN|ABASTEC",
     r"combust|abastec|gasolin|ve[ií]culo|frota|transporte|deslocamento"),
    (r"ESTACIONA|ESTAPAR|ZONA AZUL|PEDAGIO|SEM PARAR|CONECTCAR|VELOE", r"estaciona|ped[aá]gio|ve[ií]culo|transporte|deslocamento"),
    (r"\bUBER\b|\b99\s?(APP|TAXI|POP)\b|\bTAXI|CABIFY|LOCALIZA|MOVIDA|UNIDAS", r"transporte|deslocamento|uber|t[aá]xi|viage"),
    (r"RESTAURANTE|LANCHONETE|PADARIA|PANIFIC|CHURRASC|PIZZ|BURGER|IFOOD|CAFE|CAFETERIA|LANCHE|SUSHI|\bBAR\b",
     r"aliment|refei[cç]|lanche|restaurante"),
    (r"SUPERMERC|MERCADO|ATACAD|HORTIFRUTI|ASSAI|CARREFOUR|EXTRA\b|PAO DE ACUCAR", r"mercado|aliment|copa|cozinha|limpeza"),
    (r"FARMACIA|DROGARIA|DROGA\s|PAGUE MENOS|RAIA|PACHECO", r"farm[aá]c|medic|sa[uú]de"),
    (r"PAPELARIA|KALUNGA|LIVRARIA|GRAFICA", r"papelaria|material de escrit|material de expedi|escrit[oó]rio|gr[aá]fica"),
    (r"CORREIOS|SEDEX", r"correio|postag|frete"),
    (r"ELETRO|MAGAZINE|CASAS BAHIA|AMAZON|MERCADO ?LIVRE|KABUM|LEROY|FERRAGEN|MATERIAIS DE CONSTRU",
     r"equipament|manuten[cç]|material|compras|m[oó]veis"),
    (r"NEOENERGIA|ENEL|CEB\b|CEMIG|LIGHT\b|COPEL|ENERGIA", r"energia|luz"),
    (r"CAESB|SABESP|CEDAE|SANEAMENTO|\bAGUA\b", r"[aá]gua|saneamento"),
    (r"VIVO|CLARO|\bTIM\b|\bOI\b|INTERNET|TELECOM|\bNET\b", r"telefon|internet|telecom|celular"),
]


def categoria_pelo_nome(cats: list[Categoria], texto: str) -> Categoria | None:
    """Categoria que o nome do favorecido sugere (AUTO POSTO → Combustível), entre as que a empresa tem."""
    up = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().upper()
    for padrao, cat_re in _TIPOS_GASTO:
        if re.search(padrao, up):
            for parte in cat_re.split("|"):  # a 1ª palavra da lista que existir ganha (combustível antes de transporte)
                c = next((c for c in cats if re.search(parte, c.nome, re.I)), None)
                if c:
                    return c
    return None


def _categoria_sugerida(db, entidade_id: int, t: Transacao, cats: list[Categoria], hist: dict) -> Categoria | None:
    """Histórico do mesmo favorecido > nome (posto, restaurante...)."""
    por_id = {c.id: c for c in cats}
    s = hist.get(t.id)
    if s and s.categoria_id in por_id and s.confianca >= 0.6:
        return por_id[s.categoria_id]
    return categoria_pelo_nome(cats, " ".join(x for x in (t.contraparte_nome, t.complemento, t.descricao) if x))


_GENERICAS = {"salario", "sal", "comissao", "conta", "pix", "emitido", "enviado", "outra", "pagamento", "parcela", "parceiro",
              "parceira", "repasse", "ltda", "servicos", "auto"}


def _parece(a: str, b: str) -> bool:
    """O pagamento e a conta citam a mesma pessoa/empresa (FABIANA CAIXETA x SALARIO FABI CAIXETA)."""
    from app.services.categorizacao import palavras

    pa, pb = palavras(a) - _GENERICAS, palavras(b) - _GENERICAS
    return any(x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x))) for x in pa for y in pb)


def _sugeridas(cat: Categoria | None, hist, afins: list[Titulo]) -> list[int]:
    """Categorias para o topo da lista de escolha: pelo nome, pelo histórico do favorecido e das contas parecidas."""
    ids = ([cat.id] if cat else []) + ([hist.categoria_id] if hist else []) + [l.categoria_id for l in afins if l.categoria_id]
    return list(dict.fromkeys(ids))[:5]


def _perguntar(db, entidade_id: int, livres: list[_Deb], titulos: list[Titulo], saldo: dict) -> None:
    from app.services.categorizacao import sugerir

    cats = db.scalars(select(Categoria).where(Categoria.entidade_id == entidade_id, Categoria.ativo.is_(True))).all()
    hist = {s.transacao_id: s for s in sugerir(db, entidade_id)} if livres else {}
    for d in livres:
        t = d.t
        nome = t.contraparte_nome or t.complemento or t.descricao
        cat = _categoria_sugerida(db, entidade_id, t, cats, hist)
        abertos = [l for l in titulos if saldo[l.id] > TOL and l.id not in d.recusados and abs((t.data - l.vencimento).days) <= 45]
        # primeiro as contas do mesmo favorecido ou da categoria sugerida; as de valor parecido só completam a lista
        afins = [l for l in abertos if (cat and l.categoria_id == cat.id) or (t.contraparte_id and l.contraparte_id == t.contraparte_id)
                 or _parece(nome, l.descricao)]
        ordem = lambda l: (abs(saldo[l.id] - d.valor), abs((t.data - l.vencimento).days))  # noqa: E731
        perto = list(dict.fromkeys(sorted(afins, key=ordem) + sorted(abertos, key=ordem)))[:5]
        opcoes = []
        if cat:
            opcoes.append({"id": f"lancar_cat:{cat.id}", "rotulo": f"Não tem conta: lançar como conta paga em {cat.nome}"})
        opcoes += [{"id": f"tit:{l.id}", "rotulo": f"É a conta {l.descricao[:60]} — R$ {saldo[l.id]} (venc. {l.vencimento:%d/%m})"
                    + ("" if abs(saldo[l.id] - d.valor) <= TOL else f" · a previsão passa a R$ {d.valor}")} for l in perto]
        opcoes += [
            {"id": "fornecedor", "rotulo": "É de um fornecedor/sócio que já tem contas (pode pagar várias de uma vez)", "campos": ["fornecedor"]},
            {"id": "lancar", "rotulo": "Não tem conta: lançar como conta paga (escolher a categoria)", "campos": ["categoria_id", "descricao"]},
            {"id": "socio", "rotulo": "Retirada de sócio (antecipação de lucros)"},
            {"id": "ignorar", "rotulo": "Transferência entre contas / aplicação (não é despesa)"},
        ]
        # sugere a conta só quando ela tem a ver com o pagamento (mesmo favorecido/categoria/nome) e o valor é próximo,
        # ou quando o valor é exatamente o da conta; senão, a categoria pelo nome
        bom = next((l for l in perto if (l in afins and abs(saldo[l.id] - d.valor) <= d.valor * Decimal("0.3"))
                    or abs(saldo[l.id] - d.valor) <= TOL), None)
        sugestao = f"tit:{bom.id}" if bom else (f"lancar_cat:{cat.id}" if cat else None)
        decisoes.perguntar(db, entidade_id, "debito_sem_conta", f"tr:{t.id}", f"Pagamento de R$ {d.valor} para {nome[:80]}",
                           f"{t.data:%d/%m/%Y} · {t.descricao[:120]}. Nenhuma conta a pagar bateu."
                           + (f" Pelo nome, parece {cat.nome}." if cat else ""),
                           {"ids": [t.id], "nome": nome[:80], "sinal": "-", "categorias_sugeridas": _sugeridas(cat, hist.get(t.id), afins)},
                           opcoes, sugestao)


def _perguntar_recorrencia(db, entidade_id: int, tit: Titulo, pago: Decimal) -> None:
    rec = db.get(Recorrencia, tit.recorrencia_id)
    if not rec or rec.valor == pago:
        return
    decisoes.perguntar(db, entidade_id, "recorrencia_valor", f"rec:{rec.id}",
                       f"{rec.descricao[:80]} veio R$ {pago} (previsto R$ {rec.valor})",
                       "Atualizar o valor das próximas contas desta recorrência?",
                       {"recorrencia_id": rec.id, "valor": str(pago)},
                       [{"id": "atualizar", "rotulo": f"Sim, passar a prever R$ {pago}"}, {"id": "manter", "rotulo": "Não, foi só este mês"}], "manter")


def _categoria_socio(db, entidade_id: int) -> Categoria | None:
    cats = db.scalars(select(Categoria).where(Categoria.entidade_id == entidade_id, Categoria.ativo.is_(True))).all()
    return next((c for c in cats if re.search(r"antecipa..o de lucros|distribui..o de lucros|retirada", c.nome, re.I)), None)


def responder_debito(db, p, opcao, valores, sempre, uid):
    t = db.get(Transacao, p.contexto["ids"][0])
    if t.conciliada:
        return None
    chave = chave_favorecido(t)
    nome = p.contexto.get("nome", "")
    if opcao.startswith("tit:"):
        tit = db.scalar(select(Titulo).options(selectinload(Titulo.baixas)).where(Titulo.id == int(opcao[4:])))
        ajustar_ao_pago(tit, -t.valor)  # a previsão passa a valer o que foi pago
        vincular(db, t, tit, -t.valor)
        if sempre:
            aprender_ajuste(db, p.entidade_id, t, tit, uid)
        if sempre and tit.contraparte_id and tit.contraparte_id != t.contraparte_id:
            cp = db.get(Contraparte, tit.contraparte_id)
            return decisoes.aprender(db, p.entidade_id, "favorecido", chave, f"Pagamentos para {nome} são do fornecedor {cp.nome}",
                                     {"contraparte_id": cp.id}, uid)
        return None
    if opcao == "fornecedor":
        from fastapi import HTTPException
        from sqlalchemy import func

        nome_f = " ".join((valores.get("fornecedor") or "").split())
        cps = db.scalars(select(Contraparte).where(Contraparte.entidade_id == p.entidade_id, Contraparte.nome.ilike(f"%{nome_f}%"))).all() if len(nome_f) >= 3 else []
        com_conta = [c for c in cps if db.scalar(select(func.count(Titulo.id)).where(Titulo.contraparte_id == c.id))]
        if len(com_conta) != 1:
            raise HTTPException(422, "Não achei um único fornecedor com esse nome que tenha contas" + (f": {', '.join(c.nome for c in com_conta[:5])}" if com_conta else ""))
        cp = com_conta[0]
        r = decisoes.aprender(db, p.entidade_id, "favorecido", chave, f"Pagamentos para {nome} são do fornecedor {cp.nome}", {"contraparte_id": cp.id}, uid)
        db.flush()
        conciliar_pagar(db, p.entidade_id, perguntar=False)
        if not t.conciliada:
            raise HTTPException(422, f"Aprendi que é {cp.nome}, mas nenhuma combinação das contas dele bate com R$ {-t.valor}")
        return r
    if opcao == "ignorar":
        t.conciliada = True
        if sempre:
            k = decisoes._grupo_transacao(t)[0]
            return decisoes.aprender(db, p.entidade_id, "ignorar_lancamento", k, f"Ignorar pagamentos para {nome} (transferência)", {}, uid)
        return None
    if opcao == "socio":
        cat = _categoria_socio(db, p.entidade_id)
        cat_id, desc = (cat.id if cat else None), f"RETIRADA {nome}"[:120]
    elif opcao.startswith("lancar_cat:"):  # categoria que o nome sugeriu (posto → Combustível)
        cat = db.get(Categoria, int(opcao.split(":", 1)[1]))
        if not cat or cat.entidade_id != p.entidade_id:
            from fastapi import HTTPException

            raise HTTPException(422, "Categoria não encontrada")
        cat_id, desc = cat.id, (valores.get("descricao") or "").strip() or nome or t.descricao
    else:
        cat_id = int(valores.get("categoria_id") or 0) or None
        cat = db.get(Categoria, cat_id) if cat_id else None
        if not cat or cat.entidade_id != p.entidade_id:
            from fastapi import HTTPException

            raise HTTPException(422, "Escolha a categoria")
        desc = (valores.get("descricao") or "").strip() or nome or t.descricao
    _lancar_pago(db, p.entidade_id, t, t.contraparte_id, cat_id, desc)
    if sempre:
        return decisoes.aprender(db, p.entidade_id, "criar_cap", chave,
                                 f"Pagamentos para {nome}: lançar como conta paga ({cat.nome if cat else 'sem categoria'})",
                                 {"categoria_id": cat_id, "descricao": desc, "contraparte_id": t.contraparte_id}, uid)
    return None


def responder_recorrencia(db, p, opcao, valores, sempre, uid):
    if opcao == "atualizar":
        rec = db.get(Recorrencia, p.contexto["recorrencia_id"])
        rec.valor = Decimal(p.contexto["valor"])
        for tit in db.scalars(select(Titulo).where(Titulo.recorrencia_id == rec.id, Titulo.status == StatusTitulo.ABERTO,
                                                   Titulo.vencimento > date.today())):
            tit.valor = rec.valor
    return None


decisoes.RESPONDER["debito_sem_conta"] = responder_debito
decisoes.RESPONDER["recorrencia_valor"] = responder_recorrencia
decisoes.TIPOS["debito_sem_conta"] = "Pagamento sem conta a pagar"
decisoes.TIPOS["recorrencia_valor"] = "Conta recorrente com valor diferente"
