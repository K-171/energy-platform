param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8089
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.runtime-venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    $python = Join-Path $project '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Preparez Python avec Start-Platform.cmd, puis arretez ce serveur avec Stop-Platform.ps1.'
}

# Give the lab collector a key that cannot authenticate as a dashboard admin.
$data = Join-Path $project 'data'
New-Item -ItemType Directory -Path $data -Force | Out-Null
$keyPath = Join-Path $data 'lab-ingest-key.txt'
if (-not (Test-Path -LiteralPath $keyPath)) {
    $key = & $python -c 'import secrets; print(secrets.token_urlsafe(40))'
    if ($LASTEXITCODE -ne 0 -or -not $key) { throw 'Generation de cle impossible.' }
    Set-Content -LiteralPath $keyPath -Value $key -Encoding ascii
}
$env:ENERGY_INGEST_KEY = (Get-Content -LiteralPath $keyPath -Raw).Trim()
if (-not $env:ENERGY_INGEST_KEY) { throw 'La cle laboratoire est vide.' }

Write-Host "Forge Energie laboratoire : http://127.0.0.1:$Port"
Write-Host 'Gardez cette fenetre ouverte. Ctrl+C arrete le serveur.'
Push-Location -LiteralPath $project
try {
    & $python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port $Port --loop asyncio --http h11
    if ($LASTEXITCODE -ne 0) { throw 'Le serveur Forge Energie ne demarre pas. Lisez le message affiche ci-dessus.' }
} finally {
    Pop-Location
}
