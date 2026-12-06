# ClipForge AI v2.0

Local-first video clipping workstation. Paste a video link you are allowed to
repurpose, transcribe it locally, generate several highlight candidates, rank
them with a flexible AI provider, and render short-form MP4 files with FFmpeg.

The interface follows the actual workflow: add a source link, choose the clip
duration and output format, process the video, then review and download each
result. Examples are explicitly labeled and never substituted for a user's video.

## What works

- URL ingestion through `yt-dlp` with SSRF and source-size safeguards.
- Audio transcription through `faster-whisper`.
- Several non-overlapping highlight candidates from one source.
- Optional topic keywords matched against the actual transcript, with comma-separated alternatives.
- AI ranking through 9Router's OpenAI-compatible API.
- Ollama and custom OpenAI-compatible provider modes.
- Safe heuristic fallback when an AI provider is unavailable.
- FFmpeg output in 9:16, 1:1, or 16:9 at 1080p or 720p.
- Fill, fit, and blurred-background framing.
- Safe margins, burned captions, H.264/AAC, and MP4 fast-start.
- Local job persistence, progress polling, model trace, and rendered preview.
- Source title, creator, actual duration, clip timestamps, and original transcript.
- Working local job history and monitoring that resumes after a page reload.
- MP4 and SRT downloads for completed clips.
- Short word-timed captions, sized and positioned for the selected output format.
- Per-clip start/end editing with a source preview, range validation, and asynchronous re-rendering.
- Browser-compatible source previews with eight seconds of context around the selected range, generated once and reused.
- Re-rendered clips reuse the downloaded source, word timestamps, and original render profile; failed or interrupted edits leave the previous clip available.

Highlight selection requires a readable speech transcript. A missing transcriber
or empty transcript produces an actionable error instead of arbitrary cuts.
AI can rank moments and suggest titles; quoted speech remains from the source.

YouTube and TikTok publishing is not silently faked. Production auto-publish
still needs developer-app credentials, OAuth consent, encrypted refresh-token
storage, platform review, retries, and an audit log.

## Prerequisites

- Node.js 22+
- Python 3.11+
- FFmpeg and FFprobe in `PATH`, `tools/ffmpeg/bin/`, or `CLIPFORGE_FFMPEG_DIR`
- Optional: a running 9Router or Ollama instance

## Start on Windows

For the shortest path, double-click `START-WINDOWS.bat`. It verifies the main
dependencies, opens the engine in a separate PowerShell window, and starts the
web interface.

If FFmpeg is missing, run this once in PowerShell from the project folder:

```powershell
PowerShell -ExecutionPolicy Bypass -File .\scripts\install-ffmpeg.ps1
```

