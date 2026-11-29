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
    f = _com(db, eid, "FULANO VIDA", "VIDA", "V1")
    db.commit()
    r = ramos.detalhar(db, eid)
    for x in (a, b, c, d, e, f):
        db.refresh(x)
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
    assert (a.origem, a.produtor, a.parceiro) == ("FABIANA", "FABIANA", "FABIANA")  # indicação minha: tudo dela
    assert (b.origem, b.produtor, b.parceiro) == ("KETTE", "GIOVANNA", "TRUST")
    assert db.scalar(select(Pendencia).where(Pendencia.tipo == "vinculo")) is None
