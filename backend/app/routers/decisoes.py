"""Central de decisões, "O que o sistema aprendeu" e conexões bancárias."""

from datetime import UTC, date, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from app.deps import DB, EntidadeDep, UsuarioAtual, obter_do_escopo
from app.models import (Categoria, Comissao, ConexaoBancaria, Contraparte, ExtratoComissao, Pendencia, RegraAprendida,
                        RegraCategorizacao)
from app.services import decisoes

router = APIRouter(prefix="/entidades/{entidade_id}", tags=["decisoes"])


class PendenciaLer(BaseModel):
    id: int
    tipo: str
    tipo_rotulo: str
    titulo: str
    descricao: str | None
    opcoes: list[dict]
    sugestao: str | None
    status: str
    ocorrencias: int
    criada_em: datetime
    resolvida_em: datetime | None
    resposta: dict | None
    contexto: dict = {}  # só campos sem dado pessoal (código do ramo, seguradora)
    extratos: list[str] = []  # de onde veio a comissão: extrato, data e arquivo (para saber onde procurar)
    lancamentos: list[str] = []  # lançamentos do banco da pergunta: data, conta, valor, descrição completa


_CONTEXTO_PUBLICO = ("ramo_codigo", "seguradora", "sinal")
_TIPOS_TRANSACAO = ("categoria", "pagador")


_TIPOS_COMISSAO = ("vinculo", "ramo", "ramo_detalhe", "negativo", "novo_negocio")


def _ids_comissao(p: Pendencia) -> list[int]:
    if p.tipo not in _TIPOS_COMISSAO:
        return []
    ctx = p.contexto or {}
    ids = ctx.get("ids") or ([ctx["comissao_id"]] if ctx.get("comissao_id") else [])
    return [i for i in ids if isinstance(i, int)]


def _origens(db, pendencias: list[Pendencia]) -> dict[int, list[str]]:
    """Extrato (código, data e arquivo) de cada comissão das perguntas; sem extrato = veio da BASE da planilha."""
    todos = {i for p in pendencias for i in _ids_comissao(p)}
    if not todos:
        return {}
    linhas = db.execute(select(Comissao.id, Comissao.data, ExtratoComissao.codigo, ExtratoComissao.data, ExtratoComissao.arquivo)
                        .outerjoin(ExtratoComissao, ExtratoComissao.id == Comissao.extrato_id)
                        .where(Comissao.id.in_(todos))).all()
    por_id = {}
    for cid, cdata, cod, edata, arq in linhas:
        if cod:
            por_id[cid] = f"{cod} de {(edata or cdata):%d/%m/%Y}" + (f" (arquivo {arq})" if arq else "")
        else:
            por_id[cid] = f"BASE da planilha, comissão de {cdata:%d/%m/%Y}"
    saida = {}
    for p in pendencias:
        vistos = list(dict.fromkeys(por_id[i] for i in _ids_comissao(p) if i in por_id))
        saida[p.id] = vistos[:5] + ([f"e mais {len(vistos) - 5}"] if len(vistos) > 5 else [])
    return saida


def _lancamentos(db, pendencias: list[Pendencia]) -> dict[int, list[str]]:
    from app.models import ContaFinanceira, Transacao
    from app.services.complemento import e_cpf_texto

    ids = {i for p in pendencias if p.tipo in _TIPOS_TRANSACAO for i in (p.contexto or {}).get("ids", []) if isinstance(i, int)}
    if not ids:
        return {}
    linhas = {t.id: t for t in db.scalars(select(Transacao).where(Transacao.id.in_(ids)))}
    contas = {c.id: c.nome for c in db.scalars(select(ContaFinanceira).where(
        ContaFinanceira.id.in_({t.conta_id for t in linhas.values()})))}
    saida = {}
    for p in pendencias:
        if p.tipo not in _TIPOS_TRANSACAO:
            continue
        ts = sorted((linhas[i] for i in (p.contexto or {}).get("ids", []) if i in linhas), key=lambda t: t.data)
        txt = []
        for t in ts[:8]:
            comp = e_cpf_texto(t.complemento or "")  # CPF de pessoa física sai mascarado (LGPD)
            v = f"{'+' if t.valor > 0 else '-'} R$ {abs(t.valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            txt.append(f"{t.data:%d/%m/%Y} · {contas.get(t.conta_id, '')} · {v} · {t.descricao}"
                       + (f" — {comp}" if comp else "") + (f" · {t.contraparte_nome}" if t.contraparte_nome else ""))
        if len(ts) > 8:
            txt.append(f"e mais {len(ts) - 8}")
        saida[p.id] = txt
    return saida


