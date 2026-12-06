from __future__ import annotations

import importlib.util
import ipaddress
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Callable

from .scoring import (
    Candidate,
    build_candidates,
    choose_non_overlapping,
    normalize_score,
)
from .provider import rank_highlights
from .watermark import normalize_watermark, watermark_filter


ProgressCallback = Callable[[int, str, dict | None], None]
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
JOBS_DIR = DATA_DIR / "jobs"
IMPORTS_DIR = DATA_DIR / "imports"


class PipelineError(RuntimeError):
    pass


def _media_executable(name: str) -> str | None:
    filename = f"{name}.exe" if os.name == "nt" else name
    configured = os.getenv("CLIPFORGE_FFMPEG_DIR", "").strip()
    if configured:
        directory = Path(configured).expanduser()
        for path in (directory / filename, directory / "bin" / filename):
            if path.is_file():
                return str(path.resolve())
        return None
    installed = shutil.which(name)
    if installed:
        return installed
    portable = ROOT / "tools" / "ffmpeg" / "bin" / filename
    return str(portable) if portable.is_file() else None


def dependency_status() -> dict[str, bool]:
    return {
        "ffmpeg": _media_executable("ffmpeg") is not None,
        "ffprobe": _media_executable("ffprobe") is not None,
        "ytDlp": importlib.util.find_spec("yt_dlp") is not None,
        "fasterWhisper": importlib.util.find_spec("faster_whisper") is not None,
        "ollama": _ollama_available(),
    }


def _ollama_available() -> bool:
    try:
        request = urllib.request.Request("http://127.0.0.1:11434/api/tags")
        with urllib.request.urlopen(request, timeout=0.35) as response:
            return response.status == 200
    except Exception:
        return False


def _run(command: list[str], timeout: int = 900) -> str:
    if command[0] in {"ffmpeg", "ffprobe"}:
        executable = _media_executable(command[0])
        if not executable:
            raise PipelineError(f"{command[0]} belum tersedia. Jalankan scripts/install-ffmpeg.ps1 atau pasang di PATH.")
        command = [executable, *command[1:]]
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise PipelineError(f"Dependency tidak ditemukan: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PipelineError(f"Proses melebihi batas waktu: {command[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc))[-1800:]
        raise PipelineError(f"Perintah gagal ({command[0]}): {detail}") from exc
    return result.stdout


def _validate_public_url(raw_url: str) -> str:
    parsed = urllib.parse.urlparse(raw_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise PipelineError("Sumber harus berupa URL http/https yang valid.")
    if parsed.username or parsed.password:
        raise PipelineError("URL dengan kredensial tertanam tidak diizinkan.")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise PipelineError("Domain sumber tidak bisa ditemukan.") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise PipelineError("Alamat jaringan privat tidak boleh dipakai sebagai sumber URL.")
    return raw_url.strip()


def _download_source(source_url: str, job_dir: Path) -> Path:
    if importlib.util.find_spec("yt_dlp") is None:
        raise PipelineError("yt-dlp belum terpasang. Jalankan instalasi engine terlebih dahulu.")
    source_url = _validate_public_url(source_url)
    output_template = str(job_dir / "source.%(ext)s")
    ffmpeg = _media_executable("ffmpeg")
    _run(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "--no-playlist",
            "--no-progress",
            "--restrict-filenames",
            "--write-info-json",
            "--merge-output-format",
            "mp4",
            *(["--ffmpeg-location", str(Path(ffmpeg).parent)] if ffmpeg else []),
            "--max-filesize",
            os.getenv("CLIPFORGE_MAX_SOURCE_SIZE", "3G"),
            "-f",
            "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            "-o",
            output_template,
            "--",
            source_url,
        ],
        timeout=1800,
    )
    candidates = [
        path for path in job_dir.glob("source.*")
        if path.suffix not in {".json", ".part", ".ytdl"}
    ]
    if not candidates:
        raise PipelineError("Video sumber tidak ditemukan setelah proses download.")
    return max(candidates, key=lambda path: path.stat().st_size)


def _copy_import(source_path: str, job_dir: Path) -> Path:
    source = Path(source_path).expanduser().resolve()
    import_root = IMPORTS_DIR.resolve()
    try:
        source.relative_to(import_root)
    except ValueError as exc:
        raise PipelineError(f"File lokal harus diletakkan di {IMPORTS_DIR}") from exc
    if not source.is_file():
        raise PipelineError("File video lokal tidak ditemukan.")
    destination = job_dir / f"source{source.suffix.lower()}"
    shutil.copy2(source, destination)
    return destination


def _probe_duration(source: Path) -> float:
    output = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(source),
    ], timeout=60)
    try:
        duration = float(output.strip())
    except ValueError as exc:
        raise PipelineError("Durasi video tidak bisa dibaca.") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise PipelineError("Durasi video tidak valid.")
    max_minutes = float(os.getenv("CLIPFORGE_MAX_SOURCE_MINUTES", "240"))
    if duration > max_minutes * 60:
        raise PipelineError(f"Video melebihi batas {max_minutes:g} menit.")
    return duration


