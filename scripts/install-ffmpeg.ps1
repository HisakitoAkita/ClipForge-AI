$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PackageDirectory = Join-Path $ProjectRoot "work\ffmpeg-download"
$Destination = Join-Path $ProjectRoot "tools\ffmpeg"

# The Windows build provider is linked from https://ffmpeg.org/download.html.
# Pin the package and verify its published checksum before extracting it.
$PackageUrl = "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip"
$ExpectedHash = "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba"
$Archive = Join-Path $PackageDirectory "ffmpeg.zip"
New-Item -ItemType Directory -Path $PackageDirectory -Force | Out-Null

if (-not (Test-Path -LiteralPath $Archive)) {
  Write-Host "Mengunduh FFmpeg 9.0.2 (109 MB) ke folder project..."
  Invoke-WebRequest -Uri $PackageUrl -OutFile $Archive -UseBasicParsing -TimeoutSec 900
}
if ((Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ExpectedHash) {
  throw "Checksum FFmpeg tidak cocok. Hapus work\ffmpeg-download\ffmpeg.zip, lalu coba lagi."
}

Expand-Archive -LiteralPath $Archive -DestinationPath $PackageDirectory -Force
$Extracted = Join-Path $PackageDirectory "ffmpeg-9.0.2-essentials_build"
New-Item -ItemType Directory -Path (Join-Path $Destination "bin") -Force | Out-Null
foreach ($Name in @("ffmpeg.exe", "ffprobe.exe")) {
  Copy-Item -LiteralPath (Join-Path $Extracted "bin\$Name") -Destination (Join-Path $Destination "bin\$Name") -Force
}
Copy-Item -LiteralPath (Join-Path $Extracted "LICENSE") -Destination $Destination -Force
Copy-Item -LiteralPath (Join-Path $Extracted "README.txt") -Destination $Destination -Force

$FfmpegVersion = & (Join-Path $Destination "bin\ffmpeg.exe") -version
if ($LASTEXITCODE -ne 0) { throw "FFmpeg yang diunduh tidak dapat dijalankan." }
Write-Host $FfmpegVersion[0]
$FfprobeVersion = & (Join-Path $Destination "bin\ffprobe.exe") -version
if ($LASTEXITCODE -ne 0) { throw "FFprobe yang diunduh tidak dapat dijalankan." }
Write-Host $FfprobeVersion[0]
Write-Host "Selesai. Engine mendeteksi tools\ffmpeg\bin; restart engine jika sedang berjalan."
