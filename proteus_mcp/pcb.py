"""Offline PCB helpers: footprint assignment and a layout suggestion.

ROOT.LYT is preserved by the project writer and is not decoded here.
"""

from __future__ import annotations

import os
import zipfile

from proteus_mcp.donor_index import build_index
from proteus_mcp.pdsprj_format import PdsprjError, PdsprjProject
from proteus_mcp.schematic import (
    _commit,
    _fail,
    _legacy_error,
    _load,
    _ok,
    _project_path,
    _refuse_if_open,
    _sheet_arg,
)

COMMON_PACKAGES = (
    "RES40",
    "RES50",
    "DIODE30",
    "DO35",
    "DO41",
    "DIP04",
    "DIP08",
    "DIP14",
    "DIP16",
    "TO92",
    "SIL-100-02",
    "SIL-100-03",
)

_DEFAULT_PACKAGE = {
    "RES": "RES40",
    "CAP": "CAP10",
    "1N4148": "DO35",
    "PC817": "DIP04",
}


def _packages_in_project(project):
    found = set()
    for sheet in project.sheets():
        if not sheet.get("decoded"):
            continue
        for component in project.components(sheet["index"]):
            package = (component.get("properties") or {}).get("PACKAGE")
            if package:
                found.add(package)
    if project.cdb is not None:
        try:
            from proteus_mcp.pdsprj_format import _cdb_tables
            tables = _cdb_tables(project.cdb)
            for part in tables.get("parts") or []:
                if part.get("pkg"):
                    found.add(part["pkg"])
        except PdsprjError:
            pass
    return found


def known_packages(project, samples_dir=None):
    found = set(COMMON_PACKAGES)
    found.update(_packages_in_project(project))
    if samples_dir:
        index = build_index(samples=samples_dir, use_cache=True)
        for record in index.get("devices", {}).values():
            path = record.get("path")
            if not path or not os.path.isfile(path):
                continue
            try:
                found.update(_packages_in_project(PdsprjProject.open(path)))
            except (OSError, PdsprjError):
                continue
    return sorted(found)


def tool_proteus_set_footprint(args):
    args = args or {}
    ref = (args.get("ref") or "").strip()
    package = (args.get("package") or args.get("footprint") or "").strip()
    if not ref:
        return _fail("ref is required")
    if not package:
        return _fail("package is required")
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
    allowed = known_packages(project, args.get("samples_dir"))
    if package not in allowed and not args.get("force_package"):
        return _fail(
            f"Package {package} was not found in this project, the samples, or the common through-hole list.",
            known_packages=allowed,
        )
    sheet = args.get("sheet")
    try:
        edited = project.edit_component(ref, properties={"PACKAGE": package}, sheet=sheet)
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)

    def verify(reparsed):
        for item_sheet in reparsed.sheets():
            if not item_sheet.get("decoded"):
                continue
            for component in reparsed.components(item_sheet["index"]):
                if component.get("ref") == edited["ref"]:
                    if (component.get("properties") or {}).get("PACKAGE") == package:
                        return None
                    return "PACKAGE was not present after re-read."
        return "Component was not present after re-read."

    backup = _commit(path, project, verify)
    if isinstance(backup, dict):
        return backup
    return _ok("footprint_set", project_path=path, backup=backup, ref=edited["ref"], package=package)


def _power_side(net_name):
    upper = (net_name or "").upper()
    if "12" in upper or upper in ("VIN", "VCC12"):
        return "12V"
    if "3V3" in upper or "3.3" in upper or upper in ("VDD", "VCC"):
        return "3V3"
    if upper in ("GND", "VSS", "0V"):
        return "GND"
    return ""


