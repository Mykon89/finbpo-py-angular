"""Fechamento mensal (dados, sugestões, PDF, análise do Claude) e alertas por e-mail."""

import hashlib
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.config import settings
from app.db import get_db
from app.main import app
from app.models import Categoria, ContaFinanceira, OrigemTransacao, StatusTitulo, TipoConta, TipoTitulo, Titulo, Transacao


def _db():
    return next(app.dependency_overrides[get_db]())


def _cenario(eid):
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
    db.add(conta)
    db.flush()
    cats = {c.nome: c for c in db.scalars(select(Categoria).where(Categoria.entidade_id == eid))}
    n = [0]

    def lanc(dia, valor, cat, desc="X"):
        n[0] += 1
        db.add(Transacao(conta_id=conta.id, data=dia, valor=Decimal(valor), descricao=desc, origem=OrigemTransacao.OFX,
                         hash=hashlib.sha256(f"{n[0]}".encode()).hexdigest(), categoria_id=cats[cat].id))

    for m in (7, 8, 9):  # histórico: sistemas ~R$ 300
        lanc(date(2026, m, 10), "-300", "Sistemas e softwares")
        lanc(date(2026, m, 5), "-1000", "Aluguel e condomínio")
    lanc(date(2026, 10, 10), "-900", "Sistemas e softwares")  # subiu 200%
    lanc(date(2026, 10, 5), "-1000", "Aluguel e condomínio")
    lanc(date(2026, 10, 7), "-120", "Tarifas bancárias")
    lanc(date(2026, 10, 15), "-80", "Juros e multas")
    lanc(date(2026, 10, 20), "5000", "Comissão - Auto")
    hoje = date.today()
    db.add(Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao="DAS 10/2026", valor=Decimal("4472.93"),
                  vencimento=hoje - timedelta(days=3), competencia=hoje.replace(day=1), status=StatusTitulo.ABERTO))
    db.add(Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao="ALUGUEL", valor=Decimal("1000"),
                  vencimento=hoje, competencia=hoje.replace(day=1), status=StatusTitulo.ABERTO))
    db.commit()
    db.close()


def test_fechamento_com_sugestoes_pdf_e_analise_do_claude(client, corretora):
    eid = corretora["id"]
    _cenario(eid)
    d = client.get(f"/api/entidades/{eid}/fechamento-mensal?ano=2026&mes=10").json()
    titulos = [s["titulo"] for s in d["sugestoes"]]
    assert "Sistemas e softwares subiu 200%" in titulos
    assert any("Juros" in t for t in titulos) and any("Tarifas" in t for t in titulos)
    desp = {x["categoria"]: x for x in d["despesas"]}
    assert Decimal(desp["Sistemas e softwares"]["media_3m"]) == 300 and desp["Sistemas e softwares"]["variacao_pct"] == 200

    from app.mcp_server import dados_fechamento, salvar_analise_fechamento

    assert dados_fechamento(eid, 2026, 10)["sugestoes"]
    assert salvar_analise_fechamento(eid, 2026, 10, "Outubro: cortar o sistema duplicado.")["ok"]
    pdf = client.get(f"/api/entidades/{eid}/fechamento-mensal/pdf?ano=2026&mes=10")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF" and pdf.headers["content-type"] == "application/pdf"
    assert client.get(f"/api/entidades/{eid}/fechamento-mensal?ano=2026&mes=10").json()["analise_ia"].startswith("Outubro")


