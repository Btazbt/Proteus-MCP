"""Map Proteus device names to donor .pdsprj files that already place them.

place_device clones a placed component, so a library name alone is not enough.
The index scans Proteus sample projects and any user donor projects, then
remembers which file contains each placed device and terminal symbol.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from proteus_mcp.pdsprj_format import PdsprjError, PdsprjProject

DEFAULT_SAMPLES = r"C:\ProgramData\Labcenter Electronics\Proteus 8 Professional\SAMPLES"

_MEMORY = {}


def samples_dir(explicit=None):
    """Resolve the samples folder: argument, PROTEUS_SAMPLES, PROTEUS_DATA, then the default."""
    if explicit:
        return str(explicit)
    env_samples = os.environ.get("PROTEUS_SAMPLES")
    if env_samples:
        return env_samples
    program_data = os.environ.get("PROTEUS_DATA")
    if program_data:
        candidate = os.path.join(program_data, "SAMPLES")
        if os.path.isdir(candidate):
            return candidate
        if os.path.isdir(program_data):
            return program_data
    return DEFAULT_SAMPLES


def _extra_donors(explicit=None):
    paths = []
    if explicit:
        if isinstance(explicit, (str, Path)):
            paths.append(str(explicit))
        else:
            paths.extend(str(item) for item in explicit)
    env = os.environ.get("PROTEUS_DONORS") or ""
    for item in env.split(os.pathsep):
        if item.strip():
            paths.append(item.strip())
    return paths


def _iter_projects(root):
    if not root or not os.path.isdir(root):
        return
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            if name.lower().endswith(".pdsprj"):
                yield os.path.join(dirpath, name)


def _cache_path():
    override = os.environ.get("PROTEUS_DONOR_CACHE")
    if override:
        return override
    return os.path.join(tempfile.gettempdir(), "proteus_mcp_donor_index.json")


def _stamp(paths):
    stamps = []
    for path in paths:
        try:
            stat = os.stat(path)
        except OSError:
            continue
        stamps.append((path, int(stat.st_mtime), int(stat.st_size)))
    return stamps


def _scan_project(path):
    devices = {}
    symbols = set()
    try:
        project = PdsprjProject.open(path)
    except (OSError, PdsprjError, Exception):
        return devices, symbols
    if project.dsn.library is not None:
        symbols.update(entry.name for entry in project.dsn.library.symbols)
    for sheet in project.sheets():
        if not sheet.get("decoded"):
            continue
        try:
            components = project.components(sheet["index"])
        except PdsprjError:
            continue
        for component in components:
            device = (component.get("device") or "").strip()
            if device and device.upper() not in devices:
                devices[device.upper()] = {
                    "device": device,
                    "path": path,
                    "ref": component.get("ref"),
                    "sheet": component.get("sheet"),
                    "pin_count": component.get("pin_count"),
                }
    return devices, symbols


def build_index(samples=None, donors=None, use_cache=True):
    """Return {"devices": {...}, "symbols": {...}, "projects": n}."""
    root = samples_dir(samples)
    project_paths = list(_iter_projects(root))
    for donor in _extra_donors(donors):
        if os.path.isdir(donor):
            project_paths.extend(_iter_projects(donor))
        elif os.path.isfile(donor):
            project_paths.append(donor)
    # User donors win over samples: scan them last and overwrite.
    ordered = []
    seen = set()
    for path in project_paths:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            ordered.append(path)
    stamp = _stamp(ordered)
    cache_key = (root, tuple(stamp))
    if use_cache and cache_key in _MEMORY:
        return _MEMORY[cache_key]

    disk = _cache_path()
    if use_cache and os.path.isfile(disk):
        try:
            with open(disk, encoding="utf-8") as handle:
                saved = json.load(handle)
            if saved.get("stamp") == [list(item) for item in stamp] and saved.get("root") == root:
                _MEMORY[cache_key] = saved["index"]
                return saved["index"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            pass

    devices = {}
    symbols = {}
    # Samples first, then explicit donors so a user file replaces a sample.
    sample_set = {os.path.normcase(os.path.abspath(path)) for path in _iter_projects(root)}
    ordered.sort(key=lambda path: 0 if os.path.normcase(os.path.abspath(path)) in sample_set else 1)
    for path in ordered:
        found, found_symbols = _scan_project(path)
        devices.update(found)
        for symbol in found_symbols:
            symbols[symbol.upper()] = path
    index = {"devices": devices, "symbols": symbols, "projects": len(ordered), "samples_dir": root}
    _MEMORY[cache_key] = index
    if use_cache:
        try:
            with open(disk, "w", encoding="utf-8") as handle:
                json.dump({"root": root, "stamp": [list(item) for item in stamp], "index": index}, handle)
        except OSError:
            pass
    return index


def find_device(device, samples=None, donors=None):
    """Return the donor record for a placed device, or None."""
    if not device:
        return None
    index = build_index(samples=samples, donors=donors)
    return index["devices"].get(str(device).strip().upper())


def find_symbol(symbol, samples=None, donors=None):
    """Return a donor path that contains a library symbol, or None."""
    if not symbol:
        return None
    index = build_index(samples=samples, donors=donors)
    return index["symbols"].get(str(symbol).strip().upper())


def clear_cache():
    _MEMORY.clear()
