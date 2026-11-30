$ErrorActionPreference = 'Stop'
$taskBase = 'http://127.0.0.1:8088'
$taskHealth = Invoke-RestMethod "$taskBase/api/health" -TimeoutSec 5
if ($taskHealth.app -ne 'forge-energy') { throw 'Mauvais service sur le port 8088.' }
$taskSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession
Invoke-RestMethod "$taskBase/api/session" -Method Post -Headers @{'X-Local-Client'='forge-energy'} -WebSession $taskSession | Out-Null
$taskDashboard = Invoke-RestMethod "$taskBase/api/dashboard?mode=demo" -TimeoutSec 30 -WebSession $taskSession
if ($taskDashboard.selected.samples -lt 1) { throw 'Donnees simulees absentes.' }
$taskInvoice = Invoke-RestMethod "$taskBase/api/invoices?mode=demo" -Method Post -WebSession $taskSession
$taskPdf = Invoke-WebRequest ($taskBase+$taskInvoice.url) -WebSession $taskSession -UseBasicParsing
if ($taskPdf.Headers['Content-Type'] -notlike '*application/pdf*') { throw 'Export PDF invalide.' }
Write-Host 'HTTP OK : sante, session, tableau de bord, generation et telechargement PDF.'
