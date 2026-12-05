"""Diagnóstico da Central de decisões (sem nomes de clientes): versão do banco e, para cada pergunta aberta de
crédito/extrato, o que o sistema enxerga. Para colar na conversa quando algo "não mudou".

    docker compose exec backend python -m app.scripts.diagnostico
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


if __name__ == "__main__":
    main()
