"""Comissões dos parceiros: regra (% direto da bruta, TRUST SCC/CCC), só comissões recentes geram repasse,
reimportação, pagamento, busca no histórico e importação da planilha PARCEIROS (dados fictícios)."""

import io
from datetime import date, datetime, timedelta
from decimal import Decimal

import openpyxl
from sqlalchemy import select

from app.models import AcordoParceiro, Comissao, RepasseParceiro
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
    assert rs["CLIENTE GAMA"].valor == Decimal("425.00")  # TRUST SCC: (1000 - 15%) / 2 and rs["CLIENTE GAMA"].situacao == "pendente"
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
    assert "TRUST SCC: 50% após 15% de encargos" in r["regras"]
    rs = {x.cliente: x for x in _db().scalars(select(RepasseParceiro))}
    assert rs["CLIENTE ALFA"].comissao_id == alfa.id and rs["CLIENTE ALFA"].situacao == "quitado"
    assert rs["CLIENTE ZETA"].situacao == "pendente" and rs["CLIENTE ZETA"].observacao.startswith("ESTORNO")
    assert rs["CLIENTE SIGMA"].situacao == "sem_repasse" and rs["CLIENTE OMEGA"].situacao == "quitado"
    assert "CLIENTE CARTAO" not in rs and "CLIENTE ANTIGO" not in rs
    # depois do último lançamento da planilha a regra vale, % direto da bruta
    assert rs["CLIENTE DEPOIS"].comissao_id == depois.id and rs["CLIENTE DEPOIS"].valor == Decimal("200.00")
    # resumo do consórcio (1ª..3ª) vira acordo mensal ligado ao grupo/cota; PG = mês já pago
    assert r["acordos"] == 1
    ac = _db().scalars(select(AcordoParceiro)).one()
    assert (ac.tipo, ac.grupo, ac.cota, ac.valor, ac.meses, ac.pagos) == ("mensal", "AF1", "1", Decimal("212.50"), 3, [1, 2])
    cons = [x for x in _db().scalars(select(RepasseParceiro)) if x.acordo_id]
    assert all(x.seq == 3 and x.situacao == "pendente" for x in cons)  # 1ª e 2ª PG: pagas na planilha
    assert len([x for x in _db().scalars(select(RepasseParceiro)) if not x.acordo_id]) == 5  # 4 da planilha + 1 depois
    # importar de novo não duplica
    total = len(_db().scalars(select(RepasseParceiro)).all())
    r2 = client.post(f"/api/entidades/{eid}/parceiros/importar-planilha", files=arq).json()
    assert r2["ja_importados"] == 4 and r2["acordos"] == 0 and len(_db().scalars(select(RepasseParceiro)).all()) == total


def test_conta_paga_abate_repasses(client, corretora):
    eid = corretora["id"]
    hoje = RECENTE
    db = _db()
    for i, v in enumerate(("100.00", "200.00", "300.00")):
        _com(db, eid, f"CLIENTE {i}", v, "BETO FICTICIO", data=hoje - timedelta(days=10 - i))
    db.commit()
    _parceiro(client, eid, nome="Beto Ficticio", pct=0.5)  # repasses 50 / 100 / 150
    base = f"/api/entidades/{eid}/titulos"
    # salário de alguém com o mesmo nome não é repasse (sem categoria/texto de comissão)
    s = client.post(base, json={"tipo": "pagar", "descricao": "SALARIO BETO FICTICIO", "valor": "150", "vencimento": hoje.isoformat()}).json()[0]
    client.post(f"{base}/{s['id']}/baixar", json={"data": hoje.isoformat(), "valor": "150"})
    t = client.post(base, json={"tipo": "pagar", "descricao": "COMISSAO PARCEIRO BETO FICTICIO",
                                "valor": "150", "vencimento": hoje.isoformat()}).json()[0]
    r = client.post(f"{base}/{t['id']}/baixar", json={"data": hoje.isoformat(), "valor": "150"}).json()
    rs = sorted(_db().scalars(select(RepasseParceiro)), key=lambda r: r.data)
    assert [(r.situacao, r.titulo_id) for r in rs] == [("quitado", t["id"]), ("quitado", t["id"]), ("pendente", None)]
    assert rs[0].pago_auto and rs[0].pago_em == hoje
    # reabrir o repasse não vale (desfaz-se na conta); estornar a baixa devolve para pendente
    client.post(f"/api/entidades/{eid}/parceiros/repasses/reabrir", json={"ids": [rs[0].id]})
    assert _db().get(RepasseParceiro, rs[0].id).situacao == "quitado"
    baixa = r["baixas"][0]["id"]
    client.delete(f"{base}/{t['id']}/baixas/{baixa}")
    assert all(x.situacao == "pendente" and not x.titulo_id for x in _db().scalars(select(RepasseParceiro)))


def test_conta_paga_reconhece_quitado_da_planilha(client, corretora):
    eid = corretora["id"]
    arq = {"arquivo": ("PARCEIROS_2026.xlsx", _planilha(), "application/octet-stream")}
    client.post(f"/api/entidades/{eid}/parceiros/importar-planilha", files=arq)
    base = f"/api/entidades/{eid}/titulos"
    # DORA TESTE: CLIENTE ALFA 34,00 quitado em 20/03/2026 na planilha; ZETA 68,00 pendente
    t = client.post(base, json={"tipo": "pagar", "descricao": "REPASSE DORA TESTE", "valor": "34", "vencimento": "2026-03-20"}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": "2026-03-20", "valor": "34"})
    rs = {x.cliente: x for x in _db().scalars(select(RepasseParceiro))}
    assert rs["CLIENTE ALFA"].titulo_id == t["id"] and not rs["CLIENTE ALFA"].pago_auto
    assert rs["CLIENTE ZETA"].situacao == "pendente"  # o pagamento já era do ALFA


def test_parceiro_so_registro(client, corretora):
    """Indicação sem comissão (ex.: familiar, parceiro que abriu mão): aparece, nada fica a pagar."""
    eid = corretora["id"]
    db = _db()
    _com(db, eid, "CLIENTE UM", "100.00", "TIO FICTICIO")
    _com(db, eid, "CLIENTE DOIS", "300.00", "AMIGO FICTICIO")
    db.commit()
    _parceiro(client, eid, nome="Tio Ficticio", repassa=False)
    amigo = _parceiro(client, eid, nome="Amigo Ficticio", pct=0.5)
    # parceiro avisou que não precisa pagar: pendente (até o da planilha/manual) vira só registro
    rid = _db().scalar(select(RepasseParceiro.id).where(RepasseParceiro.cliente == "CLIENTE DOIS"))
    client.put(f"/api/entidades/{eid}/parceiros/repasses/{rid}", json={"valor": "140"})
    client.put(f"/api/entidades/{eid}/parceiros/{amigo}", json={"nome": "Amigo Ficticio", "pct": 0.5, "repassa": False})
    assert {r.situacao for r in _db().scalars(select(RepasseParceiro))} == {"sem_repasse"}
    p = client.get(f"/api/entidades/{eid}/parceiros", params={"hoje": RECENTE.isoformat()}).json()
    assert p["totais"]["a_pagar"] == 0
    tio = next(x for x in p["parceiros"] if x["nome"] == "TIO FICTICIO")
    assert tio["indicacoes_ano"] == 1 and tio["registro_ano"] == 100.0
    # conta paga com o nome dele não abate nada
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "COMISSAO AMIGO FICTICIO", "valor": "150", "vencimento": RECENTE.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": RECENTE.isoformat(), "valor": "150"})
    assert not any(r.titulo_id for r in _db().scalars(select(RepasseParceiro)))


def test_trust_scc_criado_pela_versao_anterior_volta_aos_15(client, corretora):
    eid = corretora["id"]
    db = _db()
    _com(db, eid, "CLIENTE GAMA", "1000.00", "TRUST SCC")
    db.commit()
    tid = _parceiro(client, eid, nome="TRUST SCC", pct=0.5)  # pela tela "Cadastrar": sem informar encargos
    assert _db().scalar(select(RepasseParceiro.valor)) == Decimal("425.00")
    # parceiro gravado pela versão anterior (sem encargos e sem a marca de ajuste) é corrigido sozinho
    from app.models import Parceiro
    db = _db()
    p = db.get(Parceiro, tid)
    p.encargos, p.trust_ajustado = Decimal("0"), False
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert _db().get(Parceiro, tid).encargos == Decimal("0.15")
    assert _db().scalar(select(RepasseParceiro.valor)) == Decimal("425.00")
    # se a pessoa salvar outra regra, vale a dela
    client.put(f"/api/entidades/{eid}/parceiros/{tid}", json={"nome": "TRUST SCC", "pct": 0.5, "encargos": 0})
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert _db().scalar(select(RepasseParceiro.valor)) == Decimal("500.00")


def _cota(db, eid, n, data, parceiro="NINA TESTE"):
    c = Comissao(entidade_id=eid, data=data, seguradora="PORTO", ramo="CONSÓRCIO", apolice="I0999/136",
                 cliente=f"I0999/136 - {n}ª - CLIENTE COTA", parcela_texto=f"{n}/12", bruta=Decimal("300"),
                 imposto=Decimal("0"), liquida=Decimal("300"), origem="KETTE", parceiro=parceiro, hash=f"cota-{n}")
    db.add(c)
    db.commit()


def test_acordo_fixo_por_cota_e_mensal(client, corretora):
    eid = corretora["id"]
    hoje = RECENTE
    _cota(_db(), eid, 1, hoje - timedelta(days=5))
    nina = _parceiro(client, eid, nome="Nina Teste", pct=0.7)
    assert len(_db().scalars(select(RepasseParceiro)).all()) == 1  # antes do acordo: % da comissão
    url = f"/api/entidades/{eid}/parceiros/{nina}/acordos"
    r = client.post(url, json={"tipo": "indicacao", "grupo": "i0999", "cota": "0136", "valor": "250",
                               "inicio": (hoje - timedelta(days=40)).isoformat(), "condicao": "apos_parcela", "parcela_n": 2})
    assert r.status_code == 201, r.text
    rs = _db().scalars(select(RepasseParceiro)).all()
    # cota com acordo: valor fixo no lugar da %; espera a 2ª parcela
    assert [(x.tipo, x.situacao, x.valor) for x in rs] == [("indicacao", "aguardando", Decimal("250.00"))]
    p = next(x for x in client.get(f"/api/entidades/{eid}/parceiros").json()["parceiros"] if x["id"] == nina)
    assert p["a_pagar"] == 0 and p["aguardando"] == 250
    _cota(_db(), eid, 2, hoje - timedelta(days=1))
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    r = _db().scalars(select(RepasseParceiro)).one()
    assert r.situacao == "pendente" and r.data == hoje - timedelta(days=1) and r.parcela == "Indicação I0999/0136"
    assert r.cliente == "CLIENTE COTA"
    # mensal fixo, 2 meses, começando 3 meses atrás: 2 lançamentos e para
    ini = date(hoje.year - (hoje.month <= 3), (hoje.month - 4) % 12 + 1, 10)
    m = client.post(url, json={"tipo": "mensal", "cliente": "Cliente Mensal", "valor": "100", "inicio": ini.isoformat(),
                               "meses": 2, "condicao": "calendario"}).json()["id"]
    mensais = [x for x in _db().scalars(select(RepasseParceiro)) if x.acordo_id == m]
    assert sorted(x.seq for x in mensais) == [1, 2] and all(x.situacao == "pendente" for x in mensais)
    # apagar o acordo: o que não foi pago sai
    client.post(f"/api/entidades/{eid}/parceiros/repasses/pagar", json={"ids": [mensais[0].id]})
    assert client.delete(f"/api/entidades/{eid}/parceiros/acordos/{m}").status_code == 204
    sobra = [x for x in _db().scalars(select(RepasseParceiro)) if x.tipo == "mensal"]
    assert [(x.situacao, x.acordo_id) for x in sobra] == [("quitado", None)]
    ex = client.get(f"/api/entidades/{eid}/parceiros/{nina}/extrato", params={"ano": hoje.year}).json()
    assert [a["tipo"] for a in ex["acordos"]] == ["indicacao"]


def test_resumo_de_consorcio_da_versao_anterior_sai(client, corretora):
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=date(2026, 8, 1), cliente="CLIENTE COTA", tipo="consorcio",
                           origem="planilha", parcela="1ª PG · 2ª PG · 3ª —", valor=Decimal("212.5"), situacao="pendente"))
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert _db().scalars(select(RepasseParceiro)).all() == []


