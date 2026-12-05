"""Leitores de extrato de seguradora, com arquivos fictícios no mesmo formato dos reais."""

import io
from datetime import datetime
from decimal import Decimal

from openpyxl import Workbook

from app.services.extratos_seguradoras import ler, ler_akad, ler_allianz, ler_sura

PORTO = """<html><body><table>
<tr><td>Anal\xedtico dos Pagamentos de Comiss\xf5es</td></tr>
<tr><td>Ordem de Pagamento:</td><td>123</td><td>Data de Pagamento:</td><td>17/11/2026</td></tr>
<tr><td>Empresa: </td><td>PORTO SEGURO CIA DE SEGUROS GERAIS</td></tr>
<tr><td>Susep Favorecida:</td><td>1730ZJ&nbsp;-&nbsp;CORRETORA</td></tr>
<tr><td>FULANO DE TAL</td><td>Porto</td><td>11</td><td>531</td><td>111222</td><td>9</td><td>3</td><td>0</td>
<td>2026-11-04</td><td>1.000,00</td><td>10,00</td><td>100,00</td><td>45 - COMISSAO FRACIONADA</td></tr>
<tr><td>FULANO DE TAL</td><td>Porto</td><td>11</td><td>531</td><td>111222</td><td>9</td><td>3</td><td>0</td>
<td>2026-11-04</td><td>200,00</td><td>10,00</td><td>20,00</td><td>45 - COMISSAO FRACIONADA</td></tr>
<tr><td>CICLANO SILVA - (017) X</td><td>Porto</td><td>11</td><td>114</td><td>333444</td><td>0</td><td>2</td><td>0</td>
<td>2026-11-05</td><td>-500,00</td><td>10,00</td><td>-50,00</td><td>72 - CANCELAMENTO DA APOLICE</td></tr>
<tr><td>DEBITO PORTOSEG CTO: 1 PARCELA:1/36</td><td></td><td></td><td>-30,00</td><td>99 - DEBITO</td></tr>
<tr><td>Comiss\xe3o Bruta</td><td>INSS</td><td>IRRF</td><td>ISS</td><td>L\xedquido</td><td>D\xe9bito/Cr\xe9dito</td><td>A pagar</td></tr>
<tr><td>70,00</td><td>0,00</td><td>0,00</td><td>2,78</td><td>67,22</td><td>-30,00</td><td>37,22</td></tr>
</table></body></html>"""

CAMPOS_BRADESCO = 95


def _linha_bradesco(fatura, apolice, nome, parcela, valor):
    f = [""] * CAMPOS_BRADESCO
    f[0], f[1], f[15] = "09/11/2026", fatura, "SAÚDE"
    f[16], f[18], f[29], f[30], f[31], f[44] = "150,00", "0,00", "150,00", "-", "-", "-"
    f[48], f[52], f[53] = "0,00", "5,95", "144,05"
    f[67], f[69], f[70], f[71], f[74] = apolice, "00876", nome, parcela, valor
    return ";".join(f)


def test_porto_html_cp1252():
    [e] = ler(PORTO.encode("cp1252"), "PORTO.do")
    assert (e.codigo, e.documento, e.bruto, e.iss, e.liquido, e.debitos) == (
        "PORTO-123", "PORTO GERAIS · 17/11/2026 · ordem 123", Decimal("70.00"), Decimal("2.78"), Decimal("67.22"), Decimal("-30.00")
    )
    assert not e.divergencias
    g = {x.cliente: x for x in e.grupos}
    assert g["FULANO DE TAL"].bruta == Decimal("120.00") and g["FULANO DE TAL"].ramo == "AUTO"  # coberturas somadas
    assert g["CICLANO SILVA"].bruta == Decimal("-50.00") and g["CICLANO SILVA"].ramo == "RE"
    assert g["CICLANO SILVA"].obs == "72-CANCELAMENTO DA APOLICE"
    assert g["DEBITO PORTOSEG CTO: 1 PARCELA:1/36"].debito
    assert g["FULANO DE TAL"].ramo_codigo and g["CICLANO SILVA"].ramo_codigo  # vai para a Central de decisões


def test_porto_azul_sempre_automovel():
    [e] = ler(PORTO.replace("PORTO SEGURO CIA DE SEGUROS GERAIS", "AZUL COMPANHIA DE SEGUROS GERAIS").encode("cp1252"), "AZUL.do")
    assert {g.ramo for g in e.grupos if not g.debito} == {"AUTO"} and e.documento.startswith("AZUL · ")


def test_bradesco_uma_linha_por_beneficiario():
    txt = "Data Pagamento;Fatura;" + ";".join(["x"] * 93) + "\n"
    txt += _linha_bradesco("777", "00099911", "MARIA SOUZA     00", "12", "R$ 100,00") + "\n"
    txt += _linha_bradesco("777", "00099911", "JOAO SOUZA      01", "12", "R$ 50,00") + "\n"
    [e] = ler(txt.encode("utf-8-sig"), "b.txt")
    assert e.codigo == "BRADESCO-777" and e.bruto == Decimal("150.00") and e.iss == Decimal("5.95")
    assert sorted(g.cliente for g in e.grupos) == ["JOAO SOUZA", "MARIA SOUZA"]
    assert all(g.apolice == "99911" and g.ramo == "SAUDE" for g in e.grupos)


