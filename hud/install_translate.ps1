# Install / repair local translation models (optional feature).
# Usage (from project root):
#   powershell -ExecutionPolicy Bypass -File hud\install_translate.ps1
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "Missing $python; create .venv first." }

Write-Host 'Installing ctranslate2 / sentencepiece ...'
& $python -m pip install -r (Join-Path $PSScriptRoot 'translate_requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }

$base = Join-Path $root 'models'
$repos = @{
  'opus-mt-ja-en-ct2' = 'gaudi/opus-mt-ja-en-ctranslate2'
  'opus-mt-en-zh-ct2' = 'gaudi/opus-mt-en-zh-ctranslate2'
}
$files = @('config.json','shared_vocabulary.json','source.spm','target.spm','vocab.json',
           'tokenizer_config.json','generation_config.json','model.bin')
$curl = Get-Command curl.exe -ErrorAction SilentlyContinue

foreach ($dir in $repos.Keys) {
  $target = Join-Path $base $dir
  New-Item -ItemType Directory -Force -Path $target | Out-Null
  foreach ($f in $files) {
    $out = Join-Path $target $f
    if ($f -eq 'model.bin') { $min = 50MB } else { $min = 1KB }
    if ((Test-Path $out) -and ((Get-Item $out).Length -ge $min)) {
      Write-Host "exists $dir/$f"
      continue
    }
    $repo = $repos[$dir]
    $urls = @(
      "https://hf-mirror.com/$repo/resolve/main/${f}",
      "https://huggingface.co/$repo/resolve/main/${f}"
    )
    $done = $false
    foreach ($url in $urls) {
      Write-Host "download $dir/$f ..."
      try {
        if ($curl) {
          & $curl.Source --ssl-no-revoke -L --fail --retry 5 --retry-all-errors --retry-delay 2 -C - -o $out $url
        } else {
          Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $out -TimeoutSec 900
        }
        if ((Test-Path $out) -and ((Get-Item $out).Length -ge $min)) { $done = $true; break }
      } catch {
        Write-Host "  $($_.Exception.Message)"
      }
    }
    if (-not $done) { throw "download incomplete: $dir/$f" }
  }
}
Write-Host 'Done. Restart HUD and enable Settings -> Search translation.'
