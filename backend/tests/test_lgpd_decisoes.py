"""Grupos de acesso (somente leitura), auditoria, CPF cifrado, direitos do titular e Central de decisões."""

import json
from pathlib import Path

from sqlalchemy import text

from app.db import get_db
from app.main import app
from tests.test_extratos_seguradoras import PORTO
from tests.test_fechamento_previsao import _sulamerica

OFX = (Path(__file__).parent / "fixtures" / "itau_sgml.ofx").read_bytes()


def _db():
    return next(app.dependency_overrides[get_db]())


def _login(client, email, senha):
    tok = client.post("/api/auth/login", data={"username": email, "password": senha}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def _leitor(client, eid, areas, todas=False):
    g = client.post("/api/admin/grupos", json={"nome": "Diretoria", "areas": areas, "todas_entidades": todas,
                                               "entidades": [] if todas else [eid]}).json()
    u = client.post("/api/admin/usuarios", json={"nome": "Diretor", "email": "dir@finbpo.dev", "senha": "Diretoria2026",
                                                 "papel": "leitor", "grupo_id": g["id"]})
    assert u.status_code == 201, u.text
    return _login(client, "dir@finbpo.dev", "Diretoria2026")


def test_leitor_so_ve_o_liberado_e_nao_altera(client, corretora):
    eid = corretora["id"]
    outra = client.post("/api/entidades", json={"tipo": "PJ", "segmento": "clinica", "nome": "Clínica"}).json()["id"]
    fraca = client.post("/api/admin/usuarios", json={"nome": "X", "email": "x@finbpo.dev", "senha": "curta", "papel": "admin"})
    assert fraca.status_code == 422
    h = _leitor(client, eid, ["comissoes", "previsao"])

    eu = client.get("/api/auth/eu", headers=h).json()
    assert eu["somente_leitura"] and eu["areas"] == ["comissoes", "previsao"] and eu["grupo"] == "Diretoria"
    assert [e["id"] for e in client.get("/api/entidades", headers=h).json()] == [eid]  # só a empresa liberada
    assert client.get(f"/api/entidades/{eid}/comissoes", headers=h).status_code == 200
    assert client.get(f"/api/entidades/{eid}/comissoes/previsao", headers=h).status_code == 200
    assert client.get(f"/api/entidades/{eid}/titulos?tipo=pagar", headers=h).status_code == 403  # área não liberada
    assert client.get(f"/api/entidades/{outra}/comissoes", headers=h).status_code == 403  # empresa não liberada
    r = client.post(f"/api/entidades/{eid}/extratos-comissao/importar", headers=h, files=[("arquivos", ("p.do", b"x"))])
    assert r.status_code == 403 and "consulta" in r.json()["detail"]
    assert client.patch(f"/api/entidades/{eid}", headers=h, json={"nome": "hack"}).status_code == 403
    assert client.get("/api/admin/usuarios", headers=h).status_code == 403
    assert client.post("/api/auth/usuarios", headers=h, json={"nome": "a", "email": "a@b.dev", "senha": "12345678"}).status_code == 403

    # auditoria: login, leituras do leitor e a tentativa negada
    ev = client.get("/api/admin/auditoria").json()
    acoes = {(e["acao"], e["caminho"], e["status"]) for e in ev}
    assert ("login", "/api/auth/login", 200) in acoes
    assert ("leitura", f"/api/entidades/{eid}/comissoes", 200) in acoes
    assert ("criacao", f"/api/entidades/{eid}/extratos-comissao/importar", 403) in acoes
    assert all("busca" not in e["caminho"] for e in ev)


def test_cpf_cifrado_e_direitos_do_titular(client):
    pf = client.post("/api/entidades", json={"tipo": "PF", "segmento": "pf", "nome": "Fulano", "documento": "529.982.247-25"})
    assert pf.status_code == 201 and pf.json()["documento"] == "52998224725"
    db = _db()
    bruto = db.execute(text("SELECT documento FROM entidade WHERE id = :i"), {"i": pf.json()["id"]}).scalar()
    assert bruto.startswith("c1:") and "52998224725" not in bruto  # em repouso, cifrado
    dup = client.post("/api/entidades", json={"tipo": "PF", "segmento": "pf", "nome": "B", "documento": "52998224725"})
    assert dup.status_code == 409  # busca por igualdade continua funcionando

    eid = pf.json()["id"]
    db.execute(text("INSERT INTO contraparte (entidade_id, nome, documento) VALUES (:e, 'MARIA DA SILVA', :d)"),
               {"e": eid, "d": __import__("app.cripto", fromlist=["cifrar"]).cifrar("11144477735")})
    db.commit()
    achado = client.get("/api/admin/privacidade/titular?busca=111.444.777-35").json()
    assert achado["ocorrencias"]["contrapartes"] == 1 and achado["amostra"]["contrapartes"][0]["nome"] == "MARIA DA SILVA"
    exp = client.get("/api/admin/privacidade/titular/exportar?busca=MARIA DA SILVA").json()
    assert exp["dados"]["contrapartes"][0]["documento"] == "11144477735"
    assert client.post("/api/admin/privacidade/titular/anonimizar", json={"busca": "MARIA DA SILVA"}).status_code == 422
    r = client.post("/api/admin/privacidade/titular/anonimizar", json={"busca": "MARIA DA SILVA", "confirmar": True}).json()
    assert r["registros_anonimizados"] == 1
    assert client.get("/api/admin/privacidade/titular?busca=11144477735").json()["ocorrencias"]["contrapartes"] == 0


def test_mcp_mascara_pessoa_fisica(client, corretora):
    from app.mcp_server import _protegido
    from app.models import Transacao

    t = Transacao(descricao="PIX MARIA DA SILVA 111.444.777-35", contraparte_nome="MARIA DA SILVA", contraparte_documento="11144477735")
    p = _protegido(t)
    assert p["contraparte"] == "M. D. S." and p["contraparte_documento"] == "***.444.777-**"
    assert "MARIA" not in p["descricao"] and "111.444.777-35" not in p["descricao"] and p["pessoa_fisica"]
    emp = _protegido(Transacao(descricao="PIX EMPRESA X", contraparte_nome="EMPRESA X LTDA", contraparte_documento="64927828000172"))
    assert emp["contraparte"] == "EMPRESA X LTDA" and emp["contraparte_documento"] == "64927828000172"


def _responder(client, eid, tipo, opcao, contem="", **kw):
    ps = [p for p in client.get(f"/api/entidades/{eid}/pendencias").json() if p["tipo"] == tipo and contem in p["titulo"]]
    assert ps, f"sem pendência {tipo}"
    r = client.post(f"/api/entidades/{eid}/pendencias/{ps[0]['id']}/responder", json={"opcao": opcao, **kw})
    assert r.status_code == 200, r.text
    return ps[0], r.json()


def test_vinculo_pergunta_uma_vez_e_aprende(client, corretora):
    eid = corretora["id"]
    imp = lambda conteudo: client.post(f"/api/entidades/{eid}/extratos-comissao/importar",  # noqa: E731
                                       files=[("arquivos", ("p.do", conteudo.encode("cp1252")))]).json()
    imp(PORTO)
    p, _ = _responder(client, eid, "vinculo", "informar", contem="FULANO", valores={"origem": "Kette", "produtor": "Giovanna"}, sempre=True)
    assert "FULANO DE TAL" in p["titulo"]
    com = {c["cliente"]: c for c in client.get(f"/api/entidades/{eid}/comissoes?mes=2026-11").json()}
    assert (com["FULANO DE TAL"]["origem"], com["FULANO DE TAL"]["produtor"]) == ("KETTE", "GIOVANNA")
    assert "SEM VÍNCULO" not in (com["FULANO DE TAL"]["observacao"] or "")

    # outro extrato do mesmo cliente: resolvido sozinho pela regra aprendida, sem nova pergunta
    outro = PORTO.replace("Pagamento:</td><td>123", "Pagamento:</td><td>124").replace("17/11/2026", "18/11/2026")
    r = imp(outro)
    assert "FULANO DE TAL (111222)" not in r[0]["sem_vinculo"]
    abertas = [p for p in client.get(f"/api/entidades/{eid}/pendencias").json() if p["tipo"] == "vinculo"]
    assert all("FULANO" not in p["titulo"] for p in abertas)

    aprendido = client.get(f"/api/entidades/{eid}/aprendizado").json()
    assert any(a["tipo"] == "Comissão sem origem/produtor/parceiro" and "FULANO" in a["descricao"] for a in aprendido)
    res = client.get(f"/api/entidades/{eid}/pendencias/resumo").json()
    assert res["perguntas_no_mes"] >= 1 and "automatico_pct" in res


def test_ofx_gera_perguntas_e_concilia_comissao(client, corretora):
    eid = corretora["id"]
    # extrato da SulAmérica com líquido R$ 4.500,00 (crédito do OFX em 05/10)
    r = client.post(f"/api/entidades/{eid}/extratos-comissao/importar",
                    files=[("arquivos", ("s.txt", _sulamerica("36900001", "03/10/2026", [("EMPRESA X", "304494600", 1, 4500)])))]).json()
    assert r[0]["gravadas"] == 1
    imp = client.post(f"/api/entidades/{eid}/ofx/importar", files={"arquivo": ("e.ofx", OFX)}).json()
    assert imp["total_novas"] > 0
    ext = client.get(f"/api/entidades/{eid}/extratos-comissao").json()[0]
    assert ext["situacao"] == "RECEBIDO" and ext["recebido_em"] == "2026-10-05"  # crédito casado com o extrato

    cats = {c["nome"]: c["id"] for c in client.get(f"/api/entidades/{eid}/categorias").json()}
    p, _ = _responder(client, eid, "categoria", "outra", contem="TARIFA", valores={"categoria_id": cats["Tarifas bancárias"]}, sempre=True)
    assert "TARIFA" in p["titulo"]
    lanc = [t for t in client.get(f"/api/entidades/{eid}/transacoes").json() if "TARIFA" in t["descricao"]]
    assert lanc and all(t["categoria_id"] == cats["Tarifas bancárias"] for t in lanc)
    regras = client.get(f"/api/entidades/{eid}/regras").json()
    assert any((r["padrao"] or "").upper().startswith("TARIFA") for r in regras)  # próximas tarifas: automático


def test_pasta_importa_ofx_e_pergunta_arquivo_desconhecido(client, corretora, tmp_path, monkeypatch):
    from app.config import settings

    eid = corretora["id"]
    monkeypatch.setattr(settings, "extratos_pasta", str(tmp_path))
    monkeypatch.setattr(settings, "extratos_entidade_id", eid)
    (tmp_path / "extrato_sicoob.ofx").write_bytes(OFX)
    (tmp_path / "boleto_123.pdf").write_bytes(b"%PDF-1.4 nada")
    st = client.post(f"/api/entidades/{eid}/pasta/varrer").json()
    sit = {a["nome"]: a for a in st["arquivos"]}
    assert sit["extrato_sicoob.ofx"]["situacao"] == "importado" and "conta criada" in sit["extrato_sicoob.ofx"]["extratos"]
    con = client.get(f"/api/entidades/{eid}/conexoes-bancarias").json()
    assert con[0]["provedor"] == "ofx_pasta" and con[0]["lido_ate"] == "2026-10-31"
    _responder(client, eid, "arquivo", "ignorar")
    (tmp_path / "boleto_456.pdf").write_bytes(b"%PDF-1.4 outro")
    client.post(f"/api/entidades/{eid}/pasta/varrer")
    assert not [p for p in client.get(f"/api/entidades/{eid}/pendencias").json() if p["tipo"] == "arquivo"]  # aprendeu
    assert json.dumps(st)  # serializável


def test_pergunta_de_categoria_mostra_entrada_e_lancamentos(client, corretora):
    import hashlib
    from datetime import date, timedelta
    from decimal import Decimal

    from app.models import ContaFinanceira, OrigemTransacao, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
    db.add(conta)
    db.flush()
    hoje = date.today()
    for i, (cod, v) in enumerate((("T1104241262", "616.03"), ("T1105056263", "60.14"))):
        db.add(Transacao(conta_id=conta.id, data=hoje - timedelta(days=i), valor=Decimal(v), origem=OrigemTransacao.OFX,
                         descricao="BRADESCO AUTO RE CIA SEGUROS 92. CRÉD.TED-STR",
                         complemento=f"CODIGO TED: {cod} 92.682.038/0001-00", hash=hashlib.sha256(cod.encode()).hexdigest()))
    db.commit()
    decisoes.gerar_categorias(db, eid)
    ps = [p for p in client.get(f"/api/entidades/{eid}/pendencias").json() if p["tipo"] == "categoria"]
    assert len(ps) == 1  # os dois TEDs da mesma seguradora numa pergunta só (pelo CNPJ), não um por código de TED
    p = ps[0]
    assert p["titulo"].startswith("Entrada de R$ 676,17: BRADESCO AUTO RE") and "92.682.038/0001-00" in p["titulo"]
    assert p["contexto"]["sinal"] == "+" and len(p["lancamentos"]) == 2 and "+ R$ 616,03" in p["lancamentos"][-1]


def test_credito_de_seguradora_lista_extratos_e_aprende(client, corretora):
    import hashlib
    from datetime import date
    from decimal import Decimal

    from app.models import ContaFinanceira, ExtratoComissao, OrigemTransacao, TipoConta, Transacao

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
    db.add(conta)
    db.flush()
    e1 = ExtratoComissao(entidade_id=eid, codigo="AKAD-1", seguradora="AKAD", data=date(2026, 11, 28), bruto=Decimal("150"),
                         iss=Decimal("4.25"), liquido=Decimal("145.75"))
    e2 = ExtratoComissao(entidade_id=eid, codigo="TOKIO-1", seguradora="TOKIO", data=date(2026, 11, 28), bruto=Decimal("170"),
                         iss=Decimal("4.15"), liquido=Decimal("165.85"))
    t = Transacao(conta_id=conta.id, data=date(2026, 11, 30), valor=Decimal("145.75"), origem=OrigemTransacao.OFX,
                  descricao="AKAD SEGUROS S A 14.868.712 0001 CRÉD.TED-STR", complemento="CODIGO TED: T1110666429 14.868.712/0001-31",
                  hash=hashlib.sha256(b"akad").hexdigest())
    db.add_all([e1, e2, t])
    db.commit()
    r = client.get(f"/api/entidades/{eid}/conciliacao/{t.id}/extratos-comissao").json()
    assert r["seguradora"] == "AKAD" and r["sugestao"] == [e1.id] and r["extratos"][0]["codigo"] == "AKAD-1"
    ok = client.post(f"/api/entidades/{eid}/conciliacao/receber-extratos", json={"transacao_id": t.id, "extrato_ids": [e1.id]})
    assert ok.status_code == 200
    db2 = _db()
    assert db2.get(ExtratoComissao, e1.id).recebido_valor == Decimal("145.75") and db2.get(Transacao, t.id).conciliada


def test_credito_cnu_pelo_cnpj_sem_perguntar_pagador(client, corretora):
    import hashlib
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from app.models import ContaFinanceira, ExtratoComissao, OrigemTransacao, Pendencia, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
    db.add(conta)
    db.flush()
    db.add(ExtratoComissao(entidade_id=eid, codigo="TOKIO-1", seguradora="TOKIO", data=date(2026, 11, 20), bruto=Decimal("9"),
                           iss=Decimal("0"), liquido=Decimal("9")))
    t = Transacao(conta_id=conta.id, data=date(2026, 11, 27), valor=Decimal("820.01"), origem=OrigemTransacao.OFX,
                  descricao="UNIMED CNU COOPERATIVA CENTR 02. CRÉD.TED-STR",
                  complemento="CRÉD.TED-STR UNIMED CNU COOPERATIVA CENTR 02.812.468 0001-06 CODIGO TED: T1110361302",
                  contraparte_nome="UNIMED CNU COOPERATIVA CENTR", contraparte_documento="02812468000106",
                  hash=hashlib.sha256(b"cnu").hexdigest())
    db.add(t)
    db.commit()
    decisoes.conciliar_receber(db, eid)  # extrato da CNU ainda não importado: já reconhece a CNU, sem perguntar o pagador
    assert db.scalar(select(Pendencia).where(Pendencia.entidade_id == eid, Pendencia.tipo == "pagador")) is None
    db.add(ExtratoComissao(entidade_id=eid, codigo="CNU-27112026", seguradora="CNU", data=date(2026, 11, 27), bruto=Decimal("820.01"),
                           iss=Decimal("0"), liquido=Decimal("820.01")))
    db.commit()
    r = decisoes.conciliar_receber(db, eid)  # extrato chegou: concilia pelo CNPJ
    assert r["conciliados"] == 1



def test_pergunta_pagador_antiga_de_seguradora_conhecida_sai_da_central(client, corretora):
    import hashlib
    from datetime import date
    from decimal import Decimal

    from app.models import ContaFinanceira, OrigemTransacao, Pendencia, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()
    t = Transacao(conta_id=conta.id, data=date(2026, 11, 24), valor=Decimal("194.83"), origem=OrigemTransacao.OFX,
                  descricao="PIX RECEBIDO - OUTRA IF", contraparte_nome="Mapfre Seguros Gerais S a",
                  hash=hashlib.sha256(b"mapfre").hexdigest())
    db.add(t)
    db.flush()
    p = decisoes.perguntar(db, eid, "pagador", "nome:MAPFRE SEGUROS GERAIS S A", "De quem?", "", {"ids": [t.id]},
                           [{"id": "nao", "rotulo": "Não"}])
    db.commit()
    decisoes.conciliar_receber(db, eid)  # versão antiga criou a pergunta; agora a MAPFRE é reconhecida pelo nome
    db.refresh(p)
    assert p.status == "resolvida"


def test_revalidar_fecha_perguntas_sem_sentido(client, corretora):
    import hashlib
    from datetime import date
    from decimal import Decimal

    from app.models import Comissao, ContaFinanceira, OrigemTransacao, TipoConta, Transacao
    from app.services import decisoes
    from app.services.revalidar import revalidar

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()
    t = Transacao(conta_id=conta.id, data=date(2026, 11, 24), valor=Decimal("10"), origem=OrigemTransacao.OFX,
                  descricao="CREDITO X", conciliada=True, hash=hashlib.sha256(b"rv1").hexdigest())
    c = Comissao(entidade_id=eid, data=date(2026, 11, 24), seguradora="TOKIO", ramo="?", cliente="FULANO TESTE",
                 bruta=Decimal("1"), liquida=Decimal("1"), hash=hashlib.sha256(b"rv2").hexdigest())
    db.add_all([t, c])
    db.flush()
    p1 = decisoes.perguntar(db, eid, "credito_sem_extrato", f"tr:{t.id}", "x", "", {"ids": [t.id]}, [])
    p2 = decisoes.perguntar(db, eid, "ramo", "k-ramo", "x", "", {"ids": [c.id]}, [])
    p3 = decisoes.perguntar(db, eid, "vinculo", "k-vinc", "x", "", {"ids": [999999]}, [])
    p4 = decisoes.perguntar(db, eid, "ramo", "k-ramo2", "x", "", {"ids": [c.id]}, [])
    decisoes.aprender(db, eid, "ramo", "k-ramo2", "teste", {"ramo": "AUTO"}, None)
    db.commit()
    assert revalidar(db, eid) == 3
    for p in (p1, p2, p3, p4):
        db.refresh(p)
    assert (p1.status, p2.status, p3.status, p4.status) == ("resolvida", "aberta", "resolvida", "resolvida")
    db.refresh(c)
    assert c.ramo == "AUTO"


def test_iss_fora_do_extrato_pergunta_aprende_e_confere(client, corretora):
    import hashlib
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from app.models import Comissao, ContaFinanceira, ExtratoComissao, OrigemTransacao, Pendencia, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()

    def extrato(cod, dt, bruto):
        e = ExtratoComissao(entidade_id=eid, codigo=cod, seguradora="MAG", data=dt, bruto=Decimal(bruto), iss=Decimal("0"),
                            liquido=Decimal(bruto))
        db.add(e)
        db.flush()
        for v in (Decimal(bruto) * Decimal("0.4"), Decimal(bruto) * Decimal("0.6")):
            db.add(Comissao(entidade_id=eid, extrato_id=e.id, data=dt, seguradora="MAG", ramo="VIDA", cliente="FULANO",
                            bruta=v.quantize(Decimal("0.01")), liquida=v.quantize(Decimal("0.01")), hash=hashlib.sha256(f"{cod}{v}".encode()).hexdigest()))
        return e

    def credito(dt, valor, h):
        t = Transacao(conta_id=conta.id, data=dt, valor=Decimal(valor), origem=OrigemTransacao.OFX, descricao="TED",
                      contraparte_nome="Mongeral Aegon Seguros e Previdencia S a", hash=hashlib.sha256(h).hexdigest())
        db.add(t)
        return t

    e1 = extrato("MAG-30112026", date(2026, 11, 30), "453.86")
    t1 = credito(date(2026, 11, 30), "441.52", b"m1")
    db.commit()
    decisoes.conciliar_receber(db, eid)
    p = db.scalar(select(Pendencia).where(Pendencia.tipo == "credito_sem_extrato", Pendencia.status == "aberta"))
    assert p.opcoes[0]["id"] == f"iss:{e1.id}" and "12.34" in p.opcoes[0]["rotulo"]
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": f"iss:{e1.id}", "sempre": True})
    assert r.status_code == 200, r.text
    db.expire_all()
    e1 = db.get(ExtratoComissao, e1.id)
    assert e1.iss == Decimal("12.34") and e1.liquido == Decimal("441.52") and e1.recebido_valor == Decimal("441.52")
    assert sum(c.liquida for c in db.scalars(select(Comissao).where(Comissao.extrato_id == e1.id))) == Decimal("441.52")
    # próximo mês: mesma alíquota → concilia sozinho, sem perguntar
    e2 = extrato("MAG-30122026", date(2026, 12, 30), "200.00")
    credito(date(2026, 12, 30), str((Decimal("200") * (1 - Decimal("12.34") / Decimal("453.86"))).quantize(Decimal("0.01"))), b"m2")
    db.commit()
    assert decisoes.conciliar_receber(db, eid)["conciliados"] == 1
    db.refresh(e2)
    assert e2.recebido_valor is not None and e2.iss > 0
    # alíquota diferente → pergunta de novo
    extrato("MAG-30012027", date(2027, 1, 30), "300.00")
    credito(date(2027, 1, 30), "280.00", b"m3")
    db.commit()
    decisoes.conciliar_receber(db, eid)
    assert db.scalar(select(Pendencia).where(Pendencia.tipo == "credito_sem_extrato", Pendencia.status == "aberta"))


def test_extrato_pago_em_dois_creditos_e_recebido_so_pela_planilha(client, corretora):
    import hashlib
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from app.models import ContaFinanceira, ExtratoComissao, OrigemTransacao, Pendencia, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()
    # a planilha já marcou como recebido, mas sem o crédito do banco ligado
    e = ExtratoComissao(entidade_id=eid, codigo="BRADESCO-1", seguradora="BRADESCO", data=date(2026, 11, 6), bruto=Decimal("900"),
                        iss=Decimal("46.82"), liquido=Decimal("853.18"), arquivo="planilha", recebido_valor=Decimal("853.18"))
    db.add(e)
    for v, h in (("810.82", b"b1"), ("42.36", b"b2")):
        db.add(Transacao(conta_id=conta.id, data=date(2026, 11, 6), valor=Decimal(v), origem=OrigemTransacao.OFX, descricao="TED",
                         contraparte_nome="BRADESCO SEGUROS", hash=hashlib.sha256(h).hexdigest()))
    db.commit()
    assert decisoes.conciliar_receber(db, eid)["conciliados"] == 1
    db.refresh(e)
    assert e.transacao_id is not None and e.recebido_valor == Decimal("853.18")
    assert all(t.conciliada for t in db.scalars(select(Transacao)))
    assert not db.scalar(select(Pendencia).where(Pendencia.tipo == "credito_sem_extrato", Pendencia.status == "aberta"))


def test_porto_com_debito_portoseg_concilia_pelo_a_pagar(client, corretora):
    """Extrato da Porto importado pela versão anterior com o líquido antes do débito PORTOSEG: o banco recebe o
    "A pagar" (líquido − débito) e concilia."""
    import hashlib
    from datetime import date
    from decimal import Decimal

    from app.models import ContaFinanceira, ExtratoComissao, OrigemTransacao, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()
    ext = ExtratoComissao(entidade_id=eid, codigo="PORTO-1", seguradora="PORTO", data=date(2026, 12, 3), bruto=Decimal("2524.65"),
                          iss=Decimal("0"), liquido=Decimal("2524.65"), debitos=Decimal("-722.50"), arquivo="PORTO.do")
    db.add(ext)
    db.add(Transacao(conta_id=conta.id, data=date(2026, 12, 3), valor=Decimal("1802.15"), origem=OrigemTransacao.OFX,
                     descricao="Pix recebido Porto Seguro Seguro", contraparte_nome="Porto Seguro Seguro Saude S a",
                     hash=hashlib.sha256(b"porto-deb").hexdigest()))
    db.commit()
    assert decisoes.conciliar_receber(db, eid)["conciliados"] == 1
    db.refresh(ext)
    assert (ext.liquido, ext.recebido_valor) == (Decimal("1802.15"), Decimal("1802.15"))


DEMONSTRATIVO_MAG = """DDEEMMOONNSSTTRRAATTIIVVOO DDEE PPAAGGAAMMEENNTTOO DDEE CCOOMMIISSSSÕÕEESS
CCoommppeettêênncciiaa:: NNOOVV--22002266
Nome do Produtor: MONGERAL AEGON SEGUROS E PREVIDENCIA S/A
VALOR BRUTO NOTA FISCAL SEGURO R$ 110,00
VALOR BRUTO NOTA FISCAL PREVIDÊNCIA R$ 10,00
CARTEIRA GRUPAL 98,00 0,00 0,00
CARTEIRA RENDA 12,00 0,00 0,00
TAXA ADMINISTRATIVA VGBL MA 10,00 0,00 0,00
TOTAIS: R$ 120,00 R$ 0,00 R$ 0,00
IRFF - MÊS ANTERIOR: R$ 0,00 TOTAL - IMPOSTOS: R$ 3,00
VALOR LIQUIDO BRUTO: R$ 117,00
"""


def test_demonstrativo_mag_completa_bruto_e_iss_do_mes(client, corretora):
    """O CSV da MAG não traz a taxa VGBL nem o ISS: o demonstrativo do mês (PDF) acerta o total da nota fiscal."""
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from app.models import Comissao, ExtratoComissao
    from app.services import comissoes, decisoes, extratos_seguradoras

    eid = corretora["id"]
    db = _db()
    e1 = ExtratoComissao(entidade_id=eid, codigo="MAG-06112026", seguradora="MAG", data=date(2026, 11, 6),
                         bruto=Decimal("40.00"), iss=Decimal("1.00"), liquido=Decimal("39.00"))
    e2 = ExtratoComissao(entidade_id=eid, codigo="MAG-30112026", seguradora="MAG", data=date(2026, 11, 30),
                         bruto=Decimal("70.00"), iss=Decimal("0"), liquido=Decimal("70.00"))
    db.add_all([e1, e2])
    db.commit()
    lidos = extratos_seguradoras.ler_texto(DEMONSTRATIVO_MAG, "demo.pdf")
    assert lidos[0].resumo_mes and lidos[0].codigo == "MAG-NF-112026" and "110,00" in lidos[0].documento
    comissoes.gravar(db, eid, lidos, "demo.pdf", DEMONSTRATIVO_MAG)
    aj = db.scalar(select(ExtratoComissao).where(ExtratoComissao.codigo == "MAG-NF-112026"))
    assert (aj.bruto, aj.iss, aj.data) == (Decimal("10.00"), Decimal("2.00"), date(2026, 11, 30))
    assert aj.recebido_valor == aj.liquido  # o dinheiro veio nos créditos dos outros extratos
    [c] = db.scalars(select(Comissao).where(Comissao.extrato_id == aj.id)).all()
    assert c.origem == "KETTE" and "TAXA ADMINISTRATIVA" in c.cliente and c.bruta == Decimal("10.00")
    mes = db.scalars(select(ExtratoComissao).where(ExtratoComissao.seguradora == "MAG")).all()
    assert sum(x.bruto for x in mes) == Decimal("120.00") and sum(x.iss for x in mes) == Decimal("3.00")
    # ISS do extrato acertado depois (conciliação): a diferença se refaz; reimportar não duplica
    e2.iss, e2.liquido = Decimal("1.50"), Decimal("68.50")
    db.commit()
    decisoes.conciliar_receber(db, eid)
    comissoes.gravar(db, eid, extratos_seguradoras.ler_texto(DEMONSTRATIVO_MAG, "demo.pdf"), "demo.pdf", DEMONSTRATIVO_MAG)
    db.refresh(aj)
    assert aj.iss == Decimal("0.50") and len(db.scalars(select(Comissao).where(Comissao.extrato_id == aj.id)).all()) == 1
