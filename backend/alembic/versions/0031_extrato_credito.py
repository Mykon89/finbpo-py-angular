"""Extrato de comissão pago em mais de um crédito do banco (os créditos além do 1º).

Revision ID: 0031
Revises: 0030
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "extrato_credito",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("extrato_id", sa.Integer, sa.ForeignKey("extrato_comissao.id", ondelete="CASCADE"), nullable=False),
        sa.Column("transacao_id", sa.Integer, sa.ForeignKey("transacao.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("extrato_id", "transacao_id", name="uq_extrato_credito"),
    )
    op.create_index("ix_extrato_credito_extrato_id", "extrato_credito", ["extrato_id"])
    op.create_index("ix_extrato_credito_transacao_id", "extrato_credito", ["transacao_id"])
    # os extratos já gravados com só o 1º crédito são completados pela conciliação (decisoes.completar_varios_creditos)


def downgrade() -> None:
    op.drop_table("extrato_credito")
