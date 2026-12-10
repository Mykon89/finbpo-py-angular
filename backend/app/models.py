import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    LargeBinary,
    event,
    JSON,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.cripto import Documento
from app.db import Base

Dinheiro = Numeric(14, 2)


def _enum(cls: type[enum.Enum]) -> Enum:
    # native_enum=False: armazena como VARCHAR, facilita migrações
    return Enum(cls, native_enum=False, length=20, values_callable=lambda e: [m.value for m in e])


class TipoEntidade(str, enum.Enum):
    PJ = "PJ"
    PF = "PF"


class Segmento(str, enum.Enum):
    CORRETORA = "corretora"
    CLINICA = "clinica"
    PF = "pf"


class TipoConta(str, enum.Enum):
    CORRENTE = "corrente"
    POUPANCA = "poupanca"
    CARTAO = "cartao"
    CAIXA = "caixa"
    MAQUININHA = "maquininha"


class TipoTitulo(str, enum.Enum):
    PAGAR = "pagar"
    RECEBER = "receber"


class StatusTitulo(str, enum.Enum):
    ABERTO = "aberto"
    PARCIAL = "parcial"
    PAGO = "pago"
    CANCELADO = "cancelado"


class OrigemTransacao(str, enum.Enum):
    OFX = "ofx"
    PDF = "pdf"
    API = "api"
    MANUAL = "manual"


class Natureza(str, enum.Enum):
    FIXA = "fixa"
    VARIAVEL = "variavel"


class Frequencia(str, enum.Enum):
    MENSAL = "mensal"
    SEMANAL = "semanal"
    QUINZENAL = "quinzenal"
    ANUAL = "anual"
    UNICA = "unica"
    PARCELADA = "parcelada"


class AjusteDiaUtil(str, enum.Enum):
    NENHUM = "nenhum"
    ANTECIPAR = "antecipar"
    POSTERGAR = "postergar"


class GrupoDRE(str, enum.Enum):
    RECEITA_BRUTA = "receita_bruta"
    DEDUCOES = "deducoes"
    CUSTOS = "custos"
    DESPESAS_PESSOAL = "despesas_pessoal"
    DESPESAS_ADMINISTRATIVAS = "despesas_adm"
    DESPESAS_COMERCIAIS = "despesas_comerciais"
    RECEITAS_FINANCEIRAS = "receitas_fin"
    DESPESAS_FINANCEIRAS = "despesas_fin"
    IMPOSTOS_LUCRO = "impostos_lucro"
    NAO_OPERACIONAL = "nao_operacional"  # transferências, aportes, retiradas


