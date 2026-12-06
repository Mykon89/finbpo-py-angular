"""Diagnóstico da Central de decisões (sem nomes de clientes): versão do banco e, para cada pergunta aberta de
crédito/extrato, o que o sistema enxerga. Para colar na conversa quando algo "não mudou".

    docker compose exec backend python -m app.scripts.diagnostico
    docker compose exec backend python -m app.scripts.diagnostico 2026-11   (totais do mês por seguradora e dia)
    docker compose exec backend python -m app.scripts.diagnostico seg CNU YOUSE   (extratos e linhas dessas seguradoras)
"""

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select, text

from app.db import SessionLocal
from app.models import Comissao, ExtratoComissao, Pendencia, Transacao
from app.services.fechamento import norm_seguradora


def main() -> None:
    db = SessionLocal()
    rev = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    print(f"versão do banco: {rev}  (esperado: a mais recente do git pull)")
    abertas = db.scalars(select(Pendencia).where(Pendencia.status == "aberta",
                                                 Pendencia.tipo.in_(["credito_sem_extrato", "pagador", "divergencia"]))).all()
    print(f"perguntas abertas de crédito/extrato: {len(abertas)}")
    for p in abertas:
        ctx = p.contexto or {}
        print(f"\n[{p.tipo}] {p.titulo[:90]}")
        if p.tipo == "divergencia":
            e = db.get(ExtratoComissao, ctx.get("extrato_id")) if ctx.get("extrato_id") else None
            if not e:
                print("  extrato não existe mais")
                continue
            soma = db.scalar(select(func.coalesce(func.sum(Comissao.bruta), 0)).where(Comissao.extrato_id == e.id))
            n = db.scalar(select(func.count(Comissao.id)).where(Comissao.extrato_id == e.id))
            print(f"  {e.codigo}: bruto {e.bruto} · líquido {e.liquido} · {n} linha(s) somando {soma} · arquivo {e.arquivo} · "
                  f".md guardado: {'sim' if db.scalar(select(ExtratoComissao.conteudo.is_not(None)).where(ExtratoComissao.id == e.id)) else 'não'}")
            continue
        for tid in ctx.get("ids", []):
            t = db.get(Transacao, tid)
            if not t:
                print("  lançamento não existe mais")
                continue
            print(f"  crédito {t.data} R$ {t.valor} · conciliado: {t.conciliada}")
            seg = ctx.get("seguradora")
            if seg:
                exts = db.scalars(select(ExtratoComissao).where(
                    ExtratoComissao.data >= t.data - timedelta(days=40), ExtratoComissao.data <= t.data + timedelta(days=10))).all()
                exts = [e for e in exts if norm_seguradora(e.seguradora) == seg]
                print(f"  extratos {seg} perto da data: {len(exts)}")
                for e in sorted(exts, key=lambda e: e.data):
                    marca = " <= bate" if abs(e.liquido - t.valor) <= Decimal("0.05") else ""
                    print(f"    {e.codigo} {e.data} líquido {e.liquido} · recebido {e.recebido_valor} · arquivo {e.arquivo}{marca}")
    db.close()


def mes(texto: str) -> None:
    """Comissões do mês (pela data da linha, como na tela) por seguradora e dia: para comparar com a BASE da planilha."""
    from collections import defaultdict
    from datetime import date

    ano, m = (int(x) for x in texto.split("-"))
    ini, fim = date(ano, m, 1), date(ano + m // 12, m % 12 + 1, 1)
    db = SessionLocal()
    linhas = db.execute(select(Comissao.seguradora, Comissao.data, Comissao.bruta, ExtratoComissao.codigo)
                        .outerjoin(ExtratoComissao, ExtratoComissao.id == Comissao.extrato_id)
                        .where(Comissao.data >= ini, Comissao.data < fim)).all()
    g: dict = defaultdict(lambda: [0, Decimal(0), set()])
    for seg, d, v, cod in linhas:
        x = g[(seg, d)]
        x[0] += 1
        x[1] += v or 0
        x[2].add(cod or "-")
    print(f"{texto}: {len(linhas)} linhas, bruta {sum(x[1] for x in g.values())}")
    for (seg, d), (n, v, cods) in sorted(g.items(), key=lambda k: (k[0][0], k[0][1])):
        print(f"{seg};{d:%d/%m};{n};{v};{','.join(sorted(cods))[:60]}")
    db.close()


def seguradoras(nomes: list[str]) -> None:
    """Extratos (código, data, valores, arquivo) e as datas das linhas de cada seguradora, de qualquer mês."""
    db = SessionLocal()
    alvo = {norm_seguradora(n) for n in nomes}
    exts = [e for e in db.scalars(select(ExtratoComissao).order_by(ExtratoComissao.data)) if norm_seguradora(e.seguradora) in alvo]
    print(f"{len(exts)} extrato(s) de {', '.join(sorted(alvo))}")
    for e in exts:
        n, soma, d1, d2 = db.execute(select(func.count(Comissao.id), func.coalesce(func.sum(Comissao.bruta), 0),
                                            func.min(Comissao.data), func.max(Comissao.data)).where(Comissao.extrato_id == e.id)).one()
        print(f"{e.codigo};{e.seguradora};{e.data:%d/%m/%Y};bruto {e.bruto};líq {e.liquido};recebido {e.recebido_valor};"
              f"arquivo {e.arquivo};{n} linhas {soma};datas {d1} a {d2}")
    soltas = db.execute(select(Comissao.seguradora, func.count(Comissao.id), func.sum(Comissao.bruta), func.min(Comissao.data),
                               func.max(Comissao.data)).where(Comissao.extrato_id.is_(None)).group_by(Comissao.seguradora)).all()
    for seg, n, v, d1, d2 in soltas:
        if norm_seguradora(seg) in alvo:
            print(f"sem extrato: {seg};{n} linhas {v};datas {d1} a {d2}")
    db.close()


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 2 and sys.argv[1] == "seg":
        seguradoras(sys.argv[2:])
    elif len(sys.argv) > 1:
        mes(sys.argv[1])
    else:
        main()
