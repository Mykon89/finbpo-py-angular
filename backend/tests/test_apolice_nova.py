"""Apólice nova de cliente que já estava na BASE sem parceiro: FECHAMENTO e e-mail são consultados e, se indicarem um
parceiro, a Central pergunta (dados fictícios)."""

import hashlib
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.config import settings
from app.db import get_db
from app.main import app
from app.models import Comissao, Pendencia, PropostaFechamento
from app.services import email_busca

HOJE = date.today()


def _db():
    return next(app.dependency_overrides[get_db]())


def _base(db, eid, cliente, apolice, data, parceiro=None, seg="PORTO"):
    db.add(Comissao(entidade_id=eid, data=data, seguradora=seg, ramo="AUTO", apolice=apolice, cliente=cliente,
                    bruta=Decimal("100"), imposto=Decimal("0"), liquida=Decimal("100"), origem="KETTE", produtor="GIOVANNA",
                    parceiro=parceiro, hash=hashlib.sha256(f"{cliente}{apolice}{data}".encode()).hexdigest()))


def _extrato(codigo, *grupos, seg="PORTO"):
    from app.services.extratos_seguradoras import Extrato, Grupo

    gs = [Grupo(ap, "AUTO", cli, Decimal(v)) for ap, cli, v in grupos]
    tot = sum((g.bruta for g in gs), Decimal("0"))
    return Extrato(codigo, seg, HOJE, "", tot, Decimal("0"), tot, grupos=gs, linhas=len(gs))


def _email(monkeypatch, respostas):
    monkeypatch.setattr(settings, "email_busca_usuario", "x@exemplo.com")
    monkeypatch.setattr(settings, "email_busca_senha", "x")
    monkeypatch.setattr(email_busca, "_buscar_imap", lambda nome: [dict(a) for a in respostas.get(nome, [])])


def _proposta(parceiro, dias=10, cliente="MARIA FICTICIA"):
    return {"assunto": f"PROPOSTA AUTO - {cliente}", "data": (HOJE - timedelta(days=dias)).isoformat(), "produtor": "GIOVANNA",
            "remetente": None, "ramo": "Automóvel", "parceiro": parceiro, "indicacao_propria": False, "proposta": True,
            "_texto": "PORTO"}


def test_apolice_nova_pelo_email_pergunta_e_resposta_vale_para_as_proximas(client, corretora, monkeypatch):
    from app.services import comissoes as svc

    eid = corretora["id"]
    _email(monkeypatch, {"MARIA FICTICIA": [_proposta("PARCEIRO TESTE")],
                         "JOSE FICTICIO": [_proposta("PARCEIRO TESTE", 400, "JOSE FICTICIO")],  # e-mail velho
                         "LUCAS FICTICIO": [_proposta("PARCEIRO TESTE", 10, "OUTRA PESSOA")],  # nome só no texto
                         "RUI FICTICIO": [_proposta("GIOVANNA", 10, "RUI FICTICIO")]})  # produtora não é parceiro
    db = _db()
    _base(db, eid, "MARIA FICTICIA", "11111", HOJE - timedelta(days=200))
    _base(db, eid, "JOSE FICTICIO", "33333", HOJE - timedelta(days=200))
    _base(db, eid, "LUCAS FICTICIO", "35353", HOJE - timedelta(days=200))
    _base(db, eid, "RUI FICTICIO", "36363", HOJE - timedelta(days=200))
    db.commit()
    # Maria: apólice nova (22222) e parcela da antiga (11111); José: apólice nova, mas o e-mail é de mais de 6 meses atrás
    svc.gravar(db, eid, [_extrato("PORTO-1", ("22222", "MARIA FICTICIA", "300"), ("11111", "MARIA FICTICIA", "50"),
                                  ("44444", "JOSE FICTICIO", "80"), ("45454", "LUCAS FICTICIO", "70"),
                                  ("46464", "RUI FICTICIO", "60"))], "p.pdf")
    db.commit()
    nova = db.scalar(select(Comissao).where(Comissao.apolice == "22222"))
    assert (nova.origem, nova.produtor, nova.parceiro) == ("KETTE", "GIOVANNA", None)  # a BASE continua decidindo
    ps = db.scalars(select(Pendencia).where(Pendencia.tipo == "apolice_nova")).all()
    assert len(ps) == 1, [p.titulo for p in ps]  # nem a parcela da apólice antiga nem o e-mail velho do José
    p = ps[0]
    assert "PARCEIRO TESTE" in p.titulo and "PROPOSTA AUTO" in p.descricao
    assert p.sugestao == "v:KETTE|GIOVANNA|PARCEIRO TESTE" and p.contexto["ids"] == [nova.id]

    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": p.sugestao})
    assert r.status_code == 200, r.text
    db = _db()
    assert db.get(Comissao, nova.id).parceiro == "PARCEIRO TESTE"
    assert db.scalar(select(Comissao).where(Comissao.apolice == "11111", Comissao.bruta == 50)).parceiro is None

    # a parcela seguinte da apólice nova já sai com o parceiro (BASE pela apólice) e não pergunta de novo
    svc.gravar(db, eid, [_extrato("PORTO-2", ("22222", "MARIA FICTICIA", "300"))], "p2.pdf")
    db.commit()
    assert {c.parceiro for c in db.scalars(select(Comissao).where(Comissao.apolice == "22222"))} == {"PARCEIRO TESTE"}
    assert db.scalar(select(Pendencia).where(Pendencia.tipo == "apolice_nova", Pendencia.status == "aberta")) is None