def test_conta_da_produtora_e_antes_do_controle_nao_abatem(client, corretora):
    from app.models import Entidade, Parceiro

    eid = corretora["id"]
    hoje = RECENTE
    db = _db()
    _com(db, eid, "CLIENTE UM", "100.00", "BETO FICTICIO", data=hoje - timedelta(days=5))
    _com(db, eid, "CLIENTE DOIS", "100.00", "GIOVANNA", data=hoje - timedelta(days=5))  # indicação da produtora
    db.get(Entidade, eid).parceiros_desde = hoje - timedelta(days=3)
    db.commit()
    beto = _parceiro(client, eid, nome="Beto Ficticio", pct=0.5)
    assert client.post(f"/api/entidades/{eid}/parceiros", json={"nome": "Giovanna"}).status_code == 409
    base = f"/api/entidades/{eid}/titulos"

    def paga(desc, dia):
        t = client.post(base, json={"tipo": "pagar", "descricao": desc, "valor": "50", "vencimento": dia.isoformat()}).json()[0]
        client.post(f"{base}/{t['id']}/baixar", json={"data": dia.isoformat(), "valor": "50"})

    paga("COMISSAO FABIANA BETO FICTICIO", hoje)  # comissão da produtora (cita o cliente/parceiro): não é repasse
    paga("COMISSAO PARCEIRO BETO FICTICIO", hoje - timedelta(days=4))  # antes do controle
    paga("REEMBOLSO UBER TREINAMENTO PARCEIRO BETO FICTICIO", hoje)  # reembolso não é repasse
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    rs = _db().scalars(select(RepasseParceiro)).all()
    assert [(x.cliente, x.situacao) for x in rs] == [("CLIENTE UM", "pendente")] and r["pagamentos"]["sobras"] == []
    assert [p.nome for p in _db().scalars(select(Parceiro))] == ["BETO FICTICIO"] and beto


def test_grupo_cota_da_base_nos_consorcios_dos_parceiros(client, corretora):
    eid = corretora["id"]
    _cota(_db(), eid, 1, RECENTE - timedelta(days=5), parceiro=None)
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=RECENTE, cliente="CLIENTE COTA", tipo="comissao",
                           ramo="CONSÓRCIO", origem="planilha", manual=True, valor=Decimal("85"), situacao="quitado"))
    db.commit()
    a = client.post(f"/api/entidades/{eid}/parceiros/{nina}/acordos", json={
        "tipo": "mensal", "cliente": "Cliente Cota", "valor": "85", "inicio": RECENTE.isoformat(), "condicao": "calendario"})
    assert a.status_code == 201, a.text
    ac = _db().scalars(select(AcordoParceiro)).one()
    assert (ac.grupo, ac.cota) == ("I0999", "136")  # sem grupo/cota: veio da base pelo cliente
    soltos = [r for r in _db().scalars(select(RepasseParceiro)) if r.origem == "planilha"]
    assert all(r.parcela.startswith("I0999/136") for r in soltos)


def test_sugere_parceiro_para_nome_da_base(client, corretora):
    eid = corretora["id"]
    db = _db()
    _com(db, eid, "CLIENTE UM", "100.00", "TINA")
    _com(db, eid, "CLIENTE DOIS", "100.00", "TINAMARA")  # apelido curto no começo do nome
    _com(db, eid, "CLIENTE TRES", "100.00", "ZULEICA")  # é a própria parceira, cliente da cota dela
    db.commit()
    tina = _parceiro(client, eid, nome="Tina")
    client.post(f"/api/entidades/{eid}/parceiros/{tina}/acordos", json={
        "tipo": "mensal", "cliente": "Zuleica Tinamara Souza", "valor": "50", "inicio": RECENTE.isoformat(), "condicao": "calendario"})
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    assert {s["texto"]: s["sugestao"] for s in r["sem_cadastro"]} == {"TINAMARA": tina, "ZULEICA": tina}


def test_pagamento_conjunto_de_duas_cotas(client, corretora):
    eid = corretora["id"]
    hoje = RECENTE
    nina = _parceiro(client, eid, nome="Nina Teste")
    url = f"/api/entidades/{eid}/parceiros/{nina}/acordos"
    ini = (hoje - timedelta(days=400)).isoformat()
    for g, v in (("AF1", "212.50"), ("I0002", "495.83")):  # contratos antigos, já encerrados
        client.post(url, json={"tipo": "mensal", "grupo": g, "cota": "1", "cliente": f"Cliente {g}", "valor": v,
                               "inicio": ini, "meses": 1, "condicao": "calendario", "pagos": [1]})
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRO NINA TESTE COTAS", "valor": "708.33",
                                "vencimento": hoje.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": hoje.isoformat(), "valor": "708.33"})
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    rs = sorted(_db().scalars(select(RepasseParceiro)), key=lambda x: x.valor)
    assert [(x.valor, x.situacao, x.titulo_id) for x in rs] == [(Decimal("212.50"), "quitado", t["id"]),
                                                                (Decimal("495.83"), "quitado", t["id"])]
    assert r["pagamentos"]["sobras"] == []
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert len(_db().scalars(select(RepasseParceiro)).all()) == 2  # idempotente
    # conta estornada: as parcelas reconhecidas por ela saem
    baixa = client.get(f"{base}/{t['id']}").json()["baixas"][0]["id"]
    client.delete(f"{base}/{t['id']}/baixas/{baixa}")
    assert _db().scalars(select(RepasseParceiro)).all() == []


