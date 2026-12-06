from __future__ import annotations

import json
import copy
import html
import math
import mimetypes
import os
import re
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from .pipeline import (
    IMPORTS_DIR, JOBS_DIR, PipelineError, cached_source, dependency_status,
    process_clip_edit, process_job, process_source_preview, validate_clip_bounds,
)
from .provider import (
    ProviderConfigError,
    ProviderError,
    public_config,
    save_config,
    test_provider,
)
from .social import SocialError, SocialService
from .publishing import PublishingService
from .watermark import normalize_watermark


HOST = os.getenv("CLIPFORGE_ENGINE_HOST", "127.0.0.1")
PORT = int(os.getenv("CLIPFORGE_ENGINE_PORT", "8788"))
MAX_BODY_BYTES = 128 * 1024
WORKERS = max(1, min(4, int(os.getenv("CLIPFORGE_ENGINE_WORKERS", "1"))))
ALLOWED_ORIGINS = {
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://terminal.local:4173",
}

JOBS_DIR.mkdir(parents=True, exist_ok=True)
IMPORTS_DIR.mkdir(parents=True, exist_ok=True)
JOBS: dict[str, dict] = {}
LOCK = threading.RLock()
EXECUTOR = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="clipforge")


def clip_snapshot(job_id: str, clip_id: int) -> tuple[dict, dict]:
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("status") != "completed":
            raise SocialError("Pilih hasil video yang sudah selesai.")
        if job.get("clipEdit", {}).get("status") in {"queued", "processing"}:
            raise SocialError("Tunggu perubahan waktu clip selesai sebelum menyiapkan preview.")
        clip = next((item for item in job.get("clips", []) if item["id"] == clip_id), None)
        if not clip:
            raise SocialError("Clip tidak ditemukan.")
        return copy.deepcopy({"id": job_id, "metadata": public_job(job)["metadata"]}), copy.deepcopy(clip)


SOCIAL: SocialService | None = None
PUBLISHING: PublishingService | None = None


def social_services() -> tuple[SocialService, PublishingService]:
    if SOCIAL is None or PUBLISHING is None:
        raise SocialError("Layanan posting belum aktif. Restart engine setelah pembaruan.")
    return SOCIAL, PUBLISHING


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def job_path(job_id: str) -> Path:
    return JOBS_DIR / job_id / "job.json"


def save_job(job: dict) -> None:
    target = job_path(job["id"])
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)


def load_jobs() -> None:
    for target in JOBS_DIR.glob("*/job.json"):
        try:
            job = json.loads(target.read_text(encoding="utf-8"))
            if job.get("status") in {"queued", "processing"}:
                job["status"] = "interrupted"
                job["error"] = "Engine berhenti sebelum job selesai. Buat job baru untuk mencoba lagi."
                job["updatedAt"] = now_iso()
                save_job(job)
            for field in ("clipEdit", "editorPreview"):
                edit = job.get(field)
                if edit and edit.get("status") in {"queued", "processing"}:
                    edit.update({
                        "status": "interrupted",
                        "stage": "Proses penyuntingan terhenti",
                        "error": "Engine berhenti saat penyuntingan. Hasil sebelumnya tetap tersedia; coba lagi.",
                        "updatedAt": now_iso(),
                    })
                    job["updatedAt"] = now_iso()
                    save_job(job)
            JOBS[str(job["id"])] = job
        except (OSError, ValueError, KeyError):
            continue


