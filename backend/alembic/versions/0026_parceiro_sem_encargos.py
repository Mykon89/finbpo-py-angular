"""Repasse a parceiro é sempre % direto sobre a comissão bruta: sai o desconto de encargos.

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("parceiro", "encargos")
    op.drop_column("repasse_parceiro", "encargos")


def downgrade() -> None:
    op.add_column("repasse_parceiro", sa.Column("encargos", sa.Numeric(7, 4)))
    op.add_column("parceiro", sa.Column("encargos", sa.Numeric(7, 4), nullable=False, server_default="0"))
