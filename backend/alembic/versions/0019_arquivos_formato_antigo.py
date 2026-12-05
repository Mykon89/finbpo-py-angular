"""Descarta perguntas de arquivo não reconhecido com a mensagem antiga ("aceitos hoje: ...")

Revision ID: 0019
Revises: 0018
"""
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE pendencia SET status = 'descartada', resolvida_em = CURRENT_TIMESTAMP "
               "WHERE tipo = 'arquivo' AND status = 'aberta' AND descricao LIKE '%aceitos hoje%'")


def downgrade() -> None:
    pass