def _ler(p: Pendencia, origens: dict[int, list[str]] | None = None, lanc: dict[int, list[str]] | None = None) -> PendenciaLer:
    return PendenciaLer(id=p.id, tipo=p.tipo, tipo_rotulo=decisoes.TIPOS.get(p.tipo, p.tipo), titulo=p.titulo, descricao=p.descricao,
                        opcoes=p.opcoes or [], sugestao=p.sugestao, status=p.status, ocorrencias=p.ocorrencias,
                        criada_em=p.criada_em, resolvida_em=p.resolvida_em, resposta=p.resposta,
                        contexto={k: v for k, v in (p.contexto or {}).items() if k in _CONTEXTO_PUBLICO and v},
                        extratos=(origens or {}).get(p.id, []), lancamentos=(lanc or {}).get(p.id, []))


@router.get("/pendencias", response_model=list[PendenciaLer])
def listar(entidade: EntidadeDep, db: DB, status: str = "aberta", tipo: str | None = None, limite: int = 300):
    stmt = select(Pendencia).where(Pendencia.entidade_id == entidade.id, Pendencia.status == status)
    if tipo:
        stmt = stmt.where(Pendencia.tipo == tipo)
    ps = db.scalars(stmt.order_by(Pendencia.criada_em.desc(), Pendencia.id.desc()).limit(limite)).all()
    origens, lanc = _origens(db, ps), _lancamentos(db, ps)
    return [_ler(p, origens, lanc) for p in ps]


@router.get("/pendencias/resumo")
def resumo(entidade: EntidadeDep, db: DB):
    abertas = dict(db.execute(select(Pendencia.tipo, func.count(Pendencia.id)).where(
        Pendencia.entidade_id == entidade.id, Pendencia.status == "aberta").group_by(Pendencia.tipo)).all())
    inicio = datetime.combine(date.today().replace(day=1), datetime.min.time(), tzinfo=UTC)
    perguntas_mes = db.scalar(select(func.count(Pendencia.id)).where(Pendencia.entidade_id == entidade.id, Pendencia.criada_em >= inicio)) or 0
    automaticas = db.scalar(select(func.coalesce(func.sum(RegraAprendida.vezes_aplicada), 0)).where(
        RegraAprendida.entidade_id == entidade.id, RegraAprendida.ultima_aplicacao >= inicio)) or 0
    total = perguntas_mes + automaticas
    return {"abertas": sum(abertas.values()), "por_tipo": {decisoes.TIPOS.get(k, k): v for k, v in abertas.items()},
            "resolvidas_sozinho_no_mes": automaticas, "perguntas_no_mes": perguntas_mes,
            "automatico_pct": round(100 * automaticas / total) if total else None}


class Resposta(BaseModel):
    opcao: str
    valores: dict = {}
    sempre: bool = True


@router.post("/pendencias/{pendencia_id}/responder", response_model=PendenciaLer)
def responder(pendencia_id: int, dados: Resposta, entidade: EntidadeDep, db: DB, usuario: UsuarioAtual):
    p = obter_do_escopo(db, Pendencia, pendencia_id, entidade.id)
    return _ler(decisoes.responder(db, p, dados.opcao, dados.valores, dados.sempre, usuario.id))


@router.post("/pendencias/{pendencia_id}/descartar", response_model=PendenciaLer)
def descartar(pendencia_id: int, entidade: EntidadeDep, db: DB, usuario: UsuarioAtual):
    p = obter_do_escopo(db, Pendencia, pendencia_id, entidade.id)
    p.status, p.resolvida_em, p.resolvida_por = "descartada", datetime.now(UTC), usuario.id
    db.commit()
    return _ler(p)


