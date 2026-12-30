"""Headless reader for Proteus 8 .pdsprj archives.

The ZIP layout and the ROOT.DSN / ROOT.CDB record shapes follow the format
notes published by Fretzzz (MIT, Copyright (c) 2026 Fretzzz):

https://github.com/Fretzzz/proteus-mcp/blob/main/docs/FORMAT.md

This module is a separate Python reader. It does not copy that project's
source. Graph result files (the undocumented LISA partition) are not decoded.
"""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path


_PROP_RE = re.compile(r"\{([^=}\r\n]+)=([^}]*)\}")
_LABEL_KINDS = (
    "COMPONENT ID",
    "COMPONENT VALUE",
    "SUBCKT NAME",
    "SUBCKT ID",
    "PROPERTIES",
    "TERMINAL LABEL",
    "WIRE LABEL",
    "VPROBE LABEL",
    "IPROBE LABEL",
    "GENERATOR LABEL",
    "TAPE LABEL",
    "SCRIPT",
    "DESCRIPTION",
    "ACTIVE REGION",
)
_COMPONENT_KINDS = {"COMPONENT ID", "COMPONENT VALUE", "SUBCKT NAME", "SUBCKT ID", "PROPERTIES"}
_SECTION_MAGIC = b"ISIS CIRCUIT FILE\x1a"
_OBJECT_DATA = b"OBJECT DATA\x00"


def _u16(buf, offset):
    return int.from_bytes(buf[offset:offset + 2], "little")


def _u32(buf, offset):
    return int.from_bytes(buf[offset:offset + 4], "little", signed=False)


def _i32(buf, offset):
    return int.from_bytes(buf[offset:offset + 4], "little", signed=True)


def _in_bounds(buf, offset, size):
    return offset >= 0 and size >= 0 and offset + size <= len(buf)


def _printable(byte):
    return 32 <= byte <= 126 or byte >= 160


def _text_byte(byte):
    return byte in (9, 10, 13) or byte >= 32


def _pstr(buf, offset):
    if not _in_bounds(buf, offset, 1):
        return None
    length = buf[offset]
    end = offset + 1 + length
    if not _in_bounds(buf, offset + 1, length):
        return None
    return buf[offset + 1:end].decode("latin-1"), end


def _index_all(buf, needle, start=0, end=None):
    if end is None:
        end = len(buf)
    hits = []
    pos = start
    while True:
        found = buf.find(needle, pos, end)
        if found < 0:
            return hits
        hits.append(found)
        pos = found + 1


def _parse_properties(text):
    return {key.strip(): value for key, value in _PROP_RE.findall(text or "")}


def _parse_label_at(buf, kind_offset):
    kind_end = buf.find(b"\x00", kind_offset)
    if kind_end < 0 or buf[kind_offset - 1:kind_offset] != b"\x00":
        return None
    font_start = kind_offset - 2
    while font_start >= 0 and _printable(buf[font_start]) and kind_offset - 2 - font_start < 64:
        font_start -= 1
    if font_start < 1 or buf[font_start] > 1 or buf[font_start - 1] != 0xFF:
        return None
    font = buf[font_start + 1:kind_offset - 1].decode("latin-1")
    if not font:
        return None
    coords_end = (font_start - 1) - 24
    for length in range(255):
        start = coords_end - 8 - length - 2
        if start < 0:
            break
        if buf[start] != 0xFF or buf[start + 1] != length:
            continue
        text = buf[start + 2:start + 2 + length]
        if any(not _text_byte(byte) for byte in text):
            continue
        return {
            "offset": start,
            "end": kind_end + 5,
            "kind": buf[kind_offset:kind_end].decode("latin-1"),
            "text": text.decode("latin-1"),
            "x": _i32(buf, start + 2 + length),
            "y": _i32(buf, start + 6 + length),
        }
    return None


