from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.acesso import somente_admin
from app.deps import DB, EntidadeDep
from app.models import StatusTitulo, TipoTitulo, Titulo
from app.schemas import DRE, Aging, AgingFaixa
from app.services.dre import calcular_dre

router = APIRouter(prefix="/entidades/{entidade_id}/relatorios", tags=["relatorios"])

FAIXAS = [
    ("A vencer", None, 0),
    ("Vencido 1-30 dias", 1, 30),
    ("Vencido 31-60 dias", 31, 60),
    ("Vencido 61-90 dias", 61, 90),
    ("Vencido +90 dias", 91, None),
]


@router.get("/integridade", dependencies=[Depends(somente_admin)])  # cruza todas as áreas: só admin
def integridade(entidade: EntidadeDep, db: DB, desde: date | None = None):
    """Verificação dos dados (só lê). `resumo` traz só contagens, sem nomes: pode ir para o suporte."""
    from app.services import integridade as integ

    vs = integ.verificar(db, entidade.id, desde)
    db.rollback()  # garantia: a verificação nunca grava
    return {"resumo": integ.resumo(vs), "verificacoes": [
        {"codigo": v.codigo, "titulo": v.titulo, "gravidade": v.gravidade, "como_corrigir": v.como_corrigir,
         "total": v.total, "valor": str(v.valor), "itens": v.itens, "conferidos": v.conferidos} for v in vs]}


class _Conferido(BaseModel):
    chave: str = Field(max_length=255)
    conferido: bool = True
    descricao: str = Field("", max_length=200)


@router.post("/integridade/conferido")
def marcar_conferido(dados: _Conferido, entidade: EntidadeDep, db: DB,
                     usuario=Depends(somente_admin)):  # noqa: B008
    """Item da verificação que o usuário conferiu e está certo (ex.: conta paga antecipada de propósito, duas retiradas
    iguais no mesmo dia): sai da contagem. Desmarcar volta a mostrar."""
    from app.models import RegraAprendida
    from app.services import decisoes
    from app.services import integridade as integ

    codigo = dados.chave.split(":", 1)[0]
    if ":" not in dados.chave or codigo == "central_aberta" or codigo not in integ.CONFERIVEIS:
        raise HTTPException(422, "Este item não pode ser marcado como conferido")
    if dados.conferido:
        decisoes.aprender(db, entidade.id, integ.CONFERIDO, dados.chave,
                          f"Verificação conferida: {dados.descricao or dados.chave}", {}, usuario.id)
    else:
        r = db.scalar(select(RegraAprendida).where(RegraAprendida.entidade_id == entidade.id,
                                                   RegraAprendida.tipo == integ.CONFERIDO, RegraAprendida.chave == dados.chave))
        if r:
            r.ativa = False
    db.commit()
    return {"chave": dados.chave, "conferido": dados.conferido}


@router.get("/dre", response_model=DRE)
def dre(entidade: EntidadeDep, db: DB, ano: int = Query(ge=2000, le=2100), mes: int = Query(ge=1, le=12)):
    return calcular_dre(db, entidade.id, ano, mes)


@router.get("/aging", response_model=Aging)
def aging(entidade: EntidadeDep, db: DB, tipo: TipoTitulo, data_base: date | None = None):
    base = data_base or date.today()
    titulos = db.scalars(
        select(Titulo)
        .options(selectinload(Titulo.baixas))
        .where(
            Titulo.entidade_id == entidade.id,
            Titulo.tipo == tipo,
            Titulo.status.in_([StatusTitulo.ABERTO, StatusTitulo.PARCIAL]),
        )
    ).all()
    faixas = []
    for rotulo, de, ate in FAIXAS:
        sel = []
        for t in titulos:
            atraso = (base - t.vencimento).days
            if (de is None or atraso >= de) and (ate is None or atraso <= ate):
                sel.append(t)
        faixas.append(AgingFaixa(faixa=rotulo, quantidade=len(sel), valor=sum((t.saldo for t in sel), Decimal("0"))))
    return Aging(tipo=tipo, data_base=base, faixas=faixas)


@router.get("/painel-caixa")
def painel_caixa(entidade: EntidadeDep, db: DB, data_base: date | None = None):
    """A receber, recebido no mês, repasses dos parceiros e o caixa que é da corretora na data-base."""
    from fastapi.encoders import jsonable_encoder

    from app.services import painel_caixa as svc

    return jsonable_encoder(svc.calcular(db, entidade.id, data_base))
