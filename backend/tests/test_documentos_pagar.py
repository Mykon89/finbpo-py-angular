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


def _boleto_beneficiario_na_linha(nome: str, cnpj: str, venc: str, valor: str) -> bytes:
    """Layout em que o beneficiário e o CNPJ vêm na mesma linha, depois do pagador (a própria empresa)."""
    return _pdf(["Vencimento Agencia/Codigo do Beneficiario", venc, "Valor do Documento", valor,
                 "Pagador EMPRESA PAGADORA LTDA - CNPJ 11.444.777/0001-61",
                 f"Beneficiario {nome} - CNPJ {cnpj} Autenticacao Mecanica"])


def test_boleto_de_outro_fornecedor_nao_cai_na_conta_do_condominio(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    cond = c.titulo("TX COND SALA 104", "590", date(2026, 12, 5))
    imp = c.titulo("ALUGUEL IMPRESSORA", "175", date(2026, 12, 5))
    c.db.commit()
    pdf = _boleto_beneficiario_na_linha("LOCADORA FICTICIA SERV E LOCACAO LTDA", "11.222.333/0001-81", "03/12/2026", "175,00")
    r = client.post(f"/api/entidades/{eid}/titulos/documentos",
                    files=[("arquivos", ("03-12-2026_LOCADORA_AP_175_00.pdf", pdf, "application/pdf"))]).json()
    assert r[0]["situacao"] == "pergunta" and r[0]["nome"].startswith("LOCADORA FICTICIA"), r
    c.db.expire_all()
    assert c.db.get(Titulo, cond.id).valor == Decimal("590") and c.db.get(Titulo, cond.id).anexo_nome is None
    p = c.db.scalar(select(Pendencia).where(Pendencia.tipo == "documento_pagar", Pendencia.status == "aberta"))
    assert p.chave.startswith("cnpj:11222333000181")  # CNPJ do beneficiário, não o do pagador
    resp = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": f"tit:{imp.id}", "sempre": True})
    assert resp.status_code == 200, resp.text
    c.db.expire_all()
    assert c.db.get(Titulo, imp.id).anexo_nome == "03-12-2026_LOCADORA_AP_175_00.pdf"


def test_conta_que_recebeu_documento_errado_na_versao_anterior_volta_sozinha(client, corretora):
    from app.services import documentos_pagar

    eid = corretora["id"]
    c = Cenario(eid)
    cond = c.titulo("TX COND SALA 104", "175", date(2026, 12, 3))
    certo = c.titulo("SALARIO FULANA", "2025.93", date(2026, 12, 5))
    cond.anexo, cond.anexo_nome = b"x", "03-12-2026_LOCADORA_AP_175_00.pdf"
    cond.observacao = "previsto R$ 590.00, ajustado ao pago R$ 175.00"
    certo.anexo, certo.anexo_nome = b"x", "04-12-2026_FULANA_SAL_11-2026_AP_2025_93.pdf"
    certo.observacao = "previsto R$ 1644.12, ajustado ao pago R$ 2025.93"
    c.db.commit()
    assert documentos_pagar.desfazer_anexos_errados(c.db, eid) == 1
    c.db.expire_all()
    t = c.db.get(Titulo, cond.id)
    assert t.valor == Decimal("590.00") and t.anexo_nome is None and "retirado" in t.observacao
    assert c.db.get(Titulo, certo.id).anexo_nome is not None


def test_nome_do_arquivo_com_espacos_e_conta_ja_estragada(client, corretora):
    """'05-12-2026 TX COND SL 104 AP 590,00.pdf' (espaços) vale como o padrão; a 104 que o boleto errado
    deixou em R$ 175 volta para R$ 590 e recebe o boleto certo."""
    eid = corretora["id"]
    c = Cenario(eid)
    s102 = c.titulo("TX COND SALA 102", "590", date(2026, 12, 5))
    s104 = c.titulo("TX COND SALA 104", "175", date(2026, 12, 3))
    s104.anexo, s104.anexo_nome = b"x", "03-12-2026 LOCADORA AP 175,00.pdf"
    s104.observacao = "previsto R$ 590.00, ajustado ao pago R$ 175.00"
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/titulos/documentos",
                    files=[("arquivos", ("05-12-2026 TX COND SL 104 AP 590,00.pdf", _boleto("05/12/2026", "590,00"), "application/pdf"))]).json()
    assert (r[0]["situacao"], r[0]["titulo_id"]) == ("ajustado", s104.id), r
    c.db.expire_all()
    t = c.db.get(Titulo, s104.id)
    assert (t.valor, t.vencimento, t.anexo_nome) == (Decimal("590.00"), date(2026, 12, 5), "05-12-2026 TX COND SL 104 AP 590,00.pdf")
    assert c.db.get(Titulo, s102.id).anexo_nome is None