def test_parcela_em_aberto_repetida_na_planilha_conta_uma_vez(client, corretora):
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    for n, d in ((1, date(2026, 9, 10)), (2, date(2026, 10, 10))):
        _cota(db, eid, n, d, parceiro=None)  # comissões recebidas: 1ª e 2ª (3ª ainda não)
    db = _db()
    db.add(AcordoParceiro(entidade_id=eid, parceiro_id=nina, tipo="mensal", grupo="I0999", cota="136", cliente="CLIENTE COTA",
                          valor=Decimal("85"), inicio=date(2026, 9, 1), meses=3, condicao="calendario", parcela_n=1,
                          pagos=[1], origem="planilha", ativo=True))
    for d in (date(2026, 10, 1), date(2026, 11, 1)):  # a 2ª em aberto aparece nas tabelas de outubro e novembro
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=d, cliente="CLIENTE COTA", tipo="comissao", ramo="CONSÓRCIO",
                               origem="planilha", manual=True, valor=Decimal("85"), situacao="pendente"))
    db.commit()
    for _ in range(2):
        client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
        p = next(x for x in client.get(f"/api/entidades/{eid}/parceiros").json()["parceiros"] if x["id"] == nina)
        assert p["a_pagar"] == 85


def test_conta_do_parceiro_na_categoria_das_produtoras_abate(client, corretora):
    from app.models import Categoria, GrupoDRE, PlanoComissao

    eid = corretora["id"]
    db = _db()
    _com(db, eid, "CLIENTE UM", "100.00", "BETO FICTICIO", data=RECENTE - timedelta(days=5))
    cat = Categoria(entidade_id=eid, nome="Comissões de Vendedores", grupo_dre=GrupoDRE.CUSTOS)
    db.add(cat)
    db.flush()
    db.add(PlanoComissao(entidade_id=eid, produtor="FABIANA", nome="FULANA PRODUTORA", categoria_id=cat.id, niveis=[], regras={},
                         aliases_indicacao=[], excluir_ramos=[]))
    db.commit()
    _parceiro(client, eid, nome="Beto Ficticio", pct=0.5)
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRO BETO FICTICIO", "valor": "50", "categoria_id": cat.id,
                                "vencimento": RECENTE.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": RECENTE.isoformat(), "valor": "50"})
    assert _db().scalars(select(RepasseParceiro)).one().situacao == "quitado"


def test_pagamento_fora_da_base_vira_avulso_pago(client, corretora):
    eid = corretora["id"]
    beto = _parceiro(client, eid, nome="Beto Ficticio")
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRO BETO FICTICIO 70% ADESAO", "valor": "300",
                                "vencimento": RECENTE.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": RECENTE.isoformat(), "valor": "300"})
    assert client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()["pagamentos"]["sobras"][0]["parceiro_id"] == beto
    r = client.post(f"/api/entidades/{eid}/parceiros/sobras/{t['id']}", json={"observacao": "seguradora pagou à corretora"})
    assert r.status_code == 201 and r.json()["situacao"] == "quitado"
    assert client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()["pagamentos"]["sobras"] == []
    assert client.post(f"/api/entidades/{eid}/parceiros/sobras/{t['id']}", json={}).status_code == 409


def test_diferenca_de_pagamento_registra_so_o_que_sobrou(client, corretora):
    """Conta que quitou comissões e pagou a mais (RAMON: R$ 2.506,95 para R$ 2.324,35 da planilha): registrar a sobra
    guarda só a diferença no histórico; as comissões já ligadas continuam ligadas."""
    eid = corretora["id"]
    beto = _parceiro(client, eid, nome="Beto Ficticio")
    db = _db()
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=beto, data=RECENTE - timedelta(days=20), cliente="CLIENTE UM",
                           tipo="comissao", origem="planilha", manual=True, valor=Decimal("50"), situacao="quitado",
                           pago_em=RECENTE))
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRO BETO FICTICIO", "valor": "80",
                                "vencimento": RECENTE.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": RECENTE.isoformat(), "valor": "80"})
    s = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()["pagamentos"]["sobras"]
    assert [(x["pago"], x["sem_repasse"]) for x in s] == [(80.0, 30.0)]
    r = client.post(f"/api/entidades/{eid}/parceiros/sobras/{t['id']}", json={"observacao": "Diferença de pagamento"})
    assert r.status_code == 201 and float(r.json()["valor"]) == 30
    for _ in range(2):
        assert client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()["pagamentos"]["sobras"] == []
    rs = sorted((x.tipo, x.valor, x.situacao, x.titulo_id) for x in _db().scalars(select(RepasseParceiro)))
    assert rs == [("avulso", Decimal("30.00"), "quitado", t["id"]), ("comissao", Decimal("50.00"), "quitado", t["id"])]


def test_acordo_sai_da_base_sem_reimportar_planilha(client, corretora):
    """Consórcio da base com PARCEIRO vira acordo: valor da planilha, ou o que sobra da conta que cita as cotas,
    ou o valor escrito na base (indicação). A conta conjunta vincula sem reimportar a planilha."""
    eid = corretora["id"]
    hoje = RECENTE
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    d0 = hoje - timedelta(days=20)
    for i, (cli, par, obs) in enumerate((("I0777|211 - 4ª - ZULMIRA PEREIRA", "NINA TESTE", None),
                                         ("AF406 -46 - 5º - BETO SILVA", "NINA TESTE", None),
                                         ("I0778/90 - 1ª - CLARA DIAS", "NINA TESTE", "250"))):
        db.add(Comissao(entidade_id=eid, data=d0, seguradora="PORTO", ramo="CONSÓRCIO", cliente=cli, bruta=Decimal("900"),
                        imposto=Decimal("0"), liquida=Decimal("900"), origem="KETTE", parceiro=par, observacao=obs,
                        hash=f"base-{i}"))
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=d0 - timedelta(days=40), cliente="ZULMIRA PEREIRA",
                           tipo="comissao", origem="planilha", manual=True, valor=Decimal("300"), situacao="quitado",
                           pago_em=d0 - timedelta(days=40)))
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRA NINA TESTE 04/12 E 03/12 COTA ZULMIRA E BETO",
                                "valor": "350", "vencimento": hoje.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": hoje.isoformat(), "valor": "350"})
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    # depois só a cota da Zulmira aparece nas contas: a do Beto terminou no último pagamento citado (5ª da base)
    t2 = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRA NINA TESTE 05/12 COTA ZULMIRA",
                                 "valor": "300", "vencimento": (hoje + timedelta(days=1)).isoformat()}).json()[0]
    client.post(f"{base}/{t2['id']}/baixar", json={"data": (hoje + timedelta(days=1)).isoformat(), "valor": "300"})
    for _ in range(2):
        r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    acs = sorted((a.grupo, a.cota, a.tipo, a.valor, a.meses, a.origem)
                 for a in _db().scalars(select(AcordoParceiro).where(AcordoParceiro.parceiro_id == nina)))
    assert acs == [("AF406", "46", "mensal", Decimal("50.00"), 5, "base"),
                   ("I0777", "211", "mensal", Decimal("300.00"), 12, "base"),
                   ("I0778", "90", "indicacao", Decimal("250.00"), None, "base")]
    assert r["pagamentos"]["sobras"] == []
    pagos = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.titulo_id == t["id"])).all()
    assert sum(x.valor for x in pagos) == Decimal("350")
    assert len(_db().scalars(select(AcordoParceiro)).all()) == 3  # idempotente


def test_parceiro_que_recebe_no_mes_seguinte_nao_quita_comissao_do_mes(client, corretora):
    """Histórico mostra repasse sempre no mês seguinte: a conta de 12/11 não quita comissão de novembro."""
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    for i in range(5):  # outubro, pagos em 12/11 (planilha)
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=date(2026, 10, 10 + i), cliente=f"CLIENTE {i}",
                               tipo="comissao", origem="planilha", manual=True, valor=Decimal("100"), situacao="quitado",
                               pago_em=date(2026, 11, 12)))
    nov = RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=date(2026, 11, 5), cliente="CLIENTE NOVEMBRO",
                          tipo="comissao", origem="manual", manual=True, valor=Decimal("80"), situacao="quitado",
                          pago_em=date(2026, 11, 12), pago_auto=True)  # ligado pela versão anterior
    db.add(nov)
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRA NINA TESTE", "valor": "580",
                                "vencimento": "2026-11-12"}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": "2026-11-12", "valor": "580"})
    db = _db()
    x = db.get(RepasseParceiro, nov.id)
    x.titulo_id, x.situacao, x.pago_em, x.pago_auto = t["id"], "quitado", date(2026, 11, 12), True
    db.commit()
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    x = _db().get(RepasseParceiro, nov.id)
    assert (x.situacao, x.titulo_id) == ("pendente", None)
    assert [s["sem_repasse"] for s in r["pagamentos"]["sobras"]] == [80.0]
    assert len(_db().scalars(select(RepasseParceiro).where(RepasseParceiro.titulo_id == t["id"])).all()) == 5


