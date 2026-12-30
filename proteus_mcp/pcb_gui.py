"""Proteus PCB Layout auto-place and auto-route through menus and dialogs.

These tools are hardware-tested-pending. They do not click the layout canvas.
Success is returned only when dialog or OCR text reports the result.
"""

from __future__ import annotations

import os
import re
import time
import zipfile

from proteus_mcp.gui import get_gui, schematic_unavailable

_COUNT_RE = re.compile(
    r"(placed|unplaced|routed|unrouted|failed)\D{0,12}(\d+)",
    re.I,
)


def _parse_counts(text):
    found = {}
    for kind, number in _COUNT_RE.findall(text or ""):
        found[kind.lower()] = int(number)
    return found


def _layout_present(path):
    if not path or not os.path.isfile(path):
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            if "ROOT.LYT" not in archive.namelist():
                return False
            return len(archive.read("ROOT.LYT")) > 32
    except (OSError, zipfile.BadZipFile):
        return False


def _crash_now():
    from proteus_mcp.server import crash_dialog_title, find_proteus_windows
    windows = find_proteus_windows()
    for window in windows:
        title = window.get("title") or ""
        if crash_dialog_title([title]):
            return title
    return ""


def _run_pcb_tool(args, menu_tail, dialog_needles, count_keys):
    args = args or {}
    blocked = schematic_unavailable()
    if blocked:
        return blocked
    gui = get_gui()
    if gui is None:
        return {"error": "PCB tools are only supported on Windows.", "verified": False, "hardware_tested": False}
    path = args.get("project_path")
    if path and not _layout_present(path) and not args.get("board_outline"):
        return {
            "error": "No PCB layout with a board outline was found. Open PCB Layout, draw the board edge, save, then run this tool again.",
            "verified": False,
            "hardware_tested": False,
        }
    from proteus_mcp import server
    target, err = server._prepare("pcb", require_schematic=False)
    if err:
        err = dict(err)
        err["verified"] = False
        err["hardware_tested"] = False
        return err
    crash = _crash_now()
    if crash:
        return {"error": crash, "status": "pcb_crashed", "verified": False, "hardware_tested": False}

    switched = False
    if hasattr(gui, "invoke_menu"):
        switched = bool(gui.invoke_menu("View", "PCB Layout") or gui.invoke_menu("Tools", "PCB Layout"))
    if not switched and hasattr(gui, "select_pcb_tab"):
        switched = bool(gui.select_pcb_tab())
    if not switched:
        return {
            "error": "Could not switch to the PCB Layout tab. Open the layout and draw a board outline first.",
            "verified": False,
            "hardware_tested": False,
        }

    opened = False
    for menu in (("Tools", menu_tail), ("Tools", "Auto-Place" if "Place" in menu_tail else "Auto-Route")):
        if gui.invoke_menu(*menu):
            opened = True
            break
    if not opened:
        return {"error": f"Tools > {menu_tail} was not found.", "verified": False, "hardware_tested": False}
    dialog = gui.wait_dialog(*dialog_needles, timeout=8.0)
    if not dialog:
        return {"error": f"{menu_tail} dialog did not appear.", "verified": False, "hardware_tested": False}
    if args.get("placement_grid") is not None and hasattr(gui, "set_control_text"):
        grid = gui.control(dialog, class_substr="Edit")
        if grid:
            gui.set_control_text(grid, str(args.get("placement_grid")))
    if not gui.close_dialog_ok(dialog):
        return {"error": f"{menu_tail} dialog OK was not accepted.", "verified": False, "hardware_tested": False}

    deadline = time.time() + float(args.get("timeout_seconds") or 60)
    evidence = ""
    while time.time() < deadline:
        crash = _crash_now()
        if crash:
            return {"error": crash, "status": "pcb_crashed", "verified": False, "hardware_tested": False}
        if gui.dialog_open(dialog):
            time.sleep(0.4)
            continue
        shot = gui.screenshot_ocr()
        evidence = (shot or {}).get("ocr_text") or ""
        counts = _parse_counts(evidence)
        if any(key in counts for key in count_keys):
            saved = False
            if hasattr(gui, "invoke_menu"):
                saved = bool(gui.invoke_menu("File", "Save"))
            return {
                "status": "pcb_finished",
                "verified": True,
                "hardware_tested": False,
                "counts": counts,
                "saved": saved,
                "screenshot": (shot or {}).get("output_path"),
                "evidence": evidence[:500],
            }
        time.sleep(0.4)
    return {
        "error": f"{menu_tail} did not report placed or routed counts before the timeout.",
        "verified": False,
        "hardware_tested": False,
        "evidence": evidence[:500],
    }


def tool_proteus_pcb_auto_place(args):
    return _run_pcb_tool(args or {}, "Auto Placer", ("Auto Placer", "Auto-Place", "Placement"), ("placed", "unplaced"))


def tool_proteus_pcb_auto_route(args):
    return _run_pcb_tool(args or {}, "Auto Router", ("Auto Router", "Electra", "Route"), ("routed", "unrouted"))


PCB_GUI_TOOLS = [
    {
        "name": "proteus_pcb_auto_place",
        "description": "Run Tools > Auto Placer from the PCB Layout dialogs. Hardware-tested-pending. Requires a board outline. Does not click the layout canvas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "placement_grid": {"type": "string"},
                "board_outline": {"type": "boolean", "description": "Set true only when the board outline is already drawn."},
                "timeout_seconds": {"type": "number"},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_pcb_auto_place,
    },
    {
        "name": "proteus_pcb_auto_route",
        "description": "Run Tools > Auto Router (Electra) from the PCB Layout dialogs. Hardware-tested-pending. Requires a board outline. Does not click the layout canvas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "route_all": {"type": "boolean"},
                "board_outline": {"type": "boolean"},
                "timeout_seconds": {"type": "number"},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_pcb_auto_route,
    },
]
