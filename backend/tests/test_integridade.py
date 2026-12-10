"""Verificação dos dados: cada regra acusa o erro plantado e não grava nada."""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from app.models import Baixa, ExtratoComissao, StatusTitulo, Titulo, Transacao
from app.services import decisoes, integridade

from tests.test_conciliacao_pagar import Cenario
from tests.test_lgpd_decisoes import _leitor


def _por_codigo(vs):
    return {v.codigo: v for v in vs}


def test_verificacao_acusa_cada_erro_plantado_e_nao_grava(client, corretora):
    eid = corretora["id"]
    c = Cenario(eid)
    p = c.cp("FORNECEDOR TESTE")
    # ok: conta paga pelo lançamento certo
    ok = c.titulo("ALUGUEL 11/2026", "1000", date(2026, 11, 5), p)
    c.debito("1000", date(2026, 11, 5), "PIX FORNECEDOR", p)
    c.rodar()
    c.db.expire_all()
    assert c.db.get(Titulo, ok.id).status == StatusTitulo.PAGO
    # lançamento sem nada ligado
    solto = c.debito("77.70", date(2026, 11, 8), "TARIFA AVULSA")
    # conciliado sem vínculo
    marc = c.debito("33", date(2026, 11, 9), "ALGO MARCADO")
    marc.conciliada = True
    tarifa = c.debito("12", date(2026, 11, 9), "TARIFA IGNORADA")  # usuário mandou ignorar: não é problema
    tarifa.conciliada = True
    decisoes.aprender(c.db, eid, "ignorar_lancamento", decisoes._grupo_transacao(tarifa)[0], "ignorar", {}, None)
    # valor ligado diferente do lançamento
    t_soma = c.titulo("NFS 5 - X", "100", date(2026, 11, 12))
    d_soma = c.debito("150", date(2026, 11, 12), "PIX X")
    c.db.add(Baixa(titulo_id=t_soma.id, transacao_id=d_soma.id, data=d_soma.data, valor=Decimal("100")))
    t_soma.status = StatusTitulo.PAGO
    # baixa à mão sem banco, no período
    t_man = c.titulo("CONTA MANUAL", "50", date(2026, 11, 15))
    c.db.add(Baixa(titulo_id=t_man.id, data=date(2026, 11, 15), valor=Decimal("50")))
    t_man.status = StatusTitulo.PAGO
    # status errado: paga sem baixa
    t_st = c.titulo("PAGA SEM BAIXA", "80", date(2026, 11, 3))
    t_st.status = StatusTitulo.PAGO
    # antecipada: lançamento 20 dias antes do vencimento
    t_ant = c.titulo("NFS 9 - Y", "300", date(2026, 12, 10))
    d_ant = c.debito("300", date(2026, 11, 20), "PIX Y")
    c.db.add(Baixa(titulo_id=t_ant.id, transacao_id=d_ant.id, data=d_ant.data, valor=Decimal("300")))
    t_ant.status = StatusTitulo.PAGO
    # vencida em aberto
    energia = c.titulo("ENERGIA 11/2026", "120", date(2026, 11, 18))
    d_en = c.debito("120", date(2026, 11, 25), "PIX ENERGIA")  # possível par (não foi conciliado ainda)
    # duplicadas
    c.titulo("INTERNET 11/2026", "99.90", date(2026, 11, 20))
    c.titulo("INTERNET 11/2026", "99.90", date(2026, 11, 21))
    # banco repetido
    c.debito("45", date(2026, 11, 22), "TARIFA PACOTE")
    c.debito("45", date(2026, 11, 22), "TARIFA PACOTE")
    # extrato sem crédito e extrato só da planilha
    c.db.add(ExtratoComissao(entidade_id=eid, codigo="SEG-1", seguradora="PORTO", data=date(2026, 11, 10),
                             bruto=Decimal("500"), liquido=Decimal("480")))
    c.db.add(ExtratoComissao(entidade_id=eid, codigo="SEG-2", seguradora="PORTO", data=date(2026, 11, 11),
                             bruto=Decimal("200"), liquido=Decimal("190"), recebido_valor=Decimal("190"),
                             recebido_em=date(2026, 11, 12)))
    c.db.commit()
    antes = (c.db.scalar(select(func.count()).select_from(Baixa)), c.db.scalar(select(func.count()).select_from(Transacao)))

    vs = _por_codigo(integridade.verificar(c.db, eid, desde=date(2026, 11, 1), hoje=date(2026, 12, 1)))
    c.db.rollback()

    def descr(cod, campo="descricao"):
        return sorted(str(i.get(campo)) for i in vs[cod].itens)

    assert solto.id in {i["transacao_id"] for i in vs["banco_sem_vinculo"].itens}
    assert next(i for i in vs["banco_sem_vinculo"].itens if i["transacao_id"] == solto.id)["possivel_conta"] is None
    par = next(i for i in vs["banco_sem_vinculo"].itens if i["transacao_id"] == d_en.id)
    assert par["possivel_conta"] == "ENERGIA 11/2026 (venc. 18/11)"
    assert [i["transacao_id"] for i in vs["conciliado_sem_vinculo"].itens] == [marc.id]
    assert [i["transacao_id"] for i in vs["soma_vinculos"].itens] == [d_soma.id]
    assert vs["soma_vinculos"].itens[0]["diferenca"] == "50.00"
    assert descr("baixa_sem_banco") == ["CONTA MANUAL"]
    assert "PAGA SEM BAIXA" in descr("status_errado")
    assert descr("baixa_antecipada") == ["NFS 9 - Y"] and vs["baixa_antecipada"].itens[0]["dias"] == -20
    assert "ENERGIA 11/2026" in descr("vencida_aberta") and "ALUGUEL 11/2026" not in descr("vencida_aberta")
    assert descr("conta_duplicada") == ["INTERNET 11/2026"]
    assert vs["banco_duplicado"].total == 1
    assert descr("extrato_sem_credito", "codigo") == ["SEG-1"]
    assert descr("extrato_so_planilha", "codigo") == ["SEG-2"]
    assert vs["sinal_trocado"].total == 0 and vs["repasse_conta"].total == 0
    # nada da conta certa aparece como problema
    for v in vs.values():
        assert all(i.get("titulo_id") != ok.id for i in v.itens), v.codigo
    # só leitura
    c.db.expire_all()
    assert (c.db.scalar(select(func.count()).select_from(Baixa)),
            c.db.scalar(select(func.count()).select_from(Transacao))) == antes
    # par recusado pelo usuário não é mais sugerido
    decisoes.recusar_vinculo(c.db, eid, d_en.id, f"tit:{energia.id}", "teste")
    c.db.commit()
    vs2 = _por_codigo(integridade.verificar(c.db, eid, desde=date(2026, 11, 1), hoje=date(2026, 12, 1)))
    assert next(i for i in vs2["banco_sem_vinculo"].itens if i["transacao_id"] == d_en.id)["possivel_conta"] is None
    # resumo sem nomes nem descrições (pode ir ao suporte)
    texto = str(integridade.resumo(list(vs.values())))
    assert "FORNECEDOR" not in texto and "INTERNET" not in texto and "SEG-1" not in texto