def test_parcelas_da_planilha_completas_e_ano_errado(client, corretora):
    """Planilha com 01/03, 02/03, 03/03 pagas: comissões seguintes do cliente (vitalício) não geram repasse;
    data '22/12' com ano depois do pagamento é do ano anterior."""
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste", pct=0.5)
    db = _db()
    for n, d, pg in ((1, date(2026, 12, 22), date(2026, 2, 5)), (2, date(2026, 1, 17), date(2026, 3, 10)),
                     (3, date(2026, 1, 17), date(2026, 4, 17))):
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=d, cliente="EMPRESA TESTE LTDA", parcela=f"0{n}/03",
                               tipo="comissao", origem="planilha", manual=True, valor=Decimal("1000"), situacao="quitado",
                               pago_em=pg))
    for i, (d, parc) in enumerate(((RECENTE, "9"), (RECENTE - timedelta(days=3), None))):
        db.add(Comissao(entidade_id=eid, data=d, seguradora="PORTO", ramo="SAUDE", cliente="EMPRESA TESTE LTDA",
                        bruta=Decimal("80"), imposto=Decimal("0"), liquida=Decimal("80"), origem="KETTE",
                        parceiro="NINA TESTE - Comissão: 100% 1ª, 2ª e 3ª parcelas, 2,5% vitalício"[:60], parcela_texto=parc,
                        hash=f"vit-{i}"))
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == nina)).all()
    assert all(r.origem == "planilha" for r in rs)
    assert sorted(r.data for r in rs)[0] == date(2025, 12, 22)


def test_conta_que_cita_parcela_e_cliente_vincula(client, corretora):
    """'PARCEIRA NINA TESTE 02/03 ALFA BOMBAS E 03/03 BETA COMERCIO' liga as linhas dessas parcelas/clientes,
    mesmo sem data de pagamento na planilha."""
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    ids = []
    for cli, parc, v in (("ALFA BOMBAS INJETORAS LTDA", "02/03", "1095.95"), ("BETA COMERCIO E IMPORTACAO LTDA", "03/03", "1809.49"),
                         ("ALFA BOMBAS INJETORAS", "03/03", "1095.95")):
        r = RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=date(2026, 1, 17), cliente=cli, parcela=parc, tipo="comissao",
                            origem="planilha", manual=True, valor=Decimal(v), situacao="quitado")
        db.add(r)
        db.flush()
        ids.append(r.id)
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRA NINA TESTE 02/03 ALFA BOMBAS E 03/03 BETA COMERCIO",
                                "valor": "2905.44", "vencimento": "2026-03-10"}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": "2026-03-10", "valor": "2905.44"})
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    assert r["pagamentos"]["sobras"] == []
    ligados = {x.id for x in _db().scalars(select(RepasseParceiro).where(RepasseParceiro.titulo_id == t["id"]))}
    assert ligados == {ids[0], ids[1]}


def _consorcio_planilha(*linhas) -> bytes:
    wb = openpyxl.Workbook()
    k = wb.active
    k.title = "PARC. CONSÓRCIO"
    k.append(["CONSORCIADOS 2026"])
    k.append(["MÊS", "CLIENTE", "PRODUTO", "ADM", "GRUPO/COTA", "CRÉDITO", "PARCEIRO", "PROD", "COMISSÃO BRUTA",
              "COMISSÃO LÍQUIDA ", "VALOR PARCEIRO", "1ª", "2ª", "3ª"])
    for x in linhas:
        k.append(x)
    f = io.BytesIO()
    wb.save(f)
    return f.getvalue()


def test_planilha_com_consorcios_de_parceiros_novos_importa(client, corretora):
    """Planilha real quebrava: o acordo do 1º consórcio ia ao banco sem data de início quando o 2º parceiro era criado."""
    eid = corretora["id"]
    arq = _consorcio_planilha(
        ["AGOSTO", "CLIENTE UM", "CONSÓRCIO", "AUTO", "AF1/1", 125000, "HUGO TESTE", "KETTE", 1250, 1062.5, 212.5, "PG", None, None],
        ["AGOSTO", "CLIENTE DOIS", "CONSÓRCIO", "AUTO", "AF2/2", 125000, "MANU TESTE", "KETTE", 1250, 1062.5, 212.5, "PG", None, None])
    r = client.post(f"/api/entidades/{eid}/parceiros/importar-planilha",
                    files={"arquivo": ("PARCEIROS.xlsx", arq, "application/octet-stream")})
    assert r.status_code == 200, r.text
    assert r.json()["acordos"] == 2
    assert all(a.inicio for a in _db().scalars(select(AcordoParceiro)))


def test_parcela_do_consorcio_em_aberto_antes_das_regras_nao_some(client, corretora):
    """2ª parcela em aberto na planilha (a 1ª paga) sem a comissão dela na base ainda: continua a pagar."""
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste")
    _cota(_db(), eid, 1, date(2026, 10, 9), parceiro=None)
    db = _db()
    db.add(AcordoParceiro(entidade_id=eid, parceiro_id=nina, tipo="mensal", grupo="I0999", cota="136", cliente="CLIENTE COTA",
                          valor=Decimal("425"), inicio=date(2026, 10, 1), meses=12, condicao="calendario", parcela_n=1,
                          pagos=[1], origem="planilha", ativo=True))
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=date(2026, 10, 1), cliente="CLIENTE COTA", tipo="comissao",
                           origem="planilha", manual=True, valor=Decimal("425"), situacao="quitado", pago_em=date(2026, 11, 19)))
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=date(2026, 11, 1), cliente="CLIENTE COTA", tipo="comissao",
                           origem="planilha", manual=True, valor=Decimal("425"), situacao="pendente"))
    db.commit()
    for _ in range(2):
        client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
        p = next(x for x in client.get(f"/api/entidades/{eid}/parceiros").json()["parceiros"] if x["id"] == nina)
        assert p["a_pagar"] == 425


def test_pagamento_que_nao_fecha_nao_quita_pendentes(client, corretora):
    """Pix ao parceiro que não fecha com os pendentes: não adivinha quais foram pagos (vira sobra para conferir); o que a
    versão anterior quitou assim volta a pendente."""
    eid = corretora["id"]
    hoje = RECENTE
    db = _db()
    for i, v in enumerate(("100.00", "200.00", "300.00")):
        _com(db, eid, f"CLIENTE {i}", v, "BETO FICTICIO", data=hoje - timedelta(days=10 - i))
    db.commit()
    _parceiro(client, eid, nome="Beto Ficticio", pct=0.5)  # repasses 50 / 100 / 150
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "COMISSAO PARCEIRO BETO FICTICIO",
                                "valor": "120", "vencimento": hoje.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": hoje.isoformat(), "valor": "120"})
    assert all(r.situacao == "pendente" and not r.titulo_id for r in _db().scalars(select(RepasseParceiro)))
    sinc = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    assert [s["titulo_id"] for s in sinc["pagamentos"]["sobras"]] == [t["id"]]
    # versão anterior: quitou o de 50 por esse Pix de 120
    db = _db()
    r50 = next(r for r in db.scalars(select(RepasseParceiro)) if r.valor == Decimal("50.00"))
    r50.situacao, r50.titulo_id, r50.pago_auto, r50.pago_em = "quitado", t["id"], True, hoje
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    r50 = _db().get(RepasseParceiro, r50.id)
    assert r50.situacao == "pendente" and not r50.titulo_id


def test_pagamento_fecha_com_parte_dos_quitados_do_dia(client, corretora):
    """Dois Pix no mesmo dia: cada um fica com o único grupo de quitados (planilha) que fecha o seu valor."""
    eid = corretora["id"]
    hoje = RECENTE
    p = _parceiro(client, eid, nome="Beto Ficticio", pct=0.5)
    db = _db()
    for cli, v in (("A", "96.17"), ("B", "54.99"), ("C", "96.76"), ("D", "257.99"), ("E", "107.19"), ("F", "3412.16")):
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=p, data=hoje - timedelta(days=30), cliente=f"CLIENTE {cli}",
                               tipo="comissao", origem="planilha", manual=True, valor=Decimal(v), situacao="quitado",
                               pago_em=hoje))
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRO BETO FICTICIO 10/2026",
                                "valor": "613.10", "vencimento": hoje.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": hoje.isoformat(), "valor": "613.10"})
    sinc = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    ligados = {r.cliente for r in _db().scalars(select(RepasseParceiro)) if r.titulo_id == t["id"]}
    assert ligados == {"CLIENTE A", "CLIENTE B", "CLIENTE C", "CLIENTE D", "CLIENTE E"}
    assert not sinc["pagamentos"]["sobras"]


