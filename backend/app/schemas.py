from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import (
    AjusteDiaUtil,
    Frequencia,
    GrupoDRE,
    Natureza,
    OrigemTransacao,
    Segmento,
    StatusTitulo,
    TipoConta,
    TipoEntidade,
    TipoTitulo,
)


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- auth
class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UsuarioCriar(BaseModel):
    nome: str
    email: EmailStr
    senha: str = Field(min_length=8)


class UsuarioLer(ORM):
    id: int
    nome: str
    email: str
    papel: str = "admin"
    areas: list[str] = []
    somente_leitura: bool = False
    grupo: str | None = None


# --- entidade
class CNAELer(BaseModel):
    codigo: str
    descricao: str


class EntidadeCampos(BaseModel):
    """Campos opcionais comuns a criação e edição."""

    documento: str | None = None
    email: EmailStr | None = None
    telefone: str | None = None
    razao_social: str | None = None
    nome_fantasia: str | None = None
    situacao_cadastral: str | None = None
    data_abertura: date | None = None
    natureza_juridica: str | None = None
    porte: str | None = None
    cnae_principal: str | None = None
    cnae_descricao: str | None = None
    cnaes_secundarios: list[CNAELer] | None = None
    optante_simples: bool | None = None
    mei: bool | None = None
    cep: str | None = None
    logradouro: str | None = None
    numero: str | None = None
    complemento: str | None = None
    bairro: str | None = None
    municipio: str | None = None
    uf: str | None = Field(None, max_length=2)


class EntidadeCriar(EntidadeCampos):
    tipo: TipoEntidade
    segmento: Segmento
    nome: str = Field(min_length=1)
    criar_plano_contas: bool = True


class EntidadeAtualizar(EntidadeCampos):
    nome: str | None = Field(None, min_length=1)
    ativo: bool | None = None


class EntidadeLer(ORM, EntidadeCampos):
    id: int
    tipo: TipoEntidade
    segmento: Segmento
    nome: str
    ativo: bool
    email: str | None = None  # sem validação na leitura
    dados_atualizados_em: datetime | None = None


# --- cadastros
class CategoriaCriar(BaseModel):
    nome: str = Field(min_length=2, max_length=120)
    grupo_dre: GrupoDRE


class CategoriaAtualizar(BaseModel):
    nome: str | None = Field(None, min_length=2, max_length=120)
    grupo_dre: GrupoDRE | None = None
    ativo: bool | None = None


class CategoriaLer(ORM):
    id: int
    entidade_id: int
    nome: str
    grupo_dre: GrupoDRE
    ativo: bool = True
    qtd_lancamentos: int = 0
    qtd_titulos: int = 0


class ContraparteCriar(BaseModel):
    nome: str
    documento: str | None = None


class ContraparteLer(ORM):
    id: int
    entidade_id: int
    nome: str
    documento: str | None


class CentroCustoCriar(BaseModel):
    nome: str


class CentroCustoLer(ORM):
    id: int
    entidade_id: int
    nome: str


class ContaCriar(BaseModel):
    tipo: TipoConta
    nome: str
    banco_codigo: str | None = None
    agencia: str | None = None
    numero: str | None = None
    saldo_inicial: Decimal = Decimal("0")


class ContaLer(ORM):
    id: int
    entidade_id: int
    tipo: TipoConta
    nome: str
    banco_codigo: str | None
    agencia: str | None
    numero: str | None
    saldo_inicial: Decimal
    ativo: bool


class ContaSaldo(ContaLer):
    saldo_atual: Decimal


class RegraCriar(BaseModel):
    padrao: str | None = Field(None, min_length=2)
    contraparte_id: int | None = None
    categoria_id: int
    prioridade: int = 100


class RegraLer(ORM):
    id: int
    entidade_id: int
    padrao: str | None
    contraparte_id: int | None = None
    categoria_id: int
    prioridade: int


