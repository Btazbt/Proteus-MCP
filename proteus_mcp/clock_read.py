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
# Do not treat the minutes of a following clock ('y: | 00:01:19') as a coordinate.
_CURSOR_Y = re.compile(
    r"(?:\|\s*)?y\s*:\s*\|?\s*[+-]?\d+(?:\.\d+)?(?!\d*:)",
    re.I,
)
_BARE_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
# 0.6 s key delay plus the 0.15–0.20 s the 8.16 wall fallback still ran past a 2 s target.
WALL_LEAD_S = 0.8
_SOLID = 0.70
# Measured on Proteus 8.16: a digit is about 6 px, and '.' / ':' are about 1 px.
DIGIT_PITCH = 6
MARK_MAX = 2
# Sim seconds per wall second on the family PC when the status clock could not be read.
DEFAULT_SIM_WALL_RATE = 0.78
TEMPLATE_VERSION = 2
# PAUSED: occupied crop columns 10-54 when the inset was 100, so the digits
# began 49 px further right. ANIMATING: is three letters longer at ~6 px each.
CLOCK_INSET_PAUSED = 149
CLOCK_INSET_ANIMATING = CLOCK_INSET_PAUSED + 19


def _drop_stray_axis(part):
    """Drop a leftover 'x:'/'y:' or a bare coordinate such as '+3700.0'."""
    text = part.strip()
    lower = text.lower()
    for suffix in (" y:", " x:"):
        if lower.endswith(suffix):
            text = text[: -len(suffix)].rstrip()
            lower = text.lower()
            break
    if not text or lower in {"x:", "y:"} or _BARE_NUMBER.match(text):
        return ""
    return text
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


def combine_status_text(ocr_text, clock_text):
    """Join a status-bar label with a template clock.

    Cursor fields are removed from the OCR text first. The clock is appended
    with a space, not ' | ', so a leftover 'y:' cannot swallow the minutes.
    """
    label = strip_cursor_fields(ocr_text) if ocr_text else ""
    clock = (clock_text or "").strip()
    if label and clock:
        return f"{label} {clock}".strip()
    return label or clock or None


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


def wall_limit(target, rate=None, lead=WALL_LEAD_S):
    """Wall time at which a clockless run should pause.

    `rate` is sim seconds per wall second. The default is the 0.78 measured on
    Proteus 8.16, so the pause is not taken a lead early of wall time.
    """
    used = rate if rate and rate > 0 else DEFAULT_SIM_WALL_RATE
    return max(0.05, float(target) / used)


def sim_wall_rate(clock_before, clock_after, wall_elapsed):
    """Sim seconds advanced per wall second, or None when a clock reading is missing."""
    if clock_before is None or clock_after is None or wall_elapsed is None or wall_elapsed <= 0.05:
        return None
    delta = clock_after - clock_before
    if delta <= 0:
        return None
    return min(2.0, max(0.2, delta / wall_elapsed))


def step_remainder(clock, target, latency):
    """After an early pause, resume only when a real clock is still short of the target."""
    if clock is None:
        return "hold"
    if clock + max(0.05, latency) >= target:
        return "hold"
    return "resume"


def update_plan_lead(lead, elapsed, target):
    """Move the pause lead by how far this run's duration missed the target.

    `elapsed` is pause-clock minus start-clock, not the absolute clock.
    A jump of more than a second is ignored so a misread cannot pin the lead.
    """
    if elapsed is None or target is None:
        return lead
    error = elapsed - target
    if abs(error) > 1.0:
        return lead
    # The pause lead is the sim-time latency. It has to be allowed to grow
    # past 0.5 s; a cap there froze the lead while runs still landed 0.25 s late.
    return min(1.5, max(0.0, lead + error))


def run_elapsed(start_clock, end_clock):
    """Seconds this run advanced. None when either clock is missing."""
    if start_clock is None or end_clock is None:
        return None
    delta = end_clock - start_clock
    if delta < 0:
        return None
    return round(delta, 3)


def _solid_fraction(bits):
    if not bits:
        return 0.0
    return sum(bit == "1" for bit in bits) / len(bits)


def _crop_to_ink(rows):
    if not rows or not rows[0]:
        return [], 0, 0, 0, 0
    height = len(rows)
    width = len(rows[0])
    ink_rows = [y for y in range(height) if "1" in rows[y]]
    if not ink_rows:
        return [], height, 0, width, 0
    top, bottom = ink_rows[0], ink_rows[-1]
    ink_cols = [x for x in range(width) if any(rows[y][x] == "1" for y in range(top, bottom + 1))]
    if not ink_cols:
        return [], height, 0, width, 0
    left, right = ink_cols[0], ink_cols[-1]
    cropped = [row[left:right + 1] for row in rows[top:bottom + 1]]
    return cropped, top, height - 1 - bottom, left, width - 1 - right


