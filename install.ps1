# Instala (ou atualiza) o Canvas Infinito no Windows. Uso, no PowerShell:
#   irm https://github.com/eversonsantos-dev-code/canvas-infinito/releases/latest/download/install.ps1 | iex
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # a barra de progresso do PowerShell 5 deixa o download lento
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$exe = Join-Path $env:TEMP 'CanvasInfinito-Setup.exe'
Write-Host 'Baixando o Canvas Infinito...'
Invoke-WebRequest 'https://github.com/eversonsantos-dev-code/canvas-infinito/releases/latest/download/CanvasInfinito-Setup.exe' -OutFile $exe -UseBasicParsing
Write-Host 'Instalando...'
Start-Process $exe -ArgumentList '/SILENT' -Wait
Remove-Item $exe -ErrorAction SilentlyContinue
Write-Host 'Pronto: atalho "Canvas Infinito" na area de trabalho e no menu Iniciar.'
