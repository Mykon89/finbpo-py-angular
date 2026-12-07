"""Código de barras do boleto: conversão, conferência e leitura da imagem (dados fictícios)."""

from datetime import date
from decimal import Decimal

from app.services import boleto

BARRA = "19793165600000219980000014467637034352175398"  # boleto bancário fictício: R$ 219,98, venc. 10/12/2026


def test_barra_e_linha_ida_e_volta():
    assert boleto.barra_valida(BARRA)
    linha = boleto.linha_digitavel(BARRA)
    assert len("".join(c for c in linha if c.isdigit())) == 47
    assert boleto.barra_da_linha(linha) == BARRA
    assert boleto.do_texto(f"Recibo do pagador\n{linha}\nLocal de pagamento") == BARRA
    assert boleto.dados(BARRA) == (Decimal("219.98"), date(2026, 12, 10))


def test_dv_errado_nao_vale():
    errada = BARRA[:4] + str((int(BARRA[4]) + 1) % 10) + BARRA[5:]
    assert not boleto.barra_valida(errada)
    assert boleto.do_texto("1234 5678 9012 3456 7890 1234 5678 9012 3456 7890 1234 567") is None


def test_convenio_48_digitos():
    resto = "816" + "00000012345" + "1234" + "1234567890123456789012345"  # 3 + 11 + 4 + 25 = 43 (sem o DV)
    barra = resto[:3] + str(boleto._mod10(resto)) + resto[3:]
    assert boleto.barra_valida(barra)
    linha = boleto.linha_digitavel(barra)
    assert len("".join(c for c in linha if c.isdigit())) == 48
    assert boleto.barra_da_linha(linha) == barra
    assert boleto.dados(barra) == (Decimal("123.45"), None)


def test_le_da_imagem_do_pdf():
    import io

    import zxingcpp
    from fpdf import FPDF
    from PIL import Image

    img = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(BARRA, zxingcpp.BarcodeFormat.ITF), scale=3)
    png = io.BytesIO()
    Image.fromarray(img).save(png, format="PNG")
    pdf = FPDF()
    pdf.add_page()
    pdf.image(io.BytesIO(png.getvalue()), x=10, y=200, w=180, h=20)
    assert boleto.da_imagem(bytes(pdf.output()), pdf=True) == BARRA