# --- títulos
class TituloCriar(BaseModel):
    tipo: TipoTitulo
    descricao: str
    valor: Decimal = Field(gt=0, description="Valor de cada parcela")
    vencimento: date = Field(description="Vencimento da 1ª parcela")
    competencia: date | None = None
    contraparte_id: int | None = None
    categoria_id: int | None = None
    centro_custo_id: int | None = None
    parcelas: int = Field(1, ge=1, le=360)
    observacao: str | None = None


class TituloAtualizar(BaseModel):
    descricao: str | None = None
    valor: Decimal | None = Field(None, gt=0)
    vencimento: date | None = None
    competencia: date | None = None
    contraparte_id: int | None = None
    categoria_id: int | None = None
    centro_custo_id: int | None = None
    observacao: str | None = None
    # vencimento/valor mudado: "esta" (só ela), "proximas" (ela e as seguintes) ou "todas" (todas em aberto) da mesma
    # conta (recorrência, parcelas ou mesma descrição). aplicar_proximas=True é o mesmo que "proximas" (tela antiga)
    escopo: Literal["esta", "proximas", "todas"] | None = None
    aplicar_proximas: bool = False


class BaixaLer(ORM):
    id: int
    transacao_id: int | None
    data: date
    valor: Decimal
    transacao_descricao: str | None = None


class TituloLer(ORM):
    id: int
    entidade_id: int
    tipo: TipoTitulo
    descricao: str
    contraparte_id: int | None
    categoria_id: int | None
    centro_custo_id: int | None
    competencia: date
    vencimento: date
    valor: Decimal
    saldo: Decimal
    status: StatusTitulo
    parcela: int
    total_parcelas: int
    observacao: str | None
    desconto: Decimal = Decimal("0")
    natureza: Natureza | None = None
    recorrencia_id: int | None = None
    anexo_nome: str | None = None
    linha_digitavel: str | None = None
    baixas: list[BaixaLer] = []


class BaixaManual(BaseModel):
    data: date
    valor: Decimal | None = Field(None, gt=0, description="Padrão: saldo do título")


# --- transações / importação
class TransacaoLer(ORM):
    id: int
    conta_id: int
    data: date
    valor: Decimal
    descricao: str
    fitid: str | None
    origem: OrigemTransacao
    categoria_id: int | None
    conciliada: bool
    contraparte_id: int | None = None
    contraparte_nome: str | None = None
    contraparte_documento: str | None = None
    complemento: str | None = None
    categoria_origem: str | None = None
    # com o que este lançamento do banco está ligado: conta a pagar/receber (baixa) ou extrato de comissão
    vinculos: list[dict] = []


class TransacaoAtualizar(BaseModel):
    categoria_id: int | None = None
    criar_regra: bool = Field(False, description="Cria regra de categorização com a descrição")


class SugestaoLer(BaseModel):
    transacao_id: int
    categoria_id: int
    categoria: str
    confianca: float
    motivo: str


class ItemCategorizacao(BaseModel):
    transacao_id: int
    categoria_id: int
    criar_regra: bool = False


class Categorizacao(BaseModel):
    itens: list[ItemCategorizacao] = Field(min_length=1, max_length=1000)
    origem: str = Field("sugestao", pattern="^(manual|sugestao|ia)$")


class ComplementoResultado(BaseModel):
    arquivos: list[str] = []
    linhas_lidas: int = 0
    enriquecidas: int = 0
    sem_correspondencia: int = 0
    contrapartes_criadas: int = 0
    erros: list[str] = []


class ImportacaoResultado(BaseModel):
    importacao_id: int
    conta_id: int
    conta_nome: str
    conta_criada: bool = False
    total_lidas: int
    total_novas: int
    duplicadas: int
    categorizadas: int
    conciliadas: int
    saldo_extrato: Decimal | None
    com_documento_no_ofx: int = 0
    complemento: ComplementoResultado | None = None