def test_alerta_diario_por_email(client, corretora, monkeypatch):
    eid = corretora["id"]
    _cenario(eid)
    previa = client.get("/api/admin/alertas/previa").text
    assert "Contas em atraso" in previa and "DAS 10/2026" in previa and "Vencem hoje" in previa
    assert client.post("/api/admin/alertas/testar").status_code == 422  # sem SMTP configurado

    enviados = []

    class SMTPFalso:
        def __init__(self, host, porta, timeout):
            enviados.append(("conectou", host, porta))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            pass

        def login(self, u, s):
            enviados.append(("login", u))

        def send_message(self, msg):
            enviados.append(("msg", msg["Subject"], msg["To"], [p.get_filename() for p in msg.iter_attachments()]))

    import app.services.email_envio as em

    monkeypatch.setattr(em.smtplib, "SMTP", SMTPFalso)
    for k, v in {"smtp_host": "smtp.gmail.com", "smtp_usuario": "eu@gmail.com", "smtp_senha": "app-pass",
                 "alertas_destinatarios": "eu@gmail.com, socio@gmail.com", "alertas_hora": 0}.items():
        monkeypatch.setattr(settings, k, v)
    r = client.post("/api/admin/alertas/testar").json()
    assert r["resultado"] == "enviado"
    msg = [e for e in enviados if e[0] == "msg"][0]
    assert "1 conta(s) em atraso" in msg[1] and msg[2] == "eu@gmail.com, socio@gmail.com"

    # rotina automática: manda uma vez por dia
    from app.services import alertas

    db = _db()
    assert alertas.enviar_alerta_do_dia(db) == "enviado"
    assert alertas.enviar_alerta_do_dia(db) == "fora do horário ou já enviado hoje"
    r = client.post("/api/admin/fechamento/enviar?ano=2026&mes=10").json()
    assert r["resultado"] == "enviado"
    assert [e for e in enviados if e[0] == "msg"][-1][3][0].endswith("2026-10.pdf")
    db.close()


