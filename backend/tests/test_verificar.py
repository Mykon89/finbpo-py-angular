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
                         bruto=Decimal("300"), iss=Decimal("0"), liquido=Decimal("300"), arquivo="planilha",
                         recebido_valor=Decimal("300"))  # já casado com o banco: as linhas ficam no extrato da planilha
    db.add(pl)
    db.flush()
    for ap, v, h, nome in (("0114 2248826", "100", "p1", "X"), ("531 99", "200", "p2", "Y")):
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
    assert db.get(ExtratoComissao, pl.id).recebido_valor is not None  # crédito no banco preservado


def test_religar_e_tirar_dobro(client, corretora, monkeypatch):
    from app.scripts import religar_extratos

    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    d = date(2026, 9, 23)
    e = ExtratoComissao(entidade_id=eid, codigo="PORTO-5", seguradora="PORTO", data=d, bruto=Decimal("150"),
                        iss=Decimal("0"), liquido=Decimal("150"), arquivo="p.do")
    db.add(e)
    db.flush()
    db.add(Comissao(entidade_id=eid, extrato_id=e.id, data=d, apolice="10681676", seguradora="PORTO", bruta=Decimal("50"),
                    liquida=Decimal("50"), hash="a", cliente="ANA LIMA"))
    db.add(Comissao(entidade_id=eid, data=d, apolice="10681676", seguradora="PORTO", bruta=Decimal("50"),
                    liquida=Decimal("50"), hash="b", origem="KETTE", produtor="GIOVANNA", cliente="ANA LIMA"))  # em dobro
    db.add(Comissao(entidade_id=eid, data=d, apolice="777", seguradora="PORTO", bruta=Decimal("100"),
                    liquida=Decimal("100"), hash="c"))  # falta no extrato
    db.commit()
    monkeypatch.setattr(religar_extratos, "SessionLocal", lambda: db)
    religar_extratos.main("PORTO", "2026-09", "2026-09", aplicar=True)
    cs = db.query(Comissao).all()
    assert len(cs) == 2 and all(c.extrato_id == e.id for c in cs)
    assert next(c for c in cs if c.apolice == "10681676").produtor == "GIOVANNA"


def test_reimportar_do_liga_linhas_soltas(client, corretora):
    from app.services import comissoes as svc
    from app.services.extratos_seguradoras import Extrato, Grupo

    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    ext = ExtratoComissao(entidade_id=eid, codigo="PORTO-9", seguradora="PORTO", data=date(2026, 7, 29),
                          bruto=Decimal("300"), iss=Decimal("0"), liquido=Decimal("300"), arquivo="p.do")
    db.add(ext)
    db.flush()
    db.add(Comissao(entidade_id=eid, extrato_id=ext.id, data=date(2026, 7, 29), apolice="1", seguradora="PORTO",
                    cliente="ANA", bruta=Decimal("100"), liquida=Decimal("100"), hash="h1"))
    solta = Comissao(entidade_id=eid, data=date(2026, 7, 2), apolice="X", seguradora="PORTO", cliente="BIA SOUZA",
                     bruta=Decimal("150"), liquida=Decimal("150"), hash="h2")
    db.add(solta)
    db.commit()
    e = Extrato("PORTO-9", "PORTO", date(2026, 7, 29), "", Decimal("300"), Decimal("0"), Decimal("300"), linhas=3,
                grupos=[Grupo("1", "AUTO", "ANA", Decimal("100")), Grupo("2", "RE", "BIA SOUZA", Decimal("150"), ramo_codigo="114"),
                        Grupo("3", "RE", "CAIO", Decimal("50"))])
    [r] = svc.gravar(db, eid, [e], "p.do")
    db.commit()
    db.refresh(solta)
    assert r.ja_importado and solta.extrato_id == ext.id and solta.ramo_codigo == "114"
    assert any("1 linha(s) do arquivo não estão no sistema (R$ 50.00)" in a for a in r.avisos)


def test_criterios_de_igualdade():
    from app.services.comissoes import mesma_comissao

    assert mesma_comissao("0114 2248826", "ANA LIMA", "2248826", "ANA LIMA")       # apólice compatível
    assert not mesma_comissao("111111", "ANA LIMA", "222222", "ANA LIMA")          # apólices diferentes
    assert mesma_comissao(None, "ANA LIMA", "", "ANA LIMA")                         # cartão sem apólice: 4 critérios
    assert not mesma_comissao("111111", "ANA LIMA", "111111", "BIA SOUZA")          # segurado diferente