def cached_source(job_id: str, filename: str | None = None) -> Path:
    job_dir = (JOBS_DIR / job_id).resolve()
    if filename:
        if Path(filename).name != filename:
            raise PipelineError("Nama video sumber tersimpan tidak valid.")
        candidates = [job_dir / filename]
    else:
        # Older jobs did not store the filename. Sidecars are not video sources.
        candidates = [path for path in job_dir.glob("source.*") if path.suffix.lower() in {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi"}]
    if len(candidates) != 1:
        raise PipelineError("Video sumber tersimpan tidak ditemukan atau tidak dapat ditentukan. Buat clip baru dari link sumber.")
    source = candidates[0].resolve()
    try:
        source.relative_to(job_dir)
    except ValueError as exc:
        raise PipelineError("Path video sumber tersimpan tidak valid.") from exc
    if not source.is_file():
        raise PipelineError("Video sumber tersimpan sudah tidak tersedia. Buat clip baru dari link sumber.")
    return source


def validate_clip_bounds(start: float, end: float, source_duration: float) -> None:
    if not all(math.isfinite(value) for value in (start, end, source_duration)):
        raise ValueError("Waktu potong harus berupa angka yang valid.")
    if start < 0 or end > source_duration or end <= start:
        raise ValueError("Waktu potong harus berada di dalam video sumber, dengan akhir setelah mulai.")
    if not 10 <= round(end - start, 3) <= 120:
        raise ValueError("Durasi clip harus antara 10 dan 120 detik.")


def _extract_audio(source: Path, job_dir: Path) -> Path:
    audio = job_dir / "audio.wav"
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio),
    ], timeout=1200)
    return audio


def _transcribe(audio: Path) -> tuple[list[dict], str]:
    if importlib.util.find_spec("faster_whisper") is None:
        raise PipelineError("Whisper belum terpasang. Pasang requirements-engine.txt agar clip dipilih dari isi video.")
    from faster_whisper import WhisperModel  # type: ignore

    model_name = os.getenv("CLIPFORGE_WHISPER_MODEL", "small")
    device = os.getenv("CLIPFORGE_WHISPER_DEVICE", "cpu")
    compute_type = os.getenv("CLIPFORGE_WHISPER_COMPUTE", "int8" if device == "cpu" else "auto")
    try:
        model = WhisperModel(model_name, device=device, compute_type=compute_type)
        raw_segments, info = model.transcribe(
            str(audio), beam_size=5, vad_filter=True, word_timestamps=True,
        )
        # Inference is lazy: CUDA/library errors can also surface while iterating.
        segments = [
            {
                "start": float(item.start), "end": float(item.end), "text": item.text.strip(),
                "words": [
                    {"start": float(word.start), "end": float(word.end), "text": word.word.strip()}
                    for word in (item.words or []) if word.word.strip()
                ],
            }
            for item in raw_segments if item.text.strip()
        ]
    except (RuntimeError, OSError) as exc:
        detail = str(exc)
        if any(term in detail.lower() for term in ("cuda", "cublas", "cudnn")):
            raise PipelineError(
                "Transkripsi GPU tidak bisa berjalan karena runtime CUDA belum siap. "
                "Set CLIPFORGE_WHISPER_DEVICE=cpu dan CLIPFORGE_WHISPER_COMPUTE=int8, lalu restart engine."
            ) from exc
        raise PipelineError(f"Transkripsi gagal: {detail[:400]}") from exc
    return segments, getattr(info, "language", "auto")


