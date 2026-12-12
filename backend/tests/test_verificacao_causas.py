"""Causas achadas na verificação dos dados da homologação (desde 01/10/2026) e a limpeza do que ficou errado:
- conta/extrato pago antes do 1º extrato do banco importado não é "sem banco" (não há lançamento para ligar);
- linhas diferentes da planilha com vencimentos diferentes (retirada do sócio várias vezes no mês) não são repetidas;
- extrato pago em dois créditos fica ligado aos dois (antes: só ao 1º, e o 2º "conciliado" sem nada);
- débito ligado pela versão anterior a uma conta que só vencia 30 dias depois, enquanto a planilha deu a conta certa
  como paga sem banco: o débito passa para a conta certa e a outra volta a ficar em aberto."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models import (
    Baixa,
    ExtratoComissao,
    ExtratoCredito,
    OrigemTransacao,
    StatusTitulo,
    Titulo,
    Transacao,
)
from app.services import decisoes, extrato_creditos, integridade
from app.services.conciliacao import conciliar_entidade

from tests.test_conciliacao_pagar import Cenario


def _v(db, eid, desde=date(2026, 10, 1)):
    return {v.codigo: v for v in integridade.verificar(db, eid, desde=desde, hoje=date(2026, 12, 10))}


def _credito(c: Cenario, valor, dia, nome="BRADESCO AUTO RE CIA SEGUROS"):
    c.n += 1
    t = Transacao(conta_id=c.conta.id, data=dia, valor=Decimal(valor), descricao=f"{nome} CRED.TED", origem=OrigemTransacao.OFX,
                  hash=hashlib.sha256(f"cr{c.n}".encode()).hexdigest(), contraparte_nome=nome)
    c.db.add(t)
    c.db.flush()
    return t


def _paga_planilha(c: Cenario, tit: Titulo, dia: date) -> None:
    c.db.add(Baixa(titulo_id=tit.id, data=dia, valor=tit.valor))
    tit.status = StatusTitulo.PAGO


def test_antes_do_extrato_do_banco_nao_e_sem_banco(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    out = c.titulo("GARAGEM 09/2026", "350", date(2026, 10, 1))
    _paga_planilha(c, out, date(2026, 10, 2))  # outubro: o banco só foi importado a partir de 03/11
    nov = c.titulo("GARAGEM 10/2026", "350", date(2026, 11, 10))
    _paga_planilha(c, nov, date(2026, 11, 10))  # novembro: o banco está no sistema, devia estar ligado
    c.db.add(ExtratoComissao(entidade_id=eid, codigo="SUHAI-1", seguradora="SUHAI", data=date(2026, 10, 1),
                             bruto=Decimal("200"), liquido=Decimal("186.63"), recebido_valor=Decimal("186.63"),
                             recebido_em=date(2026, 10, 1), arquivo="planilha"))
    c.db.add(ExtratoComissao(entidade_id=eid, codigo="SUHAI-2", seguradora="SUHAI", data=date(2026, 11, 12),
                             bruto=Decimal("100"), liquido=Decimal("90"), recebido_valor=Decimal("90"),
                             recebido_em=date(2026, 11, 12), arquivo="planilha"))
    c.debito("10", date(2026, 11, 3), "TARIFA")
    c.debito("20", date(2026, 12, 7), "TARIFA")
    c.db.commit()
    vs = _v(c.db, eid)
    assert [i["titulo_id"] for i in vs["baixa_sem_banco"].itens] == [nov.id]
    assert [i["codigo"] for i in vs["extrato_so_planilha"].itens] == ["SUHAI-2"]
    assert "03/11/2026 a 07/12/2026" in vs["baixa_sem_banco"].como_corrigir


def test_sem_extrato_do_banco_nada_e_sem_banco(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    t = c.titulo("ALUGUEL", "100", date(2026, 11, 5))
    _paga_planilha(c, t, date(2026, 11, 5))
    c.db.commit()
    vs = _v(c.db, eid)
    assert vs["baixa_sem_banco"].total == 0 and "Nenhum extrato do banco" in vs["baixa_sem_banco"].como_corrigir


def test_linhas_diferentes_da_planilha_nao_sao_repetidas(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    k = c.cp("KETTE")
    for cod, dia in (("M0715", 11), ("M0724", 15), ("M0759", 24), ("M0764", 25), ("M0765", 25)):
        t = c.titulo("RETIRADA KETTE", "300", date(2026, 10, dia), k)
        t.codigo_externo = cod
    sem_codigo = [c.titulo("INTERNET 10/2026", "99.90", date(2026, 10, d)) for d in (20, 21)]  # lançada 2x à mão
    c.db.commit()
    dup = _v(c.db, eid)["conta_duplicada"]
    # só as duas do mesmo dia (pode ser repetição na planilha) e as lançadas à mão
    assert sorted(i["descricao"] for i in dup.itens) == ["INTERNET 10/2026", "RETIRADA KETTE"]
    ret = next(i for i in dup.itens if i["descricao"] == "RETIRADA KETTE")
    assert ret["vencimento"] == "2026-10-25" and ret["outra"].startswith("venc. 25/10")
    assert {i["titulo_id"] for i in dup.itens} & {x.id for x in sem_codigo}


def _extrato(c, codigo, dia, liquido, **kw):
    e = ExtratoComissao(entidade_id=c.eid, codigo=codigo, seguradora="BRADESCO", data=dia, bruto=Decimal(liquido) + 40,
                        iss=Decimal("40"), liquido=Decimal(liquido), arquivo=kw.pop("arquivo", "BRADESCO.pdf"), **kw)
    c.db.add(e)
    c.db.flush()
    return e


def test_extrato_pago_em_dois_creditos_fica_ligado_aos_dois(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    e = _extrato(c, "BRADESCO-28003583", date(2026, 11, 6), "853.18")
    t1 = _credito(c, "42.36", date(2026, 11, 6))
    t2 = _credito(c, "810.82", date(2026, 11, 6))
    c.db.commit()
    decisoes.conciliar_receber(c.db, eid)
    c.db.expire_all()
    assert e.recebido_valor == Decimal("853.18")
    assert {e.transacao_id} | {r.transacao_id for r in c.db.scalars(select(ExtratoCredito))} == {t1.id, t2.id}
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert vs["soma_vinculos"].total == 0 and vs["conciliado_sem_vinculo"].total == 0
    assert vs["banco_sem_vinculo"].total == 0
    # o lançamento mostra o extrato nos dois créditos
    r = client.get(f"/api/entidades/{eid}/transacoes?data_de=2026-11-01&data_ate=2026-11-30")
    assert r.status_code == 200, r.text
    vinc = {x["id"]: x["vinculos"] for x in r.json()}
    assert vinc[t1.id] and vinc[t2.id]
    # desvincular o 2º crédito solta o extrato inteiro: os dois voltam para a conciliação
    r = client.post(f"/api/entidades/{eid}/transacoes/{t2.id}/desvincular")
    assert r.status_code == 200, r.text
    c.db.expire_all()
    assert e.transacao_id is None and e.recebido_valor is None
    assert not c.db.scalars(select(ExtratoCredito)).all()
    assert not c.db.get(Transacao, t1.id).conciliada and not c.db.get(Transacao, t2.id).conciliada


def test_extrato_ligado_so_ao_1o_credito_pela_versao_anterior_e_completado(client, corretora):
    """Como ficou no banco: extrato ligado ao crédito de R$ 42,36, o de R$ 810,82 marcado como conciliado sem nada."""
    eid = corretora["id"]
    c = Cenario(eid)
    t1 = _credito(c, "42.36", date(2026, 11, 6))
    t2 = _credito(c, "810.82", date(2026, 11, 6))
    outro = _credito(c, "810.82", date(2026, 11, 6), nome="OUTRO PAGADOR")  # mesmo valor, outro pagador: não entra
    outro.conciliada = True
    e = _extrato(c, "BRADESCO-28003583", date(2026, 11, 6), "853.18", recebido_valor=Decimal("853.18"),
                 recebido_em=date(2026, 11, 6), transacao_id=t1.id)
    t1.conciliada = t2.conciliada = True
    c.db.commit()
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert [i["transacao_id"] for i in vs["soma_vinculos"].itens] == [t1.id]  # o erro que a verificação mostrava
    decisoes.conciliar_receber(c.db, eid)
    c.db.expire_all()
    assert [r.transacao_id for r in c.db.scalars(select(ExtratoCredito))] == [t2.id]
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert vs["soma_vinculos"].total == 0
    assert [i["transacao_id"] for i in vs["conciliado_sem_vinculo"].itens] == [outro.id]
    assert extrato_creditos.completar_antigos(c.db, eid) == 0  # não refaz


def test_debito_ligado_a_conta_de_30_dias_depois_volta_para_a_conta_paga_pela_planilha(client, corretora):
    """HELVIS: débito de 10/11 ligado (versão anterior) à "NFS 3 - HELVIS 04/2026", que vence 10/12; a planilha deu
    "NFS - HELVIS 11/2026" (venc. 10/11) como paga em 10/11 sem banco: o mesmo pagamento contava duas vezes."""
    eid = corretora["id"]
    c = Cenario(eid)
    h = c.cp("HELVIS HONORARIOS")
    certa = c.titulo("NFS - HELVIS 11/2026", "700", date(2026, 11, 10), h)
    _paga_planilha(c, certa, date(2026, 11, 10))
    errada = c.titulo("NFS 3 - HELVIS 04/2026", "700", date(2026, 12, 10), h)
    d = c.debito("700", date(2026, 11, 10), "PIX", h)
    c.db.add(Baixa(titulo_id=errada.id, transacao_id=d.id, data=d.data, valor=Decimal("700")))
    errada.status, errada.observacao = StatusTitulo.PAGO, "Planilha (MIGRADO CA) · conciliado (fornecedor+valor)"
    d.conciliada = True
    c.db.commit()
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert vs["baixa_sem_banco"].itens[0]["no_banco"] == "10/11 HELVIS HONORARIOS — ligado a: NFS 3 - HELVIS 04/2026"
    conciliar_entidade(c.db, eid)
    c.db.expire_all()
    assert [b.transacao_id for b in c.db.get(Titulo, certa.id).baixas] == [d.id]
    e = c.db.get(Titulo, errada.id)
    assert e.status == StatusTitulo.ABERTO and not e.baixas and "conciliado (" not in (e.observacao or "")
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert vs["baixa_sem_banco"].total == 0 and vs["baixa_antecipada"].total == 0


def test_palpite_automatico_dentro_do_prazo_perde_para_a_planilha(client, corretora):
    """Débito ligado sozinho (dentro dos 5 dias) a outra conta do mesmo fornecedor e valor; a planilha deu outra
    conta como paga naquele dia: o débito vai para a da planilha. Vínculo feito à mão não é mexido."""
    eid = corretora["id"]
    c = Cenario(eid)
    t = c.cp("TRUST LIFE SEGUROS")
    plan = c.titulo("TRUST 10/2026", "613.09", date(2026, 11, 10), t)
    _paga_planilha(c, plan, date(2026, 11, 16))
    palpite = c.titulo("TRUST 11/2026", "613.09", date(2026, 11, 18), t)
    d = c.debito("613.09", date(2026, 11, 16), "PIX", t)
    c.db.add(Baixa(titulo_id=palpite.id, transacao_id=d.id, data=d.data, valor=Decimal("613.09")))
    palpite.status, palpite.observacao = StatusTitulo.PAGO, "conciliado (fornecedor+valor)"
    d.conciliada = True
    # à mão: fica
    plan2 = c.titulo("ALUGUEL 11/2026", "900", date(2026, 11, 5), t)
    _paga_planilha(c, plan2, date(2026, 11, 5))
    mao = c.titulo("ALUGUEL 12/2026", "900", date(2026, 11, 7), t)
    d2 = c.debito("900", date(2026, 11, 5), "PIX", t)
    c.db.add(Baixa(titulo_id=mao.id, transacao_id=d2.id, data=d2.data, valor=Decimal("900")))
    mao.status = StatusTitulo.PAGO
    d2.conciliada = True
    c.db.commit()
    conciliar_entidade(c.db, eid)
    c.db.expire_all()
    assert [b.transacao_id for b in c.db.get(Titulo, plan.id).baixas] == [d.id]
    assert c.db.get(Titulo, palpite.id).status == StatusTitulo.ABERTO
    assert "baixa automática desfeita" in c.db.get(Titulo, palpite.id).observacao
    assert [b.transacao_id for b in c.db.get(Titulo, mao.id).baixas] == [d2.id]
    assert [b.transacao_id for b in c.db.get(Titulo, plan2.id).baixas] == [None]


def _tr(c: Cenario, valor, dia, desc, compl=None, cat=None, conciliada=False, origem=None):
    c.n += 1
    t = Transacao(conta_id=c.conta.id, data=dia, valor=Decimal(valor), descricao=desc, complemento=compl,
                  origem=OrigemTransacao.OFX, hash=hashlib.sha256(f"e{c.n}".encode()).hexdigest(),
                  categoria_id=cat.id if cat else None, categoria_origem=origem, conciliada=conciliada)
    c.db.add(t)
    c.db.flush()
    return t


def _prolabore(c: Cenario):
    """Pró-labore de 25/11: Pix enviado, devolvido no mesmo dia (estorno), e refeito em 26/11. A planilha deu a conta de
    10/2026 como paga em 25/11 (o Pix que voltou) e a de 11/2026 em 26/11."""
    k = c.cp("KETTE")
    out = c.titulo("PRO-LABORE KETTE 10/2026", "1780", date(2026, 11, 25), k)
    nov = c.titulo("PRO-LABORE KETTE 11/2026", "1780", date(2026, 12, 25), k)
    _paga_planilha(c, out, date(2026, 11, 25))
    _paga_planilha(c, nov, date(2026, 11, 26))
    aporte = c.cat("Aporte de sócios") or c.cat("Benefícios")
    pix = _tr(c, "-1780", date(2026, 11, 25), "Pix enviado Kette Barbara Soares PIX EMITIDO OUTRA IF",
              "Pix enviado Kette Barbara Soares Ferreira ***.476.251-** pro labore")
    est = _tr(c, "1780", date(2026, 11, 25), "Estorno Pix ***.476.251-** pro l ESTORNO PIX EMITIDO",
              "ESTORNO PIX EMITIDO Pix Estorno Pix ***.476.251-** pro labore", cat=aporte, conciliada=True, origem="manual")
    pix2 = _tr(c, "-1780", date(2026, 11, 26), "Pix enviado Kette Barbara Soares PIX EMITIDO OUTRA IF",
               "Pix enviado Kette Barbara Soares Ferreira ***.476.251-** pro labore")
    return out, nov, pix, est, pix2


def test_pix_estornado_nao_paga_a_conta_que_a_planilha_deu_como_paga(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    out, nov, pix, est, pix2 = _prolabore(c)
    c.db.commit()
    conciliar_entidade(c.db, eid)
    c.db.expire_all()
    for t in (pix, est):
        assert c.db.get(Transacao, t.id).categoria_origem == "estorno" and c.db.get(Transacao, t.id).conciliada
    # o Pix refeito em 26/11 paga a de 10/2026 (venceu 25/11); a de 11/2026 (vence 25/12) volta a ficar em aberto
    o = c.db.get(Titulo, out.id)
    assert [b.transacao_id for b in o.baixas] == [pix2.id] and "estornado pelo banco" in o.observacao
    n = c.db.get(Titulo, nov.id)
    assert n.status == StatusTitulo.ABERTO and not n.baixas and "refeito" in n.observacao
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert vs["conciliado_sem_vinculo"].total == 0 and vs["banco_duplicado"].total == 0


def test_pix_estornado_ja_ligado_pela_versao_anterior_e_desfeito(client, corretora):
    """Como ficou no banco: o Pix de 25/11 ligado à conta de 10/2026 (baixa da planilha), o estorno com categoria à mão."""
    eid = corretora["id"]
    c = Cenario(eid)
    out, nov, pix, est, pix2 = _prolabore(c)
    out.baixas[0].transacao_id, nov.baixas[0].transacao_id = pix.id, pix2.id
    pix.conciliada = pix2.conciliada = True
    c.db.commit()
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert [i["transacao_id"] for i in vs["conciliado_sem_vinculo"].itens] == [est.id]
    conciliar_entidade(c.db, eid)
    c.db.expire_all()
    assert c.db.get(Transacao, pix.id).categoria_origem == "estorno"
    assert [b.transacao_id for b in c.db.get(Titulo, out.id).baixas] == [pix2.id]
    assert c.db.get(Titulo, nov.id).status == StatusTitulo.ABERTO
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert vs["conciliado_sem_vinculo"].total == 0 and vs["baixa_antecipada"].total == 0
    assert vs["vencida_aberta"].total == 0
    conciliar_entidade(c.db, eid)  # rodar de novo não muda nada
    c.db.expire_all()
    assert [b.transacao_id for b in c.db.get(Titulo, out.id).baixas] == [pix2.id]
    assert c.db.get(Titulo, nov.id).status == StatusTitulo.ABERTO


def test_estornado_sem_refeito_fica_em_aberto_para_conferir(client, corretora):
    """Sem pagamento refeito do mesmo fornecedor, a conta reaberta pelo estorno fica em aberto (aparece vencida)."""
    eid = corretora["id"]
    c = Cenario(eid)
    out, nov, pix, est, pix2 = _prolabore(c)
    pix2.valor = Decimal("-1700")  # outro valor: não é o refeito
    c.db.commit()
    conciliar_entidade(c.db, eid)
    c.db.expire_all()
    assert c.db.get(Titulo, out.id).status == StatusTitulo.ABERTO
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert [i["titulo_id"] for i in vs["vencida_aberta"].itens] == [out.id]


def test_estorno_prefere_a_saida_livre_e_nao_mexe_em_conta_paga(client, corretora):
    """Dois Pix iguais ao posto, um já quitou o abastecimento e o outro está solto: o estorno anula o solto."""
    eid = corretora["id"]
    c = Cenario(eid)
    posto = c.cp("AUTO POSTO VIA ESTRUTURAL")
    ab = c.titulo("ABASTECIMENTO", "226.18", date(2026, 12, 1), posto)
    a = _tr(c, "-226.18", date(2026, 12, 1), "Pix enviado Auto Posto Via Estru PIX EMITIDO", "Auto Posto Via Estrutural 23.597.031 0001-77")
    b = _tr(c, "-226.18", date(2026, 12, 1), "Pix enviado Auto Posto Via Estru PIX EMITIDO", "Auto Posto Via Estrutural 23.597.031 0001-77")
    c.db.add(Baixa(titulo_id=ab.id, transacao_id=a.id, data=a.data, valor=Decimal("226.18")))
    ab.status, a.conciliada = StatusTitulo.PAGO, True
    _tr(c, "226.18", date(2026, 12, 1), "Estorno Pix 23.597.031 0001-77 ESTORNO PIX EMITIDO")
    c.db.commit()
    conciliar_entidade(c.db, eid)
    c.db.expire_all()
    assert c.db.get(Titulo, ab.id).status == StatusTitulo.PAGO
    assert c.db.get(Transacao, b.id).categoria_origem == "estorno" and c.db.get(Transacao, a.id).categoria_origem != "estorno"
    vs = _v(c.db, eid, desde=date(2026, 11, 1))
    assert vs["banco_duplicado"].total == 0 and vs["conciliado_sem_vinculo"].total == 0


def test_item_conferido_sai_da_contagem_e_volta_se_mudar(client, corretora):
    """Pagamento antecipado de propósito (NEOENERGIA) e duas retiradas iguais no mesmo dia: o usuário marca como
    conferido e elas saem da contagem; desmarcar ou mudar o vínculo faz voltar."""
    eid = corretora["id"]
    c = Cenario(eid)
    luz = c.cp("NEOENERGIA")
    t = c.titulo("NEOENERGIA SALA 102", "203.46", date(2026, 11, 23), luz)
    d = c.debito("203.46", date(2026, 11, 4), "PIX", luz)
    c.db.add(Baixa(titulo_id=t.id, transacao_id=d.id, data=d.data, valor=Decimal("203.46")))
    t.status = StatusTitulo.PAGO
    k = c.cp("KETTE")
    for cod in ("M0764", "M0765"):
        r = c.titulo("RETIRADA KETTE", "300", date(2026, 11, 25), k)
        r.codigo_externo = cod
    c.db.commit()
    url = f"/api/entidades/{eid}/relatorios/integridade?desde=2026-11-01"
    j = {v["codigo"]: v for v in client.get(url).json()["verificacoes"]}
    ant, dup = j["baixa_antecipada"]["itens"][0], j["conta_duplicada"]["itens"][0]
    assert ant["chave"] == f"baixa_antecipada:titulo_id={t.id};transacao_id={d.id}"
    for i in (ant, dup):
        r = client.post(f"/api/entidades/{eid}/relatorios/integridade/conferido",
                        json={"chave": i["chave"], "descricao": i["descricao"]})
        assert r.status_code == 200, r.text
    j = {v["codigo"]: v for v in client.get(url).json()["verificacoes"]}
    assert j["baixa_antecipada"]["total"] == 0 and j["conta_duplicada"]["total"] == 0
    assert [i["chave"] for i in j["baixa_antecipada"]["conferidos"]] == [ant["chave"]]
    # erro e Central não se marcam
    for ch in ("soma_vinculos:transacao_id=1", "central_aberta:pendencia_id=1", "qualquer"):
        assert client.post(f"/api/entidades/{eid}/relatorios/integridade/conferido", json={"chave": ch}).status_code == 422
    # desmarcar volta a mostrar
    client.post(f"/api/entidades/{eid}/relatorios/integridade/conferido", json={"chave": dup["chave"], "conferido": False})
    j = {v["codigo"]: v for v in client.get(url).json()["verificacoes"]}
    assert j["conta_duplicada"]["total"] == 1
    # o débito passou para outra conta antecipada: é outro item, volta a aparecer
    c.db.expire_all()
    b = c.db.scalar(select(Baixa).where(Baixa.transacao_id == d.id))
    t2 = c.titulo("NEOENERGIA SALA 104", "203.46", date(2026, 11, 23), luz)
    b.titulo_id = t2.id
    c.db.commit()
    j = {v["codigo"]: v for v in client.get(url).json()["verificacoes"]}
    assert j["baixa_antecipada"]["total"] == 1


def test_refeito_ligado_a_conta_seguinte_se_corrige_na_revisao_geral(client, corretora):
    """Como ficou na homologação: o estorno já reabriu a conta de 10/2026 e o Pix refeito em 26/11 foi parar na de
    11/2026. A revisão geral (Verificar agora), sem nova conciliação bancária, passa o refeito para a de 10/2026."""
    from app.services.revalidar import revalidar

    eid = corretora["id"]
    c = Cenario(eid)
    out, nov, pix, est, pix2 = _prolabore(c)
    c.db.delete(out.baixas[0])
    out.baixas.clear()
    out.status = StatusTitulo.ABERTO
    out.observacao = "Planilha · pagamento de 25/11/2026 (R$ 1780.00) estornado pelo banco: baixa desfeita"
    nov.baixas[0].transacao_id = pix2.id
    pix.categoria_origem = est.categoria_origem = "estorno"
    pix.conciliada = est.conciliada = pix2.conciliada = True
    c.db.commit()
    revalidar(c.db, eid)
    c.db.expire_all()
    o = c.db.get(Titulo, out.id)
    assert o.status == StatusTitulo.PAGO and [b.transacao_id for b in o.baixas] == [pix2.id]
    n = c.db.get(Titulo, nov.id)
    assert n.status == StatusTitulo.ABERTO and not n.baixas
