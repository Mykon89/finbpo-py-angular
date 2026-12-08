"""Regra diferenciada: encargos descontados antes da % (TRUST SCC = (bruta - 15%) / 2).

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("parceiro", sa.Column("encargos", sa.Numeric(7, 4), nullable=False, server_default="0"))
    op.add_column("parceiro", sa.Column("trust_ajustado", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("repasse_parceiro", sa.Column("encargos", sa.Numeric(7, 4)))


def downgrade() -> None:
    op.drop_column("repasse_parceiro", "encargos")
    op.drop_column("parceiro", "trust_ajustado")
    op.drop_column("parceiro", "encargos")
