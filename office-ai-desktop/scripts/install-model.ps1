# One-time online activation of the local AI model (run on the client PC).
# After this script finishes, OfficeAssistant automatically switches from
# extractive answers to LLM answers - no app setting needs to change.
#   powershell -ExecutionPolicy Bypass -File scripts\install-model.ps1
$ErrorActionPreference = "Stop"
$Model = "qwen3:4b-instruct-2507-q4_K_M"

function Test-OllamaUp {
  try {
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
    return $null -ne $r
  } catch { return $false }
}

Write-Host "==> Checking Ollama installation" -ForegroundColor Cyan
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) {
  Write-Host "Ollama not found. Installing via winget..." -ForegroundColor Yellow
  winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
  $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
              [System.Environment]::GetEnvironmentVariable("Path", "User")
  $ollama = Get-Command ollama -ErrorAction SilentlyContinue
  if (-not $ollama) {
    throw "winget install failed. Install manually from https://ollama.com/download and re-run this script."
  }
}

Write-Host "==> Starting Ollama service" -ForegroundColor Cyan
if (-not (Test-OllamaUp)) {
  Start-Process -FilePath $ollama.Source -ArgumentList "serve" -WindowStyle Hidden
  for ($i = 0; $i -lt 30 -and -not (Test-OllamaUp); $i++) { Start-Sleep -Seconds 1 }
}
if (-not (Test-OllamaUp)) { throw "Ollama service did not start on 127.0.0.1:11434." }
Write-Host "Ollama is running." -ForegroundColor Green

Write-Host "==> Downloading pinned model $Model (~2.5 GB, one-time)" -ForegroundColor Cyan
ollama pull $Model

Write-Host "==> Verifying model" -ForegroundColor Cyan
$tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags"
$names = $tags.models | ForEach-Object { $_.name }
if ($names -notcontains $Model) { throw "Model not present after pull: $Model" }

$body = @{
  model = $Model; stream = $false
  messages = @(@{ role = "user"; content = "به فارسی بگو: آماده‌ام" })
  options = @{ num_ctx = 8192; temperature = 0.7 }
} | ConvertTo-Json -Depth 5
$reply = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/chat" -Method Post -Body $body -ContentType "application/json"
Write-Host "Model replied: $($reply.message.content)" -ForegroundColor Green
Write-Host ""
Write-Host "DONE. Launch OfficeAssistant - the model status card will show the local model as active." -ForegroundColor Green
