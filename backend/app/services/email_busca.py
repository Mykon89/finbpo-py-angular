"""Busca no e-mail das propostas (Gmail por IMAP, só leitura) para descobrir ramo e parceiro de um cliente.

Procura pelo nome do cliente nos últimos EMAIL_BUSCA_MESES meses. Lê só assunto e texto das mensagens encontradas,
extrai ramo/parceiro e guarda apenas isso (mais assunto e data) em ConsultaEmail. Não altera nada na caixa.
"""

import email
import imaplib
import logging
import re
from datetime import UTC, datetime, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ConsultaEmail
from app.services.comissoes import _sem_acento
from app.services.fechamento import norm_seguradora

log = logging.getLogger("finbpo.email")
REVALIDAR_DIAS = 7  # consulta guardada vale 7 dias; depois busca de novo (chegam e-mails novos)

# assunto da proposta → ramo (mesmos nomes do ramo detalhado)
_RAMO_ASSUNTO = [
    (r"FROTA", "Frota"), (r"\bAUTO\b|AUTOMOVEL|MOTO\b", "Automóvel"), (r"RESIDENC", "Residencial"),
    (r"EMPRESARIAL", "Empresarial"), (r"CONDOMIN", "Condomínio"), (r"RC\s*PROF|RESPONSABILIDADE CIVIL PROF", "RC Profissional"),
    (r"RC\s*OBRA", "RC Obras"), (r"RESPONSABILIDADE CIVIL|\bRC\b", "Responsabilidade Civil"), (r"EVENTO", "Evento"),
    (r"CELULAR|SMARTPHONE", "Celular"), (r"EQUIPAMENTO", "Equipamentos"), (r"FRANQUIA", "Franquia"), (r"FIANCA", "Fiança"), (r"PET ?LOVE|\bPET\b", "Pet"),
    (r"ODONTO", "Odonto"), (r"\bPME\b|ADESAO|SAUDE|\bPF\b", "Saúde"), (r"\bVIDA\b", "Vida"), (r"CONSORCIO", "Consórcio"),
    (r"VIAGEM", "Viagem"),
]


def nome_para_busca(cliente: str) -> str:
    """Tira prefixos do extrato ("(017) CA - ALEXANDRE ...") e números: só o nome do cliente vai para a busca."""
    t = " ".join(_sem_acento(cliente or "").upper().split())
    t = re.sub(r"^\(\d+\)\s*[A-Z]{1,3}\s*-\s*", "", t)
    t = re.sub(r"[^A-Z ]", " ", t)
    return " ".join(t.split())


def produtor_do_remetente(remetente: str) -> str | None:
    """EMAIL_PRODUTORES: e-mail que mandou a proposta → produtora (só o endereço vai para o .env, não para o código)."""
    for par in settings.email_produtores.split(","):
        end, _, prod = par.partition(":")
        if end.strip().lower() and end.strip().lower() == (remetente or "").lower() and prod.strip():
            return prod.strip().upper()
    return None


def vinculo(achados: list[dict], origens: dict[tuple, str], origem_fechamento: str | None = None) -> tuple[tuple, dict] | None:
    """(origem, produtor, parceiro) que as propostas do e-mail indicam, se for um só; senão None.

    INDICAÇÃO MINHA → tudo é da produtora. PARCEIRO - X → parceiro X e a origem mais usada com essa produtora e esse
    parceiro. Sem parceiro no e-mail → origem do FECHAMENTO (se o cliente estiver lá), senão EMAIL_ORIGEM_PADRAO (KETTE).
    """
    vistos = {}
    for a in achados:
        prod = a.get("produtor")
        if not prod or not a.get("proposta"):
            continue
        if a.get("indicacao_propria"):
            v = (prod, prod, prod)
        elif a.get("parceiro"):
            par = a["parceiro"].upper()
            org = origens.get((prod, par))
            if not org:
                continue
            v = (org, prod, par)
        else:
            v = ((origem_fechamento or settings.email_origem_padrao or "").upper() or None, prod, None)
            if not v[0]:
                continue
        vistos.setdefault(v, a)
    return next(iter(vistos.items())) if len(vistos) == 1 else None


def motivo(achados: list[dict], origens: dict[tuple, str], origem_fechamento: str | None = None) -> str:
    """Por que o e-mail não resolveu sozinho (vai no texto da pergunta)."""
    if not configurado():
        return "Busca no e-mail não configurada."
    if not achados:
        return "Nenhum e-mail com o nome do cliente."
    props = [a for a in achados if a.get("proposta")]
    if not props:
        return "Há e-mails com o nome, mas nenhum com PROPOSTA ou APÓLICE no assunto."
    com_prod = [a for a in props if a.get("produtor")]
    if not com_prod:
        rem = sorted({a.get("remetente") or "?" for a in props})
        return ("Proposta no e-mail, mas o remetente não está em EMAIL_PRODUTORES: " + ", ".join(rem[:3])
                + ". Inclua no .env (endereço:PRODUTORA) para resolver sozinho.")
    sem_org = sorted({a["parceiro"] for a in com_prod if a.get("parceiro") and not a.get("indicacao_propria")
                      and not origens.get((a["produtor"], a["parceiro"].upper()))})
    if sem_org and len(sem_org) == len({a.get("parceiro") for a in com_prod}):
        return f"Parceiro {', '.join(sem_org)} citado no e-mail ainda não tem origem conhecida na BASE."
    return "As propostas do e-mail indicam vínculos diferentes; escolha o certo."


