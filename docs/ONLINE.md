# Colocar o FinBPO online (grátis): Render + Neon

- **Neon**: guarda o banco de dados (Postgres gratuito, 0,5 GB, região São Paulo).
- **Render**: roda o sistema (API e telas num só serviço). No plano gratuito, ele "dorme" depois de 15 min
  sem uso, e a primeira abertura seguinte demora cerca de 50 s. **Abra o link uns minutos antes da apresentação.**
- E-mails do dia, bancos, pasta monitorada e planilha FECHAMENTO continuam **só no seu PC**
  (`TAREFAS_AUTOMATICAS=false` online), para nada sair em dobro.

## 1. Banco no Neon
1. Crie a conta em neon.tech (entrar com o Google).
2. Crie um projeto: nome `finbpo`, Postgres 17, região **AWS São Paulo (sa-east-1)**.
3. Em **Connect**, copie a *connection string* (`postgresql://...neon.tech/neondb?sslmode=require...`).
   Ela contém a senha: não mande por chat nem e-mail.

## 2. Copiar os dados do seu PC para o Neon
No PowerShell, na pasta do projeto, com o Docker rodando:
```
docker compose exec db pg_dump -U finbpo -Fc -f /tmp/finbpo.dump finbpo
docker compose exec db pg_restore --no-owner --no-privileges -d "COLE_AQUI_A_CONNECTION_STRING" /tmp/finbpo.dump
```
Tudo acontece dentro do container: o arquivo não fica solto no seu PC.

Para **atualizar** o online depois (ele passa a ser uma cópia do seu PC naquele momento):
```
docker compose exec db pg_dump -U finbpo -Fc -f /tmp/finbpo.dump finbpo
docker compose exec db pg_restore --clean --if-exists --no-owner --no-privileges -d "COLE_AQUI_A_CONNECTION_STRING" /tmp/finbpo.dump
```
O que for lançado online é apagado na próxima atualização. Para a apresentação, use o online só para mostrar.

## 3. Sistema no Render
1. Crie a conta em render.com (entrar com o GitHub) e autorize o repositório `finbpo-py-angular`.
2. **New > Blueprint**, escolha o repositório. Ele lê o `render.yaml` e pede:
   - `DATABASE_URL`: a connection string do Neon.
   - `SECRET_KEY`: **o mesmo** do seu arquivo `.env`. Se for diferente, os CPFs e anexos cifrados não abrem e os logins caem.
   - `DADOS_CHAVE`: o mesmo do `.env`. Se não existir lá, deixe vazio.
3. **Apply**. O primeiro build leva de 5 a 10 min. O link fica `https://finbpo.onrender.com`, ou com um sufixo se o nome já existir.
4. Entre com o mesmo usuário e senha do seu PC.

## Segurança (LGPD)
- Os dados reais ficam no Neon (AWS São Paulo) e passam pelo Render (EUA). Registre isso no
  inventário de tratamento (ver `docs/LGPD.md`).
- Para a diretoria, crie um usuário próprio em vez de passar a sua senha.
- Depois da apresentação, se não for usar mais, apague o projeto no Neon e o serviço no Render.