def test_endpoint_integridade_so_admin(client, corretora):
    eid = corretora["id"]
    r = client.get(f"/api/entidades/{eid}/relatorios/integridade?desde=2026-11-01")
    assert r.status_code == 200, r.text
    j = r.json()
    assert {v["codigo"] for v in j["verificacoes"]} >= {"banco_sem_vinculo", "baixa_antecipada", "central_aberta"}
    assert all(set(x) == {"codigo", "gravidade", "total", "valor"} for x in j["resumo"])
    # leitor com acesso ao painel não vê (cruza todas as áreas)
    h = _leitor(client, eid, ["painel", "pagar", "lancamentos"])
    assert client.get(f"/api/entidades/{eid}/relatorios/aging?tipo=pagar", headers=h).status_code == 200
    assert client.get(f"/api/entidades/{eid}/relatorios/integridade", headers=h).status_code == 403


def test_mostra_o_lancamento_do_banco_de_cada_conta_sem_banco(client, corretora):
    """Conta paga pela planilha sem banco + cópia (recorrência) paga pelo banco: a verificação mostra a que o
    lançamento de mesmo valor está ligado, e na conta repetida como cada uma foi paga."""
    eid = corretora["id"]
    c = Cenario(eid)
    p = c.cp("FORNECEDOR DUP")
    plan = c.titulo("ALUGUEL 11/2026", "800", date(2026, 11, 10), p)
    c.db.add(Baixa(titulo_id=plan.id, data=date(2026, 11, 10), valor=Decimal("800")))
    plan.status = StatusTitulo.PAGO
    copia = c.titulo("ALUGUEL 11/2026", "800", date(2026, 11, 12), p)
    d = c.debito("800", date(2026, 11, 11), "PIX ALUGUEL", p)
    c.db.add(Baixa(titulo_id=copia.id, transacao_id=d.id, data=d.data, valor=Decimal("800")))
    copia.status = StatusTitulo.PAGO
    c.db.add(ExtratoComissao(entidade_id=eid, codigo="SEG-9", seguradora="PORTO", data=date(2026, 11, 3),
                             bruto=Decimal("310"), liquido=Decimal("300"), recebido_valor=Decimal("300"),
                             recebido_em=date(2026, 11, 3)))
    cred = c.debito("-300", date(2026, 11, 9), "TED PORTO")
    c.db.commit()
    vs = _por_codigo(integridade.verificar(c.db, eid, desde=date(2026, 11, 1), hoje=date(2026, 12, 1)))
    assert vs["baixa_sem_banco"].itens[0]["no_banco"] == "11/11 FORNECEDOR DUP — ligado a: ALUGUEL 11/2026"
    dup = vs["conta_duplicada"].itens[0]
    assert {dup["esta"], dup["outra"].split(" · ")[1]} == {"pago, pelo banco", "pago, baixa sem banco"}
    assert vs["extrato_so_planilha"].itens[0]["no_banco"] == "09/11 TED PORTO — livre"
    assert cred.valor == Decimal("300")