def _provider_refine(candidates: list[Candidate], count: int, focus: str = "") -> tuple[list[Candidate], dict]:
    rankings, metadata = rank_highlights([item.as_dict() for item in candidates], count, focus=focus)
    if not rankings:
        return choose_non_overlapping(candidates, count), metadata

    by_id = {item.candidate_id: item for item in candidates}
    refined: list[Candidate] = []
    try:
        for choice in rankings:
            base = by_id.get(int(choice.get("candidateId", -1)))
            if not base or any(item.candidate_id == base.candidate_id for item in refined):
                raise ValueError("Kandidat model tidak cocok dengan transkrip.")
            score = float(choice.get("score", base.score))
            if not math.isfinite(score):
                raise ValueError("Skor model tidak valid.")
            refined.append(replace(
                base,
                score=max(1.0, min(99.0, score)),
                title=str(choice.get("title") or base.title)[:100],
                reason=str(choice.get("reason") or base.reason)[:180],
            ))
    except (TypeError, ValueError):
        metadata.update({
            "providerStatus": "fallback",
            "fallbackReason": "Ranking model berisi nilai yang tidak valid.",
        })
        return choose_non_overlapping(candidates, count), metadata

    # Model scores and heuristic scores have different scales. Mixing them can
    # replace the model's choice with an unselected local window.
    selected = choose_non_overlapping(refined, count)
    if not selected:
        metadata.update({
            "providerStatus": "fallback",
            "fallbackReason": "Ranking model tidak cocok dengan kandidat lokal.",
        })
        return choose_non_overlapping(candidates, count), metadata
    return selected, metadata


def _srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    secs, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{milliseconds:03}"


def _write_srt(segments: list[dict], start: float, end: float, destination: Path) -> bool:
    relevant = []
    for segment in segments:
        words = segment.get("words") or []
        if not words:
            seg_start = max(start, float(segment["start"]))
            seg_end = min(end, float(segment["end"]))
            text = str(segment["text"]).strip()
            if seg_end > seg_start and text:
                relevant.append((seg_start - start, seg_end - start, text))
            continue
        chunk: list[tuple[float, float, str]] = []
        for word in words:
            word_start = max(start, float(word["start"]))
            word_end = min(end, float(word["end"]))
            text = str(word["text"]).strip()
            if word_end <= word_start or not text:
                continue
            if chunk and (
                len(chunk) >= 6
                or len(" ".join([*(item[2] for item in chunk), text])) > 40
                or word_end - chunk[0][0] > 3.5
                or word_start - chunk[-1][1] > 0.7
            ):
                relevant.append((chunk[0][0] - start, chunk[-1][1] - start, " ".join(item[2] for item in chunk)))
                chunk = []
            chunk.append((word_start, word_end, text))
        if chunk:
            relevant.append((chunk[0][0] - start, chunk[-1][1] - start, " ".join(item[2] for item in chunk)))
    if not relevant:
        return False
    lines = []
    for index, (seg_start, seg_end, text) in enumerate(relevant, start=1):
        lines.extend([
            str(index),
            f"{_srt_timestamp(seg_start)} --> {_srt_timestamp(seg_end)}",
            text,
            "",
        ])
    destination.write_text("\n".join(lines), encoding="utf-8")
    return True


