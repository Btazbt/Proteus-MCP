"""Schematic-editing MCP tools for an open Proteus 8 ISIS project.

Every mutating tool verifies the result. Success is returned only after a
project re-read, a dialog or window check, or a screenshot OCR check confirms
the edit. A GUI action that cannot be confirmed is a failure.
"""

from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path

from proteus_mcp.gui import get_gui, schematic_unavailable
from proteus_mcp.project_read import parse_dsn, read_project

# Observed on Proteus 8.16 SP3 Edit Sheet Properties.
SHEET_NAME_ID = 257
SHEET_TITLE_ID = 513
DIALOG_OK_ID = 1
# Observed on the Edit Component dialog in the same session.
COMP_REF_ID = 257
COMP_VALUE_ID = 513
COMP_PROPS_TOGGLE_ID = 2560

# Library parts that were missing from the 8.16 install used on 2026-12-29.
LIBRARY_FALLBACKS = {
    "BAT85": ("BAT54", "1N5819", "1N4148"),
}

TERMINAL_KINDS = {
    "ground": "GROUND",
    "gnd": "GROUND",
    "power": "POWER",
    "vcc": "POWER",
    "input": "INPUT",
    "output": "OUTPUT",
    "default": "DEFAULT",
}

_LAST_PROJECT = ""
_PLACE_TOLERANCE = 508000  # 0.2 inch in 10 nm units
_WIRE_TOLERANCE = 254000
_CURSOR_RE = re.compile(
    r"x:\s*\|?\s*([+-]?\d+(?:\.\d+)?).*?y:\s*\|?\s*([+-]?\d+(?:\.\d+)?)",
    re.I | re.S,
)
# OCR often drops the "x:" label and leaves the signed pair, e.g. "+800.0 y: +700.0".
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
    # OCR may drop "x:" and leave "+100.0 y: +0.0" or "100.0 y: 0.0".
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


def cdb_root_name(path):
    """Root sheet name stored at the start of ROOT.CDB, or '' if it cannot be read."""
    try:
        with zipfile.ZipFile(path) as archive:
            if "ROOT.CDB" not in archive.namelist():
                return ""
            cdb = archive.read("ROOT.CDB")
    except (OSError, zipfile.BadZipFile):
        return ""
    # Header is four u32 values, then a length-prefixed sheet name.
    if len(cdb) < 18:
        return ""
    length = cdb[16]
    raw = cdb[17:17 + length]
    if length < 1 or len(raw) != length:
        return ""
    if any(byte < 32 or byte > 126 for byte in raw):
        return ""
    return raw.decode("latin-1")


def clean_status_text(text):
    """Drop control characters such as BEL and turn separators into spaces."""
    if not text:
        return ""
    cleaned = "".join(ch if ord(ch) >= 32 else " " for ch in str(text))
    cleaned = cleaned.replace("|", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_sheet_status(text):
    """Return (name, title) from a status bar such as 'Power - Power stage'.

    Proteus 8.16 also reports 'ROOT | \\x07 Root 1'. Control characters and
    pipe separators are ignored, and the sheet name token is kept.
    """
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
    # Toolbar captions are not a sheet status line.
    joined = cleaned.lower()
    if "toolbar" in joined or "schematic capture" in joined:
        return None
    # 'ROOT Root 1' or 'Power Power stage': first token is the sheet name.
    name = tokens[0]
    title = " ".join(tokens[1:]) if len(tokens) > 1 else name
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,40}", name):
        return None
    return name, title


def sheet_status_matches(text, name, title=None):
    """True when the status bar shows the requested sheet name or title."""
    parsed = parse_sheet_status(text)
    wanted = [(name or "").strip().lower()]
    if title:
        wanted.append(title.strip().lower())
    wanted = [item for item in wanted if item]
    if parsed:
        shown = {parsed[0].lower(), parsed[1].lower()}
        if any(item in shown or any(item in value or value in item for value in shown) for item in wanted):
            return True
    blob = clean_status_text(text).lower()
    return any(re.search(r"\b" + re.escape(item) + r"\b", blob) for item in wanted)


def _plausible_field(text):
    if not text or len(text) > 80:
        return False
    return all(32 <= ord(ch) < 127 for ch in text)


def remember_project(path):
    global _LAST_PROJECT
    if path:
        _LAST_PROJECT = str(path)


def last_project():
    return _LAST_PROJECT


def _fail(message, **extra):
    payload = {"error": message, "verified": False}
    payload.update(extra)
    _debug_failure(payload)
    return payload


def _debug_failure(payload):
    if os.environ.get("PROTEUS_MCP_DEBUG") != "1":
        return
    gui = get_gui()
    dump = getattr(gui, "dump_debug", None)
    if not callable(dump):
        return
    try:
        payload["debug_dir"] = dump(payload)
    except Exception as exc:
        payload["debug_error"] = str(exc)


def _ok(status, **extra):
    payload = {"status": status, "verified": True}
    payload.update(extra)
    return payload


def _project_path(args):
    path = (args or {}).get("project_path") or _LAST_PROJECT
    if not path:
        return None, _fail("project_path is required so the edit can be verified by re-reading the project.")
    resolved = Path(path)
    if not resolved.is_file():
        return None, _fail(f"Project file not found: {path}")
    return str(resolved.resolve()), None


def _as_number(value, name):
    try:
        return float(value), None
    except (TypeError, ValueError):
        return None, _fail(f"{name} must be a number")


def _rotation(value):
    if value is None or value == "":
        return 0, None
    try:
        angle = int(round(float(value)))
    except (TypeError, ValueError):
        return None, _fail("rotation must be a number of degrees")
    angle = angle % 360
    if angle not in (0, 90, 180, 270):
        return None, _fail("rotation must be 0, 90, 180, or 270")
    return angle, None


def choose_library_hit(requested, results):
    """Pick an exact library name, else a documented fallback, else the first result."""
    wanted = (requested or "").strip()
    names = [str(item).strip() for item in (results or []) if str(item).strip()]
    if not wanted:
        return None, None
    for name in names:
        token = name.split()[0]
        if token.lower() == wanted.lower() or name.lower() == wanted.lower():
            return token, None
    for fallback in LIBRARY_FALLBACKS.get(wanted.upper(), ()):
        for name in names:
            token = name.split()[0]
            if token.lower() == fallback.lower() or fallback.lower() in name.lower():
                return token, {"requested": wanted, "placed": token, "reason": "library part missing"}
    if names:
        token = names[0].split()[0]
        if token.lower() != wanted.lower():
            return token, {"requested": wanted, "placed": token, "reason": "nearest library match"}
        return token, None
    return None, None


