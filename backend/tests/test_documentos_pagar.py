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