@router.post("/pendencias/verificar")
def verificar(entidade: EntidadeDep, db: DB):
    """Roda agora as verificações (créditos x extratos, lançamentos sem categoria)."""
    def abertas() -> int:
        return db.scalar(select(func.count(Pendencia.id)).where(Pendencia.entidade_id == entidade.id,
                                                              Pendencia.status == "aberta")) or 0

    antes = abertas()
    velhos = decisoes.descartar_arquivos_mensagem_antiga(db, entidade.id)
    rec = decisoes.conciliar_receber(db, entidade.id)
    from app.services.conciliacao_pagar import conciliar_pagar

    conciliar_pagar(db, entidade.id)  # refaz as perguntas de pagamento sem conta com as sugestões atuais
    grupos = decisoes.gerar_categorias(db, entidade.id)
    from app.models import Segmento
    from app.services import ramos

    ram = ramos.detalhar(db, entidade.id) if entidade.segmento == Segmento.CORRETORA else {}  # atualiza opções e fecha resolvidas
    vinc = decisoes.revisar_vinculos(db, entidade.id) if entidade.segmento == Segmento.CORRETORA else 0
    if entidade.segmento == Segmento.CORRETORA:
        from app.services import apolice_nova

        apolice_nova.verificar(db, entidade.id, buscas_email=0)  # rápido; as buscas novas no e-mail ficam na tarefa diária
        db.commit()
    from app.services.revalidar import revalidar

    revalidadas = revalidar(db, entidade.id)  # por último: fecha o que ficou sem sentido depois de tudo acima
    depois = abertas()
    return {**rec, "grupos_sem_categoria": grupos, "ramos": ram, "vinculos_pelo_email": vinc,
            "arquivos_antigos": velhos, "revalidadas": revalidadas, "abertas_antes": antes, "abertas_depois": depois}


# --- o que o sistema aprendeu
class Aprendido(BaseModel):
    id: str  # "a:<id>" regra aprendida / "c:<id>" regra de categorização
    tipo: str
    descricao: str
    ativa: bool
    vezes_aplicada: int | None
    criada_em: datetime | None


@router.get("/aprendizado", response_model=list[Aprendido])
def aprendizado(entidade: EntidadeDep, db: DB):
    saida = [
        Aprendido(id=f"a:{r.id}", tipo=decisoes.TIPOS.get(r.tipo, r.tipo.replace("_", " ")), descricao=r.descricao, ativa=r.ativa,
                  vezes_aplicada=r.vezes_aplicada, criada_em=r.criada_em)
        for r in db.scalars(select(RegraAprendida).where(RegraAprendida.entidade_id == entidade.id, RegraAprendida.tipo != "categoria")
                            .order_by(RegraAprendida.criada_em.desc()))
    ]
    cats = {c.id: c.nome for c in db.scalars(select(Categoria).where(Categoria.entidade_id == entidade.id))}
    cps = {c.id: c.nome for c in db.scalars(select(Contraparte).where(Contraparte.entidade_id == entidade.id))}
    for r in db.scalars(select(RegraCategorizacao).where(RegraCategorizacao.entidade_id == entidade.id)):
        quem = cps.get(r.contraparte_id) if r.contraparte_id else f'texto "{r.padrao}"'
        saida.append(Aprendido(id=f"c:{r.id}", tipo="Categoria de lançamento", descricao=f"{quem} → {cats.get(r.categoria_id, '?')}",
                               ativa=True, vezes_aplicada=None, criada_em=None))
    return saida


class AprendidoAlterar(BaseModel):
    ativa: bool


@router.patch("/aprendizado/{regra}", response_model=dict)
def alterar_aprendido(regra: str, dados: AprendidoAlterar, entidade: EntidadeDep, db: DB):
    tipo, _, id_ = regra.partition(":")
    if tipo != "a":
        raise HTTPException(422, "Regras de categorização se desligam excluindo")
    r = obter_do_escopo(db, RegraAprendida, int(id_), entidade.id)
    r.ativa = dados.ativa
    db.commit()
    return {"ok": True}


@router.delete("/aprendizado/{regra}", status_code=204)
def excluir_aprendido(regra: str, entidade: EntidadeDep, db: DB):
    tipo, _, id_ = regra.partition(":")
    modelo = RegraAprendida if tipo == "a" else RegraCategorizacao
    db.delete(obter_do_escopo(db, modelo, int(id_), entidade.id))
    db.commit()


# --- conexões bancárias (estrutura para Open Finance / API do banco)
@router.get("/conexoes-bancarias")
def conexoes(entidade: EntidadeDep, db: DB):
    return [
        {"id": c.id, "conta_id": c.conta_id, "provedor": c.provedor, "status": c.status, "ultima_sincronizacao": c.ultima_sincronizacao,
         "lido_ate": c.cursor, "consentimento_expira_em": c.consentimento_expira_em, "erro": c.erro}
        for c in db.scalars(select(ConexaoBancaria).where(ConexaoBancaria.entidade_id == entidade.id))
    ]