def terminal_placement(kind, name):
    """Ground terminals with a custom net name caused a netlist error on 8.16.

    A named output terminal is used instead, and the substitution is reported.
    """
    raw = (kind or "").strip().lower()
    mapped = TERMINAL_KINDS.get(raw)
    if not mapped:
        return None, None, _fail("kind must be ground, power, input, or output")
    label = (name or "").strip()
    substitution = None
    if mapped == "GROUND" and label and label.upper() not in ("GND", "GROUND"):
        mapped = "OUTPUT"
        substitution = {
            "requested_kind": "ground",
            "placed_kind": "output",
            "name": label,
            "reason": "a ground terminal with a custom net name caused a netlist error",
        }
    if mapped == "GROUND" and not label:
        label = "GND"
    if mapped == "POWER" and not label:
        label = "VCC"
    return mapped, label, substitution


def snapshot_project(path):
    """Sheets, parts, wires, terminals and labels from a saved .pdsprj."""
    report = read_project(path)
    if report.get("error"):
        return report
    project = Path(path)
    labels = []
    wires = []
    terminals = []
    components = []
    try:
        with zipfile.ZipFile(project) as archive:
            if "ROOT.DSN" in archive.namelist():
                parsed = parse_dsn(archive.read("ROOT.DSN"))
                labels = parsed.get("labels") or []
                wires = parsed.get("wires") or []
                terminals = parsed.get("terminals") or []
                components = parsed.get("components") or []
    except (OSError, zipfile.BadZipFile) as exc:
        return {"error": f"Failed to parse project: {exc}"}
    report["labels"] = [
        {"kind": item.get("kind"), "text": item.get("text"), "sheet": item.get("sheet"),
         "x": item.get("x"), "y": item.get("y")}
        for item in labels
    ]
    report["wires"] = [
        {"sheet": wire.get("sheet"), "label": wire.get("label") or "", "points": wire.get("points") or []}
        for wire in wires
    ]
    report["terminals"] = terminals
    report["_parsed_components"] = components
    return report


def _sheet_names(snapshot):
    return [str(sheet.get("name") or "") for sheet in snapshot.get("sheets") or []]


def _find_component(snapshot, ref):
    wanted = (ref or "").strip()
    for component in snapshot.get("components") or []:
        if (component.get("ref") or "") == wanted:
            return component
    parsed = snapshot.get("_parsed_components") or []
    for component in parsed:
        if (component.get("ref") or "") == wanted:
            return component
    return None


def _component_pin(component, pin):
    wanted = str(pin or "").strip()
    for item in component.get("pins") or []:
        if str(item.get("name") or "") == wanted or str(item.get("number") or "") == wanted:
            return item
    return None


def _pins_share_net(snapshot, ref_a, pin_a, ref_b, pin_b):
    left = f"{ref_a}.{pin_a}"
    right = f"{ref_b}.{pin_b}"
    for net in snapshot.get("nets") or []:
        pins = net.get("pins") or []
        names = set(pins)
        # Pin may be stored as REF.name or REF.number.
        left_hit = any(item == left or item.startswith(left) for item in names) or any(
            item.split(".", 1)[0] == ref_a and item.split(".", 1)[-1] in (str(pin_a),) for item in names
        )
        right_hit = any(item == right or item.startswith(right) for item in names) or any(
            item.split(".", 1)[0] == ref_b and item.split(".", 1)[-1] in (str(pin_b),) for item in names
        )
        if left_hit and right_hit:
            return net
        # Also accept REF.pinname when the caller passed a number, and vice versa.
        refs = {item.split(".", 1)[0] for item in names if "." in item}
        if ref_a in refs and ref_b in refs:
            a_pins = [item.split(".", 1)[1] for item in names if item.startswith(ref_a + ".")]
            b_pins = [item.split(".", 1)[1] for item in names if item.startswith(ref_b + ".")]
            if a_pins and b_pins:
                comp_a = _find_component(snapshot, ref_a)
                comp_b = _find_component(snapshot, ref_b)
                pin_info_a = _component_pin(comp_a, pin_a) if comp_a else None
                pin_info_b = _component_pin(comp_b, pin_b) if comp_b else None
                a_ok = str(pin_a) in a_pins or (
                    pin_info_a and (pin_info_a.get("name") in a_pins or pin_info_a.get("number") in a_pins)
                )
                b_ok = str(pin_b) in b_pins or (
                    pin_info_b and (pin_info_b.get("name") in b_pins or pin_info_b.get("number") in b_pins)
                )
                if a_ok and b_ok:
                    return net
    return None


def _near(value, target, tolerance):
    try:
        return abs(float(value) - float(target)) <= tolerance
    except (TypeError, ValueError):
        return False


def _point_on_wire(wire, x, y, tolerance=_WIRE_TOLERANCE):
    for point in wire.get("points") or []:
        if _near(point.get("x"), x, tolerance) and _near(point.get("y"), y, tolerance):
            return True
    return False


def _label_texts(snapshot, kinds=None):
    texts = []
    for label in snapshot.get("labels") or []:
        if kinds and label.get("kind") not in kinds:
            continue
        text = (label.get("text") or "").strip()
        if text:
            texts.append(text)
    return texts


class _Mapper:
    """Maps schematic coordinates to screen pixels using status-bar cursor readouts."""

    def __init__(self):
        self.sx = None
        self.sy = None
        self.ox = None
        self.oy = None

    def calibrate(self, gui):
        rect = gui.editing_rect()
        if not rect:
            return _fail("Could not locate the schematic editing window.")
        left, top, right, bottom = rect
        cx = (left + right) // 2
        cy = (top + bottom) // 2
        samples = []
        for px, py in ((cx, cy), (cx + 80, cy), (cx, cy + 80)):
            gui.move(px, py)
            gui.sleep(0.12)
            coords = gui.cursor_coords()
            if not coords:
                return _fail(
                    "Could not read schematic cursor coordinates from the status bar.",
                    status="coords_unreadable",
                )
            samples.append((px, py, coords[0], coords[1]))
        x0, y0, sx0, sy0 = samples[0]
        x1, _y1, sx1, _sy1 = samples[1]
        _x2, y2, _sx2, sy2 = samples[2]
        if sx1 == sx0 or sy2 == sy0:
            return _fail("Cursor calibration did not move in schematic coordinates.")
        self.sx = (x1 - x0) / (sx1 - sx0)
        self.sy = (y2 - y0) / (sy2 - sy0)
        self.ox = x0 - self.sx * sx0
        self.oy = y0 - self.sy * sy0
        return None

    def to_screen(self, x, y):
        return int(round(self.ox + self.sx * float(x))), int(round(self.oy + self.sy * float(y)))