def _sheet_sections(buf, warnings):
    starts = _index_all(buf, _SECTION_MAGIC)
    trailer = None
    if starts and starts[0] >= 4:
        pointer = _i32(buf, starts[0] - 4)
        if starts[0] < pointer <= len(buf):
            trailer = pointer
        else:
            warnings.append("trailer pointer before the first sheet was not recognised")
    sections = []
    for index, start in enumerate(starts):
        nxt = starts[index + 1] if index + 1 < len(starts) else (trailer if trailer is not None else len(buf))
        object_at = buf.find(_OBJECT_DATA, start, nxt)
        object_start = object_at + len(_OBJECT_DATA) if object_at >= 0 else nxt
        sections.append({
            "index": index,
            "name": None,
            "offset": start,
            "object_start": object_start,
            "object_end": nxt,
        })
    if trailer is not None:
        for section in sections:
            needle = section["offset"].to_bytes(4, "little", signed=True)
            for hit in _index_all(buf, needle, trailer, len(buf)):
                name = _nearest_pstr(buf, hit, trailer)
                if name:
                    section["name"] = name
                    break
    return sections


def _nearest_pstr(buf, before, floor):
    for end in range(before, max(floor, before - 24), -1):
        for length in range(1, 64):
            start = end - length - 1
            if start < floor or buf[start] != length:
                continue
            raw = buf[start + 1:end]
            if raw and all(_printable(byte) for byte in raw):
                return raw.decode("latin-1")
    return None


def _wire_records(buf, section, warnings):
    wires = []
    offsets = set()
    for name in ("WIRE", "BUS WIRE"):
        pattern = b"\x02\x7f" + name.encode("latin-1") + b"\x00"
        for hit in _index_all(buf, pattern, section["object_start"], section["object_end"]):
            name_at = hit + 2
            origin = name_at - 0x19
            cursor = name_at + len(name) + 1
            if not _in_bounds(buf, cursor, 4):
                continue
            has_label = _u16(buf, cursor)
            cursor += 2
            label = None
            if has_label == 1:
                if cursor >= len(buf) or buf[cursor] != 0xFF:
                    warnings.append(f"wire label at 0x{cursor:x} was not parsed")
                    continue
                length = buf[cursor + 1]
                marker = cursor + 2 + length + 8 + 24
                if not _in_bounds(buf, marker, 3) or buf[marker] != 0xFF:
                    warnings.append(f"wire label at 0x{cursor:x} was not parsed")
                    continue
                font_end = buf.find(b"\x00", marker + 2)
                kind_end = buf.find(b"\x00", font_end + 1) if font_end >= 0 else -1
                if kind_end < 0:
                    continue
                label = _parse_label_at(buf, font_end + 1)
                if not label:
                    continue
                cursor = label["end"]
            elif has_label != 0:
                continue
            count = _u16(buf, cursor)
            cursor += 2
            if count < 1 or count > 10000 or not _in_bounds(buf, cursor, 8 * count):
                continue
            points = [
                {"x": _i32(buf, cursor + 8 * n), "y": _i32(buf, cursor + 8 * n + 4)}
                for n in range(count)
            ]
            wires.append({
                "sheet": section["index"],
                "offset": origin,
                "end": cursor + 8 * count,
                "bus": name == "BUS WIRE",
                "label": label["text"] if label else "",
                "points": points,
            })
            offsets.add(origin)
    return wires, offsets


def _labels(buf, section):
    found = {}
    for kind in _LABEL_KINDS:
        pattern = b"\x00" + kind.encode("latin-1") + b"\x00"
        for hit in _index_all(buf, pattern, section["object_start"], section["object_end"]):
            label = _parse_label_at(buf, hit + 1)
            if label:
                found[label["offset"]] = label
    return sorted(found.values(), key=lambda item: item["offset"])