def test_odontoprev_uma_linha_por_segurado():
    cab = "NCO_CPF_CGC;" + ";".join(f"C{i}" for i in range(1, 40)) + ";NSE_TOT_COMISSAO"
    def linha(apol, nome, prest, valor):
        f = ["0"] * 41
        f[5], f[7], f[10], f[14], f[17], f[23], f[24], f[25], f[30] = "20261106", apol, prest, valor, nome, "0.00", "0.00", "10.00", "30.00"
        return ";".join(f)
    txt = "\n".join([cab, linha("555", "ANA", "1", "10.00"), linha("555", "BIA", "1", "10.00"), linha("555", "ANA", "2", "10.00")])
    [e] = ler(txt.encode(), "o.txt")
    assert e.codigo == "ODONTOPREV-06112026" and e.bruto == Decimal("30.00")
    assert sorted(g.cliente for g in e.grupos) == ["ANA", "ANA", "BIA"]  # por segurado (e parcela), sem somar o contrato
    assert all(g.ramo == "ODONTO" and g.origem_fixa == "KETTE" and g.bruta == Decimal("10.00") for g in e.grupos)


def test_mag_csv_e_azos_xlsx():
    cab = ["CPF/CNPJ do Produtor", "Código do produtor", "Tipo de cliente", "Nome/Razão social", "x", "Proposta"] + [
        f"c{i}" for i in range(6, 11)] + ["Parcela comissionada"] + [f"d{i}" for i in range(12, 18)] + [
        "Data de efetivação do crédito/débito", "Valor Angariação", "% a", "Valor Comissão", "% c", "Valor estorno"]
    def linha(prop, nome, parc, com):
        f = [""] * len(cab)
        f[3], f[5], f[11], f[18], f[21] = nome, prop, parc, "30/10/2026", com
        return ";".join(f)
    csv = "\n".join([";".join(cab), "\t" + linha("60940", "EMPRESA X", "13", "10,00"), "\t" + linha("60940", "EMPRESA X", "13", "5,50")])
    [e] = ler(csv.encode("utf-8-sig"), "MAG.csv")
    assert e.codigo == "MAG-30102026" and e.bruto == Decimal("15.50") and len(e.grupos) == 1

    wb = Workbook()
    ws = wb.active
    ws.append(["Azos"])
    ws.append(["Nome do Segurado", "CPF do Segurado", "ID", "Nº da Apólice", "Coberturas", "Mês", "Parcela",
               "Pagamento Segurado", "Pagamento Comissão", "Valor da Fatura", "Comissão Bruta"])
    ws.append(["Heitor Teste", "1", "x", "0569 0001", "Vida", "11/2026", 5, "27/10/2026", "03/11/2026", 175.98, 43.83])
    ws.append(["Total Comissão Bruta no Período", None, None, None, None, None, None, None, None, None, 43.83])
    buf = io.BytesIO()
    wb.save(buf)
    [a] = ler(buf.getvalue(), "AZOS.xlsx")
    assert a.codigo == "AZOS-03112026" and a.bruto == Decimal("43.83") and a.grupos[0].apolice == "05690001"
    assert not a.divergencias


def test_pdfs_sura_akad_allianz_texto():
    sura = """Extrato de Comissão
Nº167/2026 R$ 0,00 03/11/2026
Nome do cliente Ramo Apólice
29/10/2026 FULANA DA SILVA 710 - RD 7100024627 0 2/6 R$ 5,28 20,0% R$ 1,06
29/10/2026 FULANA DA SILVA 710 - RD 7100024627 0 2/6 R$ 80,53 20,0% R$ 16,11
Total das comissões R$ 17,17
ISS (-) -R$ 0,50
Saldo anterior R$ 0,00
Valor bruto das comissões R$ 17,17
Valor líquido das comissões R$ 16,67"""
    [s] = ler_sura(sura)
    assert s.codigo == "SURA-167-2026" and str(s.data) == "2026-11-04"  # 1 dia útil depois
    assert (s.bruto, s.iss, s.liquido) == (Decimal("17.17"), Decimal("0.50"), Decimal("16.67"))
    assert s.grupos[0].ramo == "RE" and s.grupos[0].parcela_txt == "2/6" and not s.divergencias

    akad = """Extrato de Pagamento de Comissão
N: C841.837 - Data do Pagamento 04/11/2026
Tipo de Comissão: CB-Comissão de Corretagem
02798 2026 02 0378 001486 000000 02 10 EMPRESA DEPILACAO CB 30/10/2026 146,39 BRL 1,0000 146,39 20,000 29,28
LTDA
Total Bruto em R$: 29,28
I.S.S.: 0,00
Líquido em R$: 29,28"""
    [k] = ler_akad(akad)
    assert k.codigo == "AKAD-04112026" and k.grupos[0].cliente == "EMPRESA DEPILACAO LTDA" and k.grupos[0].apolice == "1486"

    allianz = """Allianz EXTRATO DE COMISSÕES PAGAS POR SUSEP
Total Bruto: 34.43 Total IR:0.00 Total INSS: 0.00 Total ISS: 1.37 Total Descontos: 0.00 Total Líquido: 33.06
Data Pagto. CNPJ Filial Bruto
03/11/2026 61.573.796/0018-04 34.43
30/10/2026 4023893 5177202675312276030 141120308 481954332 2/10 ATUAL PREV CORRETORA DE SEGUROS EIRELI FULANO A 1211 - Automóvel 244.2 10% 0.02 S
31/10/2026 4023893 5177202675140366619 140068195 414163514 4/12 ATUAL PREV CORRETORA DE SEGUROS EIRELI BELTRANO B 2013 - Residencia digital 57.33 30% 34.41 S"""
    [z] = ler_allianz(allianz)
    assert z.codigo == "ALLIANZ-03112026" and z.iss == Decimal("1.37") and not z.divergencias
    assert [(g.ramo, g.parcela_txt) for g in z.grupos] == [("AUTO", "02/10"), ("RE", "04/12")]