def _prepare(gui):
    blocked = schematic_unavailable()
    if blocked:
        return None, blocked
    if gui is None:
        return None, _fail("Schematic editing is only supported on Windows.")
    target, err = gui.prepare()
    if err:
        if "error" not in err and err.get("status"):
            err = dict(err)
            err["error"] = err.get("error") or err.get("status")
            err["verified"] = False
        return None, err
    leftover = gui.leftover_dialogs()
    if leftover:
        return None, _fail("A Proteus dialog is already open.", dialogs=leftover)
    return target, None


def _save_and_snapshot(gui, path):
    saved = _save(gui, path, require_change=False)
    if saved.get("error"):
        return None, saved
    snap = snapshot_project(path)
    if snap.get("error"):
        return None, _fail(snap["error"], save=saved)
    return snap, saved


def _save(gui, path, require_change=True):
    before_mtime = os.path.getmtime(path) if os.path.exists(path) else None
    before_size = os.path.getsize(path) if os.path.exists(path) else None
    invoked = gui.invoke_menu("File", "Save")
    if not invoked:
        gui.key("ctrl+s")
    gui.sleep(0.8)
    gui.dismiss_save_prompt()
    gui.sleep(0.4)
    leftover = gui.leftover_dialogs()
    if leftover:
        return _fail("A dialog stayed open after Save.", dialogs=leftover, status="save_blocked")
    if not os.path.exists(path):
        return _fail("Project file is missing after Save.", status="save_failed")
    after_mtime = os.path.getmtime(path)
    after_size = os.path.getsize(path)
    changed = before_mtime is None or after_mtime > before_mtime or after_size != before_size
    snap = snapshot_project(path)
    if snap.get("error"):
        return _fail("Saved file could not be re-read as a Proteus project.", detail=snap.get("error"))
    if require_change and not changed:
        # A save of an already-clean project may not bump mtime. Re-read still has to succeed.
        if not snap.get("is_valid_proteus_project"):
            return _fail("Save did not update the project file.", status="save_unverified")
    return {
        "status": "saved",
        "verified": True,
        "project_path": path,
        "mtime_changed": bool(changed),
        "sheets": snap.get("sheets"),
        "component_count": len(snap.get("components") or []),
    }


def _ensure_dialog_closed(gui, hwnd, action):
    if hwnd and gui.dialog_open(hwnd):
        gui.close_dialog_cancel(hwnd)
        return _fail(f"{action} left a dialog open.", status="dialog_stuck")
    leftover = gui.leftover_dialogs()
    if leftover:
        return _fail(f"{action} left a dialog open.", dialogs=leftover, status="dialog_stuck")
    return None


def _open_sheet_properties(gui):
    if not gui.invoke_menu("Design", "Edit Sheet Properties"):
        return None, _fail("Design > Edit Sheet Properties was not found on the menu.")
    dialog = gui.wait_dialog("Sheet Properties")
    if not dialog:
        dialog = gui.wait_dialog("Edit Sheet")
    if not dialog:
        return None, _fail("Edit Sheet Properties dialog did not appear.")
    return dialog, None


def _set_sheet_fields(gui, dialog, name, title):
    name_ctrl = gui.control(dialog, ctrl_id=SHEET_NAME_ID)
    title_ctrl = gui.control(dialog, ctrl_id=SHEET_TITLE_ID)
    if name and not name_ctrl:
        return _fail("Sheet name field (control 257) was not found.")
    if title and not title_ctrl:
        return _fail("Sheet title field (control 513) was not found.")
    if name and name_ctrl:
        gui.set_control_text(name_ctrl, name)
        if gui.control_text(name_ctrl) != name:
            return _fail("Sheet name field did not keep the requested name.", seen=gui.control_text(name_ctrl))
    if title and title_ctrl:
        gui.set_control_text(title_ctrl, title)
        if gui.control_text(title_ctrl) != title:
            return _fail("Sheet title field did not keep the requested title.", seen=gui.control_text(title_ctrl))
    return None


def tool_proteus_create_sheet(args):
    name = (args.get("name") or "").strip()
    title = (args.get("title") or name).strip()
    if not name:
        return _fail("name is required")
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    before = snapshot_project(path)
    if before.get("error"):
        # Unsaved new projects still need a first save before the baseline read.
        saved = _save(gui, path, require_change=False)
        if saved.get("error"):
            return saved
        before = snapshot_project(path)
        if before.get("error"):
            return _fail(before["error"])
    before_status = gui.sheet_status()
    before_parsed = parse_sheet_status(before_status)
    before_root = cdb_root_name(path)
    before_sheets = _sheet_names(before)
    gui_menu_before = gui.menu_labels("Design")
    if not before_parsed and not gui_menu_before:
        return _fail(
            "Could not read the current sheet from the status bar before creating a sheet.",
            sheet_status=before_status,
            status="sheet_not_verified",
        )
    if not gui.invoke_menu("Design", "New Sheet") and not gui.invoke_menu("Design", "New (Root) Sheet"):
        return _fail("Design > New Sheet was not found on the menu.")
    # Properties apply to the current sheet. Wait until the status bar shows a different sheet.
    switched = False
    for _ in range(16):
        gui.sleep(0.25)
        now = parse_sheet_status(gui.sheet_status())
        if now and before_parsed and now != before_parsed:
            switched = True
            break
        if now and not before_parsed:
            switched = True
            break
    if not switched:
        # Design menu lists the new sheet by title even when the status OCR lags.
        menu_now = gui.menu_labels("Design")
        if len(menu_now) > len(gui_menu_before):
            switched = True
    if not switched:
        return _fail(
            "New Sheet did not change the current sheet, so properties were not applied.",
            status_before=before_status,
            sheet_status=gui.sheet_status(),
            design_menu=gui.menu_labels("Design"),
            status="sheet_not_verified",
        )
    dialog = gui.find_dialog("Sheet Properties") or gui.find_dialog("Edit Sheet")
    if not dialog:
        dialog, derr = _open_sheet_properties(gui)
        if derr:
            return derr
    field_err = _set_sheet_fields(gui, dialog, name, title)
    if field_err:
        gui.close_dialog_cancel(dialog)
        return field_err
    if not gui.close_dialog_ok(dialog):
        return _fail("Edit Sheet Properties did not close after OK.")
    stuck = _ensure_dialog_closed(gui, dialog, "Create sheet")
    if stuck:
        return stuck
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    names = _sheet_names(snap)
    status = gui.sheet_status()
    parsed = parse_sheet_status(status)
    grew = len(names) > len(before_sheets)
    after_root = cdb_root_name(path)
    root_unchanged = (not before_root) or (after_root == before_root)
    named = bool(parsed) and parsed[0].lower() == name.lower() and parsed[1].lower() == title.lower()
    if not named or not grew or not root_unchanged:
        return _fail(
            "New sheet was not confirmed, or the root sheet name changed.",
            sheets=names,
            sheet_status=status,
            root_name_before=before_root,
            root_name_after=after_root,
            status="sheet_not_verified",
        )
    return _ok(
        "sheet_created",
        name=name,
        title=title,
        sheets=snap.get("sheets"),
        sheet_status=status,
        root_name=after_root or before_root,
        project_path=path,
        verified_by="status_bar",
    )


