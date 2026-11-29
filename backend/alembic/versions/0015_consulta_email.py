"""busca no e-mail (cache do que foi extraído)

Revision ID: 0015
Revises: 0014
"""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "consulta_email",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entidade_id", sa.Integer(), sa.ForeignKey("entidade.id", ondelete="CASCADE", name="fk_consulta_email_entidade"), nullable=False),
        sa.Column("chave", sa.String(255), nullable=False),
        sa.Column("resultado", sa.JSON(), nullable=True),
        sa.Column("consultado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("entidade_id", "chave", name="uq_consulta_email"),
    )
    op.create_index("ix_consulta_email_entidade_id", "consulta_email", ["entidade_id"])


def downgrade() -> None:
    op.drop_table("consulta_email")
