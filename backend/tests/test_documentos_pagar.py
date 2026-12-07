"""Boleto e recibo de salário antes do pagamento: acertam a previsão, ficam anexados e o pagamento concilia exato."""

from datetime import date
from decimal import Decimal

from fpdf import FPDF
from sqlalchemy import select

from app.models import Pendencia, StatusTitulo, Titulo
from tests.test_conciliacao_pagar import Cenario


def _pdf(linhas: list[str]) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=10)
    for l in linhas:
        pdf.cell(0, 6, l, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


RECIBO = _pdf(["EMPRESA FICTICIA LTDA.", "Mensalista Novembro de 2026", "Codigo Nome do Funcionario CBO Departamento Filial",
               "3 Fulana Teste Souza 351715 1 1", "8781 SALARIO EMPREGADO 30,00 1.800,00",
               "Total de Vencimentos Total de Descontos", "2.832,69", "Valor Liquido 2.025,93"])
def _boleto(venc: str, valor: str) -> bytes:
    return _pdf(["Local de Pagamento Data de Vencimento", "ATE O VENCIMENTO EM QUALQUER BANCO", venc,
                 "Uso do Banco Especie Quantidade Valor (=) Valor do Documento", "Carteira", "1 R$", valor,
                 "Sacador/Avalista: Sistema Ficticio CNPJ/CPF: 11.222.333/0001-81"])


BOLETO = _boleto("10/12/2026", "219,98")


def test_recibo_de_salario_acerta_a_previsao_e_o_pix_concilia(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    sal = c.titulo("SALARIO FULANA 11/2026", "1644.12", date(2026, 12, 6), cat=c.cat("Salários"))
    outro = c.titulo("SALARIO CICLANA 11/2026", "1644.12", date(2026, 12, 6), cat=c.cat("Salários"))
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/titulos/documentos",
                    files=[("arquivos", ("04-12-2026_FULANA_SAL_11-2026_AP_2025_93.pdf", RECIBO, "application/pdf"))])
    assert r.status_code == 200, r.text
    [res] = r.json()
    assert (res["situacao"], res["titulo_id"], res["tipo"]) == ("ajustado", sal.id, "salario"), res
    c.db.expire_all()
    assert c.db.get(Titulo, sal.id).valor == Decimal("2025.93") and c.db.get(Titulo, outro.id).valor == Decimal("1644.12")
    pdf = client.get(f"/api/entidades/{eid}/titulos/{sal.id}/anexo")
    assert pdf.status_code == 200 and pdf.content == RECIBO
    c.debito("2025.93", date(2026, 12, 4), "Pix enviado Fulana Teste", nome="Fulana Teste Souza")
    c.rodar()
    c.db.expire_all()
    assert c.db.get(Titulo, sal.id).status == StatusTitulo.PAGO


def test_boleto_sem_previsao_pergunta_cria_e_aprende(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    c.titulo("ALUGUEL 12/2026", "3000", date(2026, 12, 10))
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/titulos/documentos",
                    files=[("arquivos", ("boleto sistema.pdf", BOLETO, "application/pdf"))]).json()
    assert r[0]["situacao"] == "pergunta" and Decimal(str(r[0]["valor"])) == Decimal("219.98") and r[0]["vencimento"] == "2026-12-10"
    p = c.db.scalar(select(Pendencia).where(Pendencia.tipo == "documento_pagar", Pendencia.status == "aberta"))
    from app.models import Categoria

    cat = c.db.scalar(select(Categoria).where(Categoria.entidade_id == eid).limit(1))
    resp = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder",
                       json={"opcao": "criar", "valores": {"categoria_id": cat.id, "descricao": "SISTEMA FICTICIO"}, "sempre": True})
    assert resp.status_code == 200, resp.text
    c.db.expire_all()
    t = c.db.scalar(select(Titulo).where(Titulo.descricao == "SISTEMA FICTICIO 12/2026"))
    assert t.valor == Decimal("219.98") and t.vencimento == date(2026, 12, 10) and t.anexo_nome == "boleto sistema.pdf"
    assert "anexo" not in c.db.get(Pendencia, p.id).contexto
    # mês seguinte: cria sozinho
    jan = _boleto("10/01/2027", "230,00")
    r = client.post(f"/api/entidades/{eid}/titulos/documentos", files=[("arquivos", ("boleto jan.pdf", jan, "application/pdf"))]).json()
    assert r[0]["situacao"] == "criado", r


