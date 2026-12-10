"""Estorno: o banco devolve um pagamento (Pix devolvido, TED estornada). A saída e a entrada de mesmo valor se anulam:
as duas vão para a categoria "Estorno" (fora do resultado) e saem da conciliação e da Central de decisões.

Ex.: dois Pix de R$ 226,18 para o posto e um "Estorno Pix ... Auto Posto" de R$ 226,18: um Pix anula o estorno,
o outro continua sendo o abastecimento.
"""

import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Categoria, ContaFinanceira, GrupoDRE, Transacao

TEXTO_ESTORNO = re.compile(r"ESTORN|DEVOLU|DEVOLVID", re.I)
NOME_CATEGORIA = "Estorno (pagamento devolvido)"


def _so_digitos(t: str | None) -> str:
    return re.sub(r"\D", "", t or "")


def _categoria(db: Session, eid: int) -> Categoria:
    cat = db.scalar(select(Categoria).where(Categoria.entidade_id == eid, Categoria.nome.ilike("estorno%")))
    if not cat:
        cat = Categoria(entidade_id=eid, nome=NOME_CATEGORIA, grupo_dre=GrupoDRE.NAO_OPERACIONAL)
        db.add(cat)
        db.flush()
    return cat


def _texto(t: Transacao) -> str:
    return " ".join(x for x in (t.descricao, t.complemento, t.contraparte_nome) if x)


def _mesmo_favorecido(e: Transacao, s: Transacao) -> bool:
    """Mesmo CNPJ/CPF (no campo ou escrito na descrição do estorno), mesma contraparte ou nome em comum."""
    from app.services.categorizacao import palavras

    doc_s = _so_digitos(s.contraparte_documento)
    if doc_s and len(doc_s) in (11, 14) and (doc_s == _so_digitos(e.contraparte_documento) or doc_s in _so_digitos(_texto(e))):
        return True
    # CPF mascarado pelo banco nos dois lados (Sicoob: "***.476.251-**"); com o CPF inteiro na saída, os 6 do meio
    mask_e = _mascarados(e)
    if mask_e and (mask_e & _mascarados(s) or (len(doc_s) == 11 and doc_s[3:9] in mask_e)):
        return True
    if _docs_no_texto(e) & (_docs_no_texto(s) | ({doc_s} if doc_s else set())):  # CNPJ/CPF escrito nos dois
        return True
    if e.contraparte_id and e.contraparte_id == s.contraparte_id:
        return True
    genericas = {"estorno", "pix", "emitido", "enviado", "devolvido", "devolucao", "ted", "transferencia", "outra"}
    return bool((palavras(e.contraparte_nome or "") - genericas) & (palavras(_texto(s)) - genericas))


_CPF_MASCARADO = re.compile(r"\*{3}\.?(\d{3})\.?(\d{3})-?\*{2}")


def _mascarados(t: Transacao) -> set[str]:
    return {a + b for a, b in _CPF_MASCARADO.findall(_texto(t))}


_DOC_ESCRITO = re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}[/ ]?\d{4}-?\d{2}\b|\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")


def _docs_no_texto(t: Transacao) -> set[str]:
    return {_so_digitos(d) for d in _DOC_ESCRITO.findall(_texto(t))}


def _baixa_da_planilha_estornada(db: Session, eid: int, s: Transacao, livres: list[Transacao]):
    """Baixa sem banco (planilha) do mesmo dia e valor do pagamento estornado: registra o pagamento que voltou. Só quando
    não sobra outra saída livre igual naquele dia que possa ser a dela (senão fica para conferir)."""
    from app.models import Baixa, Titulo, TipoTitulo

    if any(x.id != s.id and x.data == s.data and x.valor == s.valor for x in livres):
        return None
    bs = db.scalars(select(Baixa).join(Titulo).where(
        Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR, Baixa.transacao_id.is_(None),
        Baixa.data == s.data, Baixa.valor == -s.valor)).all()
    return bs[0] if len(bs) == 1 else None


