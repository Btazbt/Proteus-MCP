"""File-based schematic editing for Proteus 8 .pdsprj projects.

Edits read and write the project archive. They do not click the Proteus GUI.
A successful edit is written atomically, re-parsed, and returned only when
that re-read confirms the change.
"""

from __future__ import annotations

import datetime
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile

from proteus_mcp.donor_index import build_index, find_device, find_symbol, samples_dir
from proteus_mcp.pdsprj_format import (
    GRID,
    TERMINAL_SYMBOLS,
    PdsprjError,
    PdsprjProject,
    _decode_transform,
    _transform_point,
)

_CURSOR_RE = re.compile(
    r"x:\s*\|?\s*([+-]?\d+(?:\.\d+)?).*?y:\s*\|?\s*([+-]?\d+(?:\.\d+)?)",
    re.I | re.S,
)
_CURSOR_PAIR_RE = re.compile(
    r"([+-]\d+\.\d+)\s*(?:y:\s*\|?\s*)?([+-]\d+\.\d+)",
    re.I,
)
_SHEET_STATUS_RE = re.compile(
    r"([A-Za-z0-9_][A-Za-z0-9_ .+-]{0,60})\s+-\s+([^\r\n|]{1,80})"
)


def parse_cursor_coords(text):
    """Read Proteus status-bar cursor x/y. Values are schematic units as displayed."""
    if not text:
        return None
    cleaned = text.replace(",", "")
    match = _CURSOR_RE.search(cleaned)
    if match:
        return float(match.group(1)), float(match.group(2))
    pair = _CURSOR_PAIR_RE.search(cleaned)
    if pair:
        return float(pair.group(1)), float(pair.group(2))
    y_match = re.search(
        r"([+-]?\d+\.\d+)\s*y:\s*\|?\s*([+-]?\d+\.\d+)",
        cleaned,
        re.I,
    )
    if y_match:
        return float(y_match.group(1)), float(y_match.group(2))
    if "y:" in cleaned.lower():
        loose = re.findall(r"[+-]?\d+\.\d+", cleaned)
        if len(loose) >= 2:
            return float(loose[-2]), float(loose[-1])
    return None


def clean_status_text(text):
    """Drop control characters such as BEL and turn separators into spaces."""
    if not text:
        return ""
    cleaned = "".join(ch if ord(ch) >= 32 else " " for ch in str(text))
    cleaned = cleaned.replace("|", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_sheet_status(text):
    """Return (name, title) from a status bar such as 'Power - Power stage'."""
    cleaned = clean_status_text(text)
    if not cleaned:
        return None
    matches = list(_SHEET_STATUS_RE.finditer(cleaned))
    if matches:
        name = matches[-1].group(1).strip().split()[-1]
        title = matches[-1].group(2).strip()
        title = re.split(r"\s{2,}|\bx:", title, maxsplit=1, flags=re.I)[0].strip()
        if name and title:
            return name, title
    tokens = [tok for tok in cleaned.split() if tok.lower() not in ("no", "messages", "message", "message(s)")]
    if not tokens:
        return None
    joined = cleaned.lower()
    if "toolbar" in joined or "schematic capture" in joined:
        return None
    name = tokens[0]
    title = " ".join(tokens[1:]) if len(tokens) > 1 else name
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,40}", name):
        return None
    return name, title


_LAST_PROJECT = ""
_ACTIVE_SHEET = {}
_BACKED_UP = set()
_OPEN_CHECKER = None

_REF_PREFIX = {
    "RES": "R",
    "CAP": "C",
    "CAPACITOR": "C",
    "INDUCTOR": "L",
    "INDUCTORS": "L",
}

# Closest substitutes offered when the requested device is not in any donor.
DEVICE_SUBSTITUTES = {
    "BAT85": ("BAT54", "BAT42", "1N5819", "1N4148"),
}


def remember_project(path):
    global _LAST_PROJECT
    if path:
        _LAST_PROJECT = str(path)


def last_project():
    return _LAST_PROJECT


def set_open_checker(checker):
    """Tests inject a checker. Production uses the process and lock-file scan."""
    global _OPEN_CHECKER
    _OPEN_CHECKER = checker


def _fail(message, **extra):
    payload = {"error": message, "verified": False}
    payload.update(extra)
    return payload


def _ok(status, **extra):
    payload = {"status": status, "verified": True}
    payload.update(extra)
    return payload


def _project_path(args):
    path = (args or {}).get("project_path") or _LAST_PROJECT
    if not path:
        return None, _fail("project_path is required")
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        return None, _fail(f"Project file not found: {path}")
    remember_project(path)
    return path, None


def _flag(args, name, default=False):
    value = (args or {}).get(name, default)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return bool(value)


def _lock_paths(path):
    folder = os.path.dirname(path) or "."
    base = os.path.basename(path)
    stem, _ = os.path.splitext(base)
    return [
        path + ".lock",
        path + ".lck",
        os.path.join(folder, stem + ".lock"),
        os.path.join(folder, ".~lock." + base + "#"),
    ]


def _windows_command_lines():
    if os.name != "nt":
        return []
    try:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name='PDS.EXE'\" | Select-Object -ExpandProperty CommandLine",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]


def _window_titles():
    try:
        from proteus_mcp.server import find_proteus_windows
    except ImportError:
        return []
    try:
        return [window.get("title") or "" for window in find_proteus_windows()]
    except Exception:
        return []


def project_open_reason(path):
    """Why this project looks open in Proteus, or '' when it looks free."""
    if _OPEN_CHECKER is not None:
        return _OPEN_CHECKER(path) or ""
    for lock in _lock_paths(path):
        if os.path.exists(lock):
            return f"lock file present: {lock}"
    needle = os.path.normcase(os.path.abspath(path))
    base = os.path.normcase(os.path.basename(path))
    for command in _windows_command_lines():
        folded = os.path.normcase(command)
        if needle in folded or base in folded:
            return "PDS.EXE command line includes this project"
    for title in _window_titles():
        if base and base in os.path.normcase(title):
            return f"Proteus window title includes {os.path.basename(path)}"
    return ""