class AnaliseOFX(BaseModel):
    banco_codigo: str | None
    banco_nome: str | None
    agencia: str | None
    numero: str | None
    tipo: TipoConta
    inicio: date | None
    fim: date | None
    total_transacoes: int
    saldo_extrato: Decimal | None
    data_saldo: date | None
    conta_existente: "ContaLer | None"
    outra_entidade: str | None = Field(None, description="Entidade que já tem esta conta cadastrada")
    sugestao_nome: str
    sugestao_saldo_inicial: Decimal


class ConciliacaoResultado(BaseModel):
    conciliadas: int
    ambiguas: int
    sem_candidato: int


class VinculoManual(BaseModel):
    transacao_id: int
    titulo_id: int


# --- relatórios
class LinhaDetalhe(BaseModel):
    categoria: str
    valor: Decimal


class LinhaDRE(BaseModel):
    grupo: str | None
    rotulo: str
    valor: Decimal
    detalhe: list[LinhaDetalhe]


class DRE(BaseModel):
    entidade_id: int
    competencia: date
    linhas: list[LinhaDRE]
    resultado_liquido: Decimal
    margem_liquida_pct: float | None
    nao_operacional: Decimal
    sem_categoria: Decimal


class AgingFaixa(BaseModel):
    faixa: str
    quantidade: int
    valor: Decimal


class Aging(BaseModel):
    tipo: TipoTitulo
    data_base: date
    faixas: list[AgingFaixa]


# --- recorrências
class RecorrenciaCriar(BaseModel):
    tipo: TipoTitulo = TipoTitulo.PAGAR
    descricao: str = Field(min_length=1, description="Aceita {COMP} (mês anterior, MM/AAAA) e {MES} (mês do vencimento)")
    valor: Decimal = Field(gt=0)
    frequencia: Frequencia = Frequencia.MENSAL
    inicio: date
    fim: date | None = None
    dia: int | None = Field(None, ge=1, le=31)
    dia_util: int | None = Field(None, ge=1, le=23)
    ajuste: AjusteDiaUtil = AjusteDiaUtil.NENHUM
    parcelas: int | None = Field(None, ge=1, le=360)
    reajuste_pct: Decimal | None = None
    mes_reajuste: int | None = Field(None, ge=1, le=12)
    contraparte_id: int | None = None
    categoria_id: int | None = None
    centro_custo_id: int | None = None
    natureza: Natureza | None = None
    ativa: bool = True
    contraparte_nome: str | None = Field(None, description="Cria/acha o fornecedor pelo nome, se não vier contraparte_id")


class RecorrenciaAtualizar(BaseModel):
    descricao: str | None = None
    valor: Decimal | None = Field(None, gt=0)
    frequencia: Frequencia | None = None
    inicio: date | None = None
    fim: date | None = None
    dia: int | None = Field(None, ge=1, le=31)
    dia_util: int | None = Field(None, ge=1, le=23)
    ajuste: AjusteDiaUtil | None = None
    parcelas: int | None = None
    reajuste_pct: Decimal | None = None
    mes_reajuste: int | None = None
    contraparte_id: int | None = None
    categoria_id: int | None = None
    centro_custo_id: int | None = None
    natureza: Natureza | None = None
    ativa: bool | None = None
    contraparte_nome: str | None = None


class RecorrenciaLer(ORM, RecorrenciaCriar):
    id: int
    codigo: str | None
    proximo_vencimento: date | None = None


# --- corretagem (comissões de seguradoras)
class ImportacaoPlanilha(BaseModel):
    abas: list[str]
    contas_pagar: int
    contas_pagas: int
    recorrencias: int
    regras: int
    extratos: int
    comissoes: int
    categorias_criadas: list[str]
    fornecedores_criados: int
    ignoradas: int
    ja_no_sistema: int = 0


