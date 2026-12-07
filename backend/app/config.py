import re

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)  # variável vazia = valor padrão

    database_url: str = "postgresql+psycopg://finbpo:finbpo@localhost:5432/finbpo"
    secret_key: str = "dev-inseguro-troque-em-producao-0123456789"
    access_token_minutes: int = 480
    cors_origins: list[str] = ["http://localhost:4200"]
    # Tolerância (dias) entre vencimento e data do extrato na conciliação automática
    conciliacao_tolerancia_dias: int = 5
    # Token do conector MCP (Claude Desktop / Claude Code). Vazio = conector desligado.
    mcp_token: str = ""
    dados_chave: str = ""  # chave dos CPFs cifrados (base64, 64 bytes); vazio = derivada do SECRET_KEY
    mcp_mascarar_pf: bool = True  # o conector do Claude recebe CPF e nome de pessoa física mascarados
    retencao_arquivos_dias: int = 90  # arquivos já importados da pasta monitorada são apagados depois disso
    auditoria_dias: int = 1825  # eventos de auditoria guardados por 5 anos
    # Conta de serviço do Google (JSON) com acesso de leitura à planilha FECHAMENTO; vazio = link público
    google_service_account_file: str = ""
    # Pasta monitorada: extratos salvos nela são importados sozinhos (subpasta com o id ou CNPJ escolhe a entidade)
    extratos_pasta: str = ""
    extratos_entidade_id: int | None = None  # entidade dos arquivos soltos na raiz da pasta
    extratos_intervalo_segundos: int = 60
    fechamento_intervalo_minutos: int = 5  # de quanto em quanto tempo olha se a planilha FECHAMENTO mudou
    tarefas_automaticas: bool = True  # pasta monitorada + tarefas diárias (retenção, auditoria, bancos)
    # E-mail (alertas diários e fechamento do mês). Gmail: smtp.gmail.com, porta 587, "senha de app".
    smtp_host: str = ""
    smtp_porta: int = 587
    smtp_usuario: str = ""
    smtp_senha: str = ""
    # busca nas propostas por e-mail (IMAP do Gmail, só leitura, com senha de app)
    email_busca_usuario: str = ""
    email_busca_senha: str = ""
    email_busca_meses: int = 18
    # quem mandou a proposta = produtora (ex.: "vendas@corretora.com.br:FABIANA,auto@corretora.com.br:GIOVANNA")
    email_produtores: str = ""
    email_parceiros: str = ""  # endereço:PARCEIRO — e-mails mandados pelo próprio parceiro (sem produtor)
    email_origem_padrao: str = "KETTE"  # origem quando o e-mail não cita parceiro e o cliente não está no FECHAMENTO
    smtp_remetente: str = ""
    alertas_destinatarios: str = ""  # e-mails separados por vírgula
    alertas_hora: int = 7  # a partir desta hora (horário do servidor) sai o e-mail do dia
    alertas_sempre: bool = False  # True: manda mesmo quando está tudo em dia
    fechamento_dia: int = 5  # dia do mês em que o fechamento do mês anterior é enviado
    frontend_dir: str = ""
    db_pre_ping: bool = True  # online com banco distante: false (uma ida ao banco a menos por requisição)  # versão online: a própria API entrega as telas (Angular compilado) nesta pasta

    @field_validator("database_url")
    @classmethod
    def _driver(cls, v: str) -> str:
        """Neon/Render dão "postgres://..." ou "postgresql://...": o SQLAlchemy precisa do driver psycopg."""
        return re.sub(r"^postgres(?:ql)?://", "postgresql+psycopg://", v)

    aliquota_imposto_comissao: float = 0.087  # alíquota usada na coluna IMP (planilha: =C.BRUTA*0,087)


settings = Settings()