def _subtitle_filter(path: Path, width: int, height: int) -> str:
    # SRT's implicit ASS canvas makes pixel margins vary by aspect ratio.
    # Use an explicit canvas so captions stay readable in every output format.
    font_size = round(min(width, height) * 0.05)
    outline = max(2, round(font_size * 0.055))
    margin_x, margin_y = round(width * 0.07), round(height * 0.12)
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "ScaledBorderAndShadow: yes", "WrapStyle: 0", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,Arial,{font_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H00000000,-1,0,0,0,100,100,0,0,1,{outline},0,2,{margin_x},{margin_x},{margin_y},1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for block in path.read_text(encoding="utf-8").strip().split("\n\n"):
        cue = block.splitlines()
        cue_start, cue_end = cue[1].split(" --> ")
        text = r"\N".join(line.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}") for line in cue[2:])
        lines.append(f"Dialogue: 0,{cue_start.replace(',', '.')[:-1]},{cue_end.replace(',', '.')[:-1]},Default,,0,0,0,,{text}")
    ass = path.with_suffix(".ass")
    ass.write_text("\n".join(lines), encoding="utf-8")
    escaped = str(ass.resolve()).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    return f"subtitles='{escaped}'"


def _dimensions(ratio: str, resolution: str) -> tuple[int, int]:
    short = 720 if resolution == "720p" else 1080
    if ratio == "1:1":
        return short, short
    if ratio == "16:9":
        return (1280, 720) if short == 720 else (1920, 1080)
    return (720, 1280) if short == 720 else (1080, 1920)


def _render_clip(
    source: Path,
    destination: Path,
    candidate: Candidate,
    segments: list[dict],
    config: dict,
) -> None:
    ratio = str(config.get("ratio", "9:16"))
    resolution = str(config.get("resolution", "1080p"))
    frame_mode = str(config.get("frameMode", "Auto face")).lower()
    margin_percent = max(0, min(20, int(config.get("margin", 8))))
    captions = bool(config.get("captions", True))
    width, height = _dimensions(ratio, resolution)
    margin_px = int(min(width, height) * margin_percent / 100)
    available_w = max(160, width - margin_px * 2)
    available_h = max(160, height - margin_px * 2)
    srt = destination.with_suffix(".srt")
    has_subtitles = captions and _write_srt(segments, candidate.start, candidate.end, srt)
    filters = [_subtitle_filter(srt, width, height)] if has_subtitles else []
    mark = watermark_filter(destination, width, height, candidate.end - candidate.start, config.get("watermark"))
    if mark:
        filters.append(mark)
    subtitle = ",".join(filters)

    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{candidate.start:.3f}", "-t", f"{candidate.end - candidate.start:.3f}",
        "-i", str(source),
    ]
    if frame_mode == "blur bg":
        chain = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=24:8[bg];"
            f"[0:v]scale={available_w}:{available_h}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2"
        )
        if subtitle:
            chain += f",{subtitle}"
        chain += "[v]"
        command += ["-filter_complex", chain, "-map", "[v]", "-map", "0:a?"]
    elif frame_mode in {"fit", "auto face"} and margin_percent > 0:
        video_filter = (
            f"scale={available_w}:{available_h}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#0b0c0e"
        )
        if subtitle:
            video_filter += f",{subtitle}"
        command += ["-vf", video_filter, "-map", "0:v:0", "-map", "0:a?"]
    elif frame_mode == "fit":
        video_filter = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#0b0c0e"
        if subtitle:
            video_filter += f",{subtitle}"
        command += ["-vf", video_filter, "-map", "0:v:0", "-map", "0:a?"]
    else:
        video_filter = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
        if subtitle:
            video_filter += f",{subtitle}"
        command += ["-vf", video_filter, "-map", "0:v:0", "-map", "0:a?"]

    command += [
        "-c:v", "libx264", "-preset", os.getenv("CLIPFORGE_FFMPEG_PRESET", "veryfast"),
        "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart", str(destination),
    ]
    _run(command, timeout=1800)


