"""Conciliação do contas a pagar com débitos do banco: 6 passadas, perguntas e aprendizado."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.db import get_db
from app.main import app
from app.models import (
    Categoria,
    ContaFinanceira,
    Contraparte,
    Frequencia,
    Natureza,
    OrigemTransacao,
    Pendencia,
    Recorrencia,
    StatusTitulo,
    TipoConta,
    TipoTitulo,
    Titulo,
    Transacao,
)
from app.services import decisoes
from app.services.conciliacao_pagar import conciliar_pagar, texto_bate

HOJE = date(2026, 11, 10)


def _db():
    return next(app.dependency_overrides[get_db]())


class Cenario:
    def __init__(self, eid):
        self.db, self.eid = _db(), eid
        self.conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
        self.db.add(self.conta)
        self.db.flush()
        self.n = 0

    def cp(self, nome):
        c = Contraparte(entidade_id=self.eid, nome=nome)
        self.db.add(c)
        self.db.flush()
        return c

    def cat(self, nome):
        return self.db.scalar(select(Categoria).where(Categoria.entidade_id == self.eid, Categoria.nome == nome))

    def titulo(self, desc, valor, venc, cp=None, cat=None, natureza=Natureza.FIXA, rec=None):
        t = Titulo(entidade_id=self.eid, tipo=TipoTitulo.PAGAR, descricao=desc, valor=Decimal(valor), vencimento=venc,
                   competencia=venc.replace(day=1), contraparte_id=cp.id if cp else None, categoria_id=cat.id if cat else None,
                   natureza=natureza, recorrencia_id=rec)
        self.db.add(t)
        self.db.flush()
        return t

    def debito(self, valor, dia, desc, cp=None, nome=None, cat=None):
        self.n += 1
        t = Transacao(conta_id=self.conta.id, data=dia, valor=-Decimal(valor), descricao=desc, origem=OrigemTransacao.OFX,
                      hash=hashlib.sha256(f"{self.n}{desc}".encode()).hexdigest(), contraparte_id=cp.id if cp else None,
                      contraparte_nome=nome or (cp.nome if cp else None), categoria_id=cat.id if cat else None)
        self.db.add(t)
        self.db.flush()
        return t

    def rodar(self, **kw):
        self.db.commit()
        return conciliar_pagar(self.db, self.eid, dias=400, **kw)


def test_seis_passadas(client, corretora):
    c = Cenario(corretora["id"])
    kette, cond, luz = c.cp("KETTE"), c.cp("CONDOMINIO MIX"), c.cp("NEOENERGIA")
    pro = c.titulo("PRO-LABORE 10/2026", "1780", date(2026, 11, 5), kette)
    ret = c.titulo("RETIRADA KETTE", "795", date(2026, 11, 6), kette)
    tx = c.titulo("TX COND SALA 102", "590", date(2026, 11, 5), cond)
    energia = c.titulo("NEOENERGIA SALA 104", "112.05", date(2026, 11, 20), luz, natureza=Natureza.VARIAVEL)
    va = c.cat("Benefícios")
    va1 = c.titulo("VA FABIANA 11/2026", "760", date(2026, 10, 27), cat=va)
    va2 = c.titulo("VA GIOVANNA 11/2026", "760", date(2026, 10, 27), cat=va)
    aluguel = c.titulo("ALUGUEL SALA", "1200", date(2026, 11, 5))

    d1 = c.debito("2575", date(2026, 11, 6), "PIX", kette)                          # fornecedor+valor (2 contas)
    d2 = c.debito("113.12", date(2026, 11, 16), "PIX", luz)                          # fornecedor+valor aprox. (variável)
    d3 = c.debito("520", date(2026, 11, 5), "DEB.TIT.COMPE TX COND SL 102")        # descrição+desconto
    d4 = c.debito("1520", date(2026, 10, 29), "PIX PEDIDO 701DA742", cat=va)       # categoria+valor (2 contas)
    d5 = c.debito("1200", date(2026, 11, 6), "PAG BOLETO")                          # valor+data
    res = c.rodar()
    assert res["conciliados"] == 5 and res["sem_conta"] == 0, res
    for tit in (pro, ret, tx, energia, va1, va2, aluguel):
        c.db.refresh(tit)
        assert tit.status == StatusTitulo.PAGO, tit.descricao
    assert tx.desconto == Decimal("70.00")
    assert energia.valor == Decimal("113.12")  # pago a mais: acréscimo
    assert all(d.conciliada for d in (d1, d2, d3, d4, d5))
    assert texto_bate("TX COND SL 104", "TX COND SALA 104") and not texto_bate("TX COND SL 104", "TX COND SALA 102")


def test_debito_sem_conta_pergunta_e_aprende(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    posto = c.cp("POSTO SHELL")
    c.titulo("CONTA QUALQUER", "999", date(2026, 11, 5))  # existe PAGAR, então débitos sem conta perguntam
    d = c.debito("150", date(2026, 11, 3), "COMPRA DEBITO", posto)
    c.rodar()
    p = c.db.scalar(select(Pendencia).where(Pendencia.tipo == "debito_sem_conta"))
    assert p and "POSTO SHELL" in p.titulo
    comb = c.cat("Material de escritório")
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder",
                    json={"opcao": "lancar", "valores": {"categoria_id": comb.id, "descricao": "ABASTECIMENTO"}, "sempre": True})
    assert r.status_code == 200, r.text
    novo = _db().scalar(select(Titulo).where(Titulo.descricao == "ABASTECIMENTO"))
    assert novo.status == StatusTitulo.PAGO and novo.categoria_id == comb.id

    # próximo abastecimento no mesmo posto: lançado sozinho, sem pergunta
    c2 = Cenario(eid)
    c2.debito("180", date(2026, 11, 9), "COMPRA DEBITO", c2.db.get(Contraparte, posto.id))
    res = c2.rodar()
    assert res["lancados_automaticamente"] == 1
    assert c2.db.scalar(select(Pendencia).where(Pendencia.tipo == "debito_sem_conta", Pendencia.status == "aberta")) is None
    assert d.id


def test_favorecido_desconhecido_vira_apelido_do_fornecedor(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    kette = c.cp("KETTE BARBARA SOARES FERREIRA")
    c.titulo("PRO-LABORE 10/2026", "1780", date(2026, 11, 5), kette)
    c.titulo("RETIRADA KETTE", "795", date(2026, 11, 6), kette)
    c.debito("2575", date(2026, 11, 6), "PIX EMITIDO", nome="Pagamento Pix ***.476.251-**")
    c.rodar()
    p = c.db.scalar(select(Pendencia).where(Pendencia.tipo == "debito_sem_conta"))
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder",
                    json={"opcao": "fornecedor", "valores": {"fornecedor": "kette"}, "sempre": True})
    assert r.status_code == 200, r.text
    db = _db()
    assert all(t.status == StatusTitulo.PAGO for t in db.scalars(select(Titulo).where(Titulo.contraparte_id == kette.id)))
    assert db.scalar(select(decisoes.RegraAprendida).where(decisoes.RegraAprendida.tipo == "favorecido"))


def test_recorrencia_com_valor_diferente_pergunta(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    claro = c.cp("CLARO")
    rec = Recorrencia(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao="CONTA CLARO", valor=Decimal("817.74"),
                      frequencia=Frequencia.MENSAL, inicio=date(2026, 1, 22), contraparte_id=claro.id, natureza=Natureza.VARIAVEL)
    c.db.add(rec)
    c.db.flush()
    c.titulo("CONTA CLARO 10/2026", "817.74", date(2026, 11, 22), claro, natureza=Natureza.VARIAVEL, rec=rec.id)
    c.debito("899.90", date(2026, 11, 20), "DEBITO AUTOMATICO", claro)
    res = c.rodar()
    assert res["conciliados"] == 1
    p = c.db.scalar(select(Pendencia).where(Pendencia.tipo == "recorrencia_valor"))
    assert p and "899.90" in p.titulo
    client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": "atualizar", "sempre": False})
    assert _db().get(Recorrencia, rec.id).valor == Decimal("899.90")


def test_um_pagamento_quita_varios_titulos(client, corretora):
    c = Cenario(corretora["id"])
    cat = c.cat("Benefícios")
    ts = [c.titulo(d, v, date(2026, 11, 27), cat=cat) for d, v in
          (("FABIANA VA 12/2026", "400"), ("GIOVANNA VA 12/2026", "760"), ("FABIANA VT 12/2026", "77"), ("GIOVANNA VT 12/2026", "165"))]
    c.titulo("OUTRA CONTA", "999", date(2026, 11, 28))
    d = c.debito("1402", date(2026, 11, 30), "Pix enviado Caju 33.449.007 0001", cat=cat)
    c.db.commit()
    eid = corretora["id"]
    r = client.get(f"/api/entidades/{eid}/conciliacao/{d.id}/abertos").json()
    assert sorted(r["sugestao"]) == sorted(t.id for t in ts)  # achou a combinação que fecha R$ 1.402
    errado = client.post(f"/api/entidades/{eid}/conciliacao/vincular-varios", json={"transacao_id": d.id, "titulo_ids": [ts[0].id, ts[1].id]})
    assert errado.status_code == 422 and "somam" in errado.json()["detail"]
    ok = client.post(f"/api/entidades/{eid}/conciliacao/vincular-varios", json={"transacao_id": d.id, "titulo_ids": r["sugestao"]})
    assert ok.status_code == 200 and all(t["status"] == "pago" for t in ok.json())


def test_pagamento_de_varios_titulos_aprendido_vira_automatico(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    cat = c.cat("Benefícios")
    nov = [c.titulo(dsc, v, date(2026, 10, 27), cat=cat) for dsc, v in (("VA A 11/2026", "400"), ("VT A 11/2026", "77"))]
    d1 = c.debito("477", date(2026, 10, 30), "Pix enviado Caju 33.449.007 0001")
    d1.complemento = "Pedido aaa111 33.449.007/0001-44"
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/conciliacao/vincular-varios", json={"transacao_id": d1.id, "titulo_ids": [t.id for t in nov]})
    assert r.status_code == 200, r.text

    # mês seguinte: outro pedido, outros valores; nenhuma pergunta, quita sozinho
    c2 = Cenario(eid)
    dez = [c2.titulo(dsc, v, date(2026, 11, 27), cat=c2.cat("Benefícios")) for dsc, v in (("VA A 12/2026", "420"), ("VT A 12/2026", "80"))]
    c2.titulo("ALUGUEL", "1200", date(2026, 11, 27))
    d2 = c2.debito("500", date(2026, 11, 30), "Pix enviado Caju 33.449.007 0001")
    d2.complemento = "Pedido bbb222 33.449.007/0001-44"
    res = c2.rodar()
    assert res["conciliados"] >= 1
    for t in dez:
        c2.db.refresh(t)
        assert t.status == StatusTitulo.PAGO


def test_liga_ao_banco_o_que_a_planilha_ja_baixou(client, corretora):
    from app.models import Baixa, ExtratoComissao

    eid = corretora["id"]
    c = Cenario(eid)
    tit = c.titulo("ALUGUEL 11/2026", "1200", date(2026, 11, 5))
    tit.baixas.append(Baixa(data=date(2026, 11, 5), valor=Decimal("1200")))  # planilha: PAGO, sem banco
    tit.status = StatusTitulo.PAGO
    ext = ExtratoComissao(entidade_id=eid, codigo="AKAD-9", seguradora="AKAD", data=date(2026, 11, 3), bruto=Decimal("150"),
                          iss=Decimal("4.25"), liquido=Decimal("145.75"), recebido_valor=Decimal("145.75"), recebido_em=date(2026, 11, 4))
    c.db.add(ext)
    d = c.debito("1200", date(2026, 11, 6), "PAG BOLETO")
    cr = Transacao(conta_id=c.conta.id, data=date(2026, 11, 4), valor=Decimal("145.75"), descricao="AKAD SEGUROS CRED TED",
                   origem=OrigemTransacao.OFX, hash="cr-akad")
    c.db.add(cr)
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/conciliacao/automatica").json()
    assert r["conciliadas"] >= 2
    db = _db()
    assert db.get(Transacao, d.id).conciliada and db.get(Transacao, cr.id).conciliada
    assert db.get(ExtratoComissao, ext.id).transacao_id == cr.id


def test_previsao_com_outro_valor_ajusta_ao_pago_e_aprende(client, corretora):
    """Salário que muda todo mês: vincular à previsão com outro valor ajusta o título ao pago; o mês seguinte é sozinho."""
    eid = corretora["id"]
    c = Cenario(eid)
    cat = c.cat("Salários")
    rec = Recorrencia(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao="SALARIO FULANA {COMP}", valor=Decimal("1644.12"),
                      frequencia=Frequencia.MENSAL, inicio=date(2026, 1, 6), natureza=Natureza.VARIAVEL)
    c.db.add(rec)
    c.db.flush()
    nov = c.titulo("SALARIO FULANA 11/2026", "1644.12", date(2026, 12, 6), cat=cat, natureza=Natureza.VARIAVEL, rec=rec.id)
    dez = c.titulo("SALARIO FULANA 12/2026", "1644.12", date(2027, 1, 7), cat=cat, natureza=Natureza.VARIAVEL, rec=rec.id)
    c.titulo("OUTRA PESSOA 11/2026", "1644.12", date(2026, 12, 6), cat=cat)
    d1 = c.debito("2025.93", date(2026, 12, 4), "Pix enviado Fulana Beatriz Mor", nome="Fulana Beatriz Mor")
    c.db.commit()
    r = client.post(f"/api/entidades/{eid}/conciliacao/vincular-varios", json={"transacao_id": d1.id, "titulo_ids": [nov.id]})
    assert r.status_code == 200, r.text
    assert (r.json()[0]["status"], Decimal(r.json()[0]["valor"])) == ("pago", Decimal("2025.93"))
    c2 = Cenario(eid)
    c2.debito("1830.40", date(2027, 1, 5), "Pix enviado Fulana Beatriz Mor", nome="Fulana Beatriz Mor")
    assert c2.rodar()["conciliados"] == 1
    t = c2.db.get(Titulo, dez.id)
    c2.db.refresh(t)
    assert t.valor == Decimal("1830.40") and t.status == StatusTitulo.PAGO


def test_pagamento_ao_posto_sugere_combustivel_e_nao_conta_de_valor_parecido(client, corretora):
    from app.models import Categoria

    eid = corretora["id"]
    c = Cenario(eid)
    outra = c.cat("Material de escritório")
    comb = Categoria(entidade_id=eid, nome="Combustível", grupo_dre=outra.grupo_dre)
    c.db.add(comb)
    c.db.flush()
    c.titulo("PARCEIRO ZEFERINO", "229.30", date(2026, 12, 15))
    c.debito("226.18", date(2026, 12, 4), "Pix enviado Auto Posto Ficticio PIX EMITIDO OUTRA IF", nome="Auto Posto Ficticio LTDA")
    c.rodar()
    p = c.db.scalar(select(Pendencia).where(Pendencia.tipo == "debito_sem_conta", Pendencia.status == "aberta"))
    assert p.sugestao == f"lancar_cat:{comb.id}", (p.sugestao, p.opcoes)
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": p.sugestao, "sempre": True})
    assert r.status_code == 200, r.text
    c.db.expire_all()
    assert c.db.scalar(select(Titulo).where(Titulo.categoria_id == comb.id)).status == StatusTitulo.PAGO


def test_pix_para_funcionaria_sugere_as_contas_dela_e_nao_a_de_valor_parecido(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    c.titulo("MKT FICTICIO 06/2026", "1500.00", date(2026, 12, 15))
    sal = c.titulo("SALARIO FULANA SOUZA 11/2026", "1644.12", date(2026, 12, 6), cat=c.cat("Salários"))
    c.titulo("COMISSAO FULANA SOUZA 09/2026", "1318.61", date(2026, 12, 19))
    c.debito("1507.92", date(2026, 12, 4), "Pix enviado Fulana Rodrigues Sou PIX EMITIDO OUTRA IF",
             nome="Pix PIX EMITIDO OUTRA IF Pix enviado Fulana Rodrigues Souza ***.503.601-** FA")
    c.rodar()
    p = c.db.scalar(select(Pendencia).where(Pendencia.tipo == "debito_sem_conta", Pendencia.status == "aberta"))
    ids = [o["id"] for o in p.opcoes]
    assert p.sugestao == f"tit:{sal.id}" and ids.index(f"tit:{sal.id}") < 3, (p.sugestao, p.opcoes)


def test_estorno_anula_um_dos_pagamentos_e_o_outro_continua(client, corretora):
    from app.models import Transacao

    eid = corretora["id"]
    c = Cenario(eid)
    c.titulo("CONTA QUALQUER", "999", date(2026, 11, 5))
    p1 = c.debito("226.18", date(2026, 12, 4), "Pix enviado Auto Posto Ficticio PIX EMITIDO OUTRA IF", nome="Auto Posto Ficticio LTDA")
    p2 = c.debito("226.18", date(2026, 12, 4), "Pix enviado Auto Posto Ficticio PIX EMITIDO OUTRA IF", nome="Auto Posto Ficticio LTDA")
    p1.contraparte_documento = p2.contraparte_documento = "11222333000181"
    c.n += 1
    est = Transacao(conta_id=c.conta.id, data=date(2026, 12, 4), valor=Decimal("226.18"), origem=p1.origem,
                    descricao="Estorno Pix 11.222.333/0001-81 ESTORNO PIX EMITIDO", hash="estorno-teste",
                    contraparte_nome="Auto Posto Ficticio LTDA")
    c.db.add(est)
    c.rodar()
    c.db.expire_all()
    est = c.db.get(Transacao, est.id)
    pares = [t for t in (c.db.get(Transacao, p1.id), c.db.get(Transacao, p2.id)) if t.categoria_origem == "estorno"]
    assert est.conciliada and est.categoria_origem == "estorno" and len(pares) == 1
    perg = c.db.scalars(select(Pendencia).where(Pendencia.tipo == "debito_sem_conta", Pendencia.status == "aberta")).all()
    assert len(perg) == 1  # só o abastecimento que valeu continua perguntando
    # a Central não pergunta a categoria do estorno
    from app.services import decisoes

    decisoes.gerar_categorias(c.db, eid)
    assert not c.db.scalars(select(Pendencia).where(Pendencia.tipo == "categoria", Pendencia.status == "aberta")).all()


def test_pix_antigo_nao_quita_conta_do_mes_seguinte_e_versao_anterior_desfeita(client, corretora):
    from app.models import Baixa

    c = Cenario(corretora["id"])
    pessoa = c.cp("FULANO PRESTADOR")
    nov = c.titulo("NFS 2 - FULANO", "700", date(2026, 11, 10), pessoa)
    dez = c.titulo("NFS 3 - FULANO", "700", date(2026, 12, 10), pessoa)
    c.debito("700", date(2026, 11, 9), "PIX", pessoa)
    c.debito("700", date(2026, 10, 20), "PIX", pessoa)  # 51 dias antes de dezembro: não quita sozinho
    c.rodar()
    for t in (nov, dez):
        c.db.refresh(t)
    assert nov.status == StatusTitulo.PAGO and dez.status == StatusTitulo.ABERTO
    # baixa automática da versão anterior (Pix 35 dias antes do vencimento) é desfeita; a manual fica
    out = c.titulo("NFS 4 - FULANO", "700", date(2027, 1, 10), pessoa)
    jan = c.titulo("NFS 5 - FULANO", "700", date(2027, 2, 10), pessoa)
    t_out, t_jan = c.debito("700", date(2026, 12, 6), "PIX", pessoa), c.debito("700", date(2027, 1, 6), "PIX", pessoa)
    for tit, t in ((out, t_out), (jan, t_jan)):
        c.db.add(Baixa(titulo_id=tit.id, transacao_id=t.id, data=t.data, valor=Decimal("700")))
        t.conciliada, tit.status = True, StatusTitulo.PAGO
    out.observacao = "conciliado (fornecedor+valor)"
    c.rodar()
    for t in (out, jan, dez):
        c.db.refresh(t)
    assert out.status == StatusTitulo.ABERTO and not out.observacao
    assert dez.status == StatusTitulo.PAGO and dez.baixas[0].transacao_id == t_out.id  # o Pix de 06/12 era de dezembro
    assert jan.status == StatusTitulo.PAGO
    # a tela mostra qual lançamento do banco quitou e permite desfazer
    eid = corretora["id"]
    lst = {t["descricao"]: t for t in client.get(f"/api/entidades/{eid}/titulos?tipo=pagar").json()}
    b = lst["NFS 3 - FULANO"]["baixas"][0]
    assert b["transacao_descricao"] == "PIX"
    r = client.delete(f"/api/entidades/{eid}/titulos/{lst['NFS 3 - FULANO']['id']}/baixas/{b['id']}")
    assert r.status_code == 200 and r.json()["status"] == "aberto"


def test_revisao_das_baixas_automaticas(client, corretora):
    c = Cenario(corretora["id"])
    p = c.cp("FULANO REVISAO")
    cedo = c.titulo("NFS 9 - FULANO", "500", date(2026, 11, 10), p)
    tarde = c.titulo("NFS 8 - FULANO", "500", date(2026, 10, 10), p)
    c.debito("500", date(2026, 11, 7), "PIX FULANO", p)
    c.debito("500", date(2026, 10, 12), "PIX FULANO", p)
    c.rodar()
    r = client.get(f"/api/entidades/{corretora['id']}/titulos/baixas-automaticas?desde=2026-01-01")
    assert r.status_code == 200, r.text
    lst = [x for x in r.json() if "FULANO" in x["descricao"]]
    assert [(x["descricao"], x["dias"]) for x in lst] == [("NFS 9 - FULANO", -3), ("NFS 8 - FULANO", 2)]
    assert lst[0]["automatica"] and lst[0]["regra"] == "fornecedor+valor" and lst[0]["banco"] == "PIX FULANO"
    assert {cedo.id, tarde.id} == {x["titulo_id"] for x in lst}


def test_desvincular_lancamento_do_banco_nao_volta_a_ligar(client, corretora):
    c = Cenario(corretora["id"])
    eid = corretora["id"]
    p = c.cp("CICLANO VINCULO")
    errada = c.titulo("NFS 1 - CICLANO", "300", date(2026, 11, 12), p)
    trn = c.debito("300", date(2026, 11, 10), "PIX CICLANO", p)
    c.rodar()
    c.db.refresh(errada)
    assert errada.status == StatusTitulo.PAGO
    lst = client.get(f"/api/entidades/{eid}/transacoes?data_de=2026-11-10&data_ate=2026-11-10").json()
    t = next(x for x in lst if x["id"] == trn.id)
    assert [(v["tipo"], v["descricao"]) for v in t["vinculos"]] == [("pagar", "NFS 1 - CICLANO")]
    r = client.post(f"/api/entidades/{eid}/transacoes/{trn.id}/desvincular")
    assert r.status_code == 200, r.text
    assert r.json()["vinculos"] == [] and not r.json()["conciliada"]
    c.rodar()  # a conciliação roda de novo: o par desfeito não volta
    c.db.expire_all()
    assert c.db.get(Titulo, errada.id).status == StatusTitulo.ABERTO
    # outra conta certa do mesmo valor ainda pode receber o lançamento
    certa = c.titulo("NFS 0 - CICLANO", "300", date(2026, 11, 9), p)
    c.rodar()
    c.db.expire_all()
    assert c.db.get(Titulo, certa.id).status == StatusTitulo.PAGO


def test_desfazer_baixa_desfaz_desconto_juros_e_conta_lancada_do_banco(client, corretora):
    from app.models import Baixa, RegraAprendida
    from app.services.conciliacao_pagar import _limpar_desfeitos

    eid = corretora["id"]
    c = Cenario(eid)
    p = c.cp("ZETA SERVICOS")
    # pago a menos (desconto) e pago a mais (juros) pela passada de valor aproximado de conta variável
    menos = c.titulo("NFS 1 - ZETA", "100", date(2026, 11, 10), p, natureza=Natureza.VARIAVEL)
    mais = c.titulo("NFS 2 - ZETA", "200", date(2026, 11, 20), p, natureza=Natureza.VARIAVEL)
    d1 = c.debito("97", date(2026, 11, 10), "PIX ZETA", p)
    d2 = c.debito("204", date(2026, 11, 20), "PIX ZETA", p)
    c.rodar()
    c.db.expire_all()
    m1, m2 = c.db.get(Titulo, menos.id), c.db.get(Titulo, mais.id)
    assert m1.status == StatusTitulo.PAGO and m2.status == StatusTitulo.PAGO
    assert m1.desconto == Decimal("3") and m2.valor == Decimal("204")
    for trn in (d1, d2):
        assert client.post(f"/api/entidades/{eid}/transacoes/{trn.id}/desvincular").status_code == 200
    c.db.expire_all()
    m1, m2 = c.db.get(Titulo, menos.id), c.db.get(Titulo, mais.id)
    assert (m1.status, m1.desconto, m1.valor) == (StatusTitulo.ABERTO, Decimal("0"), Decimal("100"))
    assert (m2.status, m2.valor) == (StatusTitulo.ABERTO, Decimal("200"))
    assert "conciliado" not in (m1.observacao or "") and "acréscimo" not in (m2.observacao or "")
    # conta criada a partir do lançamento do banco: desvincular cancela (não vira conta em aberto)
    trn = c.debito("15", date(2026, 11, 5), "TARIFA X")
    from app.services.conciliacao_pagar import _lancar_pago

    lanc = _lancar_pago(c.db, eid, trn, None, None, "TARIFA X")
    c.db.commit()
    assert client.post(f"/api/entidades/{eid}/transacoes/{trn.id}/desvincular").status_code == 200
    c.db.expire_all()
    assert c.db.get(Titulo, lanc.id).status == StatusTitulo.CANCELADO
    # versão anterior: baixa removida sem limpar o resto -> a conciliação limpa sozinha
    velho = c.titulo("NFS 3 - ZETA", "50", date(2026, 11, 25), p)
    velho.desconto, velho.observacao = Decimal("5"), "conciliado (fornecedor+desconto)"
    c.db.commit()
    assert _limpar_desfeitos(c.db, eid) >= 1
    assert (velho.desconto, velho.observacao, velho.status) == (Decimal("0"), None, StatusTitulo.ABERTO)
    # recusa sobrevive à reimportação do lançamento (id novo, mesmo hash)
    h, conta = d1.hash, d1.conta_id
    c.db.delete(c.db.get(Transacao, d1.id))
    c.db.commit()
    novo = Transacao(conta_id=conta, data=date(2026, 11, 10), valor=Decimal("-97"), descricao="PIX ZETA",
                     origem=OrigemTransacao.OFX, hash=h, contraparte_id=p.id, contraparte_nome=p.nome)
    c.db.add(novo)
    c.db.commit()
    assert f"{novo.id}:tit:{menos.id}" in decisoes.vinculos_recusados(c.db, eid)
    c.rodar()
    c.db.expire_all()
    assert not c.db.scalar(select(Baixa).where(Baixa.transacao_id == novo.id, Baixa.titulo_id == menos.id))
    assert c.db.scalar(select(RegraAprendida).where(RegraAprendida.chave == f"{d1.id}:tit:{menos.id}")).acao["hash"] == h


def test_lancamento_manual_cedo_nao_e_desfeito_por_marca_antiga(client, corretora):
    from app.models import Baixa
    from app.services.conciliacao import vincular

    eid = corretora["id"]
    c = Cenario(eid)
    p = c.cp("OMEGA LTDA")
    tit = c.titulo("NFS 7 - OMEGA", "300", date(2026, 11, 12), p)
    errado = c.debito("300", date(2026, 11, 11), "PIX OMEGA", p)
    c.rodar()
    c.db.expire_all()
    assert "conciliado (" in c.db.get(Titulo, tit.id).observacao
    client.post(f"/api/entidades/{eid}/transacoes/{errado.id}/desvincular")
    certo = c.debito("300", date(2026, 10, 30), "PIX OMEGA ANTECIPADO", p)
    c.db.commit()
    t = c.db.get(Titulo, tit.id)
    c.db.refresh(t)
    vincular(c.db, certo, t)  # o usuário liga à mão um pagamento adiantado (13 dias antes)
    c.db.commit()
    c.rodar()
    c.db.expire_all()
    assert c.db.scalar(select(Baixa).where(Baixa.transacao_id == certo.id, Baixa.titulo_id == tit.id))
    assert c.db.get(Titulo, tit.id).status == StatusTitulo.PAGO
