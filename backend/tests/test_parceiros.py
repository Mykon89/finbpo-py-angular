"""Comissões dos parceiros: regra (% direto da bruta, TRUST SCC/CCC), só comissões recentes geram repasse,
reimportação, pagamento, busca no histórico e importação da planilha PARCEIROS (dados fictícios)."""

import io
from datetime import date, datetime, timedelta
from decimal import Decimal

import openpyxl
from sqlalchemy import select

from app.models import Comissao, RepasseParceiro
from tests.test_lgpd_decisoes import _db


RECENTE = date.today()


def _com(db, eid, cliente, bruta, parceiro, data=RECENTE, h=None):
    c = Comissao(entidade_id=eid, data=data, seguradora="PORTO", ramo="AUTO", cliente=cliente, bruta=Decimal(bruta),
                 imposto=Decimal("0"), liquida=Decimal(bruta), origem="KETTE", parceiro=parceiro, hash=h or f"h-{cliente}-{bruta}")
    db.add(c)
    return c


def _parceiro(client, eid, **kw):
    r = client.post(f"/api/entidades/{eid}/parceiros", json=kw)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_regras_e_sincronizacao(client, corretora):
    eid = corretora["id"]
    db = _db()
    _com(db, eid, "CLIENTE ALFA", "100.00", "BETO FICTICIO")
    _com(db, eid, "CLIENTE BETA", "200.00", "BETO FICTICO 50% COMISSÃO")  # % escrito na linha
    _com(db, eid, "CLIENTE GAMA", "1000.00", "TRUST SCC")
    _com(db, eid, "CLIENTE DELTA", "1000.00", "TRUST CCC")
    _com(db, eid, "CLIENTE EPSILON", "300.00", "CARLA NOVA")
    db.commit()

    beto = _parceiro(client, eid, nome="Beto Ficticio", apelidos=["BETO FICTICO"], pct=0.7)
    criados = client.post(f"/api/entidades/{eid}/parceiros/criar-da-base").json()
    assert set(criados["criados"]) == {"TRUST", "CARLA NOVA"}
    rs = {r.cliente: r for r in _db().scalars(select(RepasseParceiro))}
    assert rs["CLIENTE ALFA"].valor == Decimal("70.00")
    assert rs["CLIENTE BETA"].valor == Decimal("100.00")
    assert rs["CLIENTE GAMA"].valor == Decimal("500.00") and rs["CLIENTE GAMA"].situacao == "pendente"
    assert rs["CLIENTE DELTA"].situacao == "sem_repasse"  # cocorretagem: a seguradora paga direto

    # regra muda: pendente recalcula
    client.put(f"/api/entidades/{eid}/parceiros/{beto}", json={"nome": "Beto Ficticio", "apelidos": ["BETO FICTICO"],
                                                                "pct": 0.5})
    assert _db().get(RepasseParceiro, rs["CLIENTE ALFA"].id).valor == Decimal("50.00")

    # paga; depois a regra muda de novo e o pago não mexe
    client.post(f"/api/entidades/{eid}/parceiros/repasses/pagar", json={"ids": [rs["CLIENTE ALFA"].id], "pago_em": RECENTE.isoformat()})
    client.put(f"/api/entidades/{eid}/parceiros/{beto}", json={"nome": "Beto Ficticio", "apelidos": ["BETO FICTICO"], "pct": 0.7})
    pago = _db().get(RepasseParceiro, rs["CLIENTE ALFA"].id)
    assert pago.situacao == "quitado" and pago.valor == Decimal("50.00") and pago.pago_em == RECENTE

    painel = client.get(f"/api/entidades/{eid}/parceiros", params={"hoje": RECENTE.isoformat()}).json()
    b = next(p for p in painel["parceiros"] if p["nome"] == "BETO FICTICIO")
    assert b["a_pagar"] == 100.0 and b["pago_mes"] == 50.0
    ex = client.get(f"/api/entidades/{eid}/parceiros/{beto}/extrato", params={"ano": RECENTE.year}).json()
    assert ex["meses"][0]["mes"] == RECENTE.month and ex["meses"][0]["pendente"] == 100.0