def _props_block(buf, label):
    if not _in_bounds(buf, label["end"], 4):
        return False, 0, label["end"]
    length = _i32(buf, label["end"])
    text_at = label["end"] + 4
    fits = 0 < length < (1 << 20) and _in_bounds(buf, text_at, length)
    inline = len(label["text"].encode("latin-1"))
    has_block = fits and (inline == 0 or length != inline or buf[text_at] == 0x7B)
    return has_block, length, text_at


def _components(buf, section, labels, wire_offsets, warnings):
    by_end = {label["end"]: label for label in labels}
    valid = lambda ref: ref == 0 or ref in wire_offsets
    pending = []
    for label in labels:
        if label["kind"] != "PROPERTIES":
            continue
        chain = [label]
        current = label
        while True:
            previous = by_end.get(current["offset"])
            if not previous or previous["kind"] == "PROPERTIES" or previous["kind"] not in _COMPONENT_KINDS:
                break
            chain.insert(0, previous)
            current = previous
        has_block, length, text_at = _props_block(buf, label)
        if has_block:
            properties_text = buf[text_at:text_at + length].decode("latin-1", "replace")
            cursor = text_at + length
        else:
            properties_text = label["text"]
            cursor = text_at
        if not _in_bounds(buf, cursor, 3):
            continue
        pin_count = _u16(buf, cursor)
        device = _pstr(buf, cursor + 2)
        if not device or pin_count > 4096 or not device[0]:
            warnings.append(f"PROPERTIES label at 0x{label['offset']:x} is not a component body")
            continue
        pending.append((chain, properties_text, device[0], device[1], pin_count))

    def refs_at(record, header):
        chain, _text, _device, record_at, pin_count = record
        start = record_at + 8 + header
        if not _in_bounds(buf, start, 4 * pin_count):
            return None
        return [_i32(buf, start + 4 * pin) for pin in range(pin_count)]

    votes = {}
    chosen = {}
    for record in pending:
        fits = [header for header in (17, 13) if (refs := refs_at(record, header)) and any(refs) and all(valid(ref) for ref in refs)]
        if len(fits) == 1:
            chosen[id(record)] = fits[0]
            votes[fits[0]] = votes.get(fits[0], 0) + 1
    default_header = max(votes, key=votes.get) if votes else 17
    components = []
    for record in pending:
        chain, properties_text, device, record_at, pin_count = record
        header = chosen.get(id(record), default_header)
        start = record_at + 8 + header
        refs = refs_at(record, header) or []
        if refs and not all(valid(ref) for ref in refs):
            warnings.append(f"component {device} pin table does not line up with wires")
            refs = [ref if valid(ref) else 0 for ref in refs]
        text_of = {item["kind"]: item["text"] for item in chain}
        object_index = _i32(buf, record_at + 12)
        ref = (text_of.get("COMPONENT ID") or "").strip()
        if not _valid_ref(ref):
            ref = _instance_ref(device, object_index)
        if not _valid_ref(ref):
            warnings.append(f"dropped component with no reference ({device!r})")
            continue
        components.append({
            "sheet": section["index"],
            "ref": ref,
            "value": text_of.get("COMPONENT VALUE") or "",
            "device": device,
            "x": _i32(buf, record_at),
            "y": _i32(buf, record_at + 4),
            "rotation_deg": _i32(buf, record_at + 8) / 10,
            "object_index": object_index,
            "properties": _parse_properties(properties_text),
            "pin_wires": refs,
        })
    return components


def _valid_ref(ref):
    if not isinstance(ref, str):
        return False
    text = ref.strip()
    if not text or len(text) > 80:
        return False
    return all(32 <= ord(ch) < 127 for ch in text)


def _instance_ref(device, object_index):
    """Unannotated parts use the device name plus the record's object index.

    A real file stores plain RES, SWITCH, or '$IDC VOLTMETER'. The instance
    number is the object index, so the ref is RES#63 or '$IDC VOLTMETER#10'.
    A device string that already ends in #digits is kept as written.
    """
    if not _valid_ref(device):
        return ""
    text = device.strip()
    if re.search(r"#\d+$", text):
        return text
    index = _index_in_range(object_index)
    if index is None:
        return ""
    return f"{text}#{index}"


