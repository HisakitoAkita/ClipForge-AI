from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Iterable


HOOK_CUES = {
    "tapi", "ternyata", "masalah", "kenapa", "gimana", "caranya", "jangan",
    "kalau", "rahasia", "kesalahan", "penting", "bayangin", "faktanya",
    "but", "why", "how", "mistake", "secret", "never", "actually", "problem",
}
VALUE_CUES = {
    "jadi", "karena", "artinya", "contoh", "pertama", "kedua", "solusi",
    "hasil", "uang", "bisnis", "produk", "pelanggan", "creator", "tips",
    "because", "means", "example", "first", "second", "solution", "result",
}
FILLER_CUES = {"eee", "emm", "anu", "hmm", "uh", "um", "kayak", "gitu"}


@dataclass(slots=True)
class Candidate:
    candidate_id: int
    start: float
    end: float
    text: str
    score: float
    title: str
    hook: str
    reason: str

    def as_dict(self) -> dict:
        return {
            "candidateId": self.candidate_id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "score": round(self.score, 1),
            "title": self.title,
            "hook": self.hook,
            "reason": self.reason,
        }


def _words(text: str) -> list[str]:
    return re.findall(r"[\w'-]+", text.lower(), flags=re.UNICODE)


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _title(text: str) -> str:
    words = _compact(text).split()
    if not words:
        return "Momen menarik"
    phrase = " ".join(words[:9]).rstrip(".,!?;:")
    return phrase[:1].upper() + phrase[1:]


def _hook(text: str) -> str:
    words = _compact(text).split()
    return " ".join(words[:25])


def _score_window(text: str, start: float, end: float, target: float) -> tuple[float, str]:
    words = _words(text)
    if not words:
        return 0.0, "Audio tanpa transkrip"
    unique = len(set(words)) / max(1, len(words))
    cue_hits = sum(word in HOOK_CUES for word in words)
    value_hits = sum(word in VALUE_CUES for word in words)
    filler_hits = sum(word in FILLER_CUES for word in words)
    punctuation = min(4, text.count("?") * 2 + text.count("!"))
    number_signal = 2 if re.search(r"\b\d+[\d.,%]*\b", text) else 0
    duration = max(1.0, end - start)
    duration_fit = max(0.0, 1.0 - abs(duration - target) / max(target, 1.0))
    density = min(1.0, len(words) / max(45.0, duration * 2.0))

    raw = (
        52
        + cue_hits * 3.2
        + value_hits * 1.5
        + punctuation * 1.8
        + number_signal * 1.4
        + unique * 9
        + duration_fit * 8
        + density * 5
        - filler_hits * 1.4
    )
    score = max(35.0, min(98.0, raw))

    reasons = []
    if cue_hits:
        reasons.append("hook kuat")
    if value_hits >= 2:
        reasons.append("punya nilai praktis")
    if punctuation:
        reasons.append("memicu rasa penasaran")
    if number_signal:
        reasons.append("ada detail konkret")
    if not reasons:
        reasons.append("alur ucapan cukup utuh")
    return score, " · ".join(reasons[:3]).capitalize()


def build_candidates(
    segments: Iterable[dict],
    min_duration: float = 24.0,
    max_duration: float = 58.0,
    limit: int = 30,
    source_duration: float | None = None,
    focus: str = "",
) -> list[Candidate]:
    normalized = [
        {
            "start": max(0.0, float(item.get("start", 0))),
            "end": min(float(item.get("end", 0)), source_duration) if source_duration is not None else float(item.get("end", 0)),
            "text": _compact(str(item.get("text", ""))),
        }
        for item in segments
        if float(item.get("end", 0)) > float(item.get("start", 0))
        and _compact(str(item.get("text", "")))
    ]
    if not normalized:
        return []
    normalized = sorted(
        (item for item in normalized if item["end"] > item["start"]),
        key=lambda item: item["start"],
    )
    if not normalized:
        return []

    target = (min_duration + max_duration) / 2
    topics = [set(_words(part)) for part in re.split(r"[,;\n]", focus) if _words(part)]
    if focus.strip() and not topics:
        return []
    raw_candidates: list[Candidate] = []
    # Inspect every speech boundary; sparse sampling can skip a requested topic.
    for start_index in range(len(normalized)):
        start = normalized[start_index]["start"]
        parts: list[str] = []
        end = start
        for segment_index in range(start_index, len(normalized)):
            segment = normalized[segment_index]
            if segment["end"] - start > max_duration:
                break
            parts.append(segment["text"])
            end = segment["end"]
            duration = end - start
            if duration >= min_duration:
                text = _compact(" ".join(parts))
                if topics:
                    words = set(_words(text))
                    if not any(topic.issubset(words) for topic in topics):
                        continue
                score, reason = _score_window(text, start, end, target)
                next_start = normalized[segment_index + 1]["start"] if segment_index + 1 < len(normalized) else end + 1
                sentence_end = bool(re.search(r'[.!?]["\u201d\u2019)]?$', segment["text"]))
                clear_pause = next_start - end >= 0.65
                if sentence_end or clear_pause:
                    score = min(98.0, score + 4)
                else:
                    score = max(1.0, score - 5)
                raw_candidates.append(
                    Candidate(
                        candidate_id=len(raw_candidates) + 1,
                        start=start,
                        end=end,
                        text=text,
                        score=score,
                        title=_title(text),
                        hook=_hook(text),
                        reason=reason,
                    )
                )
                if duration >= target and (sentence_end or clear_pause):
                    break

    # Give the model distinct moments rather than many near-identical windows.
    pool = choose_non_overlapping(raw_candidates, limit, max_overlap=0.5)
    return sorted(pool, key=lambda candidate: candidate.score, reverse=True)


def _overlap_ratio(a: Candidate, b: Candidate) -> float:
    overlap = max(0.0, min(a.end, b.end) - max(a.start, b.start))
    return overlap / max(1.0, min(a.end - a.start, b.end - b.start))


def choose_non_overlapping(candidates: Iterable[Candidate], count: int, *, max_overlap: float = 0.0) -> list[Candidate]:
    if count <= 0:
        return []
    chosen: list[Candidate] = []
    for candidate in sorted(candidates, key=lambda item: item.score, reverse=True):
        if all(_overlap_ratio(candidate, existing) <= max_overlap for existing in chosen):
            chosen.append(candidate)
        if len(chosen) >= count:
            break
    return sorted(chosen, key=lambda item: item.start)


def fallback_candidates(duration: float, count: int, clip_duration: float = 36.0) -> list[Candidate]:
    safe_duration = max(clip_duration, duration)
    count = max(1, count)
    usable = max(0.0, safe_duration - clip_duration)
    positions = [usable * (index + 1) / (count + 1) for index in range(count)]
    results = []
    for index, start in enumerate(positions, start=1):
        end = min(duration, start + clip_duration)
        results.append(
            Candidate(
                candidate_id=index,
                start=round(start, 3),
                end=round(end, 3),
                text="",
                score=max(60.0, 78.0 - index * 2),
                title=f"Kandidat highlight {index}",
                hook="Transkrip belum tersedia — cek momen ini sebelum publish.",
                reason="Fallback berbasis distribusi durasi",
            )
        )
    return results


def normalize_score(score: float) -> int:
    if not math.isfinite(score):
        return 70
    return int(max(1, min(99, round(score))))
