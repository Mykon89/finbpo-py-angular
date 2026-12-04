"""FECHAMENTO: vigência final, % comissão, imposto, com. corretora, PAGO e 1º PAGTO

Revision ID: 0018
Revises: 0017
"""
from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_COLS = (
    ("vigencia_fim", sa.Date()),
    ("comissao_pct", sa.Numeric(7, 4)),
    ("imposto", sa.Numeric(14, 2)),
    ("com_corretora", sa.Numeric(14, 2)),
    ("pago", sa.String(30)),
    ("primeiro_pagto", sa.Date()),
)


def upgrade() -> None:
    for nome, tipo in _COLS:
        op.add_column("proposta_fechamento", sa.Column(nome, tipo, nullable=True))


def downgrade() -> None:
    for nome, _ in _COLS:
        op.drop_column("proposta_fechamento", nome)
