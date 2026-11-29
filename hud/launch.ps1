param([string]$Root)
Add-Type -AssemblyName System.Windows.Forms

$ErrorActionPreference = 'Stop'
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = $Root.TrimEnd('\')

$script = Join-Path $Root 'hud\app.py'
if (-not (Test-Path $script)) {
    [System.Windows.Forms.MessageBox]::Show("找不到 $script", 'JMComic HUD') | Out-Null
    exit 1
}

# 优先使用 venv 指向的系统 Python（PyInstaller/venv 里的 python 在某些安全策略下
# 起不了 WebView2），找不到再回退到 .venv 自带的 pythonw。
$python = $null
$cfg = Join-Path $Root '.venv\pyvenv.cfg'
if (Test-Path $cfg) {
    $homeLine = Get-Content $cfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
    if ($homeLine) {
        $pyHome = ($homeLine -split '=', 2)[1].Trim()
        $candidate = Join-Path $pyHome 'pythonw.exe'
        if (Test-Path $candidate) { $python = $candidate }
    }
}
if (-not $python) { $python = Join-Path $Root '.venv\Scripts\pythonw.exe' }
if (-not (Test-Path $python)) {
    [System.Windows.Forms.MessageBox]::Show("找不到 Python：$python", 'JMComic HUD') | Out-Null
    exit 1
}

Start-Process -FilePath $python -ArgumentList ('"' + $script + '"') -WorkingDirectory $Root -Verb RunAs
