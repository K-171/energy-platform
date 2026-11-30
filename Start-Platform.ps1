$ErrorActionPreference = 'Stop'
$taskRoot = $PSScriptRoot
$taskUrl = 'http://127.0.0.1:8088'
$taskPython = Join-Path $taskRoot '.runtime-venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { $taskPython = Join-Path $taskRoot '.venv\Scripts\python.exe' }
try {
    $taskExisting = Invoke-RestMethod "$taskUrl/api/health" -TimeoutSec 2
    if ($taskExisting.app -eq 'forge-energy') { Start-Process $taskUrl; exit 0 }
    throw 'Le port 8088 est utilise par une autre application.'
} catch { if ($_.Exception.Message -like '*autre application*') { throw } }
Set-Location -LiteralPath $taskRoot
if (-not (Test-Path -LiteralPath $taskPython)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 ou plus recent est requis.' }
}
& $taskPython -c "import fastapi,uvicorn,reportlab,tzdata"
if ($LASTEXITCODE -ne 0) {
    & $taskPython -m pip install -r (Join-Path $taskRoot 'backend\requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Installation impossible. Verifiez la connexion Internet puis relancez.' }
}
if (-not (Test-Path -LiteralPath (Join-Path $taskRoot 'frontend\dist\index.html'))) {
    Push-Location (Join-Path $taskRoot 'frontend')
    try {
        npm.cmd install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw 'Installation frontend impossible.' }
        npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'Compilation frontend impossible.' }
    } finally { Pop-Location }
}
New-Item -ItemType Directory -Force -Path (Join-Path $taskRoot 'data') | Out-Null
$taskBackend = Join-Path $taskRoot 'backend'
$taskLog = Join-Path $taskRoot 'data\server.log'
$taskErrors = Join-Path $taskRoot 'data\server-errors.log'
$taskArgs = @('-m','uvicorn','app.main:app','--app-dir',('"'+$taskBackend+'"'),'--host','127.0.0.1','--port','8088','--loop','asyncio','--http','h11')
$taskProcess = Start-Process -FilePath $taskPython -ArgumentList $taskArgs -WorkingDirectory $taskRoot -WindowStyle Hidden -RedirectStandardOutput $taskLog -RedirectStandardError $taskErrors -PassThru
Set-Content -LiteralPath (Join-Path $taskRoot 'data\server.pid') -Value $taskProcess.Id
for ($taskAttempt = 0; $taskAttempt -lt 40; $taskAttempt++) {
    Start-Sleep -Milliseconds 500
    try {
        $taskHealth = Invoke-RestMethod "$taskUrl/api/health" -TimeoutSec 1
        if ($taskHealth.app -eq 'forge-energy') {
            Write-Host "Forge Energie : $taskUrl"
            Start-Process $taskUrl
            exit 0
        }
    } catch { }
    if ($taskProcess.HasExited) { break }
}
if (Test-Path -LiteralPath $taskErrors) { Get-Content -LiteralPath $taskErrors -Tail 15 }
throw 'Le serveur ne repond pas. Consultez data\server-errors.log.'