def test_importa_com_vinculo_do_historico_e_nao_duplica(client, corretora):
    eid = corretora["id"]
    # histórico na BASE: CLIENTE B (PORTO, SAÚDE, origem ISADORA)
    from tests.test_planilha import _planilha  # planilha mínima com BASE
    client.post(f"/api/entidades/{eid}/importar-planilha", files={"arquivo": ("p.xlsx", _planilha())})
    html = PORTO.replace("FULANO DE TAL", "CLIENTE B")
    arq = [("arquivos", ("PORTO.do", html.encode("cp1252"))), ("arquivos", ("x.txt", b"qualquer coisa"))]
    r = client.post(f"/api/entidades/{eid}/extratos-comissao/importar", files=arq).json()
    assert r[0]["codigo"] == "PORTO-123" and r[0]["gravadas"] == 3
    assert r[0]["sem_vinculo"] == ["CICLANO SILVA (333444)"]
    assert "não reconhecido" in r[1]["erro"]
    linhas = {c["cliente"]: c for c in client.get(f"/api/entidades/{eid}/comissoes?mes=2026-11").json()}
    a = linhas["CLIENTE B"]
    assert (a["origem"], a["produtor"], a["parcela_texto"]) == ("ISADORA", None, "3")
    assert a["observacao"].startswith("VERIFICAR VÍNCULO: nome existe em outro ramo")
    assert Decimal(a["imposto"]) == Decimal("10.44")  # 8,7% de 120,00
    assert linhas["CICLANO SILVA"]["observacao"].startswith("VERIFICAR: SEM VÍNCULO")
    assert Decimal(linhas["CICLANO SILVA"]["imposto"]) == 0
    deb = linhas["DEBITO PORTOSEG CTO: 1 PARCELA:1/36"]
    assert deb["origem"] == "KETTE" and deb["ramo"] == "DEBITO"
    de_novo = client.post(f"/api/entidades/{eid}/extratos-comissao/importar", files=arq[:1]).json()
    assert de_novo[0]["ja_importado"] and de_novo[0]["gravadas"] == 0


def _xlsx(linhas) -> bytes:
    wb = Workbook()
    ws = wb.active
    for l in linhas:
        ws.append(l)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_tokio_xlsx_com_totais():
    arq = _xlsx([
        ["Segurado", "Negocio", "Ramo", "Apolice/Bilhete", "Parcela", "Endosso", "Tipo Pagamento", "Premio(R$)", "Comissão(%)", "Comissão(R$)"],
        ["FULANO", 1, "AUTO", "6583926", "3/12", 0, "COMISSAO ANTECIPADA", 142.72, 22, 91.46],
        ["BELTRANO", 2, "RESIDENCIAL", "3729374", "1/4", 0, "COMISSAO", 140.14, 15, 8.54],
        ["Total do Pagamento", None, "100.00"], ["ISS", None, "-4.11"], ["IRRF", None, "0.00"],
        ["Outros Ajustes sem impostos", None, "0.00"], ["Total Comissão Líquida", None, "95.89"],
    ])
    [e] = ler(arq, "TOKIO_EXTRATO_16-11-2026.xlsx")
    assert (e.codigo, e.bruto, e.iss, e.liquido) == ("TOKIO-16112026", Decimal("100.00"), Decimal("4.11"), Decimal("95.89"))
    assert not e.divergencias
    assert [(g.ramo, g.obs) for g in e.grupos] == [("AUTO", "COMISSAO ANTECIPADA"), ("RE", None)]


def test_amil_txt_cp1252():
    txt = (
        "###Extrato\nOperadora:#AMIL#Filial:#BRASILIA#\nProdutor:#238325 - CORRETORA###CNPJ:#1\n"
        "Per\xedodo:#x#N\xfamero Extrato:#111#Nota Fiscal:#1376\n#Valor Apurado:#28.45##\n#Valor ISS:#1.13Valor CBS:#0\n"
        "#Valor para Emiss\xe3o de NF:#28.45##Valor L\xedquido a Receber:#27.32\n"
        "Forma Pagamento:#Dep\xf3sito#Dt. Pagto Previsto:#06/10/2026#Dt. Pagto Efetivo:#29/10/2026#\n"
        "Pessoa F\xedsica#95070162 ANA SOUZA#97209789#29/07/2026#VEND#2#50#08/2026#56,89#1#0#Dental#1#Agenciamento#Comiss\xe3o#56,89#14,23#ANA SOUZA#\n"
        "Pessoa F\xedsica#95070162 ANA SOUZA#97209789#29/07/2026#VEND#3#25#09/2026#56,89#1#0#Dental#1#Agenciamento#Comiss\xe3o#56,89#14,22#ANA SOUZA#\n"
    )
    [e] = ler(txt.encode("cp1252"), "AMIL.txt")
    assert (e.codigo, e.seguradora, str(e.data), e.iss, e.liquido) == ("AMIL-238325-111", "AMIL 238325", "2026-10-29", Decimal("1.13"), Decimal("27.32"))
    [g] = e.grupos
    assert (g.apolice, g.ramo, g.bruta, g.parcela_txt) == ("97209789", "ODONTO", Decimal("28.45"), "2 e 3")


