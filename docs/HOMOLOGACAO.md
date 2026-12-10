# Homologação: testar antes de ir para o sistema

Toda mudança nova vai primeiro para o ramo **`homologacao`**. O sistema principal (seu PC, porta 8080, e o Render)
só recebe a mudança depois que você aprovar.

## Testar uma versão nova
1. Com o sistema principal rodando, na pasta do projeto (PowerShell):
   ```
   powershell -ExecutionPolicy Bypass -File .\scripts\homologar.ps1
   ```
   Na 1ª vez ele baixa o código para a pasta `..\finbpo-homolog`. Ele copia os dados de hoje do principal para um banco
   separado e sobe a versão nova em **http://localhost:8081** (mesmo usuário e senha).
2. Confira na 8081. O que você mexer lá **não** vai para o principal: é uma cópia, refeita a cada execução do script.
   E-mails, bancos e pasta monitorada ficam desligados na homologação.
3. Aprovou: diga ao Claude "aprovado". Ele passa a versão para o `main`, e aí você atualiza o principal como sempre
   (`git pull` e `docker compose up -d --build --force-recreate backend frontend`). O Render atualiza sozinho.

## Desligar a homologação
```
docker compose -p finbpo-homolog -f ..\finbpo-homolog\docker-compose.homolog.yml down
```