def _index_in_range(object_index):
    try:
        value = int(object_index)
    except (TypeError, ValueError, OverflowError):
        return None
    if value < 0 or value > 0xFFFF:
        return None
    return value


def _cdb_pins(cdb, object_index, ref, pin_count):
    if not _valid_ref(ref):
        return []
    value = _index_in_range(object_index)
    if value is None:
        return []
    try:
        ref_bytes = ref.encode("latin-1")
    except UnicodeEncodeError:
        return []
    if len(ref_bytes) > 255:
        return []
    try:
        key = value.to_bytes(4, "little") + bytes([len(ref_bytes)]) + ref_bytes
    except OverflowError:
        return []
    pos = 0
    while True:
        found = cdb.find(key, pos)
        if found < 0:
            return []
        cursor = found + len(key)
        if not _in_bounds(cdb, cursor, 4) or _u32(cdb, cursor) != pin_count:
            pos = found + 1
            continue
        cursor += 4
        pins = []
        ok = True
        for _ in range(pin_count):
            name = _pstr(cdb, cursor)
            if not name:
                ok = False
                break
            number = _pstr(cdb, name[1])
            if not number:
                ok = False
                break
            pins.append({"name": name[0], "number": number[0]})
            cursor = number[1]
        if ok:
            return pins
        pos = found + 1


def _cdb_part(cdb, ref, value, device):
    try:
        parts = [item.encode("latin-1") for item in (ref, value, device)]
    except UnicodeEncodeError:
        return None
    if any(len(item) > 255 for item in parts):
        return None
    key = b"".join(bytes([len(item)]) + item for item in parts)
    pos = 0
    while True:
        found = cdb.find(key, pos)
        if found < 0:
            return None
        package = _pstr(cdb, found + len(key))
        if not package or not _in_bounds(cdb, package[1], 4):
            pos = found + 1
            continue
        length = _u32(cdb, package[1])
        if length > (1 << 20) or not _in_bounds(cdb, package[1] + 4, length):
            pos = found + 1
            continue
        text = cdb[package[1] + 4:package[1] + 4 + length].decode("latin-1", "replace")
        return {"package": package[0], "properties_text": text, "properties": _parse_properties(text)}


def _symbol_before(buf, label_start):
    for gap in (6, 0):
        end = label_start - gap
        for length in range(1, 64):
            start = end - length - 1
            if start < 1 or buf[start] != length or buf[start + 1] != 0x24:
                continue
            name = buf[start + 1:end].decode("latin-1", "replace")
            if name.startswith("$") and all(32 <= ord(ch) < 127 for ch in name):
                return name
    return ""


def _terminals(buf, labels, wire_offsets, sheet):
    """TERMINAL LABEL text is the net name Proteus shows for that wire."""
    found = []
    for label in labels:
        if label["kind"] != "TERMINAL LABEL":
            continue
        slot = label["end"]
        wire = _i32(buf, slot) if _in_bounds(buf, slot, 4) else 0
        if wire and wire not in wire_offsets:
            wire = 0
        name = (label["text"] or "").strip()
        symbol = _symbol_before(buf, label["offset"])
        if not name:
            upper = symbol.upper()
            if "GROUND" in upper:
                name = "GND"
            elif "POWER" in upper:
                name = "VCC"
        if not name:
            continue
        found.append({"sheet": sheet, "name": name, "wire": wire, "symbol": symbol})
    return found


