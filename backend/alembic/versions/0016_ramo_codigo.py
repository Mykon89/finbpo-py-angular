"""comissão: código do ramo no extrato

Revision ID: 0016
Revises: 0015
"""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("comissao", sa.Column("ramo_codigo", sa.String(20), nullable=True))


def downgrade() -> None:
    op.drop_column("comissao", "ramo_codigo")
