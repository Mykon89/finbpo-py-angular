"""Início do controle dos pagamentos a parceiros (contas a pagar antes disso não abatem repasses).

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("entidade", sa.Column("parceiros_desde", sa.Date))
    # controle dos repasses começou em março/2026 (jan-fev foram pagos fora do sistema)
    op.execute("UPDATE entidade SET parceiros_desde = DATE '2026-03-01' "
               "WHERE id IN (SELECT DISTINCT entidade_id FROM parceiro)")


def downgrade() -> None:
    op.drop_column("entidade", "parceiros_desde")
