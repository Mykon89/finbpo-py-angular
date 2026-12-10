# Sobe a versão em teste (ramo "homologacao") numa cópia do sistema, com uma cópia dos dados de hoje.
# Uso, na pasta do projeto (PowerShell):   powershell -ExecutionPolicy Bypass -File .\scripts\homologar.ps1
# Depois abra http://localhost:8081 (mesmo usuário e senha). O sistema principal (porta 8080) não é tocado.
$ErrorActionPreference = "Stop"
$principal = (Resolve-Path "$PSScriptRoot\..").Path
$homolog = Join-Path (Split-Path $principal -Parent) "finbpo-homolog"

# 1) código do ramo homologacao numa pasta separada (a pasta principal continua no main)
if (-not (Test-Path $homolog)) {
    git clone --branch homologacao (git -C $principal remote get-url origin) $homolog
} else {
    git -C $homolog fetch origin
    git -C $homolog checkout homologacao
    git -C $homolog reset --hard origin/homologacao
}
Copy-Item (Join-Path $principal ".env") (Join-Path $homolog ".env") -Force
if (Test-Path (Join-Path $principal "credenciais")) {
    Copy-Item (Join-Path $principal "credenciais") (Join-Path $homolog "credenciais") -Recurse -Force
}

# 2) cópia dos dados do principal (só leitura nele) para o banco da homologação
Push-Location $homolog
try {
    docker compose -p finbpo-homolog -f docker-compose.homolog.yml up -d --wait db
    $dbPrincipal = (docker compose --project-directory $principal ps -q db)
    $dbHomolog = (docker compose -p finbpo-homolog -f docker-compose.homolog.yml ps -q db)
    if (-not $dbPrincipal) { throw "O sistema principal não está rodando (docker compose up -d na pasta principal)." }
    $arq = Join-Path $env:TEMP "finbpo-homolog.dump"
    docker exec $dbPrincipal pg_dump -U finbpo -Fc -f /tmp/homolog.dump finbpo
    docker cp "${dbPrincipal}:/tmp/homolog.dump" $arq
    docker exec $dbPrincipal rm -f /tmp/homolog.dump
    docker cp $arq "${dbHomolog}:/tmp/homolog.dump"
    Remove-Item $arq -Force  # o arquivo com os dados não fica no PC
    docker exec $dbHomolog pg_restore --clean --if-exists --no-owner -U finbpo -d finbpo /tmp/homolog.dump
    docker exec $dbHomolog rm -f /tmp/homolog.dump

    # 3) sobe a versão nova sobre a cópia
    docker compose -p finbpo-homolog -f docker-compose.homolog.yml up -d --build --force-recreate backend frontend
} finally {
    Pop-Location
}
Write-Host ""
Write-Host "Homologação pronta: http://localhost:8081  (o principal continua em http://localhost:8080)"
Write-Host "Para desligar: docker compose -p finbpo-homolog -f `"$homolog\docker-compose.homolog.yml`" down"
