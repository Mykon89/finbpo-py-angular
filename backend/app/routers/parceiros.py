"""Comissões dos parceiros: cadastro com a regra de repasse, painel, extrato por parceiro, pagar e importar a planilha."""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.deps import DB, EntidadeDep, obter_do_escopo
from app.models import AcordoParceiro, Parceiro, RepasseParceiro
from app.services import parceiros as svc

router = APIRouter(prefix="/entidades/{entidade_id}", tags=["parceiros"])


class Regra(BaseModel):
    apelido: str
    pct: float = Field(ge=0, le=1)
    encargos: float = Field(0, ge=0, lt=1)
    repassa: bool = True


class ParceiroDados(BaseModel):
    nome: str = Field(min_length=2, max_length=80)
    apelidos: list[str] = []
    pct: Decimal = Field(Decimal("0.7"), ge=0, le=1)
    encargos: Decimal = Field(Decimal("0"), ge=0, lt=1)  # só regra diferenciada (TRUST: 15%)
    repassa: bool = True
    regras: list[Regra] = []
    ativo: bool = True
    pix: str | None = None
    observacao: str | None = None
    contraparte_id: int | None = None


def _gravar(p: Parceiro, d: ParceiroDados) -> None:
    p.nome = svc.norm(d.nome)
    p.apelidos = sorted({svc.norm(a) for a in d.apelidos if svc.norm(a) and svc.norm(a) != p.nome})
    p.pct, p.encargos, p.repassa, p.ativo = d.pct, d.encargos, d.repassa, d.ativo
    p.trust_ajustado = True  # o que a pessoa salvou vale
    p.regras = [{**r.model_dump(), "apelido": svc.norm(r.apelido)} for r in d.regras if svc.norm(r.apelido)]
    p.pix, p.observacao, p.contraparte_id = d.pix or None, d.observacao or None, d.contraparte_id


@router.get("/parceiros")
def painel(entidade: EntidadeDep, db: DB, hoje: date | None = None):
    return {**svc.resumo(db, entidade.id, hoje), "inicio_regras": svc.inicio_regras(db, entidade.id, hoje),
            "parceiros_desde": entidade.parceiros_desde}


@router.post("/parceiros/sincronizar")
def sincronizar(entidade: EntidadeDep, db: DB):
    r = svc.sincronizar(db, entidade.id)
    db.commit()
    return r


@router.post("/parceiros/criar-da-base")
def criar_da_base(entidade: EntidadeDep, db: DB):
    criados = svc.criar_da_base(db, entidade.id)
    r = svc.sincronizar(db, entidade.id)
    db.commit()
    return {"criados": criados, **r}


@router.post("/parceiros", status_code=201)
def criar(dados: ParceiroDados, entidade: EntidadeDep, db: DB):
    if db.scalar(select(Parceiro).where(Parceiro.entidade_id == entidade.id, Parceiro.nome == svc.norm(dados.nome))):
        raise HTTPException(409, "Já existe um parceiro com esse nome")
    if svc.norm(dados.nome) in svc._produtoras(db, entidade.id)[0]:
        raise HTTPException(409, "É produtora: a comissão dela está em Comissão das produtoras")
    p = Parceiro(entidade_id=entidade.id)
    _gravar(p, dados)
    if "encargos" not in dados.model_fields_set and p.nome.startswith("TRUST"):
        p.encargos = svc.TRUST_ENCARGOS  # regra diferenciada: (bruta - 15%) / 2
    db.add(p)
    db.flush()
    svc.sincronizar(db, entidade.id)
    db.commit()
    return {"id": p.id}


@router.put("/parceiros/{parceiro_id}")
def atualizar(parceiro_id: int, dados: ParceiroDados, entidade: EntidadeDep, db: DB):
    p = obter_do_escopo(db, Parceiro, parceiro_id, entidade.id)
    _gravar(p, dados)
    db.flush()
    r = svc.sincronizar(db, entidade.id)  # pendentes recalculam com a regra nova; quitados ficam como foram pagos
    db.commit()
    return r


@router.delete("/parceiros/{parceiro_id}", status_code=204)
def apagar(parceiro_id: int, entidade: EntidadeDep, db: DB):
    p = obter_do_escopo(db, Parceiro, parceiro_id, entidade.id)
    if db.scalar(select(RepasseParceiro.id).where(RepasseParceiro.parceiro_id == p.id, RepasseParceiro.situacao == "quitado")):
        raise HTTPException(409, "Parceiro com repasses pagos: desative em vez de apagar")
    db.delete(p)
    db.commit()


