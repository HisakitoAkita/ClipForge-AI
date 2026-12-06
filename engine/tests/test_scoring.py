from __future__ import annotations

import unittest

from engine.scoring import Candidate, build_candidates, choose_non_overlapping, fallback_candidates


class ScoringTests(unittest.TestCase):
    def test_builds_ranked_candidates_from_transcript(self) -> None:
        segments = [
            {"start": index * 6, "end": index * 6 + 5.8, "text": text}
            for index, text in enumerate([
                "Jadi hari ini kita ngobrol soal produk.",
                "Tapi kenapa produk bagus tetap bisa gagal?",
                "Masalah paling mahal itu bukan fitur, tapi distribusi.",
                "Kalau orang belum mau bayar, jangan percaya pujian mereka.",
                "Caranya validasi adalah tawarkan solusi sebelum bikin semuanya.",
                "Contohnya gue jual akses awal ke sepuluh pelanggan.",
                "Hasilnya tujuh orang langsung bayar di hari yang sama.",
                "Jadi sinyal pasar harus konkret, bukan cuma komentar bagus.",
            ])
        ]
        candidates = build_candidates(segments, min_duration=18, max_duration=38)
        self.assertTrue(candidates)
        self.assertGreaterEqual(candidates[0].score, candidates[-1].score)
        self.assertIn("produk", candidates[0].text.lower())

    def test_selection_avoids_heavy_overlap(self) -> None:
        candidates = fallback_candidates(180, 4, 30)
        selected = choose_non_overlapping(candidates, 3)
        self.assertEqual(len(selected), 3)
        self.assertEqual(selected, sorted(selected, key=lambda item: item.start))

    def test_fallback_stays_inside_duration(self) -> None:
        clips = fallback_candidates(120, 4, 24)
        self.assertEqual(len(clips), 4)
        self.assertTrue(all(0 <= clip.start < clip.end <= 120 for clip in clips))

    def test_candidates_respect_maximum_duration_without_cutting_segments(self) -> None:
        segments = [
            {"start": 0, "end": 12, "text": "Kenapa produk gagal?"},
            {"start": 12, "end": 38, "text": "Penjelasan panjang dengan contoh."},
        ]
        candidates = build_candidates(segments, min_duration=10, max_duration=30)
        self.assertTrue(candidates)
        self.assertTrue(all(10 <= item.end - item.start <= 30 for item in candidates))
        self.assertTrue(all(item.end in {12, 38} for item in candidates))

    def test_candidate_cannot_extend_past_source(self) -> None:
        segments = [{"start": 0, "end": 30.4, "text": "Ini kalimat yang ada di video."}]
        candidates = build_candidates(segments, min_duration=10, max_duration=30, source_duration=30)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].end, 30)
        self.assertEqual(candidates[0].hook, segments[0]["text"])

    def test_focus_finds_a_moment_between_sparse_sampling_positions(self) -> None:
        segments = [
            {"start": index * 15, "end": index * 15 + 10, "text": "Bahasan umum."}
            for index in range(90)
        ]
        segments[43]["text"] = "Modal usaha penting untuk bisnis kopi."
        candidates = build_candidates(segments, 10, 10, focus="modal usaha, investasi")
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].start, segments[43]["start"])
        self.assertEqual(build_candidates(segments, 10, 10, focus="pelanggan"), [])
        self.assertEqual(build_candidates(segments, 10, 10, focus="!!!, ,"), [])

    def test_candidate_pool_does_not_repeat_almost_identical_windows(self) -> None:
        segments = [
            {"start": index * 6, "end": index * 6 + 6, "text": "Karena ini penting, ada contoh nyata."}
            for index in range(80)
        ]
        candidates = build_candidates(segments, 24, 48, limit=18)
        self.assertGreater(len(candidates), 4)
        for index, candidate in enumerate(candidates):
            for other in candidates[index + 1:]:
                overlap = max(0, min(candidate.end, other.end) - max(candidate.start, other.start))
                self.assertLessEqual(overlap / min(candidate.end - candidate.start, other.end - other.start), 0.5)

    def test_final_clips_have_no_duplicate_speech_even_with_small_overlap(self) -> None:
        candidates = [
            Candidate(1, 0, 30, "A", 90, "A", "A", "A"),
            Candidate(2, 25, 55, "B", 85, "B", "B", "B"),
            Candidate(3, 30, 60, "C", 80, "C", "C", "C"),
        ]
        self.assertEqual([item.candidate_id for item in choose_non_overlapping(candidates, 3)], [1, 3])


if __name__ == "__main__":
    unittest.main()