def parse_dsn(buf):
    warnings = []
    if not buf.startswith(b"ISIS SCHEMATIC FILE"):
        warnings.append('missing "ISIS SCHEMATIC FILE" magic')
    sections = _sheet_sections(buf, warnings)
    components = []
    wires = []
    junctions = []
    terminals = []
    labels = []
    for section in sections:
        section_wires, offsets = _wire_records(buf, section, warnings)
        section_labels = _labels(buf, section)
        wires.extend(section_wires)
        components.extend(_components(buf, section, section_labels, offsets, warnings))
        junctions.extend(_junctions(buf, section, offsets))
        terminals.extend(_terminals(buf, section_labels, offsets, section["index"]))
        for label in section_labels:
            labels.append({**label, "sheet": section["index"]})
    return {
        "sections": sections,
        "components": components,
        "wires": wires,
        "junctions": junctions,
        "terminals": terminals,
        "labels": labels,
        "warnings": warnings,
    }


class _UnionFind:
    def __init__(self):
        self.parent = {}

    def add(self, item):
        self.parent.setdefault(item, item)

    def find(self, item):
        self.add(item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left, right):
        if not left or not right:
            return
        self.parent[self.find(left)] = self.find(right)


def _junctions(buf, section, wire_offsets):
    """Connection nodes are 01, x, y, then four wire offsets. Unused slots are 0."""
    found = []
    if not wire_offsets:
        return found
    start = section["object_start"]
    end = section["object_end"]
    pos = start
    while pos + 25 <= end:
        hit = buf.find(b"\x01", pos, end)
        if hit < 0 or hit + 25 > end:
            break
        refs = [_i32(buf, hit + 9 + 4 * slot) for slot in range(4)]
        used = [ref for ref in refs if ref]
        if len(used) >= 2 and all(ref == 0 or ref in wire_offsets for ref in refs):
            found.append(refs)
            pos = hit + 25
        else:
            pos = hit + 1
    return found


def _build_nets(parsed, cdb):
    groups = _UnionFind()
    wire_name = {}
    for wire in parsed["wires"]:
        groups.add(wire["offset"])
        if wire["label"]:
            wire_name[wire["offset"]] = wire["label"]
    for terminal in parsed.get("terminals", []):
        if terminal.get("wire") and terminal.get("name"):
            wire_name.setdefault(terminal["wire"], terminal["name"])
    for refs in parsed.get("junctions", []):
        live = [ref for ref in refs if ref]
        for ref in live[1:]:
            groups.union(live[0], ref)
    pins_by_component = []
    for component in parsed["components"]:
        pins = _cdb_pins(cdb, component["object_index"], component["ref"], len(component["pin_wires"])) if cdb else []
        part = _cdb_part(cdb, component["ref"], component["value"], component["device"]) if cdb else None
        if part:
            component["package"] = part["package"]
            component["properties"] = {**part["properties"], **component["properties"]}
        else:
            component.setdefault("package", "")
        named = []
        for index, wire in enumerate(component["pin_wires"]):
            pin = pins[index] if index < len(pins) else {"name": "", "number": str(index + 1)}
            named.append({**pin, "wire": wire, "implicit": wire == 0 and pin["name"].upper() in {"VCC", "GND", "VDD", "VSS"}})
            if wire:
                groups.add(wire)
        component["pins"] = named
        pins_by_component.append(component)
    canonical_name = {}
    for offset, name in wire_name.items():
        canonical_name.setdefault(groups.find(offset), name)
    nets = {}
    for component in pins_by_component:
        for pin in component["pins"]:
            if pin["wire"]:
                root = groups.find(pin["wire"])
                fallback = canonical_name.get(root, "")
            elif pin["implicit"]:
                root = "implicit:" + pin["name"].upper()
                fallback = pin["name"].upper()
            else:
                continue
            slot = nets.setdefault(root, {"name": fallback, "pins": []})
            if not slot["name"]:
                slot["name"] = fallback
            slot["pins"].append(f"{component['ref']}.{pin['name'] or pin['number']}")
    for terminal in parsed.get("terminals", []):
        if not terminal.get("wire") or not terminal.get("name"):
            continue
        root = groups.find(terminal["wire"])
        slot = nets.setdefault(root, {"name": terminal["name"], "pins": []})
        if not slot["name"]:
            slot["name"] = terminal["name"]
        if terminal["name"] not in slot["pins"]:
            slot["pins"].append(terminal["name"])
    named_nets = []
    for index, (root, slot) in enumerate(nets.items(), start=1):
        named_nets.append({
            "name": slot["name"] or f"#{index:05d}",
            "pins": slot["pins"],
            "implicit": isinstance(root, str) and root.startswith("implicit:"),
        })
    return named_nets