@router.get("/parceiros/buscar")
def buscar(entidade: EntidadeDep, db: DB, q: str = ""):
    """Histórico: cliente, parceiro ou seguradora — inclusive comissões antigas que não geram repasse."""
    return svc.buscar(db, entidade.id, q)


@router.get("/parceiros/{parceiro_id}/extrato")
def extrato(parceiro_id: int, entidade: EntidadeDep, db: DB, ano: int | None = None):
    obter_do_escopo(db, Parceiro, parceiro_id, entidade.id)
    return svc.extrato(db, entidade.id, parceiro_id, ano or svc.ano_padrao(db, entidade.id))


class Pagar(BaseModel):
    ids: list[int]
    pago_em: date | None = None


def _repasses(db, eid: int, ids: list[int]) -> list[RepasseParceiro]:
    return db.scalars(select(RepasseParceiro).where(RepasseParceiro.entidade_id == eid, RepasseParceiro.id.in_(ids))).all()


@router.post("/parceiros/repasses/pagar")
def pagar(dados: Pagar, entidade: EntidadeDep, db: DB):
    n = 0
    for r in _repasses(db, entidade.id, dados.ids):
        if r.situacao in ("pendente", "aguardando"):
            r.situacao, r.pago_em = "quitado", dados.pago_em or date.today()
            n += 1
    db.commit()
    return {"pagos": n}


@router.post("/parceiros/repasses/reabrir")
def reabrir(dados: Pagar, entidade: EntidadeDep, db: DB):
    n = 0
    for r in _repasses(db, entidade.id, dados.ids):
        if r.situacao == "quitado" and not r.titulo_id:  # quitado pela conta a pagar: desfaça na conta
            r.situacao, r.pago_em = "pendente", None
            n += 1
    svc.sincronizar(db, entidade.id)
    db.commit()
    return {"reabertos": n}


class Ajuste(BaseModel):
    valor: Decimal | None = None  # None = volta para a regra
    observacao: str | None = None
    sem_repasse: bool | None = None


@router.put("/parceiros/repasses/{repasse_id}")
def ajustar(repasse_id: int, dados: Ajuste, entidade: EntidadeDep, db: DB):
    r = obter_do_escopo(db, RepasseParceiro, repasse_id, entidade.id)
    if r.situacao == "quitado":
        raise HTTPException(409, "Repasse já pago: reabra antes de ajustar")
    r.observacao = (dados.observacao or "").strip()[:255] or None
    if dados.sem_repasse is not None:
        r.situacao = "sem_repasse" if dados.sem_repasse else "pendente"
        r.manual = True
    if dados.valor is not None:
        r.valor, r.manual = dados.valor.quantize(Decimal("0.01")), True
    elif dados.sem_repasse is None and (r.comissao_id or r.acordo_id):
        r.manual = False  # volta a seguir a regra
    db.flush()
    svc.sincronizar(db, entidade.id)
    db.commit()
    return svc._linha(r)


class Avulso(BaseModel):
    data: date
    cliente: str = Field(min_length=2)
    valor: Decimal
    tipo: str = Field("avulso", pattern="^(consorcio|avulso)$")
    seguradora: str | None = None
    ramo: str | None = None
    observacao: str | None = None


@router.post("/parceiros/{parceiro_id}/repasses", status_code=201)
def avulso(parceiro_id: int, dados: Avulso, entidade: EntidadeDep, db: DB):
    """Lançamento fora da base de comissões: consórcio, acerto."""
    obter_do_escopo(db, Parceiro, parceiro_id, entidade.id)
    r = RepasseParceiro(entidade_id=entidade.id, parceiro_id=parceiro_id, data=dados.data, cliente=dados.cliente.strip().upper(),
                        valor=dados.valor, bruta=Decimal("0"), tipo=dados.tipo, seguradora=dados.seguradora, ramo=dados.ramo,
                        observacao=dados.observacao, origem="manual", manual=True, situacao="pendente")
    db.add(r)
    db.commit()
    return svc._linha(r)


@router.delete("/parceiros/repasses/{repasse_id}", status_code=204)
def apagar_repasse(repasse_id: int, entidade: EntidadeDep, db: DB):
    r = obter_do_escopo(db, RepasseParceiro, repasse_id, entidade.id)
    if r.comissao_id and r.origem == "sistema":
        raise HTTPException(409, "Repasse vem da base de comissões: marque 'sem repasse' em vez de apagar")
    if r.origem == "acordo":
        raise HTTPException(409, "Repasse vem de um acordo fixo: marque 'sem repasse' ou desative o acordo")
    db.delete(r)
    db.commit()


