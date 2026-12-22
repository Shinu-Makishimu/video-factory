import math
import re
import shutil
import unicodedata
from pathlib import Path

from fontTools.ttLib import TTFont


# Use text files with expansion disabled: FFmpeg never interprets user text as filter syntax.
def validate_text(text, language="vi"):
    text = unicodedata.normalize("NFC", text)
    if not text.strip():
        raise ValueError("Empty text")
    if "\ufffd" in text:
        raise ValueError("Unicode replacement character indicates corrupted text")
    if any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t" for c in text):
        raise ValueError("Unsupported control character")
    if language.lower().startswith("vi"):
        bad = [
            f"U+{ord(c):04X} {unicodedata.name(c, 'UNKNOWN')}"
            for c in text
            if "CYRILLIC" in unicodedata.name(c, "")
        ]
        if bad:
            raise ValueError(
                "Unexpected Cyrillic in Vietnamese text: " + ", ".join(bad)
            )
    return text


def validate_font(font, texts):
    f = TTFont(str(font), lazy=True)
    try:
        coverage = set().union(
            *(set(t.cmap) for t in f["cmap"].tables if t.isUnicode())
        )
    finally:
        f.close()
    missing = sorted(
        {
            c
            for text in texts
            for c in text
            if not c.isspace() and ord(c) not in coverage
        }
    )
    if missing:
        raise ValueError(
            "Font missing glyphs: " + " ".join(f"{c} (U+{ord(c):04X})" for c in missing)
        )


def filters(spec, total, tmp, base=Path(".")):
    """Prepare validated text files and drawtext filters for an existing FFmpeg graph."""
    font = Path(spec["font"])
    if not font.is_absolute():
        font = (base / font).resolve()
    events = spec["events"]
    style = spec.get("style", {})
    if not events:
        raise ValueError("No text events")
    texts = [
        validate_text(e["text"], e.get("language", spec.get("language", "vi")))
        for e in events
    ]
    validate_font(font, texts)
    size = int(style.get("size", 48))
    margin = int(style.get("margin", 40))
    border = int(style.get("border", 2))
    color = style.get("color", "white")
    bordercolor = style.get("border_color", "black")
    if (
        size <= 0
        or margin < 0
        or border < 0
        or not all(
            re.fullmatch(r"#[0-9a-fA-F]{6}|[a-zA-Z]+", x) for x in (color, bordercolor)
        )
    ):
        raise ValueError("Invalid style")
    position = style.get("position", "bottom")
    align = style.get("align", "center")
    margin_x = int(style.get("margin_x", margin))
    if (
        position not in ("top", "center", "bottom")
        or align not in ("left", "center", "right")
        or margin_x < 0
    ):
        raise ValueError("Invalid alignment")
    y = {"top": str(margin), "center": "(h-text_h)/2", "bottom": f"h-text_h-{margin}"}[
        position
    ]
    x = {
        "left": str(margin_x),
        "center": "(w-text_w)/2",
        "right": f"w-text_w-{margin_x}",
    }[align]
    shutil.copyfile(font, tmp / "font.ttf")
    result = []
    for i, (event, text) in enumerate(zip(events, texts)):
        start = float(event["start"])
        end = float(event["end"])
        if not (
            math.isfinite(start)
            and math.isfinite(end)
            and 0 <= start < end <= total + 0.001
        ):
            raise ValueError(f"Invalid event timing {i}, video duration {total}")
        (tmp / f"text{i}.txt").write_text(text, encoding="utf-8", newline="\n")
        result.append(
            f"drawtext=fontfile=font.ttf:textfile=text{i}.txt:expansion=none:fontcolor={color}:fontsize={size}:borderw={border}:bordercolor={bordercolor}:x={x}:y={y}:enable='gte(t,{start})*lt(t,{end})'"
        )
    return result