class ComissaoLer(ORM):
    id: int
    extrato_id: int | None
    data: date
    apolice: str | None
    seguradora: str
    ramo: str | None
    ramo_detalhe: str | None = None
    cliente: str | None
    bruta: Decimal
    imposto: Decimal
    liquida: Decimal
    origem: str | None
    produtor: str | None
    parceiro: str | None
    observacao: str | None
    parcela: int | None
    parcela_texto: str | None = None
    novo_negocio: bool | None = None
    recebida: bool | None = None  # o extrato desta comissão já caiu no banco? (None = sem extrato)
    extrato_codigo: str | None = None


class ComissaoAtualizar(BaseModel):
    origem: str | None = None
    produtor: str | None = None
    parceiro: str | None = None
    observacao: str | None = None
    ramo: str | None = None


class ExtratoComissaoLer(ORM):
    id: int
    codigo: str
    seguradora: str
    data: date
    documento: str | None
    bruto: Decimal
    iss: Decimal
    liquido: Decimal
    debitos: Decimal
    recebido_valor: Decimal | None
    recebido_em: date | None
    arquivo: str | None = None
    linhas: int = 0
    situacao: str = "A RECEBER"


class LinhaComparativo(BaseModel):
    chave: str
    anterior: Decimal
    atual: Decimal
    variacao: Decimal
    variacao_pct: float | None
    qtd: int


class Comparativo(BaseModel):
    mes: str
    anterior: str
    por_ramo: list[LinhaComparativo]
    por_seguradora: list[LinhaComparativo]
    total_anterior: Decimal
    total_atual: Decimal
    imposto_atual: Decimal
    liquido_atual: Decimal
    novos_qtd: int
    novos_valor: Decimal
    sem_vinculo: int


class PainelPagar(BaseModel):
    vence_hoje: Decimal
    atrasado: Decimal
    proximos_dias: Decimal
    aberto_ate_fim_mes: Decimal
    pago_no_mes: Decimal
    dias: int
    titulos: list[TituloLer]


class ExtratoImportado(BaseModel):
    arquivo: str
    codigo: str | None = None
    seguradora: str | None = None
    data: str | None = None
    bruto: Decimal = Decimal("0")
    iss: Decimal = Decimal("0")
    liquido: Decimal = Decimal("0")
    linhas: int = 0
    gravadas: int = 0
    ja_importado: bool = False
    sem_vinculo: list[str] = []
    divergencias: list[str] = []
    avisos: list[str] = []
    erro: str | None = None
    descricao: str = ""
    resumo: str = ""


class FechamentoConfig(BaseModel):
    planilha: str | None = Field(None, description="Link ou ID da planilha FECHAMENTO DE PROPOSTAS no Google Sheets")


class FechamentoStatus(BaseModel):
    planilha_id: str | None
    sincronizado_em: datetime | None
    propostas: int
    conta_servico: bool
    abas: list[str] = []
    avisos: list[str] = []
    novos_negocios: int | None = None
    resumo: str | None = None
    erro: str | None = None
    intervalo_minutos: int = 5


class ItemPrevisaoLer(BaseModel):
    tipo: str
    mes: str
    seguradora: str
    cliente: str
    apolice: str | None
    ramo: str | None
    valor: Decimal
    detalhe: str


class MesPrevisao(BaseModel):
    mes: str
    total: Decimal
    parcelas: Decimal
    recorrentes: Decimal
    propostas: Decimal
    por_seguradora: dict[str, Decimal]


class PrevisaoLer(BaseModel):
    meses: list[MesPrevisao]
    itens: list[ItemPrevisaoLer]
    atrasados: list[ItemPrevisaoLer]


class ArquivoMonitoradoLer(ORM):
    id: int
    nome: str
    situacao: str
    mensagem: str | None
    extratos: str | None
    processado_em: datetime


class PastaStatus(BaseModel):
    configurada: bool
    intervalo_segundos: int
    entidade_padrao: int | None
    arquivos: list[ArquivoMonitoradoLer]
