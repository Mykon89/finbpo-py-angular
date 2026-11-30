"""Religa as linhas da planilha (sem extrato) aos extratos da seguradora e tira comissão em dobro.

1) Extrato com soma das linhas menor que o total: liga as linhas da planilha sem extrato, mesma seguradora e mesma
   data, se com elas a soma fechar com o total do extrato (diferença até R$ 0,05).
2) Comissão em dobro (linha da planilha sem extrato x linha de um extrato, mesma apólice, data e valor): passa
   origem/produtor/parceiro da planilha para a linha do extrato, se faltarem, e apaga a da planilha.
Sem --aplicar só mostra o que faria.

    docker compose exec backend python -m app.scripts.religar_extratos PORTO 2026-06 2026-10
    docker compose exec backend python -m app.scripts.religar_extratos PORTO 2026-06 2026-10 --aplicar
"""

import sys
from decimal import Decimal

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Comissao, ExtratoComissao
from app.scripts.verificar_comissoes import _mes
from app.services.comissoes import _apol, mesma_comissao


def main(seg: str, de: str, ate: str, aplicar: bool) -> int:
    ini, fim = _mes(de), _mes(ate, fim=True)
    db = SessionLocal()
    soltas = db.scalars(select(Comissao).where(Comissao.seguradora == seg, Comissao.extrato_id.is_(None),
                                               Comissao.data >= ini, Comissao.data < fim)).all()

    # 2) comissão em dobro
    com_extrato = db.scalars(select(Comissao).where(Comissao.seguradora == seg, Comissao.extrato_id.is_not(None),
                                                    Comissao.data >= ini, Comissao.data < fim)).all()
    idx = {}
    for c in com_extrato:
        idx.setdefault((_apol(c.apolice), c.data, c.bruta), []).append(c)
    apagadas = set()
    for s in soltas:
        par = idx.get((_apol(s.apolice), s.data, s.bruta))
        k = next((i for i, c in enumerate(par or []) if mesma_comissao(s.apolice, s.cliente, c.apolice, c.cliente)), None)
        if k is None or not _apol(s.apolice):
            continue
        alvo = par.pop(k)
        for campo in ("origem", "produtor", "parceiro"):
            if not getattr(alvo, campo) and getattr(s, campo):
                setattr(alvo, campo, getattr(s, campo))
        print(f"Em dobro: apólice {_apol(s.apolice)} {s.data:%d/%m/%Y} R$ {s.bruta:,.2f} -> fica a do extrato "
              f"{'(vínculo copiado da planilha)' if s.origem or s.produtor or s.parceiro else ''}")
        apagadas.add(s.id)
        db.delete(s)

    # 1) religar
    exts = db.scalars(select(ExtratoComissao).where(ExtratoComissao.seguradora == seg, ExtratoComissao.data >= ini,
                                                    ExtratoComissao.data < fim)).all()
    ligadas = 0
    for e in exts:
        soma = db.scalar(select(func.coalesce(func.sum(Comissao.bruta), 0)).where(
            Comissao.extrato_id == e.id, Comissao.id.not_in(apagadas or {0}))) or Decimal("0")
        falta = (e.bruto or Decimal("0")) - Decimal(soma)
        if falta <= Decimal("0.05"):
            continue
        cand = [s for s in soltas if s.id not in apagadas and s.extrato_id is None and s.data == e.data]
        total = sum((s.bruta for s in cand), Decimal("0"))
        if cand and abs(total - falta) <= Decimal("0.05"):
            print(f"{e.codigo} ({e.data:%d/%m/%Y}): liga {len(cand)} linha(s) da planilha, soma fecha em R$ {e.bruto:,.2f}")
            for s in cand:
                s.extrato_id = e.id
            ligadas += len(cand)
        else:
            print(f"{e.codigo} ({e.data:%d/%m/%Y}): faltam R$ {falta:,.2f} e as {len(cand)} linha(s) soltas da mesma data "
                  f"somam R$ {total:,.2f} -> NÃO mexi (conferir à mão)")
    print(f"\nEm dobro removidas: {len(apagadas)} · linhas religadas: {ligadas}")
    if aplicar:
        db.commit()
        print("Aplicado.")
    else:
        db.rollback()
        print("Nada foi alterado. Para aplicar, rode de novo com --aplicar")
    return 0


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if x != "--aplicar"] or ["PORTO", "2026-06", "2026-10"]
    sys.exit(main(a[0].upper(), a[1], a[2], "--aplicar" in sys.argv))