def test_yelum_zurich_consorcio():
    yelum = ("Demonstrativo de Corretagem\nDOC nr.;Nr. Demonstrativo;Data de Pagto\n410823;344;09/11/2026\n"
             "Total Bruto - R$;Desc. de Adiantamento - R$;Total Liquido - R$;IR - R$;ISS - R$;INSS - R$;Valor Liquido Pago - R$\n"
             "31,82; 0,00;31,82;0,00;1,26;0,00;30,56\n"
             "Marca;Segurado;Apolice;Endosso / Fatura;Parcela;Lancamento;Premio;% Comissao;Valor Comissao\n"
             "YELUM;ELIANE;310920260926429;0;'01/12;PAGAMENTO;159,32;10,00;15,91\n"
             "YELUM;ELIANE;310920260926429;0;'02/12;ANTECIPACAO;159,29;10,00;15,91\n")
    [y] = ler(yelum.encode(), "YELUM.csv")
    assert y.codigo == "YELUM-09112026" and y.iss == Decimal("1.26") and not y.divergencias
    [g] = y.grupos
    assert (g.ramo, g.ramo_padrao, g.parcela_txt, g.obs) == ("?", "AUTO", "1 a 2/12", "COMISSAO ANTECIPADA")

    zur = _xlsx([["Data", "Seguradora", "Ramo", "Cliente", "Comissão bruta", "Imposto", "Líquido"],
                 [datetime(2026, 9, 1), "ZURICH", "Automóvel", "FULANA", 111.06, 11.22, 99.84],
                 [datetime(2026, 9, 24), "ZURICH", "Automóvel", "FULANA", -45.27, 0, -45.27]])
    [z] = ler(zur, "ZURICH.xlsx")
    assert z.codigo == "ZURICH-24092026" and z.bruto == Decimal("54.57") and all(g.sem_imposto for g in z.grupos)

    cons = """Extrato da Ordem de Pagamento
Valores da OP
101119146 19/10/2026 R$ 562,50 R$ 0,00 R$ 0,00 R$ 0,00 R$ 0,00 R$ 562,50
JEANNE SILVA Imovel 24/08/2026 24/08/2026 R$ 300.000,00 2,500% R$ 562,50 2/12 COMISSAO
NOGUEIRA Nº contrato SOBRE VENDA
1000037622|I0573 DE CONSORCIO
|707"""
    from app.services.extratos_seguradoras import ler_porto_consorcio

    [c] = ler_porto_consorcio(cons)
    [g] = c.grupos
    assert c.codigo == "PORTO-101119146" and g.apolice == "I0573/707" and g.ramo == "CONSORCIO"
    assert g.cliente == "I0573/707 - 2ª - JEANNE SILVA NOGUEIRA" and g.parcela_txt == "2/12"


def test_metlife_texto_do_pypdf():
    from app.services.extratos_seguradoras import ler_metlife

    txt = """Demonstrativo de Comissões
Data Pagamento: 30/09/2026
METROPOLITAN LIFE
790 Vida Segura 91 VIDA INDIVIDUAL
91.424312
KELLY ROCHA 22 23 (C) Corretagem 07/2026 4,00 421,29 421,29 16,86
91.424312
KELLY ROCHA 23 24 (C) Corretagem 08/2026 4,00 421,29 421,29 16,86
Sub-Total (Produção) : 33,72
0,00ISS
33,72TOTAL"""
    [m] = ler_metlife(txt)
    [g] = m.grupos
    assert m.codigo == "METLIFE-30092026" and m.liquido == Decimal("33.72") and not m.divergencias
    assert (g.apolice, g.ramo, g.bruta, g.parcela_txt) == ("91.424312", "VIDA", Decimal("33.72"), "23 e 24")


