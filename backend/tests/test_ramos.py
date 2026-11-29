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
