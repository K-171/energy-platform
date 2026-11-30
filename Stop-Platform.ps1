$ErrorActionPreference = 'Stop'
$taskPidPath = Join-Path $PSScriptRoot 'data\server.pid'
if (-not (Test-Path -LiteralPath $taskPidPath)) { Write-Host 'Aucun serveur lance par ce script.'; exit }
$taskServerPid = [int](Get-Content -LiteralPath $taskPidPath)
$taskProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $taskServerPid"
$taskBackend = Join-Path $PSScriptRoot 'backend'
if ($taskProcess -and $taskProcess.CommandLine.Contains($taskBackend) -and $taskProcess.CommandLine.Contains('app.main:app')) {
    Stop-Process -Id $taskServerPid
    Remove-Item -LiteralPath $taskPidPath
    Write-Host 'Forge Energie arrete.'
} elseif ($taskProcess) { throw 'Ce PID appartient a un autre processus; aucun arret effectue.' }
else { Write-Host 'Le serveur est deja arrete.' }
