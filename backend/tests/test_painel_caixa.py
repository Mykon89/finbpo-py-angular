"""Painel: a receber, recebido no mês, repasses dos parceiros e o caixa que é da corretora (dados fictícios)."""

from datetime import date
from decimal import Decimal

from app.models import (
    Baixa,
    Comissao,
    ContaFinanceira,
    Contraparte,
    ExtratoComissao,
    OrigemTransacao,
    Parceiro,
    RepasseParceiro,
    StatusTitulo,
    TipoConta,
    TipoTitulo,
    Titulo,
    Transacao,
)
from tests.test_lgpd_decisoes import _db

D = date


def _cenario(eid: int) -> dict:
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco Ficticio", saldo_inicial=Decimal("1000"))
    cartao = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CARTAO, nome="Cartao", saldo_inicial=Decimal("-999"))
    db.add_all([conta, cartao])
    db.flush()

    def tr(d, v, h):
        t = Transacao(conta_id=conta.id, data=d, valor=Decimal(v), descricao=h, hash=h, origem=OrigemTransacao.OFX)
        db.add(t)
        db.flush()
        return t

    credito = tr(D(2026, 11, 10), "500", "credito-seg-a")
    tr(D(2026, 11, 12), "-100", "tarifa")
    tr(D(2026, 12, 2), "-50", "depois-da-base")  # fora da data-base 30/11

    def ext(cod, d, liq, deb="0", recebido=None, tid=None):
        e = ExtratoComissao(entidade_id=eid, codigo=cod, seguradora="SEG FICTICIA", data=d, bruto=Decimal(liq),
                            liquido=Decimal(liq), debitos=Decimal(deb), transacao_id=tid,
                            recebido_valor=Decimal(recebido) if recebido else None, recebido_em=d if recebido else None)
        db.add(e)
        db.flush()
        return e

    ea = ext("A", D(2026, 11, 10), "500", recebido="500", tid=credito.id)
    eb = ext("B", D(2026, 11, 20), "300", deb="-50")  # deve cair 250
    ext("C", D(2026, 9, 1), "80")  # antes do extrato bancário (03/11 - folga): fora do total

    def com(e, h):
        c = Comissao(entidade_id=eid, extrato_id=e.id, data=e.data, seguradora="SEG FICTICIA", cliente=f"CLIENTE {h}",
                     bruta=Decimal("100"), imposto=Decimal("0"), liquida=Decimal("100"), hash=h)
        db.add(c)
        db.flush()
        return c

    ca, cb = com(ea, "ca"), com(eb, "cb")
    cp = Contraparte(entidade_id=eid, nome="PARCEIRO FICTICIO")
    outro = Contraparte(entidade_id=eid, nome="FORNECEDOR FICTICIO")
    db.add_all([cp, outro])
    db.flush()
    p = Parceiro(entidade_id=eid, nome="PARCEIRO FICTICIO", contraparte_id=cp.id)
    db.add(p)
    db.flush()

    def rep(v, d, sit="pendente", pago=None, c=None):
        db.add(RepasseParceiro(entidade_id=eid, parceiro_id=p.id, comissao_id=c.id if c else None, data=d,
                               valor=Decimal(v), situacao=sit, pago_em=pago))

    rep("200", D(2026, 11, 10), c=ca)  # comissão já no banco: sai do caixa
    rep("40", D(2026, 11, 20), c=cb)  # comissão ainda a receber: não sai do caixa
    rep("70", D(2026, 10, 5), "quitado", D(2026, 11, 15))  # pago no mês
    rep("30", D(2026, 10, 5), "quitado", D(2026, 12, 5))  # pago depois da base: na base estava em aberto
    rep("999", D(2026, 11, 10), "sem_repasse")  # só registro

    def tit(desc, venc, v, cpid, baixa=None):
        t = Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao=desc, competencia=venc.replace(day=1),
                   vencimento=venc, valor=Decimal(v), contraparte_id=cpid,
                   status=StatusTitulo.PAGO if baixa else StatusTitulo.ABERTO)
        db.add(t)
        db.flush()
        if baixa:
            db.add(Baixa(titulo_id=t.id, data=baixa, valor=Decimal(v)))

    tit("ALUGUEL", D(2026, 11, 5), "300", outro.id)
    tit("PARCEIRO NOVEMBRO", D(2026, 11, 20), "280", cp.id)  # 280 - 230 de repasses em caixa = 50 a mais
    tit("LUZ", D(2026, 11, 25), "60", outro.id, baixa=D(2026, 12, 3))  # paga depois da base: vencida na base
    tit("FUTURA", D(2026, 12, 20), "500", outro.id)  # ainda não venceu
    db.commit()
    return {"parceiro": p.id}