def configurado() -> bool:
    return bool(settings.email_busca_usuario and settings.email_busca_senha)


def _txt(v) -> str:
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:  # noqa: BLE001
        return v or ""


def _corpo(msg) -> str:
    for parte in msg.walk() if msg.is_multipart() else [msg]:
        if parte.get_content_type() == "text/plain" and not parte.get_filename():
            try:
                return parte.get_payload(decode=True).decode(parte.get_content_charset() or "utf-8", "replace")
            except Exception:  # noqa: BLE001
                continue
    return ""


def extrair(assunto: str, corpo: str) -> dict:
    """Do assunto/texto da proposta: ramo, parceiro e se é indicação da própria produtora."""
    a = _sem_acento(assunto).upper()
    c = _sem_acento(corpo.split("\n> ")[0]).upper()  # ignora o texto citado nas respostas
    ramo = next((n for p, n in _RAMO_ASSUNTO if re.search(p, a)), None)
    parceiro = None
    m = re.search(r"PARCEIR[OA]\s*[-:]\s*([A-Z][A-Z .]{1,40})", c) or re.search(r"INDICACAO\s*:\s*([A-Z][A-Z .]{1,40})", c)
    if m:
        parceiro = " ".join(m.group(1).split()).strip(" .")
    return {"ramo": ramo, "parceiro": parceiro, "indicacao_propria": bool(re.search(r"INDICACAO\s+MINHA", c)),
            "proposta": bool(re.search(r"PROPOSTA|APOLICE", a))}


def _pasta_todos(imap) -> str:
    _, linhas = imap.list()
    for l in linhas or []:
        t = l.decode(errors="replace")
        if "\\All" in t:
            return t.split(' "/" ')[-1].strip()
    return "INBOX"


def _buscar_imap(nome: str) -> list[dict]:
    desde = (datetime.now() - timedelta(days=30 * settings.email_busca_meses)).strftime("%Y/%m/%d")
    consulta = f'"{nome}" after:{desde}'.replace("\\", "")
    saida = []
    with imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=30) as imap:
        imap.login(settings.email_busca_usuario, settings.email_busca_senha)
        imap.select(_pasta_todos(imap), readonly=True)  # só leitura: nem marca como lido
        _, dados = imap.uid("SEARCH", "X-GM-RAW", f'"{consulta.replace(chr(34), chr(92) + chr(34))}"')
        uids = (dados[0] or b"").split()[-30:]
        for uid in uids:
            _, partes = imap.uid("FETCH", uid, "(BODY.PEEK[])")
            if not partes or not isinstance(partes[0], tuple):
                continue
            msg = email.message_from_bytes(partes[0][1])
            assunto = _txt(msg.get("Subject"))
            try:
                data = parsedate_to_datetime(msg.get("Date")).date().isoformat()
            except Exception:  # noqa: BLE001
                data = None
            de = parseaddr(_txt(msg.get("From")))[1].lower()
            prod = produtor_do_remetente(de)
            saida.append({"assunto": assunto[:200], "data": data, "produtor": prod, "remetente": None if prod else de,
                          **extrair(assunto, _corpo(msg)),
                          "seguradora": None, "_texto": _sem_acento(assunto + " " + _corpo(msg)).upper()})
    return saida


def consultar(db: Session, entidade_id: int, cliente: str, seguradora: str) -> list[dict]:
    """Propostas/apólices do cliente no e-mail (do cache, se consultado há pouco)."""
    if not configurado() or not cliente:
        return []
    nome = nome_para_busca(cliente)
    if not nome:
        return []
    chave = f"{norm_seguradora(seguradora)}|{nome}"[:255]
    c = db.scalar(select(ConsultaEmail).where(ConsultaEmail.entidade_id == entidade_id, ConsultaEmail.chave == chave))
    agora = datetime.now(UTC)
    if c and (agora - c.consultado_em.replace(tzinfo=c.consultado_em.tzinfo or UTC)).days < REVALIDAR_DIAS:
        return c.resultado or []
    try:
        achados = _buscar_imap(nome)
    except (imaplib.IMAP4.error, OSError) as e:
        log.warning("busca no e-mail falhou: %s", e)
        return []
    seg = norm_seguradora(seguradora)
    for a in achados:  # o e-mail cita a seguradora? (a proposta nem sempre cita)
        a["seguradora"] = seg if seg and seg in a.pop("_texto") else None
    achados = [a for a in achados if a["proposta"] or a["seguradora"]]
    if not c:
        c = ConsultaEmail(entidade_id=entidade_id, chave=chave)
        db.add(c)
    c.resultado, c.consultado_em = achados, agora
    db.flush()
    return achados


def melhor(achados: list[dict], campo: str) -> tuple[set, list[dict]]:
    """Valores distintos de um campo, preferindo os e-mails que citam a seguradora."""
    com = [a for a in achados if a.get(campo)]
    pref = [a for a in com if a.get("seguradora")] or com
    return {a[campo] for a in pref}, pref


def citar(a: dict) -> str:
    d = a.get("data") or ""
    return f'"{a["assunto"]}"' + (f" ({d[8:10]}/{d[5:7]}/{d[:4]})" if d else "")
