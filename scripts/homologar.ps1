# Sobe a versão em teste (ramo "homologacao") numa cópia do sistema, com uma cópia dos dados de hoje.
# Uso, na pasta do projeto (PowerShell):   powershell -ExecutionPolicy Bypass -File .\scripts\homologar.ps1
# Depois abra http://localhost:8081 (mesmo usuário e senha). O sistema principal (porta 8080) não é tocado.
$ErrorActionPreference = "Stop"

# comando externo (git/docker) que falha não para o PowerShell sozinho: confere o código de saída
function Rodar([string]$oque, [scriptblock]$cmd) {
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "Falhou: $oque (código $LASTEXITCODE). Nada foi alterado no sistema principal." }
}

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    throw "O Docker não está rodando. Abra o Docker Desktop, espere ficar 'Engine running' e rode este comando de novo."
}
$principal = (Resolve-Path "$PSScriptRoot\..").Path
$homolog = Join-Path (Split-Path $principal -Parent) "finbpo-homolog"

# 1) código do ramo homologacao numa pasta separada (a pasta principal continua no main)
if (-not (Test-Path $homolog)) {
    Rodar "baixar o código" { git clone --branch homologacao (git -C $principal remote get-url origin) $homolog }
} else {
    Rodar "atualizar o código" { git -C $homolog fetch origin }
    Rodar "trocar para homologacao" { git -C $homolog checkout homologacao }
    Rodar "atualizar o código" { git -C $homolog reset --hard origin/homologacao }
}
Copy-Item (Join-Path $principal ".env") (Join-Path $homolog ".env") -Force
if (Test-Path (Join-Path $principal "credenciais")) {
    Copy-Item (Join-Path $principal "credenciais") (Join-Path $homolog "credenciais") -Recurse -Force
}

# 2) cópia dos dados do principal (só leitura nele) para o banco da homologação
Push-Location $homolog
try {
    Rodar "subir o banco da homologação" { docker compose -p finbpo-homolog -f docker-compose.homolog.yml up -d --wait db }
    $dbPrincipal = (docker compose --project-directory $principal ps -q db)
    if (-not $dbPrincipal) {
        # principal subido com outro nome de projeto: procura o banco (serviço "db") que não é o da homologação
        $outros = @(docker ps --filter "label=com.docker.compose.service=db" --format '{{.ID}} {{.Label "com.docker.compose.project"}}' |
            Where-Object { $_ -and ($_ -notmatch ' finbpo-homolog$') })
        if ($outros.Count -eq 1) { $dbPrincipal = $outros[0].Split(' ')[0] }
        elseif ($outros.Count -gt 1) { throw "Achei mais de um banco rodando: $($outros -join ', '). Deixe só o do sistema principal ligado." }
    }
    $dbHomolog = (docker compose -p finbpo-homolog -f docker-compose.homolog.yml ps -q db)
    if (-not $dbPrincipal) { throw "O sistema principal não está rodando: na pasta $principal rode  docker compose up -d  (confira com  docker ps) e depois este comando de novo." }
    $arq = Join-Path $env:TEMP "finbpo-homolog.dump"
    Rodar "copiar os dados do principal" { docker exec $dbPrincipal pg_dump -U finbpo -Fc -f /tmp/homolog.dump finbpo }
    Rodar "copiar os dados do principal" { docker cp "${dbPrincipal}:/tmp/homolog.dump" $arq }
    docker exec $dbPrincipal rm -f /tmp/homolog.dump
    Rodar "levar os dados para a homologação" { docker cp $arq "${dbHomolog}:/tmp/homolog.dump" }
    Remove-Item $arq -Force  # o arquivo com os dados não fica no PC
    # banco da homologação recriado do zero (só ele): a restauração não tropeça em tabelas de uma rodada anterior
    docker compose -p finbpo-homolog -f docker-compose.homolog.yml stop backend 2>$null
    Rodar "limpar o banco da homologação" { docker exec $dbHomolog psql -U finbpo -d postgres -c "DROP DATABASE IF EXISTS finbpo WITH (FORCE)" }
    Rodar "criar o banco da homologação" { docker exec $dbHomolog createdb -U finbpo finbpo }
    Rodar "restaurar os dados na homologação" { docker exec $dbHomolog pg_restore --no-owner -U finbpo -d finbpo /tmp/homolog.dump }
    docker exec $dbHomolog rm -f /tmp/homolog.dump

    # 3) sobe a versão nova sobre a cópia
    Rodar "subir a versão em teste" { docker compose -p finbpo-homolog -f docker-compose.homolog.yml up -d --build --force-recreate backend frontend }
} finally {
    Pop-Location
}
Write-Host ""
Write-Host "Homologação pronta: http://localhost:8081  (o principal continua em http://localhost:8080)"
Write-Host "Para desligar: docker compose -p finbpo-homolog -f `"$homolog\docker-compose.homolog.yml`" down"
