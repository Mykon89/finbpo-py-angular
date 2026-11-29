"""categoria Receita de Serviços nas corretoras já cadastradas

Revision ID: 0017
Revises: 0016
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT INTO categoria (entidade_id, nome, grupo_dre, ativo)
        SELECT e.id, 'Receita de Serviços', 'receita_bruta', TRUE
        FROM entidade e
        WHERE e.segmento = 'corretora'
          AND NOT EXISTS (SELECT 1 FROM categoria c WHERE c.entidade_id = e.id AND lower(c.nome) = lower('Receita de Serviços'))
    """)


def downgrade() -> None:
    pass