def test_verificacao_aponta_parceiro_sem_cadastro_e_pendente_antigo(client, corretora):
    eid = corretora["id"]
    hoje = RECENTE
    db = _db()
    _com(db, eid, "CLIENTE X", "100.00", "PARCEIRA SEM CADASTRO", data=hoje - timedelta(days=3))
    db.commit()
    url = f"/api/entidades/{eid}/relatorios/integridade?desde={(hoje - timedelta(days=90)).isoformat()}"
    j = {v["codigo"]: v for v in client.get(url).json()["verificacoes"]}
    assert j["parceiro_sem_cadastro"]["total"] == 1
    assert j["parceiro_sem_cadastro"]["itens"][0]["parceiro"] == "PARCEIRA SEM CADASTRO"
    p = _parceiro(client, eid, nome="Beto Ficticio")
    db = _db()
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=p, data=hoje - timedelta(days=60), cliente="CLIENTE VELHO",
                           tipo="comissao", origem="planilha", manual=True, valor=Decimal("80"), situacao="pendente"))
    db.commit()
    j = {v["codigo"]: v for v in client.get(url).json()["verificacoes"]}
    assert [i["cliente"] for i in j["repasse_pendente_antigo"]["itens"]] == ["CLIENTE VELHO"]
    assert j["repasse_repetido"]["total"] == 0 and j["comissao_sem_repasse"]["total"] == 0


def _hist(db, eid, pid, cliente, d, bruta, valor, situacao="quitado", pago_em=None, comissao=None):
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=pid, data=d, cliente=cliente, tipo="comissao", origem="planilha",
                           manual=True, bruta=Decimal(bruta), valor=Decimal(valor), situacao=situacao, pago_em=pago_em,
                           comissao_id=comissao.id if comissao else None, chave_planilha=f"{pid}|{cliente}|{d}"))


def test_base_gera_repasse_depois_do_historico_de_cada_parceiro(client, corretora):
    """A comissão vem da base; a planilha é o histórico de cada parceiro. BRENDA: planilha até outubro, comissões de
    novembro na base ficam a pagar, mesmo com outro parceiro tendo linhas na planilha até o fim de novembro."""
    eid = corretora["id"]
    bre = _parceiro(client, eid, nome="Bruna Teste", pct=0.7)
    out = _parceiro(client, eid, nome="Outro Teste", pct=0.5)
    db = _db()
    c_out = _com(db, eid, "CLIENTE OUT", "100.00", "BRUNA TESTE", data=date(2026, 10, 20), h="c-out")
    _com(db, eid, "CLIENTE SET", "100.00", "BRUNA TESTE", data=date(2026, 9, 10), h="c-set")  # não está na planilha
    _com(db, eid, "CLIENTE NOV1", "200.00", "BRUNA TESTE", data=date(2026, 11, 5), h="c-nov1")
    _com(db, eid, "CLIENTE NOV2", "300.00", "BRUNA TESTE", data=date(2026, 11, 13), h="c-nov2")
    db.flush()
    _hist(db, eid, bre, "CLIENTE OUT", date(2026, 10, 20), "100", "70", "pendente", comissao=c_out)
    _hist(db, eid, out, "CLIENTE X", date(2026, 11, 26), "100", "50", "quitado", date(2026, 11, 30))
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = {r.cliente: r for r in _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == bre))}
    assert set(rs) == {"CLIENTE OUT", "CLIENTE NOV1", "CLIENTE NOV2"}  # setembro: período do histórico
    assert rs["CLIENTE NOV1"].valor == Decimal("140.00") and rs["CLIENTE NOV2"].situacao == "pendente"
    p = next(x for x in client.get(f"/api/entidades/{eid}/parceiros").json()["parceiros"] if x["id"] == bre)
    assert p["a_pagar"] == 70 + 140 + 210


def test_linha_da_planilha_nao_ligada_e_adotada_pela_comissao(client, corretora):
    """Linha da planilha que a importação não ligou (cliente abreviado, data trocada) é a mesma comissão da base:
    não vira repasse em dobro."""
    eid = corretora["id"]
    pid = _parceiro(client, eid, nome="Bruna Teste", pct=0.7)
    db = _db()
    _com(db, eid, "MARIA PEREIRA BRAGA", "1533.66", "BRUNA TESTE", data=date(2026, 11, 12), h="c-maria")
    _hist(db, eid, pid, "MARIA PEREIRA BRAGA SILVA", date(2026, 11, 20), "1533.66", "1073.56", "quitado", date(2026, 12, 1))
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid)).all()
    assert len(rs) == 1 and rs[0].comissao_id and rs[0].situacao == "quitado"


def test_grupo_da_planilha_pago_em_dois_pix(client, corretora):
    """Planilha: 3 comissões pagas em 11/09; banco: dois Pix (11/09 e 15/09) que somam o grupo, sem seguir a divisão
    por comissão. Os dois Pix ficam ligados ao grupo e nenhum aparece como pagamento sem repasse."""
    eid = corretora["id"]
    pid = _parceiro(client, eid, nome="Bruna Teste", pct=0.7)
    db = _db()
    for cli, v in (("A", "1073.56"), ("B", "422.36"), ("C", "1809.07")):
        _hist(db, eid, pid, f"CLIENTE {cli}", date(2026, 8, 12), "0", v, "quitado", date(2026, 9, 11))
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    ids = []
    for dia, v in (("2026-09-11", "1621.09"), ("2026-09-15", "1683.90")):
        t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRA BRUNA TESTE", "valor": v, "vencimento": dia}).json()[0]
        client.post(f"{base}/{t['id']}/baixar", json={"data": dia, "valor": v})
        ids.append(t["id"])
    for _ in range(2):
        sinc = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
        assert sinc["pagamentos"]["sobras"] == []
        rs = _db().scalars(select(RepasseParceiro)).all()
        assert all(r.titulo_id in ids for r in rs) and {r.titulo_id for r in rs} == set(ids)


def test_continuacao_do_seguro_sem_parceiro_pergunta_na_central(client, corretora):
    """TIAGO 7 a 12/12 veio sem parceiro na base, mas o 1 A 6/12 era da BRENDA: pergunta na Central; 'sim' gera o
    repasse; 'sempre' vale para a próxima parcela. 'Não' marca a comissão e não pergunta de novo."""
    from app.models import Pendencia

    eid = corretora["id"]
    hoje = RECENTE
    pid = _parceiro(client, eid, nome="Bruna Teste", pct=0.7)
    db = _db()
    _com(db, eid, "TIAGO TESTE", "198.20", "BRUNA TESTE", data=hoje - timedelta(days=20), h="t1")
    _com(db, eid, "TIAGO TESTE", "198.18", None, data=hoje - timedelta(days=10), h="t2")
    _com(db, eid, "OUTRO CLIENTE", "50.00", None, data=hoje - timedelta(days=10), h="o1")  # sem parceiro antes: nada
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    ps = _db().scalars(select(Pendencia).where(Pendencia.tipo == "parceiro_continua")).all()
    assert len(ps) == 1 and ps[0].titulo.startswith("TIAGO TESTE") and ps[0].sugestao == f"p:{pid}"
    r = client.post(f"/api/entidades/{eid}/pendencias/{ps[0].id}/responder",
                    json={"opcao": f"p:{pid}", "sempre": True})
    assert r.status_code == 200, r.text
    rs = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid)).all()
    assert sorted(x.valor for x in rs) == [Decimal("138.73"), Decimal("138.74")]
    # próxima parcela: a regra aprendida aplica sem perguntar
    db = _db()
    _com(db, eid, "TIAGO TESTE", "198.18", None, data=hoje - timedelta(days=2), h="t3")
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert len(_db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid)).all()) == 3
    assert not _db().scalars(select(Pendencia).where(Pendencia.tipo == "parceiro_continua",
                                                     Pendencia.status == "aberta")).all()


def test_continuacao_respondida_nao_nao_pergunta_de_novo(client, corretora):
    from app.models import Pendencia

    eid = corretora["id"]
    hoje = RECENTE
    _parceiro(client, eid, nome="Ramon Teste", pct=0.5)
    db = _db()
    _com(db, eid, "JC TESTE", "4878.53", "RAMON TESTE", data=hoje - timedelta(days=25), h="j1")
    _com(db, eid, "JC TESTE", "77.86", None, data=hoje - timedelta(days=10), h="j2")
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    p = _db().scalars(select(Pendencia).where(Pendencia.tipo == "parceiro_continua")).one()
    client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": "nao", "sempre": False})
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert not _db().scalars(select(Pendencia).where(Pendencia.tipo == "parceiro_continua",
                                                     Pendencia.status == "aberta")).all()
    assert len(_db().scalars(select(RepasseParceiro)).all()) == 1  # só a 1ª (pela regra)


