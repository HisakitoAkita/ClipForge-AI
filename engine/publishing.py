from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import pipeline, social
from .scoring import Candidate
from .watermark import normalize_watermark


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def post_metadata(platform: str, payload: dict, creator: dict, duration: float) -> dict:
    if payload.get("consent") is not True:
        raise social.SocialError("Setujui unggahan clip ini ke akun yang dipilih sebelum melanjutkan.")
    description, raw_tags = payload.get("description", ""), payload.get("hashtags", "")
    if not isinstance(description, str) or not isinstance(raw_tags, str):
        raise social.SocialError("Deskripsi dan hashtag harus berupa teks.")
    tags = []
    for value in raw_tags.replace(",", " ").split():
        tag = value.lstrip("#")
        if not tag or not all(char.isalnum() or char == "_" for char in tag):
            raise social.SocialError("Hashtag hanya boleh berisi huruf, angka, atau garis bawah; pisahkan dengan spasi.")
        normalized = "#" + tag
        if normalized not in tags:
            tags.append(normalized)
    caption = "\n\n".join(value for value in (description.strip(), " ".join(tags)) if value)
    if any(ord(char) < 32 and char not in "\n\t\r" for char in caption):
        raise social.SocialError("Deskripsi memuat karakter kontrol yang tidak valid.")
    privacy = payload.get("privacy")
    if privacy not in creator["privacyOptions"]:
        raise social.SocialError("Pilih privasi yang diizinkan akun. Aplikasi yang belum diaudit hanya dapat mengunggah secara privat.")
    if duration > float(creator["maxDuration"]) + 0.1:
        raise social.SocialError("Durasi clip melebihi batas posting akun tujuan.")
    result = {"description": description.strip(), "hashtags": " ".join(tags), "caption": caption, "privacy": privacy}
    if platform == "youtube":
        title = payload.get("title", "")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100 or "<" in title or ">" in title:
            raise social.SocialError("Judul YouTube wajib diisi, maksimal 100 karakter, tanpa < atau >.")
        if len(caption.encode("utf-8")) > 5000 or "<" in caption or ">" in caption:
            raise social.SocialError("Deskripsi dan hashtag YouTube maksimal 5.000 byte, tanpa < atau >.")
        if not isinstance(payload.get("madeForKids"), bool) or not isinstance(payload.get("synthetic", False), bool):
            raise social.SocialError("Pilih apakah video dibuat untuk anak-anak.")
        result.update({"title": title.strip(), "madeForKids": payload["madeForKids"], "synthetic": payload.get("synthetic", False)})
    else:
        if len(caption.encode("utf-16-le")) // 2 > 2200:
            raise social.SocialError("Caption dan hashtag TikTok maksimal 2.200 karakter UTF-16.")
        if payload.get("musicConsent") is not True:
            raise social.SocialError("Setujui konfirmasi penggunaan musik TikTok sebelum melanjutkan.")
        for key in ("allowComment", "allowDuet", "allowStitch", "ownBrand", "brandedContent", "synthetic"):
            if not isinstance(payload.get(key, False), bool):
                raise social.SocialError("Pengaturan posting TikTok tidak valid.")
            result[key] = payload.get(key, False)
        for flag, disabled in (("allowComment", "commentDisabled"), ("allowDuet", "duetDisabled"), ("allowStitch", "stitchDisabled")):
            if result[flag] and creator.get(disabled, False):
                raise social.SocialError("Interaksi yang dipilih sudah dinonaktifkan di pengaturan akun TikTok.")
        if result["brandedContent"] and privacy == "SELF_ONLY":
            raise social.SocialError("Konten berbayar TikTok tidak dapat diposting privat.")
        if result["brandedContent"] and payload.get("brandConsent") is not True:
            raise social.SocialError("Setujui kebijakan konten bermerek TikTok.")
    return result