def _refuse_if_open(path, args):
    if _flag(args, "force"):
        return None
    reason = project_open_reason(path)
    if reason:
        return _fail(
            "Project is open in Proteus. Close it, or pass force: true.",
            reason=reason,
            project_path=path,
        )
    return None


def _backup_path(path):
    folder = os.path.dirname(path) or "."
    base = os.path.basename(path)
    day = datetime.date.today().strftime("%Y%m%d")
    index = 1
    while True:
        candidate = os.path.join(folder, f"{base}.bak.{day}-{index}")
        if not os.path.exists(candidate):
            return candidate
        index += 1


def _ensure_backup(path):
    key = os.path.normcase(os.path.abspath(path))
    if key in _BACKED_UP:
        return None
    backup = _backup_path(path)
    shutil.copy2(path, backup)
    _BACKED_UP.add(key)
    return backup


def _atomic_write(path, data):
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".pdsprj-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _state_file():
    root = os.environ.get("PROTEUS_MCP_STATE")
    if not root:
        root = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    folder = os.path.join(root, "proteus_mcp")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "active_sheets.json")


def _sheet_key(path):
    return os.path.normcase(os.path.abspath(path))


def _load_active_sheet(path):
    key = _sheet_key(path)
    if key in _ACTIVE_SHEET:
        return _ACTIVE_SHEET[key]
    try:
        with open(_state_file(), encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    value = saved.get(key) if isinstance(saved, dict) else None
    if value is not None:
        _ACTIVE_SHEET[key] = value
    return value


def _store_active_sheet(path, sheet):
    key = _sheet_key(path)
    _ACTIVE_SHEET[key] = sheet
    saved = {}
    try:
        with open(_state_file(), encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            saved = loaded
    except (OSError, json.JSONDecodeError):
        saved = {}
    saved[key] = sheet
    try:
        with open(_state_file(), "w", encoding="utf-8") as handle:
            json.dump(saved, handle)
    except OSError:
        pass


def _sheet_arg(args, path):
    if args.get("sheet") is not None and args.get("sheet") != "":
        sheet = args.get("sheet")
        if isinstance(sheet, str) and sheet.strip().isdigit():
            return int(sheet.strip())
        return sheet
    active = _load_active_sheet(path)
    if active is not None:
        return active
    return 0


def _legacy_error(project):
    """Return an error if this project is older than the CDB v7 writer supports."""
    version = project.cdb.version if project.cdb is not None else None
    meta = project.metadata()
    release = str(meta.get("RELEASE") or "")
    filever = str(meta.get("FILEVER") or "")
    old_release = release.isdigit() and int(release) < 816
    old_filever = filever.isdigit() and int(filever) < 847
    if version is not None and version >= 7 and not old_release and not old_filever:
        return None
    shown = version if version is not None else "missing"
    return _fail(
        f"Project is in an older Proteus format (CDB v{shown}). Open and save it in Proteus 8.16 first.",
        cdb_version=version,
        release=release or None,
        filever=filever or None,
    )


def _load(path):
    try:
        return PdsprjProject.open(path), None
    except (OSError, PdsprjError) as exc:
        return None, _fail(f"Could not read project: {exc}", project_path=path)


def _commit(path, project, verify):
    backup = _ensure_backup(path)
    try:
        _atomic_write(path, project.to_bytes())
    except OSError as exc:
        return _fail(f"Could not write project: {exc}", project_path=path, backup=backup)
    reparsed, err = _load(path)
    if err:
        return _fail("Wrote the project, but the re-read failed.", detail=err.get("error"), backup=backup)
    problem = verify(reparsed)
    if problem:
        return _fail(problem, backup=backup, project_path=path, status="edit_not_verified")
    return backup


def _jsonable(value):
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _wire_connections(project, sheet, file_id):
    names = []
    for component in project.components(sheet):
        for pin in component.get("pins") or []:
            if pin.get("wire") == file_id:
                names.append(f"{component['ref']}.{pin.get('number') or pin.get('name') or pin.get('index')}")
    for terminal in project.terminals(sheet):
        if terminal.get("wire") == file_id:
            names.append(f"TERM:{terminal.get('device')}:{terminal.get('label') or ''}")
    return names


def _stable_wire_id(points, connections):
    """Identify a wire by its endpoints and connections, not by its file offset."""
    if not points:
        ends = []
    else:
        ends = sorted((tuple(points[0]), tuple(points[-1])))
    blob = repr((ends, sorted(connections))).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:16]


def _stable_wire_map(project, sheet):
    mapping = {}
    for wire in project.wires(sheet):
        mapping[wire["id"]] = _stable_wire_id(wire.get("points") or [], _wire_connections(project, sheet, wire["id"]))
    return mapping


def _sheet_snapshot(project, sheet):
    wires = project.wires(sheet)
    mapping = _stable_wire_map(project, sheet)
    stable_wires = []
    for wire in wires:
        item = dict(wire)
        item["id"] = mapping.get(wire["id"], wire["id"])
        stable_wires.append(item)
    components = project.components(sheet)
    for component in components:
        for pin in component.get("pins") or []:
            if pin.get("wire"):
                pin["wire"] = mapping.get(pin["wire"], pin["wire"])
    terminals = project.terminals(sheet)
    for terminal in terminals:
        if terminal.get("wire"):
            terminal["wire"] = mapping.get(terminal["wire"], terminal["wire"])
    labels = project.labels(sheet)
    for label in labels:
        if label.get("wire"):
            label["wire"] = mapping.get(label["wire"], label["wire"])
    return {
        "sheets": project.sheets(),
        "components": components,
        "wires": stable_wires,
        "nets": project.nets(sheet),
        "terminals": terminals,
        "labels": labels,
        "notes": project.notes(sheet),
    }


def tool_proteus_read_schematic(args):
    path, err = _project_path(args)
    if err:
        return err
    project, err = _load(path)
    if err:
        return err
    sheet = _sheet_arg(args or {}, path)
    try:
        snapshot = _sheet_snapshot(project, sheet)
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)
    return _ok(
        "schematic_read",
        project_path=path,
        sheet=sheet,
        metadata=project.metadata(),
        **_jsonable(snapshot),
    )


