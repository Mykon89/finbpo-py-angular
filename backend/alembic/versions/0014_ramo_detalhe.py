"""comissão: ramo detalhado

Revision ID: 0014
Revises: 0013
"""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("comissao", sa.Column("ramo_detalhe", sa.String(60), nullable=True))
    op.create_index("ix_comissao_ramo_detalhe", "comissao", ["ramo_detalhe"])


def downgrade() -> None:
    op.drop_index("ix_comissao_ramo_detalhe", "comissao")
    op.drop_column("comissao", "ramo_detalhe")
