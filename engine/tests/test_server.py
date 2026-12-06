from __future__ import annotations

import copy
import json
import unittest
import tempfile
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from engine import pipeline, server
from engine.server import public_job


class PublicJobTests(unittest.TestCase):
    def test_legacy_history_returns_actual_source_and_render_settings(self) -> None:
        job = {
            "id": "old-job",
            "payload": {"sourceUrl": "https://example.com/video", "focus": "modal usaha", "clipCount": 2, "minDuration": 15, "maxDuration": 30, "ratio": "16:9", "resolution": "720p", "captions": False},
            "metadata": {"duration": 3700},
        }
        public = public_job(job)
        self.assertNotIn("payload", public)
        self.assertEqual(public["metadata"]["sourceUrl"], "https://example.com/video")
        self.assertEqual(public["metadata"]["focus"], "modal usaha")
        self.assertEqual(public["metadata"]["selection"], {"clipCount": 2, "minDuration": 15, "maxDuration": 30})
        self.assertEqual(public["metadata"]["render"]["ratio"], "16:9")
        self.assertFalse(public["metadata"]["render"]["captions"])
        self.assertEqual(public["metadata"]["duration"], 3700)
        self.assertNotIn("render", job["metadata"])

    def test_preserves_existing_metadata(self) -> None:
        job = {"payload": {}, "metadata": {"sourceTitle": "Original", "render": {"ratio": "1:1"}}}
        public = public_job(job)
        self.assertEqual(public["metadata"]["sourceTitle"], "Original")
        self.assertEqual(public["metadata"]["render"]["ratio"], "1:1")

    def test_attachment_download_keeps_range_preview_working(self) -> None:
        job_id = "00000000-0000-4000-8000-000000000001"
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(server, "JOBS_DIR", Path(temp_dir)):
            folder = Path(temp_dir) / job_id
            folder.mkdir()
            content = b"original-video-file"
            (folder / "clip-01.mp4").write_bytes(content)
            edited_filename = f"clip-01-edit-{'a' * 32}.mp4"
            (folder / edited_filename).write_bytes(content)
            http = ThreadingHTTPServer(("127.0.0.1", 0), server.ClipForgeHandler)
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{http.server_port}/media/{job_id}/clip-01.mp4"
            try:
                with urllib.request.urlopen(url + "?download=1") as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), content)
                    self.assertEqual(response.headers["Content-Disposition"], "attachment; filename*=UTF-8''clip-01.mp4")
                edited_url = f"http://127.0.0.1:{http.server_port}/media/{job_id}/{edited_filename}?download=1"
                with urllib.request.urlopen(edited_url) as response:
                    self.assertEqual(response.read(), content)
                    self.assertEqual(response.headers["Content-Disposition"], "attachment; filename*=UTF-8''clip-01.mp4")
                request = urllib.request.Request(url, headers={"Range": "bytes=0-3"})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.status, 206)
                    self.assertEqual(response.read(), content[:4])
                    self.assertEqual(response.headers["Content-Range"], f"bytes 0-3/{len(content)}")
                    self.assertIsNone(response.headers.get("Content-Disposition"))
            finally:
                http.shutdown()
                http.server_close()
                thread.join()


class ClipEditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for target, name, value in ((server, "JOBS_DIR", self.root), (pipeline, "JOBS_DIR", self.root)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        jobs_patch = patch.dict(server.JOBS, {}, clear=True)
        jobs_patch.start()
        self.addCleanup(jobs_patch.stop)
        self.job_id = "00000000-0000-4000-8000-000000000002"
        folder = self.root / self.job_id
        folder.mkdir()
        (folder / "source.mp4").touch()
        (folder / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
        self.clip = {"id": 1, "start": 10, "end": 40, "title": "Ucapan asli", "mediaUrl": f"/media/{self.job_id}/clip-01.mp4"}
        self.job = {"id": self.job_id, "status": "completed", "clips": [self.clip], "metadata": {"duration": 60, "render": {"ratio": "9:16"}}}
        server.JOBS[self.job_id] = self.job
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.ClipForgeHandler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_http)

    def close_http(self) -> None:
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()

    def post_trim(self, payload: dict, clip_id: int = 1) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.http.server_port}/api/jobs/{self.job_id}/clips/{clip_id}/trim"
        return self.post(url, payload)

    def post(self, url: str, payload: dict) -> tuple[int, dict]:
        request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            response = urllib.request.urlopen(request)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_source_preview_is_reused_and_does_not_replace_clips(self) -> None:
        url = f"http://127.0.0.1:{self.http.server_port}/api/jobs/{self.job_id}/editor-preview"
        with patch.object(server.EXECUTOR, "submit") as submit:
            status, record = self.post(url, {"start": 20, "end": 40})
            self.assertEqual(status, 202)
            status, same_record = self.post(url, {"start": 22, "end": 35})
            self.assertEqual(status, 202)
            self.assertEqual(record["id"], same_record["id"])
            status, _ = self.post(url, {"start": 0, "end": 10})
            self.assertEqual(status, 409)
            submit.assert_called_once_with(server.run_source_preview, self.job_id)
        path = self.root / self.job_id / "source-preview.mp4"
        path.write_bytes(b"source context preview")
        with patch.object(server, "process_source_preview", return_value={"start": 12, "end": 48, "mediaUrl": f"/media/{self.job_id}/{path.name}"}):
            server.run_source_preview(self.job_id)
        with patch.object(server.EXECUTOR, "submit") as submit:
            status, cached = self.post(url, {"start": 22, "end": 35})
            self.assertEqual(status, 200)
            self.assertEqual(cached["status"], "completed")
            submit.assert_not_called()
        self.assertEqual(self.job["clips"], [self.clip])

    def test_trim_requests_validate_bounds_and_serialize_per_job(self) -> None:
        with patch.object(server.EXECUTOR, "submit") as submit:
            for payload in ({"start": 10, "end": 80}, {"start": True, "end": 30}, {"start": 10, "end": float("nan")}, {"start": 10, "end": 40}, {"start": 10, "end": 15}):
                with self.subTest(payload=payload):
                    status, _ = self.post_trim(payload)
                    self.assertEqual(status, 400)
            status, _ = self.post_trim({"start": 12, "end": 30}, clip_id=2)
            self.assertEqual(status, 404)
            self.job["status"] = "processing"
            status, _ = self.post_trim({"start": 12, "end": 30})
            self.assertEqual(status, 409)
            self.job["status"] = "completed"
            submit.assert_not_called()
            status, result = self.post_trim({"start": 12.125, "end": 30.125})
            self.assertEqual(status, 202)
            self.assertEqual(result["clipEdit"]["status"], "queued")
            self.assertEqual(result["clips"], [self.clip])
            self.assertTrue(result["metadata"]["editAvailable"])
            status, _ = self.post_trim({"start": 14, "end": 32})
            self.assertEqual(status, 409)
            submit.assert_called_once_with(server.run_clip_edit, self.job_id, result["clipEdit"]["id"])
            saved = json.loads(server.job_path(self.job_id).read_text(encoding="utf-8"))
            self.assertEqual(saved["clipEdit"]["start"], 12.125)

    def test_missing_source_rejects_edit_without_changing_completed_job(self) -> None:
        (self.root / self.job_id / "source.mp4").unlink()
        with patch.object(server.EXECUTOR, "submit") as submit:
            status, _ = self.post_trim({"start": 12, "end": 30})
        self.assertEqual(status, 400)
        submit.assert_not_called()
        self.assertEqual(self.job["status"], "completed")
        self.assertNotIn("clipEdit", self.job)
        self.assertFalse(server.public_job(self.job)["metadata"]["editAvailable"])

    def test_failed_render_preserves_previous_clip_and_success_updates_only_selected(self) -> None:
        other = {"id": 2, "start": 40, "end": 60, "mediaUrl": "other.mp4"}
        self.job["clips"].append(other)
        self.job["clipEdit"] = {"id": "revision", "clipId": 1, "start": 12, "end": 30, "status": "queued"}
        previous = copy.deepcopy(self.job["clips"])
        with patch.object(server, "process_clip_edit", side_effect=pipeline.PipelineError("Render gagal")):
            server.run_clip_edit(self.job_id, "revision")
        self.assertEqual(self.job["status"], "completed")
        self.assertEqual(self.job["clips"], previous)
        self.assertEqual(self.job["clipEdit"]["status"], "failed")
        self.assertEqual(self.job["clipEdit"]["error"], "Render gagal")
        rendered = {**self.clip, "start": 12, "end": 30, "mediaUrl": "new.mp4"}
        with patch.object(server, "process_clip_edit", return_value=rendered):
            server.run_clip_edit(self.job_id, "revision")
        self.assertEqual(self.job["clips"], [rendered, other])
        self.assertEqual(self.job["clipEdit"]["status"], "completed")
        saved = json.loads(server.job_path(self.job_id).read_text(encoding="utf-8"))
        self.assertEqual(saved["clips"][0]["mediaUrl"], "new.mp4")

    def test_restart_marks_pending_edit_interrupted_and_keeps_previous_video(self) -> None:
        self.job["clipEdit"] = {"id": "revision", "clipId": 1, "status": "processing"}
        server.save_job(self.job)
        server.JOBS.clear()
        server.load_jobs()
        restored = server.JOBS[self.job_id]
        self.assertEqual(restored["status"], "completed")
        self.assertEqual(restored["clips"], [self.clip])
        self.assertEqual(restored["clipEdit"]["status"], "interrupted")
        self.assertIn("Hasil sebelumnya tetap tersedia", restored["clipEdit"]["error"])


if __name__ == "__main__":
    unittest.main()