def test_odontoprev_mes_fechado_vira_um_extrato_por_pagamento_e_refaz_o_errado(client, corretora):
    from app.db import get_db
    from app.main import app
    from app.models import Comissao, ExtratoComissao
    from app.services import comissoes as svc

    cab = "NCO_CPF_CGC;" + ";".join(f"C{i}" for i in range(1, 40)) + ";NSE_TOT_COMISSAO"

    def linha(dt, apol, fat, nome, com, liq):
        f = ["0"] * 41
        f[5], f[7], f[10], f[11], f[14], f[17], f[23], f[24], f[25], f[30] = dt, apol, "1", fat, com, nome, "0.00", "0.00", liq, "999"
        return ";".join(f)

    txt = "\n".join([cab, linha("20261105", "999936", "A1", "ANA", "46.04", "46.04"),
                     linha("20261126", "762330", "B2", "BIA", "0.72", "3.65"), linha("20261126", "762330", "B2", "CAIO", "2.93", "3.65")])
    es = ler(txt.encode(), "ODONTOPREV_EXTRATO_NOVEMBRO.txt")
    assert [(e.codigo, e.liquido) for e in es] == [("ODONTOPREV-05112026", Decimal("46.04")), ("ODONTOPREV-26112026", Decimal("3.65"))]

    eid = corretora["id"]
    db = next(app.dependency_overrides[get_db]())
    errado = ExtratoComissao(entidade_id=eid, codigo="ODONTOPREV-26112026", seguradora="ODONTOPREV", data=es[1].data,
                             bruto=Decimal("49.69"), iss=Decimal("0"), liquido=Decimal("49.69"), arquivo="ODONTOPREV_EXTRATO_NOVEMBRO.txt")
    db.add(errado)
    db.flush()
    db.add(Comissao(entidade_id=eid, extrato_id=errado.id, data=es[1].data, apolice="762330", seguradora="ODONTOPREV",
                    cliente="BIA", bruta=Decimal("0.72"), liquida=Decimal("0.72"), hash="x1", origem="KETTE", parceiro="TRUST"))
    db.add(Comissao(entidade_id=eid, extrato_id=errado.id, data=es[1].data, apolice="999936", seguradora="ODONTOPREV",
                    cliente="ANA", bruta=Decimal("46.04"), liquida=Decimal("46.04"), hash="x2"))
    db.commit()
    rs = svc.gravar(db, eid, es, "ODONTOPREV_EXTRATO_NOVEMBRO.txt")
    db.commit()
    db.refresh(errado)
    linhas = db.query(Comissao).filter(Comissao.extrato_id == errado.id).all()
    assert errado.liquido == Decimal("3.65") and sum(c.bruta for c in linhas) == Decimal("3.65")
    assert any("refeito" in a for r in rs for a in r.avisos)
    assert len(linhas) == 2 and next(c for c in linhas if c.cliente == "BIA").parceiro == "TRUST"  # vínculo mantido


def test_odontoprev_ja_importado_por_contrato_vira_por_segurado(client, corretora):
    from app.db import get_db
    from app.main import app
    from app.models import Comissao, ExtratoComissao
    from app.services import comissoes as svc

    cab = "NCO_CPF_CGC;" + ";".join(f"C{i}" for i in range(1, 40)) + ";NSE_TOT_COMISSAO"

    def linha(nome):
        f = ["0"] * 41
        f[5], f[7], f[10], f[11], f[14], f[17], f[23], f[24], f[25], f[30] = "20261105", "999936", "1", "A", "46.04", nome, "0", "0", "92.08", "92.08"
        return ";".join(f)

    es = ler("\n".join([cab, linha("ANA"), linha("JOAO")]).encode(), "o.txt")
    eid = corretora["id"]
    db = next(app.dependency_overrides[get_db]())
    ext = ExtratoComissao(entidade_id=eid, codigo="ODONTOPREV-05112026", seguradora="ODONTOPREV", data=es[0].data,
                          bruto=Decimal("92.08"), iss=Decimal("0"), liquido=Decimal("92.08"), arquivo="o.txt",
                          recebido_valor=Decimal("92.08"))
    db.add(ext)
    db.flush()
    db.add(Comissao(entidade_id=eid, extrato_id=ext.id, data=es[0].data, apolice="999936", seguradora="ODONTOPREV",
                    cliente="ANA", bruta=Decimal("92.08"), liquida=Decimal("92.08"), hash="c1"))  # leitura antiga: contrato somado
    db.commit()
    svc.gravar(db, eid, es, "o.txt")
    db.commit()
    db.refresh(ext)
    assert sorted(c.cliente for c in db.query(Comissao).filter(Comissao.extrato_id == ext.id)) == ["ANA", "JOAO"]
    assert ext.recebido_valor == Decimal("92.08")  # já recebido: o total não mudou, o crédito no banco continua


def test_formatos_e_dica_do_nome(client, corretora):
    from app.services import extratos_seguradoras as es

    assert es.formato_do_nome("PORTO_CONSORCIO_EXTRATO_19-10-2026.pdf")["seguradora"] == "Porto Consórcio"
    assert es.formato_do_nome("SULAMERICA_EXTRATO_01-11_A_09-11.txt")["seguradora"] == "SulAmérica"
    assert "não o .XLS" in es.dica_formato("ODONTOPREV_EXTRATO_NOVEMBRO.xls")
    assert "Formatos aceitos" in es.dica_formato("qualquer.pdf")
    r = client.get(f"/api/entidades/{corretora['id']}/extratos-comissao/formatos").json()
    assert any(f["seguradora"] == "Odontoprev" and f["arquivos"] == ["TXT"] for f in r)
    up = client.post(f"/api/entidades/{corretora['id']}/extratos-comissao/importar",
                     files=[("arquivos", ("ODONTOPREV_EXTRATO_NOVEMBRO.xls", b"\xd0\xcf\x11\xe0lixo", "application/octet-stream"))]).json()
    assert "não o .XLS" in up[0]["erro"]