def test_pix_fecha_pendentes_com_diferenca_de_centavos_se_for_unico(client, corretora):
    """BRENDA: Pix de 594,64 paga os 3 pendentes de outubro (595,23), único grupo que fecha com menos de R$ 1."""
    eid = corretora["id"]
    hoje = RECENTE
    pid = _parceiro(client, eid, nome="Bruna Teste", pct=0.7)
    db = _db()
    for cli, v in (("TIAGO", "138.74"), ("VAGNER", "285.49"), ("ALBA", "208.51"), ("LUIS", "101.23")):
        _hist(db, eid, pid, cli, hoje - timedelta(days=40), "0", v, "pendente")
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": "BRUNA TESTE PARCEIRA", "valor": "594.64",
                                "vencimento": hoje.isoformat()}).json()[0]
    client.post(f"{base}/{t['id']}/baixar", json={"data": hoje.isoformat(), "valor": "594.64"})
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = {r.cliente: r for r in _db().scalars(select(RepasseParceiro))}
    assert {k for k, r in rs.items() if r.titulo_id == t["id"]} == {"VAGNER", "ALBA", "LUIS"}
    assert rs["TIAGO"].situacao == "pendente"


def test_comissao_do_mes_de_quem_recebe_no_mes_seguinte_fica_para_o_proximo(client, corretora):
    eid = corretora["id"]
    hoje = RECENTE
    pid = _parceiro(client, eid, nome="Bruna Teste", pct=0.7)
    db = _db()
    for i in range(6):  # histórico: sempre pago no mês seguinte
        d = date(2026, 1 + i, 10)
        _hist(db, eid, pid, f"H{i}", d, "100", "70", "quitado", date(2026, 2 + i, 10))
    _hist(db, eid, pid, "ANTERIOR", (hoje.replace(day=1) - timedelta(days=5)), "100", "70", "pendente")
    _hist(db, eid, pid, "DESTE MES", hoje.replace(day=1), "100", "50", "pendente")
    db.commit()
    p = next(x for x in client.get(f"/api/entidades/{eid}/parceiros").json()["parceiros"] if x["id"] == pid)
    assert p["a_pagar"] == 70 and p["proximo_mes"] == 50


def test_resposta_sempre_vale_depois_do_combinado_da_planilha(client, corretora):
    """CM COMERCIO: planilha com 01/03..03/03 (combinado encerrado), mas o usuário respondeu na Central que as
    próximas parcelas são do RAMON ('sempre'): geram repasse."""
    from app.services import decisoes

    eid = corretora["id"]
    hoje = RECENTE
    pid = _parceiro(client, eid, nome="Ramon Teste", pct=0.5)
    db = _db()
    for n in (1, 2, 3):
        r = RepasseParceiro(entidade_id=eid, parceiro_id=pid, data=hoje - timedelta(days=30 - n), cliente="CM TESTE LTDA",
                            tipo="comissao", origem="planilha", manual=True, bruta=Decimal("4257.62"), valor=Decimal("1809.49"),
                            situacao="quitado", pago_em=hoje - timedelta(days=20), parcela=f"0{n}/03")
        db.add(r)
    cheia = _com(db, eid, "CM TESTE LTDA", "4257.62", "RAMON TESTE", data=hoje - timedelta(days=8), h="cm3")
    c = _com(db, eid, "CM TESTE LTDA", "85.15", None, data=hoje - timedelta(days=5), h="cm4")
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert not _db().scalars(select(RepasseParceiro).where(RepasseParceiro.comissao_id == c.id)).all()  # encerrado
    db = _db()
    decisoes.aprender(db, eid, "parceiro_continua", f"PORTO|{__import__('app.services.parceiros', fromlist=['x'])._nome_chave('CM TESTE LTDA')}",
                      "CM → RAMON", {"parceiro": "RAMON TESTE"}, None)
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    r = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.comissao_id == c.id)).one()
    assert r.valor == Decimal("42.58") and r.situacao == "pendente"
    # a parcela cheia (com parceiro na base, dentro do combinado já pago pela planilha) não vira repasse novo
    assert all(x.origem == "planilha" and x.situacao == "quitado"
               for x in _db().scalars(select(RepasseParceiro).where(RepasseParceiro.comissao_id == cheia.id)))


def test_terceira_parcela_cheia_com_outro_valor_na_base_e_a_paga_pela_planilha(client, corretora):
    """JC BOMBAS: planilha 01/03, 02/03 (ligadas à base) e 03/03 (não ligada), todas pagas. A base tem a 3ª com outra
    bruta (4.878,53): não gera repasse. As mensalidades pequenas seguintes são do parceiro só com o 'sempre'."""
    from app.services import decisoes
    from app.services.parceiros import _nome_chave

    eid = corretora["id"]
    hoje = RECENTE
    pid = _parceiro(client, eid, nome="Ramon Teste", pct=0.5)
    db = _db()
    d0 = hoje - timedelta(days=24)
    for n, dias in ((1, 0), (2, 3), (3, 6)):
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=pid, data=d0 + timedelta(days=dias), cliente="JC TESTE BOMBAS",
                               tipo="comissao", origem="planilha", manual=True, bruta=Decimal("2578.71"),
                               valor=Decimal("1095.95"), situacao="quitado", pago_em=d0 + timedelta(days=dias + 1),
                               parcela=f"0{n}/03",
                               chave_planilha=f"P|RAMON TESTE|x|JC TESTE BOMBAS|2578.71|1095.95|0{n}/03|1"))
    _com(db, eid, "JC TESTE BOMBAS", "2578.71", "RAMON TESTE", data=d0, h="j1")
    _com(db, eid, "JC TESTE BOMBAS", "2578.71", "RAMON TESTE", data=d0 + timedelta(days=3), h="j2")
    cheia = _com(db, eid, "JC TESTE BOMBAS", "4878.53", "RAMON TESTE", data=d0 + timedelta(days=9), h="j3")
    mensal = _com(db, eid, "JC TESTE BOMBAS", "77.86", "RAMON TESTE", data=d0 + timedelta(days=15), h="j4")
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid)).all()
    assert {r.comissao_id for r in rs} - {None} <= {c for c in {r.comissao_id for r in rs if r.origem == "planilha"}}
    assert not [r for r in rs if r.comissao_id in (cheia.id, mensal.id)]
    assert all(r.parcela for r in rs if r.origem == "planilha")  # o '01/03' não se perde ao ligar à base
    db = _db()
    decisoes.aprender(db, eid, "parceiro_continua", f"PORTO|{_nome_chave('JC TESTE BOMBAS')}", "JC → RAMON",
                      {"parceiro": "RAMON TESTE"}, None)
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid,
                                                     RepasseParceiro.situacao == "pendente")).all()
    assert [r.comissao_id for r in rs] == [mensal.id]
    # a resposta 'sempre' foi engano (RAMON recebe só as 3 primeiras): desligar a regra em "O que o sistema aprendeu"
    # desfaz também as parcelas que a pergunta da Central confirmou
    from app.models import Pendencia, RegraAprendida
    db = _db()
    db.add(Pendencia(entidade_id=eid, tipo="parceiro_continua", chave=f"PORTO|{_nome_chave('JC TESTE BOMBAS')}",
                     titulo="JC é de RAMON?", status="resolvida", contexto={"ids": [mensal.id]},
                     resposta={"opcao": f"p:{pid}", "valores": {}, "sempre": True}))
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert len(_db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid,
                                                           RepasseParceiro.situacao == "pendente")).all()) == 1
    regra = _db().scalars(select(RegraAprendida).where(RegraAprendida.tipo == "parceiro_continua")).one()
    assert client.patch(f"/api/entidades/{eid}/aprendizado/a:{regra.id}", json={"ativa": False}).status_code == 200
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert not _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid,
                                                           RepasseParceiro.situacao == "pendente")).all()


def _conta_paga(client, eid, desc, valor, d, pagar=True):
    base = f"/api/entidades/{eid}/titulos"
    t = client.post(base, json={"tipo": "pagar", "descricao": desc, "valor": valor, "vencimento": d.isoformat()}).json()[0]
    if pagar:
        client.post(f"{base}/{t['id']}/baixar", json={"data": d.isoformat(), "valor": valor})
    return t["id"]


def test_data_de_pagamento_antes_da_comissao_volta_a_pendente_e_conta_acha_as_certas(client, corretora):
    """TRUST: a planilha pôs DATA PAG 09/10 na SARAH de 10/11; a conta de 09/10 fecha com as de setembro."""
    eid = corretora["id"]
    hoje = RECENTE
    pid = _parceiro(client, eid, nome="Truste Teste", pct=0.5)
    d_pg = hoje - timedelta(days=60)
    db = _db()
    _hist(db, eid, pid, "ALEX", d_pg - timedelta(days=30), "400", "199.89", "quitado", d_pg)
    _hist(db, eid, pid, "ANTONIO", d_pg - timedelta(days=20), "300", "151.32", "pendente")
    _hist(db, eid, pid, "NILSON", d_pg - timedelta(days=15), "20", "9.97", "pendente")
    _hist(db, eid, pid, "SARAH", hoje - timedelta(days=28), "144.50", "61.41", "quitado", d_pg)
    db.commit()
    tid = _conta_paga(client, eid, "PARCEIRA TRUSTE TESTE SETEMBRO", "361.18", d_pg)
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = {r.cliente: r for r in _db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid))}
    assert {k for k, r in rs.items() if r.titulo_id == tid} == {"ALEX", "ANTONIO", "NILSON"}
    assert rs["SARAH"].situacao == "pendente" and rs["SARAH"].pago_em is None