def _xml_meta(raw):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {"parse_error": "PROJECT.XML is not well-formed XML"}
    return {key: value for key, value in root.attrib.items()}


def _bom(components):
    groups = {}
    for component in components:
        if not component.get("ref"):
            continue
        key = (component.get("device") or "", component.get("value") or "", component.get("package") or "")
        bucket = groups.setdefault(key, {"device": key[0], "value": key[1], "package": key[2], "qty": 0, "refs": []})
        bucket["qty"] += 1
        bucket["refs"].append(component["ref"])
    return sorted(groups.values(), key=lambda item: (item["device"], item["value"], item["refs"][0] if item["refs"] else ""))


def read_project(path):
    """Return sheets, parts, nets and a BOM from a .pdsprj file.

    `verified` is headless: the reader does not launch Proteus. A missing
    magic or an unparsed pin table is reported in `warnings` rather than
    treated as a successful empty design.
    """
    project = Path(path)
    if not project.is_file():
        return {"error": f"File not found: {path}"}
    try:
        archive = zipfile.ZipFile(project)
    except zipfile.BadZipFile:
        return {"error": f"Not a ZIP archive: {path}"}
    with archive:
        entries = archive.namelist()
        warnings = []
        xml_meta = {}
        if "PROJECT.XML" in entries:
            xml_meta = _xml_meta(archive.read("PROJECT.XML"))
        else:
            warnings.append("PROJECT.XML is absent")
        dsn = b""
        parsed = {"sections": [], "components": [], "wires": [], "labels": [], "warnings": []}
        if "ROOT.DSN" in entries:
            dsn = archive.read("ROOT.DSN")
            parsed = parse_dsn(dsn)
            warnings.extend(parsed["warnings"])
        else:
            warnings.append("ROOT.DSN is absent")
        cdb = archive.read("ROOT.CDB") if "ROOT.CDB" in entries else b""
        if dsn and not cdb:
            warnings.append("ROOT.CDB is absent; pin names are limited to the schematic pin order")
        nets = _build_nets(parsed, cdb) if dsn else []
        firmware = [name for name in entries if name.upper().startswith("FIRMWARE/")]
        sheets = [
            {"index": section["index"], "name": section["name"] or f"sheet {section['index'] + 1}"}
            for section in parsed["sections"]
        ]
        components = []
        for component in parsed["components"]:
            components.append({
                "ref": component["ref"],
                "value": component["value"],
                "device": component["device"],
                "package": component.get("package", ""),
                "sheet": component["sheet"],
                "properties": component["properties"],
                "pins": [
                    {"name": pin["name"], "number": pin["number"], "net_wire": pin["wire"], "implicit": pin["implicit"]}
                    for pin in component.get("pins", [])
                ],
                "x": component.get("x"),
                "y": component.get("y"),
                "rotation_deg": component.get("rotation_deg"),
            })
        return {
            "file_path": str(project.resolve()),
            "is_valid_proteus_project": "ROOT.DSN" in entries or "PROJECT.XML" in entries,
            "entries": entries,
            "project_xml": xml_meta,
            "sheets": sheets,
            "components": components,
            "nets": nets,
            "bom": _bom(parsed["components"]),
            "firmware_files": firmware,
            "warnings": warnings,
            "format_credit": "https://github.com/Fretzzz/proteus-mcp (MIT)",
        }
