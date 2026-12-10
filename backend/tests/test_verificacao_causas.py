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
