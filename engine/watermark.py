from __future__ import annotations

import math
import unicodedata
from pathlib import Path


def normalize_watermark(value: object) -> dict:
    if value is None:
        return {"enabled": False, "text": "", "style": "moving"}
    if not isinstance(value, dict) or not isinstance(value.get("enabled", False), bool):
        raise ValueError("Pengaturan watermark tidak valid.")
    text = value.get("text", "")
    if not isinstance(text, str) or len(text) > 60 or any(unicodedata.category(char).startswith("C") for char in text):
        raise ValueError("Nama watermark maksimal 60 karakter, tanpa baris baru atau karakter kontrol.")
    text = text.strip()
    style = value.get("style", "moving")
    if style not in {"moving", "corner"}:
        raise ValueError("Pilih watermark bergerak atau tetap.")
    if value.get("enabled", False) and not text:
        raise ValueError("Isi nama akun untuk watermark.")
    return {"enabled": value.get("enabled", False), "text": text, "style": style}


def _ass_time(seconds: float) -> str:
    ticks = round(seconds * 100)
    return f"{ticks // 360000}:{ticks // 6000 % 60:02}:{ticks // 100 % 60:02}.{ticks % 100:02}"


def watermark_filter(destination: Path, width: int, height: int, duration: float, value: object) -> str:
    config = normalize_watermark(value)
    if not config["enabled"]:
        return ""
    # User text is an ASS literal, never an override tag or an FFmpeg expression.
    text = config["text"].replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    font = max(16, round(min(width, height) * min(0.033, 1.25 / max(1, len(text)))))
    scale_x = min(100, int(width * 0.82 / (max(1, len(text)) * font) * 100))
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Handle,Arial,{font},&H30FFFFFF,&H30FFFFFF,&H80000000,&H00000000,1,0,0,0,{scale_x},100,0,0,1,1,0,5,0,0,0,1",
        f"Style: Trace,Arial,{font},&HCCFFFFFF,&HCCFFFFFF,&HE0000000,&H00000000,0,0,0,0,{scale_x},100,0,0,1,0.5,0,5,0,0,0,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    edge = min(width / 2, width * 0.06 + len(text) * font * scale_x / 200)
    if config["style"] == "moving":
        for index in range(math.ceil(duration / 5)):
            x = round(max(width * 0.3, edge) if index % 2 == 0 else min(width * 0.6, width - edge))
            y = round(height * (0.42 if index % 2 == 0 else 0.6))
            end = min(duration, (index + 1) * 5)
            lines.append(f"Dialogue: 1,{_ass_time(index * 5)},{_ass_time(end)},Handle,,0,0,0,,{{\\pos({x},{y})}}{text}")
        lines.append(f"Dialogue: 0,0:00:00.00,{_ass_time(duration)},Trace,,0,0,0,,{{\\pos({width // 2},{round(height * 0.54)})}}{text}")
    else:
        lines.append(f"Dialogue: 1,0:00:00.00,{_ass_time(duration)},Handle,,0,0,0,,{{\\pos({round(max(width * 0.3, edge))},{round(height * 0.18)})}}{text}")
    path = destination.with_suffix(".watermark.ass")
    path.write_text("\n".join(lines), encoding="utf-8")
    escaped = str(path.resolve()).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    return f"subtitles='{escaped}'"