class Usuario(Base):
    __tablename__ = "usuario"

    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    senha_hash: Mapped[str] = mapped_column(String(255))
    ativo: Mapped[bool] = mapped_column(default=True)
    # admin edita tudo; leitor (diretoria/colaboradores) só vê as áreas e empresas do grupo
    papel: Mapped[str] = mapped_column(String(10), default="admin", server_default="admin")
    grupo_id: Mapped[int | None] = mapped_column(ForeignKey("grupo_acesso.id", ondelete="SET NULL"))

    grupo: Mapped["GrupoAcesso | None"] = relationship(lazy="joined")
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Entidade(Base):
    __tablename__ = "entidade"
    __table_args__ = (UniqueConstraint("documento", name="uq_entidade_documento"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[TipoEntidade] = mapped_column(_enum(TipoEntidade))
    segmento: Mapped[Segmento] = mapped_column(_enum(Segmento))
    nome: Mapped[str] = mapped_column(String(160))  # nome de exibição
    documento: Mapped[str | None] = mapped_column(Documento())  # CNPJ/CPF, só dígitos (CPF cifrado)
    email: Mapped[str | None] = mapped_column(String(180))
    telefone: Mapped[str | None] = mapped_column(String(30))
    ativo: Mapped[bool] = mapped_column(default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    parceiros_desde: Mapped[date | None] = mapped_column(Date)  # contas a pagar de parceiros controladas a partir daqui

    # Dados cadastrais (Receita Federal, para PJ)
    razao_social: Mapped[str | None] = mapped_column(String(200))
    nome_fantasia: Mapped[str | None] = mapped_column(String(200))
    situacao_cadastral: Mapped[str | None] = mapped_column(String(40))
    data_abertura: Mapped[date | None] = mapped_column(Date)
    natureza_juridica: Mapped[str | None] = mapped_column(String(120))
    porte: Mapped[str | None] = mapped_column(String(40))
    cnae_principal: Mapped[str | None] = mapped_column(String(7))
    cnae_descricao: Mapped[str | None] = mapped_column(String(255))
    cnaes_secundarios: Mapped[list | None] = mapped_column(JSON)
    optante_simples: Mapped[bool | None] = mapped_column()
    mei: Mapped[bool | None] = mapped_column()
    dados_atualizados_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Endereço
    cep: Mapped[str | None] = mapped_column(String(8))
    logradouro: Mapped[str | None] = mapped_column(String(200))
    numero: Mapped[str | None] = mapped_column(String(20))
    complemento: Mapped[str | None] = mapped_column(String(200))
    bairro: Mapped[str | None] = mapped_column(String(120))
    municipio: Mapped[str | None] = mapped_column(String(120))
    uf: Mapped[str | None] = mapped_column(String(2))

    # Planilha "FECHAMENTO DE PROPOSTAS" (Google Sheets) usada no vínculo e em "novo negócio"
    fechamento_planilha_id: Mapped[str | None] = mapped_column(String(120))
    fechamento_sincronizado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fechamento_versao: Mapped[str | None] = mapped_column(String(64))  # modifiedTime do Google (ou hash do arquivo)
    fechamento_resumo: Mapped[str | None] = mapped_column(String(255))  # o que mudou na última atualização
    fechamento_erro: Mapped[str | None] = mapped_column(String(255))  # falha da última verificação

    contas: Mapped[list["ContaFinanceira"]] = relationship(back_populates="entidade")


class Categoria(Base):
    __tablename__ = "categoria"
    __table_args__ = (UniqueConstraint("entidade_id", "nome"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    nome: Mapped[str] = mapped_column(String(120))
    grupo_dre: Mapped[GrupoDRE] = mapped_column(_enum(GrupoDRE))
    ativo: Mapped[bool] = mapped_column(default=True, server_default="true")  # inativa some das listas de escolha


class CentroCusto(Base):
    __tablename__ = "centro_custo"
    __table_args__ = (UniqueConstraint("entidade_id", "nome"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    nome: Mapped[str] = mapped_column(String(120))


class Contraparte(Base):
    """Fornecedor, cliente, seguradora, profissional etc."""

    __tablename__ = "contraparte"
    __table_args__ = (UniqueConstraint("entidade_id", "documento", name="uq_contraparte_documento"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    nome: Mapped[str] = mapped_column(String(160))
    documento: Mapped[str | None] = mapped_column(Documento())


class ContaFinanceira(Base):
    __tablename__ = "conta_financeira"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[TipoConta] = mapped_column(_enum(TipoConta))
    nome: Mapped[str] = mapped_column(String(120))
    banco_codigo: Mapped[str | None] = mapped_column(String(10))  # código COMPE (ex.: 341, 077)
    agencia: Mapped[str | None] = mapped_column(String(20))
    numero: Mapped[str | None] = mapped_column(String(40))  # ACCTID do OFX
    saldo_inicial: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    ativo: Mapped[bool] = mapped_column(default=True)

    entidade: Mapped[Entidade] = relationship(back_populates="contas")


class Transacao(Base):
    __tablename__ = "transacao"
    __table_args__ = (UniqueConstraint("conta_id", "hash", name="uq_transacao_conta_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    conta_id: Mapped[int] = mapped_column(ForeignKey("conta_financeira.id", ondelete="CASCADE"), index=True)
    data: Mapped[date] = mapped_column(Date, index=True)
    valor: Mapped[Decimal] = mapped_column(Dinheiro)  # negativo = saída
    descricao: Mapped[str] = mapped_column(String(255))
    fitid: Mapped[str | None] = mapped_column(String(255))
    hash: Mapped[str] = mapped_column(String(64))  # deduplicação
    origem: Mapped[OrigemTransacao] = mapped_column(_enum(OrigemTransacao))
    categoria_id: Mapped[int | None] = mapped_column(ForeignKey("categoria.id", ondelete="SET NULL"))
    # Como a categoria foi definida: manual, regra, sugestao (aprendizado interno) ou ia (Claude via MCP)
    categoria_origem: Mapped[str | None] = mapped_column(String(10))
    conciliada: Mapped[bool] = mapped_column(default=False, index=True)
    importacao_id: Mapped[int | None] = mapped_column(ForeignKey("importacao.id", ondelete="SET NULL"))
    # Quem pagou/recebeu: vem do próprio OFX (quando o banco informa) ou de XLSX/PDF complementar
    contraparte_id: Mapped[int | None] = mapped_column(ForeignKey("contraparte.id", ondelete="SET NULL"), index=True)
    contraparte_nome: Mapped[str | None] = mapped_column(String(160))
    contraparte_documento: Mapped[str | None] = mapped_column(Documento())
    complemento: Mapped[str | None] = mapped_column(String(255))  # descrição mais completa do XLSX/PDF

    conta: Mapped[ContaFinanceira] = relationship()
    categoria: Mapped[Categoria | None] = relationship()
    contraparte: Mapped[Contraparte | None] = relationship()


class Importacao(Base):
    __tablename__ = "importacao"

    id: Mapped[int] = mapped_column(primary_key=True)
    conta_id: Mapped[int] = mapped_column(ForeignKey("conta_financeira.id", ondelete="CASCADE"), index=True)
    arquivo: Mapped[str] = mapped_column(String(255))
    origem: Mapped[OrigemTransacao] = mapped_column(_enum(OrigemTransacao))
    total_lidas: Mapped[int] = mapped_column(default=0)
    total_novas: Mapped[int] = mapped_column(default=0)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Titulo(Base):
    __tablename__ = "titulo"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[TipoTitulo] = mapped_column(_enum(TipoTitulo), index=True)
    descricao: Mapped[str] = mapped_column(String(255))
    contraparte_id: Mapped[int | None] = mapped_column(ForeignKey("contraparte.id", ondelete="SET NULL"))
    categoria_id: Mapped[int | None] = mapped_column(ForeignKey("categoria.id", ondelete="SET NULL"))
    centro_custo_id: Mapped[int | None] = mapped_column(ForeignKey("centro_custo.id", ondelete="SET NULL"))
    competencia: Mapped[date] = mapped_column(Date)  # primeiro dia do mês de competência
    vencimento: Mapped[date] = mapped_column(Date, index=True)
    valor: Mapped[Decimal] = mapped_column(Dinheiro)  # sempre positivo
    status: Mapped[StatusTitulo] = mapped_column(_enum(StatusTitulo), default=StatusTitulo.ABERTO, index=True)
    parcela: Mapped[int] = mapped_column(default=1)
    total_parcelas: Mapped[int] = mapped_column(default=1)
    grupo_parcelas: Mapped[str | None] = mapped_column(String(36))
    observacao: Mapped[str | None] = mapped_column(Text)
    desconto: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"), server_default="0")
    natureza: Mapped[Natureza | None] = mapped_column(_enum(Natureza))
    codigo_externo: Mapped[str | None] = mapped_column(String(40), index=True)  # ID de origem (ex.: M0001 da planilha)
    recorrencia_id: Mapped[int | None] = mapped_column(ForeignKey("recorrencia.id", ondelete="SET NULL"), index=True)
    anexo: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)  # boleto/recibo cifrado
    anexo_nome: Mapped[str | None] = mapped_column(String(255))
    linha_digitavel: Mapped[str | None] = mapped_column(String(60))  # do boleto anexado ("Copiar código")

    baixas: Mapped[list["Baixa"]] = relationship(back_populates="titulo", cascade="all, delete-orphan")

    @property
    def valor_baixado(self) -> Decimal:
        return sum((b.valor for b in self.baixas), Decimal("0"))

    @property
    def saldo(self) -> Decimal:
        return self.valor - (self.desconto or Decimal("0")) - self.valor_baixado


class Baixa(Base):
    __tablename__ = "baixa"

    id: Mapped[int] = mapped_column(primary_key=True)
    titulo_id: Mapped[int] = mapped_column(ForeignKey("titulo.id", ondelete="CASCADE"), index=True)
    transacao_id: Mapped[int | None] = mapped_column(ForeignKey("transacao.id", ondelete="SET NULL"))
    data: Mapped[date] = mapped_column(Date)
    valor: Mapped[Decimal] = mapped_column(Dinheiro)

    titulo: Mapped[Titulo] = relationship(back_populates="baixas")
    transacao: Mapped["Transacao | None"] = relationship(lazy="selectin", viewonly=True)

    @property
    def transacao_descricao(self) -> str | None:
        """Lançamento do banco que quitou (mostrado na conta para conferir/desfazer a baixa automática)."""
        t = self.transacao
        return " ".join(x for x in (t.descricao, t.complemento) if x)[:120] if t else None


class RegraCategorizacao(Base):
    __tablename__ = "regra_categorizacao"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    padrao: Mapped[str | None] = mapped_column(String(160))  # trecho da descrição (case-insensitive)
    # Regra por quem pagou/recebeu: mais confiável que texto (ex.: todo Pix para o CNPJ X é "Contabilidade")
    contraparte_id: Mapped[int | None] = mapped_column(ForeignKey("contraparte.id", ondelete="CASCADE"), index=True)
    categoria_id: Mapped[int] = mapped_column(ForeignKey("categoria.id", ondelete="CASCADE"))
    prioridade: Mapped[int] = mapped_column(default=100)  # menor = avaliada primeiro


class Recorrencia(Base):
    """Modelo de conta que se repete; gera títulos (contas a pagar/receber) até a data pedida."""

    __tablename__ = "recorrencia"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    codigo: Mapped[str | None] = mapped_column(String(20))
    ativa: Mapped[bool] = mapped_column(default=True)
    tipo: Mapped[TipoTitulo] = mapped_column(_enum(TipoTitulo))
    contraparte_id: Mapped[int | None] = mapped_column(ForeignKey("contraparte.id", ondelete="SET NULL"))
    descricao: Mapped[str] = mapped_column(String(255))  # aceita {COMP} (mês anterior) e {MES} (mês do vencimento)
    categoria_id: Mapped[int | None] = mapped_column(ForeignKey("categoria.id", ondelete="SET NULL"))
    centro_custo_id: Mapped[int | None] = mapped_column(ForeignKey("centro_custo.id", ondelete="SET NULL"))
    valor: Mapped[Decimal] = mapped_column(Dinheiro)
    frequencia: Mapped[Frequencia] = mapped_column(_enum(Frequencia))
    dia: Mapped[int | None] = mapped_column()  # dia do mês (mensal/anual/parcelada)
    dia_util: Mapped[int | None] = mapped_column()  # alternativa: n-ésimo dia útil do mês
    ajuste: Mapped[AjusteDiaUtil] = mapped_column(_enum(AjusteDiaUtil), default=AjusteDiaUtil.NENHUM)
    inicio: Mapped[date] = mapped_column(Date)
    fim: Mapped[date | None] = mapped_column(Date)
    parcelas: Mapped[int | None] = mapped_column()
    reajuste_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))
    mes_reajuste: Mapped[int | None] = mapped_column()
    natureza: Mapped[Natureza | None] = mapped_column(_enum(Natureza))

    contraparte: Mapped[Contraparte | None] = relationship()


class ExtratoComissao(Base):
    """Extrato de comissões de uma seguradora (aba RECEBER/Conferência da planilha)."""

    __tablename__ = "extrato_comissao"
    __table_args__ = (UniqueConstraint("entidade_id", "codigo", name="uq_extrato_comissao_codigo"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    codigo: Mapped[str] = mapped_column(String(80))  # ex.: BRADESCO-27548479
    seguradora: Mapped[str] = mapped_column(String(60), index=True)
    data: Mapped[date] = mapped_column(Date, index=True)
    documento: Mapped[str | None] = mapped_column(String(160))
    bruto: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    iss: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    liquido: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    debitos: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    arquivo: Mapped[str | None] = mapped_column(String(255))
    conteudo: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)  # arquivo original cifrado (para reler)
    importado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    recebido_valor: Mapped[Decimal | None] = mapped_column(Dinheiro)
    recebido_em: Mapped[date | None] = mapped_column(Date)
    transacao_id: Mapped[int | None] = mapped_column(ForeignKey("transacao.id", ondelete="SET NULL"))  # crédito no banco


class ExtratoCredito(Base):
    """Crédito a mais de um extrato pago em partes (ex.: Bradesco R$ 853,18 = R$ 810,82 + R$ 42,36 no mesmo dia).
    O 1º crédito fica em `ExtratoComissao.transacao_id`; os outros ficam aqui."""

    __tablename__ = "extrato_credito"
    __table_args__ = (UniqueConstraint("extrato_id", "transacao_id", name="uq_extrato_credito"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    extrato_id: Mapped[int] = mapped_column(ForeignKey("extrato_comissao.id", ondelete="CASCADE"), index=True)
    transacao_id: Mapped[int] = mapped_column(ForeignKey("transacao.id", ondelete="CASCADE"), index=True)


class Comissao(Base):
    """Uma linha de comissão (apólice/parcela) de um extrato de seguradora — aba BASE da planilha."""

    __tablename__ = "comissao"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    extrato_id: Mapped[int | None] = mapped_column(ForeignKey("extrato_comissao.id", ondelete="CASCADE"), index=True)
    data: Mapped[date] = mapped_column(Date, index=True)  # data do extrato
    apolice: Mapped[str | None] = mapped_column(String(80))
    seguradora: Mapped[str] = mapped_column(String(60), index=True)
    ramo: Mapped[str | None] = mapped_column(String(40), index=True)  # categoria (AUTO, RE...): regras de vínculo/meta
    ramo_detalhe: Mapped[str | None] = mapped_column(String(60), index=True)  # o que aparece: Residencial, Frota...
    ramo_codigo: Mapped[str | None] = mapped_column(String(20))  # código do ramo no extrato (Porto 114, HDI 531...)
    cliente: Mapped[str | None] = mapped_column(String(200))
    bruta: Mapped[Decimal] = mapped_column(Dinheiro)
    imposto: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    liquida: Mapped[Decimal] = mapped_column(Dinheiro)
    origem: Mapped[str | None] = mapped_column(String(40))
    produtor: Mapped[str | None] = mapped_column(String(60))
    parceiro: Mapped[str | None] = mapped_column(String(60))
    observacao: Mapped[str | None] = mapped_column(String(255))
    parcela: Mapped[int | None] = mapped_column()
    parcela_texto: Mapped[str | None] = mapped_column(String(60))  # ex.: "2/6", "1 e 2", "43 a 91"
    novo_negocio: Mapped[bool | None] = mapped_column()  # 1ª comissão de um seguro novo (não renovação)
    prevista: Mapped[Decimal | None] = mapped_column(Dinheiro)
    hash: Mapped[str] = mapped_column(String(64), index=True)  # deduplicação na reimportação


class PropostaFechamento(Base):
    """Linha da planilha FECHAMENTO DE PROPOSTAS (uma aba por mês)."""

    __tablename__ = "proposta_fechamento"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    ano: Mapped[int] = mapped_column()
    mes: Mapped[int] = mapped_column()  # mês da aba
    aba: Mapped[str] = mapped_column(String(20))
    linha: Mapped[int] = mapped_column()
    data_email: Mapped[date | None] = mapped_column(Date)
    vigencia_inicio: Mapped[date | None] = mapped_column(Date)
    vigencia_fim: Mapped[date | None] = mapped_column(Date)
    tipo: Mapped[str | None] = mapped_column(String(40))  # Seguro Novo / Renovação / Endosso
    seguradora: Mapped[str] = mapped_column(String(60), index=True)  # normalizada (AZUL→PORTO, ALIRO→YELUM...)
    ramo: Mapped[str | None] = mapped_column(String(60))
    descricao: Mapped[str | None] = mapped_column(String(120))
    cliente: Mapped[str] = mapped_column(String(200))
    produtor: Mapped[str | None] = mapped_column(String(60))
    origem: Mapped[str | None] = mapped_column(String(60))
    parceiro: Mapped[str | None] = mapped_column(String(60))
    premio: Mapped[Decimal | None] = mapped_column(Dinheiro)
    com_bruta: Mapped[Decimal | None] = mapped_column(Dinheiro)
    comissao_pct: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))  # 0,25 = 25%
    imposto: Mapped[Decimal | None] = mapped_column(Dinheiro)
    com_corretora: Mapped[Decimal | None] = mapped_column(Dinheiro)  # com. bruta - imposto
    emissao: Mapped[str | None] = mapped_column(String(30))  # EMITIDA / CANCELADA / ...
    recebido: Mapped[Decimal | None] = mapped_column(Dinheiro)  # colunas preenchidas à mão na planilha
    pago: Mapped[str | None] = mapped_column(String(30))
    primeiro_pagto: Mapped[date | None] = mapped_column(Date)


class ArquivoMonitorado(Base):
    """Arquivo achado na pasta monitorada (robôs / Claude in Chrome salvam os extratos lá)."""

    __tablename__ = "arquivo_monitorado"
    __table_args__ = (UniqueConstraint("entidade_id", "hash", name="uq_arquivo_monitorado_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    nome: Mapped[str] = mapped_column(String(255))
    hash: Mapped[str] = mapped_column(String(64))
    situacao: Mapped[str] = mapped_column(String(20))  # importado / ja_importado / ignorado / erro
    mensagem: Mapped[str | None] = mapped_column(Text)
    extratos: Mapped[str | None] = mapped_column(String(255))  # códigos gravados
    processado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GrupoAcesso(Base):
    """Política de acesso de leitores: quais áreas e quais empresas podem ver (nunca editam)."""

    __tablename__ = "grupo_acesso"

    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(80), unique=True)
    descricao: Mapped[str | None] = mapped_column(String(255))
    areas: Mapped[list] = mapped_column(JSON, default=list)
    todas_entidades: Mapped[bool] = mapped_column(default=False)
    entidades: Mapped[list] = mapped_column(JSON, default=list)  # ids, quando não for todas


class EventoAuditoria(Base):
    """Quem fez o quê e quando (LGPD: rastreabilidade do tratamento). Sem conteúdo dos dados."""

    __tablename__ = "evento_auditoria"

    id: Mapped[int] = mapped_column(primary_key=True)
    quando: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuario.id", ondelete="SET NULL"), index=True)
    acao: Mapped[str] = mapped_column(String(20))  # login / login_falhou / leitura / criacao / alteracao / exclusao / exportacao / anonimizacao
    metodo: Mapped[str | None] = mapped_column(String(8))
    caminho: Mapped[str] = mapped_column(String(255))
    entidade_id: Mapped[int | None] = mapped_column()
    status: Mapped[int | None] = mapped_column()
    ip: Mapped[str | None] = mapped_column(String(45))
    detalhe: Mapped[str | None] = mapped_column(String(255))


class Pendencia(Base):
    """Situação que o sistema não sabe resolver sozinho: pergunta ao usuário e aprende com a resposta."""

    __tablename__ = "pendencia"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(30), index=True)
    chave: Mapped[str] = mapped_column(String(255))  # agrupa casos iguais (mesma contraparte, mesmo cliente...)
    titulo: Mapped[str] = mapped_column(String(255))
    descricao: Mapped[str | None] = mapped_column(Text)
    contexto: Mapped[dict] = mapped_column(JSON, default=dict)
    opcoes: Mapped[list] = mapped_column(JSON, default=list)
    sugestao: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(12), default="aberta", index=True)  # aberta / resolvida / descartada
    resposta: Mapped[dict | None] = mapped_column(JSON)
    regra_id: Mapped[int | None] = mapped_column(ForeignKey("regra_aprendida.id", ondelete="SET NULL"))
    ocorrencias: Mapped[int] = mapped_column(default=1)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolvida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolvida_por: Mapped[int | None] = mapped_column(ForeignKey("usuario.id", ondelete="SET NULL"))


class RegraAprendida(Base):
    """Decisão que vira regra: a próxima situação igual é resolvida sem perguntar."""

    __tablename__ = "regra_aprendida"
    __table_args__ = (UniqueConstraint("entidade_id", "tipo", "chave", name="uq_regra_aprendida"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(30), index=True)
    chave: Mapped[str] = mapped_column(String(255))
    descricao: Mapped[str] = mapped_column(String(255))  # em português, para a tela "O que o sistema aprendeu"
    acao: Mapped[dict] = mapped_column(JSON, default=dict)
    ativa: Mapped[bool] = mapped_column(default=True)
    vezes_aplicada: Mapped[int] = mapped_column(default=0)
    ultima_aplicacao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    criada_por: Mapped[int | None] = mapped_column(ForeignKey("usuario.id", ondelete="SET NULL"))


class ConexaoBancaria(Base):
    """Fonte automática de extrato bancário (hoje: OFX na pasta monitorada; futuro: Open Finance, API do banco)."""

    __tablename__ = "conexao_bancaria"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    conta_id: Mapped[int | None] = mapped_column(ForeignKey("conta_financeira.id", ondelete="SET NULL"))
    provedor: Mapped[str] = mapped_column(String(30))  # ofx_pasta / pluggy / belvo / sicoob_api
    status: Mapped[str] = mapped_column(String(20), default="ativa")  # ativa / expirada / erro / pausada
    consentimento_expira_em: Mapped[date | None] = mapped_column(Date)
    cursor: Mapped[str | None] = mapped_column(String(255))  # até onde já leu (data, id do provedor)
    ultima_sincronizacao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    erro: Mapped[str | None] = mapped_column(Text)


class AnaliseMensal(Base):
    """Análise do fechamento escrita pelo Claude (pela assinatura, via conector MCP) — entra no PDF do mês."""

    __tablename__ = "analise_mensal"
    __table_args__ = (UniqueConstraint("entidade_id", "ano", "mes", name="uq_analise_mensal"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    ano: Mapped[int] = mapped_column()
    mes: Mapped[int] = mapped_column()
    texto: Mapped[str] = mapped_column(Text)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class RegistroEnvio(Base):
    """Evita mandar o mesmo e-mail duas vezes (alerta do dia, fechamento do mês)."""

    __tablename__ = "registro_envio"
    __table_args__ = (UniqueConstraint("tipo", "referencia", name="uq_registro_envio"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(30))
    referencia: Mapped[str] = mapped_column(String(60))
    enviado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    detalhe: Mapped[str | None] = mapped_column(String(255))


class PlanoComissao(Base):
    """Regras de comissão de uma produtora (níveis, %, indicações, saúde pela planilha dela)."""

    __tablename__ = "plano_comissao"
    __table_args__ = (UniqueConstraint("entidade_id", "produtor", name="uq_plano_comissao"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    produtor: Mapped[str] = mapped_column(String(60))  # como aparece na BASE (ex.: GIOVANNA)
    nome: Mapped[str] = mapped_column(String(120))  # nome completo
    ativo: Mapped[bool] = mapped_column(default=True)
    niveis: Mapped[list] = mapped_column(JSON, default=list)  # [{nome, pct, pct_saude}] SEM META..DIAMANTE
    regras: Mapped[dict] = mapped_column(JSON, default=dict)  # imposto_indicacao, pct_indicacao, desconto_cartao, saude_*
    aliases_indicacao: Mapped[list] = mapped_column(JSON, default=list)  # nomes no PARCEIRO = indicação pessoal
    excluir_ramos: Mapped[list] = mapped_column(JSON, default=list)  # ramos fora da base patrimonial
    usa_planilha_saude: Mapped[bool] = mapped_column(default=False)
    planilha_saude_id: Mapped[str | None] = mapped_column(String(120))
    meses_para_pagar: Mapped[int] = mapped_column(default=1)  # competência M paga no mês M+n, 1 dia antes dos impostos
    contraparte_id: Mapped[int | None] = mapped_column(ForeignKey("contraparte.id", ondelete="SET NULL"))
    categoria_id: Mapped[int | None] = mapped_column(ForeignKey("categoria.id", ondelete="SET NULL"))
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuario.id", ondelete="SET NULL"))  # "Minha comissão"


class MetaComissao(Base):
    __tablename__ = "meta_comissao"
    __table_args__ = (UniqueConstraint("plano_id", "ano", "mes", "tipo", name="uq_meta_comissao"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    plano_id: Mapped[int] = mapped_column(ForeignKey("plano_comissao.id", ondelete="CASCADE"), index=True)
    ano: Mapped[int] = mapped_column()
    mes: Mapped[int] = mapped_column()
    tipo: Mapped[str] = mapped_column(String(12))  # patrimonial / saude
    faixas: Mapped[list] = mapped_column(JSON, default=list)  # PL de SEM META, BRONZE, PRATA, OURO, DIAMANTE


class AjustePL(Base):
    """Ajuste manual do PL do mês e clientes tirados da meta."""

    __tablename__ = "ajuste_pl"
    __table_args__ = (UniqueConstraint("plano_id", "ano", "mes", name="uq_ajuste_pl"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    plano_id: Mapped[int] = mapped_column(ForeignKey("plano_comissao.id", ondelete="CASCADE"), index=True)
    ano: Mapped[int] = mapped_column()
    mes: Mapped[int] = mapped_column()
    valor: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    excluidos: Mapped[list] = mapped_column(JSON, default=list)  # chaves "SEGURADORA|cliente"


class LinhaSaude(Base):
    """Linha da planilha de saúde da produtora (ex.: "Relatório de Comissão - Saúde" da Fabiana)."""

    __tablename__ = "linha_saude"

    id: Mapped[int] = mapped_column(primary_key=True)
    plano_id: Mapped[int] = mapped_column(ForeignKey("plano_comissao.id", ondelete="CASCADE"), index=True)
    ano: Mapped[int] = mapped_column()
    mes: Mapped[int] = mapped_column()
    cliente: Mapped[str] = mapped_column(String(200))
    operadora: Mapped[str | None] = mapped_column(String(80))
    plano: Mapped[str | None] = mapped_column(String(40))  # PME / PF / ADESAO
    fatura: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    comissao: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    adesao: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    parcela: Mapped[int | None] = mapped_column()
    indicacao: Mapped[str | None] = mapped_column(String(80))


class ApuracaoComissao(Base):
    """Resultado do mês e a conta a pagar gerada (para não duplicar e levar saldo negativo adiante)."""

    __tablename__ = "apuracao_comissao"
    __table_args__ = (UniqueConstraint("plano_id", "ano", "mes", name="uq_apuracao_comissao"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    plano_id: Mapped[int] = mapped_column(ForeignKey("plano_comissao.id", ondelete="CASCADE"), index=True)
    ano: Mapped[int] = mapped_column()
    mes: Mapped[int] = mapped_column()
    total: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    titulo_id: Mapped[int | None] = mapped_column(ForeignKey("titulo.id", ondelete="SET NULL"))
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ConsultaEmail(Base):
    """Resultado da busca no e-mail por um cliente (só o que foi extraído: ramo, parceiro, assunto e data; nunca o texto)."""

    __tablename__ = "consulta_email"
    __table_args__ = (UniqueConstraint("entidade_id", "chave", name="uq_consulta_email"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    chave: Mapped[str] = mapped_column(String(255))  # SEGURADORA|NOME
    resultado: Mapped[list] = mapped_column(JSON, default=list)
    consultado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Parceiro(Base):
    """Parceiro que indica clientes e recebe parte da comissão (planilha PARCEIROS)."""

    __tablename__ = "parceiro"
    __table_args__ = (UniqueConstraint("entidade_id", "nome", name="uq_parceiro_nome"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    nome: Mapped[str] = mapped_column(String(80))
    apelidos: Mapped[list] = mapped_column(JSON, default=list)  # como aparece no PARCEIRO da base (WILLIAN, TRUST SCC...)
    pct: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=Decimal("0.7"))  # 0,70 = 70% da comissão bruta
    encargos: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=Decimal("0"))  # só regra diferenciada (TRUST 0,15)
    trust_ajustado: Mapped[bool] = mapped_column(default=False)  # correção da TRUST já aplicada (não refaz se mudarem)
    repassa: Mapped[bool] = mapped_column(default=True)  # False: só acompanha (ex.: cocorretagem, a seguradora paga)
    regras: Mapped[list] = mapped_column(JSON, default=list)  # [{apelido, pct, encargos, repassa}] regra por tipo
    ativo: Mapped[bool] = mapped_column(default=True)
    pix: Mapped[str | None] = mapped_column(String(120))
    observacao: Mapped[str | None] = mapped_column(String(255))
    contraparte_id: Mapped[int | None] = mapped_column(ForeignKey("contraparte.id", ondelete="SET NULL"))


class RepasseParceiro(Base):
    """O que cabe ao parceiro por uma comissão recebida (ou lançamento avulso: consórcio, acerto)."""

    __tablename__ = "repasse_parceiro"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    parceiro_id: Mapped[int] = mapped_column(ForeignKey("parceiro.id", ondelete="CASCADE"), index=True)
    comissao_id: Mapped[int | None] = mapped_column(ForeignKey("comissao.id", ondelete="SET NULL"), index=True)
    comissao_hash: Mapped[str | None] = mapped_column(String(64), index=True)  # religa depois de reimportar o extrato
    data: Mapped[date] = mapped_column(Date, index=True)  # data do extrato (competência)
    seguradora: Mapped[str | None] = mapped_column(String(60))
    ramo: Mapped[str | None] = mapped_column(String(60))
    cliente: Mapped[str | None] = mapped_column(String(200))
    parcela: Mapped[str | None] = mapped_column(String(60))
    tipo: Mapped[str] = mapped_column(String(20), default="comissao")  # comissao / consorcio / avulso
    bruta: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    pct: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    encargos: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    valor: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))  # o que cabe ao parceiro
    manual: Mapped[bool] = mapped_column(default=False)  # valor digitado: a regra não recalcula
    situacao: Mapped[str] = mapped_column(String(12), default="pendente")  # pendente / quitado / sem_repasse
    pago_em: Mapped[date | None] = mapped_column(Date)
    observacao: Mapped[str | None] = mapped_column(String(255))
    origem: Mapped[str] = mapped_column(String(12), default="sistema")  # sistema / planilha / manual
    chave_planilha: Mapped[str | None] = mapped_column(String(120), index=True)  # não importa a mesma linha 2x
    titulo_id: Mapped[int | None] = mapped_column(ForeignKey("titulo.id", ondelete="SET NULL"), index=True)  # conta paga
    pago_auto: Mapped[bool] = mapped_column(default=False)  # quitado pela conta a pagar (desfaz se a conta reabrir)
    acordo_id: Mapped[int | None] = mapped_column(ForeignKey("acordo_parceiro.id", ondelete="SET NULL"), index=True)
    seq: Mapped[int | None] = mapped_column()  # acordo: 0 = indicação; N = parcela/mês N


class AcordoParceiro(Base):
    """Valor fixo combinado com o parceiro: por indicação (R$ 250 por cota de consórcio) ou mensal, ligado ao
    grupo/cota do consórcio para saber de que contrato se trata."""

    __tablename__ = "acordo_parceiro"

    id: Mapped[int] = mapped_column(primary_key=True)
    entidade_id: Mapped[int] = mapped_column(ForeignKey("entidade.id", ondelete="CASCADE"), index=True)
    parceiro_id: Mapped[int] = mapped_column(ForeignKey("parceiro.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(12), default="indicacao")  # indicacao / mensal
    grupo: Mapped[str | None] = mapped_column(String(20))
    cota: Mapped[str | None] = mapped_column(String(20))
    cliente: Mapped[str | None] = mapped_column(String(200))
    valor: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    inicio: Mapped[date] = mapped_column(Date)  # contratação (indicação) / 1º mês (mensal)
    meses: Mapped[int | None] = mapped_column()  # mensal: quantos meses/parcelas (vazio = sem fim)
    # indicação: imediato / mes_seguinte / apos_parcela; mensal: calendario (todo mês) / por_parcela (a cada parcela recebida)
    condicao: Mapped[str] = mapped_column(String(16), default="apos_parcela")
    parcela_n: Mapped[int] = mapped_column(default=2)
    pagos: Mapped[list] = mapped_column(JSON, default=list)  # parcelas pagas antes do sistema (PG da planilha): não geram lançamento
    origem: Mapped[str] = mapped_column(String(12), default="manual")  # manual / planilha
    observacao: Mapped[str | None] = mapped_column(String(255))
    ativo: Mapped[bool] = mapped_column(default=True)


@event.listens_for(Comissao, "before_insert")
@event.listens_for(Comissao, "before_update")
def _vinculo_valido(_mapper, _conn, c: "Comissao") -> None:
    """Toda gravação de comissão segue as regras de origem/produtor/parceiro."""
    from app.services.comissoes import normalizar_vinculo

    c.origem, c.produtor, c.parceiro = normalizar_vinculo(c.origem, c.produtor, c.parceiro)
