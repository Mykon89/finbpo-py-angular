"""fechamento: verificação automática

Revision ID: 0013
Revises: 0012
"""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("entidade", sa.Column("fechamento_versao", sa.String(64), nullable=True))
    op.add_column("entidade", sa.Column("fechamento_resumo", sa.String(255), nullable=True))
    op.add_column("entidade", sa.Column("fechamento_erro", sa.String(255), nullable=True))


def downgrade() -> None:
    for c in ("fechamento_erro", "fechamento_resumo", "fechamento_versao"):
        op.drop_column("entidade", c)
