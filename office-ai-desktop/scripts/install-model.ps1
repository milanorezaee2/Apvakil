# One-time online activation of the local AI model (run on the client PC).
# After this script finishes, OfficeAssistant automatically switches from
# extractive answers to LLM answers - no app setting needs to change.
#   powershell -ExecutionPolicy Bypass -File scripts\install-model.ps1
param([switch]$Lite)
$ErrorActionPreference = "Stop"
if ($Lite) { $Model = "qwen2.5:1.5b-instruct-q4_K_M" } else { $Model = "qwen3:4b-instruct-2507-q4_K_M" }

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

Write-Host "==> Downloading model $Model (one-time)" -ForegroundColor Cyan
ollama pull $Model

# Optional semantic-search model (~1.2 GB, one-time). The app detects it
# automatically and blends meaning-based search with keyword search.
# Failure here is fine - keyword search keeps working on its own.
Write-Host "==> Downloading semantic-search model bge-m3 (one-time, optional)" -ForegroundColor Cyan
try { ollama pull bge-m3 } catch { Write-Host "bge-m3 skipped - keyword search will be used." -ForegroundColor Yellow }

Write-Host "==> Installing OCR engine (Tesseract + Persian)" -ForegroundColor Cyan
$tesseract = Get-Command tesseract -ErrorAction SilentlyContinue
if (-not $tesseract) {
  winget install --id UB-Mannheim.TesseractOCR -e --accept-source-agreements --accept-package-agreements
  $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
              [System.Environment]::GetEnvironmentVariable("Path", "User")
  $tesseract = Get-Command tesseract -ErrorAction SilentlyContinue
}
if ($tesseract) {
  $tessDir = Join-Path (Split-Path $tesseract.Source) "tessdata"
  $fasFile = Join-Path $tessDir "fas.traineddata"
  if (-not (Test-Path $fasFile)) {
    Write-Host "Downloading Persian OCR data..." -ForegroundColor Yellow
    Invoke-WebRequest -Uri "https://github.com/tesseract-ocr/tessdata_fast/raw/main/fas.traineddata" -OutFile $fasFile
  }
  Write-Host "OCR ready (Persian + English)." -ForegroundColor Green
} else {
  Write-Host "Tesseract install skipped/failed - scanned PDFs will stay flagged as 'needs OCR' (app still works)." -ForegroundColor Yellow
}

Write-Host "==> Verifying model" -ForegroundColor Cyan
$tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags"
$names = $tags.models | ForEach-Object { $_.name }
if ($names -notcontains $Model) { throw "Model not present after pull: $Model" }

$body = @{
  model = $Model; stream = $false
  messages = @(@{ role = "user"; content = "به فارسی بگو: آماده‌ام" })
  options = @{ num_ctx = 8192; temperature = 0.7 }
} | ConvertTo-Json -Depth 5
$reply = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/chat" -Method Post -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -ContentType "application/json; charset=utf-8"
Write-Host "Model replied: $($reply.message.content)" -ForegroundColor Green
if ($Lite) {
  $dataDir = Join-Path $env:LOCALAPPDATA "OfficeAssistant\data"
  New-Item -ItemType Directory -Force $dataDir | Out-Null
  Set-Content -Path (Join-Path $dataDir "model.txt") -Value $Model -Encoding UTF8
  Write-Host "Lite model registered for this weak PC." -ForegroundColor Green
}
Write-Host ""
Write-Host "DONE. Launch SanadYar - the model status card will show the local model as active." -ForegroundColor Green
