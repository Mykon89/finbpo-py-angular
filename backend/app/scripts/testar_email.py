"""Testa a busca no e-mail das propostas (só leitura). Não mostra o texto de nenhum e-mail.

    docker compose exec backend python -m app.scripts.testar_email
    docker compose exec backend python -m app.scripts.testar_email "NOME DO CLIENTE"
"""

import imaplib
import sys

from app.config import settings
from app.services import email_busca


def main(nome: str | None) -> int:
    if not email_busca.configurado():
        print("Busca no e-mail NÃO configurada: falta EMAIL_BUSCA_USUARIO ou EMAIL_BUSCA_SENHA no .env")
        return 1
    print(f"Conta: {settings.email_busca_usuario} · últimos {settings.email_busca_meses} meses")
    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=30) as imap:
            imap.login(settings.email_busca_usuario, settings.email_busca_senha)
            pasta = email_busca._pasta_todos(imap)
            imap.select(pasta, readonly=True)
            print(f"Conexão OK (pasta {pasta}, só leitura)")
    except imaplib.IMAP4.error as e:
        print(f"Login recusado pelo Gmail: {e}. Confira a senha de app (16 letras, sem espaços) e a verificação em 2 etapas.")
        return 1
    except OSError as e:
        print(f"Não consegui conectar ao Gmail: {e}")
        return 1
    prod = [p for p in settings.email_produtores.split(",") if p.strip()]
    print(f"Remetentes → produtora: {len(prod)} configurado(s)" if prod else "Aviso: EMAIL_PRODUTORES vazio (vínculo só sugerido)")
    if nome:
        achados = email_busca._buscar_imap(" ".join(nome.upper().split()))
        print(f"\n{len(achados)} e-mail(s) com '{nome}':")
        for a in achados[:10]:
            print(f"  {a['data'] or '-'} · ramo: {a['ramo'] or '-'} · parceiro: {a['parceiro'] or ('a própria produtora' if a['indicacao_propria'] else '-')}"
                  f" · produtora: {a['produtor'] or '-'} · {'proposta/apólice' if a['proposta'] else 'outro'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(" ".join(sys.argv[1:]) or None))