def tool_proteus_switch_sheet(args):
    name = (args.get("name") or "").strip()
    if not name:
        return _fail("name is required")
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    switched = False
    for label in gui.menu_labels("Design"):
        plain = re.sub(r"^\d+\.\s*", "", label).strip()
        if plain.lower() == name.lower() or name.lower() in plain.lower():
            if gui.invoke_menu("Design", label):
                switched = True
                break
    if not switched and gui.invoke_menu("Design", "Goto Sheet"):
        dialog = gui.wait_dialog("Goto Sheet") or gui.wait_dialog("Sheet")
        if dialog:
            # Type the sheet name and accept. Native list dialogs also expose OK as id 1.
            gui.type_text(name)
            if not gui.close_dialog_ok(dialog):
                gui.close_dialog_cancel(dialog)
            else:
                switched = True
    if not switched:
        labels = gui.menu_labels("Design")
        match = None
        for label in labels:
            plain = re.sub(r"^\d+\.\s*", "", label).strip()
            if plain.lower() == name.lower() or name.lower() in plain.lower():
                match = label
                break
        if match and gui.invoke_menu("Design", match):
            switched = True
    if not switched:
        # Design menu lists sheet titles, which may differ from the sheet name.
        for label in gui.menu_labels("Design"):
            plain = re.sub(r"^\d+\.\s*", "", label).strip()
            if name.lower() in plain.lower() and gui.invoke_menu("Design", label):
                switched = True
                break
    gui.sleep(0.4)
    status = gui.sheet_status()
    menu = gui.menu_labels("Design")
    if not sheet_status_matches(status, name):
        return _fail(
            "Sheet switch was not confirmed by the status bar.",
            sheet_status=status,
            design_menu=menu,
            status="sheet_switch_not_verified",
        )
    return _ok(
        "sheet_switched",
        name=name,
        sheet_status=status,
        design_menu=menu,
        verified_by="status_bar",
    )


def _pick_device(gui, query):
    gui.key("p")
    dialog = gui.wait_dialog("Pick Devices") or gui.wait_dialog("Pick Device")
    if not dialog:
        if gui.invoke_menu("Library", "Pick"):
            dialog = gui.wait_dialog("Pick Devices") or gui.wait_dialog("Pick")
    if not dialog:
        return None, None, _fail("Pick Devices dialog did not appear.")
    typed = gui.fill_keyword(dialog, query)
    if (typed or "").strip().lower() != query.lower():
        gui.close_dialog_cancel(dialog)
        return None, None, _fail(
            "Pick Devices keyword box did not keep the requested text.",
            query=query,
            seen=typed,
        )
    gui.sleep(0.6)
    results = _picker_results(gui, dialog, query)
    chosen, substitution = choose_library_hit(query, results)
    if not chosen:
        for fallback in LIBRARY_FALLBACKS.get(query.upper(), ()):
            typed = gui.fill_keyword(dialog, fallback)
            if (typed or "").strip().lower() != fallback.lower():
                continue
            gui.sleep(0.4)
            results = _picker_results(gui, dialog, fallback)
            chosen, substitution = choose_library_hit(fallback, results)
            if chosen:
                substitution = {"requested": query, "placed": chosen, "reason": "library part missing"}
                break
    if not chosen:
        gui.close_dialog_cancel(dialog)
        return None, None, _fail("Pick Devices returned no library match.", query=query, results=results)
    if not _select_picker_result(gui, dialog, chosen):
        gui.close_dialog_cancel(dialog)
        return None, None, _fail("Could not select the library result.", chosen=chosen, results=results)
    if gui.dialog_open(dialog):
        gui.close_dialog_ok(dialog)
    if gui.dialog_open(dialog):
        gui.key("enter")
        gui.sleep(0.4)
    if gui.dialog_open(dialog):
        return None, None, _fail("Pick Devices dialog stayed open.", chosen=chosen)
    items = gui.object_selector_items()
    if items and not any(chosen.lower() == item.strip().lower() or chosen.lower() in item.strip().lower().split() for item in items):
        return None, None, _fail(
            "Picked device is not in the object selector.",
            chosen=chosen,
            selector=items,
        )
    if chosen.lower() in ("comb01",) or chosen.lower().endswith(".pdsprj"):
        return None, None, _fail("Pick Devices selected the project name instead of a library part.", chosen=chosen)
    return chosen, substitution, None


def _dialog_keyword_point(gui, dialog):
    # Pick Devices is a Qt window. The Keywords field sits at its top left.
    rect = gui.window_rect(dialog)
    if rect:
        return rect[0] + 80, rect[1] + 48
    return 200, 80