def test_verificar_descarta_arquivo_com_mensagem_antiga(client, corretora):
    from app.db import get_db
    from app.main import app
    from app.models import Pendencia

    db = next(app.dependency_overrides[get_db]())
    db.add(Pendencia(entidade_id=corretora["id"], tipo="arquivo", chave=".xls:odontoprev", titulo="Arquivo não reconhecido: X.xls",
                     descricao="X.xls: formato não reconhecido (aceitos hoje: Porto, Bradesco)", contexto={}, opcoes=[]))
    db.commit()
    r = client.post(f"/api/entidades/{corretora['id']}/pendencias/verificar").json()
    assert r["arquivos_antigos"] == 1 and r["abertas_antes"] - r["abertas_depois"] >= 1


def test_youse_csv():
    from datetime import date
    from decimal import Decimal

    from app.services import extratos_seguradoras as es

    cab = ("Numero da apólice,Nome da Corretora,Nome do segurado,Numero da parcela,Data de pagamento da parcela,Operação,"
           "Premio Liquido mensal,Valor da comissão,Aliquota ISS,CNPJ do Tomador\n")
    linhas = [f"5000000000001,CORRETORA X,FULANO DE TAL,{p:04d},21/10/2026,Crédito,100.00,20.00,4.11,00.000.000/0001-00"
              for p in range(1, 25)]
    linhas += ["5000000000002,CORRETORA X,BELTRANA SOUZA,0001,21/10/2026,Débito,50.00,-10.00,4.11,00.000.000/0001-00"]
    (e,) = es.ler((cab + "\n".join(linhas) + "\n").encode(), "YOUSE_EXTRATO_18-11-2026_1.csv")
    assert e.codigo == "YOUSE-18112026-000001" and e.data == date(2026, 11, 18) and e.seguradora == "YOUSE"
    assert e.bruto == Decimal("470.00") and e.iss == Decimal("19.32") and e.liquido == Decimal("450.68")
    g = {x.cliente: x for x in e.grupos}
    assert g["FULANO DE TAL"].parcela_txt == "1 a 24" and g["BELTRANA SOUZA"].bruta == Decimal("-10.00")
    assert es.formato_do_nome("YOUSE_EXTRATO_18-11-2026_2.csv")["seguradora"] == "Youse"


def test_unity_csv():
    from decimal import Decimal

    from app.services import extratos_seguradoras as es

    cab = ("Vendedor;Supervisor;CPF/CNPJ;Cid. Atual;Nome p/ Depósito;Banco;Ag.;Conta;Código da Empresa;Nome da Empresa;"
           "Cod. Alternat.;Beneficiário;Mês;A;Parc.;Dt. Incl.;Dt. Canc.;Dt. Venc.;Dt. Pagto;Bol;Tipo;Vlr. Bol;Valor;Val. Pg;Devedor;Comissão\r\n")
    l1 = ("(1) CORRETORA X;(1) CORRETORA X;00.000.000/0001-00;;;001 Banco;1;2;211;FULANO DE TAL 12345678901; FULANO;"
          "000001-1 FULANO DE TAL;2026/10-1;;28 / P;15/07/2024;;15/10/2026;09/10/2026;1;Prov.;471,4;11,79;0;11,79;Comissão(%): 2,50\r\n")
    l2 = l1.replace("000001-1 FULANO DE TAL", "000002-2 CICLANA DE TAL").replace("Prov.", "Est.")
    (e,) = es.ler((cab + l1 + l2).encode(), "UNITY_EXTRATO_19-11-2026.csv")
    assert e.codigo == "UNITY-19112026" and e.seguradora == "UNITY" and e.bruto == Decimal("0.00") and e.linhas == 2
    g = {x.cliente: x for x in e.grupos}
    assert g["FULANO DE TAL"].bruta == Decimal("11.79") and g["FULANO DE TAL"].parcela_txt == "28"
    assert g["CICLANA DE TAL"].bruta == Decimal("-11.79") and g["FULANO DE TAL"].apolice == "000001-1"
    assert g["FULANO DE TAL"].obs is None
    assert "envie o arquivo .CSV" in es.dica_formato("UNITY_EXTRATO_19-11-2026.pdf")


def test_cnu_xlsx_e_gravacao(client, corretora):
    import io
    from decimal import Decimal

    import openpyxl

    from app.services import extratos_seguradoras as es

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Contrato", "Rubrica", "Competência", "Tipo de comissão", "Quantidade de Comissoes", "Valor"])
    ws.append(["EMPRESA X", "Mensalidade Titular Fx Etaria", "06/10/2026", "VITALICIO", 1, 17.48])
    ws.append(["EMPRESA X", "Mensalidade Dependente Fx Etaria", "06/10/2026", "VITALICIO", 1, 11.43])
    ws.append(["FULANO DE TAL", "Mensalidade Titular Fx Etaria", "04/09/2026", "VITALICIO", 2, 130.66])
    buf = io.BytesIO()
    wb.save(buf)
    (e,) = es.ler(buf.getvalue(), "CNU_EXTRATO_27-11-2026.xlsx")
    assert e.codigo == "CNU-27112026" and e.bruto == Decimal("159.57") and len(e.grupos) == 2
    g = {x.cliente: x for x in e.grupos}
    assert g["EMPRESA X"].bruta == Decimal("28.91") and "titular + dependente(s)" in g["EMPRESA X"].obs
    r = client.post(f"/api/entidades/{corretora['id']}/extratos-comissao/importar",
                    files=[("arquivos", ("CNU_EXTRATO_27-11-2026.xlsx", buf.getvalue(), "application/octet-stream"))]).json()
    assert r[0].get("gravadas") == 2, r


