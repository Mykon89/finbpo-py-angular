"""SulAmérica item sem data (isenção), Bradesco com devolução (DV) e saldo a recuperar, crédito sem extrato lançado manualmente."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.services.extratos_seguradoras import ler
from tests.test_extratos_seguradoras import CAMPOS_BRADESCO
from tests.test_lgpd_decisoes import _db


def test_sulamerica_item_sem_data_de_vencimento():
    vals = ["0,00", "8,24", "0,00", "205,19", "0,00", "8,45", "0,00", "200,03", "0,00", "200,03", "191,79"]
    linha = (" 36800001  29456909512J029886115000107202015671     ATUAL PREV CORRETORA DE SEGUROS EIRELI  "
             "01/12/202603/12/2026SUL AMERICA COMPANHIA DE SEGURO SAUDE    407BRASILIA - SUCURSAL                 7564041000000000 0"
             + "".join(f"{v:>15}" for v in vals)
             + f"   1{'ISENCAO 2  FATURA XX':<40}20104 728PME                      399999160 83578381 12487B3V   0        02447"
             "             0   0   1   1           0,00     0     0         200,03   4        0 ")
    [e] = ler(linha.encode("cp1252"), "SULAMERICA EXTRATOS.txt")
    assert e.codigo == "SULAMERICA-03122026" and not e.divergencias and not e.avisos
    assert e.bruto == Decimal("200.03") and e.liquido == Decimal("191.79")
    assert [(g.apolice, g.bruta) for g in e.grupos] == [("399999160", Decimal("200.03"))]


def _linha(fatura, vert, a, c, g, iss, liq, saldo_ant, saldo, cod, apol, nome, parcela, valor):
    f = [""] * CAMPOS_BRADESCO
    f[0], f[1], f[15], f[16], f[18], f[29], f[30], f[31], f[44] = "03/12/2026", fatura, vert, a, c, g, "AUTO", "0,00", "0,00"
    f[48], f[52], f[53], f[57], f[62] = "0,00", iss, liq, saldo_ant, saldo
    f[67], f[69], f[70], f[71], f[74] = apol, cod, nome, parcela, valor
    return ";".join(f)


def _bradesco_dv() -> bytes:
    txt = "Data Pagamento;Fatura;" + ";".join(["x"] * 93) + "\n"
    cab = ("900", "RE", "10,00", "10,00", "0,00", "0,00", "0,00", "0,00", "80,00")
    txt += _linha(*cab, "00927", "0000111", "CLIENTE UM                 COM.PG", "3", "R$ 10,00") + "\n"
    for p in (2, 3, 4):
        txt += _linha(*cab, "00120", "0000222", "CLIENTE DOIS                DV", str(p), "R$ 30,00") + "\n"
    return txt.encode("utf-8")


def test_bradesco_devolucao_com_saldo_a_recuperar(client, corretora):
    [e] = ler(_bradesco_dv(), "BRADESCO EXTRATOS.txt")
    assert not e.divergencias and "saldo a recuperar" in e.avisos[0]
    g = {x.cliente: x for x in e.grupos}
    assert g["CLIENTE DOIS"].bruta == Decimal("-90.00") and g["CLIENTE DOIS"].ramo == "AUTO"
    assert g["CLIENTE DOIS"].parcela_txt == "2, 3 e 4" and g["CLIENTE DOIS"].obs.startswith("ESTORNO")
    assert g["CLIENTE UM"].bruta == Decimal("10.00") and g["CLIENTE UM"].ramo == "RE"

    from app.models import ExtratoComissao, Pendencia
    from app.services import decisoes

    eid = corretora["id"]
    r = client.post(f"/api/entidades/{eid}/extratos-comissao/importar",
                    files=[("arquivos", ("BRADESCO EXTRATOS.txt", _bradesco_dv(), "text/plain"))])
    assert r.status_code == 200, r.text
    db = _db()
    ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.codigo == "BRADESCO-900"))
    assert ext.liquido == 0 and ext.recebido_valor == 0  # nada a receber: não fica esperando crédito
    assert not db.scalar(select(Pendencia).where(Pendencia.tipo.in_(("divergencia", "negativo")), Pendencia.status == "aberta"))
    decisoes.conciliar_receber(db, eid)


def test_credito_sem_extrato_vira_lancamento_manual_e_aprende(client, corretora):
    from app.models import Comissao, ContaFinanceira, ExtratoComissao, OrigemTransacao, Pendencia, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()
    ant = ExtratoComissao(entidade_id=eid, codigo="UNIMED-13102026", seguradora="UNIMED", data=date(2026, 10, 13),
                          bruto=Decimal("29.71"), iss=Decimal("0"), liquido=Decimal("29.71"), arquivo="planilha")
    db.add(ant)
    db.flush()
    db.add(Comissao(entidade_id=eid, extrato_id=ant.id, data=ant.data, seguradora="UNIMED", ramo="SAUDE", cliente="CARTEIRA",
                    bruta=Decimal("29.71"), liquida=Decimal("29.71"), origem="KETTE", hash="u1"))

    def credito(dt, h):
        t = Transacao(conta_id=conta.id, data=dt, valor=Decimal("29.71"), origem=OrigemTransacao.OFX, descricao="CRED TED",
                      contraparte_nome="UNIMED COOPERATIVA", hash=hashlib.sha256(h).hexdigest())
        db.add(t)
        return t

    ant.recebido_valor, ant.recebido_em = ant.liquido, ant.data  # recebido só pela planilha
    db.add(ExtratoComissao(entidade_id=eid, codigo="OUTRA-01112026", seguradora="PORTO", data=date(2026, 11, 1),
                           bruto=Decimal("50"), iss=Decimal("0"), liquido=Decimal("50")))
    t1 = credito(date(2026, 11, 10), b"u1")
    db.commit()
    decisoes.conciliar_receber(db, eid)
    p = db.scalar(select(Pendencia).where(Pendencia.tipo == "credito_sem_extrato", Pendencia.status == "aberta"))
    assert any(o["id"] == "manual" for o in p.opcoes)
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": "manual", "sempre": True})
    assert r.status_code == 200, r.text
    db.expire_all()
    ext = db.scalar(select(ExtratoComissao).where(ExtratoComissao.transacao_id == t1.id))
    [c] = db.scalars(select(Comissao).where(Comissao.extrato_id == ext.id)).all()
    assert (c.cliente, c.origem, c.produtor, c.parceiro, c.ramo, c.bruta) == ("CARTEIRA", "KETTE", None, None, "SAUDE", Decimal("29.71"))
    assert db.get(Transacao, t1.id).conciliada
    # próximo mês: lançado sozinho, sem pergunta
    t2 = credito(date(2026, 12, 10), b"u2")
    db.commit()
    decisoes.conciliar_receber(db, eid)
    db.expire_all()
    assert db.get(Transacao, t2.id).conciliada
    assert not db.scalar(select(Pendencia).where(Pendencia.tipo == "credito_sem_extrato", Pendencia.status == "aberta"))


def test_extrato_da_planilha_por_contrato_vira_por_segurado_ao_importar_o_arquivo(client, corretora):
    from app.models import Comissao, ExtratoComissao
    from app.services import comissoes
    from app.services.extratos_seguradoras import Extrato, Grupo

    eid = corretora["id"]
    db = _db()
    d = date(2026, 11, 24)
    ext = ExtratoComissao(entidade_id=eid, codigo="ODONTOPREV-24112026", seguradora="ODONTOPREV", data=d, bruto=Decimal("3.00"),
                          iss=Decimal("0"), liquido=Decimal("3.00"), arquivo="planilha", recebido_valor=Decimal("3.00"), recebido_em=d)
    db.add(ext)
    db.flush()
    for i, (ap, v) in enumerate((("111", "2.00"), ("222", "1.00"))):
        db.add(Comissao(entidade_id=eid, extrato_id=ext.id, data=d, apolice=ap, seguradora="ODONTOPREV", ramo="ODONTO",
                        cliente=f"EMPRESA {ap}", bruta=Decimal(v), liquida=Decimal(v), origem="KETTE", hash=f"pl{i}"))
    db.commit()
    gs = [Grupo("111", "ODONTO", n, Decimal("1.00"), origem_fixa="KETTE") for n in ("SEGURADO A", "SEGURADO B")]
    gs.append(Grupo("222", "ODONTO", "SEGURADO C", Decimal("1.00"), origem_fixa="KETTE"))
    comissoes.gravar(db, eid, [Extrato("ODONTOPREV-24112026", "ODONTOPREV", d, "arq", Decimal("3.00"), Decimal("0"),
                                       Decimal("3.00"), grupos=gs, linhas=3)], "ODONTOPREV.txt")
    db.expire_all()
    cs = db.scalars(select(Comissao).where(Comissao.extrato_id == ext.id)).all()
    assert sorted(c.cliente for c in cs) == ["SEGURADO A", "SEGURADO B", "SEGURADO C"]
    assert db.get(ExtratoComissao, ext.id).recebido_valor == Decimal("3.00")


def test_dois_extratos_pagos_num_credito_com_iss_recalculado(client, corretora):
    """Youse: 2 extratos no mesmo dia, um crédito só, R$ 2,24 acima do líquido somado (ISS calculado diferente)."""
    from app.models import Comissao, ContaFinanceira, ExtratoComissao, OrigemTransacao, Pendencia, TipoConta, Transacao
    from app.services import decisoes

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()
    d = date(2026, 11, 18)

    def extrato(cod, bruto, iss):
        e = ExtratoComissao(entidade_id=eid, codigo=cod, seguradora="YOUSE", data=d, bruto=Decimal(bruto), iss=Decimal(iss),
                            liquido=Decimal(bruto) - Decimal(iss))
        db.add(e)
        db.flush()
        db.add(Comissao(entidade_id=eid, extrato_id=e.id, data=d, seguradora="YOUSE", ramo="AUTO", cliente=f"CLIENTE {cod}",
                        bruta=Decimal(bruto), imposto=Decimal(iss), liquida=Decimal(bruto) - Decimal(iss), origem="KETTE", hash=cod))
        return e

    def credito(dt, valor, h):
        db.add(Transacao(conta_id=conta.id, data=dt, valor=Decimal(valor), origem=OrigemTransacao.OFX, descricao="TED",
                         contraparte_nome="Caixa Seguradora S a", hash=hashlib.sha256(h).hexdigest()))

    a, b = extrato("YOUSE-A", "1060.29", "43.58"), extrato("YOUSE-B", "2153.71", "88.52")
    credito(d, "3084.14", b"y1")
    db.commit()
    decisoes.conciliar_receber(db, eid)
    p = db.scalar(select(Pendencia).where(Pendencia.tipo == "credito_sem_extrato", Pendencia.status == "aberta"))
    assert p.opcoes[0]["id"] == f"varios:{a.id},{b.id}"
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": p.opcoes[0]["id"], "sempre": True})
    assert r.status_code == 200, r.text
    db.expire_all()
    a, b = db.get(ExtratoComissao, a.id), db.get(ExtratoComissao, b.id)
    assert a.liquido + b.liquido == Decimal("3084.14") and a.iss + b.iss == Decimal("129.86")
    assert a.transacao_id == b.transacao_id and a.recebido_valor == a.liquido
    assert sum(c.liquida for c in db.scalars(select(Comissao).where(Comissao.extrato_id.in_([a.id, b.id])))) == Decimal("3084.14")
    # próximo: aprendido, concilia sozinho
    d2 = date(2026, 12, 18)
    d = d2
    extrato("YOUSE-C", "100.00", "4.11")
    extrato("YOUSE-D", "200.00", "8.22")
    credito(d2, "287.80", b"y2")
    db.commit()
    assert decisoes.conciliar_receber(db, eid)["conciliados"] == 1


def test_dois_extratos_da_mesma_seguradora_no_mesmo_dia_nao_se_sobrepoem(client, corretora):
    """Allianz 01/12: dois PDFs com o mesmo código pela data (R$ 157,11 e R$ 138,41) pagos num Pix de R$ 295,52."""
    from app.models import ContaFinanceira, ExtratoComissao, OrigemTransacao, TipoConta, Transacao
    from app.services import comissoes, decisoes
    from app.services.extratos_seguradoras import Extrato, Grupo

    eid = corretora["id"]
    db = _db()
    d = date(2026, 12, 1)

    nomes = {"111111": "ANA FICTICIA", "222222": "BRUNO FICTICIO", "333333": "CARLA FICTICIA"}

    def ext(apolices: list[tuple[str, str]], bruto: str, iss: str) -> Extrato:
        gs = [Grupo(a, "AUTO", nomes[a], Decimal(v), parcela_fixa="1/10") for a, v in apolices]
        return Extrato("ALLIANZ-01122026", "ALLIANZ", d, "", Decimal(bruto), Decimal(iss), Decimal(bruto) - Decimal(iss), grupos=gs, linhas=len(gs))

    um = ext([("111111", "163.61")], "163.61", "6.50")
    dois = ext([("222222", "144.11"), ("333333", "0.02")], "144.13", "5.72")
    comissoes.gravar(db, eid, [um], "ALLIANZ_EXTRATO_01-12-2026_2.pdf")
    comissoes.gravar(db, eid, [dois], "ALLIANZ_EXTRATO_01-12-2026_1.pdf")
    db.commit()
    exts = db.scalars(select(ExtratoComissao).where(ExtratoComissao.seguradora == "ALLIANZ")).all()
    assert sorted(e.codigo for e in exts) == ["ALLIANZ-01122026", "ALLIANZ-01122026-2"]
    assert sorted(e.liquido for e in exts) == [Decimal("138.41"), Decimal("157.11")]
    # reimportar os dois não duplica nem troca um pelo outro
    comissoes.gravar(db, eid, [ext([("222222", "144.11"), ("333333", "0.02")], "144.13", "5.72")], "x.pdf")
    comissoes.gravar(db, eid, [ext([("111111", "163.61")], "163.61", "6.50")], "y.pdf")
    db.commit()
    assert len(db.scalars(select(ExtratoComissao).where(ExtratoComissao.seguradora == "ALLIANZ")).all()) == 2
    # o Pix com a soma concilia os dois
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Banco")
    db.add(conta)
    db.flush()
    db.add(Transacao(conta_id=conta.id, data=d, valor=Decimal("295.52"), origem=OrigemTransacao.OFX, descricao="Pix recebido Allianz",
                     contraparte_nome="Allianz Seguros S a", contraparte_documento="61573796000166", hash="allianz-pix"))
    db.commit()
    decisoes.conciliar_receber(db, eid)
    db.expire_all()
    exts = db.scalars(select(ExtratoComissao).where(ExtratoComissao.seguradora == "ALLIANZ")).all()
    assert all(e.transacao_id for e in exts), [(e.codigo, e.recebido_valor) for e in exts]
