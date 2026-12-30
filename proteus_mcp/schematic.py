"""File-based schematic editing for Proteus 8 .pdsprj projects.

Edits read and write the project archive. They do not click the Proteus GUI.
A successful edit is written atomically, re-parsed, and returned only when
that re-read confirms the change.
"""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import tempfile

from proteus_mcp.donor_index import find_device, find_symbol, samples_dir
from proteus_mcp.pdsprj_format import GRID, TERMINAL_SYMBOLS, PdsprjError, PdsprjProject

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


def _sheet_arg(args, path):
    if args.get("sheet") is not None and args.get("sheet") != "":
        sheet = args.get("sheet")
        if isinstance(sheet, str) and sheet.strip().isdigit():
            return int(sheet.strip())
        return sheet
    active = _ACTIVE_SHEET.get(os.path.normcase(path))
    if active is not None:
        return active
    return 0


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


def _sheet_snapshot(project, sheet):
    return {
        "sheets": project.sheets(),
        "components": project.components(sheet),
        "wires": project.wires(sheet),
        "nets": project.nets(sheet),
        "terminals": project.terminals(sheet),
        "labels": project.labels(sheet),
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
    try:
        created = project.add_sheet(title)
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)

    def verify(reparsed):
        titles = [sheet.get("title") for sheet in reparsed.sheets()]
        if title not in titles:
            return "New sheet title was not present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    _ACTIVE_SHEET[os.path.normcase(path)] = created["dsn_name"]
    return _ok(
        "sheet_created",
        project_path=path,
        sheet=created["dsn_name"],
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
    _ACTIVE_SHEET[os.path.normcase(path)] = directory.name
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
    return None, _fail(
        f"No donor project places device {device}. Pass donor_path, or set PROTEUS_DONORS.",
        samples_dir=samples_dir(args.get("samples_dir")),
    )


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
    donor, err = _resolve_donor(project, device, args)
    if err:
        return err
    sheet = _sheet_arg(args, path)
    ref = (args.get("ref") or "").strip() or _next_ref(project, device)
    value = args.get("value")
    if value is None:
        value = ""
    rotation = float(args.get("rotation") or 0)
    try:
        placed = project.add_component_from_donor(
            str(donor),
            device,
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

    def verify(reparsed):
        matches = [item for item in reparsed.components(sheet) if item.get("ref") == ref]
        if not matches:
            return "Placed component was not present after re-read."
        item = matches[0]
        if int(item["x"]) != int(args["x"]) or int(item["y"]) != int(args["y"]):
            return "Placed component coordinates did not match after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("device_placed", project_path=path, donor_path=str(donor), backup=backup, **placed)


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
    sheet = args.get("sheet")
    if sheet is None or sheet == "":
        sheet = _ACTIVE_SHEET.get(os.path.normcase(path))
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
    if isinstance(pin, int):
        return pin
    text = str(pin).strip()
    if text.isdigit():
        return int(text)
    return text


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
    sheet = _sheet_arg(args, path)
    points = args.get("points")
    from_ref = args.get("from_ref")
    to_ref = args.get("to_ref")
    try:
        if from_ref and to_ref:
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

    def verify(reparsed):
        wires = reparsed.wires(sheet)
        if not any(wire.get("id") for wire in wires):
            return "Wire was not present after re-read."
        if from_ref and to_ref:
            nets = reparsed.nets(sheet)
            joined = False
            for members in nets.values():
                left = any(item.upper().startswith(str(from_ref).upper() + ".") for item in members)
                right = any(item.upper().startswith(str(to_ref).upper() + ".") for item in members)
                if left and right:
                    joined = True
                    break
            if not joined:
                return "Wired pins were not on the same net after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("wire_drawn", project_path=path, backup=backup, **_jsonable(drawn))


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

    def verify(reparsed):
        terminals = reparsed.terminals(sheet)
        if not any(item.get("x") == int(args["x"]) and item.get("y") == int(args["y"]) for item in terminals):
            return "Terminal was not present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("terminal_placed", project_path=path, backup=backup, **placed)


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
    sheet = _sheet_arg(args, path)
    wire_index = args.get("wire_index")
    try:
        if wire_index is None:
            if args.get("x") is None or args.get("y") is None:
                return _fail("wire_index or x and y are required")
            wire_index = _nearest_wire(project, sheet, int(args["x"]), int(args["y"]))
            if wire_index is None:
                return _fail("No wire is close enough to those coordinates.")
        placed = project.add_net_label(
            int(wire_index),
            name,
            x=None if args.get("x") is None else int(args["x"]),
            y=None if args.get("y") is None else int(args["y"]),
            sheet=sheet,
        )
    except (PdsprjError, ValueError) as exc:
        return _fail(str(exc), project_path=path)

    def verify(reparsed):
        labels = reparsed.labels(sheet)
        if not any(item.get("text") == name for item in labels):
            return "Net label was not present after re-read."
        return None

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("net_label_placed", project_path=path, backup=backup, **placed)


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
    except PdsprjError as exc:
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
                "name": {"type": "string", "description": "Sheet title when title is omitted."},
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