class AcordoDados(BaseModel):
    tipo: str = Field(pattern="^(indicacao|mensal)$")
    grupo: str | None = Field(None, max_length=20)
    cota: str | None = Field(None, max_length=20)
    cliente: str | None = Field(None, max_length=200)
    valor: Decimal = Field(gt=0)
    inicio: date
    meses: int | None = Field(None, ge=1, le=360)
    condicao: str = Field("apos_parcela", pattern="^(imediato|mes_seguinte|apos_parcela|calendario|por_parcela)$")
    parcela_n: int = Field(2, ge=1, le=360)
    pagos: list[int] = []
    observacao: str | None = Field(None, max_length=255)
    ativo: bool = True


def _gravar_acordo(a: AcordoParceiro, d: AcordoDados) -> None:
    for k, v in d.model_dump().items():
        setattr(a, k, v.strip() if isinstance(v, str) else v)
    a.grupo, a.cota = (a.grupo or "").upper() or None, (a.cota or "") or None
    a.cliente = (a.cliente or "").upper() or None
    if a.tipo == "indicacao" and a.condicao in ("calendario", "por_parcela"):
        a.condicao = "apos_parcela"
    if a.tipo == "mensal" and a.condicao not in ("calendario", "por_parcela"):
        a.condicao = "por_parcela" if a.grupo and a.cota else "calendario"
    if a.condicao == "por_parcela" and not (a.grupo and a.cota):
        raise HTTPException(422, "A cada parcela recebida precisa do grupo/cota do consórcio")
    if a.condicao == "apos_parcela" and not (a.grupo and a.cota):
        raise HTTPException(422, "Após a parcela recebida precisa do grupo/cota do consórcio")
    a.valor = d.valor.quantize(Decimal("0.01"))


@router.post("/parceiros/{parceiro_id}/acordos", status_code=201)
def criar_acordo(parceiro_id: int, dados: AcordoDados, entidade: EntidadeDep, db: DB):
    """Valor fixo combinado: por indicação (R$ 250 por cota) ou mensal, ligado ao grupo/cota do consórcio."""
    obter_do_escopo(db, Parceiro, parceiro_id, entidade.id)
    a = AcordoParceiro(entidade_id=entidade.id, parceiro_id=parceiro_id, origem="manual")
    _gravar_acordo(a, dados)
    db.add(a)
    db.flush()
    svc.sincronizar(db, entidade.id)
    db.commit()
    return {"id": a.id}


@router.put("/parceiros/acordos/{acordo_id}")
def atualizar_acordo(acordo_id: int, dados: AcordoDados, entidade: EntidadeDep, db: DB):
    a = obter_do_escopo(db, AcordoParceiro, acordo_id, entidade.id)
    _gravar_acordo(a, dados)
    a.origem = "manual"  # editado à mão: a planilha não sobrescreve mais
    db.flush()
    svc.sincronizar(db, entidade.id)
    db.commit()
    return {"id": a.id}


@router.delete("/parceiros/acordos/{acordo_id}", status_code=204)
def apagar_acordo(acordo_id: int, entidade: EntidadeDep, db: DB):
    """Pendentes do acordo saem; os já pagos ficam no extrato."""
    a = obter_do_escopo(db, AcordoParceiro, acordo_id, entidade.id)
    if a.origem == "base":  # criado da base: fica desativado, senão a próxima sincronização o recria
        a.ativo = False
    else:
        for r in db.scalars(select(RepasseParceiro).where(RepasseParceiro.acordo_id == a.id)):
            r.acordo_id = None
        db.delete(a)
    db.flush()
    svc.sincronizar(db, entidade.id)
    db.commit()


class Sobra(BaseModel):
    observacao: str | None = Field(None, max_length=255)


@router.post("/parceiros/sobras/{titulo_id}", status_code=201)
def registrar_sobra(titulo_id: int, dados: Sobra, entidade: EntidadeDep, db: DB):
    """Conta paga ao parceiro sem comissão na base (repasse direto do que a seguradora pagou à corretora, adiantamento)."""
    r = svc.registrar_sobra(db, entidade.id, titulo_id, dados.observacao)
    if not r:
        raise HTTPException(409, "Essa conta já está toda abatida ou não é de parceiro")
    db.commit()
    return svc._linha(r)


@router.post("/parceiros/importar-planilha")
async def importar(arquivo: UploadFile, entidade: EntidadeDep, db: DB):
    if not (arquivo.filename or "").lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Envie a planilha em .xlsx")
    res = svc.importar_planilha(db, entidade.id, await arquivo.read())
    res["sincronizacao"] = svc.sincronizar(db, entidade.id)
    db.commit()
    return res
