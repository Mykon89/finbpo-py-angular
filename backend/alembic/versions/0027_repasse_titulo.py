"""Repasse a parceiro quitado pela conta a pagar.

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("repasse_parceiro", sa.Column("titulo_id", sa.Integer, sa.ForeignKey("titulo.id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_repasse_parceiro_titulo_id", "repasse_parceiro", ["titulo_id"])
    op.add_column("repasse_parceiro", sa.Column("pago_auto", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("repasse_parceiro", "pago_auto")
    op.drop_index("ix_repasse_parceiro_titulo_id", "repasse_parceiro")
    op.drop_column("repasse_parceiro", "titulo_id")
