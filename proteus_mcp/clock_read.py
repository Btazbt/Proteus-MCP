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
    cleaned = re.sub(r"(?:\s*\|\s*){2,}", " | ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip(" |")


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


def segment_glyphs(rows):
    """Split a binarized image (rows of '0'/'1', 1 = ink) into glyphs on empty columns."""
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
    """Build a char -> glyph map when the crop shows exactly `known`."""
    glyphs = segment_glyphs(rows)
    if len(glyphs) != len(known):
        return None
    templates = {}
    for glyph, char in zip(glyphs, known):
        templates[char] = ["".join(row) for row in glyph]
    return templates