def test_extrato_do_arquivo_assume_linhas_da_planilha_ainda_nao_conciliadas(client, corretora):
    from app.services import comissoes as svc
    from app.services.extratos_seguradoras import Extrato, Grupo

    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    pl = ExtratoComissao(entidade_id=eid, codigo="ODONTOPREV 11-2026", seguradora="ODONTOPREV", data=date(2026, 11, 30),
                         bruto=Decimal("18.28"), iss=Decimal("0"), liquido=Decimal("18.28"), arquivo="planilha")
    db.add(pl)
    db.flush()
    for v, h, nome in (("1.68", "o1", "FULANO TESTE"), ("6.60", "o2", "BELTRANO TESTE"), ("10.00", "o3", "CICLANO TESTE")):
        db.add(Comissao(entidade_id=eid, extrato_id=pl.id, data=date(2026, 11, 30), seguradora="ODONTOPREV", ramo="ODONTO",
                        bruta=Decimal(v), liquida=Decimal(v), hash=h, cliente=nome))
    db.commit()
    ext = Extrato("ODONTOPREV-06112026", "ODONTOPREV", date(2026, 11, 6), "", Decimal("8.28"), Decimal("0"), Decimal("8.28"),
                  grupos=[Grupo("", "ODONTO", "FULANO TESTE", Decimal("1.68")), Grupo("", "ODONTO", "BELTRANO TESTE", Decimal("6.60"))],
                  linhas=2)
    [r] = svc.gravar(db, eid, [ext], "ODONTOPREV_EXTRATO_NOVEMBRO.txt")
    db.commit()
    novo = db.query(ExtratoComissao).filter(ExtratoComissao.codigo == "ODONTOPREV-06112026").one()
    assert novo.liquido == Decimal("8.28") and db.query(Comissao).count() == 3
    assert db.query(Comissao).filter(Comissao.extrato_id == novo.id).count() == 2
    db.refresh(pl)
    assert pl.bruto == Decimal("10.00")  # a planilha fica só com o que sobrou


def test_planilha_com_valor_errado_e_sem_banco_o_arquivo_manda(client, corretora):
    from app.services import comissoes as svc
    from app.services.extratos_seguradoras import Extrato, Grupo

    db = next(app.dependency_overrides[get_db]())
    eid = corretora["id"]
    pl = ExtratoComissao(entidade_id=eid, codigo="ODONTOPREV-06112026", seguradora="ODONTOPREV", data=date(2026, 11, 6),
                         bruto=Decimal("284.52"), iss=Decimal("0"), liquido=Decimal("284.52"), arquivo="planilha",
                         recebido_valor=Decimal("284.52"))
    db.add(pl)
    db.flush()
    db.add(Comissao(entidade_id=eid, extrato_id=pl.id, data=date(2026, 11, 6), seguradora="ODONTOPREV", ramo="ODONTO",
                    bruta=Decimal("284.52"), liquida=Decimal("284.52"), hash="x1", cliente="FULANO TESTE", origem="KETTE"))
    db.commit()
    ext = Extrato("ODONTOPREV-06112026", "ODONTOPREV", date(2026, 11, 6), "", Decimal("8.28"), Decimal("0"), Decimal("8.28"),
                  grupos=[Grupo("", "ODONTO", "FULANO TESTE", Decimal("1.68")), Grupo("", "ODONTO", "BELTRANO TESTE", Decimal("6.60"))],
                  linhas=2)
    svc.gravar(db, eid, [ext], "ODONTOPREV_EXTRATO_NOVEMBRO.txt")
    db.commit()
    db.refresh(pl)
    assert pl.liquido == Decimal("8.28") and pl.recebido_valor is None and pl.arquivo == "ODONTOPREV_EXTRATO_NOVEMBRO.txt"
    assert sorted(c.bruta for c in db.query(Comissao).filter(Comissao.extrato_id == pl.id)) == [Decimal("1.68"), Decimal("6.60")]
    assert db.query(Comissao).filter(Comissao.cliente == "FULANO TESTE").one().origem == "KETTE"  # vínculo preservado
