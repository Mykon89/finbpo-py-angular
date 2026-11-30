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
