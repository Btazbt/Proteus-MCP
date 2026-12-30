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

    parent = {component["ref"]: component["ref"] for component in components}

    def find_ref(ref):
        while parent[ref] != ref:
            parent[ref] = parent[parent[ref]]
            ref = parent[ref]
        return ref

    signal_nets = {
        name for name in nets
        if _power_side(name) not in ("GND",) and not str(name).startswith("NET_")
    }
    for name in signal_nets:
        refs = []
        for member in nets[name]:
            ref = member.split(".", 1)[0]
            if ref in parent and ref not in refs:
                refs.append(ref)
        for ref in refs[1:]:
            parent[find_ref(ref)] = find_ref(refs[0])
    grouped = {}
    for component in components:
        grouped.setdefault(find_ref(component["ref"]), []).append(component["ref"])
    groups = []
    for refs in grouped.values():
        groups.append({
            "name": "net-group-" + refs[0],
            "parts": refs,
            "reason": "Keep parts that share a signal net together.",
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
    caps = [item for item in components if (item.get("device") or "").upper() in ("CAP", "CAPACITOR")]
    for cap in caps:
        cap_nets = pin_nets.get(cap["ref"], set())
        grounded = any(_power_side(name) == "GND" for name in cap_nets)
        signal = sorted(name for name in cap_nets if _power_side(name) != "GND")
        if grounded and signal:
            net_name = signal[0]
            pins = sorted(
                member for member in nets.get(net_name, [])
                if not member.startswith("TERM:") and not member.startswith(cap["ref"] + ".")
            )
            decoupling.append({
                "net": net_name,
                "pins": pins,
                "capacitors": [cap["ref"]],
                "reason": "This capacitor sits between " + net_name + " and GND.",
            })

    hints = {str(item).upper() for item in (args.get("high_current_nets") or [])}
    power_parts = [
        component for component in components
        if (component.get("device") or "").upper().startswith(("CONN", "FUSE", "REG", "78", "79"))
        or (component.get("ref") or "").upper().startswith(("J", "F"))
    ]
    high_current = sorted({
        name for name in nets
        if name.upper() in hints or (
            _power_side(name) == "12V" and any(pin_nets.get(part["ref"], set()) & {name} for part in power_parts)
        )
    })
    plan_lines = [
        "Suggested PCB layout. This is a plan only; it does not edit ROOT.LYT.",
        "Place edge parts first: " + (", ".join(item.get("ref") or item.get("name") or "" for item in edge) or "none found") + ".",
    ]
    for group in groups:
        plan_lines.append(f"{group['name']}: {', '.join(group['parts'])}. {group['reason']}")
    for item in decoupling:
        pins = ", ".join(item.get("pins") or []) or "no other pins"
        plan_lines.append(
            f"{', '.join(item['capacitors'])} decouples {item['net']} ({pins})."
        )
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
