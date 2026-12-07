"""Código de barras do boleto: lido da imagem do PDF (ou foto) ou da linha digitável no texto, conferido pelos
dígitos verificadores, e convertido na linha digitável que o app do banco aceita ("Copiar código").

Boleto bancário: 44 dígitos no código de barras, 47 na linha digitável.
Convênio/concessionária (começa com 8): 44 no código, 48 na linha (4 blocos de 11 + DV).
"""

import re
from datetime import date, timedelta
from decimal import Decimal


def _mod10(num: str) -> int:
    soma, peso = 0, 2
    for d in reversed(num):
        p = int(d) * peso
        soma += p // 10 + p % 10
        peso = 1 if peso == 2 else 2
    return (10 - soma % 10) % 10


def _mod11_banco(num: str) -> int:
    soma, peso = 0, 2
    for d in reversed(num):
        soma += int(d) * peso
        peso = 2 if peso == 9 else peso + 1
    dv = 11 - soma % 11
    return 1 if dv in (0, 10, 11) else dv


def _mod11_conv(num: str) -> int:
    soma, peso = 0, 2
    for d in reversed(num):
        soma += int(d) * peso
        peso = 2 if peso == 9 else peso + 1
    r = soma % 11
    return 0 if r in (0, 1) else 11 - r


def barra_valida(barra: str) -> bool:
    if not re.fullmatch(r"\d{44}", barra or ""):
        return False
    if barra[0] == "8":
        resto = barra[:3] + barra[4:]
        dv = _mod10(resto) if barra[2] in "67" else _mod11_conv(resto)
        return int(barra[3]) == dv
    return int(barra[4]) == _mod11_banco(barra[:4] + barra[5:])


def linha_digitavel(barra: str) -> str:
    """Código de barras (44) → linha digitável formatada."""
    if barra[0] == "8":
        mod = _mod10 if barra[2] in "67" else _mod11_conv
        blocos = [barra[i:i + 11] for i in range(0, 44, 11)]
        return " ".join(f"{b}-{mod(b)}" for b in blocos)
    c1 = barra[0:4] + barra[19:24]
    c2 = barra[24:34]
    c3 = barra[34:44]
    c1, c2, c3 = c1 + str(_mod10(c1)), c2 + str(_mod10(c2)), c3 + str(_mod10(c3))
    return f"{c1[:5]}.{c1[5:]} {c2[:5]}.{c2[5:]} {c3[:5]}.{c3[5:]} {barra[4]} {barra[5:19]}"


def barra_da_linha(linha: str) -> str | None:
    """Linha digitável (47 ou 48 dígitos, com ou sem pontuação) → código de barras (44)."""
    d = re.sub(r"\D", "", linha or "")
    if len(d) == 47:
        b = d[0:4] + d[32] + d[33:47] + d[4:9] + d[10:20] + d[21:31]
    elif len(d) == 48:
        b = d[0:11] + d[12:23] + d[24:35] + d[36:47]
    else:
        return None
    return b if barra_valida(b) else None


def dados(barra: str) -> tuple[Decimal | None, date | None]:
    """Valor e vencimento que o próprio código traz (boleto bancário; convênio só o valor)."""
    if barra[0] == "8":
        return (Decimal(int(barra[4:15])) / 100 if barra[2] in "68" else None), None
    fator, valor = int(barra[5:9]), Decimal(int(barra[9:19])) / 100
    if not fator:
        return valor or None, None
    venc = date(1997, 10, 7) + timedelta(days=fator)
    while venc < date(2025, 2, 22):  # o fator voltou a 1000 em 22/02/2025
        venc += timedelta(days=9000)
    return valor or None, venc


def da_imagem(conteudo: bytes, pdf: bool) -> str | None:
    """Lê o código de barras desenhado no PDF (página renderizada) ou na foto."""
    try:
        import io

        import zxingcpp
    except ImportError:
        return None
    imagens = []
    try:
        if pdf:
            import pypdfium2 as pdfium

            doc = pdfium.PdfDocument(conteudo)
            imagens = [doc[i].render(scale=3).to_pil() for i in range(min(len(doc), 3))]
        else:
            from PIL import Image

            imagens = [Image.open(io.BytesIO(conteudo))]
    except Exception:  # noqa: BLE001 - arquivo que não abre como imagem: fica sem código
        return None
    for img in imagens:
        for r in zxingcpp.read_barcodes(img):
            txt = re.sub(r"\D", "", r.text or "")
            if barra_valida(txt):
                return txt
    return None


def do_texto(txt: str) -> str | None:
    for m in re.finditer(r"(?<!\d)(\d[\d.\s-]{45,60}\d)(?!\d)", txt or ""):
        b = barra_da_linha(m.group(1))
        if b:
            return b
    return None
