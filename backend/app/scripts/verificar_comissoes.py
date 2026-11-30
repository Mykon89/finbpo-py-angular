"""Confere a importação de extratos de uma seguradora: totais por extrato, duplicidades e código do ramo.

Uso (no PC, na pasta do projeto):
    docker compose exec backend python -m app.scripts.verificar_comissoes PORTO 2026-06 2026-10
Mostra só códigos de extrato, apólices e valores (sem nome de cliente).
"""

import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Comissao, ExtratoComissao


def _mes(t: str, fim: bool = False) -> date:
    a, m = map(int, t.split("-"))
    if fim:
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
    return date(a, m, 1)


def main(seg: str, de: str, ate: str) -> int:
    ini, fim = _mes(de), _mes(ate, fim=True)
    db = SessionLocal()
    problemas = 0
    print(f"== {seg} de {de} a {ate}\n")

    # 1) cada extrato: linhas e soma x total do extrato
    exts = db.scalars(select(ExtratoComissao).where(ExtratoComissao.seguradora == seg, ExtratoComissao.data >= ini,
                                                    ExtratoComissao.data < fim).order_by(ExtratoComissao.data)).all()
    soma = dict(db.execute(select(Comissao.extrato_id, func.sum(Comissao.bruta)).where(
        Comissao.extrato_id.in_([e.id for e in exts])).group_by(Comissao.extrato_id)).all())
    qtd = dict(db.execute(select(Comissao.extrato_id, func.count(Comissao.id)).where(
        Comissao.extrato_id.in_([e.id for e in exts])).group_by(Comissao.extrato_id)).all())
    print(f"{'EXTRATO':<22}{'DATA':<12}{'LINHAS':>7}{'SOMA LINHAS':>14}{'BRUTO EXTRATO':>15}  ORIGEM")
    for e in exts:
        s = soma.get(e.id) or Decimal("0")
        dif = abs(s - (e.bruto or 0)) > Decimal("0.05") and (e.bruto or 0) != 0
        problemas += dif
        print(f"{e.codigo:<22}{e.data:%d/%m/%Y}  {qtd.get(e.id, 0):>6}{s:>14,.2f}{(e.bruto or 0):>15,.2f}  "
              f"{'planilha' if (e.arquivo or '') == 'planilha' else (e.arquivo or '-')[:30]}{'  <-- SOMA DIFERENTE' if dif else ''}")

    # 2) mesmo extrato com dois códigos (planilha x arquivo): mesma data e mesmo bruto
    por_valor = defaultdict(list)
    for e in exts:
        por_valor[(e.data, e.bruto)].append(e.codigo)
    gemeos = [v for v in por_valor.values() if len(v) > 1]
    print(f"\nExtratos repetidos com códigos diferentes: {len(gemeos)}")
    for v in gemeos:
        print("   ", " = ".join(v))
    problemas += len(gemeos)

    # 3) mesma comissão em extratos diferentes (apólice + data + valor)
    linhas = db.execute(select(Comissao.apolice, Comissao.data, Comissao.bruta, Comissao.extrato_id).where(
        Comissao.seguradora == seg, Comissao.data >= ini, Comissao.data < fim)).all()
    cod = {e.id: e.codigo for e in exts}
    grupos = defaultdict(set)
    for ap, dt, br, ex in linhas:
        grupos[((ap or "").lstrip("0").replace("-", "").replace(".", ""), dt, br)].add(ex)
    dup = {k: v for k, v in grupos.items() if len(v) > 1}
    print(f"\nComissões em mais de um extrato (apólice + data + valor): {len(dup)}")
    for (ap, dt, br), v in list(dup.items())[:30]:
        print(f"    apólice {ap or '-'} {dt:%d/%m/%Y} R$ {br:,.2f} em {', '.join(cod.get(x, 'BASE sem extrato') for x in v)}")
    problemas += len(dup)

    # 4) código do ramo
    com_cod = sum(1 for _ in db.scalars(select(Comissao.id).where(
        Comissao.seguradora == seg, Comissao.data >= ini, Comissao.data < fim, Comissao.ramo_codigo.is_not(None))))
    print(f"\nLinhas no período: {len(linhas)} · com código do ramo: {com_cod}")
    print("\nRESULTADO:", "tudo certo, sem duplicidade" if not problemas else f"{problemas} ponto(s) para conferir")
    return 0 if not problemas else 1


if __name__ == "__main__":
    a = sys.argv[1:] or ["PORTO", "2026-06", "2026-10"]
    sys.exit(main(a[0].upper(), a[1], a[2]))
