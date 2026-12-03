"""Últimos extratos de seguradora importados (mais recente primeiro) e o último de cada seguradora.

    docker compose exec backend python -m app.scripts.ultimos_extratos
    docker compose exec backend python -m app.scripts.ultimos_extratos 30
"""

import sys

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Comissao, ExtratoComissao


def main(n: int) -> int:
    db = SessionLocal()
    exts = db.scalars(select(ExtratoComissao).where(ExtratoComissao.arquivo != "planilha")
                      .order_by(ExtratoComissao.importado_em.desc()).limit(n)).all()
    qtd = dict(db.execute(select(Comissao.extrato_id, func.count(Comissao.id)).where(
        Comissao.extrato_id.in_([e.id for e in exts])).group_by(Comissao.extrato_id)).all())
    print(f"Últimos {len(exts)} extratos importados (mais recente primeiro):\n")
    print(f"{'IMPORTADO EM':<17}{'SEGURADORA':<14}{'DATA EXTRATO':<14}{'LÍQUIDO':>12}{'LINHAS':>8}  ARQUIVO")
    for e in exts:
        print(f"{e.importado_em:%d/%m/%Y %H:%M}  {e.seguradora[:13]:<14}{e.data:%d/%m/%Y}    {e.liquido:>12,.2f}{qtd.get(e.id, 0):>8}  {(e.arquivo or '-')[:45]}")
    print("\nÚltimo extrato (pela data do extrato) de cada seguradora:")
    for seg, dt in db.execute(select(ExtratoComissao.seguradora, func.max(ExtratoComissao.data))
                              .group_by(ExtratoComissao.seguradora).order_by(ExtratoComissao.seguradora)).all():
        print(f"  {seg:<14}{dt:%d/%m/%Y}")
    return 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 15))