def _drop_edge_components(rows):
    """Clear components that touch the top or bottom while interior ink remains.

    A border line under blank rows, and faint junk along the bottom, touch the
    crop edge. Digit glyphs sitting between them do not.
    """
    if not rows or not rows[0]:
        return rows
    height = len(rows)
    width = len(rows[0])
    grid = [list(row) for row in rows]
    seen = [[False] * width for _ in range(height)]
    components = []

    def neighbors(y, x):
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                ny, nx = y + dy, x + dx
                if 0 <= ny < height and 0 <= nx < width:
                    yield ny, nx

    for y in range(height):
        for x in range(width):
            if grid[y][x] != "1" or seen[y][x]:
                continue
            stack = [(y, x)]
            seen[y][x] = True
            cells = []
            touches_edge = False
            min_x = max_x = x
            min_y = max_y = y
            while stack:
                cy, cx = stack.pop()
                cells.append((cy, cx))
                if cy == 0 or cy == height - 1:
                    touches_edge = True
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy
                for ny, nx in neighbors(cy, cx):
                    if not seen[ny][nx] and grid[ny][nx] == "1":
                        seen[ny][nx] = True
                        stack.append((ny, nx))
            components.append((cells, touches_edge, max_x - min_x + 1, max_y - min_y + 1))
    interior_ink = sum(len(cells) for cells, touches, _span, _tall in components if not touches)
    total_ink = sum(len(cells) for cells, _touches, _span, _tall in components)
    # A tight glyph crop touches the frame, so only clear edge ink when the
    # digits themselves sit inside the frame.
    if total_ink == 0 or interior_ink < 0.4 * total_ink:
        return rows
    limit = max(6, int(0.25 * height))
    for cells, touches_edge, span, tall in components:
        if touches_edge and tall <= limit:
            for cy, cx in cells:
                grid[cy][cx] = "0"
        elif span >= int(0.65 * width) and tall <= 2:
            for cy, cx in cells:
                grid[cy][cx] = "0"
    return ["".join(row) for row in grid]


def trim_solid_borders(rows, ratio=_SOLID):
    """Remove blank margins, solid edge lines, and junk that touches the crop edge.

    Proteus clock crops have blank rows, then a solid line a few rows in, then
    the digits, then a low-ink band at the bottom. Peeling only a solid row that
    is already the outer edge never reaches that line.
    Returns (rows, rows_trimmed, cols_trimmed).
    """
    if not rows or not rows[0]:
        return [], 0, 0
    width = min(len(row) for row in rows)
    kept = [row[:width] for row in rows]
    cleared = []
    for row in kept:
        # A full-width line joins every glyph. Digit rows keep gaps, so they stay under this.
        if _solid_fraction(row) >= ratio:
            cleared.append("0" * width)
        else:
            cleared.append(row)
    cleared = _drop_edge_components(cleared)
    cropped, top, bottom, left, right = _crop_to_ink(cleared)
    return cropped, top + bottom, left + right


def _column_runs(rows):
    if not rows or not rows[0]:
        return []
    width = len(rows[0])
    runs = []
    x = 0
    while x < width:
        if not any(row[x] == "1" for row in rows):
            x += 1
            continue
        start = x
        while x < width and any(row[x] == "1" for row in rows):
            x += 1
        runs.append((start, x - 1))
    return runs


def digit_origin(rows):
    """Column where the clock digits start, after a PAUSED:/ANIMATING: label if it is in the crop."""
    runs = _column_runs(rows)
    if not runs:
        return 0
    for index, (start, end) in enumerate(runs):
        if end - start + 1 > MARK_MAX:
            continue
        # Only the first narrow mark can be the label colon. A later ':' is part of the time.
        if index == 0:
            if len(runs) > 1 and runs[1][0] - end - 1 >= 2:
                return runs[1][0]
            return runs[0][0]
        word = runs[index - 1][1] - runs[0][0] + 1
        if word >= 18 and index + 1 < len(runs):
            return runs[index + 1][0]
        break
    return runs[0][0]


def crop_clock_digits(rows):
    origin = digit_origin(rows)
    if origin <= 0 or not rows:
        return rows, 0
    return [row[origin:] for row in rows], origin


def measure_digit_pitch(run_widths, default=DIGIT_PITCH):
    """Pitch that divides the wide runs into digit-sized pieces. Defaults to 6 px."""
    wide = [width for width in run_widths if width >= default]
    if not wide:
        return default
    best = default
    best_key = None
    for pitch in range(default - 2, default + 3):
        if pitch < 4:
            continue
        error = 0.0
        ok = True
        for width in wide:
            count = max(1, int(round(width / float(pitch))))
            piece = width / float(count)
            if piece < 3 or piece > pitch + 2:
                ok = False
                break
            error += abs(width / float(pitch) - count)
        if not ok:
            continue
        key = (round(error, 3), abs(pitch - default))
        if best_key is None or key < best_key:
            best_key = key
            best = pitch
    return best


