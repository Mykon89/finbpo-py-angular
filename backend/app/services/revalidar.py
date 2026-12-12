"""Revisão geral da Central de decisões: toda pergunta aberta é conferida de novo e sai sozinha quando o problema
já não existe (o item foi resolvido por outro caminho, foi apagado ou reimportado) ou quando já há regra aprendida.

Assim uma pergunta criada por uma versão antiga, ou antes de chegar a informação que faltava, não fica parada.
"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Comissao, ExtratoComissao, Pendencia, Recorrencia, Transacao


def _fechar(p: Pendencia, motivo: str) -> None:
    p.status, p.resolvida_em, p.resposta = "resolvida", datetime.now(UTC), {"automatico": motivo}


def _transacoes(db, p):
    return [t for t in (db.get(Transacao, i) for i in (p.contexto or {}).get("ids", [])) if t]


def _comissoes(db, p):
    ids = (p.contexto or {}).get("ids", [])
    return db.scalars(select(Comissao).where(Comissao.id.in_(ids))).all() if ids else []


def _motivo(db: Session, p: Pendencia, vinculadas: set[int]) -> str | None:
    """Por que a pergunta não vale mais (None = continua valendo)."""
    from app.services import decisoes

    ctx, tipo = p.contexto or {}, p.tipo
    if tipo == "categoria":
        ts = _transacoes(db, p)
        if not ts:
            return "lançamentos apagados"
        if all(t.categoria_id for t in ts):
            return "lançamentos já categorizados"
    elif tipo in ("pagador", "credito_sem_extrato", "debito_sem_conta"):
        ts = _transacoes(db, p)
        if not ts:
            return "lançamento apagado"
        if all(t.conciliada or t.id in vinculadas for t in ts):
            return "já conciliado"
        if tipo == "pagador" and decisoes.regra(db, p.entidade_id, "pagador", p.chave):
            return "regra aprendida"
    elif tipo in ("vinculo", "ramo", "negativo"):
        cs = _comissoes(db, p)
        if not cs:
            return "comissões apagadas ou reimportadas"
        if tipo == "vinculo":
            if all(c.origem for c in cs):
                return "vínculo já preenchido"
            r = decisoes.regra(db, p.entidade_id, "vinculo", p.chave)
            if r:
                for c in cs:
                    if not c.origem:
                        c.origem, c.produtor, c.parceiro = (r.acao.get(k) for k in ("origem", "produtor", "parceiro"))
                return "regra aprendida"
        if tipo == "ramo":
            if all(c.ramo and c.ramo != "?" for c in cs):
                return "ramo já preenchido"
            r = decisoes.regra(db, p.entidade_id, "ramo", p.chave)
            if r:
                for c in cs:
                    if not c.ramo or c.ramo == "?":
                        c.ramo = r.acao["ramo"]
                return "regra aprendida"
    elif tipo == "apolice_nova":
        cs = _comissoes(db, p)
        if not cs:
            return "comissões apagadas ou reimportadas"
        if all(c.parceiro for c in cs):
            return "parceiro já preenchido"
    elif tipo == "divergencia":
        if ctx.get("extrato_id") and not db.get(ExtratoComissao, ctx["extrato_id"]):
            return "extrato apagado"
    elif tipo == "novo_negocio":
        if ctx.get("comissao_id") and not db.get(Comissao, ctx["comissao_id"]):
            return "comissão apagada"
    elif tipo == "categoria_socio":
        from app.services import socios

        return socios.ainda_vale(db, p)
    elif tipo == "recorrencia_valor":
        if ctx.get("recorrencia_id") and not db.get(Recorrencia, ctx["recorrencia_id"]):
            return "recorrência apagada"
    return None


def reler(db: Session, entidade_id: int) -> int:
    """Extratos com diferença em aberto são relidos do arquivo guardado com o leitor atual: se um leitor foi
    corrigido depois da importação, o extrato se refaz sozinho e a pergunta sai da Central. Devolve quantos refez."""
    from app.cripto import decifrar_texto
    from app.services import comissoes, extratos_seguradoras

    codigos = set(db.scalars(select(Pendencia.chave).where(Pendencia.entidade_id == entidade_id, Pendencia.tipo == "divergencia",
                                                           Pendencia.status == "aberta")))
    feitos = 0
    for ext in db.scalars(select(ExtratoComissao).where(ExtratoComissao.entidade_id == entidade_id,
                                                        ExtratoComissao.codigo.in_(codigos),
                                                        ExtratoComissao.conteudo.is_not(None))).all() if codigos else []:
        try:
            texto = extratos_seguradoras.texto_do_md(decifrar_texto(ext.conteudo))
            lidos = [e for e in extratos_seguradoras.ler_texto(texto, ext.arquivo or "") if e.codigo == ext.codigo]
        except Exception:  # noqa: BLE001 - arquivo que o leitor atual não abre continua como estava
            continue
        if lidos and not lidos[0].divergencias:
            comissoes.gravar(db, entidade_id, lidos, ext.arquivo or "", texto)
            feitos += 1
    db.commit()
    return feitos


def revalidar(db: Session, entidade_id: int) -> int:
    """Fecha as perguntas abertas que já não fazem sentido. Devolve quantas fechou."""
    reler(db, entidade_id)
    from app.services import documentos_pagar

    documentos_pagar.desfazer_anexos_errados(db, entidade_id)  # documento que caiu na conta errada (versão anterior)
    documentos_pagar.completar_codigos(db, entidade_id)  # boletos anexados por versão anterior: código de barras
    from app.services import parceiros

    parceiros.sincronizar(db, entidade_id)  # repasses dos parceiros acompanham reimportações e vínculos novos
    from app.services import socios

    socios.conferir(db, entidade_id)  # retirada de sócio x despesa: limpa o que versões antigas classificaram errado
    from app.services import pessoal

    pessoal.separar_decimo_terceiro(db, entidade_id)  # 13º em categoria própria, não em "Salários"
    from app.services import estornos

    # Pix devolvido e refeito: o refeito paga a conta reaberta pelo estorno, mesmo sem nova conciliação bancária
    # (ex.: pró-labore 10/2026 estornado em 25/11 e refeito em 26/11, que tinha ido parar no 11/2026)
    estornos.pagar_refeitos(db, entidade_id)
    from app.services import extrato_creditos

    vinculadas = extrato_creditos.ids_ligados(db)
    fechadas = 0
    for p in db.scalars(select(Pendencia).where(Pendencia.entidade_id == entidade_id, Pendencia.status == "aberta")).all():
        m = _motivo(db, p, vinculadas)
        if m:
            _fechar(p, m)
            fechadas += 1
    db.commit()
    return fechadas
