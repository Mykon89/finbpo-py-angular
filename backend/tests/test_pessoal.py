"""13º salário em categoria própria, separado do salário do mês (fechamento)."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.db import get_db
from app.main import app
from app.models import (Baixa, Categoria, ContaFinanceira, GrupoDRE, OrigemTransacao, StatusTitulo, TipoConta,
                        TipoTitulo, Titulo, Transacao)
from app.services import pessoal


def _db():
    return next(app.dependency_overrides[get_db]())


def test_decimo_terceiro_sai_de_salarios_e_limpa_o_que_ja_estava(client, corretora):
    eid = corretora["id"]
    db = _db()
    conta = ContaFinanceira(entidade_id=eid, tipo=TipoConta.CORRENTE, nome="Sicoob")
    sal = db.scalar(select(Categoria).where(Categoria.entidade_id == eid, Categoria.nome == "Salários"))
    if not sal:
        sal = Categoria(entidade_id=eid, nome="Salários", grupo_dre=GrupoDRE.DESPESAS_PESSOAL)
    inss = Categoria(entidade_id=eid, nome="INSS sobre Salários - GPS", grupo_dre=GrupoDRE.DESPESAS_PESSOAL)
    db.add_all([conta, sal, inss])
    db.flush()
    n = [0]

    def pago(desc, valor, dia, cat, pix=None):
        if pix is None:
            n[0] += 1
            pix = Transacao(conta_id=conta.id, data=dia, valor=-Decimal(valor), descricao="Pix enviado",
                            origem=OrigemTransacao.OFX, hash=hashlib.sha256(f"p{n[0]}".encode()).hexdigest(),
                            categoria_id=cat.id)
            db.add(pix)
            db.flush()
        t = Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao=desc, valor=Decimal(valor), vencimento=dia,
                   competencia=dia.replace(day=1), categoria_id=cat.id, status=StatusTitulo.PAGO)
        t.baixas.append(Baixa(data=dia, valor=Decimal(valor), transacao_id=pix.id))
        db.add(t)
        db.flush()
        return t, pix

    out, pix_out = pago("SALARIO FABIANA 10/2026", "1678.20", date(2026, 11, 6), sal)
    d1, pix_d1 = pago("FABI CAIXETA 13º SAL 1/2", "2311.91", date(2026, 11, 27), sal)
    d2, pix_d2 = pago("GIOVANNA 13º SAL 1/2", "1601.92", date(2026, 11, 27), sal)
    imp, pix_imp = pago("INSS 13º SALARIO", "300", date(2026, 11, 20), inss)
    # um Pix só pagou salário e 13º juntos: o lançamento fica em Salários, a conta do 13º muda
    junto, pix_junto = pago("SALARIO ANA 11/2026", "1000", date(2026, 12, 5), sal)
    d3, _ = pago("ANA DÉCIMO TERCEIRO 2/2", "500", date(2026, 12, 5), sal, pix=pix_junto)
    aberto = Titulo(entidade_id=eid, tipo=TipoTitulo.PAGAR, descricao="GIOVANNA 13º SAL 2/2", valor=Decimal("1601.92"),
                    vencimento=date(2026, 12, 18), competencia=date(2026, 12, 1), categoria_id=sal.id)
    db.add(aberto)
    db.commit()
    ids = [x.id for x in (out, d1, d2, imp, junto, d3, aberto)]
    pids = [x.id for x in (pix_out, pix_d1, pix_d2, pix_imp, pix_junto)]
    db.close()

    # pela revisão geral da Central de decisões (limpa o que versões anteriores deixaram em "Salários")
    from app.services.revalidar import revalidar

    db = _db()
    revalidar(db, eid)
    db.close()

    db = _db()
    c13 = db.scalar(select(Categoria).where(Categoria.entidade_id == eid, Categoria.nome == pessoal.NOME))
    assert c13 and c13.grupo_dre == GrupoDRE.DESPESAS_PESSOAL
    cat = {t.id: t.categoria_id for t in db.scalars(select(Titulo).where(Titulo.id.in_(ids)))}
    assert [cat[i] for i in ids] == [sal.id, c13.id, c13.id, inss.id, sal.id, c13.id, c13.id]
    catp = {t.id: t.categoria_id for t in db.scalars(select(Transacao).where(Transacao.id.in_(pids)))}
    assert [catp[i] for i in pids] == [sal.id, c13.id, c13.id, inss.id, sal.id]
    db.close()

    # o fechamento de novembro mostra o 13º à parte
    d = client.get(f"/api/entidades/{eid}/fechamento-mensal?ano=2026&mes=11").json()
    desp = {x["categoria"]: Decimal(str(x["valor"])) for x in d["despesas"]}
    assert desp["Salários"] == Decimal("1678.20") and desp[pessoal.NOME] == Decimal("3913.83")

    # de novo: nada muda e não cria outra categoria
    db = _db()
    assert pessoal.separar_decimo_terceiro(db, eid) == 0
    db.commit()
    assert len(db.scalars(select(Categoria).where(Categoria.entidade_id == eid, Categoria.nome == pessoal.NOME)).all()) == 1
    db.close()


def test_reconhece_o_13_so_quando_e_13():
    sim = ["FABI CAIXETA 13º SAL 1/2", "13° salário", "13 SALARIO", "Décimo terceiro", "GIOVANNA 13º 2/2", "13o sal"]
    nao = ["SALARIO FABIANA 10/2026", "ALUGUEL 13/2026", "BOLETO 2013 SALAS", "PARCELA 113", "VENC 13/12"]
    assert all(pessoal.e_decimo_terceiro(s) for s in sim)
    assert not any(pessoal.e_decimo_terceiro(s) for s in nao)