def test_repasse_pago_em_duas_contas_fica_metade_pendente(client, corretora):
    """MUNDIAL CENTER: planilha diz quitado R$ 3.412,16, mas só a conta '1/2' (R$ 1.706,08) foi paga; a '2/2' está
    em aberto: metade fica pendente até ela ser paga."""
    eid = corretora["id"]
    hoje = RECENTE
    pid = _parceiro(client, eid, nome="Truste Teste", pct=0.5)
    d = hoje - timedelta(days=50)
    db = _db()
    _hist(db, eid, pid, "MUNDIAL CENTER ATACADISTA SA", d, "8028.60", "3412.16", "quitado", d + timedelta(days=30))
    db.commit()
    t1 = _conta_paga(client, eid, "PARCEIRA TRUSTE TESTE OUTUBRO MUNDIAL CENTER 1/2", "1706.08", d + timedelta(days=30))
    t2 = _conta_paga(client, eid, "PARCEIRA TRUSTE TESTE OUTUBRO MUNDIAL CENTER 2/2", "1706.08", hoje, pagar=False)
    for _ in range(2):  # idempotente
        client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
        rs = sorted(_db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid)), key=lambda r: r.id)
        assert [(r.valor, r.situacao, r.titulo_id) for r in rs] == [
            (Decimal("1706.08"), "quitado", t1), (Decimal("1706.08"), "pendente", None)]
    client.post(f"/api/entidades/{eid}/titulos/{t2}/baixar", json={"data": hoje.isoformat(), "valor": "1706.08"})
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    rs = sorted(_db().scalars(select(RepasseParceiro).where(RepasseParceiro.parceiro_id == pid)), key=lambda r: r.id)
    assert [(r.situacao, r.titulo_id) for r in rs] == [("quitado", t1), ("quitado", t2)]


def test_estorno_de_outra_apolice_nao_pergunta_se_e_do_parceiro(client, corretora):
    """MUNDIAL CENTER: a comissão da TRUST é da apólice da renovação; o estorno de -118,59 é da apólice anterior
    (endosso de maio, sem parceiro): não é continuação do seguro da TRUST."""
    from app.models import Pendencia

    eid = corretora["id"]
    hoje = RECENTE
    _parceiro(client, eid, nome="Truste Teste", pct=0.5)
    db = _db()
    _com(db, eid, "MUNDIAL TESTE", "8028.60", "TRUSTE TESTE", data=hoje - timedelta(days=20), h="m1").apolice = "310920260922979"
    _com(db, eid, "MUNDIAL TESTE", "-118.59", None, data=hoje - timedelta(days=10), h="m2").apolice = "310920250894603"
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert not _db().scalars(select(Pendencia).where(Pendencia.tipo == "parceiro_continua")).all()
    # mesma apólice: pergunta
    db = _db()
    _com(db, eid, "MUNDIAL TESTE", "-50.00", None, data=hoje - timedelta(days=5), h="m3").apolice = "310920260922979"
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    p = _db().scalars(select(Pendencia).where(Pendencia.tipo == "parceiro_continua")).one()
    assert len(p.contexto["ids"]) == 1


def test_reembolso_ao_parceiro_e_repasse_integral_nao_ficam_sem_repasse(client, corretora):
    """SARAH: fone do escritório (Materiais de Escritório) pago a ela é reembolso, não repasse. ALEF: a seguradora
    pagou à corretora a parte dele e ela repassou o valor inteiro: lançamento avulso pago por essa conta."""
    from app.models import Categoria, Contraparte, GrupoDRE, Parceiro, Titulo

    eid = corretora["id"]
    d = RECENTE - timedelta(days=20)
    sarah = _parceiro(client, eid, nome="Sarah Teste", pct=0.5)
    alef = _parceiro(client, eid, nome="Alef Teste", pct=0.7)
    db = _db()
    cp = Contraparte(entidade_id=eid, nome="SARAH TESTE DA SILVA")
    cat = Categoria(entidade_id=eid, nome="Materiais de Escritório", grupo_dre=GrupoDRE.DESPESAS_ADMINISTRATIVAS)
    db.add_all([cp, cat])
    db.commit()
    db.get(Parceiro, sarah).contraparte_id = cp.id  # contraparte aprendida pelos repasses dela
    db.commit()
    fone = _conta_paga(client, eid, "FONE ESCRITORIO", "50.00", d)
    t = db.get(Titulo, fone)
    db.refresh(t)
    t.categoria_id, t.contraparte_id = cat.id, cp.id
    db.commit()
    integral = _conta_paga(client, eid, "PARCEIRO ALEF TESTE 70% ADESÃO PAGA PARA A CONTA ERRADA", "1874.56", d)
    r1 = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    r2 = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()  # de novo: não duplica
    for r in (r1, r2):
        assert not r["pagamentos"]["sobras"], r["pagamentos"]["sobras"]
    rs = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.titulo_id.in_([fone, integral]))).all()
    assert [(x.parceiro_id, x.valor, x.situacao, x.tipo) for x in rs] == [(alef, Decimal("1874.56"), "quitado", "avulso")]
    assert "seguradora pagou à corretora" in rs[0].observacao


def test_conta_com_duas_parcelas_da_mesma_cota_e_uma_de_outra(client, corretora):
    """HUGO: R$ 920,83 = parcelas 3 e 4 da AF418 (R$ 212,50) + parcela 2 da I0512 (R$ 495,83)."""
    eid = corretora["id"]
    hugo = _parceiro(client, eid, nome="Hugo Teste", pct=0.7)
    d = RECENTE - timedelta(days=40)
    db = _db()
    for g, cota, cli, v in (("AF418", "234", "ANA COTA", "212.50"), ("I0512", "0211", "MAYRON COTA", "495.83")):
        db.add(AcordoParceiro(entidade_id=eid, parceiro_id=hugo, tipo="mensal", grupo=g, cota=cota, cliente=cli,
                              valor=Decimal(v), inicio=d - timedelta(days=150), meses=12, condicao="calendario", parcela_n=1,
                              pagos=[1, 2, 3, 4, 5], origem="planilha"))
    db.commit()
    tid = _conta_paga(client, eid, "PARCEIRO HUGO TESTE", "920.83", d)
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    assert not r["pagamentos"]["sobras"], r["pagamentos"]["sobras"]
    rs = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.titulo_id == tid)).all()
    assert sorted(x.valor for x in rs) == [Decimal("212.50"), Decimal("212.50"), Decimal("495.83")]
    assert sorted(x.seq for x in rs if x.cliente == "ANA COTA") == [4, 5]  # as últimas pagas da cota, em ordem de data


def test_pagamento_antes_do_historico_do_parceiro_vira_historico(client, corretora):
    """LORENA/RAMON/TRUST/ANDREZA: pago antes do 1º pagamento registrado na planilha = comissão de antes do histórico,
    fica no histórico sem ligar à base. Perto de um pagamento da planilha ainda sem conta: continua para conferir."""
    eid = corretora["id"]
    lorena = _parceiro(client, eid, nome="Lorena Teste", pct=0.4)
    fabi = _parceiro(client, eid, nome="Fabi Teste", pct=0.7)
    ini = RECENTE - timedelta(days=30)
    db = _db()
    _hist(db, eid, lorena, "CLIENTE L", ini - timedelta(days=10), "100", "40", "quitado", ini)
    _hist(db, eid, fabi, "CLIENTE F", ini - timedelta(days=10), "1000", "700", "quitado", ini)
    db.commit()
    antes = _conta_paga(client, eid, "PARCEIRA LORENA TESTE", "120.76", ini - timedelta(days=70))
    perto = _conta_paga(client, eid, "PARCEIRA FABI TESTE", "500.00", ini - timedelta(days=11))  # FABI: 09/01 x 20/01
    r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
    assert [s["titulo_id"] for s in r["pagamentos"]["sobras"]] == [perto]
    [h] = _db().scalars(select(RepasseParceiro).where(RepasseParceiro.titulo_id == antes)).all()
    assert (h.parceiro_id, h.valor, h.situacao, h.tipo) == (lorena, Decimal("120.76"), "quitado", "avulso")
    assert "anteriores ao histórico" in h.observacao