def parear(db: Session, eid: int, dias: int = 180) -> int:
    """Acha cada entrada de estorno e a saída que ela devolve. Devolve quantos pares fechou.

    Vale também quando a saída já tinha sido ligada a uma conta (a planilha deu a conta como paga naquele dia, ou a
    conciliação rodou antes do estorno chegar) e quando o estorno já tinha categoria posta à mão: o dinheiro voltou, então
    a baixa daquela saída é desfeita (a conta volta a ficar em aberto, com o motivo na observação)."""
    from datetime import date

    from app.models import Baixa, ExtratoComissao

    trs = db.scalars(select(Transacao).join(ContaFinanceira).where(
        ContaFinanceira.entidade_id == eid, Transacao.data >= date.today() - timedelta(days=dias))).all()
    candidatas = [t for t in trs if t.valor > 0 and t.categoria_origem != "estorno" and TEXTO_ESTORNO.search(_texto(t))]
    if not candidatas:
        return 0
    ids = [t.id for t in trs]
    baixas: dict[int, list[Baixa]] = {}
    for b in db.scalars(select(Baixa).where(Baixa.transacao_id.in_(ids))):
        baixas.setdefault(b.transacao_id, []).append(b)
    com_extrato = set(db.scalars(select(ExtratoComissao.transacao_id).where(ExtratoComissao.transacao_id.in_(ids))))
    # entrada já ligada a conta a receber ou extrato de comissão é recebimento, não estorno
    entradas = [t for t in candidatas if t.id not in baixas and t.id not in com_extrato]
    saidas = [t for t in trs if t.valor < 0 and t.categoria_origem != "estorno"]
    usados: set[int] = set()
    cat = None
    feitos = 0
    for e in sorted(entradas, key=lambda t: t.data):
        cands = [s for s in saidas if s.id not in usados and s.conta_id == e.conta_id and -s.valor == e.valor
                 and timedelta(0) <= e.data - s.data <= timedelta(days=15) and _mesmo_favorecido(e, s)]
        if not cands:
            continue
        # antes a saída livre (só desfaz baixa se não houver outra), sem categoria, a mais recente
        s = min(cands, key=lambda s: (s.id in baixas, s.categoria_id is not None, e.data - s.data))
        desfazer = baixas.pop(s.id, [])
        if not desfazer:  # ainda solta: a planilha pode ter dado a conta como paga por ela
            livres = [x for x in saidas if x.id not in usados and x.id not in baixas and x.categoria_origem != "estorno"]
            b = _baixa_da_planilha_estornada(db, eid, s, livres)
            desfazer = [b] if b else []
        if desfazer:
            from app.services.conciliacao_pagar import desfazer_baixa

            for b in desfazer:
                tit = b.titulo
                desfazer_baixa(db, tit, b)
                tit.observacao = ((tit.observacao or "") + f" · pagamento de {s.data:%d/%m/%Y} (R$ {-s.valor}) estornado "
                                  "pelo banco: baixa desfeita").strip(" ·")[:2000]
        cat = cat or _categoria(db, eid)
        for t in (e, s):
            t.categoria_id, t.categoria_origem, t.conciliada = cat.id, "estorno", True
        usados.add(s.id)
        feitos += 1
    if feitos:
        db.flush()
    return feitos


_ESTORNADO = re.compile(r"pagamento de (\d{2})/(\d{2})/(\d{4}) \(R\$ [\d.]+\) estornado pelo banco: baixa desfeita")


def pagar_refeitos(db: Session, eid: int) -> int:
    """Pagamento devolvido e refeito dias depois (ex.: Pix do pró-labore de 25/11 estornado e enviado de novo em 26/11):
    a conta reaberta pelo estorno é paga pelo pagamento refeito, quando ele foi parar (pela planilha ou pela conciliação)
    numa conta do mesmo fornecedor e valor que só vence mais de 5 dias depois. Essa outra volta a ficar em aberto."""
    from datetime import date

    from app.models import Baixa, Titulo, TipoTitulo, StatusTitulo
    from app.services.conciliacao import vincular
    from app.services.conciliacao_pagar import ANTECIPADO, desfazer_baixa
    from app.services.recorrencias import _desc_base

    feitos = 0
    reabertas = db.scalars(select(Titulo).where(
        Titulo.entidade_id == eid, Titulo.tipo == TipoTitulo.PAGAR, Titulo.status == StatusTitulo.ABERTO,
        Titulo.observacao.like("%estornado pelo banco: baixa desfeita%"))).all()
    for t in reabertas:
        m = _ESTORNADO.findall(t.observacao or "")
        if not m:
            continue
        d, mes, ano = m[-1]
        dia = date(int(ano), int(mes), int(d))

        def _mesma_conta(u: Titulo) -> bool:
            if t.contraparte_id and u.contraparte_id:
                return t.contraparte_id == u.contraparte_id and _desc_base(t.descricao) == _desc_base(u.descricao)
            return _desc_base(t.descricao) == _desc_base(u.descricao)

        achou = None
        for tr in db.scalars(select(Transacao).join(ContaFinanceira).where(
                ContaFinanceira.entidade_id == eid, Transacao.valor == -t.saldo, Transacao.conciliada.is_(True),
                Transacao.data > dia, Transacao.data <= dia + timedelta(days=15)).order_by(Transacao.data)):
            if tr.categoria_origem == "estorno":
                continue
            bs = db.scalars(select(Baixa).where(Baixa.transacao_id == tr.id)).all()
            if len(bs) != 1:
                continue
            u = bs[0].titulo
            if (u.id != t.id and u.tipo == TipoTitulo.PAGAR and u.valor == t.valor and _mesma_conta(u)
                    and (bs[0].data - u.vencimento).days < ANTECIPADO and u.vencimento > t.vencimento):
                achou = (tr, bs[0], u)
                break
        if not achou:
            continue
        tr, b, u = achou
        desfazer_baixa(db, u, b)
        u.observacao = ((u.observacao or "") + f" · o pagamento de {tr.data:%d/%m/%Y} era o refeito de {t.descricao} "
                        "(estornado): baixa passada para ela").strip(" ·")[:2000]
        vincular(db, tr, t, -tr.valor)
        t.observacao = ((t.observacao or "") + f" · paga pelo pagamento refeito em {tr.data:%d/%m/%Y}").strip(" ·")[:2000]
        feitos += 1
    if feitos:
        db.commit()
    return feitos
