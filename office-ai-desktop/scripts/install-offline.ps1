# Offline customer install: installs Ollama from a local installer and
# copies the pre-downloaded model from this pack. Uses NO internet at all.
# Run next to OllamaSetup.exe and the "ollama-models" folder:
#   powershell -ExecutionPolicy Bypass -File install-offline.ps1
$ErrorActionPreference = "Stop"
$Pack = $PSScriptRoot
$Model = "qwen3:4b-instruct-2507-q4_K_M"

Write-Host "==> Installing Ollama (offline, from this pack)" -ForegroundColor Cyan
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
  $installer = Join-Path $Pack "OllamaSetup.exe"
  if (-not (Test-Path $installer)) { throw "OllamaSetup.exe not found next to this script." }
  Start-Process $installer -ArgumentList "/VERYSILENT", "/NORESTART" -Wait
  $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
              [System.Environment]::GetEnvironmentVariable("Path", "User")
} else {
  Write-Host "Ollama already installed." -ForegroundColor Green
}

Write-Host "==> Copying the AI model (offline, ~2.5 GB)" -ForegroundColor Cyan
$src = Join-Path $Pack "ollama-models"
if (-not (Test-Path $src)) { throw "Folder 'ollama-models' not found next to this script." }
$dst = Join-Path $env:USERPROFILE ".ollama\models"
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item (Join-Path $src "*") $dst -Recurse -Force

Write-Host "==> Starting Ollama" -ForegroundColor Cyan
try {
  Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3 | Out-Null
} catch {
  Start-Process "ollama" -ArgumentList "serve" -WindowStyle Hidden
}
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
  Start-Sleep -Seconds 2
  try {
    $tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
    if (($tags.models | ForEach-Object { $_.name }) -contains $Model) { $ok = $true; break }
  } catch { }
}
if (-not $ok) { throw "Model not found after copy. Check the ollama-models folder content." }
Write-Host "Model is ready: $Model" -ForegroundColor Green
Write-Host ""
Write-Host "DONE. Everything was installed offline. Now install SanadYar Setup and open it." -ForegroundColor Green