def tool_proteus_create_sheet(args):
    args = args or {}
    title = (args.get("title") or args.get("name") or "").strip()
    if not title:
        return _fail("name or title is required")
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    name = (args.get("name") or "").strip()
    title = (args.get("title") or name).strip()
    if not title:
        return _fail("name or title is required")
    root_before = project.sheets()[0]
    try:
        created = project.add_sheet(title)
        if name and name != created["dsn_name"]:
            project.rename_sheet(created["dsn_name"], title, dsn_name=name)
            created["dsn_name"] = name
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)

    def verify(reparsed):
        sheets = reparsed.sheets()
        if sheets[0].get("dsn_name") != root_before.get("dsn_name") or sheets[0].get("title") != root_before.get("title"):
            return "Root sheet changed while creating a new sheet."
        match = [sheet for sheet in sheets if sheet.get("title") == title]
        if not match:
            return "New sheet title was not present after re-read."
        if name and not any(sheet.get("dsn_name") == name for sheet in sheets):
            return "New sheet name was not present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    _store_active_sheet(path, created["dsn_name"])
    return _ok(
        "sheet_created",
        project_path=path,
        sheet=created["dsn_name"],
        name=created["dsn_name"],
        title=title,
        backup=backup,
        note="The new sheet has no border.",
    )


def tool_proteus_switch_sheet(args):
    args = args or {}
    name = args.get("sheet")
    if name is None or name == "":
        name = args.get("name")
    if name is None or str(name).strip() == "":
        return _fail("name or sheet is required")
    if isinstance(name, str) and name.strip().isdigit():
        name = int(name.strip())
    path, err = _project_path(args)
    if err:
        return err
    project, err = _load(path)
    if err:
        return err
    try:
        directory, _ = project._resolve_section(name)
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)
    title = (args.get("title") or "").strip()
    backup = None
    if title:
        blocked = _refuse_if_open(path, args)
        if blocked:
            return blocked
        # Sheet title edits on legacy files opened cleanly in the 8.16 hardware test.
        try:
            project.rename_sheet(name, title)
        except PdsprjError as exc:
            return _fail(str(exc), project_path=path)

        def verify(reparsed):
            match = [sheet for sheet in reparsed.sheets() if sheet.get("uid") == directory.uid]
            if not match or match[0].get("title") != title:
                return "Sheet title was not present after re-read."
            return None

        backup = _commit(path, project, verify)
        if isinstance(backup, dict):
            return backup
        project, err = _load(path)
        if err:
            return err
    _store_active_sheet(path, directory.name)
    sheets = project.sheets()
    current = next((sheet for sheet in sheets if sheet.get("dsn_name") == directory.name), None)
    return _ok(
        "sheet_selected",
        project_path=path,
        sheet=directory.name,
        title=(current or {}).get("title"),
        backup=backup,
    )


def _next_ref(project, device):
    prefix = _REF_PREFIX.get(device.upper(), (device[:1] or "U").upper())
    used = set()
    for sheet in project.sheets():
        if not sheet.get("decoded"):
            continue
        for component in project.components(sheet["index"]):
            used.add((component.get("ref") or "").upper())
    number = 1
    while f"{prefix}{number}" in used:
        number += 1
    return f"{prefix}{number}"


def _resolve_donor(project, device, args):
    explicit = args.get("donor_path") or args.get("donor")
    if explicit:
        if not os.path.isfile(explicit):
            return None, _fail(f"Donor project not found: {explicit}")
        return explicit, None
    for sheet in project.sheets():
        if not sheet.get("decoded"):
            continue
        for component in project.components(sheet["index"]):
            if (component.get("device") or "").upper() == device.upper():
                return project.source_path, None
    found = find_device(device, samples=args.get("samples_dir"), donors=args.get("donors"))
    if found:
        return found["path"], None
    suggestions = _device_suggestions(device, args)
    if _flag(args, "substitute") and suggestions:
        replacement = suggestions[0]
        found = find_device(replacement, samples=args.get("samples_dir"), donors=args.get("donors"))
        if found:
            return found["path"], {"requested": device, "placed": replacement, "suggestions": suggestions}
    listed = ", ".join(suggestions) if suggestions else "none"
    return None, _fail(
        f"No donor project places device {device}. Closest donor devices: {listed}. Pass donor_path, or set PROTEUS_DONORS.",
        samples_dir=samples_dir(args.get("samples_dir")),
        suggestions=suggestions,
    )


def _device_family(name):
    upper = (name or "").upper()
    if upper.startswith(("BAT54", "BAT42", "BAT43", "BAT46", "BAT85")) or upper.startswith("1N581"):
        return "schottky"
    if upper.startswith(("1N414", "1N914", "1N4448")):
        return "signal"
    if upper.startswith(("AT89", "PIC1", "ATTINY", "ATMEGA", "STM32")):
        return "mcu"
    if upper in ("RES", "CAP", "CAPACITOR", "INDUCTOR"):
        return upper.lower()
    if upper.startswith("LED"):
        return "led"
    return "other"


def _device_suggestions(device, args):
    index = build_index(samples=args.get("samples_dir"), donors=args.get("donors"))
    wanted = _device_family(device)
    requested = find_device(device, samples=args.get("samples_dir"), donors=args.get("donors"))
    wanted_pins = (requested or {}).get("pin_count")
    ranked = []
    for record in index.get("devices", {}).values():
        name = record.get("device")
        if not name or name.upper() == device.upper():
            continue
        family = _device_family(name)
        if wanted != "other" and family != wanted and not (wanted == "schottky" and family == "signal"):
            continue
        if wanted == "other" and family == "mcu" and _device_family(device) != "mcu":
            continue
        family_rank = 0 if family == wanted else 1
        pin_rank = 0
        if wanted_pins and record.get("pin_count"):
            pin_rank = abs(int(record["pin_count"]) - int(wanted_pins))
        similarity = difflib.SequenceMatcher(None, device.upper(), name.upper()).ratio()
        ranked.append((family_rank, pin_rank, -similarity, name))
    ranked.sort()
    ordered = []
    for _, _, _, name in ranked:
        if name not in ordered:
            ordered.append(name)
    return ordered[:5]


