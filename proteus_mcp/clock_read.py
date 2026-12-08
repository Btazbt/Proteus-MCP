"""Simulation-clock parsing and glyph matching. No Windows calls."""

from __future__ import annotations

import re

_LABEL = re.compile(r"(?:ANIMATING|PAUSED)\s*[.:]\s*(.{0,64})", re.I)
_HMS = re.compile(r"(\d)\s?(\d):(\d{2}):(\d{2})(?:\.(\d{1,6}))?")
_FIELD = re.compile(r"(\d{2})[.:](\d{2})\s+(\d{2})[.:](\d{1,6})")
_GROUPS = re.compile(r"(\d{2})(\d{2})\s+(\d{2})\s+(\d{4,6})")
_CURSOR = re.compile(
    r"(?:\|\s*)?x\s*:\s*\|?\s*[+-]?\d+(?:\.\d+)?(?:\s*(?:\|\s*)?y\s*:\s*\|?\s*[+-]?\d+(?:\.\d+)?)?",
    re.I,
)
_CURSOR_Y = re.compile(r"(?:\|\s*)?y\s*:\s*\|?\s*[+-]?\d+(?:\.\d+)?", re.I)
def _drop_stray_axis(part):
    """Drop a leftover 'x:' or 'y:' that has no coordinate after it."""
    text = part.strip()
    lower = text.lower()
    if lower in {"x:", "y:"}:
        return ""
    for suffix in (" y:", " x:"):
        if lower.endswith(suffix):
            return text[: -len(suffix)].rstrip()
    return text
# Pause-key delay seen on Proteus 8.16 when no sim clock is available.
# The wall fallback pauses this early so the sim does not run on for another second.
WALL_LEAD_S = 0.6
_BORDER_INK = 0.85
_OCR_DIGIT = str.maketrans({
    "o": "0", "O": "0", "c": "0", "C": "0", "D": "0", "Q": "0",
    "l": "1", "I": "1", "|": "1", "i": "1",
    "s": "5", "S": "5",
    "B": "8",
    "z": "2", "Z": "2",
    "g": "9",
})

_last_clock = None


def reset_clock_monotonic():
    global _last_clock
    _last_clock = None


def accept_monotonic(seconds):
    """Drop a reading that jumps backwards. A return to near zero starts a new run."""
    global _last_clock
    if seconds is None:
        return None
    if _last_clock is None or seconds + 0.05 >= _last_clock or seconds <= 0.25:
        _last_clock = seconds
        return seconds
    return None


def strip_cursor_fields(text):
    """Remove Proteus cursor readouts such as '| x: | -800.0 y: | +4100.0'."""
    if not text:
        return text
    cleaned = _CURSOR.sub(" ", text)
    cleaned = _CURSOR_Y.sub(" ", cleaned)
    parts = []
    for part in cleaned.split("|"):
        part = _drop_stray_axis(part)
        if part:
            parts.append(part)
    return " | ".join(parts)


def _clock_seconds(hours, minutes, seconds, frac=""):
    if hours > 99 or minutes > 59 or seconds >= 60:
        return None
    if frac:
        if len(frac) > 6 or not frac.isdigit():
            return None
        seconds += float("0." + frac)
    return hours * 3600 + minutes * 60 + seconds


def _chunk(text):
    match = _LABEL.search(text or "")
    chunk = match.group(1) if match else (text or "")
    return re.split(r"[\(\{]\s*CPU", chunk, maxsplit=1, flags=re.I)[0]


def elapsed_seconds(status_bar):
    """Parse hh:mm:ss.ffffff. Letter mixups are mapped per field, never by joining groups.

    'PAUSED. CO.CO 03.CCCCCO' is 3.0. '450000' and 'CO.CO 02 50 nnnn' are rejected.
    """
    if not status_bar:
        return None
    norm = _chunk(status_bar).translate(_OCR_DIGIT)
    match = _HMS.search(norm)
    if match:
        hours = int(match.group(1) + match.group(2))
        return _clock_seconds(hours, int(match.group(3)), int(match.group(4)), match.group(5) or "")
    match = _FIELD.search(norm)
    if match:
        return _clock_seconds(int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(4))
    spaced = re.sub(r"[^0-9]+", " ", norm).strip()
    match = _GROUPS.fullmatch(spaced)
    if match:
        return _clock_seconds(int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(4))
    return None


def run_control(clock, target, latency):
    """Coast to about 87 percent, then poll, then pause at target minus pause latency."""
    if clock is None:
        return "no_clock"
    trigger = max(0.0, target - max(0.0, latency))
    if clock >= trigger:
        return "pause"
    if clock >= 0.87 * target:
        return "poll"
    return "coast"