def test_leitor_sem_painel_nao_ve_fechamento(client, corretora):
    eid = corretora["id"]
    g = client.post("/api/admin/grupos", json={"nome": "Colab", "areas": ["comissoes"], "todas_entidades": True}).json()
    u = client.post("/api/admin/usuarios", json={"nome": "Colab", "email": "c@finbpo.dev", "senha": "Colaborador1", "papel": "leitor", "grupo_id": g["id"]})
    assert u.status_code == 201, u.text
    tok = client.post("/api/auth/login", data={"username": "c@finbpo.dev", "password": "Colaborador1"}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get(f"/api/entidades/{eid}/fechamento-mensal/pdf", headers=h).status_code == 403
    assert client.get("/api/admin/alertas/previa", headers=h).status_code == 403


def test_fechamento_socia_antecipacao_de_lucro_e_media_pelo_historico(client, corretora):
    """Sócia não é fornecedora: as retiradas dela (antecipação de lucros) saem das despesas e dos fornecedores e
    aparecem num quadro próprio. A média de 3 meses usa as contas pagas quando ainda não havia extrato bancário."""
    from app.models import Baixa, Contraparte, GrupoDRE, Pendencia
    from app.services.revalidar import revalidar

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
    antecip = Categoria(entidade_id=eid, nome="Antecipação de Lucros", grupo_dre=GrupoDRE.NAO_OPERACIONAL)
    kette = Contraparte(entidade_id=eid, nome="KETTE BARBARA SOARES FERREIRA")
    imob = Contraparte(entidade_id=eid, nome="IMOBILIARIA SALAS")
    sist = Contraparte(entidade_id=eid, nome="SISTEMA X")
    vend = Contraparte(entidade_id=eid, nome="VENDEDORA Y")
    db.add_all([conta, antecip, kette, imob, sist, vend])
    db.flush()
    cats = {c.nome: c for c in db.scalars(select(Categoria).where(Categoria.entidade_id == eid))}
    n = [0]

    def conta_paga(dia, valor, cat, cp, desc, tr=None):
        t = Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao=desc, valor=Decimal(valor), vencimento=dia, competencia=dia,
                   status=StatusTitulo.PAGO, categoria_id=cats[cat].id, contraparte_id=cp.id if cp else None)
        db.add(t)
        db.flush()
        db.add(Baixa(titulo_id=t.id, data=dia, valor=Decimal(valor), transacao_id=tr.id if tr else None))
        return t

    def lanc(dia, valor, cat, desc, origem="manual"):
        n[0] += 1
        t = Transacao(conta_id=conta.id, data=dia, valor=Decimal(valor), descricao=desc, origem=OrigemTransacao.OFX,
                      hash=hashlib.sha256(f"s{n[0]}".encode()).hexdigest(), categoria_id=cats[cat].id, categoria_origem=origem,
                      conciliada=True)
        db.add(t)
        db.flush()
        return t

    for m in (7, 8, 9):  # histórico só da planilha (contas pagas, sem extrato)
        conta_paga(date(2026, m, 5), "1000", "Antecipação de Lucros", kette, "RETIRADA KETTE")
        conta_paga(date(2026, m, 6), "1500", "Pró-labore", kette, "PRO-LABORE KETTE")
        conta_paga(date(2026, m, 10), "300", "Sistemas e softwares", sist, "SISTEMA")
        conta_paga(date(2026, m, 5), "2000", "Salários e encargos", vend, "SALARIO")
    # outubro: começa o extrato
    conta_paga(date(2026, 10, 5), "2000", "Antecipação de Lucros", kette, "RETIRADA KETTE",
               lanc(date(2026, 10, 5), "-2000", "Antecipação de Lucros", "Pix enviado KETTE"))
    conta_paga(date(2026, 10, 6), "1500", "Pró-labore", kette, "PRO-LABORE KETTE",
               lanc(date(2026, 10, 6), "-1500", "Pró-labore", "Pix enviado"))
    conta_paga(date(2026, 10, 10), "600", "Sistemas e softwares", sist, "SISTEMA",
               lanc(date(2026, 10, 10), "-600", "Sistemas e softwares", "SISTEMA X"))
    conta_paga(date(2026, 10, 15), "900", "Repasse a produtores", vend, "COMISSAO VENDEDORA",
               lanc(date(2026, 10, 15), "-900", "Repasse a produtores", "Pix VENDEDORA"))
    # retirada criada por regra antiga a partir do Pix, sem favorecido
    sem_fav = conta_paga(date(2026, 10, 12), "300", "Distribuição de lucros", None, "RETIRADA Pix",
                         lanc(date(2026, 10, 12), "-300", "Distribuição de lucros", "Pix enviado Kette Barbara Soares PIX EMITIDO", "regra"))
    # aluguel que ficou em antecipação de lucros: à mão (pergunta) e por regra (corrige sozinho)
    tr_manual = lanc(date(2026, 10, 3), "-2500", "Antecipação de Lucros", "Pagamento Pix ALUGUEL SALAS")
    conta_paga(date(2026, 10, 3), "2500", "Aluguel e condomínio", imob, "ALUGUEL SALAS 102", tr_manual)
    tr_regra = lanc(date(2026, 10, 4), "-100", "Antecipação de Lucros", "Pagamento Pix CONDOMINIO", "regra")
    conta_paga(date(2026, 10, 4), "100", "Aluguel e condomínio", imob, "CONDOMINIO", tr_regra)
    db.commit()

    d = client.get(f"/api/entidades/{eid}/fechamento-mensal?ano=2026&mes=10").json()
    desp = {x["categoria"]: x for x in d["despesas"]}
    assert Decimal(desp["Sistemas e softwares"]["media_3m"]) == 300 and desp["Sistemas e softwares"]["variacao_pct"] == 100
    assert Decimal(desp["Pró-labore"]["media_3m"]) == 1500  # pró-labore continua despesa com pessoal
    assert "Antecipação de Lucros" not in desp and "Distribuição de lucros" not in desp
    socios = {x["socio"]: x for x in d["retiradas"]["por_socio"]}
    assert Decimal(socios["KETTE BARBARA SOARES FERREIRA"]["valor"]) == 2300  # 2000 + 300 achado pelo nome no Pix
    assert Decimal(socios["KETTE BARBARA SOARES FERREIRA"]["media_3m"]) == 1000
    forn = [n for n, _ in d["top_fornecedores"]]
    assert "KETTE BARBARA SOARES FERREIRA" not in forn and "VENDEDORA Y" not in forn and "SISTEMA X" in forn
    assert d["tem_extrato"] and d["resultado_anteriores"] == [None, None, None]

    # limpeza do que ficou classificado errado
    revalidar(db, eid)
    db.expire_all()
    assert db.get(Titulo, sem_fav.id).contraparte_id == kette.id
    assert db.get(Transacao, tr_regra.id).categoria_id == cats["Aluguel e condomínio"].id
    assert db.get(Transacao, tr_manual.id).categoria_id == antecip.id  # escolhida à mão: pergunta, não muda sozinha
    p = db.scalar(select(Pendencia).where(Pendencia.entidade_id == eid, Pendencia.tipo == "categoria_socio"))
    assert p and p.status == "aberta" and p.sugestao == f"cat:{cats['Aluguel e condomínio'].id}"
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": p.sugestao})
    assert r.status_code == 200, r.text
    d = client.get(f"/api/entidades/{eid}/fechamento-mensal?ano=2026&mes=10").json()
    assert Decimal({x["categoria"]: x for x in d["despesas"]}["Aluguel e condomínio"]["valor"]) == 2600
    assert Decimal(d["retiradas"]["total"]) == 2300
    revalidar(db, eid)  # nada novo para perguntar
    assert db.scalar(select(func.count(Pendencia.id)).where(Pendencia.tipo == "categoria_socio", Pendencia.status == "aberta")) == 0
    pdf = client.get(f"/api/entidades/{eid}/fechamento-mensal/pdf?ano=2026&mes=10")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    db.close()


