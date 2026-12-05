"""Respostas de ramo já dadas passam a valer para todas as linhas do mesmo cliente na seguradora
(com e sem apólice: planilha x extrato).

Revision ID: 0022
Revises: 0021
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.services.comissoes import _nome_chave
    from app.services.fechamento import norm_seguradora

    conn = op.get_bind()
    for id_, ent, chave, acao in conn.execute(sa.text(
            "SELECT id, entidade_id, chave, acao FROM regra_aprendida WHERE tipo='ramo_detalhe'")).all():
        a = json.loads(acao) if isinstance(acao, str) else dict(acao or {})
        if a.get("cliente_chave"):
            continue
        ctx = conn.execute(sa.text("SELECT contexto FROM pendencia WHERE entidade_id=:e AND tipo='ramo_detalhe' AND chave=:c "
                                   "ORDER BY id DESC LIMIT 1"), {"e": ent, "c": chave}).scalar()
        ctx = json.loads(ctx) if isinstance(ctx, str) else (ctx or {})
        if not ctx.get("cliente"):
            continue
        a.update(cliente_chave=f"{norm_seguradora(ctx.get('seguradora') or '')}|{_nome_chave(ctx['cliente'])}",
                 ramo_codigo=ctx.get("ramo_codigo"))
        conn.execute(sa.text("UPDATE regra_aprendida SET acao=:a WHERE id=:id"), {"a": json.dumps(a), "id": id_})


def downgrade() -> None:
    pass