def _split_run(left, right, pitch):
    """Split a glued digit run into round(width/pitch) equal pieces."""
    width = right - left + 1
    count = max(1, int(round(width / float(pitch))))
    if count <= 1:
        return [(left, right)]
    pieces = []
    for index in range(count):
        start = left + int(round(index * width / float(count)))
        end = left + int(round((index + 1) * width / float(count))) - 1
        if end >= start:
            pieces.append((start, end))
    return pieces or [(left, right)]


def _clock_runs(runs, pitch):
    """Drop leftover label ink to the left of the first digit-sized run."""
    for index, (start, end) in enumerate(runs):
        if end - start + 1 >= pitch:
            return runs[index:]
    return runs


def segment_glyphs(rows, trim=True):
    """Split a binarized image (rows of '0'/'1', 1 = ink) into glyphs on empty columns."""
    if trim:
        rows, _rows_trimmed, _cols_trimmed = trim_solid_borders(rows)
        rows, _skipped = crop_clock_digits(rows)
    if not rows or not rows[0]:
        return []
    runs = _column_runs(rows)
    pitch = measure_digit_pitch([end - start + 1 for start, end in runs])
    glyphs = []
    for left, right in _clock_runs(runs, pitch):
        for piece_left, piece_right in _split_run(left, right, pitch):
            glyph = [row[piece_left:piece_right + 1] for row in rows]
            if any("1" in row for row in glyph):
                glyphs.append(glyph)
    return glyphs


def glyph_width_ok(char, glyph):
    """A digit is about 6 px. A dot or colon is about 1 px. A glued pair is not one glyph."""
    if not glyph or not glyph[0]:
        return False
    width = len(glyph[0])
    if any(len(row) != width for row in glyph):
        return False
    if char in ".:":
        return 1 <= width <= MARK_MAX + 1
    if char.isdigit():
        return 3 <= width <= DIGIT_PITCH + 2
    return False


def templates_valid(glyphs):
    """True when a saved map has plausible widths. An unversioned file is not passed here."""
    if not isinstance(glyphs, dict) or not glyphs:
        return False
    for key, glyph in glyphs.items():
        if not isinstance(key, str) or not isinstance(glyph, list):
            return False
        if not glyph_width_ok(key, glyph):
            return False
    return "0" in glyphs and ":" in glyphs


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


# A different digit can share most pixels with the nearest template. Below this
# the glyph is unreadable; never substitute the nearest character.
MATCH_THRESHOLD = 0.92


def match_score(glyph, template):
    if not glyph or not template or not glyph[0] or not template[0]:
        return 0.0
    height = len(template)
    width = len(template[0])
    fitted = _fit(glyph, width, height)
    return sum(
        fitted[y][x] == template[y][x]
        for y in range(height) for x in range(width)
    ) / float(width * height)


def match_glyph(glyph, templates, threshold=MATCH_THRESHOLD):
    """Return the template character only when the match clears `threshold`."""
    if not glyph or not templates:
        return None
    glyph_w = len(glyph[0])
    glyph_h = len(glyph)
    best_char = None
    best_score = threshold
    for char, template in templates.items():
        if not template or not template[0]:
            continue
        if abs(glyph_w - len(template[0])) > 1 or abs(glyph_h - len(template)) > 2:
            continue
        score = match_score(glyph, template)
        if score >= best_score:
            best_score = score
            best_char = char
    return best_char


def merge_templates(existing, new):
    """Keep glyphs already learned. New characters fill gaps and refresh matches."""
    merged = {}
    if existing:
        merged.update(existing)
    if new:
        merged.update(new)
    return merged


def missing_digits(templates):
    have = templates or {}
    return [digit for digit in "0123456789" if digit not in have]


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
    trimmed, skipped = crop_clock_digits(trimmed)
    glyphs = segment_glyphs(trimmed, trim=False)
    info = {
        "rows_trimmed": rows_trimmed,
        "cols_trimmed": cols_trimmed + skipped,
        "glyph_count": len(glyphs),
    }
    if len(glyphs) != len(known):
        return None, info
    templates = {}
    for glyph, char in zip(glyphs, known):
        if not glyph_width_ok(char, glyph):
            info["rejected"] = "width"
            return None, info
        templates[char] = ["".join(row) for row in glyph]
    if not templates_valid(templates):
        info["rejected"] = "width"
        return None, info
    return templates, info
