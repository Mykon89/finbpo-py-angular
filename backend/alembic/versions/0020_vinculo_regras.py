"""Aplica as regras de vínculo às comissões já gravadas: origem só KETTE/ISADORA/ATUALPREV, ISADORA sem produtor/parceiro.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.services.comissoes import normalizar_vinculo

    conn = op.get_bind()
    linhas = conn.execute(sa.text("SELECT id, origem, produtor, parceiro FROM comissao")).all()
    for id_, o, pr, pa in linhas:
        novo = normalizar_vinculo(o, pr, pa)
        if novo != (o, pr, pa):
            conn.execute(sa.text("UPDATE comissao SET origem=:o, produtor=:pr, parceiro=:pa WHERE id=:id"),
                         {"o": novo[0], "pr": novo[1], "pa": novo[2], "id": id_})
    regras = conn.execute(sa.text("SELECT id, acao FROM regra_aprendida WHERE tipo='vinculo'")).all()
    import json

    for id_, acao in regras:
        a = json.loads(acao) if isinstance(acao, str) else dict(acao or {})
        o, pr, pa = normalizar_vinculo(a.get("origem"), a.get("produtor"), a.get("parceiro"))
        if (o, pr, pa) != (a.get("origem"), a.get("produtor"), a.get("parceiro")):
            a.update(origem=o, produtor=pr, parceiro=pa)
            conn.execute(sa.text("UPDATE regra_aprendida SET acao=:a WHERE id=:id"), {"a": json.dumps(a), "id": id_})


def downgrade() -> None:
    pass