def test_nome_do_arquivo_basta_quando_o_pdf_nao_tem_texto(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    seg = c.titulo("FORNECEDORX 12/2026", "200", date(2026, 12, 8))
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/titulos/documentos",
                    files=[("arquivos", ("10-12-2026_FORNECEDORX_AP_219_98.pdf", b"%PDF-1.4 imagem", "application/pdf"))]).json()
    assert r[0]["situacao"] == "ajustado", r
    c.db.expire_all()
    t = c.db.get(Titulo, seg.id)
    assert (t.valor, t.vencimento) == (Decimal("219.98"), date(2026, 12, 10))


def _boleto_so_imagem() -> bytes:
    """Boleto cujo único dado é o desenho do código de barras (como o da Segfy): R$ 219,98, venc. 10/12/2026."""
    import io

    import zxingcpp
    from PIL import Image

    from tests.test_boleto import BARRA

    png = io.BytesIO()
    Image.fromarray(zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(BARRA, zxingcpp.BarcodeFormat.ITF), scale=3)).save(png, "PNG")
    pdf = FPDF()
    pdf.add_page()
    pdf.image(io.BytesIO(png.getvalue()), x=10, y=200, w=180, h=20)
    return bytes(pdf.output())


def test_codigo_de_barras_da_imagem_acerta_a_previsao_e_fica_para_copiar(client, corretora):
    from app.services import boleto, documentos_pagar
    from tests.test_boleto import BARRA

    eid = corretora["id"]
    c = Cenario(eid)
    t = c.titulo("FORNECEDORY 12/2026", "200", date(2026, 12, 8))
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/titulos/documentos",
                    files=[("arquivos", ("10-12-2026_FORNECEDORY_AP_219_98.pdf", _boleto_so_imagem(), "application/pdf"))]).json()
    assert r[0]["situacao"] == "ajustado", r
    lido = client.get(f"/api/entidades/{eid}/titulos/{t.id}").json()
    assert lido["linha_digitavel"] == boleto.linha_digitavel(BARRA) and Decimal(str(lido["valor"])) == Decimal("219.98")
    # anexado por versão antiga (sem código guardado): a revalidação completa sozinha
    c.db.expire_all()
    tit = c.db.get(Titulo, t.id)
    tit.linha_digitavel = None
    c.db.commit()
    assert documentos_pagar.completar_codigos(c.db, eid) == 1
    assert c.db.get(Titulo, t.id).linha_digitavel == boleto.linha_digitavel(BARRA)


def test_dois_boletos_do_mesmo_condominio_vao_cada_um_para_sua_sala(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    s102 = c.titulo("TX COND SALA 102", "590", date(2026, 12, 5))
    s104 = c.titulo("TX COND SALA 104", "590", date(2026, 12, 5))
    c.db.commit()
    arqs = [("arquivos", (f"05-12-2026_TX_COND_SL_{n}_AP_590_00.pdf", _boleto("05/12/2026", "590,00") + n.encode(), "application/pdf"))
            for n in ("102", "104")]
    r = client.post(f"/api/entidades/{eid}/titulos/documentos", files=arqs).json()
    assert [(x["situacao"], x["titulo_id"]) for x in r] == [("ajustado", s102.id), ("ajustado", s104.id)], r
    c.db.expire_all()
    assert c.db.get(Titulo, s102.id).anexo_nome.endswith("102_AP_590_00.pdf")
    assert c.db.get(Titulo, s104.id).anexo_nome.endswith("104_AP_590_00.pdf")


def test_dois_boletos_iguais_sem_previsao_viram_duas_perguntas(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    c.titulo("CONDOMINIO GERAL", "590", date(2026, 12, 5))
    c.titulo("CONDOMINIO OUTRO", "590", date(2026, 12, 5))
    c.db.commit()
    arqs = [("arquivos", (f"05-12-2026_TX_COND_SL_{n}_AP_590_00.pdf", _boleto("05/12/2026", "590,00"), "application/pdf"))
            for n in ("102", "104")]
    r = client.post(f"/api/entidades/{eid}/titulos/documentos", files=arqs).json()
    assert [x["situacao"] for x in r] == ["pergunta", "pergunta"], r
    ps = c.db.scalars(select(Pendencia).where(Pendencia.tipo == "documento_pagar", Pendencia.status == "aberta")).all()
    assert sorted(p.contexto["arquivo"] for p in ps) == ["05-12-2026_TX_COND_SL_102_AP_590_00.pdf", "05-12-2026_TX_COND_SL_104_AP_590_00.pdf"]
