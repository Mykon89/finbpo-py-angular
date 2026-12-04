"""Previsão de recebimentos: proposta do FECHAMENTO x comissões recebidas, situação e vigência."""

import hashlib
from datetime import date
from decimal import Decimal

from app.db import get_db
from app.main import app
from app.models import Comissao, PropostaFechamento
from app.services import carteira, fechamento


def _db():
    return next(app.dependency_overrides[get_db]())


def _p(db, eid, cliente, bruta, vig, linha, seg="TOKIO", ramo="Automóvel", fim=None, emissao="EMITIDA", mes=10, **kw):
    p = PropostaFechamento(entidade_id=eid, ano=2026, mes=mes, aba="OUT", linha=linha, seguradora=seg, ramo=ramo, cliente=cliente,
                           vigencia_inicio=vig, vigencia_fim=fim, com_bruta=Decimal(bruta),
                           com_corretora=(Decimal(bruta) * Decimal("0.88")).quantize(Decimal("0.01")), emissao=emissao, **kw)
    db.add(p)
    return p


def _c(db, eid, cliente, bruta, dia, seg="TOKIO", ramo="AUTO", parcela=None):
    db.add(Comissao(entidade_id=eid, data=dia, seguradora=seg, ramo=ramo, cliente=cliente, bruta=Decimal(bruta),
                    liquida=Decimal(bruta) * Decimal("0.9"), parcela_texto=parcela,
                    hash=hashlib.sha256(f"{cliente}{bruta}{dia}".encode()).hexdigest()))


def test_situacoes(client, corretora):
    eid = corretora["id"]
    db = _db()
    _p(db, eid, "JOAO DA SILVA", "1000", date(2026, 10, 1), 1)
    _p(db, eid, "MARIA SOUZA", "600", date(2026, 10, 5), 2, recebido=Decimal("100"))
    _p(db, eid, "CARLOS LIMA", "300", date(2026, 10, 10), 3)
    _p(db, eid, "ANA PAULA", "300", date(2026, 7, 1), 4, mes=7)
    _p(db, eid, "PEDRO ALVES", "200", date(2026, 10, 1), 5, emissao="CANCELADA")
    _c(db, eid, "JOAO DA SILVA", "500", date(2026, 10, 20), parcela="1/2")
    _c(db, eid, "JOAO DA SILVA", "500", date(2026, 11, 20), parcela="2/2")
    _c(db, eid, "MARIA SOUZA", "200", date(2026, 11, 3), parcela="1/3")
    _c(db, eid, "JOAO DA SILVA", "999", date(2025, 1, 1))  # fora da vigência: não conta
    db.commit()
    hoje = date(2026, 11, 25)
    c = carteira.montar(db, eid, 2026, 10, hoje)
    por = {i.cliente: i for i in c.itens}
    j = por["JOAO DA SILVA"]
    assert j.situacao == "QUITADO" and j.recebido == Decimal("880.00") and j.falta == 0
    assert j.primeiro_pagto == date(2026, 10, 20) and j.parcela == "2/2" and len(j.lancamentos) == 2
    m = por["MARIA SOUZA"]
    assert m.situacao == "PARCIAL" and m.pct == Decimal("0.3333") and m.falta == Decimal("352.00") and m.divergente
    assert por["CARLOS LIMA"].situacao == "AGUARDANDO" and por["PEDRO ALVES"].situacao == "CANCELADO"
    assert "ANA PAULA" not in por  # outro mês
    assert carteira.montar(db, eid, 2026, None, hoje).itens[0].situacao  # ano todo
    a = {i.cliente: i for i in carteira.montar(db, eid, 2026, 7, hoje).itens}["ANA PAULA"]
    assert a.situacao == "ATRASADO" and a.dias_sem_pagar > 60
    r = client.get(f"/api/entidades/{eid}/comissoes/carteira?ano=2026&mes=10&hoje=2026-11-25")
    assert r.status_code == 200 and len(r.json()["itens"]) == 4
    x = client.post(f"/api/entidades/{eid}/comissoes/carteira/exportar", json={"ano": 2026, "mes": 10})
    assert x.status_code == 200 and x.content[:2] == b"PK"


def test_renovacao_e_estorno(client, corretora):
    eid = corretora["id"]
    db = _db()
    _p(db, eid, "LUCAS MENDES", "400", date(2025, 12, 20), 1, fim=date(2026, 12, 20), mes=12)
    _p(db, eid, "BRUNA COSTA", "400", date(2025, 12, 10), 2, fim=date(2026, 12, 10), mes=12)
    _p(db, eid, "BRUNA COSTA", "450", date(2026, 12, 10), 3, seg="PORTO", fim=date(2027, 12, 10), mes=11)  # renovou em outra
    _p(db, eid, "RAFAEL NUNES", "100", date(2026, 10, 1), 4)
    _c(db, eid, "RAFAEL NUNES", "100", date(2026, 10, 15))
    _c(db, eid, "RAFAEL NUNES", "-100", date(2026, 11, 15))
    db.commit()
    c = carteira.montar(db, eid, 2026, 10, date(2026, 11, 25))
    assert [v.cliente for v in c.vencimentos] == ["LUCAS MENDES"] and c.vencimentos[0].dias_vencer == 25
    assert c.itens[0].situacao == "ESTORNADO"


def test_fechamento_le_novas_colunas():
    import io

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "NOV"
    ws.append(["FECHAMENTO NOV 2026"])
    ws.append([])
    ws.append(["Data de e-mail", "Vigência Inicial", "Vigência Final", "Tipo", "Seguradora", "Ramo", "Descrição", "Cliente",
               "Produtor", "Origem ", "Prêmio Líquido", "Comissão", "Com. Bruta", "Imposto", "Com. Corretora", "Parceiro(a)",
               "Emissão", "Cartão", "SegFy", "E-mail", "PAGO", "1º PAGTO", "RECEBIDO", "FALTA RECEBER"])
    ws.append(["04/11/2026", "30/07/2026", "30/07/2027", "Renovação", "TOKIO", "Automóvel", "ABC1D23", "FULANO DE TAL", "Brenda",
               "Brenda", 2909, 0.25, 727.25, 87.27, 639.98, "", "", "", "OK", "", "PAGO", "10/11/2026", 0.19, 639.79])
    buf = io.BytesIO()
    wb.save(buf)
    l = fechamento.ler_xlsx(buf.getvalue()).linhas[0]
    assert l["vigencia_fim"] == date(2027, 7, 30) and l["comissao_pct"] == Decimal("0.2500")
    assert l["com_corretora"] == Decimal("639.98") and l["imposto"] == Decimal("87.27")
    assert l["pago"] == "PAGO" and l["primeiro_pagto"] == date(2026, 11, 10) and l["recebido"] == Decimal("0.19")