def test_comissao_antiga_e_so_historico(client, corretora):
    eid = corretora["id"]
    db = _db()
    _com(db, eid, "CLIENTE VELHO", "100.00", "BETO FICTICIO", data=RECENTE - timedelta(days=400))
    _com(db, eid, "CLIENTE NOVO", "100.00", "BETO FICTICIO")
    db.commit()
    _parceiro(client, eid, nome="Beto Ficticio")
    assert [r.cliente for r in _db().scalars(select(RepasseParceiro))] == ["CLIENTE NOVO"]
    achou = client.get(f"/api/entidades/{eid}/parceiros/buscar", params={"q": "velho"}).json()
    assert [(x["cliente"], x["fonte"], x["situacao"]) for x in achou] == [("CLIENTE VELHO", "base", "historico")]
    assert len(client.get(f"/api/entidades/{eid}/parceiros/buscar", params={"q": "beto"}).json()) == 2


def test_reimportacao_religa_e_parceiro_trocado_sai(client, corretora):
    eid = corretora["id"]
    db = _db()
    a = _com(db, eid, "CLIENTE ALFA", "100.00", "BETO FICTICIO", h="hash-a")
    b = _com(db, eid, "CLIENTE BETA", "100.00", "BETO FICTICIO", h="hash-b")
    db.commit()
    _parceiro(client, eid, nome="Beto Ficticio")
    ra = _db().scalar(select(RepasseParceiro).where(RepasseParceiro.comissao_id == a.id))
    client.post(f"/api/entidades/{eid}/parceiros/repasses/pagar", json={"ids": [ra.id]})
    # extrato reimportado: comissões apagadas e gravadas de novo (mesmo hash)
    db = _db()
    for c in db.scalars(select(Comissao)):
        db.delete(c)
    db.commit()
    db = _db()
    a2 = _com(db, eid, "CLIENTE ALFA", "100.00", "BETO FICTICIO", h="hash-a")
    _com(db, eid, "CLIENTE BETA", "100.00", None, h="hash-b")  # parceiro tirado
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = _db().scalars(select(RepasseParceiro)).all()
    assert len(rs) == 1 and rs[0].comissao_id == a2.id and rs[0].situacao == "quitado"
    assert b.id not in [r.comissao_id for r in rs]


def _planilha() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PARC. DEMAIS RAMOS"
    ws.append(["PARCEIROS 2026"])
    ws.append(["MARÇO"])
    ws.append(["VIGÊNCIA", "EXTRATO", "SEGURADORA", "RAMO", "CLIENTE", "PRÊMIO TOTAL", "COMISSÃO", "PRÊMIO LÍQUIDO",
               "RECEBER", "VALOR RECEBIDO", "COMISSÃO PARCEIRO", "PARCEIRO", "PARCELA", "SITUAÇÃO", "DATA PAG.", None])
    ws.append([datetime(2026, 3, 1), None, "PORTO", "AUTO", "CLIENTE ALFA", 1000, 0.2, 900, 180, 100, 34, "DORA TESTE",
               None, "QUITADO", datetime(2026, 3, 20), None])
    ws.append([datetime(2026, 3, 2), None, "PORTO", "AUTO", "CLIENTE ZETA", 1000, 0.2, 900, 180, 200, 68, "DORA TESTE",
               None, "PENDENTE", None, "ESTORNO DO VALOR DA PARCELA ANTERIOR"])
    t = wb.create_sheet("TRUST")
    t.append(["VIG. INI.", "VIG. FIM", "DATA EXT.", "TIPO", "SEG.", "RAMO", "DESC.", "CLIENTE", "% COM.", "PL", "C. BRUTA",
              "IMP", "C. LÍQUIDA", "PARCELA", "RESP. PAG.", "DATA PAG."])
    t.append([None, None, datetime(2026, 3, 5), "SCC", "BRADESCO", "AUTO", None, "CLIENTE OMEGA", None, None, 84.12, 0.15,
              35.751, None, "ATUAL PREV", datetime(2026, 4, 10)])
    t.append([None, None, datetime(2026, 3, 6), "CCC", "ALLIANZ", "RE", None, "CLIENTE SIGMA", None, None, 416.8, 0.15,
              177.14, None, None, None])
    wb.create_sheet("TRUST_PAGAMENTO").append(["DATA EXT.", "CLIENTE", "C. LÍQ"])  # aba derivada: ignorada
    c = wb.create_sheet("CARTÕES PORTO")
    c.append(["CARTÕES PORTO 2026"])
    c.append(["DATA EXTRATO", "CLIENTE", "SEGURADORA", "COMISSÃO", "PRODUTORA", "SITUAÇÃO", "DATA DE PAG."])
    c.append([None, "CLIENTE CARTAO", "PORTO", 50, "EVA TESTE", "PENDENTE", None])
    k = wb.create_sheet("PARC. CONSÓRCIO")
    k.append(["CONSORCIADOS 2026"])
    k.append(["MÊS", "CLIENTE", "PRODUTO", "ADM", "GRUPO/COTA", "CRÉDITO", "PARCEIRO", "PROD", "COMISSÃO BRUTA",
              "COMISSÃO LÍQUIDA ", "VALOR PARCEIRO", "1ª", "2ª", "3ª"])
    k.append(["AGOSTO", "CLIENTE CONSORCIO", "CONSÓRCIO", "AUTO", "AF1/1", 125000, "HUGO TESTE", "KETTE", 1250, 1062.5,
              212.5, "PG", "PG", None])
    f = io.BytesIO()
    wb.save(f)
    return f.getvalue()


