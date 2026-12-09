import re
import uuid
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Query, UploadFile
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import selectinload

from app.deps import DB, EntidadeDep, obter_do_escopo
from app.models import Baixa, Categoria, CentroCusto, Contraparte, StatusTitulo, TipoTitulo, Titulo, Transacao
from app.schemas import BaixaManual, TituloAtualizar, TituloCriar, TituloLer
from app.services.conciliacao import atualizar_status

router = APIRouter(prefix="/entidades/{entidade_id}/titulos", tags=["titulos"])


def _somar_meses(d: date, meses: int) -> date:
    mes = d.month - 1 + meses
    ano = d.year + mes // 12
    mes = mes % 12 + 1
    dias = [31, 29 if ano % 4 == 0 and (ano % 100 != 0 or ano % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return date(ano, mes, min(d.day, dias[mes - 1]))


def _validar_refs(db, entidade_id: int, dados) -> None:
    for campo, modelo in (("categoria_id", Categoria), ("contraparte_id", Contraparte), ("centro_custo_id", CentroCusto)):
        valor = getattr(dados, campo, None)
        if valor is not None:
            obter_do_escopo(db, modelo, valor, entidade_id)


def _obter(db, entidade_id: int, titulo_id: int) -> Titulo:
    return obter_do_escopo(db, Titulo, titulo_id, entidade_id)


@router.get("", response_model=list[TituloLer])
def listar(
    entidade: EntidadeDep,
    db: DB,
    tipo: TipoTitulo | None = None,
    status: list[StatusTitulo] | None = Query(None),  # sem Query o FastAPI ignorava o filtro da tela
    vencimento_de: date | None = None,
    vencimento_ate: date | None = None,
    incluir_atrasados: bool = False,
    limite: int = Query(5000, le=20000),
):
    stmt = select(Titulo).options(selectinload(Titulo.baixas)).where(Titulo.entidade_id == entidade.id)
    if tipo:
        stmt = stmt.where(Titulo.tipo == tipo)
    if status:
        stmt = stmt.where(Titulo.status.in_(status))
    periodo = []
    if vencimento_de:
        periodo.append(Titulo.vencimento >= vencimento_de)
    if vencimento_ate:
        periodo.append(Titulo.vencimento <= vencimento_ate)
    if periodo and incluir_atrasados and vencimento_de:
        # o mês escolhido + o que ficou em aberto de antes
        atrasado = and_(Titulo.vencimento < vencimento_de, Titulo.status.in_([StatusTitulo.ABERTO, StatusTitulo.PARCIAL]))
        stmt = stmt.where(or_(and_(*periodo), atrasado))
    elif periodo:
        stmt = stmt.where(*periodo)
    return db.scalars(stmt.order_by(Titulo.vencimento, Titulo.id).limit(limite)).all()


_REGRA = re.compile(r"conciliado \(([^)]+)\)")


@router.get("/baixas-automaticas")
def baixas_automaticas(entidade: EntidadeDep, db: DB, desde: date | None = None):
    """Revisão: contas a pagar quitadas por um lançamento do banco, com a regra usada e os dias entre o pagamento e o
    vencimento. Pagas antes de vencer (dias negativos) vêm primeiro: são as que mais podem ter sido quitadas errado."""
    desde = desde or date.today() - timedelta(days=180)
    linhas = db.execute(
        select(Baixa, Titulo, Transacao).join(Titulo, Baixa.titulo_id == Titulo.id)
        .join(Transacao, Baixa.transacao_id == Transacao.id)
        .where(Titulo.entidade_id == entidade.id, Titulo.tipo == TipoTitulo.PAGAR, Baixa.data >= desde)).all()
    saida = []
    for b, t, trn in linhas:
        regras = _REGRA.findall(t.observacao or "")
        saida.append({
            "baixa_id": b.id, "titulo_id": t.id, "descricao": t.descricao, "vencimento": t.vencimento,
            "valor_conta": t.valor, "pago_em": b.data, "valor_pago": b.valor, "dias": (b.data - t.vencimento).days,
            "banco": " ".join(x for x in (trn.descricao, trn.complemento) if x)[:160],
            "favorecido": trn.contraparte_nome, "regra": regras[-1] if regras else "confirmada por você",
            "automatica": bool(regras),
        })
    saida.sort(key=lambda x: (x["dias"] >= 0, x["dias"] if x["dias"] < 0 else 0, -x["pago_em"].toordinal()))
    return saida


@router.post("", response_model=list[TituloLer], status_code=201)
def criar(dados: TituloCriar, entidade: EntidadeDep, db: DB):
    _validar_refs(db, entidade.id, dados)
    grupo = str(uuid.uuid4()) if dados.parcelas > 1 else None
    competencia = (dados.competencia or dados.vencimento).replace(day=1)
    titulos = []
    for i in range(dados.parcelas):
        sufixo = f" ({i + 1}/{dados.parcelas})" if dados.parcelas > 1 else ""
        t = Titulo(
            entidade_id=entidade.id,
            tipo=dados.tipo,
            descricao=dados.descricao + sufixo,
            contraparte_id=dados.contraparte_id,
            categoria_id=dados.categoria_id,
            centro_custo_id=dados.centro_custo_id,
            competencia=_somar_meses(competencia, i),
            vencimento=_somar_meses(dados.vencimento, i),
            valor=dados.valor,
            parcela=i + 1,
            total_parcelas=dados.parcelas,
            grupo_parcelas=grupo,
            observacao=dados.observacao,
        )
        db.add(t)
        titulos.append(t)
    db.commit()
    return titulos


@router.post("/documentos")
async def enviar_documentos(arquivos: list[UploadFile], entidade: EntidadeDep, db: DB):
    """Boletos e recibos de salário antes do pagamento: acertam a previsão (valor e vencimento) e ficam anexados."""
    from dataclasses import asdict

    from app.services import documentos_pagar

    documentos_pagar.desfazer_anexos_errados(db, entidade.id)  # o que a versão anterior pôs na conta errada
    saida = []
    for arq in arquivos:
        r = documentos_pagar.processar(db, entidade.id, await arq.read(), arq.filename or "documento.pdf")
        saida.append(asdict(r))
    return saida


@router.get("/{titulo_id}/anexo")
def baixar_anexo(titulo_id: int, entidade: EntidadeDep, db: DB):
    from fastapi.responses import Response

    from app.cripto import decifrar_bytes

    t = _obter(db, entidade.id, titulo_id)
    dado = decifrar_bytes(t.anexo)
    if not dado:
        raise HTTPException(404, "Esta conta não tem documento anexado")
    tipo = "application/pdf" if (t.anexo_nome or "").lower().endswith(".pdf") else "application/octet-stream"
    return Response(dado, media_type=tipo, headers={"Content-Disposition": f'inline; filename="{t.anexo_nome or "documento"}"'})


@router.get("/{titulo_id}", response_model=TituloLer)
def obter(titulo_id: int, entidade: EntidadeDep, db: DB):
    return _obter(db, entidade.id, titulo_id)


@router.patch("/{titulo_id}", response_model=TituloLer)
def atualizar(titulo_id: int, dados: TituloAtualizar, entidade: EntidadeDep, db: DB):
    titulo = _obter(db, entidade.id, titulo_id)
    if titulo.status in (StatusTitulo.PAGO, StatusTitulo.CANCELADO):
        raise HTTPException(409, "Título pago ou cancelado não pode ser alterado")
    _validar_refs(db, entidade.id, dados)
    antes, valor_antes = titulo.vencimento, titulo.valor
    for k, v in dados.model_dump(exclude_unset=True, exclude={"aplicar_proximas", "escopo"}).items():
        setattr(titulo, k, v.replace(day=1) if k == "competencia" and v else v)
    escopo = dados.escopo or ("proximas" if dados.aplicar_proximas else "esta")
    if escopo != "esta":
        from app.services.recorrencias import aplicar_na_mesma_conta

        aplicar_na_mesma_conta(db, titulo, antes, escopo == "todas",
                               vencimento=titulo.vencimento != antes, valor=titulo.valor != valor_antes)
    atualizar_status(titulo)
    db.commit()
    return titulo


def _repasses(db, eid: int, titulo) -> None:
    """Conta paga/estornada ao parceiro quita/reabre os repasses dele (Comissões dos parceiros)."""
    from app.models import TipoTitulo
    from app.services import parceiros

    if titulo.tipo == TipoTitulo.PAGAR:
        db.flush()
        parceiros.abater_pagamentos(db, eid)


@router.post("/{titulo_id}/baixar", response_model=TituloLer)
def baixar(titulo_id: int, dados: BaixaManual, entidade: EntidadeDep, db: DB):
    """Baixa manual (sem transação de extrato), ex.: pagamento em dinheiro."""
    titulo = _obter(db, entidade.id, titulo_id)
    if titulo.status in (StatusTitulo.PAGO, StatusTitulo.CANCELADO):
        raise HTTPException(409, "Título já pago ou cancelado")
    valor = dados.valor or titulo.saldo
    if valor > titulo.saldo:
        raise HTTPException(422, "Valor maior que o saldo do título")
    titulo.baixas.append(Baixa(data=dados.data, valor=valor))
    atualizar_status(titulo)
    _repasses(db, entidade.id, titulo)
    db.commit()
    return titulo


@router.post("/{titulo_id}/cancelar", response_model=TituloLer)
def cancelar(titulo_id: int, entidade: EntidadeDep, db: DB):
    titulo = _obter(db, entidade.id, titulo_id)
    if titulo.baixas:
        raise HTTPException(409, "Estorne as baixas antes de cancelar")
    titulo.status = StatusTitulo.CANCELADO
    db.commit()
    return titulo


@router.delete("/{titulo_id}/baixas/{baixa_id}", response_model=TituloLer)
def estornar_baixa(titulo_id: int, baixa_id: int, entidade: EntidadeDep, db: DB):
    titulo = _obter(db, entidade.id, titulo_id)
    baixa = next((b for b in titulo.baixas if b.id == baixa_id), None)
    if not baixa:
        raise HTTPException(404, "Baixa não encontrada")
    if baixa.transacao_id:
        trn = db.get(Transacao, baixa.transacao_id)
        if trn:
            from app.services import decisoes

            decisoes.recusar_vinculo(db, entidade.id, trn.id, f"tit:{titulo.id}",
                                     f"Não ligar o lançamento de {trn.data:%d/%m/%Y} (R$ {abs(trn.valor)}) à conta {titulo.descricao}"[:255])
    from app.services.conciliacao_pagar import desfazer_baixa

    desfazer_baixa(db, titulo, baixa)
    db.flush()
    _repasses(db, entidade.id, titulo)
    db.commit()
    return titulo
