"""Guarda o arquivo original do extrato (cifrado) para reler sozinho quando um leitor for corrigido.

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("extrato_comissao", sa.Column("conteudo", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("extrato_comissao", "conteudo")