def test_fechamento_das_do_mes_e_das_em_atraso(client, corretora):
    """Caixa: o DAS sobre a receita do mês vence no mês seguinte. O fechamento mostra esse DAS, o resultado trocando
    o DAS pago no mês (do mês anterior) por ele, e lista os DAS em atraso em destaque. Parcelamento não é o DAS do mês."""
    from app.models import Baixa

    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
    db.add(conta)
    db.flush()
    cats = {c.nome: c for c in db.scalars(select(Categoria).where(Categoria.entidade_id == eid))}
    das = cats["Simples Nacional / DAS"]

    def tit(desc, valor, venc, status=StatusTitulo.ABERTO, cat=das):
        t = Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao=desc, valor=Decimal(valor), vencimento=venc,
                   competencia=venc.replace(day=1), status=status, categoria_id=cat.id if cat else None)
        db.add(t)
        db.flush()
        return t

    receita = Transacao(conta_id=conta.id, data=date(2026, 10, 2), valor=Decimal("10000"), descricao="COMISSAO",
                        origem=OrigemTransacao.OFX, hash="d1", categoria_id=cats["Comissão - Auto"].id)
    pago = Transacao(conta_id=conta.id, data=date(2026, 10, 20), valor=Decimal("-500"), descricao="DAS",
                     origem=OrigemTransacao.OFX, hash="d2", categoria_id=das.id, conciliada=True)
    db.add_all([receita, pago])
    db.flush()
    t09 = tit("DAS 09/2026", "500", date(2026, 10, 20), StatusTitulo.PAGO)
    db.add(Baixa(titulo_id=t09.id, transacao_id=pago.id, data=date(2026, 10, 20), valor=Decimal("500")))
    tit("DAS 10/2026", "800", date(2026, 11, 20))
    tit("DAS 08/2026", "450", date(2026, 9, 20))  # em atraso
    tit("PARCELAMENTO DAS 05/45", "100", date(2026, 10, 30))  # não é o DAS do mês
    tit("SIMPLES NACIONAL", "900", date(2026, 12, 20), cat=None)  # sem categoria e sem MM/AAAA: apuração de novembro
    db.commit()
    db.close()

    d = client.get(f"/api/entidades/{eid}/fechamento-mensal?ano=2026&mes=10").json()
    assert Decimal(d["das"]["valor_mes"]) == 800 and Decimal(d["das"]["pago_no_caixa"]) == 500
    assert Decimal(d["dre"]["resultado_liquido"]) == 9500
    assert Decimal(d["das"]["resultado_com_das"]) == 9500 + 500 - 800
    atr = {a["descricao"]: a for a in d["atrasadas"]}
    assert atr["DAS 08/2026"]["das"] and Decimal(d["das"]["em_atraso"]) == 450
    assert any(s["titulo"] == "DAS em atraso" for s in d["sugestoes"])
    nov = client.get(f"/api/entidades/{eid}/fechamento-mensal?ano=2026&mes=11").json()
    assert Decimal(nov["das"]["valor_mes"]) == 900
    assert client.get(f"/api/entidades/{eid}/fechamento-mensal/pdf?ano=2026&mes=10").status_code == 200
