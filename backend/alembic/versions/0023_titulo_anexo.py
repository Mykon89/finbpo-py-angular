"""Boleto/recibo anexado à conta a pagar (cifrado).

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("titulo", sa.Column("anexo", sa.LargeBinary(), nullable=True))
    op.add_column("titulo", sa.Column("anexo_nome", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("titulo", "anexo_nome")
    op.drop_column("titulo", "anexo")