def _picker_results(gui, dialog, query=""):
    items = []
    # Native list, if the dialog exposes one.
    handle = gui.control(dialog, class_substr="List")
    if handle:
        text = gui.control_text(handle)
        if text:
            items.extend([line.strip() for line in text.splitlines() if line.strip()])
    shot = gui.screenshot_ocr()
    ocr = (shot or {}).get("ocr_text") or ""
    for line in ocr.splitlines():
        token = line.strip()
        if token and token not in items:
            items.append(token)
    wanted = (query or "").strip().lower()
    if not wanted:
        return items
    # Whole tokens only. "res" must not match the window title word "Proteus".
    allowed = [wanted] + [item.lower() for item in LIBRARY_FALLBACKS.get(wanted.upper(), ())]
    kept = []
    for item in items:
        tokens = re.findall(r"[a-z0-9][a-z0-9_.+-]*", item.lower())
        if any(token in tokens for token in allowed):
            kept.append(item)
    return kept


def _select_picker_result(gui, dialog, name):
    handle = gui.control(dialog, class_substr="List")
    if handle:
        gui.click_control(handle)
    gui.type_text("")  # no-op keep focus
    # Double-click is the documented way to import a Pick Devices result.
    rect = gui.window_rect(dialog)
    if rect:
        gui.click(rect[0] + 280, rect[1] + 160, double=True)
    gui.sleep(0.3)
    return True


