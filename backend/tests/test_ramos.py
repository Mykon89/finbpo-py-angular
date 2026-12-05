"""Ramo detalhado: RE → Residencial/Empresarial..., AUTO → Automóvel/Frota, pergunta e aprende por apólice."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.db import get_db
from app.main import app
from app.models import Comissao, Pendencia, PropostaFechamento
from app.services import ramos


def _db():
    return next(app.dependency_overrides[get_db]())


def _com(db, eid, cliente, ramo, apolice, seg="PORTO", bruta="100"):
    c = Comissao(entidade_id=eid, data=date(2026, 10, 5), seguradora=seg, ramo=ramo, cliente=cliente, apolice=apolice,
                 bruta=Decimal(bruta), liquida=Decimal(bruta), hash=hashlib.sha256(f"{cliente}{apolice}{bruta}".encode()).hexdigest())
    db.add(c)
    return c


def test_nomes():
    assert ramos.nomear("Residencial") == "Residencial" and ramos.nomear("S.Franquia") == "Franquia"
    assert ramos.nomear("RC Profissional") == "RC Profissional" and ramos.nomear("RC Obras") == "RC Obras"
    assert ramos.nomear("Frota") == "Frota" and ramos.nomear("Automóvel") == "Automóvel"
    assert ramos.nomear("FIança") == "Fiança" and ramos.nomear("RE") is None
    assert ramos.nomear("Celular") == "Celular" and "Celular" in ramos.DETALHES_RE
    assert ramos.rotulo("AUTO") == "Automóvel" and ramos.rotulo("SAUDE") == "Saúde"


def test_detalha_pelo_fechamento_e_pergunta_o_resto(client, corretora):
    eid = corretora["id"]
    db = _db()
    for linha, (cliente, ramo) in enumerate((("JOAO DA SILVA", "Residencial"), ("TRANSPORTES XYZ LTDA", "Frota"),
                                             ("CONDOMINIO SOL", "Condomínio")), 1):
        db.add(PropostaFechamento(entidade_id=eid, ano=2026, mes=10, aba="OUT", linha=linha, seguradora="PORTO",
                                  ramo=ramo, cliente=cliente))
    a = _com(db, eid, "JOAO DA SILVA", "RE", "R1")
    b = _com(db, eid, "TRANSPORTES XYZ LTDA", "AUTO", "A1")
    c = _com(db, eid, "MARIA AUTO", "AUTO", "A2")
    d = _com(db, eid, "CONDOMINIO SOL", "RE", "R2")
    e = _com(db, eid, "EMPRESA SEM FECHAMENTO", "RE", "R3")
    db.add(PropostaFechamento(entidade_id=eid, ano=2026, mes=5, aba="MAI", linha=9, seguradora="HDI", ramo="Automóvel",
                              cliente="CLIENTE ENDOSSO HDI"))
    h = _com(db, eid, "CLIENTE ENDOSSO HDI", "RE", "H1", seg="HDI")  # extrato marcou RE, FECHAMENTO diz Automóvel
    f = _com(db, eid, "FULANO VIDA", "VIDA", "V1")
    db.commit()
    r = ramos.detalhar(db, eid)
    for x in (a, b, c, d, e, f, h):
        db.refresh(x)
    assert (h.ramo, h.ramo_detalhe) == ("AUTO", "Automóvel") and r["corrigidos"] == 1
    assert (a.ramo_detalhe, b.ramo_detalhe, c.ramo_detalhe, d.ramo_detalhe) == ("Residencial", "Frota", "Automóvel", "Condomínio")
    assert f.ramo_detalhe == "Vida" and a.ramo == "RE" and b.ramo == "AUTO"  # categoria intacta para as regras
    assert e.ramo_detalhe == "RE" and r["perguntas"] == 1
    p = db.scalar(select(Pendencia).where(Pendencia.tipo == "ramo_detalhe"))
    assert "EMPRESA SEM FECHAMENTO" in p.titulo

    resp = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": "Empresarial", "sempre": True})
    assert resp.status_code == 200, resp.text
    # próxima parcela da mesma apólice já sai com o ramo, sem perguntar de novo
    db2 = _db()
    g = _com(db2, eid, "EMPRESA SEM FECHAMENTO", "RE", "R3", bruta="120")
    db2.commit()
    assert ramos.detalhar(db2, eid)["perguntas"] == 0
    db2.refresh(g)
    assert g.ramo_detalhe == "Empresarial"
    # a mesma resposta vale para as linhas do cliente com outra apólice ou sem apólice (planilha x extrato)
    h2 = _com(db2, eid, "EMPRESA SEM FECHAMENTO", "RE", "OUTRA-APOLICE", bruta="80")
    db2.commit()
    assert ramos.detalhar(db2, eid)["perguntas"] == 0
    db2.refresh(h2)
    assert h2.ramo_detalhe == "Empresarial"

    # o cliente entrou no FECHAMENTO depois da pergunta: ela se fecha sozinha
    db3 = _db()
    db3.add(PropostaFechamento(entidade_id=eid, ano=2026, mes=11, aba="NOV", linha=1, seguradora="PORTO", ramo="Evento",
                               cliente="NOVO CLIENTE RE"))
    _com(db3, eid, "NOVO CLIENTE RE", "RE", "R9")
    db3.commit()
    ramos.detalhar(db3, eid)
    db3.execute(PropostaFechamento.__table__.delete().where(PropostaFechamento.cliente == "NOVO CLIENTE RE"))  # força a pergunta
    db3.commit()
    assert ramos.detalhar(db3, eid)["perguntas"] >= 1
    db3.add(PropostaFechamento(entidade_id=eid, ano=2026, mes=11, aba="NOV", linha=1, seguradora="PORTO", ramo="Evento",
                               cliente="NOVO CLIENTE RE"))
    db3.commit()
    assert ramos.detalhar(db3, eid)["fechadas"] >= 1

    lista = client.get(f"/api/entidades/{eid}/comissoes?ramo=Frota").json()
    assert [x["cliente"] for x in lista] == ["TRANSPORTES XYZ LTDA"] and lista[0]["ramo_detalhe"] == "Frota"


def test_busca_no_email(client, corretora, monkeypatch):
    from app.config import settings
    from app.services import email_busca

    eid = corretora["id"]
    monkeypatch.setattr(settings, "email_busca_usuario", "adm@exemplo.com")
    monkeypatch.setattr(settings, "email_busca_senha", "x")
    chamadas = []

    def falso(nome):
        chamadas.append(nome)
        if "RESIDENCIA" in nome:
            return [{"assunto": "PROPOSTA SEGURO RESIDENCIAL BRADESCO CLIENTE RESIDENCIA", "data": "2026-09-03", "_texto": "BRADESCO",
                     **email_busca.extrair("PROPOSTA SEGURO RESIDENCIAL BRADESCO CLIENTE RESIDENCIA", "PL - R$ 631,80\nINDICAÇÃO MINHA")}]
        if "AUTO EXEMPLO" in nome:
            return [{"assunto": "PROPOSTA SEGURO AUTO NOVO - CLIENTE AUTO EXEMPLO", "data": "2026-08-12", "_texto": "",
                     **email_busca.extrair("PROPOSTA SEGURO AUTO NOVO - CLIENTE AUTO EXEMPLO", "PL - R$ 2.276,88\nPARCEIRO - TRUST")}]
        return []

    monkeypatch.setattr(email_busca, "_buscar_imap", falso)
    db = _db()
    v = _com(db, eid, "CLIENTE RESIDENCIA EXEMPLO", "RE", "B1", seg="BRADESCO")
    e = _com(db, eid, "CLIENTE AUTO EXEMPLO", "RE", "999001", seg="BRADESCO")
    db.commit()
    r = ramos.detalhar(db, eid)
    db.refresh(v)
    assert v.ramo_detalhe == "Residencial" and r["email"] == 1  # um ramo só no e-mail: aplica e aprende
    p = db.scalar(select(Pendencia).where(Pendencia.tipo == "ramo_detalhe"))
    assert "AUTO EXEMPLO" in p.titulo and p.sugestao == "Automóvel" and "extrato veio como RE" in p.descricao
    client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": "Automóvel", "sempre": True})
    db2 = _db()
    e2 = db2.get(Comissao, e.id)
    assert e2.ramo == "AUTO" and e2.ramo_detalhe == "Automóvel"
    n = len(chamadas)
    ramos.detalhar(db2, eid)
    assert len(chamadas) == n  # resultado em cache: não procura de novo

    from app.models import ConsultaEmail
    guardado = db2.scalars(select(ConsultaEmail)).all()
    assert all("_texto" not in a for c in guardado for a in c.resultado)  # o texto do e-mail não é guardado


def test_vinculo_pelo_email(client, corretora, monkeypatch):
    from app.config import settings
    from app.services import decisoes, email_busca

    eid = corretora["id"]
    monkeypatch.setattr(settings, "email_busca_usuario", "adm@exemplo.com")
    monkeypatch.setattr(settings, "email_busca_senha", "x")
    monkeypatch.setattr(settings, "email_produtores", "vendas@exemplo.com:FABIANA, auto@exemplo.com:GIOVANNA")
    assert email_busca.produtor_do_remetente("AUTO@exemplo.com") == "GIOVANNA"

    def falso(nome):
        if "PROPRIA" in nome:
            return [{"assunto": "PROPOSTA SEGURO RESIDENCIAL CLIENTE PROPRIA", "data": "2026-09-03", "_texto": "",
                     "produtor": "FABIANA", **email_busca.extrair("PROPOSTA SEGURO RESIDENCIAL", "INDICAÇÃO MINHA")}]
        return [{"assunto": "PROPOSTA SEGURO AUTO NOVO - CLIENTE PARCEIRO", "data": "2026-08-12", "_texto": "",
                 "produtor": "GIOVANNA", **email_busca.extrair("PROPOSTA SEGURO AUTO NOVO", "PARCEIRO - TRUST")}]

    monkeypatch.setattr(email_busca, "_buscar_imap", falso)
    db = _db()
    antigo = _com(db, eid, "CLIENTE ANTIGO", "AUTO", "X0")
    antigo.origem, antigo.produtor, antigo.parceiro = "KETTE", "GIOVANNA", "TRUST"
    a = _com(db, eid, "CLIENTE PROPRIA", "RE", "X1")
    b = _com(db, eid, "CLIENTE PARCEIRO", "AUTO", "X2")
    db.commit()
    decisoes.perguntar_vinculo(db, eid, "BRADESCO|CLIENTE PROPRIA|RE", "CLIENTE PROPRIA", "BRADESCO", [a.id], [])
    decisoes.perguntar_vinculo(db, eid, "PORTO|CLIENTE PARCEIRO|AUTO", "CLIENTE PARCEIRO", "PORTO", [b.id], [])
    db.commit()
    db.refresh(a)
    db.refresh(b)
    assert (a.origem, a.produtor, a.parceiro) == ("KETTE", "FABIANA", "FABIANA")  # indicação minha: origem Kette, ela em produtor e parceiro
    assert (b.origem, b.produtor, b.parceiro) == ("KETTE", "GIOVANNA", "TRUST")

    # e-mail sem parceiro: origem do FECHAMENTO; sem FECHAMENTO, KETTE
    assert email_busca.vinculo([{"produtor": "GIOVANNA", "proposta": True, "parceiro": None, "indicacao_propria": False}],
                               {}, "ISADORA")[0] == ("ISADORA", None, None)  # Isadora: nunca produtor nem parceiro
    assert email_busca.vinculo([{"produtor": "FABIANA", "proposta": True, "parceiro": None, "indicacao_propria": False}],
                               {}, None)[0] == ("KETTE", "FABIANA", None)
    assert db.scalar(select(Pendencia).where(Pendencia.tipo == "vinculo")) is None


def test_codigo_do_ramo_na_pergunta_e_regra_por_codigo(client, corretora):
    eid = corretora["id"]
    db = _db()
    x = _com(db, eid, "CLIENTE CODIGO UM", "RE", "P1")
    y = _com(db, eid, "CLIENTE CODIGO DOIS", "RE", "P2")
    x.ramo_codigo = y.ramo_codigo = "114"
    db.commit()
    ramos.detalhar(db, eid)
    ps = db.scalars(select(Pendencia).where(Pendencia.tipo == "ramo_detalhe")).all()
    assert len(ps) == 2 and all("código do ramo 114" in p.titulo for p in ps)
    tela = client.get(f"/api/entidades/{eid}/pendencias").json()
    assert all(p["extratos"] == ["BASE da planilha, comissão de 05/10/2026"] for p in tela if p["tipo"] == "ramo_detalhe")
    assert all(p["contexto"] == {"ramo_codigo": "114", "seguradora": "PORTO"} for p in tela if p["tipo"] == "ramo_detalhe")
    r = client.post(f"/api/entidades/{eid}/pendencias/{ps[0].id}/responder",
                    json={"opcao": "Residencial", "valores": {"por_codigo": True}, "sempre": True})
    assert r.status_code == 200, r.text
    db2 = _db()
    assert {db2.get(Comissao, i).ramo_detalhe for i in (x.id, y.id)} == {"Residencial"}  # vale para todo o código
    assert db2.scalar(select(Pendencia).where(Pendencia.tipo == "ramo_detalhe", Pendencia.status == "aberta")) is None


def test_lista_com_periodo_recebida_e_exportacao(client, corretora):
    from app.models import ExtratoComissao

    eid = corretora["id"]
    db = _db()
    ext = ExtratoComissao(entidade_id=eid, codigo="PORTO-1", seguradora="PORTO", data=date(2026, 10, 5),
                          bruto=Decimal("100"), iss=Decimal("0"), liquido=Decimal("100"), recebido_valor=Decimal("100"))
    db.add(ext)
    db.flush()
    a = _com(db, eid, "CLIENTE COM EXTRATO", "AUTO", "E1")
    a.extrato_id = ext.id
    _com(db, eid, "CLIENTE DA BASE", "AUTO", "E2")
    db.commit()
    base = f"/api/entidades/{eid}/comissoes"
    linhas = client.get(f"{base}?data_de=2026-10-01&data_ate=2026-10-31").json()
    rec = {l["cliente"]: l["recebida"] for l in linhas}
    assert rec == {"CLIENTE COM EXTRATO": True, "CLIENTE DA BASE": None}
    assert client.get(f"{base}?data_de=2026-11-01").json() == []
    r = client.post(f"{base}/exportar", json={"ids": [l["id"] for l in linhas]})
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_vinculo_solto_resolvido_pelo_email_e_motivo(client, corretora, monkeypatch):
    import hashlib
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from app.config import settings
    from app.db import get_db
    from app.main import app
    from app.models import Comissao, Pendencia
    from app.services import decisoes, email_busca

    assert email_busca.nome_para_busca("(017) CA - FULANO DE TAL 2") == "FULANO DE TAL"
    monkeypatch.setattr(settings, "email_busca_usuario", "x@exemplo.com")
    monkeypatch.setattr(settings, "email_busca_senha", "x")
    monkeypatch.setattr(settings, "email_origem_padrao", "KETTE")
    respostas = {
        "FULANO DE TAL": [{"assunto": "PROPOSTA AUTO", "data": "2026-11-01", "produtor": "GIOVANNA", "remetente": None,
                           "ramo": "Automóvel", "parceiro": None, "indicacao_propria": False, "proposta": True, "_texto": "TOKIO"}],
        "BELTRANO SOUZA": [{"assunto": "PROPOSTA AUTO", "data": "2026-11-01", "produtor": None, "remetente": "outra@exemplo.com",
                            "ramo": "Automóvel", "parceiro": None, "indicacao_propria": False, "proposta": True, "_texto": "TOKIO"}],
    }
    monkeypatch.setattr(email_busca, "_buscar_imap", lambda nome: [dict(a) for a in respostas.get(nome, [])])
    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    hoje = date.today()
    for nome in ("FULANO DE TAL", "BELTRANO SOUZA"):
        db.add(Comissao(entidade_id=eid, data=hoje, seguradora="TOKIO", ramo="AUTO", cliente=nome, bruta=Decimal("100"),
                        liquida=Decimal("91"), hash=hashlib.sha256(nome.encode()).hexdigest()))
    db.commit()
    assert decisoes.revisar_vinculos(db, eid) == 1
    f = db.scalar(select(Comissao).where(Comissao.cliente == "FULANO DE TAL"))
    assert (f.origem, f.produtor, f.parceiro) == ("KETTE", "GIOVANNA", None)
    p = db.scalar(select(Pendencia).where(Pendencia.tipo == "vinculo", Pendencia.status == "aberta"))
    assert "outra@exemplo.com" in p.descricao and "EMAIL_PRODUTORES" in p.descricao


def test_regras_de_vinculo():
    from app.services.comissoes import normalizar_vinculo as n

    assert n("ISADORA", "GIOVANNA", "FULANO") == ("ISADORA", None, None)
    assert n("Kette", "KETTE", "FULANO") == ("KETTE", None, "FULANO")
    assert n(None, "GIOVANNA", None) == ("KETTE", "GIOVANNA", None)
    assert n("FABIANA", None, None) == ("KETTE", "FABIANA", "FABIANA")
    assert n("Atual Prev", "GIOVANNA", None) == ("ATUALPREV", "GIOVANNA", None)
    assert n(None, None, None) == (None, None, None)


def test_email_do_parceiro_sem_produtor(monkeypatch):
    from app.config import settings
    from app.services import email_busca

    monkeypatch.setattr(settings, "email_parceiros", "parc@exemplo.com:PARCEIRO TESTE")
    monkeypatch.setattr(settings, "email_busca_usuario", "x@exemplo.com")
    monkeypatch.setattr(settings, "email_busca_senha", "x")
    a = {"proposta": True, "produtor": None, "remetente": "parc@exemplo.com", "indicacao_propria": True, "parceiro": None}
    assert email_busca.vinculo([a], {})[0] == ("KETTE", None, "PARCEIRO TESTE")
    b = {"proposta": True, "produtor": "GIOVANNA", "remetente": None, "indicacao_propria": True, "parceiro": None}
    assert email_busca.vinculo([b], {})[0] == ("KETTE", "GIOVANNA", "GIOVANNA")
    assert email_busca.vinculo([b], {}, "ISADORA")[0] == ("ISADORA", None, None)
    c = {"proposta": True, "produtor": None, "remetente": "x@exemplo.com"}
    assert "EMAIL_PARCEIROS" in email_busca.motivo([c], {})