def test_apolice_nova_pelo_fechamento_na_verificacao_e_nao_pergunta_de_novo(client, corretora, monkeypatch):
    monkeypatch.setattr(settings, "email_busca_usuario", "")  # sem e-mail: o FECHAMENTO basta
    eid = corretora["id"]
    db = _db()
    _base(db, eid, "ANA FICTICIA", "55555", HOJE - timedelta(days=300))
    _base(db, eid, "ANA FICTICIA", "66666", HOJE)  # entrou antes desta checagem existir, com o vínculo da antiga
    _base(db, eid, "BIA FICTICIA", "77777", HOJE - timedelta(days=300))
    _base(db, eid, "BIA FICTICIA", "88888", HOJE)  # "CLIENTE CORRETORA" não é parceiro: nada a perguntar
    for linha, cli, parc in ((1, "ANA FICTICIA", "PARCEIRO TESTE"), (2, "BIA FICTICIA", "CLIENTE CORRETORA")):
        db.add(PropostaFechamento(entidade_id=eid, ano=HOJE.year, mes=HOJE.month, aba="X", linha=linha, seguradora="PORTO",
                                  ramo="Automóvel", cliente=cli, origem="KETTE", produtor="GIOVANNA", parceiro=parc))
    db.commit()
    assert client.post(f"/api/entidades/{eid}/pendencias/verificar").status_code == 200
    db = _db()
    [p] = db.scalars(select(Pendencia).where(Pendencia.tipo == "apolice_nova")).all()
    assert "ANA FICTICIA" in p.titulo and "FECHAMENTO" in p.descricao
    r = client.post(f"/api/entidades/{eid}/pendencias/{p.id}/responder", json={"opcao": "nao"})
    assert r.status_code == 200, r.text
    assert client.post(f"/api/entidades/{eid}/pendencias/verificar").status_code == 200
    db = _db()
    assert db.scalar(select(Pendencia).where(Pendencia.tipo == "apolice_nova", Pendencia.status == "aberta")) is None
    assert db.scalar(select(Comissao).where(Comissao.apolice == "66666")).parceiro is None


def test_pergunta_aberta_fecha_quando_o_parceiro_e_preenchido(client, corretora, monkeypatch):
    monkeypatch.setattr(settings, "email_busca_usuario", "")
    eid = corretora["id"]
    db = _db()
    _base(db, eid, "CAIO FICTICIO", "12345", HOJE - timedelta(days=300))
    _base(db, eid, "CAIO FICTICIO", "54321", HOJE)
    db.add(PropostaFechamento(entidade_id=eid, ano=HOJE.year, mes=HOJE.month, aba="X", linha=1, seguradora="PORTO",
                              ramo="Automóvel", cliente="CAIO FICTICIO", origem="KETTE", produtor="GIOVANNA", parceiro="PARCEIRO TESTE"))
    db.commit()
    from app.services import apolice_nova
    from app.services.revalidar import revalidar

    assert apolice_nova.verificar(db, eid) == 1
    db.commit()
    db.scalar(select(Comissao).where(Comissao.apolice == "54321")).parceiro = "PARCEIRO TESTE"  # resolvido na base
    db.commit()
    revalidar(db, eid)
    assert db.scalar(select(Pendencia).where(Pendencia.tipo == "apolice_nova")).status == "resolvida"