def test_unity_reimportacao_corrige_apolice(client, corretora):
    from sqlalchemy import select

    from app.db import get_db
    from app.main import app
    from app.models import Comissao

    cab = ("Vendedor;Supervisor;CPF/CNPJ;Cid. Atual;Nome p/ Depósito;Banco;Ag.;Conta;Código da Empresa;Nome da Empresa;"
           "Cod. Alternat.;Beneficiário;Mês;A;Parc.;Dt. Incl.;Dt. Canc.;Dt. Venc.;Dt. Pagto;Bol;Tipo;Vlr. Bol;Valor;Val. Pg;Devedor;Comissão\n")
    l1 = ("(1) X;(1) X;0;;;0;1;2;211;EMPRESA;EMP;000001-1 FULANO DE TAL;2026/10-1;;28 / P;;;;09/10/2026;1;Prov.;1;11,79;0;11,79;c\n")
    url = f"/api/entidades/{corretora['id']}/extratos-comissao/importar"
    arq = lambda: [("arquivos", ("UNITY_EXTRATO_19-11-2026.csv", (cab + l1).encode(), "text/csv"))]
    assert client.post(url, files=arq()).json()[0]["gravadas"] == 1
    db = next(app.dependency_overrides[get_db]())
    c = db.scalar(select(Comissao).where(Comissao.cliente == "FULANO DE TAL"))
    c.apolice, c.produtor = "211", "FABIANA"  # como a leitura anterior gravou, já com vínculo
    db.commit()
    r = client.post(url, files=arq()).json()[0]
    assert r["gravadas"] == 1 and any("refeito" in a for a in r["avisos"])
    db.expire_all()
    c = db.scalar(select(Comissao).where(Comissao.cliente == "FULANO DE TAL"))
    assert c.apolice == "000001-1" and c.produtor == "FABIANA"


TOKIO_PDF_TXT = """Extrato do Corretor
Extrato nº 778
Data de Crédito: 30/11/2026 Total da Comissão Bruta: R$ 172,83
Tipo de Crédito: DOC I.S.S: -R$ 6,98
Banco: 000756 I.R: R$ 0,00
Agência: 1 I.N.S.S: R$ 0,00
Conta Corrente: 2 Outros Ajustes sem Impostos: R$ 0,00
Total Comissão Líquida R$ 165,85
Segurado Negócio Ramo Apolice / Bilhete Endosso Tipo Parc Prêmio(R$) Comissão (%) Comissão (R$)
FULANO DE TAL 115980564 RESIDENCIAL 3706436 0 COMISSAO 35/36 R$ 53,61 35,00% R$ 18,77
BELTRANO SOUZA 182229066 AUTO 6593812 0 COMISSAO ANTECIPADA 1/12 R$ 154,06 20,00% R$ 144,32
BELTRANO SOUZA 182229066 AUTO 6593812 0 GANHO EXTRA 1/12 R$ 0,00 0,00% R$ 9,74
"""


def test_tokio_ganho_extra_e_reimportacao_refaz(client, corretora):
    from decimal import Decimal

    from sqlalchemy import select

    from app.db import get_db
    from app.main import app
    from app.models import Comissao, Pendencia
    from app.services import comissoes, extratos_seguradoras as es

    (e,) = es.ler_tokio(TOKIO_PDF_TXT, "TOKIO_EXTRATO_30-11-2026.pdf")
    assert not e.divergencias and e.bruto == Decimal("172.83")
    assert {g.cliente: g.bruta for g in e.grupos}["BELTRANO SOUZA"] == Decimal("154.06")
    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    # como a leitura antiga gravou: sem o GANHO EXTRA (e com pergunta de diferença aberta)
    (velho,) = es.ler_tokio(TOKIO_PDF_TXT.replace("GANHO EXTRA", "123 456"), "TOKIO_EXTRATO_30-11-2026.pdf")
    assert velho.divergencias
    comissoes.gravar(db, eid, [velho], "TOKIO_EXTRATO_30-11-2026.pdf")
    assert db.scalar(select(Pendencia).where(Pendencia.tipo == "divergencia", Pendencia.status == "aberta"))
    r = comissoes.gravar(db, eid, [e], "TOKIO_EXTRATO_30-11-2026.pdf")[0]
    assert any("refeito" in a for a in r.avisos)
    soma = sum(c.bruta for c in db.scalars(select(Comissao).where(Comissao.entidade_id == eid, Comissao.seguradora == "TOKIO")))
    assert soma == Decimal("172.83")
    assert not db.scalar(select(Pendencia).where(Pendencia.tipo == "divergencia", Pendencia.status == "aberta"))


def test_mapfre_debitos_dentro_da_bruta_e_iss_descontado():
    from app.services.extratos_seguradoras import ler_mapfre

    t = """Nº Extrato 12345678 Data Crédito 24/11/2026 Total da Comissão Bruta R$ 150,00 Débitos R$ -50,00
    ISS Retido R$ -5,00 IRRF Retido R$ 0,00 INSS Retido R$ 0,00 Total da Comissão Líquida R$ 150,00
    31 231 110000000131 1 FULANO DE TESTE 2 03/11/26 R$ 500,00 20,00% R$ 100,00
    31 231 110000000131 2 FULANO DE TESTE 1 29/10/26 R$ -500,00 10,00% R$ -50,00
    78 516 110000000278 0 BELTRANO TESTE 1 23/11/26 R$ 100,00 100,00% R$ 100,00"""
    e = ler_mapfre(t)[0]
    assert e.divergencias == [] and e.liquido == Decimal("145.00")  # banco recebe bruta - ISS
    assert not any("DÉBITOS" in a for a in e.avisos)