def process_job(job_id: str, payload: dict, update: ProgressCallback) -> list[dict]:
    deps = dependency_status()
    if not deps["ffmpeg"] or not deps["ffprobe"]:
        raise PipelineError("FFmpeg dan FFprobe belum tersedia. Jalankan scripts/install-ffmpeg.ps1 atau pasang di PATH.")

    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    update(5, "Mengambil video dari sumber", {
        "dependencies": deps,
        "sourceUrl": str(payload.get("sourceUrl", "")).strip(),
        "focus": str(payload.get("focus", "")).strip(),
        "render": {key: payload.get(key, default) for key, default in (
            ("ratio", "9:16"), ("resolution", "1080p"), ("frameMode", "Auto face"), ("margin", 8), ("captions", True), ("watermark", normalize_watermark(payload.get("watermark"))),
        )},
    })
    source_url = str(payload.get("sourceUrl", "")).strip()
    source_path = str(payload.get("sourcePath", "")).strip()
    source = _download_source(source_url, job_dir) if source_url else _copy_import(source_path, job_dir)

    update(20, "Membaca metadata video", None)
    duration = _probe_duration(source)
    source_metadata = {
        "sourceTitle": source.stem if source_url else Path(source_path).stem,
        "duration": duration,
        "sourceFile": source.name,
    }
    info_file = job_dir / "source.info.json"
    if info_file.is_file():
        info = json.loads(info_file.read_text(encoding="utf-8"))
        source_metadata.update({
            "sourceTitle": str(info.get("title") or source.stem),
            "sourceAuthor": str(info.get("channel") or info.get("uploader") or ""),
        })
    update(24, "Menyiapkan audio", source_metadata)
    audio = _extract_audio(source, job_dir)

    update(34, "Mentranskripsi audio dengan Whisper", {"duration": duration})
    segments, language = _transcribe(audio)
    (job_dir / "transcript.json").write_text(
        json.dumps({"language": language, "segments": segments}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    count = max(1, min(12, int(payload.get("clipCount", 4))))
    min_duration = min(duration, max(10.0, float(payload.get("minDuration", 24))))
    max_duration = min(duration, max(min_duration, min(120.0, float(payload.get("maxDuration", 58)))))
    if not segments:
        raise PipelineError("Tidak ada ucapan yang terbaca di video ini. Coba video dengan suara yang lebih jelas.")
    update(50, "Meranking kandidat highlight", {"transcriptSegments": len(segments), "language": language})
    focus = str(payload.get("focus", "")).strip()
    candidates = build_candidates(segments, min_duration, max_duration, limit=max(18, count * 5), source_duration=duration, focus=focus)
    if candidates:
        selected, provider_metadata = _provider_refine(candidates, count, focus=focus)
    else:
        if focus:
            raise PipelineError("Tidak ada momen dengan kata kunci itu dalam durasi yang dipilih. Coba kata lain, kosongkan kata kunci, atau ubah durasi clip.")
        raise PipelineError("Belum ada bagian dengan ucapan utuh dalam durasi yang dipilih. Coba rentang durasi clip yang lain.")
    update(54, "Ranking highlight selesai", provider_metadata)
    if not selected:
        raise PipelineError("Tidak ada kandidat clip yang bisa dipilih dari transkrip video.")

    clips = []
    for index, candidate in enumerate(selected, start=1):
        progress = 56 + round(index / max(1, len(selected)) * 38)
        update(progress, f"Merender klip {index} dari {len(selected)}", None)
        filename = f"clip-{index:02}.mp4"
        destination = job_dir / filename
        _render_clip(source, destination, candidate, segments, payload)
        clips.append({
            "id": index,
            "label": f"MOMEN {index:02}",
            "title": candidate.title,
            "hook": candidate.hook,
            "transcript": candidate.text,
            "duration": round(candidate.end - candidate.start, 2),
            "start": round(candidate.start, 2),
            "end": round(candidate.end, 2),
            "score": normalize_score(candidate.score),
            "reason": candidate.reason,
            "mediaUrl": f"/media/{job_id}/{filename}",
            "subtitleUrl": f"/media/{job_id}/clip-{index:02}.srt" if destination.with_suffix(".srt").exists() else None,
        })

    update(98, "Menyimpan hasil render", {"language": language, "duration": duration})
    return clips


def process_clip_edit(
    job_id: str,
    clip: dict,
    edit_id: str,
    start: float,
    end: float,
    config: dict,
    source_filename: str | None = None,
) -> dict:
    source = cached_source(job_id, source_filename)
    validate_clip_bounds(start, end, _probe_duration(source))
    try:
        transcript = json.loads((JOBS_DIR / job_id / "transcript.json").read_text(encoding="utf-8"))
        segments = transcript["segments"]
        if not isinstance(segments, list):
            raise ValueError()
    except (OSError, ValueError, KeyError) as exc:
        raise PipelineError("Transkrip tersimpan tidak bisa dibaca. Buat clip baru dari link sumber.") from exc

    texts = []
    for segment in segments:
        if float(segment["end"]) <= start or float(segment["start"]) >= end:
            continue
        words = segment.get("words") or []
        if words:
            texts.extend(str(word["text"]).strip() for word in words if min(end, float(word["end"])) > max(start, float(word["start"])))
        elif float(segment["start"]) < start or float(segment["end"]) > end:
            raise PipelineError("Hasil lama belum memiliki waktu tiap kata. Gunakan batas segmen ucapan atau buat clip baru sebelum menyunting.")
        else:
            texts.append(str(segment["text"]).strip())
    text = " ".join(value for value in texts if value)
    candidate = Candidate(int(clip["id"]), start, end, text, 0, clip["title"], " ".join(text.split()[:25]), "Waktu clip disesuaikan secara manual.")
    filename = f"clip-{clip['id']:02}-edit-{edit_id}.mp4"
    destination = JOBS_DIR / job_id / filename
    _render_clip(source, destination, candidate, segments, config)
    if abs(_probe_duration(destination) - (end - start)) > 0.5:
        raise PipelineError("Durasi hasil render tidak sesuai waktu potong. Hasil sebelumnya tetap tersedia.")
    return {
        **clip,
        "start": round(start, 3),
        "end": round(end, 3),
        "duration": round(end - start, 3),
        "originalStart": clip.get("originalStart", clip["start"]),
        "originalEnd": clip.get("originalEnd", clip["end"]),
        "transcript": text,
        "hook": candidate.hook,
        "reason": candidate.reason,
        "score": None,
        "edited": True,
        "mediaUrl": f"/media/{job_id}/{filename}",
        "subtitleUrl": f"/media/{job_id}/{destination.with_suffix('.srt').name}" if destination.with_suffix(".srt").is_file() else None,
    }


def process_source_preview(job_id: str, preview_id: str, start: float, end: float, source_filename: str | None = None) -> dict:
    source = cached_source(job_id, source_filename)
    duration = _probe_duration(source)
    validate_clip_bounds(start, end, duration)
    window_start, window_end = max(0, start - 8), min(duration, end + 8)
    filename = f"source-preview-{preview_id}.mp4"
    destination = JOBS_DIR / job_id / filename
    # AV1/Opus downloads are not playable in every browser. Convert a small
    # context window, retaining original source timestamps and framing.
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{window_start:.3f}", "-t", f"{window_end - window_start:.3f}", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?",
        "-vf", "scale=960:540:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(destination),
    ], timeout=600)
    if abs(_probe_duration(destination) - (window_end - window_start)) > 0.5:
        raise PipelineError("Preview sumber tidak sesuai rentang waktu. Coba muat preview lagi.")
    return {"start": window_start, "end": window_end, "mediaUrl": f"/media/{job_id}/{filename}"}