The installer downloads a pinned Windows build from [Gyan](https://www.gyan.dev/ffmpeg/builds/),
a provider linked on the [FFmpeg download page](https://ffmpeg.org/download.html),
verifies its SHA256, and copies FFmpeg, FFprobe, and license files into this
project. It does not change the system PATH. Restart a running engine afterward.

The manual equivalent is below. Open PowerShell in this folder:

```powershell
npm install
PowerShell -ExecutionPolicy Bypass -File .\scripts\start-engine.ps1
```

Keep that window open. In a second PowerShell window:

```powershell
npm run dev
```

Open the local URL printed by Vite. The header shows the engine's readiness
and reports missing dependencies. Click its status for setup instructions.
The engine launcher reuses installed Python dependencies. Add
`-InstallDependencies` to `start-engine.ps1` when you want to reinstall them.

**Kata kunci topik** is optional. Each comma-separated topic matches when all of
its words appear in a candidate's speech; matching uses whole words and ignores
case. If no candidate matches within the selected duration, the job reports that
instead of returning unrelated clips. Leave it empty to consider all topics.

## Start on macOS or Linux

```bash
npm install
chmod +x scripts/start-engine.sh
./scripts/start-engine.sh
```

In a second terminal:

```bash
npm run dev
```

## Connect 9Router

1. Start 9Router locally.
2. Copy an API key from the 9Router dashboard.
3. In ClipForge, open **Pengaturan AI**.
4. Select **9Router**.
5. Use `http://127.0.0.1:20128/v1` as the base URL.
6. Paste the API key and enter a model ID available in your router, for example
   `kr/claude-sonnet-4.5`.
7. Select **Tes koneksi**, then **Simpan pengaturan**.

ClipForge calls the standard `/models` and `/chat/completions` endpoints. A key
saved through the UI is written to `data/secrets/provider.key` with restrictive
local file permissions; it is not returned to the browser or written into the
provider JSON. You may instead set `CLIPFORGE_PROVIDER_API_KEY` in the engine
environment.

The engine makes one ranking request per job. It does not silently retry an
ambiguous model request. If the provider is unavailable or its answer cannot be
validated, the job continues with the deterministic local scoring fallback and
records the reason in job metadata.

## Local engine API

Health:

```http
GET http://127.0.0.1:8788/api/health
```

Provider configuration:

```http
GET  /api/provider
POST /api/provider
POST /api/provider/test
```

Create a clipping job:

```json
POST /api/jobs
{
  "sourceUrl": "https://example.com/your-authorized-video",
  "focus": "modal usaha, pelanggan",
  "clipCount": 4,
  "minDuration": 30,
  "maxDuration": 60,
  "ratio": "9:16",
  "resolution": "1080p",
  "frameMode": "Blur BG",
  "margin": 8,
  "captions": true
}
```

Poll `GET /api/jobs/{id}` until `completed` or `failed`.

Edit a completed clip using source timestamps in seconds:

```json
POST /api/jobs/{id}/clips/1/trim
{ "start": 82.25, "end": 100.25 }
```

The endpoint accepts 10–120 seconds within the source duration. It returns the
job with `clipEdit.status` set to `queued` or `processing`. Poll the job until
that edit is `completed`, `failed`, or `interrupted`; the overall job remains
`completed`. Only the selected clip is replaced after a successful render.
Its subtitle and transcript follow the new word timestamps, and its previous
selection score is cleared because that score applied to the original range.
Original media files are retained. The editor's **Kembali ke waktu awal** action
can re-render the first selected range.

`POST /api/jobs/{id}/editor-preview` accepts the same `start` and `end` fields.
It returns an `editorPreview` record containing a bounded H.264/AAC preview;
poll the job's `editorPreview` field while it is queued or processing. Preview
timestamps map back to the full source. A completed preview covering the
requested range is reused. This avoids converting an entire long AV1 source
just to adjust one clip.

## Local file import

Put a local video inside `data/imports/` and create a job with `sourcePath`
pointing to that file. The engine intentionally refuses arbitrary filesystem
paths.

## Resource controls

```bash
CLIPFORGE_WHISPER_MODEL=small
CLIPFORGE_WHISPER_DEVICE=cpu
CLIPFORGE_WHISPER_COMPUTE=int8
CLIPFORGE_MAX_SOURCE_MINUTES=240
CLIPFORGE_MAX_SOURCE_SIZE=3G
CLIPFORGE_ENGINE_WORKERS=1
CLIPFORGE_PROVIDER_API_KEY=your-local-key
```

CPU/int8 is the default and does not need CUDA. For a configured NVIDIA runtime,
explicitly set `CLIPFORGE_WHISPER_DEVICE=cuda` and a supported compute type, such
as `float16`. GPU errors stop the job with an actionable message. Model files
are downloaded on first use; afterward the local cache is reused.

## Current boundaries

- Use only footage you own or are authorized to repurpose.
- Framing preserves the whole video with a blurred or black background, or
  crops from the center. Face tracking is not presented as an available option.
- The selected render profile is applied when a job starts and reused for
  per-clip timing edits. Changing framing or resolution for an existing clip
  through the editor is not included yet.
- Older transcripts without word timestamps can only be edited at complete
  segment boundaries; the engine refuses to guess words in a partial segment.
- Platform monetization is never guaranteed. This software improves editing
  throughput; revenue still depends on rights, audience, offer, and eligibility.

## Verification

```bash
python3 -m unittest discover -s engine/tests -v
npm run lint
npm run build
```
