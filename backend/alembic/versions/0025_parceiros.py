"""Parceiros e repasses (comissões dos parceiros).

Revision ID: 0025
Revises: 0024
"""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

D = sa.Numeric(14, 2)


def upgrade() -> None:
    op.create_table(
        "parceiro",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("entidade_id", sa.Integer, sa.ForeignKey("entidade.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("nome", sa.String(80), nullable=False),
        sa.Column("apelidos", sa.JSON, nullable=False),
        sa.Column("pct", sa.Numeric(7, 4), nullable=False),
        sa.Column("encargos", sa.Numeric(7, 4), nullable=False),
        sa.Column("repassa", sa.Boolean, nullable=False),
        sa.Column("regras", sa.JSON, nullable=False),
        sa.Column("ativo", sa.Boolean, nullable=False),
        sa.Column("pix", sa.String(120)),
        sa.Column("observacao", sa.String(255)),
        sa.Column("contraparte_id", sa.Integer, sa.ForeignKey("contraparte.id", ondelete="SET NULL")),
        sa.UniqueConstraint("entidade_id", "nome", name="uq_parceiro_nome"),
    )
    op.create_table(
        "repasse_parceiro",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("entidade_id", sa.Integer, sa.ForeignKey("entidade.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("parceiro_id", sa.Integer, sa.ForeignKey("parceiro.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("comissao_id", sa.Integer, sa.ForeignKey("comissao.id", ondelete="SET NULL"), index=True),
        sa.Column("comissao_hash", sa.String(64), index=True),
        sa.Column("data", sa.Date, nullable=False, index=True),
        sa.Column("seguradora", sa.String(60)),
        sa.Column("ramo", sa.String(60)),
        sa.Column("cliente", sa.String(200)),
        sa.Column("parcela", sa.String(60)),
        sa.Column("tipo", sa.String(20), nullable=False),
        sa.Column("bruta", D, nullable=False),
        sa.Column("pct", sa.Numeric(7, 4)),
        sa.Column("encargos", sa.Numeric(7, 4)),
        sa.Column("valor", D, nullable=False),
        sa.Column("manual", sa.Boolean, nullable=False),
        sa.Column("situacao", sa.String(12), nullable=False),
        sa.Column("pago_em", sa.Date),
        sa.Column("observacao", sa.String(255)),
        sa.Column("origem", sa.String(12), nullable=False),
        sa.Column("chave_planilha", sa.String(120), index=True),
    )


def downgrade() -> None:
    op.drop_table("repasse_parceiro")
    op.drop_table("parceiro")