def _donor_component_value(donor, device):
    donor_proj = PdsprjProject.open(donor)
    for sheet in donor_proj.sheets():
        if not sheet.get("decoded"):
            continue
        for component in donor_proj.components(sheet["index"]):
            if (component.get("device") or "").upper() == device.upper():
                return component.get("value") or ""
    return ""


# Proteus default label font height is one grid. Character width is about 0.6 of that.
_TEXT_HEIGHT = GRID
_CHAR_WIDTH = int(0.6 * _TEXT_HEIGHT)
_LABEL_GAP = _CHAR_WIDTH


def _text_width(text):
    return max(1, len(text or "")) * _CHAR_WIDTH


def _label_box(x, y, text):
    return (int(x), int(y), int(x) + _text_width(text) + _LABEL_GAP, int(y) + _TEXT_HEIGHT)


def _boxes_overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _symbol_local_points(project, device):
    points = []
    library = project.dsn.library
    if library is None:
        return points
    for pin in library.device_pins(device):
        points.append((pin["x"], pin["y"]))
        points.append((pin["conn_x"], pin["conn_y"]))
    entry = library.get_device(device)
    if entry is None:
        return points
    raw = entry.raw
    nl = raw[0]
    hdr = 1 + nl
    if hdr + 32 > len(raw):
        return points
    gfx_count = int.from_bytes(raw[hdr + 24:hdr + 28], "little")
    offset = hdr + 32
    for _ in range(gfx_count):
        if offset + 4 > len(raw):
            break
        rlen = int.from_bytes(raw[offset:offset + 4], "little")
        if rlen < 8 or offset + rlen > len(raw):
            break
        body = raw[offset + 4:offset + rlen]
        for pos in range(0, max(0, len(body) - 8), 4):
            x = int.from_bytes(body[pos:pos + 4], "little", signed=True)
            y = int.from_bytes(body[pos + 4:pos + 8], "little", signed=True)
            if x % 2540 or y % 2540:
                continue
            if abs(x) > 20 * GRID or abs(y) > 20 * GRID:
                continue
            points.append((x, y))
        offset += rlen
    return points