def public_job(job: dict) -> dict:
    public = {key: value for key, value in job.items() if key != "payload"}
    payload = job.get("payload", {})
    metadata = dict(job.get("metadata", {}))
    metadata.setdefault("sourceUrl", str(payload.get("sourceUrl", "")))
    metadata.setdefault("focus", str(payload.get("focus", "")))
    metadata.setdefault("selection", {
        "clipCount": payload.get("clipCount", 4),
        "minDuration": payload.get("minDuration", 24),
        "maxDuration": payload.get("maxDuration", 58),
    })
    metadata.setdefault("render", {
        "ratio": payload.get("ratio", "9:16"),
        "resolution": payload.get("resolution", "1080p"),
        "frameMode": payload.get("frameMode", "Auto face"),
        "margin": payload.get("margin", 8),
        "captions": payload.get("captions", True),
        "watermark": normalize_watermark(payload.get("watermark")),
    })
    if job.get("status") == "completed":
        try:
            source = cached_source(job["id"], metadata.get("sourceFile"))
            if not (JOBS_DIR / job["id"] / "transcript.json").is_file():
                raise PipelineError("Transkrip tersimpan sudah tidak tersedia. Buat clip baru dari link sumber.")
            metadata["sourceMediaUrl"] = f"/media/{job['id']}/{source.name}"
            metadata["editAvailable"] = True
        except PipelineError as exc:
            metadata["editAvailable"] = False
            metadata["editUnavailableReason"] = str(exc)
    for field in ("clipEdit", "editorPreview"):
        if field in job:
            public[field] = dict(job[field])
    public["metadata"] = metadata
    return public


def update_job(job_id: str, progress: int, stage: str, metadata: dict | None = None) -> None:
    with LOCK:
        job = JOBS[job_id]
        job["progress"] = max(0, min(100, int(progress)))
        job["stage"] = stage
        job["status"] = "processing"
        job["updatedAt"] = now_iso()
        if metadata:
            job.setdefault("metadata", {}).update(metadata)
        save_job(job)


def run_job(job_id: str, payload: dict) -> None:
    try:
        clips = process_job(
            job_id,
            payload,
            lambda progress, stage, metadata=None: update_job(job_id, progress, stage, metadata),
        )
        with LOCK:
            job = JOBS[job_id]
            job.update({
                "status": "completed",
                "progress": 100,
                "stage": "Clip siap ditinjau dan diunduh",
                "clips": clips,
                "updatedAt": now_iso(),
            })
            save_job(job)
    except (PipelineError, ValueError) as exc:
        with LOCK:
            job = JOBS[job_id]
            job.update({"status": "failed", "error": str(exc), "updatedAt": now_iso()})
            save_job(job)
    except Exception as exc:  # pragma: no cover - last-resort job isolation
        traceback.print_exc()
        with LOCK:
            job = JOBS[job_id]
            job.update({
                "status": "failed",
                "error": f"Engine gagal memproses video: {type(exc).__name__}",
                "updatedAt": now_iso(),
            })
            save_job(job)


def run_clip_edit(job_id: str, edit_id: str) -> None:
    with LOCK:
        job = JOBS[job_id]
        edit = job["clipEdit"]
        clip = next(item for item in job["clips"] if item["id"] == edit["clipId"])
        config = dict(public_job(job)["metadata"]["render"])
        source_filename = job.get("metadata", {}).get("sourceFile")
        edit.update({"status": "processing", "stage": "Merender perubahan clip", "updatedAt": now_iso()})
        job["updatedAt"] = now_iso()
        save_job(job)
    try:
        rendered = process_clip_edit(job_id, clip, edit_id, edit["start"], edit["end"], config, source_filename)
    except (PipelineError, ValueError) as exc:
        error = str(exc)
    except Exception as exc:  # pragma: no cover - keep the previous render usable
        traceback.print_exc()
        error = f"Render ulang gagal: {type(exc).__name__}. Hasil sebelumnya tetap tersedia."
    else:
        with LOCK:
            job["clips"] = [rendered if item["id"] == rendered["id"] else item for item in job["clips"]]
            edit.update({"status": "completed", "stage": "Perubahan clip tersimpan", "error": None, "updatedAt": now_iso()})
            job["updatedAt"] = now_iso()
            save_job(job)
        return
    with LOCK:
        edit.update({"status": "failed", "stage": "Render ulang gagal", "error": error, "updatedAt": now_iso()})
        job["updatedAt"] = now_iso()
        save_job(job)