def test_pago_a_menos_no_dia_e_completado_depois(client, corretora):
    """FABI: a planilha marca ADILSON + GEYSON (R$ 205,35) pagos em 06/11 e a conta foi R$ 200 (adiantamento); em 13/11
    pagou R$ 2,56 a mais e o resto veio na linha DIFERENÇA DE PAGAMENTO. Nada fica sem repasse; diferença grande fica."""
    eid = corretora["id"]
    beto = _parceiro(client, eid, nome="Beto Ficticio")
    d1, d2 = RECENTE - timedelta(days=7), RECENTE
    db = _db()
    for cli, v, pg in (("CLIENTE UM", "113.35", d1), ("CLIENTE DOIS", "92.00", d1), ("CLIENTE TRES", "326.44", d2),
                       ("CLIENTE QUATRO", "100.00", d2 - timedelta(days=3))):
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=beto, data=d1 - timedelta(days=20), cliente=cli, tipo="comissao",
                               origem="planilha", manual=True, valor=Decimal(v), situacao="quitado", pago_em=pg))
    db.commit()
    base = f"/api/entidades/{eid}/titulos"
    ids = {}
    for nome, v, d in (("um", "200", d1), ("dois", "329", d2), ("tres", "80", d2 - timedelta(days=3))):
        t = client.post(base, json={"tipo": "pagar", "descricao": "PARCEIRO BETO FICTICIO", "valor": v,
                                    "vencimento": d.isoformat()}).json()[0]
        client.post(f"{base}/{t['id']}/baixar", json={"data": d.isoformat(), "valor": v})
        ids[nome] = t["id"]
    for _ in range(2):
        s = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()["pagamentos"]["sobras"]
        assert [x["titulo_id"] for x in s] == [ids["tres"]]  # a de R$ 80 continua para conferir
        rs = {x.cliente: x.titulo_id for x in _db().scalars(select(RepasseParceiro))}
        assert rs["CLIENTE UM"] == rs["CLIENTE DOIS"] == ids["um"] and rs["CLIENTE TRES"] == ids["dois"]
        assert rs["CLIENTE QUATRO"] is None  # R$ 80 por R$ 100: diferença grande demais, não liga


def test_parceiro_inativo_nao_recebe_mais_e_nao_vira_sem_cadastro(client, corretora):
    """RAMON abriu a própria corretora: desmarcado 'Ativo', as comissões com o nome dele são 100% da corretora (o
    pendente sai e não aparece em 'sem cadastro'); o histórico pago continua."""
    eid = corretora["id"]
    pid = _parceiro(client, eid, nome="Ramon Teste", pct=0.5)
    db = _db()
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=pid, data=RECENTE - timedelta(days=90), cliente="CLIENTE PAGO",
                           tipo="comissao", origem="planilha", manual=True, valor=Decimal("100"), situacao="quitado",
                           pago_em=RECENTE - timedelta(days=80)))
    _com(db, eid, "CLIENTE NOVO", "85.15", "RAMON TESTE", data=RECENTE - timedelta(days=5))
    db.commit()
    client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
    assert _db().scalars(select(RepasseParceiro).where(RepasseParceiro.situacao == "pendente")).one().cliente == "CLIENTE NOVO"
    assert client.put(f"/api/entidades/{eid}/parceiros/{pid}", json={"nome": "Ramon Teste", "pct": 0.5, "ativo": False}).status_code == 200
    for _ in range(2):
        r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
        assert r["sem_cadastro"] == []
        rs = _db().scalars(select(RepasseParceiro)).all()
        assert [(x.cliente, x.situacao) for x in rs] == [("CLIENTE PAGO", "quitado")]


def test_cota_paga_so_depois_do_mes_e_na_conta_do_dia_da_planilha(client, corretora):
    """GISELE: a planilha dá agosto, setembro e outubro pagos em 23/09, mas só há 2 contas nesse dia; o parceiro só
    recebe depois que a corretora recebe: outubro volta a pendente. Versão anterior ligou julho (pago em 27/07) à conta
    de 30/06 e criou parcela pela conta de 23/09: cada mês volta para a conta do dia que a planilha diz."""
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    a = AcordoParceiro(entidade_id=eid, parceiro_id=nina, tipo="mensal", grupo="I0999", cota="136", cliente="CLIENTE COTA",
                       valor=Decimal("85"), inicio=date(2026, 6, 1), meses=12, condicao="calendario", parcela_n=1,
                       pagos=[1, 2, 3, 4], origem="planilha", ativo=True)
    db.add(a)
    linhas = {}
    for mes, pg in ((7, date(2026, 7, 27)), (8, date(2026, 9, 23)), (9, date(2026, 9, 23)), (10, date(2026, 9, 23))):
        linhas[mes] = RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=date(2026, mes, 1), cliente="CLIENTE COTA",
                                      tipo="comissao", ramo="CONSÓRCIO", origem="planilha", manual=True, parcela="I0999/136",
                                      valor=Decimal("85"), situacao="quitado", pago_em=pg)
        db.add(linhas[mes])
    db.commit()
    c = {d: _conta_paga(client, eid, "PARCEIRA NINA TESTE COTA", "85", d)
         for d in (date(2026, 6, 30), date(2026, 7, 27))}
    c1, c2 = (_conta_paga(client, eid, "PARCEIRA NINA TESTE COTA", "85", date(2026, 9, 23)) for _ in range(2))
    db = _db()  # como a versão anterior deixou: julho na conta de 30/06 e uma parcela criada pela 2ª conta de 23/09
    db.get(RepasseParceiro, linhas[7].id).titulo_id = c[date(2026, 6, 30)]
    db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, acordo_id=a.id, tipo="mensal", origem="conta", manual=True,
                           cliente="CLIENTE COTA", data=date(2026, 9, 23), valor=Decimal("85"), situacao="quitado",
                           pago_em=date(2026, 9, 23), titulo_id=c2, pago_auto=True))
    db.commit()
    for _ in range(2):
        r = client.post(f"/api/entidades/{eid}/parceiros/sincronizar").json()
        assert r["pagamentos"]["sobras"] == []
        db = _db()
        pl = {x.data.month: (x.situacao, x.titulo_id) for x in db.scalars(select(RepasseParceiro).where(
            RepasseParceiro.origem == "planilha"))}
        assert pl[7] == ("quitado", c[date(2026, 7, 27)])
        assert {pl[8], pl[9]} == {("quitado", c1), ("quitado", c2)}
        assert pl[10][0] == "pendente" and pl[10][1] is None  # outubro não é pago em setembro
        contas = [x.titulo_id for x in db.scalars(select(RepasseParceiro).where(RepasseParceiro.origem == "conta"))]
        # cada linha mostra a parcela que está sendo paga (4 pagas: 30/06 → 1ª, julho → 2ª, agosto/setembro → 3ª e 4ª)
        rot = {x.data.month: x.parcela for x in db.scalars(select(RepasseParceiro).where(RepasseParceiro.situacao == "quitado"))}
        assert rot == {6: "I0999/136 · 1ª/12 · pago pela conta", 7: "I0999/136 · 2ª/12", 8: "I0999/136 · 3ª/12",
                       9: "I0999/136 · 4ª/12"}
        assert contas == [c[date(2026, 6, 30)]], [(x.id, x.titulo_id, x.seq, x.parcela, x.data) for x in db.scalars(select(RepasseParceiro).where(RepasseParceiro.origem == "conta"))]  # a de 30/06 é a parcela anterior à planilha; a de 23/09 não conta duas vezes


def test_parcela_em_aberto_fica_no_mes_do_extrato(client, corretora):
    """GISELE: a planilha repete a parcela em aberto em outubro e novembro; a 11ª só veio no extrato de 24/11: a linha
    em aberto é a de novembro (a de outubro é a repetida). Sem extrato no mês, vale a mais antiga."""
    eid = corretora["id"]
    nina = _parceiro(client, eid, nome="Nina Teste")
    db = _db()
    for n, d in ((1, date(2026, 9, 10)), (2, date(2026, 11, 24))):
        _cota(db, eid, n, d, parceiro=None)
    db = _db()
    db.add(AcordoParceiro(entidade_id=eid, parceiro_id=nina, tipo="mensal", grupo="I0999", cota="136", cliente="CLIENTE COTA",
                          valor=Decimal("85"), inicio=date(2026, 9, 1), meses=3, condicao="calendario", parcela_n=1,
                          pagos=[1], origem="planilha", ativo=True))
    for d in (date(2026, 10, 1), date(2026, 11, 1)):
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=nina, data=d, cliente="CLIENTE COTA", tipo="comissao", ramo="CONSÓRCIO",
                               origem="planilha", manual=True, valor=Decimal("85"), situacao="pendente"))
    db.commit()
    for _ in range(2):
        client.post(f"/api/entidades/{eid}/parceiros/sincronizar")
        rs = {x.data.month: (x.situacao, x.seq) for x in _db().scalars(select(RepasseParceiro).where(
            RepasseParceiro.origem == "planilha"))}
        assert rs == {10: ("sem_repasse", None), 11: ("pendente", 2)}
        assert _db().scalars(select(RepasseParceiro).where(RepasseParceiro.situacao == "pendente")).one().parcela == "I0999/136 · 2ª/3"