def wall_pause_due(wall, target, lead=WALL_LEAD_S):
    """True when wall time has reached the target minus the pause-key lead."""
    if wall is None:
        return False
    return wall >= max(0.05, target - max(0.0, lead))


def step_remainder(clock, target, latency):
    """After an early pause, resume only when a real clock is still short of the target."""
    if clock is None:
        return "hold"
    if clock + max(0.05, latency) >= target:
        return "hold"
    return "resume"


def _solid_fraction(bits):
    if not bits:
        return 0.0
    return sum(bit == "1" for bit in bits) / len(bits)


def trim_solid_borders(rows, ratio=_BORDER_INK):
    """Drop edge rows and thick edge columns that are nearly solid ink.

    A status-bar border along the bottom joins every glyph into one component.
    A single solid column is left alone so a digit stem is not peeled off.
    Returns (rows, rows_trimmed, cols_trimmed).
    """
    if not rows or not rows[0]:
        return [], 0, 0
    width = min(len(row) for row in rows)
    kept = [row[:width] for row in rows]
    removed_rows = 0
    while kept and (_solid_fraction(kept[0]) >= ratio or _solid_fraction(kept[-1]) >= ratio):
        if _solid_fraction(kept[0]) >= ratio:
            kept = kept[1:]
            removed_rows += 1
            continue
        kept = kept[:-1]
        removed_rows += 1
    removed_cols = 0
    if not kept:
        return [], removed_rows, 0

    def solid_col(index):
        return _solid_fraction("".join(row[index] for row in kept)) >= ratio

    while len(kept[0]) >= 2 and solid_col(0) and solid_col(1):
        kept = [row[1:] for row in kept]
        removed_cols += 1
    while len(kept[0]) >= 2 and solid_col(len(kept[0]) - 1) and solid_col(len(kept[0]) - 2):
        kept = [row[:-1] for row in kept]
        removed_cols += 1
    return kept, removed_rows, removed_cols


def segment_glyphs(rows, trim=True):
    """Split a binarized image (rows of '0'/'1', 1 = ink) into glyphs on empty columns."""
    if trim:
        rows, _rows_trimmed, _cols_trimmed = trim_solid_borders(rows)
    if not rows or not rows[0]:
        return []
    width = len(rows[0])
    ink = [x for x in range(width) if any(row[x] == "1" for row in rows)]
    if not ink:
        return []
    spans = []
    start = prev = ink[0]
    for x in ink[1:]:
        if x > prev + 1:
            spans.append((start, prev))
            start = x
        prev = x
    spans.append((start, prev))
    glyphs = []
    for left, right in spans:
        glyph = [row[left:right + 1] for row in rows]
        if any("1" in row for row in glyph):
            glyphs.append(glyph)
    return glyphs


def _fit(glyph, width, height):
    src_h = len(glyph) or 1
    src_w = len(glyph[0]) or 1
    fitted = []
    for y in range(height):
        sy = min(src_h - 1, int(y * src_h / height))
        row = []
        for x in range(width):
            sx = min(src_w - 1, int(x * src_w / width))
            row.append(glyph[sy][sx])
        fitted.append("".join(row))
    return fitted


def match_glyph(glyph, templates, threshold=0.75):
    if not glyph or not templates:
        return None
    glyph_w = len(glyph[0])
    glyph_h = len(glyph)
    best_char = None
    best_score = threshold
    for char, template in templates.items():
        height = len(template)
        width = len(template[0]) if template else 0
        if width < 1 or abs(glyph_w - width) > 1 or abs(glyph_h - height) > 2:
            continue
        fitted = _fit(glyph, width, height)
        score = sum(
            fitted[y][x] == template[y][x]
            for y in range(height) for x in range(width)
        ) / float(width * height)
        if score > best_score:
            best_score = score
            best_char = char
    return best_char


def read_clock_glyphs(rows, templates):
    chars = []
    for glyph in segment_glyphs(rows):
        char = match_glyph(glyph, templates)
        if char is None:
            return None
        chars.append(char)
    return elapsed_seconds("".join(chars))


def calibrate_templates(rows, known="00:00:00.000000"):
    """Build a char -> glyph map when the crop shows exactly `known`.

    Returns (templates or None, info). info['rows_trimmed'] counts solid border
    rows removed before the glyphs were split.
    """
    trimmed, rows_trimmed, cols_trimmed = trim_solid_borders(rows)
    glyphs = segment_glyphs(trimmed, trim=False)
    info = {
        "rows_trimmed": rows_trimmed,
        "cols_trimmed": cols_trimmed,
        "glyph_count": len(glyphs),
    }
    if len(glyphs) != len(known):
        return None, info
    templates = {}
    for glyph, char in zip(glyphs, known):
        templates[char] = ["".join(row) for row in glyph]
    return templates, info
