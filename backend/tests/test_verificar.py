from datetime import date
from decimal import Decimal

from app.db import get_db
from app.main import app
from app.models import Comissao, ExtratoComissao
from app.scripts import verificar_comissoes


def test_verificador_aponta_duplicidade(client, corretora, monkeypatch, capsys):
    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    a = ExtratoComissao(entidade_id=eid, codigo="PORTO-1", seguradora="PORTO", data=date(2026, 7, 10), bruto=Decimal("100"),
                        iss=Decimal("0"), liquido=Decimal("100"), arquivo="planilha")
    b = ExtratoComissao(entidade_id=eid, codigo="PORTO 1", seguradora="PORTO", data=date(2026, 7, 10), bruto=Decimal("100"),
                        iss=Decimal("0"), liquido=Decimal("100"), arquivo="p.do")
    db.add_all([a, b])
    db.flush()
    for e, h in ((a, "x1"), (b, "x2")):
        db.add(Comissao(entidade_id=eid, extrato_id=e.id, data=date(2026, 7, 10), apolice="0114", seguradora="PORTO",
                        bruta=Decimal("100"), liquida=Decimal("100"), hash=h))
    db.commit()
    monkeypatch.setattr(verificar_comissoes, "SessionLocal", lambda: db)
    assert verificar_comissoes.main("PORTO", "2026-06", "2026-10") == 1
    saida = capsys.readouterr().out
    assert "PORTO-1 = PORTO 1" in saida and "em mais de um extrato (apólice + data + valor): 1" in saida


def test_importar_do_depois_da_planilha_nao_duplica_e_desfazer(client, corretora, monkeypatch, capsys):
    from app.scripts import desfazer_duplicados
    from app.services import comissoes as svc
    from app.services.extratos_seguradoras import Extrato, Grupo

    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    pl = ExtratoComissao(entidade_id=eid, codigo="PORTO GERAIS 06-2026", seguradora="PORTO", data=date(2026, 6, 15),
                         bruto=Decimal("300"), iss=Decimal("0"), liquido=Decimal("300"), arquivo="planilha")
    db.add(pl)
    db.flush()
    for ap, v, h, nome in (("PROPOSTA 1", "100", "p1", "X"), ("531 99", "200", "p2", "Y")):
        db.add(Comissao(entidade_id=eid, extrato_id=pl.id, data=date(2026, 6, 30), apolice=ap, seguradora="PORTO",
                        ramo="RE", bruta=Decimal(v), liquida=Decimal(v), hash=h, cliente=nome))
    db.commit()
    ext = Extrato("PORTO-777", "PORTO", date(2026, 6, 16), "ORDEM 777", Decimal("300"), Decimal("0"), Decimal("300"),
                  grupos=[Grupo("01142248826", "RE", "X", Decimal("100"), ramo_codigo="114"),
                          Grupo("53199", "AUTO", "Y", Decimal("200"), ramo_codigo="531")], linhas=2)
    [r] = svc.gravar(db, eid, [ext], "PORTO.do")
    db.commit()
    assert r.ja_importado and db.query(Comissao).count() == 2  # não duplicou
    cods = sorted(c.ramo_codigo for c in db.query(Comissao))
    assert cods == ["114", "531"] and db.query(Comissao).filter(Comissao.ramo == "AUTO").count() == 1

    # cenário antigo: o .do tinha entrado em dobro -> desfazer
    dup = ExtratoComissao(entidade_id=eid, codigo="PORTO-888", seguradora="PORTO", data=date(2026, 6, 16),
                          bruto=Decimal("100"), iss=Decimal("0"), liquido=Decimal("100"), arquivo="PORTO.do",
                          recebido_valor=Decimal("100"))
    db.add(dup)
    db.flush()
    db.add(Comissao(entidade_id=eid, extrato_id=dup.id, data=date(2026, 6, 3), apolice="2248826", seguradora="PORTO",
                    ramo="RE", bruta=Decimal("100"), liquida=Decimal("100"), hash="d1", ramo_codigo="114", cliente="X"))
    db.commit()
    monkeypatch.setattr(desfazer_duplicados, "SessionLocal", lambda: db)
    desfazer_duplicados.main("PORTO", "2026-06", "2026-06", aplicar=False)
    assert db.query(Comissao).count() == 3  # simulação não altera
    desfazer_duplicados.main("PORTO", "2026-06", "2026-06", aplicar=True)
    assert db.query(Comissao).count() == 2 and db.get(ExtratoComissao, dup.id) is None
    assert db.get(ExtratoComissao, pl.id).recebido_valor == Decimal("100")  # crédito no banco preservado
