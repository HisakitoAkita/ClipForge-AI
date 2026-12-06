param([switch]$InstallDependencies)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
  if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python belum tersedia di PATH. Install Python 3.11+ terlebih dahulu."
  }
  python -m venv .venv
  if ($LASTEXITCODE -ne 0) { throw "Virtual environment Python gagal dibuat." }
}

& ".venv\Scripts\python.exe" -c "import faster_whisper, yt_dlp"
if ($InstallDependencies -or $LASTEXITCODE -ne 0) {
  & ".venv\Scripts\python.exe" -m pip install -r requirements-engine.txt
  if ($LASTEXITCODE -ne 0) { throw "Instalasi dependency engine gagal. Periksa error di atas." }
}

& ".venv\Scripts\python.exe" -c "from engine.pipeline import dependency_status; d = dependency_status(); print('FFmpeg:', d['ffmpeg'], '| FFprobe:', d['ffprobe'])"
if ($LASTEXITCODE -ne 0) { throw "Pemeriksaan engine gagal." }
& ".venv\Scripts\python.exe" -u -m engine.server
if ($LASTEXITCODE -ne 0) { throw "Engine berhenti dengan error. Periksa pesan di atas." }