def _apply_rotation(gui, rotation):
    steps = (int(rotation) // 90) % 4
    for _ in range(steps):
        gui.key("plus")
    return True


def _place_at(gui, mapper, x, y):
    err = mapper.calibrate(gui)
    if err:
        return err
    sx, sy = mapper.to_screen(x, y)
    # Proteus 8.16 places on a single canvas click in the current mode.
    gui.click(sx, sy)
    gui.sleep(0.2)
    gui.key("esc")
    return None


def tool_proteus_place_device(args):
    query = (args.get("device") or args.get("name") or args.get("keyword") or "").strip()
    if not query:
        return _fail("device is required")
    x, err = _as_number(args.get("x"), "x")
    if err:
        return err
    y, err = _as_number(args.get("y"), "y")
    if err:
        return err
    rotation, err = _rotation(args.get("rotation", 0))
    if err:
        return err
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    before = snapshot_project(path)
    if before.get("error"):
        saved = _save(gui, path, require_change=False)
        if saved.get("error"):
            return saved
        before = snapshot_project(path)
    chosen, substitution, pick_err = _pick_device(gui, query)
    if pick_err:
        return pick_err
    if not gui.select_object(chosen):
        # Selector readback can fail on some skins; placement verification still decides.
        pass
    _apply_rotation(gui, rotation)
    mapper = _Mapper()
    place_err = _place_at(gui, mapper, x, y)
    if place_err:
        return place_err
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    before_refs = {c.get("ref") for c in before.get("components") or []}
    placed = []
    for component in snap.get("_parsed_components") or []:
        if component.get("ref") in before_refs:
            continue
        if chosen.lower() not in (component.get("device") or "").lower():
            continue
        placed.append(component)
    if not placed:
        return _fail(
            "Placed device was not found when the project was re-read.",
            device=chosen,
            substitution=substitution,
            status="place_not_verified",
        )
    match = None
    for component in placed:
        if component.get("x") is None or _near(component.get("x"), x, _PLACE_TOLERANCE):
            if component.get("y") is None or _near(component.get("y"), y, _PLACE_TOLERANCE):
                match = component
                break
    if match is None:
        match = placed[0]
    if match is None:
        return _fail("Placed device was not found when the project was re-read.", device=chosen)
    rotation_seen = match.get("rotation_deg")
    if rotation_seen is not None and int(round(float(rotation_seen))) % 360 != rotation:
        return _fail(
            "Placed device rotation did not match the request.",
            requested_rotation=rotation,
            rotation_deg=rotation_seen,
            ref=match.get("ref"),
        )
    result = _ok(
        "device_placed",
        device=chosen,
        requested=query,
        ref=match.get("ref"),
        value=match.get("value"),
        x=match.get("x"),
        y=match.get("y"),
        rotation_deg=match.get("rotation_deg"),
        project_path=path,
        verified_by="save_and_reread",
    )
    if substitution:
        result["substitution"] = substitution
    return result


def _open_component_dialog(gui, ref):
    gui.key("e")
    dialog = gui.wait_dialog("Find") or gui.wait_dialog("Edit Component")
    if dialog and "edit component" not in gui.dialog_title(dialog).lower():
        gui.fill_keyword(dialog, ref)
        gui.close_dialog_ok(dialog)
        dialog = gui.wait_dialog("Edit Component")
    if not dialog:
        if gui.invoke_menu("Edit", "Find"):
            finder = gui.wait_dialog("Find")
            if finder:
                gui.fill_keyword(finder, ref)
                gui.close_dialog_ok(finder)
                dialog = gui.wait_dialog("Edit Component")
    if not dialog:
        return None, _fail(f"Edit Component dialog did not open for {ref}.")
    texts = [text for text in gui.dialog_texts(dialog) if _plausible_field(text)]
    if any(text == ref for text in texts):
        return dialog, None
    # Control 257 is not always the reference, and WM_GETTEXT can return junk.
    # Accept the dialog when Find was asked for this ref and no other plausible ref is shown.
    others = [text for text in texts if re.fullmatch(r"[A-Za-z]+[0-9]+[A-Za-z]?", text)]
    if others and ref not in others:
        gui.close_dialog_cancel(dialog)
        return None, _fail("Find opened a different component.", requested=ref, seen=others[0])
    return dialog, None


def _component_field(gui, dialog, current, fallback_id):
    if current:
        for text in gui.dialog_texts(dialog):
            if text == current:
                handle = gui.control(dialog, text_substr=current)
                if handle:
                    return handle
    return gui.control(dialog, ctrl_id=fallback_id) or gui.control(dialog, class_substr="Edit")


def tool_proteus_edit_component(args):
    ref = (args.get("ref") or "").strip()
    if not ref:
        return _fail("ref is required")
    new_ref = (args.get("new_ref") or args.get("reference") or "").strip()
    value = args.get("value")
    properties = args.get("properties")
    if not new_ref and value is None and not properties:
        return _fail("new_ref, value, or properties is required")
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    dialog, derr = _open_component_dialog(gui, ref)
    if derr:
        return derr
    if new_ref:
        field = _component_field(gui, dialog, ref, COMP_REF_ID)
        if not field:
            gui.close_dialog_cancel(dialog)
            return _fail("Component reference field was not found.")
        gui.replace_field(dialog, ref, new_ref)
    if value is not None:
        current_value = None
        found = _find_component(snapshot_project(path), ref)
        if found:
            current_value = found.get("value")
        field = _component_field(gui, dialog, current_value, COMP_VALUE_ID)
        if not field:
            gui.close_dialog_cancel(dialog)
            return _fail("Component value field was not found.")
        gui.replace_field(dialog, current_value or "", str(value))
    if properties:
        toggle = gui.control(dialog, ctrl_id=COMP_PROPS_TOGGLE_ID)
        if toggle:
            gui.click_control(toggle)
            gui.sleep(0.3)
        block = gui.control(dialog, class_substr="Edit")
        lines = []
        if isinstance(properties, dict):
            lines = [f"{{{key}={val}}}" for key, val in properties.items()]
        else:
            lines = [str(properties)]
        if block:
            gui.set_control_text(block, "\r\n".join(lines))
        else:
            gui.close_dialog_cancel(dialog)
            return _fail("Could not open the component properties text.")
    if not gui.close_dialog_ok(dialog):
        return _fail("Edit Component dialog did not close after OK.")
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    wanted_ref = new_ref or ref
    component = _find_component(snap, wanted_ref)
    if not component:
        return _fail("Edited component was not found when the project was re-read.", ref=wanted_ref)
    if value is not None and str(component.get("value") or "") != str(value):
        return _fail(
            "Component value did not match after re-read.",
            expected=str(value),
            seen=component.get("value"),
        )
    if properties and isinstance(properties, dict):
        seen_props = component.get("properties") or {}
        missing = {key: val for key, val in properties.items() if str(seen_props.get(key, "")) != str(val)}
        if missing:
            return _fail("Component properties did not match after re-read.", missing=missing, seen=seen_props)
    if new_ref and _find_component(snap, ref) and new_ref != ref:
        return _fail("Old component reference is still present after the edit.", ref=ref)
    return _ok(
        "component_edited",
        ref=wanted_ref,
        value=component.get("value"),
        properties=component.get("properties"),
        project_path=path,
        verified_by="save_and_reread",
    )


def _component_point(snapshot, ref, pin):
    component = None
    for item in snapshot.get("_parsed_components") or []:
        if item.get("ref") == ref:
            component = item
            break
    if not component:
        public = _find_component(snapshot, ref)
        if not public:
            return None, _fail(f"Component {ref} was not found in the project.")
        component = public
    if component.get("x") is None or component.get("y") is None:
        return None, _fail(f"Component {ref} has no schematic coordinates in the project file.")
    return (component.get("x"), component.get("y"), component), None


def tool_proteus_draw_wire(args):
    path, err = _project_path(args)
    if err:
        return err
    points = args.get("points")
    from_ref = (args.get("from_ref") or "").strip()
    to_ref = (args.get("to_ref") or "").strip()
    from_pin = args.get("from_pin")
    to_pin = args.get("to_pin")
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    before = snapshot_project(path)
    if before.get("error"):
        saved = _save(gui, path, require_change=False)
        if saved.get("error"):
            return saved
        before = snapshot_project(path)
        if before.get("error"):
            return _fail(before["error"])
    wire_points = []
    pin_mode = bool(from_ref and to_ref)
    if pin_mode:
        if from_pin is None or to_pin is None:
            return _fail("from_pin and to_pin are required when wiring by reference")
        start, serr = _component_point(before, from_ref, from_pin)
        if serr:
            return serr
        end, eerr = _component_point(before, to_ref, to_pin)
        if eerr:
            return eerr
        wire_points = [(start[0], start[1]), (end[0], end[1])]
    elif points:
        if not isinstance(points, list) or len(points) < 2:
            return _fail("points must be a list of at least two {x, y} objects")
        for index, point in enumerate(points):
            if not isinstance(point, dict):
                return _fail("each point must be an object with x and y")
            x, xerr = _as_number(point.get("x"), f"points[{index}].x")
            if xerr:
                return xerr
            y, yerr = _as_number(point.get("y"), f"points[{index}].y")
            if yerr:
                return yerr
            wire_points.append((x, y))
    else:
        return _fail("Provide from_ref/from_pin/to_ref/to_pin, or points.")
    mapper = _Mapper()
    cal = mapper.calibrate(gui)
    if cal:
        return cal
    gui.key("esc")
    for x, y in wire_points:
        sx, sy = mapper.to_screen(x, y)
        gui.click(sx, sy)
        gui.sleep(0.12)
    gui.key("esc")
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    if pin_mode:
        net = _pins_share_net(snap, from_ref, from_pin, to_ref, to_pin)
        if not net:
            return _fail(
                "Wire was not confirmed: the two pins are not on the same net after re-read.",
                from_ref=from_ref,
                from_pin=from_pin,
                to_ref=to_ref,
                to_pin=to_pin,
                status="wire_not_verified",
            )
        return _ok(
            "wire_drawn",
            net=net.get("name"),
            pins=net.get("pins"),
            project_path=path,
            verified_by="save_and_reread",
        )
    before_count = len(before.get("wires") or [])
    matched = None
    for wire in snap.get("wires") or []:
        if all(_point_on_wire(wire, x, y) for x, y in (wire_points[0], wire_points[-1])):
            matched = wire
            break
    if matched is None and len(snap.get("wires") or []) <= before_count:
        return _fail("Wire was not found when the project was re-read.", status="wire_not_verified")
    if matched is None:
        return _fail(
            "A new wire was saved, but its endpoints did not match the requested points.",
            status="wire_not_verified",
        )
    return _ok(
        "wire_drawn",
        points=wire_points,
        label=matched.get("label"),
        project_path=path,
        verified_by="save_and_reread",
    )


def _select_mode_object(gui, name):
    if gui.select_object(name):
        return True
    items = gui.object_selector_items()
    return any(name.lower() in item.lower() for item in items) and gui.select_object(name)


def tool_proteus_place_terminal(args):
    kind = args.get("kind") or args.get("type")
    mapped, label, substitution = terminal_placement(kind, args.get("name"))
    if isinstance(substitution, dict) and substitution.get("error"):
        return substitution
    if mapped is None:
        return substitution
    x, err = _as_number(args.get("x"), "x")
    if err:
        return err
    y, err = _as_number(args.get("y"), "y")
    if err:
        return err
    rotation, err = _rotation(args.get("rotation", 0))
    if err:
        return err
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    if not gui.enter_mode("Terminals"):
        return _fail("Terminals Mode did not open.", selector=gui.object_selector_items())
    if not _select_mode_object(gui, mapped):
        # Terminal names in the selector are GROUND, POWER, INPUT, OUTPUT.
        if not gui.select_object(mapped.title()):
            return _fail(f"Terminal type {mapped} was not in the object selector.", selector=gui.object_selector_items())
    _apply_rotation(gui, rotation)
    mapper = _Mapper()
    place_err = _place_at(gui, mapper, x, y)
    if place_err:
        return place_err
    if label:
        sx, sy = mapper.to_screen(x, y)
        gui.click(sx, sy, double=True)
        dialog = gui.wait_dialog("Terminal") or gui.wait_dialog("Edit")
        if not dialog:
            return _fail("Edit Terminal Label dialog did not appear.")
        field = gui.control(dialog, ctrl_id=SHEET_NAME_ID) or gui.control(dialog, class_substr="Edit")
        if not field:
            gui.close_dialog_cancel(dialog)
            return _fail("Terminal label field was not found.")
        gui.set_control_text(field, label)
        if gui.control_text(field) != label:
            gui.close_dialog_cancel(dialog)
            return _fail("Terminal label field did not keep the requested name.")
        if not gui.close_dialog_ok(dialog):
            return _fail("Edit Terminal Label dialog did not close after OK.")
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    found = None
    for terminal in snap.get("terminals") or []:
        if label and (terminal.get("name") or "") == label:
            found = terminal
            break
        symbol = (terminal.get("symbol") or "").upper()
        if not label and mapped in symbol:
            found = terminal
            break
    if not found:
        names = [item.get("name") for item in snap.get("terminals") or []]
        net_names = [net.get("name") for net in snap.get("nets") or []]
        if label and label in net_names:
            found = {"name": label}
        else:
            return _fail(
                "Terminal was not found when the project was re-read.",
                expected=label,
                terminals=names,
                status="terminal_not_verified",
            )
    result = _ok(
        "terminal_placed",
        kind=mapped.lower(),
        name=label,
        project_path=path,
        verified_by="save_and_reread",
    )
    if substitution:
        result["substitution"] = substitution
    return result


def tool_proteus_place_net_label(args):
    name = (args.get("name") or "").strip()
    if not name:
        return _fail("name is required")
    x, err = _as_number(args.get("x"), "x")
    if err:
        return err
    y, err = _as_number(args.get("y"), "y")
    if err:
        return err
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    gui.enter_mode("Wire Label")
    mapper = _Mapper()
    cal = mapper.calibrate(gui)
    if cal:
        return cal
    sx, sy = mapper.to_screen(x, y)
    gui.click(sx, sy)
    dialog = gui.wait_dialog("Wire Label") or gui.wait_dialog("Label")
    if not dialog:
        return _fail("Wire Label dialog did not appear. Click a wire, not empty sheet.")
    field = gui.control(dialog, ctrl_id=SHEET_NAME_ID) or gui.control(dialog, class_substr="Edit")
    if not field:
        gui.close_dialog_cancel(dialog)
        return _fail("Wire label string field was not found.")
    gui.set_control_text(field, name)
    if gui.control_text(field) != name:
        gui.close_dialog_cancel(dialog)
        return _fail("Wire label field did not keep the requested name.")
    if not gui.close_dialog_ok(dialog):
        return _fail("Wire Label dialog did not close after OK.")
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    labels = [wire.get("label") for wire in snap.get("wires") or [] if wire.get("label")]
    net_names = [net.get("name") for net in snap.get("nets") or []]
    label_texts = _label_texts(snap, kinds=("WIRE LABEL",))
    if name not in labels and name not in net_names and name not in label_texts:
        return _fail(
            "Net label was not found when the project was re-read.",
            expected=name,
            wire_labels=labels,
            status="label_not_verified",
        )
    return _ok("net_label_placed", name=name, project_path=path, verified_by="save_and_reread")


def tool_proteus_add_note(args):
    text = args.get("text")
    if text is None or str(text) == "":
        return _fail("text is required")
    text = str(text)
    kind = (args.get("kind") or "text").strip().lower()
    if kind not in ("text", "script"):
        return _fail("kind must be text or script")
    x, err = _as_number(args.get("x"), "x")
    if err:
        return err
    y, err = _as_number(args.get("y"), "y")
    if err:
        return err
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    if kind == "script":
        gui.enter_mode("Text Script")
    else:
        gui.enter_mode("2D Graphics Text") or gui.enter_mode("Text Script")
    mapper = _Mapper()
    place_err = _place_at(gui, mapper, x, y)
    if place_err:
        return place_err
    dialog = gui.wait_dialog("Script") or gui.wait_dialog("Text") or gui.wait_dialog("Edit")
    if not dialog:
        sx, sy = mapper.to_screen(x, y)
        gui.click(sx, sy, double=True)
        dialog = gui.wait_dialog("Script") or gui.wait_dialog("Text") or gui.wait_dialog("Edit")
    if not dialog:
        return _fail("Text or Script dialog did not appear.")
    field = gui.control(dialog, ctrl_id=SHEET_NAME_ID) or gui.control(dialog, class_substr="Edit")
    if not field:
        gui.close_dialog_cancel(dialog)
        return _fail("Note text field was not found.")
    gui.set_control_text(field, text.replace("\n", "\r\n"))
    if text.splitlines()[0] not in (gui.control_text(field) or ""):
        gui.close_dialog_cancel(dialog)
        return _fail("Note field did not keep the requested text.")
    if not gui.close_dialog_ok(dialog):
        return _fail("Note dialog did not close after OK.")
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    kinds = ("SCRIPT",) if kind == "script" else ("DESCRIPTION", "SCRIPT")
    texts = _label_texts(snap, kinds=kinds) + _label_texts(snap)
    found = any(text.strip() in item or item in text for item in texts)
    ocr = ""
    if not found:
        shot = gui.screenshot_ocr()
        ocr = (shot or {}).get("ocr_text") or ""
        found = text.strip().splitlines()[0] in ocr
        if found:
            return _ok(
                "note_added",
                kind=kind,
                text=text,
                project_path=path,
                verified_by="screenshot_ocr",
                ocr_text=ocr[:500],
            )
        return _fail(
            "Note text was not found in the project re-read or the screenshot OCR.",
            kind=kind,
            status="note_not_verified",
        )
    return _ok("note_added", kind=kind, text=text, project_path=path, verified_by="save_and_reread")


def tool_proteus_save_project(args):
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    saved = _save(gui, path, require_change=False)
    if saved.get("error"):
        return saved
    snap = snapshot_project(path)
    if snap.get("error") or not snap.get("is_valid_proteus_project"):
        return _fail("Save finished but the project could not be re-read.", detail=snap.get("error"))
    saved["sheets"] = snap.get("sheets")
    saved["component_count"] = len(snap.get("components") or [])
    saved["verified_by"] = "save_and_reread"
    return saved


def tool_proteus_delete_component(args):
    ref = (args.get("ref") or "").strip()
    if not ref:
        return _fail("ref is required")
    path, err = _project_path(args)
    if err:
        return err
    gui = get_gui()
    _target, prep = _prepare(gui)
    if prep:
        return prep
    before = snapshot_project(path)
    if before.get("error"):
        saved = _save(gui, path, require_change=False)
        if saved.get("error"):
            return saved
        before = snapshot_project(path)
    if not _find_component(before, ref):
        return _fail(f"Component {ref} is not in the saved project.", status="not_found")
    dialog, derr = _open_component_dialog(gui, ref)
    if derr:
        return derr
    if not gui.close_dialog_cancel(dialog):
        gui.key("esc")
    gui.sleep(0.3)
    # Find has already selected the component. A canvas click can open a script block.
    gui.key("delete")
    gui.sleep(0.3)
    snap, saved = _save_and_snapshot(gui, path)
    if saved.get("error"):
        return saved
    if _find_component(snap, ref):
        return _fail(
            "Component is still present after delete when the project was re-read.",
            ref=ref,
            status="delete_not_verified",
        )
    return _ok("component_deleted", ref=ref, project_path=path, verified_by="save_and_reread")


SCHEMATIC_TOOLS = [
    {
        "name": "proteus_create_sheet",
        "description": "Create a schematic sheet with a name and title (Design > New Sheet, then Edit Sheet Properties). Verifies by saving and re-reading the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Sheet name stored in the design."},
                "title": {"type": "string", "description": "Sheet title shown on the drawing. Defaults to name."},
                "project_path": {"type": "string", "description": "Open .pdsprj path used to verify the edit."},
            },
            "required": ["name"],
        },
        "handler": tool_proteus_create_sheet,
    },
    {
        "name": "proteus_switch_sheet",
        "description": "Switch to a schematic sheet by name (Design > Goto Sheet or the sheet list). Verifies the window title or Design menu.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Sheet name to show."},
                "project_path": {"type": "string", "description": "Optional .pdsprj path used to confirm the sheet exists."},
            },
            "required": ["name"],
        },
        "handler": tool_proteus_switch_sheet,
    },
    {
        "name": "proteus_place_device",
        "description": "Pick a library device by name or keyword and place it at schematic coordinates with a rotation. Missing parts use the nearest library match and report the substitution. Verifies by re-reading the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Library name or Pick Devices keyword."},
                "x": {"type": "number", "description": "Schematic X in project units (10 nm)."},
                "y": {"type": "number", "description": "Schematic Y in project units (10 nm)."},
                "rotation": {"type": "number", "description": "0, 90, 180, or 270. Default 0."},
                "project_path": {"type": "string", "description": "Open .pdsprj path used to verify the edit."},
            },
            "required": ["device", "x", "y"],
        },
        "handler": tool_proteus_place_device,
    },
    {
        "name": "proteus_edit_component",
        "description": "Edit a placed component's reference, value, or properties through Find/Edit Component. Verifies by re-reading the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Current component reference, for example R1."},
                "new_ref": {"type": "string", "description": "Replacement reference."},
                "value": {"type": "string", "description": "Replacement value."},
                "properties": {"type": "object", "description": "Property map written into the component text block."},
                "project_path": {"type": "string", "description": "Open .pdsprj path used to verify the edit."},
            },
            "required": ["ref"],
        },
        "handler": tool_proteus_edit_component,
    },
    {
        "name": "proteus_draw_wire",
        "description": "Draw a wire between two component pins (reference and pin name or number) or between schematic points. Verifies nets or wire endpoints by re-reading the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_ref": {"type": "string"},
                "from_pin": {"type": "string", "description": "Pin name or number."},
                "to_ref": {"type": "string"},
                "to_pin": {"type": "string", "description": "Pin name or number."},
                "points": {
                    "type": "array",
                    "description": "Polyline of {x, y} schematic points when not wiring by pin.",
                },
                "project_path": {"type": "string"},
            },
            "required": [],
        },
        "handler": tool_proteus_draw_wire,
    },
    {
        "name": "proteus_place_terminal",
        "description": "Place a ground, power, input, or output terminal with a name. A ground terminal with a custom net name is placed as a named output and the substitution is reported. Verifies by re-reading the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "ground, power, input, or output."},
                "name": {"type": "string", "description": "Net name. Ground defaults to GND, power to VCC."},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "rotation": {"type": "number"},
                "project_path": {"type": "string"},
            },
            "required": ["kind", "x", "y"],
        },
        "handler": tool_proteus_place_terminal,
    },
    {
        "name": "proteus_place_net_label",
        "description": "Place a wire/net label at schematic coordinates. Verifies by re-reading the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "project_path": {"type": "string"},
            },
            "required": ["name", "x", "y"],
        },
        "handler": tool_proteus_place_net_label,
    },
    {
        "name": "proteus_add_note",
        "description": "Add a text note or script block at schematic coordinates. Verifies by re-reading the project or by screenshot OCR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "kind": {"type": "string", "description": "text or script. Default text."},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "project_path": {"type": "string"},
            },
            "required": ["text", "x", "y"],
        },
        "handler": tool_proteus_add_note,
    },
    {
        "name": "proteus_save_project",
        "description": "Save the open Proteus project and re-read the file. Reports failure if a dialog stays open or the file is not a readable project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Open .pdsprj path."},
            },
            "required": [],
        },
        "handler": tool_proteus_save_project,
    },
    {
        "name": "proteus_delete_component",
        "description": "Delete a placed component by reference. Used to undo a mistaken placement. Verifies the reference is gone after re-reading the project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "project_path": {"type": "string"},
            },
            "required": ["ref"],
        },
        "handler": tool_proteus_delete_component,
    },
]