def tool_proteus_pcb_suggest_layout(args):
    args = args or {}
    path, err = _project_path(args)
    if err:
        return err
    project, err = _load(path)
    if err:
        return err
    sheet = _sheet_arg(args, path)
    try:
        components = project.components(sheet)
        nets = project.nets(sheet)
        terminals = project.terminals(sheet)
    except PdsprjError as exc:
        return _fail(str(exc), project_path=path)

    pin_nets = {}
    for net_name, members in nets.items():
        for member in members:
            pin_nets.setdefault(member.split(".", 1)[0], set()).add(net_name)

    groups = []
    used = set()
    for component in components:
        device = (component.get("device") or "").upper()
        if not (device.startswith("PC817") or "OPTO" in device):
            continue
        members = [component["ref"]]
        nets_here = pin_nets.get(component["ref"], set())
        for other in components:
            if other["ref"] == component["ref"] or other["ref"] in used:
                continue
            if (other.get("device") or "").upper() == "RES" and pin_nets.get(other["ref"], set()) & nets_here:
                members.append(other["ref"])
        used.update(members)
        groups.append({
            "name": f"opto-{component['ref']}",
            "parts": members,
            "reason": "Keep the opto-isolator with the resistor on its LED side.",
        })

    sides = {"12V": [], "3V3": [], "other": []}
    for component in components:
        if component["ref"] in used:
            continue
        nets_here = pin_nets.get(component["ref"], set())
        side = "other"
        if any(_power_side(name) == "12V" for name in nets_here):
            side = "12V"
        elif any(_power_side(name) == "3V3" for name in nets_here):
            side = "3V3"
        sides[side].append(component["ref"])
    for side, refs in sides.items():
        if refs:
            groups.append({
                "name": f"side-{side}",
                "parts": refs,
                "reason": "Keep this supply side together and separate from the other side.",
            })

    edge = []
    for terminal in terminals:
        edge.append({
            "kind": "terminal",
            "name": terminal.get("label") or terminal.get("device"),
            "reason": "Place connectors and terminals on the board edge.",
        })
    for component in components:
        device = (component.get("device") or "").upper()
        if device.startswith(("CONN", "USB", "HEADER")) or component["ref"].upper().startswith("J"):
            edge.append({
                "kind": "connector",
                "ref": component["ref"],
                "reason": "Place connectors on the board edge.",
            })

    decoupling = []
    ics = [item for item in components if (item.get("pin_count") or 0) >= 4 or (item.get("ref") or "").upper().startswith("U")]
    caps = [item for item in components if (item.get("device") or "").upper() in ("CAP", "CAPACITOR")]
    for ic in ics:
        ic_nets = pin_nets.get(ic["ref"], set())
        near = [cap["ref"] for cap in caps if pin_nets.get(cap["ref"], set()) & ic_nets]
        if near:
            decoupling.append({"ic": ic["ref"], "capacitors": near, "reason": "Place decoupling capacitors next to the IC supply pins."})

    high_current = sorted({
        name for name in nets
        if _power_side(name) in ("12V", "GND") or "12" in name.upper()
    })
    plan_lines = [
        "Suggested PCB layout. This is a plan only; it does not edit ROOT.LYT.",
        "Place edge parts first: " + (", ".join(item.get("ref") or item.get("name") or "" for item in edge) or "none found") + ".",
    ]
    for group in groups:
        plan_lines.append(f"{group['name']}: {', '.join(group['parts'])}. {group['reason']}")
    for item in decoupling:
        plan_lines.append(f"Decoupling for {item['ic']}: {', '.join(item['capacitors'])}.")
    if high_current:
        plan_lines.append("Keep these power nets short and apart from signal traces: " + ", ".join(high_current) + ".")
    plan_lines.append("Route power and ground before signals. Use about 40-50 thou for power and 10-12 thou for signals.")

    return _ok(
        "layout_suggested",
        project_path=path,
        sheet=sheet,
        groups=groups,
        edge=edge,
        decoupling=decoupling,
        high_current_nets=high_current,
        routing_order=["power", "ground", "signal"],
        trace_widths={"power_thou": 50, "ground_thou": 50, "signal_thou": 12},
        plan="\n".join(plan_lines),
        layout_file_preserved=_has_lyt(path),
    )


def _has_lyt(path):
    try:
        with zipfile.ZipFile(path) as archive:
            return "ROOT.LYT" in archive.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


PCB_FILE_TOOLS = [
    {
        "name": "proteus_set_footprint",
        "description": "Set a component PACKAGE property in the .pdsprj file. Common through-hole packages include RES40, DIODE30, DO35, DIP04, DIP08, DIP14, and TO92.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "package": {"type": "string", "description": "Package name, for example RES40, DO35, or DIP04."},
                "sheet": {},
                "samples_dir": {"type": "string"},
                "force_package": {"type": "boolean", "description": "Accept a package that is not in the known list."},
                "project_path": {"type": "string"},
                "force": {"type": "boolean"},
            },
            "required": ["ref", "package", "project_path"],
        },
        "handler": tool_proteus_set_footprint,
    },
    {
        "name": "proteus_pcb_suggest_layout",
        "description": "Suggest a PCB grouping, edge placement, decoupling, routing order, and trace widths from the schematic. Does not edit ROOT.LYT or open Proteus.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string"},
                "sheet": {},
            },
            "required": ["project_path"],
        },
        "handler": tool_proteus_pcb_suggest_layout,
    },
]