def run_source_preview(job_id: str) -> None:
    with LOCK:
        job = JOBS[job_id]
        preview = job["editorPreview"]
        source_filename = job.get("metadata", {}).get("sourceFile")
        preview.update({"status": "processing", "stage": "Menyiapkan preview video sumber"})
        save_job(job)
    try:
        result = process_source_preview(job_id, preview["id"], preview["requestedStart"], preview["requestedEnd"], source_filename)
    except (PipelineError, ValueError) as exc:
        error = str(exc)
    except Exception as exc:  # pragma: no cover - preview failure must not affect clips
        traceback.print_exc()
        error = f"Preview sumber gagal dibuat: {type(exc).__name__}. Coba muat preview lagi."
    else:
        with LOCK:
            preview.update({**result, "status": "completed", "stage": "Preview sumber siap", "error": None})
            save_job(job)
        return
    with LOCK:
        preview.update({"status": "failed", "stage": "Preview sumber gagal dibuat", "error": error})
        save_job(job)


class ClipForgeHandler(BaseHTTPRequestHandler):
    server_version = "ClipForgeEngine/2.0"

    def log_message(self, message: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {message % args}")

    def log_request(self, code="-", size="-") -> None:
        # OAuth callback query strings contain one-time codes; never log them.
        self.log_message('"%s %s" %s %s', self.command, urlparse(self.path).path, code, size)

    def _social_allowed(self) -> bool:
        host = urlparse("//" + self.headers.get("Host", "")).hostname
        origin = self.headers.get("Origin")
        if host not in {"127.0.0.1", "localhost", "::1"} or HOST not in {"127.0.0.1", "localhost", "::1"} or origin and origin not in ALLOWED_ORIGINS:
            self._json({"error": "Koneksi akun dan posting hanya tersedia dari workspace lokal."}, HTTPStatus.FORBIDDEN)
            return False
        if self.command == "POST" and self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            self._json({"error": "Permintaan posting harus menggunakan JSON."}, HTTPStatus.BAD_REQUEST)
            return False
        return True

    def _origin(self) -> str | None:
        origin = self.headers.get("Origin")
        return origin if origin in ALLOWED_ORIGINS else None

    def _send_headers(self, status: int, content_type: str, length: int | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        origin = self._origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        if length is not None:
            self.send_header("Content-Length", str(length))

    def _json(self, payload: dict | list, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_headers(status, "application/json; charset=utf-8", len(body))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Content-Length tidak valid.") from exc
        if length <= 0 or length > MAX_BODY_BYTES:
            raise ValueError("Payload kosong atau terlalu besar.")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Body harus berupa JSON valid.") from exc
        if not isinstance(payload, dict):
            raise ValueError("Body JSON harus berupa object.")
        return payload

    def do_OPTIONS(self) -> None:
        self._send_headers(HTTPStatus.NO_CONTENT, "text/plain", 0)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith(("/api/social", "/api/publications")):
            if not self._social_allowed():
                return
            try:
                accounts, publishing = social_services()
                callback = re.fullmatch(r"/api/social/callback/(youtube|tiktok)", parsed.path)
                if callback:
                    try:
                        accounts.callback(callback.group(1), parse_qs(parsed.query))
                        message = "Akun terhubung. Kembali ke ClipForge untuk menyiapkan posting."
                        status = HTTPStatus.OK
                    except (SocialError, KeyError) as exc:
                        message, status = str(exc), HTTPStatus.BAD_REQUEST
                    body = ("<!doctype html><html lang='id'><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
                            "<title>Koneksi akun ClipForge</title><body style='font:16px Segoe UI,sans-serif;padding:40px;max-width:600px'>"
                            f"<h1>Koneksi akun</h1><p>{html.escape(message)}</p><a href='http://127.0.0.1:5173/'>Kembali ke ClipForge</a></body></html>").encode()
                    self._send_headers(status, "text/html; charset=utf-8", len(body))
                    self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/api/social":
                    self._json(accounts.public())
                    return
                creator = re.fullmatch(r"/api/social/accounts/([a-f0-9-]{36})/creator", parsed.path)
                if creator:
                    self._json(accounts.creator(creator.group(1)))
                    return
                if parsed.path == "/api/publications":
                    self._json(publishing.list())
                    return
                record = re.fullmatch(r"/api/publications/([a-f0-9-]{36})", parsed.path)
                if record:
                    self._json(publishing.get(record.group(1)))
                    return
            except (SocialError, ValueError, OSError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._json({"error": "Endpoint tidak ditemukan."}, HTTPStatus.NOT_FOUND)
            return
        if parsed.path == "/api/health":
            self._json({
                "ok": True,
                "service": "clipforge-engine",
                "version": "2.0.0",
                "workers": WORKERS,
                "dependencies": dependency_status(),
                "provider": public_config(),
            })
            return
        if parsed.path == "/api/provider":
            self._json(public_config())
            return
        if parsed.path == "/api/jobs":
            with LOCK:
                jobs = sorted(JOBS.values(), key=lambda item: item.get("createdAt", ""), reverse=True)
                safe_jobs = [public_job(job) for job in jobs[:50]]
            self._json({"jobs": safe_jobs})
            return
        match = re.fullmatch(r"/api/jobs/([a-f0-9-]{36})", parsed.path)
        if match:
            with LOCK:
                job = JOBS.get(match.group(1))
                safe_job = public_job(job) if job else None
            if not safe_job:
                self._json({"error": "Job tidak ditemukan."}, HTTPStatus.NOT_FOUND)
            else:
                self._json(safe_job)
            return
        media_match = re.fullmatch(r"/media/([a-f0-9-]{36})/([^/]+)", unquote(parsed.path))
        if media_match:
            self._serve_media(media_match.group(1), media_match.group(2))
            return
        self._json({"error": "Endpoint tidak ditemukan."}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith(("/api/social", "/api/publications")):
            if not self._social_allowed():
                return
            try:
                accounts, publishing = social_services()
                payload = self._read_json()
                app = re.fullmatch(r"/api/social/apps/(youtube|tiktok)", parsed.path)
                authorize = re.fullmatch(r"/api/social/authorize/(youtube|tiktok)", parsed.path)
                disconnect = re.fullmatch(r"/api/social/accounts/([a-f0-9-]{36})/disconnect", parsed.path)
                action = re.fullmatch(r"/api/publications/([a-f0-9-]{36})/(queue|cancel|check)", parsed.path)
                if app:
                    self._json(accounts.save_app(app.group(1), payload))
                elif authorize:
                    self._json(accounts.authorize(authorize.group(1)))
                elif disconnect:
                    account_id = disconnect.group(1)
                    with publishing.lock:
                        if any(row.get("accountId") == account_id and row["status"] in {"scheduled", "publishing", "processing"} for row in publishing.records.values()):
                            raise SocialError("Batalkan jadwal akun ini dan tunggu unggahan selesai sebelum memutuskan koneksi.")
                        self._json(accounts.disconnect(account_id))
                elif parsed.path == "/api/publications/prepare":
                    self._json(publishing.prepare(payload), HTTPStatus.ACCEPTED)
                elif action:
                    method = {"queue": publishing.queue, "cancel": publishing.cancel, "check": publishing.check}[action.group(2)]
                    result = method(action.group(1), payload) if action.group(2) == "queue" else method(action.group(1))
                    self._json(result, HTTPStatus.ACCEPTED if action.group(2) == "queue" else HTTPStatus.OK)
                else:
                    self._json({"error": "Endpoint tidak ditemukan."}, HTTPStatus.NOT_FOUND)
            except (SocialError, ValueError, OSError, PipelineError, KeyError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/provider":
            try:
                self._json(save_config(self._read_json()))
            except ProviderConfigError as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/provider/test":
            try:
                self._json(test_provider(self._read_json()))
            except ProviderConfigError as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except ProviderError as exc:
                self._json({"error": str(exc), "code": exc.code}, HTTPStatus.BAD_GATEWAY)
            return
        trim_match = re.fullmatch(r"/api/jobs/([a-f0-9-]{36})/clips/([1-9]\d*)/trim", parsed.path)
        if trim_match:
            self._queue_clip_edit(trim_match.group(1), int(trim_match.group(2)))
            return
        preview_match = re.fullmatch(r"/api/jobs/([a-f0-9-]{36})/editor-preview", parsed.path)
        if preview_match:
            self._queue_source_preview(preview_match.group(1))
            return
        if parsed.path != "/api/jobs":
            self._json({"error": "Endpoint tidak ditemukan."}, HTTPStatus.NOT_FOUND)
            return
        try:
            payload = self._read_json()
            payload["watermark"] = normalize_watermark(payload.get("watermark"))
            focus = payload.get("focus", "")
            if not isinstance(focus, str) or len(focus) > 160:
                raise ValueError("Kata kunci topik harus berupa teks, maksimal 160 karakter.")
            payload["focus"] = focus.strip()
            if payload["focus"] and not re.search(r"[^\W_]", focus):
                raise ValueError("Masukkan kata kunci topik berupa kata, bukan hanya tanda baca.")
            if not str(payload.get("sourceUrl", "")).strip() and not str(payload.get("sourcePath", "")).strip():
                raise ValueError("sourceUrl atau sourcePath wajib diisi.")
            clip_count = int(payload.get("clipCount", 4))
            if clip_count < 1 or clip_count > 12:
                raise ValueError("clipCount harus antara 1 dan 12.")
            min_duration = float(payload.get("minDuration", 24))
            max_duration = float(payload.get("maxDuration", 58))
            if not (math.isfinite(min_duration) and math.isfinite(max_duration) and 10 <= min_duration <= max_duration <= 120):
                raise ValueError("Durasi clip harus antara 10 dan 120 detik, dengan minimum tidak melebihi maksimum.")
        except (ValueError, TypeError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        job_id = str(uuid.uuid4())
        created_at = now_iso()
        job = {
            "id": job_id,
            "status": "queued",
            "progress": 0,
            "stage": "Menunggu worker",
            "createdAt": created_at,
            "updatedAt": created_at,
            "payload": payload,
            "clips": [],
            "error": None,
        }
        with LOCK:
            JOBS[job_id] = job
            save_job(job)
        EXECUTOR.submit(run_job, job_id, payload)
        self._json({"id": job_id, "status": "queued", "progress": 0}, HTTPStatus.ACCEPTED)

    def _queue_clip_edit(self, job_id: str, clip_id: int) -> None:
        try:
            payload = self._read_json()
            if any(isinstance(payload.get(key), bool) or not isinstance(payload.get(key), (int, float)) for key in ("start", "end")):
                raise ValueError("Waktu mulai dan akhir harus berupa angka dalam detik.")
            start, end = round(float(payload["start"]), 3), round(float(payload["end"]), 3)
            with LOCK:
                job = JOBS.get(job_id)
                if not job:
                    self._json({"error": "Job tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                if job.get("status") != "completed":
                    self._json({"error": "Tunggu proses video selesai sebelum menyunting clip."}, HTTPStatus.CONFLICT)
                    return
                clip = next((item for item in job.get("clips", []) if item["id"] == clip_id), None)
                if not clip:
                    self._json({"error": "Clip tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                if job.get("clipEdit", {}).get("status") in {"queued", "processing"}:
                    self._json({"error": "Ada perubahan clip yang masih dirender. Tunggu sampai selesai."}, HTTPStatus.CONFLICT)
                    return
                validate_clip_bounds(start, end, float(job.get("metadata", {}).get("duration", 0)))
                if abs(start - clip["start"]) < 0.0005 and abs(end - clip["end"]) < 0.0005:
                    raise ValueError("Waktu clip belum berubah.")
                cached_source(job_id, job.get("metadata", {}).get("sourceFile"))
                if not (JOBS_DIR / job_id / "transcript.json").is_file():
                    raise PipelineError("Transkrip tersimpan sudah tidak tersedia. Buat clip baru dari link sumber.")
                edit_id = uuid.uuid4().hex
                created_at = now_iso()
                job["clipEdit"] = {
                    "id": edit_id, "clipId": clip_id, "start": start, "end": end,
                    "status": "queued", "stage": "Menunggu render ulang", "error": None,
                    "createdAt": created_at, "updatedAt": created_at,
                }
                job["updatedAt"] = created_at
                save_job(job)
                response = public_job(job)
        except (ValueError, TypeError, OverflowError, PipelineError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        EXECUTOR.submit(run_clip_edit, job_id, edit_id)
        self._json(response, HTTPStatus.ACCEPTED)

    def _queue_source_preview(self, job_id: str) -> None:
        try:
            payload = self._read_json()
            if any(isinstance(payload.get(key), bool) or not isinstance(payload.get(key), (int, float)) for key in ("start", "end")):
                raise ValueError("Waktu mulai dan akhir harus berupa angka dalam detik.")
            start, end = round(float(payload["start"]), 3), round(float(payload["end"]), 3)
            with LOCK:
                job = JOBS.get(job_id)
                if not job:
                    self._json({"error": "Job tidak ditemukan."}, HTTPStatus.NOT_FOUND)
                    return
                if job.get("status") != "completed":
                    self._json({"error": "Tunggu proses video selesai sebelum membuka editor."}, HTTPStatus.CONFLICT)
                    return
                duration = float(job.get("metadata", {}).get("duration", 0))
                validate_clip_bounds(start, end, duration)
                cached_source(job_id, job.get("metadata", {}).get("sourceFile"))
                previous = job.get("editorPreview")
                if previous and previous["start"] <= start and previous["end"] >= end:
                    if previous["status"] in {"queued", "processing"}:
                        self._json(dict(previous), HTTPStatus.ACCEPTED)
                        return
                    if previous["status"] == "completed" and (JOBS_DIR / job_id / Path(previous["mediaUrl"]).name).is_file():
                        self._json(dict(previous))
                        return
                if previous and previous["status"] in {"queued", "processing"}:
                    self._json({"error": "Preview lain masih disiapkan. Tunggu sebentar, lalu muat bagian ini lagi."}, HTTPStatus.CONFLICT)
                    return
                preview = {
                    "id": uuid.uuid4().hex, "status": "queued", "stage": "Menunggu preview video sumber",
                    "requestedStart": start, "requestedEnd": end,
                    "start": max(0, start - 8), "end": min(duration, end + 8), "error": None,
                }
                job["editorPreview"] = preview
                save_job(job)
        except (ValueError, TypeError, OverflowError, PipelineError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        EXECUTOR.submit(run_source_preview, job_id)
        self._json(dict(preview), HTTPStatus.ACCEPTED)

    def _serve_media(self, job_id: str, filename: str) -> None:
        if Path(filename).name != filename:
            self._json({"error": "Nama file tidak valid."}, HTTPStatus.BAD_REQUEST)
            return
        target = (JOBS_DIR / job_id / filename).resolve()
        job_root = (JOBS_DIR / job_id).resolve()
        try:
            target.relative_to(job_root)
        except ValueError:
            self._json({"error": "Path media tidak valid."}, HTTPStatus.BAD_REQUEST)
            return
        if not target.is_file():
            self._json({"error": "Media tidak ditemukan."}, HTTPStatus.NOT_FOUND)
            return

        size = target.stat().st_size
        start, end = 0, size - 1
        status = HTTPStatus.OK
        range_header = self.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match:
                self._json({"error": "Range tidak valid."}, HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return
            if not match.group(1) and match.group(2):
                suffix_length = int(match.group(2))
                start = max(0, size - suffix_length)
                end = size - 1
            else:
                if match.group(1):
                    start = int(match.group(1))
                if match.group(2):
                    end = min(size - 1, int(match.group(2)))
            if start > end or start >= size:
                self._json({"error": "Range di luar file."}, HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return
            status = HTTPStatus.PARTIAL_CONTENT

        length = end - start + 1
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self._send_headers(status, content_type, length)
        self.send_header("Accept-Ranges", "bytes")
        if parse_qs(urlparse(self.path).query).get("download") == ["1"]:
            download_name = re.sub(r"-edit-[a-f0-9]{32}(?=\.(?:mp4|srt)$)", "", target.name)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download_name)}")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with target.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    # Seeking or closing a video cancels its previous range.
                    return
                remaining -= len(chunk)


def main() -> None:
    global SOCIAL, PUBLISHING
    SOCIAL = SocialService(JOBS_DIR.parent, PORT)
    PUBLISHING = PublishingService(JOBS_DIR.parent, SOCIAL, clip_snapshot, EXECUTOR)
    PUBLISHING.acquire_scheduler()
    load_jobs()
    PUBLISHING.load()
    server = ThreadingHTTPServer((HOST, PORT), ClipForgeHandler)
    PUBLISHING.start()
    print(f"ClipForge engine ready on http://{HOST}:{PORT}")
    print(f"Imports folder: {IMPORTS_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping ClipForge engine...")
    finally:
        PUBLISHING.close()
        server.server_close()
        EXECUTOR.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()