class PublishingService:
    def __init__(self, data_dir: Path, accounts: social.SocialService, clip_snapshot: Callable[[str, int], tuple[dict, dict]], executor):
        self.root = data_dir / "publications"
        self.accounts = accounts
        self.clip_snapshot = clip_snapshot
        self.executor = executor
        self.lock = threading.RLock()
        self.records: dict[str, dict] = {}
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.lease = None

    def acquire_scheduler(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        handle = (self.root / ".scheduler.lock").open("a+b")
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise social.SocialError("Engine lain sedang menggunakan antrean posting ini. Tutup engine tersebut sebelum membuka engine kedua.") from exc
        self.lease = handle

    def release_scheduler(self) -> None:
        if self.lease:
            self.lease.close()
            self.lease = None

    def close(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)
        if not self.thread or not self.thread.is_alive():
            self.release_scheduler()

    def _save(self, record: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{record['id']}.json"
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)

    def _change(self, record: dict, **changes) -> None:
        with self.lock:
            record.update(changes, updatedAt=now_iso())
            self._save(record)

    def load(self) -> None:
        for path in self.root.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if path.stem != record.get("id"):
                raise social.SocialError("Antrean posting tidak valid; pulihkan data sebelum mengirim clip.")
            if record["status"] == "preparing":
                record.update(status="failed", error="Engine berhenti saat menyiapkan video. Siapkan preview baru.")
                self._save(record)
            elif record["status"] == "publishing":
                # No second upload/init after a crash. Remote receipts are reconciled read-only.
                record.update(status="processing" if record.get("remote") else "needs_review",
                              error="Engine terhenti saat unggah. Periksa status platform; unggahan tidak diulang otomatis.")
                self._save(record)
            self.records[record["id"]] = record

    def public(self, record: dict) -> dict:
        return {key: copy.deepcopy(value) for key, value in record.items() if key not in {"snapshot", "file", "sha256", "remote", "metadata"}}

    def list(self) -> dict:
        with self.lock:
            return {"publications": [self.public(item) for item in sorted(self.records.values(), key=lambda row: row["createdAt"], reverse=True)[:100]],
                    "schedulerRunning": bool(self.thread and self.thread.is_alive()), "lateGraceMinutes": 15}

    def get(self, record_id: str) -> dict:
        with self.lock:
            record = self.records.get(record_id)
            if not record:
                raise social.SocialError("Preview atau posting tidak ditemukan.")
            return self.public(record)

    def prepare(self, payload: dict) -> dict:
        job_id, clip_id = payload.get("jobId"), payload.get("clipId")
        if not isinstance(job_id, str) or not isinstance(clip_id, int) or isinstance(clip_id, bool):
            raise social.SocialError("Pilih clip yang sudah selesai dirender.")
        platform = payload.get("platform")
        if platform not in {*social.PLATFORMS, "download"}:
            raise social.SocialError("Tujuan ekspor tidak valid.")
        watermark = normalize_watermark(payload.get("watermark"))
        if platform == "tiktok" and watermark["enabled"]:
            raise social.SocialError("API TikTok tidak mengizinkan watermark tambahan. Gunakan versi bersih untuk posting atau ekspor watermark untuk unduhan.")
        job, clip = self.clip_snapshot(job_id, clip_id)
        config = dict(job.get("metadata", {}).get("render", {}))
        config["watermark"] = watermark
        if platform != "download":
            config["ratio"] = "9:16"
        pipeline.cached_source(job_id, job.get("metadata", {}).get("sourceFile"))
        if not (pipeline.JOBS_DIR / job_id / "transcript.json").is_file():
            raise social.SocialError("Transkrip sumber tidak tersedia. Proses ulang video sebelum menyiapkan versi posting.")
        record_id = str(uuid.uuid4())
        record = {"id": record_id, "jobId": job_id, "clipId": clip_id, "clipTitle": clip["title"], "platform": platform,
                  "status": "preparing", "createdAt": now_iso(), "updatedAt": now_iso(), "watermark": watermark,
                  "snapshot": {"job": job, "clip": clip, "config": config}, "error": None}
        with self.lock:
            self.records[record_id] = record
            self._save(record)
        self.executor.submit(self.render, record_id)
        return self.public(record)

    def render(self, record_id: str) -> None:
        record = self.records[record_id]
        snapshot = record["snapshot"]
        job, clip, config = snapshot["job"], snapshot["clip"], snapshot["config"]
        destination = pipeline.JOBS_DIR / job["id"] / f"clip-{clip['id']:02}-export-{record_id}.mp4"
        try:
            source = pipeline.cached_source(job["id"], job.get("metadata", {}).get("sourceFile"))
            transcript = json.loads((destination.parent / "transcript.json").read_text(encoding="utf-8"))
            candidate = Candidate(clip["id"], clip["start"], clip["end"], clip.get("transcript", ""), 0, clip["title"], "", "")
            pipeline._render_clip(source, destination, candidate, transcript["segments"], config)
            duration = pipeline._probe_duration(destination)
            if abs(duration - (clip["end"] - clip["start"])) > 0.5:
                raise pipeline.PipelineError("Durasi ekspor tidak cocok dengan clip yang dipilih.")
            self._change(record, status="ready", file=destination.name, sha256=file_hash(destination), duration=duration,
                         mediaUrl=f"/media/{job['id']}/{destination.name}", error=None)
        except (OSError, ValueError, pipeline.PipelineError, KeyError) as exc:
            self._change(record, status="failed", error=str(exc))

    def queue(self, record_id: str, payload: dict) -> dict:
        with self.lock:
            if self.thread is not None and not self.thread.is_alive():
                raise social.SocialError("Penjadwal berhenti. Restart engine sebelum menyimpan jadwal baru.")
            record = self.records.get(record_id)
            if not record or record["platform"] == "download":
                raise social.SocialError("Siapkan versi YouTube atau TikTok terlebih dahulu.")
            if record["status"] != "ready":
                raise social.SocialError("Preview ini sudah dijadwalkan/dikirim atau belum siap. Unggahan yang sama tidak diulang.")
            account_id = payload.get("accountId", "")
            account = self.accounts.account(account_id)
            if account["platform"] != record["platform"]:
                raise social.SocialError("Akun tujuan tidak cocok dengan versi video.")
            creator = self.accounts.creator(account_id)
            metadata = post_metadata(record["platform"], payload, creator, record["duration"])
            due = payload.get("scheduledAt")
            if due is not None:
                try:
                    instant = datetime.fromisoformat(due.replace("Z", "+00:00"))
                    if instant.tzinfo is None:
                        raise ValueError()
                    timestamp = instant.timestamp()
                    if not time.time() + 60 <= timestamp <= time.time() + 366 * 86400:
                        raise ValueError()
                    due = instant.astimezone(timezone.utc).isoformat()
                except (ValueError, TypeError, AttributeError, OverflowError) as exc:
                    raise social.SocialError("Jadwal harus memiliki zona waktu, minimal 1 menit ke depan dan maksimal 1 tahun.") from exc
            else:
                due = now_iso()
            self._verify_file(record)
            self._change(record, status="scheduled", scheduledAt=due, accountId=account_id, accountName=account["name"],
                         accountHandle=account["handle"], metadata=metadata, description=metadata["caption"], privacy=metadata["privacy"],
                         consentAt=now_iso(), error=None)
            return self.public(record)

    def cancel(self, record_id: str) -> dict:
        with self.lock:
            record = self.records.get(record_id)
            if not record or record["status"] != "scheduled":
                raise social.SocialError("Hanya posting yang belum mulai dikirim yang dapat dibatalkan.")
            self._change(record, status="cancelled", error=None)
            return self.public(record)

    def _verify_file(self, record: dict) -> Path:
        root = (pipeline.JOBS_DIR / record["jobId"]).resolve()
        target = (root / record["file"]).resolve()
        if target.parent != root or not target.is_file() or file_hash(target) != record["sha256"]:
            raise social.SocialError("File preview berubah atau tidak tersedia. Siapkan preview baru sebelum mengirim.")
        return target

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="clipforge-publishing", daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            self.tick()
            self.stop_event.wait(15)

    def tick(self, current_time: float | None = None) -> None:
        now = time.time() if current_time is None else current_time
        with self.lock:
            due = [row for row in self.records.values() if row["status"] == "scheduled" and datetime.fromisoformat(row["scheduledAt"]).timestamp() <= now]
        for record in due:
            with self.lock:
                if record["status"] != "scheduled":
                    continue
                dispatch_time = now if current_time is not None else time.time()
                if dispatch_time - datetime.fromisoformat(record["scheduledAt"]).timestamp() > 15 * 60:
                    self._change(record, status="needs_review", error="Jadwal terlewat lebih dari 15 menit saat engine tidak aktif. Clip tidak dikirim; siapkan jadwal baru.")
                    continue
                self._change(record, status="publishing", error=None)
            self.publish(record)
        with self.lock:
            checking = [row for row in self.records.values() if row["status"] == "processing" and row.get("remote") and now - row.get("lastChecked", 0) >= 30]
        for record in checking:
            self.reconcile(record)

    def publish(self, record: dict) -> None:
        try:
            path = self._verify_file(record)
            account_id = record["accountId"]
            creator = self.accounts.creator(account_id)
            # Re-check current privacy, interaction permissions, and duration at dispatch time.
            metadata = {**record["metadata"], "consent": True, "musicConsent": True, "brandConsent": True}
            post_metadata(record["platform"], metadata, creator, record["duration"])
            token = self.accounts.access(account_id)
            if record["platform"] == "youtube":
                self._youtube(record, path, token)
            else:
                self._tiktok(record, path, token)
            self._change(record, status="processing", error=None)
        except (OSError, ValueError, KeyError) as exc:
            self._change(record, status="needs_review" if record.get("sendStarted") else "failed", error=str(exc))

    def _youtube(self, record: dict, path: Path, token: str) -> None:
        metadata = record["metadata"]
        status = {"privacyStatus": metadata["privacy"], "selfDeclaredMadeForKids": metadata["madeForKids"], "containsSyntheticMedia": metadata["synthetic"]}
        body = {"snippet": {"title": metadata["title"], "description": metadata["caption"], "categoryId": "22"}, "status": status}
        self._change(record, sendStarted=True)
        _, headers, _ = social.request("POST", "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status&notifySubscribers=false",
                                       token=token, body=body, headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(path.stat().st_size)})
        location = social.validate_upload_url(next((value for key, value in headers.items() if key.lower() == "location"), ""), "youtube")
        self.accounts.save_receipt(record["id"], location)
        self._change(record, remote={"session": True})
        size, offset = path.stat().st_size, 0
        with path.open("rb") as stream:
            while offset < size:
                chunk = stream.read(8 * 1024 * 1024)
                status_code, upload_headers, response = social.request("PUT", location, token=token, body=chunk,
                    headers={"Content-Type": "video/mp4", "Content-Length": str(len(chunk)), "Content-Range": f"bytes {offset}-{offset + len(chunk) - 1}/{size}"})
                offset += len(chunk)
                if status_code in {200, 201} and response.get("id"):
                    self._change(record, remote={"videoId": response["id"]}, platformUrl=f"https://www.youtube.com/watch?v={response['id']}")
                    return
                if status_code != 308 or offset == size:
                    raise social.SocialError("YouTube belum mengonfirmasi unggahan lengkap. Periksa status sebelum mengirim ulang.")
                confirmed = next((value for key, value in upload_headers.items() if key.lower() == "range"), "")
                if confirmed != f"bytes=0-{offset - 1}":
                    raise social.SocialError("YouTube belum mengonfirmasi posisi upload. Periksa status sebelum melanjutkan.")
        raise social.SocialError("Konfirmasi video YouTube belum tersedia.")

    def _tiktok(self, record: dict, path: Path, token: str) -> None:
        size = path.stat().st_size
        if not 0 < size <= 4 * 1024 ** 3:
            raise social.SocialError("Ukuran video TikTok harus di bawah 4 GB.")
        chunk_size = min(size, 10 * 1024 * 1024)
        count = max(1, size // chunk_size)
        metadata = record["metadata"]
        post_info = {"title": metadata["caption"], "privacy_level": metadata["privacy"],
                     "disable_comment": not metadata["allowComment"], "disable_duet": not metadata["allowDuet"], "disable_stitch": not metadata["allowStitch"],
                     "brand_content_toggle": metadata["brandedContent"], "brand_organic_toggle": metadata["ownBrand"], "is_aigc": metadata["synthetic"]}
        self._change(record, sendStarted=True)
        _, _, response = social.request("POST", "https://open.tiktokapis.com/v2/post/publish/video/init/", token=token,
                                       body={"post_info": post_info, "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk_size, "total_chunk_count": count}})
        data = response["data"]
        location = social.validate_upload_url(data["upload_url"], "tiktok")
        self._change(record, remote={"publishId": data["publish_id"]})
        offset = 0
        with path.open("rb") as stream:
            for index in range(count):
                chunk = stream.read(size - offset if index == count - 1 else chunk_size)
                code, _, _ = social.request("PUT", location, body=chunk,
                    headers={"Content-Type": "video/mp4", "Content-Length": str(len(chunk)), "Content-Range": f"bytes {offset}-{offset + len(chunk) - 1}/{size}"})
                if code != (201 if index == count - 1 else 206):
                    raise social.SocialError("TikTok belum mengonfirmasi semua bagian video. Periksa status unggahan.")
                offset += len(chunk)

    def reconcile(self, record: dict) -> None:
        with self.lock:
            if record["status"] not in {"processing", "needs_review"} or not record.get("remote"):
                return
            self._change(record, lastChecked=time.time())
        try:
            token = self.accounts.access(record["accountId"])
            remote = record["remote"]
            if record["platform"] == "tiktok":
                _, _, response = social.request("POST", "https://open.tiktokapis.com/v2/post/publish/status/fetch/", token=token, body={"publish_id": remote["publishId"]})
                status = response["data"]["status"]
                if status == "PUBLISH_COMPLETE":
                    ids = response["data"].get("publicaly_available_post_id", [])
                    url = f"https://www.tiktok.com/{record['accountHandle']}/video/{ids[0]}" if ids else None
                    self._change(record, status="completed", outcome="Diposting ke TikTok", platformUrl=url, error=None)
                elif status == "FAILED":
                    self._change(record, status="failed", error="TikTok menolak proses video. Periksa pengaturan dan konten di akun tujuan.")
                else:
                    self._change(record, status="processing" if status != "PROCESSING_UPLOAD" else "needs_review",
                                 error="Upload belum lengkap. Unggahan tidak diulang otomatis." if status == "PROCESSING_UPLOAD" else None)
                return
            if not remote.get("videoId"):
                location = social.validate_upload_url(self.accounts.receipt(record["id"]), "youtube")
                size = self._verify_file(record).stat().st_size
                code, _, response = social.request("PUT", location, token=token, body=b"", headers={"Content-Length": "0", "Content-Range": f"bytes */{size}"})
                if code in {200, 201} and response.get("id"):
                    self._change(record, remote={"videoId": response["id"]}, platformUrl=f"https://www.youtube.com/watch?v={response['id']}")
                    remote = record["remote"]
                else:
                    self._change(record, status="needs_review", error="YouTube melaporkan upload belum lengkap. Periksa akun sebelum mengunggah ulang.")
                    return
            _, _, response = social.request("GET", f"https://www.googleapis.com/youtube/v3/videos?part=status,processingDetails&id={remote['videoId']}", token=token)
            items = response.get("items", [])
            if not items:
                raise social.SocialError("Video belum ditemukan di channel. Periksa status unggahan di YouTube Studio.")
            status = items[0]["status"]
            processing = items[0].get("processingDetails", {}).get("processingStatus")
            if status.get("uploadStatus") in {"failed", "rejected", "deleted"} or processing in {"failed", "terminated"}:
                self._change(record, status="failed", error="YouTube menolak atau gagal memproses video. Periksa YouTube Studio.")
            elif status.get("uploadStatus") == "processed" or processing == "succeeded":
                actual = status.get("privacyStatus", "private")
                self._change(record, status="completed", actualPrivacy=actual, outcome="Tersimpan privat di YouTube" if actual == "private" else "Diunggah ke YouTube",
                             error="YouTube menyimpan video sebagai privat meskipun privasi lain diminta. Periksa audit aplikasi di YouTube Studio." if actual != record["privacy"] else None)
        except (OSError, ValueError, KeyError) as exc:
            self._change(record, error=str(exc))

    def check(self, record_id: str) -> dict:
        with self.lock:
            record = self.records.get(record_id)
            if not record:
                raise social.SocialError("Posting tidak ditemukan.")
        self.reconcile(record)
        return self.public(record)