def test_leitor_corrigido_reler_sozinho_e_reimportar_atualiza_liquido(client, corretora, monkeypatch):
    from decimal import Decimal

    from sqlalchemy import select

    from app.db import get_db
    from app.main import app
    from app.models import Comissao, ExtratoComissao, Pendencia
    from app.services import comissoes, extratos_seguradoras as es
    from app.services.revalidar import revalidar

    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    (e,) = es.ler_tokio(TOKIO_PDF_TXT, "TOKIO_EXTRATO_30-11-2026.pdf")
    (velho,) = es.ler_tokio(TOKIO_PDF_TXT.replace("GANHO EXTRA", "123 456"), "TOKIO_EXTRATO_30-11-2026.pdf")
    # importado com o leitor antigo (com diferença), guardando o arquivo
    comissoes.gravar(db, eid, [velho], "TOKIO_EXTRATO_30-11-2026.pdf", TOKIO_PDF_TXT)
    ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.codigo == e.codigo))
    assert ext.conteudo and b"BELTRANO" not in ext.conteudo and len(ext.conteudo) < len(TOKIO_PDF_TXT)  # leve e cifrado
    md = client.get(f"/api/entidades/{eid}/extratos-comissao/md", params={"codigo": e.codigo})
    assert md.status_code == 200 and md.text.startswith("# TOKIO_EXTRATO_30-11-2026.pdf") and "BELTRANO SOUZA" in md.text
    # leitor corrigido: o "Verificar agora" relê o texto guardado, sem o usuário reimportar
    monkeypatch.setattr(es, "ler_texto", lambda texto, nome: [e] if "BELTRANO" in texto else [])
    revalidar(db, eid)
    soma = sum(c.bruta for c in db.scalars(select(Comissao).where(Comissao.extrato_id == ext.id)))
    assert soma == Decimal("172.83")
    assert not db.scalar(select(Pendencia).where(Pendencia.tipo == "divergencia", Pendencia.status == "aberta"))
    # reimportar com o leitor corrigido também atualiza o líquido do extrato (ex.: Mapfre - ISS)
    e.liquido = Decimal("160.00")
    r = comissoes.gravar(db, eid, [e], "TOKIO_EXTRATO_30-11-2026.pdf")[0]
    db.refresh(ext)
    assert ext.liquido == Decimal("160.00") and any("atualizado" in a for a in r.avisos)


def test_azos_um_extrato_por_pagamento_e_reimportacao_separa(client, corretora):
    import io
    from decimal import Decimal

    from openpyxl import Workbook
    from sqlalchemy import select

    from app.db import get_db
    from app.main import app
    from app.models import Comissao, ExtratoComissao
    from app.services import comissoes
    from app.services.extratos_seguradoras import Extrato, ler

    wb = Workbook()
    ws = wb.active
    ws.append(["Azos"])
    ws.append(["Nome do Segurado", "CPF do Segurado", "ID", "Nº da Apólice", "Coberturas", "Mês", "Parcela",
               "Pagamento Segurado", "Pagamento Comissão", "Valor da Fatura", "Comissão Bruta"])
    ws.append(["Fulano Teste", "1", "x", "0569 0001", "Vida", "11/2026", 5, "27/10/2026", "03/11/2026", 175.98, 43.83])
    ws.append(["Beltrano Teste", "2", "y", "0569 0002", "Vida", "11/2026", 7, "20/11/2026", "27/11/2026", 1255.68, 312.73])
    ws.append(["Total Comissão Bruta no Período", None, None, None, None, None, None, None, None, None, 356.56])
    buf = io.BytesIO()
    wb.save(buf)
    novos = ler(buf.getvalue(), "AZOS_EXTRATO_NOVEMBRO.xlsx")
    assert [(x.codigo, x.bruto) for x in novos] == [("AZOS-03112026", Decimal("43.83")), ("AZOS-27112026", Decimal("312.73"))]
    assert not any(x.divergencias for x in novos)
    # leitura antiga: tudo num extrato só com a última data
    velho = Extrato("AZOS-27112026", "AZOS", novos[1].data, "EXTRATO AZOS", Decimal("356.56"), Decimal("0"), Decimal("356.56"),
                    grupos=[g for x in novos for g in x.grupos], linhas=2)
    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    comissoes.gravar(db, eid, [velho], "AZOS_EXTRATO_NOVEMBRO.xlsx")
    comissoes.gravar(db, eid, novos, "AZOS_EXTRATO_NOVEMBRO.xlsx")
    exts = {x.codigo: x.bruto for x in db.scalars(select(ExtratoComissao).where(ExtratoComissao.seguradora == "AZOS"))}
    assert exts == {"AZOS-03112026": Decimal("43.83"), "AZOS-27112026": Decimal("312.73")}
    linhas = db.scalars(select(Comissao).where(Comissao.seguradora == "AZOS")).all()
    assert sorted(c.bruta for c in linhas) == [Decimal("43.83"), Decimal("312.73")]