def test_painel_caixa(client, corretora):
    eid = corretora["id"]
    _cenario(eid)
    r = client.get(f"/api/entidades/{eid}/relatorios/painel-caixa", params={"data_base": "2026-11-30"})
    assert r.status_code == 200, r.text
    cx = r.json()

    assert cx["saldo_banco"] == 1400  # 1000 + 500 - 100; sem cartão e sem o lançamento de dezembro
    assert cx["a_receber"]["total"] == 250  # B: líquido 300 menos débitos 50
    assert [e["codigo"] for e in cx["a_receber"]["extratos"]] == ["B"]
    assert cx["a_receber"]["antigos_qtd"] == 1 and cx["a_receber"]["antigos_valor"] == 80
    assert cx["a_receber"]["dos_parceiros"] == 40 and cx["a_receber"]["liquido_corretora"] == 210

    rc = cx["recebido"]  # pelos relatórios de comissão: as duas linhas de novembro, como na tela Comissões
    assert rc["bruta"] == 200 and rc["liquida"] == 200 and rc["linhas"] == 2
    assert rc["ainda_a_receber"] == 100  # a linha do extrato B ainda não caiu no banco
    assert rc["por_seguradora"] == [{"seguradora": "SEG FICTICIA", "bruta": 200, "liquida": 200, "linhas": 2}]

    pa = cx["parceiros"]
    assert pa["em_caixa"] == 230  # 200 (comissão no banco) + 30 (pago só em dezembro)
    assert pa["a_receber"] == 40
    assert pa["em_aberto"] == 270
    assert pa["pago_mes"] == 70

    cv = cx["contas_vencidas"]
    assert cv["total"] == 640 and cv["qtd"] == 3  # aluguel 300 + parceiro 280 + luz 60
    assert cv["de_parceiros"] == 280
    assert cv["no_caixa"] == 410  # 300 + 60 + (280 - 230)

    assert cx["caixa_antes_vencidas"] == 1170  # 1400 - 230
    assert cx["caixa"] == 760  # 1170 - 410


def test_painel_caixa_depois_dos_pagamentos(client, corretora):
    """Em dezembro o repasse de 30 e a luz já foram pagos; o extrato B segue a receber."""
    eid = corretora["id"]
    _cenario(eid)
    cx = client.get(f"/api/entidades/{eid}/relatorios/painel-caixa", params={"data_base": "2026-12-31"}).json()
    assert cx["saldo_banco"] == 1350
    assert cx["parceiros"]["em_caixa"] == 200 and cx["parceiros"]["pago_mes"] == 30
    assert cx["recebido"]["bruta"] == 0 and cx["recebido"]["por_seguradora"] == []  # nenhum relatório em dezembro
    assert cx["contas_vencidas"]["qtd"] == 3  # aluguel, parceiro e a futura (venceu 20/12)
    assert cx["contas_vencidas"]["no_caixa"] == 300 + 500 + 80  # parceiro: 280 - 200
    assert cx["caixa"] == 1350 - 200 - 880


def test_painel_caixa_sem_dados(client, corretora):
    cx = client.get(f"/api/entidades/{corretora['id']}/relatorios/painel-caixa").json()
    assert cx["saldo_banco"] == 0 and cx["caixa"] == 0 and cx["a_receber"]["extratos"] == []
    assert cx["parceiros"]["lista"] == []


def test_esperado_x_recebido(client, corretora):
    """Esperada: a previsão como era no 1º dia do mês (aqui, as parcelas seguintes de outubro)."""
    eid = corretora["id"]
    db = _db()

    def com(d, cliente, parcela, bruta):
        db.add(Comissao(entidade_id=eid, data=d, seguradora="SEG FICTICIA", cliente=cliente, parcela_texto=parcela,
                        bruta=Decimal(bruta), imposto=Decimal("0"), liquida=Decimal(bruta), hash=f"{cliente}-{parcela}"))

    com(D(2026, 10, 15), "CLIENTE PARCELADO", "1/3", "100")
    com(D(2026, 10, 15), "CLIENTE ATRASADO", "1/2", "50")
    com(D(2026, 11, 14), "CLIENTE PARCELADO", "2/3", "110")  # veio
    com(D(2026, 11, 20), "CLIENTE NOVO", None, "30")  # fora da previsão
    com(D(2026, 12, 2), "CLIENTE PARCELADO", "3/3", "100")  # depois da data-base
    db.commit()

    es = client.get(f"/api/entidades/{eid}/relatorios/painel-caixa", params={"data_base": "2026-11-30"}).json()["esperado"]
    assert es["esperado"] == 150 and es["recebido"] == 140 and es["diferenca"] == -10
    assert es["veio_qtd"] == 1 and es["veio_valor"] == 100
    assert es["falta_qtd"] == 1 and es["falta_valor"] == 50
    assert es["faltando"][0]["cliente"] == "CLIENTE ATRASADO"
    assert es["fora_previsao"] == 30
    assert es["por_tipo"] == [{"tipo": "parcela", "esperado": 150, "veio": 100, "falta": 50}]
    assert es["por_seguradora"] == [{"seguradora": "SEG FICTICIA", "esperado": 150, "recebido": 140, "falta": 50}]

    # dezembro: a 3/3 era esperada e veio; a 2/2 atrasada continua prevista
    es = client.get(f"/api/entidades/{eid}/relatorios/painel-caixa", params={"data_base": "2026-12-31"}).json()["esperado"]
    assert es["recebido"] == 100 and es["veio_qtd"] == 1