def test_verificar_da_central_nao_busca_no_email_e_a_tarefa_diaria_busca(client, corretora, monkeypatch):
    from app.services import apolice_nova

    eid = corretora["id"]
    buscas = []
    _email(monkeypatch, {})
    monkeypatch.setattr(email_busca, "_buscar_imap",
                        lambda nome: buscas.append(nome) or [_proposta("PARCEIRO TESTE", 10, "DUDA FICTICIA")])
    db = _db()
    _base(db, eid, "DUDA FICTICIA", "10101", HOJE - timedelta(days=300))
    _base(db, eid, "DUDA FICTICIA", "20202", HOJE)
    db.commit()
    assert client.post(f"/api/entidades/{eid}/pendencias/verificar").status_code == 200
    assert "DUDA FICTICIA" not in buscas  # o botão da Central não espera o Gmail
    apolice_nova.verificar_todas(_db())
    assert buscas.count("DUDA FICTICIA") == 1
    p = _db().scalar(select(Pendencia).where(Pendencia.tipo == "apolice_nova"))
    assert p and "PARCEIRO TESTE" in p.titulo


def test_pergunta_de_versao_anterior_sem_indicacao_fecha_sozinha(client, corretora, monkeypatch):
    from app.services import apolice_nova, decisoes

    monkeypatch.setattr(settings, "email_busca_usuario", "")
    eid = corretora["id"]
    db = _db()
    _base(db, eid, "ENZO FICTICIO", "70707", HOJE - timedelta(days=300))
    _base(db, eid, "ENZO FICTICIO", "80808", HOJE)
    db.commit()
    # pergunta criada pela versão anterior (e-mail de outro cliente): hoje nada indica parceiro
    decisoes.perguntar(db, eid, "apolice_nova", "PORTO|80808", "Apólice nova de ENZO FICTICIO (PORTO): é de BOB?", "",
                       {"ids": [], "cliente": "ENZO FICTICIO", "seguradora": "PORTO", "apolice": "80808"},
                       [{"id": "nao", "rotulo": "Não"}])
    db.commit()
    apolice_nova.verificar(db, eid, buscas_email=0)
    db.commit()
    assert _db().scalar(select(Pendencia).where(Pendencia.tipo == "apolice_nova")).status == "resolvida"


def test_busca_simultanea_do_mesmo_cliente_nao_quebra(client, corretora, monkeypatch):
    from datetime import UTC, datetime

    from app.models import ConsultaEmail

    _email(monkeypatch, {})
    eid = corretora["id"]

    def busca_lenta(nome):  # enquanto o Gmail responde, a tarefa diária grava a mesma consulta
        outra = _db()
        outra.add(ConsultaEmail(entidade_id=eid, chave="PORTO|GABI FICTICIA", resultado=[], consultado_em=datetime.now(UTC)))
        outra.commit()
        return [_proposta("PARCEIRO TESTE", 10, "GABI FICTICIA")]

    monkeypatch.setattr(email_busca, "_buscar_imap", busca_lenta)
    db = _db()
    achados = email_busca.consultar(db, eid, "GABI FICTICIA", "PORTO")
    db.commit()
    assert achados and _db().scalar(select(ConsultaEmail).where(ConsultaEmail.chave == "PORTO|GABI FICTICIA")).resultado


def test_comissao_ja_consolidada_nao_e_reaberta(client, corretora, monkeypatch):
    from app.services import apolice_nova

    monkeypatch.setattr(settings, "email_busca_usuario", "")
    eid = corretora["id"]
    db = _db()
    antiga = min(apolice_nova.INICIO, HOJE) - timedelta(days=5)  # entrou antes desta checagem: já consolidada
    _base(db, eid, "IVO FICTICIO", "90909", antiga - timedelta(days=300))
    _base(db, eid, "IVO FICTICIO", "91919", antiga)
    db.add(PropostaFechamento(entidade_id=eid, ano=antiga.year, mes=antiga.month, aba="X", linha=1, seguradora="PORTO",
                              ramo="Automóvel", cliente="IVO FICTICIO", origem="KETTE", produtor="GIOVANNA", parceiro="PARCEIRO TESTE"))
    db.commit()
    assert apolice_nova.verificar(db, eid, buscas_email=0) == 0
    assert client.post(f"/api/entidades/{eid}/pendencias/verificar").status_code == 200
    assert _db().scalar(select(Pendencia).where(Pendencia.tipo == "apolice_nova")) is None