def _component_body_box(project, component):
    rot = int(round(float(component.get("rotation") or 0) * 10))
    mirror = int(component.get("mirror") or 0)
    xs = [component["x"]]
    ys = [component["y"]]
    for lx, ly in _symbol_local_points(project, component.get("device") or ""):
        dx, dy = _transform_point(lx, ly, rot, mirror)
        xs.append(component["x"] + dx)
        ys.append(component["y"] + dy)
    for pin in component.get("pins") or []:
        if "x" in pin and "y" in pin:
            xs.append(pin["x"])
            ys.append(pin["y"])
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    # Pin endpoints do not bound a diode triangle or a SOT body. Keep at least
    # half a grid of body on every side of the origin.
    min_x = min(min_x, component["x"] - GRID // 2)
    max_x = max(max_x, component["x"] + GRID // 2)
    min_y = min(min_y, component["y"] - GRID // 2)
    max_y = max(max_y, component["y"] + GRID // 2)
    device = (component.get("device") or "").upper()
    rot = int(round(float(component.get("rotation") or 0))) % 180
    if device.startswith(("1N", "BAT", "LED", "DIODE")) or "DIODE" in device:
        # A horizontal diode body rises about one grid above the pin line.
        # A rotated diode needs the same clearance on the axis across the pins.
        if rot == 90:
            min_x = min(min_x, component["x"] - GRID)
            max_x = max(max_x, component["x"] + GRID)
        else:
            min_y = min(min_y, component["y"] - GRID)
            max_y = max(max_y, component["y"] + GRID)
    return min_x, min_y, max_x, max_y


def _donor_label_offsets(donor, device):
    try:
        donor_proj = donor if isinstance(donor, PdsprjProject) else PdsprjProject.open(donor)
    except (OSError, PdsprjError):
        return None
    for section in donor_proj.dsn.sections:
        if not section.objects:
            continue
        for obj in section.objects:
            if obj.get("type") != "component" or obj.get("device", "").upper() != device.upper():
                continue
            rot, mirror = _decode_transform(obj["transform"])
            origin = obj["origin"]
            offsets = []
            for label in obj["labels"][:2]:
                offsets.append((label["xy"][0] - origin[0], label["xy"][1] - origin[1], rot, mirror))
            return offsets
    return None


def _offset_component_labels(project, sheet, ref, donor=None, device=None):
    """Place ref and value clear of the rotated body, using donor offsets when they fit."""
    components = project.components(sheet)
    match = next((item for item in components if item.get("ref") == ref), None)
    if not match:
        return
    body = _component_body_box(project, match)
    min_x, min_y, max_x, max_y = body
    _, sec = project._resolve_section(sheet)
    target = None
    for obj in sec.objects or []:
        if obj.get("type") == "component" and obj["labels"][0]["text"] == ref:
            target = obj
            break
    if target is None:
        return

    # Always place from this part's body. Donor offsets can sit on another
    # instance and leave the value beside a different part.
    ref_text = target["labels"][0]["text"]
    vertical = (max_y - min_y) > (max_x - min_x)
    mid_y = (min_y + max_y) // 2
    diode = (match.get("device") or "").upper().startswith(("1N", "BAT", "LED", "DIODE"))
    ref_clear = _TEXT_HEIGHT + GRID // 2 if diode else GRID // 2
    if vertical:
        target["labels"][0]["xy"] = [min_x - GRID // 2 - _text_width(ref_text), mid_y]
        target["labels"][1]["xy"] = [max_x + GRID // 2, mid_y]
    else:
        target["labels"][0]["xy"] = [min_x, max_y + ref_clear]
        target["labels"][1]["xy"] = [min_x, min_y - GRID // 2 - _TEXT_HEIGHT]
    if (target["labels"][1].get("text") or "") == "<TEXT>":
        target["labels"][1]["text"] = match.get("value") or target["labels"][1]["text"]
    target["labels"][2]["xy"] = [min_x, min_y - GRID]
    target["labels"][3]["xy"] = [min_x, min_y - 2 * GRID]
    _tidy_sheet_labels(project, sheet)


def _label_hits(label, obstacles):
    text = label.get("text") or ""
    if not text or text == "<TEXT>":
        return False
    box = _label_box(label["xy"][0], label["xy"][1], text)
    # Proteus anchors can sit on either edge of the glyphs, so test both sides.
    flipped = (box[0], label["xy"][1] - _TEXT_HEIGHT, box[2], label["xy"][1])
    return any(_boxes_overlap(box, other) or _boxes_overlap(flipped, other) for other in obstacles)


def _tidy_sheet_labels(project, sheet):
    """Move ref and value labels off neighboring bodies and labels already on the sheet."""
    _, sec = project._resolve_section(sheet)
    components = [obj for obj in sec.objects or [] if obj.get("type") == "component"]
    bodies = {}
    for component in project.components(sheet):
        bodies[component.get("ref")] = _component_body_box(project, component)
    placed_labels = []
    for component in components:
        ref = component["labels"][0]["text"]
        obstacles = [box for other, box in bodies.items() if other != ref]
        obstacles.extend(placed_labels)
        for index in (0, 1):
            label = component["labels"][index]
            for _ in range(8):
                if not _label_hits(label, obstacles):
                    break
                label["xy"][1] += GRID // 2
            if label.get("text"):
                placed_labels.append(_label_box(label["xy"][0], label["xy"][1], label["text"]))
                placed_labels.append((
                    label["xy"][0],
                    label["xy"][1] - _TEXT_HEIGHT,
                    label["xy"][0] + _text_width(label["text"]) + _LABEL_GAP,
                    label["xy"][1],
                ))


def _offset_terminal_label(project, sheet, x, y):
    _, sec = project._resolve_section(sheet)
    for obj in sec.objects or []:
        if obj.get("type") == "terminal" and obj["origin"] == [int(x), int(y)]:
            obj["label"]["xy"] = [int(x) + GRID, int(y) - GRID]
            return


def _offset_wire_label(project, sheet, label, wire_index=None):
    _, sec = project._resolve_section(sheet)
    wires = [obj for obj in sec.objects or [] if obj.get("type") == "wire"]
    chosen = wires[wire_index] if isinstance(wire_index, int) and 0 <= wire_index < len(wires) else None
    for obj in wires:
        if chosen is not None and obj is not chosen:
            continue
        matches = [item for item in obj.get("labels") or [] if item.get("text") == label]
        if chosen is not None and matches:
            matches = matches[-1:]
        for item in matches:
            if not obj.get("points"):
                continue
            points = obj["points"]
            best = None
            for start, end in zip(points, points[1:]):
                if start[0] != end[0] and start[1] != end[1]:
                    continue
                length = abs(end[0] - start[0]) + abs(end[1] - start[1])
                if best is None or length > best[0]:
                    best = (length, start, end)
            if best is None:
                start, end = points[0], points[-1]
            else:
                _, start, end = best
            mid_x = (start[0] + end[0]) // 2
            mid_y = (start[1] + end[1]) // 2
            if start[1] == end[1]:
                item["xy"] = [mid_x, start[1] + 127000]
                item["transform"] = b"\x00\x00\x00\x00\x00\x00"
            else:
                item["xy"] = [start[0] + 127000, mid_y]
                item["transform"] = b"\x84\x03\x00\x00\x00\x00"


def tool_proteus_place_device(args):
    args = args or {}
    device = (args.get("device") or "").strip()
    if not device:
        return _fail("device is required")
    if args.get("x") is None or args.get("y") is None:
        return _fail("x and y are required")
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    donor, substitution = _resolve_donor(project, device, args)
    if substitution and isinstance(substitution, dict) and substitution.get("error"):
        return substitution
    if not donor:
        return substitution
    placed_device = device
    if isinstance(substitution, dict) and substitution.get("placed"):
        placed_device = substitution["placed"]
    sheet = _sheet_arg(args, path)
    ref = (args.get("ref") or "").strip() or _next_ref(project, placed_device)
    if args.get("value") is None:
        value = _donor_component_value(donor, placed_device)
    else:
        value = args.get("value")
    rotation = float(args.get("rotation") or 0)
    try:
        placed = project.add_component_from_donor(
            str(donor),
            placed_device,
            ref,
            str(value),
            int(args["x"]),
            int(args["y"]),
            rotation=rotation,
            sheet=sheet,
            properties=args.get("properties"),
        )
    except (OSError, PdsprjError, ValueError) as exc:
        return _fail(str(exc), project_path=path, donor_path=str(donor))
    _offset_component_labels(project, sheet, ref, donor=donor, device=placed_device)

    def verify(reparsed):
        matches = [item for item in reparsed.components(sheet) if item.get("ref") == ref]
        if not matches:
            return "Placed component was not present after re-read."
        item = matches[0]
        if int(item["x"]) != int(args["x"]) or int(item["y"]) != int(args["y"]):
            return "Placed component coordinates did not match after re-read."
        if item.get("value") != str(value):
            return "Placed component value did not match after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    extra = {}
    if isinstance(substitution, dict) and substitution.get("placed"):
        extra["substitution"] = substitution
    return _ok("device_placed", project_path=path, donor_path=str(donor), backup=backup, **placed, **extra)


def tool_proteus_edit_component(args):
    args = args or {}
    ref = (args.get("ref") or "").strip()
    if not ref:
        return _fail("ref is required")
    if args.get("new_ref") is None and args.get("value") is None and not args.get("properties"):
        return _fail("new_ref, value, or properties is required")
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    sheet = args.get("sheet")
    if sheet is None or sheet == "":
        sheet = _load_active_sheet(path)
    try:
        edited = project.edit_component(
            ref,
            new_ref=args.get("new_ref"),
            new_value=args.get("value"),
            properties=args.get("properties"),
            sheet=sheet,
        )
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)
    wanted_ref = edited["ref"]
    wanted_value = edited["value"]

    def verify(reparsed):
        found = []
        for item_sheet in reparsed.sheets():
            if not item_sheet.get("decoded"):
                continue
            found.extend(reparsed.components(item_sheet["index"]))
        match = [item for item in found if item.get("ref") == wanted_ref]
        if not match:
            return "Edited component was not present after re-read."
        if args.get("value") is not None and match[0].get("value") != wanted_value:
            return "Edited component value did not match after re-read."
        if args.get("new_ref") and any(item.get("ref") == ref and ref != wanted_ref for item in found):
            return "Old component reference was still present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("component_edited", project_path=path, backup=backup, **edited)


def tool_proteus_delete_component(args):
    args = args or {}
    ref = (args.get("ref") or "").strip()
    if not ref:
        return _fail("ref is required")
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    sheet = args.get("sheet")
    if sheet is None or sheet == "":
        sheet = _sheet_arg(args, path)
    try:
        deleted = project.delete_component(ref, sheet=sheet)
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)

    def verify(reparsed):
        remaining = []
        for item_sheet in reparsed.sheets():
            if item_sheet.get("decoded"):
                remaining.extend(reparsed.components(item_sheet["index"]))
        if any(item.get("ref") == ref for item in remaining):
            return "Component was still present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("component_deleted", project_path=path, backup=backup, **deleted)


def _pin_spec(pin):
    """JSON integers are zero-based indexes. Strings stay strings and match pin name or number."""
    if isinstance(pin, bool) or pin is None:
        return pin
    if isinstance(pin, int):
        return pin
    return str(pin).strip()


def _pin_endpoint(project, sheet, ref, pin):
    spec = _pin_spec(pin)
    component = next((item for item in project.components(sheet) if item.get("ref", "").upper() == str(ref).upper()), None)
    if component is None:
        return None
    pins = component.get("pins") or []
    slot = None
    if isinstance(spec, int):
        if 0 <= spec < len(pins):
            slot = spec
    else:
        wanted = str(spec).upper()
        for index, item in enumerate(pins):
            if str(item.get("name") or "").upper() == wanted or str(item.get("number") or "").upper() == wanted:
                slot = index
                break
    if slot is None or slot >= len(pins):
        return None
    chosen = pins[slot]
    pname = chosen.get("name") or chosen.get("number") or str(slot + 1)
    return f"{component['ref']}.{pname}"


def tool_proteus_draw_wire(args):
    args = args or {}
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    sheet = _sheet_arg(args, path)
    points = args.get("points")
    from_ref = args.get("from_ref")
    to_ref = args.get("to_ref")
    before_ids = {wire.get("id") for wire in project.wires(sheet)}
    try:
        if from_ref and to_ref:
            if args.get("from_pin") is None or args.get("to_pin") is None:
                return _fail("from_pin and to_pin are required")
            drawn = project.add_wire(
                from_pin=(from_ref, _pin_spec(args.get("from_pin"))),
                to_pin=(to_ref, _pin_spec(args.get("to_pin"))),
                label=args.get("label") or args.get("name"),
                sheet=sheet,
            )
        elif points and len(points) >= 2:
            coords = []
            for point in points:
                if isinstance(point, dict):
                    coords.append((int(point["x"]), int(point["y"])))
                else:
                    coords.append((int(point[0]), int(point[1])))
            drawn = project.add_wire(points=coords, label=args.get("label") or args.get("name"), sheet=sheet)
        else:
            return _fail("draw_wire needs from_ref/to_ref or at least two points")
    except (PdsprjError, KeyError, TypeError, ValueError) as exc:
        return _fail(str(exc), project_path=path)

    label = args.get("label") or args.get("name")
    if label:
        _offset_wire_label(project, sheet, label)

    def verify(reparsed):
        wires = reparsed.wires(sheet)
        if not wires:
            return "Wire was not present after re-read."
        if from_ref and to_ref:
            left = _pin_endpoint(reparsed, sheet, from_ref, args.get("from_pin"))
            right = _pin_endpoint(reparsed, sheet, to_ref, args.get("to_pin"))
            if not left or not right:
                return "Requested pins were not found after re-read."
            nets = reparsed.nets(sheet)
            joined = any(left in members and right in members for members in nets.values())
            if not joined:
                return f"Pins {left} and {right} were not on the same net after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    reparsed, err = _load(path)
    if err:
        return err
    wanted = {tuple(point) for point in (drawn.get("points") or [])}
    stable = None
    for wire in reparsed.wires(sheet):
        have = {tuple(point) for point in (wire.get("points") or [])}
        if wanted and wanted == have:
            stable = wire
            break
    if stable is None:
        wires = reparsed.wires(sheet)
        stable = wires[-1] if wires else None
    payload = _jsonable(drawn)
    if stable:
        mapping = _stable_wire_map(reparsed, sheet)
        stable_id = mapping.get(stable["id"], stable["id"])
        payload["wire_id"] = stable_id
        payload["id"] = stable_id
        payload["points"] = _jsonable(stable["points"])
    return _ok("wire_drawn", project_path=path, backup=backup, **payload)


def _terminal_donor(project, kind, args):
    symbol = TERMINAL_SYMBOLS.get(str(kind).lower(), str(kind).upper())
    if project.dsn.library is not None and project.dsn.library.has_symbol(symbol):
        return None, None
    explicit = args.get("donor_path") or args.get("donor")
    if explicit:
        return explicit, None
    found = find_symbol(symbol, samples=args.get("samples_dir"), donors=args.get("donors"))
    if found:
        return found, None
    return None, _fail(f"Terminal symbol {symbol} is not in this project and no donor was found.")


def tool_proteus_place_terminal(args):
    args = args or {}
    kind = (args.get("kind") or "").strip()
    if not kind:
        return _fail("kind is required")
    if args.get("x") is None or args.get("y") is None:
        return _fail("x and y are required")
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    donor, err = _terminal_donor(project, kind, args)
    if err:
        return err
    label = args.get("name")
    if label is None:
        label = args.get("label") or ""
    sheet = _sheet_arg(args, path)
    connect = None
    if args.get("connect_ref"):
        connect = (args.get("connect_ref"), _pin_spec(args.get("connect_pin")))
    try:
        placed = project.add_terminal(
            kind,
            int(args["x"]),
            int(args["y"]),
            label=str(label),
            rotation=float(args.get("rotation") or 0),
            donor=donor,
            connect_to_pin=connect,
            sheet=sheet,
        )
    except (PdsprjError, ValueError) as exc:
        return _fail(str(exc), project_path=path)
    if label:
        _offset_terminal_label(project, sheet, args["x"], args["y"])

    def verify(reparsed):
        terminals = reparsed.terminals(sheet)
        if not any(item.get("x") == int(args["x"]) and item.get("y") == int(args["y"]) for item in terminals):
            return "Terminal was not present after re-read."
        if connect is not None:
            endpoint = _pin_endpoint(reparsed, sheet, connect[0], connect[1])
            nets = reparsed.nets(sheet)
            if not endpoint or not any(endpoint in members for members in nets.values()):
                return "Connected pin was not on a net after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    reparsed, err = _load(path)
    if err:
        return err
    saved = next(
        (
            item for item in reparsed.terminals(sheet)
            if item.get("x") == int(args["x"]) and item.get("y") == int(args["y"])
        ),
        None,
    )
    payload = dict(placed)
    if saved and saved.get("wire"):
        mapping = _stable_wire_map(reparsed, sheet)
        stable_id = mapping.get(saved["wire"], saved["wire"])
        payload["wire_id"] = stable_id
        payload["wire"] = stable_id
    return _ok("terminal_placed", project_path=path, backup=backup, **payload)


def _nearest_wire(project, sheet, x, y):
    wires = project.wires(sheet)
    if not wires:
        return None
    best = None
    best_dist = None
    for wire in wires:
        for px, py in wire.get("points") or []:
            dist = abs(int(px) - int(x)) + abs(int(py) - int(y))
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best = wire
        points = wire.get("points") or []
        for start, end in zip(points, points[1:]):
            # Distance to an axis-aligned segment, which is what the writer emits.
            if start[0] == end[0]:
                if min(start[1], end[1]) <= y <= max(start[1], end[1]):
                    dist = abs(int(start[0]) - int(x))
                else:
                    dist = min(abs(start[1] - y), abs(end[1] - y)) + abs(start[0] - x)
            elif start[1] == end[1]:
                if min(start[0], end[0]) <= x <= max(start[0], end[0]):
                    dist = abs(int(start[1]) - int(y))
                else:
                    dist = min(abs(start[0] - x), abs(end[0] - x)) + abs(start[1] - y)
            else:
                dist = abs(start[0] - x) + abs(start[1] - y)
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best = wire
    if best is None or best_dist is None or best_dist > GRID:
        return None
    return best["index"]


def tool_proteus_place_net_label(args):
    args = args or {}
    name = (args.get("name") or args.get("label") or "").strip()
    if not name:
        return _fail("name is required")
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    sheet = _sheet_arg(args, path)
    wire_index = args.get("wire_index")
    try:
        if wire_index is None:
            if args.get("x") is None or args.get("y") is None:
                return _fail("wire_index or x and y are required")
            wire_index = _nearest_wire(project, sheet, int(args["x"]), int(args["y"]))
            if wire_index is None:
                return _fail("No wire is close enough to those coordinates.")
        wire_index = int(wire_index)
        placed = project.add_net_label(
            wire_index,
            name,
            x=None if args.get("x") is None else int(args["x"]),
            y=None if args.get("y") is None else int(args["y"]),
            sheet=sheet,
        )
    except (PdsprjError, ValueError) as exc:
        return _fail(str(exc), project_path=path)
    _offset_wire_label(project, sheet, name, wire_index)
    wires_now = project.wires(sheet)
    chosen_id = wires_now[wire_index]["id"] if 0 <= wire_index < len(wires_now) else None
    placed_label = next(
        (item for item in project.labels(sheet) if item.get("text") == name and item.get("wire") == chosen_id),
        None,
    )
    if placed_label:
        placed["x"] = placed_label["x"]
        placed["y"] = placed_label["y"]

    def verify(reparsed):
        labels = reparsed.labels(sheet)
        if not any(item.get("text") == name for item in labels):
            return "Net label was not present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    reparsed, err = _load(path)
    if err:
        return err
    wires = reparsed.wires(sheet)
    chosen = None
    if 0 <= int(wire_index) < len(wires):
        chosen = wires[int(wire_index)]
    saved = None
    if chosen is not None:
        saved = next(
            (
                item for item in reparsed.labels(sheet)
                if item.get("text") == name and item.get("wire") == chosen.get("id")
            ),
            None,
        )
    payload = dict(placed)
    if chosen is not None:
        mapping = _stable_wire_map(reparsed, sheet)
        payload["wire_id"] = mapping.get(chosen.get("id"), chosen.get("id"))
        payload["wire"] = payload["wire_id"]
        payload["wire_index"] = int(wire_index)
    if saved:
        payload["x"] = saved["x"]
        payload["y"] = saved["y"]
    return _ok("net_label_placed", project_path=path, backup=backup, **payload)


def tool_proteus_add_note(args):
    args = args or {}
    text = args.get("text")
    if text is None or str(text) == "":
        return _fail("text is required")
    if args.get("x") is None or args.get("y") is None:
        return _fail("x and y are required")
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    legacy = _legacy_error(project)
    if legacy:
        return legacy
    sheet = _sheet_arg(args, path)
    try:
        placed = project.add_note(str(text), int(args["x"]), int(args["y"]), sheet=sheet)
    except (PdsprjError, ValueError) as exc:
        return _fail(str(exc), project_path=path)

    def verify(reparsed):
        notes = reparsed.notes(sheet)
        if not any(item.get("text") == str(text) for item in notes):
            return "Note was not present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("note_added", project_path=path, backup=backup, **placed)


def tool_proteus_save_project(args):
    """Edits are already on disk. Re-read the file and confirm it still parses."""
    args = args or {}
    path, err = _project_path(args)
    if err:
        return err
    blocked = _refuse_if_open(path, args)
    if blocked:
        return blocked
    project, err = _load(path)
    if err:
        return err
    try:
        sheets = project.sheets()
        for sheet in sheets:
            if sheet.get("decoded"):
                _tidy_sheet_labels(project, sheet["index"])
        project.save(path)
    except (PdsprjError, OSError) as exc:
        return _fail(str(exc), project_path=path)
    return _ok(
        "saved",
        project_path=path,
        sheets=[{"name": sheet.get("dsn_name"), "title": sheet.get("title")} for sheet in sheets],
        component_count=sum(
            len(project.components(sheet["index"])) for sheet in sheets if sheet.get("decoded")
        ),
    )


SCHEMATIC_TOOLS = [
    {
        "name": "proteus_read_schematic",
        "description": "Read sheets, components, wires, nets, terminals, labels, and notes from a .pdsprj file. Does not launch Proteus.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to the .pdsprj file."},
                "sheet": {"description": "Sheet index, DSN name, or title. Defaults to the active sheet, then the first sheet."},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_read_schematic,
    },
    {
        "name": "proteus_create_sheet",
        "description": "Add a root sheet to a .pdsprj file and make it the active sheet. The new sheet has no border. Refuses if Proteus has the file open unless force is true.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "DSN sheet name for the new sheet only. The root sheet is not renamed. Title defaults to this name when title is omitted."},
                "title": {"type": "string", "description": "Sheet title stored in ROOT.CDB."},
                "project_path": {"type": "string"},
                "force": {"type": "boolean", "description": "Edit even if Proteus appears to have the file open."},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_create_sheet,
    },
    {
        "name": "proteus_switch_sheet",
        "description": "Select the active sheet for later edits. Pass title to rename that sheet. This does not click the Proteus window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Sheet DSN name, title, or index."},
                "sheet": {"description": "Same as name."},
                "title": {"type": "string", "description": "Optional new sheet title."},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_switch_sheet,
    },
    {
        "name": "proteus_place_device",
        "description": "Place a device by cloning it from a donor project. The donor is donor_path, this project if the device is already placed, or the samples index. Coordinates are 10 nm units.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Device name such as RES, CAP, or 1N4148."},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "rotation": {"type": "number", "description": "Degrees counter-clockwise. Default 0."},
                "ref": {"type": "string", "description": "Reference. Assigned automatically when omitted."},
                "value": {"type": "string"},
                "properties": {"type": "object"},
                "sheet": {"description": "Sheet index, DSN name, or title."},
                "donor_path": {"type": "string"},
                "samples_dir": {"type": "string"},
                "donors": {"description": "Extra donor project path or folder."},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
                "substitute": {"type": "boolean", "description": "When the device is missing, place the closest donor device of the same class and report the substitution."},
            },
            "required": ["device", "x", "y", "project_path"],
        },
        "handler": tool_proteus_place_device,
    },
    {
        "name": "proteus_edit_component",
        "description": "Change a component reference, value, or properties in the .pdsprj file and re-read to verify.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "new_ref": {"type": "string"},
                "value": {"type": "string"},
                "properties": {"type": "object"},
                "sheet": {"description": "Sheet index, DSN name, or title."},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["ref", "project_path"],
        },
        "handler": tool_proteus_edit_component,
    },
    {
        "name": "proteus_draw_wire",
        "description": "Add a wire between two component pins, or along a polyline of points. Wiring into the middle of an existing wire is not supported.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_ref": {"type": "string"},
                "from_pin": {"description": "Pin name, pin number, or zero-based index."},
                "to_ref": {"type": "string"},
                "to_pin": {"description": "Pin name, pin number, or zero-based index."},
                "points": {"type": "array", "description": "Polyline of {x, y} points."},
                "label": {"type": "string"},
                "sheet": {"description": "Sheet index, DSN name, or title."},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_draw_wire,
    },
    {
        "name": "proteus_place_terminal",
        "description": "Place a ground, power, input, output, or other terminal. Optionally connect it to a component pin.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "ground, power, input, output, default, bus, or a $TER symbol name."},
                "name": {"type": "string", "description": "Terminal label."},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "rotation": {"type": "number"},
                "connect_ref": {"type": "string"},
                "connect_pin": {},
                "sheet": {},
                "donor_path": {"type": "string"},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["kind", "x", "y", "project_path"],
        },
        "handler": tool_proteus_place_terminal,
    },
    {
        "name": "proteus_place_net_label",
        "description": "Attach a net label to a wire. Pass wire_index, or x and y to choose the nearest wire.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "wire_index": {"type": "integer"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "sheet": {},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["name", "project_path"],
        },
        "handler": tool_proteus_place_net_label,
    },
    {
        "name": "proteus_add_note",
        "description": "Add a script/note block at schematic coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "sheet": {},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["text", "x", "y", "project_path"],
        },
        "handler": tool_proteus_add_note,
    },
    {
        "name": "proteus_save_project",
        "description": "Re-read a .pdsprj file after file edits. Schematic edits are already written; this confirms the archive still parses.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_save_project,
    },
    {
        "name": "proteus_delete_component",
        "description": "Delete a component and the wires attached to its pins, then re-read the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "sheet": {},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["ref", "project_path"],
        },
        "handler": tool_proteus_delete_component,
    },
]
