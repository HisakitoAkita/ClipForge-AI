from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from engine import pipeline
from engine.scoring import Candidate


class PipelineTests(unittest.TestCase):
    def test_ai_ranking_preserves_original_quote_and_candidate(self) -> None:
        original = Candidate(1, 0, 30, "Ini ucapan asli.", 75, "Judul awal", "Ini ucapan asli.", "Konteks utuh")
        with patch.object(pipeline, "rank_highlights", return_value=([
            {"candidateId": 1, "score": 90, "title": "Judul baru", "hook": "Klaim yang tidak pernah diucapkan"},
        ], {"providerStatus": "used"})):
            selected, metadata = pipeline._provider_refine([original], 1)
        self.assertEqual(selected[0].hook, "Ini ucapan asli.")
        self.assertEqual(selected[0].text, "Ini ucapan asli.")
        self.assertEqual(selected[0].title, "Judul baru")
        self.assertEqual(original.score, 75)
        self.assertEqual(metadata["providerStatus"], "used")

    def test_invalid_model_ranking_does_not_corrupt_local_selection(self) -> None:
        candidates = [
            Candidate(1, 0, 30, "Ucapan pertama", 80, "Pertama", "Ucapan pertama", "Utuh"),
            Candidate(2, 40, 70, "Ucapan kedua", 75, "Kedua", "Ucapan kedua", "Utuh"),
        ]
        for rankings in ([{"candidateId": 999}], [{"candidateId": 1, "score": 99}, {"candidateId": 2, "score": "bad"}], [{"candidateId": 1, "score": float("nan")} ]):
            with self.subTest(rankings=rankings), patch.object(pipeline, "rank_highlights", return_value=(rankings, {"providerStatus": "used"})):
                selected, metadata = pipeline._provider_refine(candidates, 1)
                self.assertEqual(selected[0].score, 80)
                self.assertEqual(metadata["providerStatus"], "fallback")

    def test_missing_transcriber_is_an_actionable_error(self) -> None:
        with patch.object(pipeline.importlib.util, "find_spec", return_value=None):
            with self.assertRaisesRegex(pipeline.PipelineError, "Whisper belum terpasang"):
                pipeline._transcribe(Path("audio.wav"))

    def test_ai_selection_is_not_replaced_by_unselected_heuristic_score(self) -> None:
        candidates = [
            Candidate(1, 0, 30, "A", 98, "A", "A", "A"),
            Candidate(2, 40, 70, "B", 75, "B", "B", "B"),
        ]
        with patch.object(pipeline, "rank_highlights", return_value=([
            {"candidateId": 2, "score": 70},
        ], {"providerStatus": "used"})):
            selected, _ = pipeline._provider_refine(candidates, 2)
        self.assertEqual([item.candidate_id for item in selected], [2])

    def test_cpu_default_and_lazy_cuda_error(self) -> None:
        def failed_segments():
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
            yield

        model = MagicMock()
        model.return_value.transcribe.return_value = (failed_segments(), SimpleNamespace(language="id"))
        fake_module = SimpleNamespace(WhisperModel=model)
        with patch.dict("sys.modules", {"faster_whisper": fake_module}), patch.dict(os.environ, {}, clear=True), patch.object(pipeline.importlib.util, "find_spec", return_value=True):
            with self.assertRaisesRegex(pipeline.PipelineError, "runtime CUDA belum siap"):
                pipeline._transcribe(Path("audio.wav"))
        model.assert_called_once_with("small", device="cpu", compute_type="int8")

    def test_word_timed_subtitles_are_short_and_clamped_to_clip(self) -> None:
        words = [
            {"start": index * 0.5, "end": index * 0.5 + 0.5, "text": text}
            for index, text in enumerate("Kata awal ini adalah ucapan asli yang perlu tetap terbaca saat video berjalan sampai selesai.".split())
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            srt = Path(temp_dir) / "clip.srt"
            self.assertTrue(pipeline._write_srt([{"start": 0, "end": 8, "text": "unused", "words": words}], 1, 6, srt))
            blocks = srt.read_text(encoding="utf-8").strip().split("\n\n")
            self.assertGreater(len(blocks), 1)
            texts = [block.splitlines()[2] for block in blocks]
            self.assertTrue(all(len(text.split()) <= 6 and len(text) <= 40 for text in texts))
            self.assertEqual(" ".join(texts), " ".join(word["text"] for word in words[2:12]))
            self.assertIn("00:00:00,000 -->", blocks[0])
            self.assertIn("00:00:05,000", blocks[-1])
            for width, height in ((720, 1280), (720, 720), (1280, 720)):
                pipeline._subtitle_filter(srt, width, height)
                ass = srt.with_suffix(".ass").read_text(encoding="utf-8")
                self.assertIn(f"PlayResX: {width}\nPlayResY: {height}", ass)

    def test_portable_ffmpeg_and_explicit_missing_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(pipeline, "ROOT", Path(temp_dir)), patch.object(pipeline.shutil, "which", return_value=None), patch.dict(os.environ, {"CLIPFORGE_FFMPEG_DIR": ""}):
            binary = Path(temp_dir) / "tools/ffmpeg/bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            binary.parent.mkdir(parents=True)
            binary.touch()
            self.assertEqual(pipeline._media_executable("ffmpeg"), str(binary))
            with patch.dict(os.environ, {"CLIPFORGE_FFMPEG_DIR": str(Path(temp_dir) / "missing")}):
                self.assertIsNone(pipeline._media_executable("ffmpeg"))

    def test_manual_clip_bounds_reject_invalid_or_out_of_source_ranges(self) -> None:
        for start, end in ((float("nan"), 30), (0, float("inf")), (-1, 20), (20, 10), (0, 9), (0, 121), (40, 65)):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                pipeline.validate_clip_bounds(start, end, 60)
        pipeline.validate_clip_bounds(10.125, 30.125, 60)

    def test_cached_source_refuses_ambiguous_or_escaped_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(pipeline, "JOBS_DIR", Path(temp_dir)):
            folder = Path(temp_dir) / "test-job"
            folder.mkdir()
            source = folder / "source.mp4"
            source.touch()
            (folder / "source.info.json").touch()
            self.assertEqual(pipeline.cached_source("test-job"), source)
            (folder / "source.webm").touch()
            with self.assertRaises(pipeline.PipelineError):
                pipeline.cached_source("test-job")
            self.assertEqual(pipeline.cached_source("test-job", "source.mp4"), source)
            with self.assertRaises(pipeline.PipelineError):
                pipeline.cached_source("test-job", "../source.mp4")

    def test_manual_edit_reuses_original_media_and_exact_words(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(pipeline, "JOBS_DIR", Path(temp_dir)):
            folder = Path(temp_dir) / "test-job"
            folder.mkdir()
            source = folder / "source.mp4"
            source.touch()
            old_media = folder / "clip-01.mp4"
            old_media.write_bytes(b"previous render")
            segments = [{"start": 0, "end": 30, "text": "Ucapan lama seluruh segmen.", "words": [
                {"start": 1, "end": 2, "text": "Sebelum"},
                {"start": 5, "end": 6, "text": "Ucapan"},
                {"start": 10, "end": 11, "text": "asli."},
                {"start": 12, "end": 12, "text": "Kata tanpa durasi"},
                {"start": 20, "end": 21, "text": "Sesudah"},
            ]}]
            (folder / "transcript.json").write_text(json.dumps({"segments": segments}), encoding="utf-8")
            clip = {"id": 1, "title": "Judul", "start": 0, "end": 30, "score": 85, "mediaUrl": "/media/test-job/clip-01.mp4"}
            config = {"ratio": "1:1", "resolution": "720p", "captions": True}
            def render(source_path, destination, candidate, transcript, profile):
                destination.write_bytes(b"new render")
                pipeline._write_srt(transcript, candidate.start, candidate.end, destination.with_suffix(".srt"))
            with patch.object(pipeline, "_probe_duration", side_effect=[60, 12]), patch.object(pipeline, "_render_clip", side_effect=render) as renderer, patch.object(pipeline, "_transcribe") as transcriber, patch.object(pipeline, "_download_source") as downloader:
                result = pipeline.process_clip_edit("test-job", clip, "revision", 4, 16, config)
            renderer.assert_called_once()
            self.assertEqual(renderer.call_args.args[0], source)
            self.assertEqual(renderer.call_args.args[-1], config)
            transcriber.assert_not_called()
            downloader.assert_not_called()
            self.assertEqual(old_media.read_bytes(), b"previous render")
            self.assertEqual(result["transcript"], "Ucapan asli.")
            self.assertIsNone(result["score"])
            self.assertTrue(result["edited"])
            self.assertEqual((result["start"], result["end"], result["duration"]), (4, 16, 12))
            self.assertEqual(result["originalStart"], 0)
            self.assertIn("edit-revision", result["mediaUrl"])
            self.assertIn("edit-revision", result["subtitleUrl"])
            self.assertEqual(clip["score"], 85)
            with patch.object(pipeline, "_probe_duration", return_value=60), patch.object(pipeline, "_render_clip") as renderer, self.assertRaises(pipeline.PipelineError):
                pipeline.process_clip_edit("test-job", clip, "wrong-duration", 4, 16, config)
            self.assertEqual(old_media.read_bytes(), b"previous render")

    def test_manual_edit_does_not_guess_words_without_word_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(pipeline, "JOBS_DIR", Path(temp_dir)):
            folder = Path(temp_dir) / "test-job"
            folder.mkdir()
            (folder / "source.mp4").touch()
            (folder / "transcript.json").write_text(json.dumps({"segments": [{"start": 0, "end": 30, "text": "Seluruh ucapan."}]}), encoding="utf-8")
            with patch.object(pipeline, "_probe_duration", return_value=60), patch.object(pipeline, "_render_clip") as renderer:
                with self.assertRaisesRegex(pipeline.PipelineError, "waktu tiap kata"):
                    pipeline.process_clip_edit("test-job", {"id": 1, "title": "Judul"}, "revision", 5, 20, {})
                renderer.assert_not_called()

    def test_source_preview_keeps_context_window_and_browser_supported_codecs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(pipeline, "JOBS_DIR", Path(temp_dir)):
            folder = Path(temp_dir) / "test-job"
            folder.mkdir()
            (folder / "source.mp4").touch()
            with patch.object(pipeline, "_probe_duration", side_effect=[300, 36]), patch.object(pipeline, "_run") as runner:
                result = pipeline.process_source_preview("test-job", "preview", 100, 120)
            self.assertEqual((result["start"], result["end"]), (92, 128))
            command = runner.call_args.args[0]
            self.assertEqual(command[command.index("-ss") + 1], "92.000")
            self.assertEqual(command[command.index("-t") + 1], "36.000")
            self.assertIn("libx264", command)
            self.assertIn("aac", command)
            self.assertIn("source-preview-preview.mp4", result["mediaUrl"])

    def run_pipeline(self, temp_dir: Path, segments: list[dict], updates: list, overrides: dict | None = None) -> list[dict]:
        job_dir = temp_dir / "test-job"
        job_dir.mkdir()
        (job_dir / "source.info.json").write_text(json.dumps({"title": "Judul dari link", "channel": "Pemilik video"}), encoding="utf-8")
        payload = {"sourceUrl": "https://example.com/video", "clipCount": 2, "minDuration": 15, "maxDuration": 30, "ratio": "1:1", "resolution": "720p", "frameMode": "Fit", "margin": 8, "captions": True}
        payload.update(overrides or {})
        with ExitStack() as stack:
            for name, value in {
                "dependency_status": {"ffmpeg": True, "ffprobe": True},
                "_download_source": job_dir / "source.mp4",
                "_probe_duration": 65.0,
                "_extract_audio": job_dir / "audio.wav",
                "_transcribe": (segments, "id"),
                "rank_highlights": ([], {"providerStatus": "fallback", "fallbackReason": "Tidak ada provider"}),
                "_render_clip": None,
            }.items():
                stack.enter_context(patch.object(pipeline, name, return_value=value))
            stack.enter_context(patch.object(pipeline, "JOBS_DIR", temp_dir))
            return pipeline.process_job("test-job", payload, lambda *update: updates.append(update))

    def test_empty_transcript_never_returns_random_highlights(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(pipeline.PipelineError, "Tidak ada ucapan"):
                self.run_pipeline(Path(temp_dir), [], [])

    def test_focus_cannot_silently_return_an_unrelated_clip(self) -> None:
        segments = [
            {"start": 0, "end": 18, "text": "Ada modal usaha yang perlu disiapkan."},
            {"start": 35, "end": 55, "text": "Caranya mencari pelanggan berbeda."},
        ]
        updates = []
        with tempfile.TemporaryDirectory() as temp_dir:
            clips = self.run_pipeline(Path(temp_dir), segments, updates, {"focus": "modal usaha"})
            self.assertEqual(len(clips), 1)
            self.assertEqual(clips[0]["transcript"], segments[0]["text"])
            self.assertTrue(any(meta and meta.get("focus") == "modal usaha" for _, _, meta in updates))
        with tempfile.TemporaryDirectory() as temp_dir, self.assertRaisesRegex(pipeline.PipelineError, "Tidak ada momen dengan kata kunci"):
            self.run_pipeline(Path(temp_dir), segments, [], {"focus": "investasi"})

    def test_results_match_source_metadata_transcript_and_duration(self) -> None:
        segments = [
            {"start": 0, "end": 18, "text": "Kenapa ini penting? Karena ada contoh nyata."},
            {"start": 35, "end": 55, "text": "Pertama, caranya harus jelas. Ini hasilnya."},
        ]
        updates = []
        with tempfile.TemporaryDirectory() as temp_dir:
            clips = self.run_pipeline(Path(temp_dir), segments, updates)
        self.assertEqual(len(clips), 2)
        self.assertTrue(all(15 <= clip["duration"] <= 30 for clip in clips))
        self.assertEqual(clips[0]["transcript"], segments[0]["text"])
        metadata = {key: value for _, _, meta in updates if meta for key, value in meta.items()}
        self.assertEqual(metadata["sourceTitle"], "Judul dari link")
        self.assertEqual(metadata["sourceAuthor"], "Pemilik video")
        self.assertEqual(metadata["duration"], 65)
        self.assertEqual(metadata["render"]["ratio"], "1:1")


if __name__ == "__main__":
    unittest.main()
