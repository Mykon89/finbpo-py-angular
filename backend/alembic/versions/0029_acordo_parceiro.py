"""Acordos de valor fixo com parceiros (por indicação / mensal, ligados ao grupo/cota do consórcio).

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "acordo_parceiro",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("entidade_id", sa.Integer, sa.ForeignKey("entidade.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("parceiro_id", sa.Integer, sa.ForeignKey("parceiro.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("tipo", sa.String(12), nullable=False),
        sa.Column("grupo", sa.String(20)),
        sa.Column("cota", sa.String(20)),
        sa.Column("cliente", sa.String(200)),
        sa.Column("valor", sa.Numeric(14, 2), nullable=False),
        sa.Column("inicio", sa.Date, nullable=False),
        sa.Column("meses", sa.Integer),
        sa.Column("condicao", sa.String(16), nullable=False),
        sa.Column("parcela_n", sa.Integer, nullable=False, server_default="2"),
        sa.Column("pagos", sa.JSON, nullable=False),
        sa.Column("origem", sa.String(12), nullable=False, server_default="manual"),
        sa.Column("observacao", sa.String(255)),
        sa.Column("ativo", sa.Boolean, nullable=False, server_default=sa.true()),
    )
    op.add_column("repasse_parceiro", sa.Column("acordo_id", sa.Integer,
                                                sa.ForeignKey("acordo_parceiro.id", ondelete="SET NULL")))
    op.create_index("ix_repasse_parceiro_acordo_id", "repasse_parceiro", ["acordo_id"])
    op.add_column("repasse_parceiro", sa.Column("seq", sa.Integer))


def downgrade() -> None:
    op.drop_column("repasse_parceiro", "seq")
    op.drop_index("ix_repasse_parceiro_acordo_id", "repasse_parceiro")
    op.drop_column("repasse_parceiro", "acordo_id")
    op.drop_table("acordo_parceiro")