def test_importar_planilha(client, corretora):
    eid = corretora["id"]
    db = _db()
    alfa = _com(db, eid, "CLIENTE ALFA", "100.00", "DORA TESTE", data=date(2026, 3, 3))
    _com(db, eid, "CLIENTE ANTIGO", "500.00", "DORA TESTE", data=date(2026, 2, 1))  # antes do fim da planilha
    depois = _com(db, eid, "CLIENTE DEPOIS", "500.00", "DORA TESTE", data=date(2026, 3, 9))
    db.commit()
    arq = {"arquivo": ("PARCEIROS_2026.xlsx", _planilha(), "application/octet-stream")}
    r = client.post(f"/api/entidades/{eid}/parceiros/importar-planilha", files=arq).json()
    assert r["linhas"] == 5 and r["ligados_base"] == 1  # aba de cartões fica de fora (sem campanha)
    assert "DORA TESTE: 40% da bruta" in r["regras"]
    assert "TRUST SCC: 50% da bruta" in r["regras"]
    rs = {x.cliente: x for x in _db().scalars(select(RepasseParceiro))}
    assert rs["CLIENTE ALFA"].comissao_id == alfa.id and rs["CLIENTE ALFA"].situacao == "quitado"
    assert rs["CLIENTE ZETA"].situacao == "pendente" and rs["CLIENTE ZETA"].observacao.startswith("ESTORNO")
    assert rs["CLIENTE SIGMA"].situacao == "sem_repasse" and rs["CLIENTE OMEGA"].situacao == "quitado"
    assert "CLIENTE CARTAO" not in rs and "CLIENTE ANTIGO" not in rs
    # depois do último lançamento da planilha a regra vale, % direto da bruta
    assert rs["CLIENTE DEPOIS"].comissao_id == depois.id and rs["CLIENTE DEPOIS"].valor == Decimal("200.00")
    assert rs["CLIENTE CONSORCIO"].tipo == "consorcio" and rs["CLIENTE CONSORCIO"].situacao == "pendente"
    assert len(rs) == 6  # 5 da planilha (sem duplicar a ligada à base) + 1 depois dela
    # importar de novo não duplica
    r2 = client.post(f"/api/entidades/{eid}/parceiros/importar-planilha", files=arq).json()
    assert r2["ja_importados"] == 5 and len(_db().scalars(select(RepasseParceiro)).all()) == 6
