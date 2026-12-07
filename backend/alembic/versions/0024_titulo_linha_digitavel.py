"""Linha digitável do boleto anexado à conta a pagar.

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("titulo", sa.Column("linha_digitavel", sa.String(60), nullable=True))


def downgrade() -> None:
    op.drop_column("titulo", "linha_digitavel")
