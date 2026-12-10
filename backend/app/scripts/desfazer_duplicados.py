"""Desfaz extratos que entraram em dobro (arquivo da seguradora x planilha com outro código).

Para cada extrato vindo de arquivo no período: se ≥80% das linhas já existem pela planilha (mesmo mês, seguradora,
segurado e valor), copia o código do ramo (e o crédito no banco, se só o duplicado tinha) para as linhas da planilha e apaga
o extrato duplicado. Sem --aplicar só mostra o que faria.

    docker compose exec backend python -m app.scripts.desfazer_duplicados PORTO 2026-06 2026-10
    docker compose exec backend python -m app.scripts.desfazer_duplicados PORTO 2026-06 2026-10 --aplicar
"""

import sys
from collections import Counter

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Comissao, ExtratoComissao
from app.scripts.verificar_comissoes import _mes
from app.services.comissoes import gemeas


def main(seg: str, de: str, ate: str, aplicar: bool) -> int:
    ini, fim = _mes(de), _mes(ate, fim=True)
    db = SessionLocal()
    exts = db.scalars(select(ExtratoComissao).where(
        ExtratoComissao.seguradora == seg, ExtratoComissao.data >= ini, ExtratoComissao.data < fim,
        ExtratoComissao.arquivo.is_not(None), ExtratoComissao.arquivo != "planilha").order_by(ExtratoComissao.data)).all()
    apagados = linhas = codigos = mantidos = 0
    for e in exts:
        cs = db.scalars(select(Comissao).where(Comissao.extrato_id == e.id)).all()
        if not cs:
            continue
        pares = gemeas(db, e.entidade_id, seg, e.data, [(c.apolice, c.bruta, c.cliente) for c in cs], excluir_extrato=e.id)
        achadas = sum(1 for x in pares if x)
        if achadas < 0.8 * len(cs):
            print(f"{e.codigo} ({e.data:%d/%m/%Y}): só {achadas}/{len(cs)} linhas na planilha -> MANTIDO")
            continue
        print(f"{e.codigo} ({e.data:%d/%m/%Y}, {e.arquivo}): {achadas}/{len(cs)} linhas já estão na planilha -> "
              f"{'duplicadas apagadas' if aplicar else 'duplicadas seriam apagadas'}")
        for c, g in zip(cs, pares):
            if g is None:
                continue
            if c.ramo_codigo and not g.ramo_codigo:
                g.ramo_codigo = c.ramo_codigo
                codigos += 1
            if c.ramo == "AUTO" and g.ramo in ("RE", "?"):
                g.ramo = "AUTO"
        # crédito no banco: se só o duplicado estava conciliado, passa para o extrato da planilha
        alvo_id = Counter(g.extrato_id for g in pares if g and g.extrato_id).most_common(1)
        alvo = db.get(ExtratoComissao, alvo_id[0][0]) if alvo_id else None
        if alvo and e.recebido_valor is not None and alvo.recebido_valor is None:
            alvo.recebido_valor, alvo.recebido_em, alvo.transacao_id = e.recebido_valor, e.recebido_em, e.transacao_id
            from app.models import ExtratoCredito  # pago em vários créditos: os outros também passam

            for r in db.scalars(select(ExtratoCredito).where(ExtratoCredito.extrato_id == e.id)):
                r.extrato_id = alvo.id
        sobras = [c for c, g in zip(cs, pares) if g is None]
        for c, g in zip(cs, pares):
            if g is not None:
                db.delete(c)
                linhas += 1
        db.flush()
        # o extrato só some se não sobrar linha nova nem crédito no banco que só ele tenha
        guarda_credito = e.recebido_valor is not None and not (alvo and alvo.recebido_valor is not None)
        if sobras or guarda_credito:
            motivo = f"{len(sobras)} linha(s) que não estão na planilha" if sobras else "o crédito no banco"
            print(f"    extrato mantido só com {motivo}")
            mantidos += 1
        else:
            db.delete(e)
            apagados += 1
    print(f"\nExtratos apagados: {apagados} · mantidos com linhas novas/crédito: {mantidos} · "
          f"linhas repetidas: {linhas} · códigos do ramo aproveitados: {codigos}")
    if aplicar:
        db.commit()
        from app.services import ramos

        for eid in {e.entidade_id for e in exts}:
            ramos.detalhar(db, eid)  # perguntas passam a mostrar o código; as resolvidas pelo código se fecham
        print("Aplicado.")
    else:
        db.rollback()
        print("Nada foi alterado. Para aplicar, rode de novo com --aplicar")
    return 0


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if x != "--aplicar"] or ["PORTO", "2026-06", "2026-10"]
    sys.exit(main(a[0].upper(), a[1], a[2], "--aplicar" in sys.argv))
