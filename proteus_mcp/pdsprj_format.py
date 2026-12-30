"""Headless reader and writer for Labcenter Proteus 8 (.pdsprj) project files.

Stdlib-only Python 3.12 implementation.

Format knowledge incorporates findings from:
- Fretzzz/proteus-mcp (MIT License, Copyright (c) 2026 Fretzzz)
- Xedygen/proteus-mcp (MIT License)
- Direct reverse-engineering against Proteus 8.16 SP3 (RELEASE=816, FILEVER=847)
  corpus files (43 projects including multi-sheet hierarchical designs).

Coordinates are signed 32-bit integers in units of 10 nm:
  1 inch = 2,540,000 units
  0.1 inch (1 default grid step / 100 thou) = 254,000 units
  1 thou (mil) = 2,540 units
  Y axis points UP.
  Rotations are in tenths of a degree (e.g., 900 = 90 deg CCW).
"""

from __future__ import annotations

import copy
import io
import math
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
UNITS_PER_INCH = 2_540_000
UNITS_PER_THOU = 2_540
GRID = 254_000  # 0.1 inch = 100 thou

DSN_MAGIC = b"ISIS SCHEMATIC FILE\x1a"
DCD_MAGIC = b"DESIGN CONFIGURATION DATA\x1a"
CIRCUIT_MAGIC = b"ISIS CIRCUIT FILE\x1a"
OBJECT_DATA = b"OBJECT DATA\x00"

TERMINAL_SYMBOLS: dict[str, str] = {
    "ground": "$TERGROUND",
    "gnd": "$TERGROUND",
    "power": "$TERPOWER",
    "vcc": "$TERPOWER",
    "input": "$TERINPUT",
    "output": "$TEROUTPUT",
    "bidir": "$TERBIDIR",
    "default": "$TERDEFAULT",
    "bus": "$TERBUS",
    "chassis": "$TERCHASSIS",
    "nc": "$TERNC",
}

DEFAULT_WIRE_STYLE = (
    b"\x00\xc0\x9e\x00\x00\x00\x40\x00\x00\x01\xff\xff\xff\x00\xff\xff"
    b"\xff\x00\x02\x7fWIRE\x00"
)
DEFAULT_BUS_STYLE = (
    b"\x00\x50\x53\x02\x00\x00\x00\xc0\x00\x01\xff\xff\xff\x00\xff\xff"
    b"\xff\x00\x02\x7fBUS WIRE\x00"
)
# Attribute bytes Proteus writes on hand-placed terminals.
TERMINAL_ATTRIBUTES = {
    "$TERGROUND": b"\x0d\x00\x00\x00\x00\x00",
    "$TERPOWER": b"\x0d\x00\x00\x00\x00\x00",
    "$TERINPUT": b"\x0a\x00\x00\x00\x00\x00",
    "$TEROUTPUT": b"\x0b\x00\x00\x00\x00\x00",
    "$TERDEFAULT": b"\x09\x00\x00\x00\x00\x00",
    "$TERBUS": b"\x09\x00\x00\x00\x00\x00",
}
_LABEL_TRANSFORMS = {
    "WIRE LABEL": b"\x00\x00\x00\x00\x00\x00",
    "TERMINAL LABEL": b"\x00\x00\x00\x00\x08\x00",
    "COMPONENT ID": b"\x00\x00\x00\x00\x00\x00",
    "COMPONENT VALUE": b"\x00\x00\x02\x00\x00\x00",
    "PROPERTIES": b"\x00\x00\x00\x00\x04\x00",
    "SCRIPT": b"\x00\x00\x00\x00\x08\x00",
}


def _make_text_style(kind: str, visible: bool = True, height: int = 0x0003E030,
                     width: int = 0x000319C0, color: int = 0x00000000) -> bytes:
    """Build a Proteus text label style payload (excluding the leading u32 length)."""
    vis = b"\x01" if visible else b"\x00"
    return (
        struct.pack("<III", height, width, color)
        + b"\x01\x20\xff"
        + vis
        + b"Default Font\x00"
        + kind.encode("latin-1")
        + b"\x00\x00\x00\x00\x00"
    )


def _wire_label_position(points: list, label: str) -> tuple[int, int]:
    """Place left-aligned net text above the longest wire segment."""
    a, b = max(zip(points, points[1:]), key=lambda q: abs(q[1][0] - q[0][0]) + abs(q[1][1] - q[0][1]))
    mx, my = (int(a[0]) + int(b[0])) // 2, (int(a[1]) + int(b[1])) // 2
    if a[0] == b[0]:
        return mx + GRID // 4, my
    width = len(label) * 101_600
    return min(mx - width // 2, max(int(a[0]), int(b[0]))), my + GRID // 3


def make_text(text: str, x: int, y: int, kind: str, visible: bool = True,
              transform: bytes | None = None) -> dict[str, Any]:
    if transform is None:
        transform = _LABEL_TRANSFORMS.get(kind, b"\x00\x00\x00\x00\x00\x00")
    return {
        "text": text,
        "xy": [int(x), int(y)],
        "transform": transform,
        "style": _make_text_style(kind, visible=visible),
    }


def _wire_label_transform(points: list) -> bytes:
    """Horizontal wire labels are unrotated. Vertical labels use the Proteus 90-degree transform."""
    if len(points) >= 2 and points[0][0] == points[-1][0] and points[0][1] != points[-1][1]:
        return b"\x84\x03\x00\x00\x00\x00"
    return b"\x00\x00\x00\x00\x00\x00"


class PdsprjError(Exception):
    pass


# ---------------------------------------------------------------------------
# Low-level binary helpers
# ---------------------------------------------------------------------------
class _Reader:
    __slots__ = ("data", "offset")

    def __init__(self, data: bytes, offset: int = 0):
        self.data = data
        self.offset = offset

    def read(self, n: int) -> bytes:
        if n < 0 or self.offset + n > len(self.data):
            raise PdsprjError(f"truncated read of {n} bytes at {self.offset:#x}")
        start = self.offset
        self.offset += n
        return self.data[start:self.offset]

    def u8(self) -> int:
        b = self.data[self.offset]
        self.offset += 1
        return b

    def u16(self) -> int:
        v = struct.unpack_from("<H", self.data, self.offset)[0]
        self.offset += 2
        return v

    def u32(self) -> int:
        v = struct.unpack_from("<I", self.data, self.offset)[0]
        self.offset += 4
        return v

    def i32(self) -> int:
        v = struct.unpack_from("<i", self.data, self.offset)[0]
        self.offset += 4
        return v

    def xy(self) -> list[int]:
        x, y = struct.unpack_from("<ii", self.data, self.offset)
        self.offset += 8
        return [x, y]

    def pstr(self) -> str:
        n = self.u8()
        return self.read(n).decode("latin-1")

    def text(self) -> dict[str, Any]:
        start = self.offset
        if self.u8() != 0xFF:
            raise PdsprjError(f"expected text 0xFF marker at {start:#x}")
        val = self.pstr()
        xy = self.xy()
        tr = self.read(6)
        st_len = self.u32()
        if not (4 <= st_len <= 8192):
            raise PdsprjError(f"invalid text style length {st_len} at {start:#x}")
        style = self.read(st_len - 4)
        return {"text": val, "xy": xy, "transform": tr, "style": style}


def _pstr(s: str) -> bytes:
    raw = s.encode("latin-1")
    if len(raw) > 255:
        raise PdsprjError(f"pstr > 255 bytes: {s[:40]!r}")
    return bytes([len(raw)]) + raw


def _pack_text(t: dict[str, Any]) -> bytes:
    return (
        b"\xff"
        + _pstr(t["text"])
        + struct.pack("<ii", int(t["xy"][0]), int(t["xy"][1]))
        + t["transform"]
        + struct.pack("<I", len(t["style"]) + 4)
        + t["style"]
    )


def _xy(p: list[int] | tuple[int, int]) -> bytes:
    return struct.pack("<ii", int(p[0]), int(p[1]))


def _u32s(vals) -> bytes:
    return b"".join(struct.pack("<I", int(v)) for v in vals)


def _read_props(r: _Reader, shown: str) -> tuple[int, bytes, bool]:
    n = r.u32()
    raw = shown.encode("latin-1")
    if len(raw) == n:
        return n, raw, True
    return n, r.read(n), False


_PROP_RE = re.compile(r"\{([^=}\r\n]+)=([^}]*)\}")


def parse_properties(text: str) -> dict[str, str]:
    return {k.strip(): v for k, v in _PROP_RE.findall(text or "")}


def format_properties(existing: str, updates: dict[str, str | None]) -> str:
    """Apply key->value (or key->None to delete) edits preserving original line endings."""
    lines = existing.splitlines(keepends=True)
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        m = _PROP_RE.fullmatch(line.rstrip("\r\n"))
        if m:
            k = m.group(1).strip()
            if k in updates:
                seen.add(k)
                if updates[k] is None:
                    continue
                eol = line[len(line.rstrip("\r\n")):] or "\n"
                out.append(f"{{{k}={updates[k]}}}{eol}")
                continue
        out.append(line)
    trailing: list[str] = []
    while out and out[-1].strip() == "":
        trailing.insert(0, out.pop())
    for k, v in updates.items():
        if k not in seen and v is not None:
            out.append(f"{{{k}={v}}}\n")
    out.extend(trailing)
    return "".join(out)


# ---------------------------------------------------------------------------
# Embedded Library Section (in ROOT.DSN before first ISIS CIRCUIT FILE)
# ---------------------------------------------------------------------------
@dataclass
class LibraryEntry:
    name: str
    raw: bytes


@dataclass
class EmbeddedLibrary:
    prefix: bytes
    symbols: list[LibraryEntry] = field(default_factory=list)
    devices: list[LibraryEntry] = field(default_factory=list)
    suffix: bytes = b""

    def has_symbol(self, name: str) -> bool:
        return any(e.name == name for e in self.symbols)

    def has_device(self, name: str) -> bool:
        return any(e.name == name for e in self.devices)

    def get_symbol(self, name: str) -> LibraryEntry | None:
        for e in self.symbols:
            if e.name == name:
                return e
        return None

    def get_device(self, name: str) -> LibraryEntry | None:
        for e in self.devices:
            if e.name == name:
                return e
        return None

    def add_symbol(self, entry: LibraryEntry) -> None:
        if self.has_symbol(entry.name):
            return
        self.symbols.append(copy.deepcopy(entry))
        self.symbols.sort(key=lambda e: e.name)

    def add_device(self, entry: LibraryEntry) -> None:
        if self.has_device(entry.name):
            return
        self.devices.append(copy.deepcopy(entry))
        self.devices.sort(key=lambda e: e.name)

    def build(self) -> bytes:
        parts = [self.prefix]
        for table in (self.symbols, self.devices):
            parts.append(b"\xfe\xff")
            for e in table:
                parts.append(e.raw)
            parts.append(b"\x00")
        parts.append(self.suffix)
        return b"".join(parts)

    def device_pins(self, device_name: str) -> list[dict[str, Any]]:
        """Parse pin records from an embedded device symbol in table[1]."""
        ent = self.get_device(device_name)
        if not ent:
            return []
        raw = ent.raw
        nl = raw[0]
        hdr_off = 1 + nl
        if hdr_off + 32 > len(raw):
            return []
        ts, sz, sz2, pin_count, magic, unk, gfx_count, one = struct.unpack_from("<8I", raw, hdr_off)
        if pin_count == 0 or pin_count > 512:
            return []
        o = hdr_off + 32
        for _ in range(gfx_count):
            if o + 4 > len(raw):
                return []
            rlen = struct.unpack_from("<I", raw, o)[0]
            if rlen < 8 or o + rlen > len(raw):
                return []
            o += rlen
        pins: list[dict[str, Any]] = []
        for _ in range(pin_count):
            if o + 16 > len(raw):
                break
            px, py, angle, mirror = struct.unpack_from("<iihH", raw, o + 4)
            o += 16
            cstrs = []
            for _ in range(3):
                z = raw.find(b"\x00", o)
                if z < 0:
                    return pins
                cstrs.append(raw[o:z].decode("latin-1", "replace"))
                o = z + 1
            glyph, pname, pnum = cstrs
            plen = GRID if "SHORT" in glyph.upper() else (2 * GRID)
            lx = plen if (mirror & 1) else -plen
            ly = 0
            rad = math.radians(angle / 10.0)
            ca, sa = round(math.cos(rad)), round(math.sin(rad))
            cx = px + lx * ca - ly * sa
            cy = py + lx * sa + ly * ca
            pins.append({
                "x": px, "y": py,
                "conn_x": int(cx), "conn_y": int(cy),
                "angle": angle, "mirror": mirror,
                "glyph": glyph, "name": pname, "number": pnum,
            })
        return pins


def _parse_embedded_library(dsn: bytes, first_sec: int) -> EmbeddedLibrary | None:
    dcd = dsn.find(DCD_MAGIC)
    if dcd < 0:
        return None
    dir_ptr_at = first_sec - 4
    start = -1
    pos = dcd
    while pos < dir_ptr_at:
        i = dsn.find(b"\xfe\xff", pos, dir_ptr_at)
        if i < 0:
            break
        nl = dsn[i + 2]
        if 2 <= nl <= 64 and all(32 <= b < 127 for b in dsn[i + 3:i + 3 + nl]):
            sz = struct.unpack_from("<I", dsn, i + 3 + nl + 4)[0]
            if 8 <= sz < dir_ptr_at - i:
                start = i
                break
        pos = i + 1
    if start < 0:
        return None

    o = start
    tables: list[list[LibraryEntry]] = []
    while o < dir_ptr_at and len(tables) < 2:
        if dsn[o:o + 2] != b"\xfe\xff":
            break
        o += 2
        ents: list[LibraryEntry] = []
        while o < dir_ptr_at:
            nl = dsn[o]
            if nl == 0:
                o += 1
                break
            name = dsn[o + 1:o + 1 + nl].decode("latin-1")
            _, sz = struct.unpack_from("<II", dsn, o + 1 + nl)
            end_e = o + 1 + nl + 4 + sz
            ents.append(LibraryEntry(name=name, raw=dsn[o:end_e]))
            o = end_e
        tables.append(ents)
    if len(tables) != 2:
        return None
    return EmbeddedLibrary(
        prefix=dsn[:start],
        symbols=tables[0],
        devices=tables[1],
        suffix=dsn[o:dir_ptr_at],
    )


# ---------------------------------------------------------------------------
# DSN Object Records
# ---------------------------------------------------------------------------
def _is_wire(data: bytes, at: int) -> bool:
    if at + 5 > len(data) or data[at] not in (0, 1):
        return False
    n = struct.unpack_from("<I", data, at + 1)[0]
    return 9 <= n <= 512 and at + 1 + n <= len(data) and data[at + 1 + n - 5:at + 1 + n] == b"WIRE\x00"


def _is_instrument(data: bytes, at: int) -> bool:
    return (
        at + 27 < len(data)
        and data[at + 15] == 9
        and 65 <= data[at + 16] <= 90
        and data[at + 25] < 32
        and data[at + 26] == ord("$")
    )


def _find_all_wire_starts(data: bytes, begin: int, end: int) -> set[int]:
    ws: set[int] = set()
    pos = begin
    while True:
        i = data.find(b"WIRE\x00", pos, end)
        if i < 0:
            break
        for back in range(9, 64):
            st = i + 5 - back - 1
            if st >= begin and data[st] in (0, 1) and struct.unpack_from("<I", data, st + 1)[0] == back:
                ws.add(st)
                break
        pos = i + 1
    return ws


def _read_component(r: _Reader, end: int, wire_starts: set[int]) -> dict[str, Any]:
    start = r.offset
    kind = r.u8()
    labels = [r.text() for _ in range(4)]
    props_n, props, props_inline = _read_props(r, labels[3]["text"])
    pins = r.u16()
    device = r.pstr()
    origin = r.xy()
    transform = r.read(4)
    o = r.offset
    d = r.data
    chosen: int | None = None
    for hlen in (13, 9, 17):
        cand = o + hlen + pins * 4
        if cand > end:
            continue
        ptrs = struct.unpack_from(f"<{pins}I", d, o + hlen) if pins else ()
        if all(p == 0 or p in wire_starts for p in ptrs):
            nb = d[cand] if cand < len(d) else -1
            if (
                cand == end
                or nb == 0xFF
                or _is_wire(d, cand)
                or _is_instrument(d, cand)
                or (nb in (0x00, 0x08) and cand + 1 < end and d[cand + 1] == 0xFF)
                or nb in (0x01, 0x02, 0x04, 0x05, 0x10, 0x20, 0x21, 0x22, 0x23, 0x28)
            ):
                chosen = hlen
                break
    if chosen is None:
        raise PdsprjError(f"cannot determine component header size for {device!r} at {start:#x}")
    identity = r.u32()
    pin_header = r.read(chosen - 4)
    pointers = [r.u32() for _ in range(pins)]
    return {
        "type": "component",
        "start": start,
        "kind": kind,
        "labels": labels,
        "props_n": props_n,
        "props": props,
        "props_inline": props_inline,
        "device": device,
        "origin": origin,
        "transform": transform,
        "identity": identity,
        "pin_header": pin_header,
        "pointers": pointers,
    }


def _write_component(o: dict[str, Any], ptr) -> bytes:
    return (
        bytes([o["kind"]])
        + b"".join(_pack_text(t) for t in o["labels"])
        + struct.pack("<I", o["props_n"])
        + (b"" if o["props_inline"] else o["props"])
        + struct.pack("<H", len(o["pointers"]))
        + _pstr(o["device"])
        + _xy(o["origin"])
        + o["transform"]
        + struct.pack("<I", o["identity"])
        + o["pin_header"]
        + _u32s(ptr(p) for p in o["pointers"])
    )


def _read_wire(r: _Reader) -> dict[str, Any]:
    start = r.offset
    flags = r.u8()
    n = r.u32()
    style = r.read(n - 4)
    labels = [r.text() for _ in range(r.u16())]
    points = [r.xy() for _ in range(r.u16())]
    return {
        "type": "wire",
        "start": start,
        "flags": flags,
        "style": style,
        "labels": labels,
        "points": points,
        "pointers": [],
    }


def _write_wire(o: dict[str, Any], ptr) -> bytes:
    return (
        bytes([o["flags"]])
        + struct.pack("<I", len(o["style"]) + 4)
        + o["style"]
        + struct.pack("<H", len(o["labels"]))
        + b"".join(_pack_text(t) for t in o["labels"])
        + struct.pack("<H", len(o["points"]))
        + b"".join(_xy(p) for p in o["points"])
    )


def _read_junction(r: _Reader) -> dict[str, Any]:
    start = r.offset
    r.u8()
    origin = r.xy()
    pointers = [r.u32() for _ in range(4)]
    return {"type": "junction", "start": start, "origin": origin, "pointers": pointers}


def _write_junction(o: dict[str, Any], ptr) -> bytes:
    return b"\x01" + _xy(o["origin"]) + _u32s(ptr(p) for p in o["pointers"])


def _read_terminal(r: _Reader) -> dict[str, Any]:
    start = r.offset
    r.u8()
    origin = r.xy()
    transform = r.read(4)
    device = r.pstr()
    attributes = r.read(6)
    label = r.text()
    pointers = [r.u32()]
    return {
        "type": "terminal",
        "start": start,
        "origin": origin,
        "transform": transform,
        "device": device,
        "attributes": attributes,
        "label": label,
        "pointers": pointers,
    }


def _write_terminal(o: dict[str, Any], ptr) -> bytes:
    return (
        b"\x10"
        + _xy(o["origin"])
        + o["transform"]
        + _pstr(o["device"])
        + o["attributes"]
        + _pack_text(o["label"])
        + _u32s(ptr(p) for p in o["pointers"])
    )


def _read_instrument(r: _Reader, wire_starts: set[int]) -> dict[str, Any]:
    start = r.offset
    kind = r.u8()
    origin = r.xy()
    transform = r.read(4)
    u16 = r.u16()
    id_s = r.pstr()
    device = r.pstr()
    labels = [r.text(), r.text()]
    props_n, props, props_inline = _read_props(r, labels[1]["text"])
    flags = r.u16()
    p1 = r.u32()
    p2 = r.u32()
    pointers = [p1, p2] if (p2 != 0 and p2 in wire_starts) else [p1]
    tail = b"" if len(pointers) == 2 else struct.pack("<I", p2)
    o: dict[str, Any] = {
        "type": "instrument",
        "start": start,
        "kind": kind,
        "origin": origin,
        "transform": transform,
        "u16": u16,
        "id": id_s,
        "device": device,
        "labels": labels,
        "props_n": props_n,
        "props": props,
        "props_inline": props_inline,
        "flags": flags,
        "pointers": pointers,
        "tail": tail,
    }
    if id_s.startswith("M"):
        o["tail_c"] = r.u8()
        o["blob_n"] = r.u32()
        o["blob"] = r.read(o["blob_n"] - 4) if o["blob_n"] >= 4 else b""
    return o


def _write_instrument(o: dict[str, Any], ptr) -> bytes:
    out = (
        bytes([o["kind"]])
        + _xy(o["origin"])
        + o["transform"]
        + struct.pack("<H", o["u16"])
        + _pstr(o["id"])
        + _pstr(o["device"])
        + b"".join(_pack_text(t) for t in o["labels"])
        + struct.pack("<I", o["props_n"])
        + (b"" if o["props_inline"] else o["props"])
        + struct.pack("<H", o["flags"])
        + _u32s(ptr(p) for p in o["pointers"])
        + o["tail"]
    )
    if o["id"].startswith("M"):
        out += bytes([o["tail_c"]]) + struct.pack("<I", o["blob_n"]) + o["blob"]
    return out


def _read_graphic(r: _Reader) -> dict[str, Any]:
    start = r.offset
    kind = r.u8()
    origin = r.xy()
    transform = r.read(4)
    n = r.u32()
    body = r.read(n - 4)
    return {
        "type": "graphic",
        "start": start,
        "kind": kind,
        "origin": origin,
        "transform": transform,
        "body": body,
        "pointers": [],
    }


def _write_graphic(o: dict[str, Any], ptr) -> bytes:
    return (
        bytes([o["kind"]])
        + _xy(o["origin"])
        + o["transform"]
        + struct.pack("<I", len(o["body"]) + 4)
        + o["body"]
    )


def _read_script(r: _Reader) -> dict[str, Any]:
    start = r.offset
    kind = r.u8()
    origin = r.xy()
    transform = r.read(4)
    label = r.text()
    text_n, text, text_inline = _read_props(r, label["text"])
    return {
        "type": "script",
        "start": start,
        "kind": kind,
        "origin": origin,
        "transform": transform,
        "label": label,
        "text_n": text_n,
        "text": text,
        "text_inline": text_inline,
        "pointers": [],
    }


def _write_script(o: dict[str, Any], ptr) -> bytes:
    return (
        bytes([o["kind"]])
        + _xy(o["origin"])
        + o["transform"]
        + _pack_text(o["label"])
        + struct.pack("<I", o["text_n"])
        + (b"" if o["text_inline"] else o["text"])
    )


def _read_subcircuit(r: _Reader) -> dict[str, Any]:
    start = r.offset
    kind = r.u8()
    box = r.read(16)
    u16 = r.u16()
    labels = [r.text(), r.text(), r.text()]
    props_n, props, props_inline = _read_props(r, labels[2]["text"])
    return {
        "type": "subcircuit",
        "start": start,
        "kind": kind,
        "box": box,
        "u16": u16,
        "labels": labels,
        "props_n": props_n,
        "props": props,
        "props_inline": props_inline,
        "pointers": [],
    }


def _write_subcircuit(o: dict[str, Any], ptr) -> bytes:
    return (
        bytes([o["kind"]])
        + o["box"]
        + struct.pack("<H", o["u16"])
        + b"".join(_pack_text(t) for t in o["labels"])
        + struct.pack("<I", o["props_n"])
        + (b"" if o["props_inline"] else o["props"])
    )


def _read_active_region(r: _Reader) -> dict[str, Any]:
    start = r.offset
    kind = r.u8()
    box = r.read(16)
    label = r.text()
    return {
        "type": "active_region",
        "start": start,
        "kind": kind,
        "box": box,
        "label": label,
        "pointers": [],
    }


def _write_active_region(o: dict[str, Any], ptr) -> bytes:
    return bytes([o["kind"]]) + o["box"] + _pack_text(o["label"])


def _read_region_marker(r: _Reader) -> dict[str, Any]:
    start = r.offset
    raw = r.read(21)
    return {"type": "region_marker", "start": start, "raw": raw, "pointers": []}


def _write_region_marker(o: dict[str, Any], ptr) -> bytes:
    return o["raw"]


_WRITERS = {
    "component": _write_component,
    "wire": _write_wire,
    "junction": _write_junction,
    "terminal": _write_terminal,
    "instrument": _write_instrument,
    "graphic": _write_graphic,
    "script": _write_script,
    "subcircuit": _write_subcircuit,
    "active_region": _write_active_region,
    "region_marker": _write_region_marker,
}


# ---------------------------------------------------------------------------
# Circuit Section & Sheet Directory
# ---------------------------------------------------------------------------
@dataclass
class CircuitSection:
    header: bytes
    objects: list[dict[str, Any]] | None = None
    raw_body: bytes = b""
    post_ff: bytes = b""
    original_offset: int = 0

    @property
    def width(self) -> int:
        return struct.unpack_from("<i", self.header, len(CIRCUIT_MAGIC) + 7)[0]

    @property
    def height(self) -> int:
        return struct.unpack_from("<i", self.header, len(CIRCUIT_MAGIC) + 11)[0]

    def build(self, base_offset: int) -> bytes:
        if self.objects is None:
            return self.header + self.raw_body
        begin = base_offset + len(self.header)
        offsets: dict[int, int] = {}
        cursor = begin
        ident = lambda p: p
        for o in self.objects:
            if o["type"] == "wire":
                offsets[o["start"]] = cursor
            cursor += len(_WRITERS[o["type"]](o, ident))

        def ptr(p: int) -> int:
            if p == 0:
                return 0
            if p not in offsets:
                raise PdsprjError(f"dangling wire pointer {p:#x}")
            return offsets[p]

        body = b"".join(_WRITERS[o["type"]](o, ptr) for o in self.objects)
        return self.header + body + b"\xff" + self.post_ff


@dataclass
class SheetDirEntry:
    uid: int
    name: str
    flags: int
    section_index: int


@dataclass
class DsnFile:
    raw: bytes
    library: EmbeddedLibrary | None
    pre_sections_raw: bytes
    sections: list[CircuitSection]
    directory: list[SheetDirEntry]
    trailer: bytes

    @classmethod
    def parse(cls, data: bytes) -> "DsnFile":
        if not data.startswith(DSN_MAGIC):
            raise PdsprjError("not a Proteus ISIS schematic file")
        starts: list[int] = []
        pos = 0
        while True:
            i = data.find(CIRCUIT_MAGIC, pos)
            if i < 0:
                break
            starts.append(i)
            pos = i + 1
        if not starts:
            raise PdsprjError("no ISIS CIRCUIT FILE sections found")

        dir_ptr = struct.unpack_from("<I", data, starts[0] - 4)[0]
        if not (starts[0] < dir_ptr < len(data)):
            raise PdsprjError(f"invalid sheet directory pointer {dir_ptr:#x}")

        library = _parse_embedded_library(data, starts[0])
        pre_raw = data[:starts[0] - 4]

        r_dir = _Reader(data, dir_ptr)
        count = r_dir.u16()
        offset_to_idx = {s: idx for idx, s in enumerate(starts)}
        directory: list[SheetDirEntry] = []
        for _ in range(count):
            uid = r_dir.u32()
            name = r_dir.pstr()
            flags = r_dir.u16()
            soff = r_dir.u32()
            sidx = offset_to_idx.get(soff, -1)
            directory.append(SheetDirEntry(uid=uid, name=name, flags=flags, section_index=sidx))
        trailer = data[r_dir.offset:]

        sections: list[CircuitSection] = []
        for idx, s in enumerate(starts):
            end = starts[idx + 1] if idx + 1 < len(starts) else dir_ptr
            obj_at = data.find(OBJECT_DATA, s, end)
            if obj_at < 0:
                sections.append(CircuitSection(header=b"", objects=None, raw_body=data[s:end], original_offset=s))
                continue
            hdr_end = obj_at + len(OBJECT_DATA)
            header = data[s:hdr_end]
            try:
                objs, stop = _parse_section_objects(data, hdr_end, end)
                if stop >= end or data[stop] != 0xFF:
                    raise PdsprjError(f"missing 0xFF terminator at {stop:#x}")
                post_ff = data[stop + 1:end]
                sections.append(CircuitSection(
                    header=header, objects=objs, post_ff=post_ff, original_offset=s
                ))
            except PdsprjError:
                sections.append(CircuitSection(
                    header=header, objects=None, raw_body=data[hdr_end:end], original_offset=s
                ))

        return cls(
            raw=data,
            library=library,
            pre_sections_raw=pre_raw,
            sections=sections,
            directory=directory,
            trailer=trailer,
        )

    def build(self) -> bytes:
        pre = self.library.build() if self.library is not None else self.pre_sections_raw
        first_sec_off = len(pre) + 4
        cursor = first_sec_off
        sec_blobs: list[bytes] = []
        sec_offsets: list[int] = []
        for sec in self.sections:
            sec_offsets.append(cursor)
            if sec.objects is None and cursor != sec.original_offset:
                if b"WIRE\x00" in sec.raw_body:
                    raise PdsprjError(
                        f"cannot shift undecoded section at {sec.original_offset:#x} (contains wires)"
                    )
            blob = sec.build(cursor)
            sec_blobs.append(blob)
            cursor += len(blob)

        dir_ptr = cursor
        dir_parts = [struct.pack("<H", len(self.directory))]
        for entry in self.directory:
            soff = sec_offsets[entry.section_index]
            dir_parts.append(
                struct.pack("<I", entry.uid)
                + _pstr(entry.name)
                + struct.pack("<HI", entry.flags, soff)
            )
        return pre + struct.pack("<I", dir_ptr) + b"".join(sec_blobs) + b"".join(dir_parts) + self.trailer


def _parse_section_objects(data: bytes, begin: int, end: int) -> tuple[list[dict[str, Any]], int]:
    wire_starts = _find_all_wire_starts(data, begin, end)
    r = _Reader(data, begin)
    objs: list[dict[str, Any]] = []
    while r.offset < end and data[r.offset] != 0xFF:
        at = r.offset
        if _is_wire(data, at):
            objs.append(_read_wire(r))
            continue
        if _is_instrument(data, at):
            objs.append(_read_instrument(r, wire_starts))
            continue
        k = data[at]
        if k in (0x00, 0x08) and at + 1 < end and data[at + 1] == 0xFF:
            objs.append(_read_component(r, end, wire_starts))
            continue
        if k == 0x01:
            objs.append(_read_junction(r))
            continue
        if k == 0x10:
            objs.append(_read_terminal(r))
            continue
        if k in (0x20, 0x21):
            objs.append(_read_graphic(r))
            continue
        if k == 0x02:
            objs.append(_read_script(r))
            continue
        if k == 0x05:
            objs.append(_read_subcircuit(r))
            continue
        if k == 0x22:
            objs.append(_read_active_region(r))
            continue
        if k == 0x23:
            objs.append(_read_region_marker(r))
            continue
        raise PdsprjError(f"unknown object kind {k:#04x} at {at:#x}")
    return objs, r.offset


# ---------------------------------------------------------------------------
# ROOT.CDB Parser & Targeted Editor
# ---------------------------------------------------------------------------
@dataclass
class CdbNode:
    node_id: int
    parent_id: int
    name: str
    node_flag: int
    f1: int
    f2: int


@dataclass
class CdbSheet:
    cdb_sheet_id: int
    dsn_uid: int
    parent_node_id: int
    title: str
    page_order: int
    flags: int


def _cdb_tables(cdb):
    """Decode the two component tables in Proteus 8 CDB version 7."""
    if cdb.version != 7:
        raise PdsprjError("unsupported CDB version")
    b = cdb.tail
    try:
        r = _Reader(b)
        ins = []
        n = r.u32()
        if n > len(b) // 20:
            raise PdsprjError("invalid CDB instance count")
        for _ in range(n):
            st = r.offset
            a = [r.u32() for _ in range(4)]
            ref = r.pstr()
            pc = r.u32()
            if pc > 4096:
                raise PdsprjError("invalid CDB pin count")
            pins = [(r.pstr(), r.pstr()) for _ in range(pc)]
            ex = [r.u32() for _ in range(3)]
            ins.append(dict(start=st, end=r.offset, a=a, ref=ref, pins=pins, extra=ex))
        ie = r.offset
        if r.read(14) != bytes.fromhex("0100000001000000000001000000"):
            raise PdsprjError("unsupported CDB parts header")
        countpos = r.offset
        parts = []
        n = r.u32()
        if n > len(b) // 20:
            raise PdsprjError("invalid CDB part count")
        for _ in range(n):
            st = r.offset
            h = r.read(20)
            ref, val, dev, pkg = [r.pstr() for _ in range(4)]
            ln = r.u32() - 5  # includes the length itself and trailing flag byte
            if ln < 0:
                raise PdsprjError("invalid CDB property length")
            props = r.read(ln)
            flag = r.u8()
            if flag:
                raise PdsprjError("unsupported CDB part data")
            parts.append(dict(start=st, end=r.offset, h=h, ref=ref, val=val,
                              dev=dev, pkg=pkg, props=props))
        return dict(ins=ins, ins_end=ie, countpos=countpos, parts=parts, parts_end=r.offset)
    except (PdsprjError, struct.error, IndexError) as e:
        raise PdsprjError(f"cannot decode CDB component tables: {e}") from e


def _encode_cdb_part(h, ref, val, dev, pkg, props):
    return (h + _pstr(ref) + _pstr(val) + _pstr(dev) + _pstr(pkg)
            + struct.pack("<I", len(props) + 5) + props + b"\x00")


@dataclass
class CdbFile:
    raw: bytes
    version: int
    nodes: list[CdbNode]
    unknown_one: int
    sheets: list[CdbSheet]
    tail: bytes

    @classmethod
    def parse(cls, data: bytes) -> "CdbFile":
        r = _Reader(data, 0)
        version = r.u32()
        n_nodes = r.u32()
        nodes: list[CdbNode] = []
        for _ in range(n_nodes):
            nid = r.u32()
            pid = r.u32()
            name = r.pstr()
            node_flag = r.u8()
            f1 = r.u32()
            f2 = r.u32()
            nodes.append(CdbNode(nid, pid, name, node_flag, f1, f2))
        unknown_one = r.u32()
        n_sheets = r.u32()
        sheets: list[CdbSheet] = []
        for _ in range(n_sheets):
            sid = r.u32()
            uid = r.u32()
            pnode = r.u32()
            title = r.pstr()
            order = r.u32()
            flags = r.u32()
            sheets.append(CdbSheet(sid, uid, pnode, title, order, flags))
        tail = data[r.offset:]
        return cls(
            raw=data,
            version=version,
            nodes=nodes,
            unknown_one=unknown_one,
            sheets=sheets,
            tail=tail,
        )

    def build(self) -> bytes:
        parts = [struct.pack("<II", self.version, len(self.nodes))]
        for n in self.nodes:
            parts.append(
                struct.pack("<II", n.node_id, n.parent_id)
                + _pstr(n.name)
                + bytes([n.node_flag])
                + struct.pack("<II", n.f1, n.f2)
            )
        parts.append(struct.pack("<II", self.unknown_one, len(self.sheets)))
        for s in self.sheets:
            parts.append(
                struct.pack("<III", s.cdb_sheet_id, s.dsn_uid, s.parent_node_id)
                + _pstr(s.title)
                + struct.pack("<II", s.page_order, s.flags)
            )
        parts.append(self.tail)
        return b"".join(parts)

    def get_pins(self, object_index: int, ref: str, pin_count: int) -> list[dict[str, str]] | None:
        key = struct.pack("<I", object_index) + _pstr(ref)
        pos = -1
        buf = self.tail
        while True:
            pos = buf.find(key, pos + 1)
            if pos < 0:
                return None
            o = pos + len(key)
            if o + 4 > len(buf):
                return None
            n = struct.unpack_from("<I", buf, o)[0]
            if n != pin_count:
                continue
            o += 4
            pins = []
            ok = True
            for _ in range(n):
                if o >= len(buf):
                    ok = False
                    break
                nl = buf[o]
                o += 1
                if o + nl > len(buf):
                    ok = False
                    break
                pname = buf[o:o + nl].decode("latin-1")
                o += nl
                if o >= len(buf):
                    ok = False
                    break
                ml = buf[o]
                o += 1
                if o + ml > len(buf):
                    ok = False
                    break
                pnum = buf[o:o + ml].decode("latin-1")
                o += ml
                pins.append({"name": pname, "number": pnum})
            if ok:
                return pins

    def rename_pin_list(self, object_index: int, old_ref: str, new_ref: str, pin_count: int) -> bool:
        key = struct.pack("<I", object_index) + _pstr(old_ref)
        pos = -1
        buf = self.tail
        while True:
            pos = buf.find(key, pos + 1)
            if pos < 0:
                return False
            o = pos + len(key)
            if o + 4 <= len(buf) and struct.unpack_from("<I", buf, o)[0] == pin_count:
                self.tail = buf[:pos + 4] + _pstr(new_ref) + buf[pos + len(key):]
                return True

    def register_cloned_component(self, comp, donor, template, cdb_sheet_id):
        t = _cdb_tables(self)
        b = self.tail
        old_ref = template["labels"][0]["text"]
        pins = None
        donor_part = None
        if donor.cdb is not None:
            try:
                dt = _cdb_tables(donor.cdb)
                matches = [x for x in dt["ins"] if x["a"][3] == template["identity"] and x["ref"] == old_ref]
                if matches:
                    pins = matches[0]["pins"]
                    pid = matches[0]["extra"][1]
                    donor_part = next((x for x in dt["parts"] if struct.unpack_from("<I", x["h"])[0] == pid), None)
            except PdsprjError:
                pass
        if pins is None:
            libpins = donor.dsn.library.device_pins(comp["device"]) if donor.dsn.library else []
            pins = [(x["name"], x["number"]) for x in libpins]
        if len(pins) != len(comp["pointers"]):
            raise PdsprjError(f"cannot determine CDB pins for {comp['device']}")

        ref = comp["labels"][0]["text"]
        if ref and any(x["ref"].upper() == ref.upper() and x["a"][1] == cdb_sheet_id for x in t["ins"]):
            raise PdsprjError(f"reference {ref!r} already exists on target sheet")
        ins_id = max((x["a"][0] for x in t["ins"]), default=0) + 1
        part_id = max((struct.unpack_from("<I", x["h"])[0] for x in t["parts"]), default=0) + 1
        instance = (struct.pack("<IIII", ins_id, cdb_sheet_id, 0, comp["identity"])
                    + _pstr(ref) + struct.pack("<I", len(pins))
                    + b"".join(_pstr(a) + _pstr(c) for a, c in pins)
                    + struct.pack("<III", 0, part_id, 0xFFFFFFFF))
        pkg = donor_part["pkg"] if donor_part else ""
        flags = struct.unpack_from("<I", donor_part["h"], 16)[0] if donor_part else 0
        h = struct.pack("<IIIII", part_id, 1, 0, 0, flags)
        props = comp["props"]
        if donor_part and donor_part["props"]:
            # Keep donor package properties, while applying changes to the instance.
            changes = parse_properties(comp["props"].decode("latin-1"))
            original = parse_properties(template["props"].decode("latin-1"))
            diff = {k: v for k, v in changes.items() if original.get(k) != v}
            props = format_properties(donor_part["props"].decode("latin-1"), diff).encode("latin-1") if diff else donor_part["props"]
        part = _encode_cdb_part(h, ref, comp["labels"][1]["text"], comp["device"], pkg, props)
        self.tail = (
            struct.pack("<I", len(t["ins"]) + 1)
            + b[4:t["ins_end"]] + instance
            + b[t["ins_end"]:t["countpos"]]
            + struct.pack("<I", len(t["parts"]) + 1)
            + b[t["countpos"] + 4:t["parts_end"]] + part
            + b[t["parts_end"]:]
        )

    def remove_component_records(self, comp, cdb_sheet_ids):
        try:
            t = _cdb_tables(self)
        except PdsprjError:
            return
        b = self.tail
        removed = [x for x in t["ins"]
                   if x["a"][3] == comp["identity"]
                   and x["ref"] == comp["labels"][0]["text"]
                   and x["a"][1] in cdb_sheet_ids]
        if not removed:
            return
        kept = [x for x in t["ins"] if x not in removed]
        used = {x["extra"][1] for x in kept}
        dead = {x["extra"][1] for x in removed} - used
        parts = [x for x in t["parts"] if struct.unpack_from("<I", x["h"])[0] not in dead]
        self.tail = (
            struct.pack("<I", len(kept)) + b"".join(b[x["start"]:x["end"]] for x in kept)
            + b[t["ins_end"]:t["countpos"]]
            + struct.pack("<I", len(parts)) + b"".join(b[x["start"]:x["end"]] for x in parts)
            + b[t["parts_end"]:]
        )

    def update_part_record(
        self,
        old_ref: str,
        old_value: str,
        device: str,
        new_ref: str | None = None,
        new_value: str | None = None,
        new_props: str | None = None,
        property_changes: dict[str, str | None] | None = None,
    ) -> bool:
        try:
            t = _cdb_tables(self)
        except PdsprjError:
            t = None
        if t is not None:
            for x in t["parts"]:
                if (x["ref"], x["val"], x["dev"]) == (old_ref, old_value, device):
                    props = x["props"]
                    if property_changes:
                        props = format_properties(props.decode("latin-1"), property_changes).encode("latin-1")
                    elif new_props is not None:
                        props = new_props.encode("latin-1")
                    repl = _encode_cdb_part(
                        x["h"],
                        old_ref if new_ref is None else new_ref,
                        old_value if new_value is None else new_value,
                        device, x["pkg"], props)
                    self.tail = self.tail[:x["start"]] + repl + self.tail[x["end"]:]
                    return True
            return False
        key = _pstr(old_ref) + _pstr(old_value) + _pstr(device)
        buf = self.tail
        pos = -1
        while True:
            pos = buf.find(key, pos + 1)
            if pos < 0:
                return False
            o = pos + len(key)
            if o >= len(buf):
                continue
            pkg_len = buf[o]
            o += 1
            if o + pkg_len + 4 > len(buf):
                continue
            pkg = buf[o:o + pkg_len].decode("latin-1")
            o += pkg_len
            plen = struct.unpack_from("<I", buf, o)[0]
            if plen > (1 << 20) or o + 4 + plen > len(buf):
                continue
            old_props = buf[o + 4:o + 4 + plen].decode("latin-1")
            end = o + 4 + plen
            enc_props = (old_props if new_props is None else new_props).encode("latin-1")
            repl = (
                _pstr(old_ref if new_ref is None else new_ref)
                + _pstr(old_value if new_value is None else new_value)
                + _pstr(device)
                + _pstr(pkg)
                + struct.pack("<I", len(enc_props))
                + enc_props
            )
            self.tail = buf[:pos] + repl + buf[end:]
            return True


# ---------------------------------------------------------------------------
# Coordinate & Geometry Helpers
# ---------------------------------------------------------------------------
def _decode_transform(tr: bytes) -> tuple[int, int]:
    rot, mir = struct.unpack("<hH", tr)
    return rot, mir


def _encode_transform(rot_tenths: int, mirror: int = 0) -> bytes:
    return struct.pack("<hH", int(rot_tenths), int(mirror))


def _transform_point(dx: int, dy: int, rot_tenths: int, mirror: int) -> tuple[int, int]:
    if mirror & 1:
        dx = -dx
    if mirror & 2:
        dy = -dy
    rad = math.radians(rot_tenths / 10.0)
    ca, sa = round(math.cos(rad)), round(math.sin(rad))
    return int(dx * ca - dy * sa), int(dx * sa + dy * ca)


def _terminal_conn_point(term: dict[str, Any]) -> tuple[int, int]:
    ox, oy = term["origin"]
    rot, mir = _decode_transform(term["transform"])
    dev = term["device"].upper()
    if dev == "$TERGROUND":
        lx, ly = 0, GRID
    elif dev == "$TERPOWER":
        lx, ly = 0, -GRID
    elif dev in ("$TERINPUT", "$TEROUTPUT", "$TERBIDIR", "$TERDEFAULT", "$TERBUS"):
        lx, ly = GRID, 0
    else:
        lx, ly = 0, 0
    dx, dy = _transform_point(lx, ly, rot, mir)
    return ox + dx, oy + dy


# ---------------------------------------------------------------------------
# High-Level Project API
# ---------------------------------------------------------------------------
class PdsprjProject:
    def __init__(
        self,
        entries: dict[str, bytes],
        entry_order: list[str],
        dsn: DsnFile,
        cdb: CdbFile | None,
        source_path: Path | None = None,
    ):
        self.entries = entries
        self.entry_order = entry_order
        self.dsn = dsn
        self.cdb = cdb
        self.source_path = source_path

    @classmethod
    def open(cls, path: str | Path) -> "PdsprjProject":
        p = Path(path)
        return cls.from_bytes(p.read_bytes(), source_path=p)

    @classmethod
    def from_bytes(cls, data: bytes, source_path: Path | None = None) -> "PdsprjProject":
        with zipfile.ZipFile(io.BytesIO(data), "r") as z:
            order = z.namelist()
            entries = {name: z.read(name) for name in order}
        if "ROOT.DSN" not in entries:
            raise PdsprjError("archive does not contain ROOT.DSN")
        dsn = DsnFile.parse(entries["ROOT.DSN"])
        cdb = CdbFile.parse(entries["ROOT.CDB"]) if "ROOT.CDB" in entries else None
        return cls(entries=entries, entry_order=order, dsn=dsn, cdb=cdb, source_path=source_path)

    def to_bytes(self) -> bytes:
        out_entries = dict(self.entries)
        out_entries["ROOT.DSN"] = self.dsn.build()
        if self.cdb is not None:
            out_entries["ROOT.CDB"] = self.cdb.build()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name in self.entry_order:
                if name in out_entries:
                    z.writestr(name, out_entries[name])
            for name, content in out_entries.items():
                if name not in self.entry_order:
                    z.writestr(name, content)
        return buf.getvalue()

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(self.to_bytes())
        return p

    # ---- Metadata & Sheet Resolution ----
    def metadata(self) -> dict[str, Any]:
        info: dict[str, Any] = {}
        if "PROJECT.XML" in self.entries:
            try:
                root = ET.fromstring(self.entries["PROJECT.XML"].decode("latin-1", "replace"))
                ts = root.find(".//TIMESTAMP")
                if ts is not None:
                    info.update(ts.attrib)
                t = root.find(".//TITLE")
                if t is not None and t.text:
                    info["title"] = t.text
            except ET.ParseError:
                pass
        return info

    def _cdb_sheet_by_uid(self, uid: int) -> CdbSheet | None:
        if self.cdb is None:
            return None
        for s in self.cdb.sheets:
            if s.dsn_uid == uid:
                return s
        return None

    def sheets(self) -> list[dict[str, Any]]:
        res = []
        for idx, d in enumerate(self.dsn.directory):
            sec = self.dsn.sections[d.section_index] if 0 <= d.section_index < len(self.dsn.sections) else None
            cs = self._cdb_sheet_by_uid(d.uid)
            res.append({
                "index": idx,
                "section_index": d.section_index,
                "dsn_name": d.name,
                "uid": d.uid,
                "title": cs.title if cs else "",
                "page_order": cs.page_order if cs else None,
                "parent_node_id": cs.parent_node_id if cs else None,
                "width": sec.width if sec and sec.header else None,
                "height": sec.height if sec and sec.header else None,
                "object_count": len(sec.objects) if sec and sec.objects is not None else None,
                "decoded": (sec is not None and sec.objects is not None),
            })
        return res

    def _resolve_section(self, sheet: int | str = 0) -> tuple[SheetDirEntry, CircuitSection]:
        if isinstance(sheet, int):
            if not (0 <= sheet < len(self.dsn.directory)):
                raise PdsprjError(f"sheet index {sheet} out of range")
            de = self.dsn.directory[sheet]
            return de, self.dsn.sections[de.section_index]
        target = sheet.strip().lower()
        for de in self.dsn.directory:
            if de.name.lower() == target:
                return de, self.dsn.sections[de.section_index]
            cs = self._cdb_sheet_by_uid(de.uid)
            if cs and cs.title.strip().lower() == target:
                return de, self.dsn.sections[de.section_index]
        raise PdsprjError(f"sheet {sheet!r} not found")

    def _require_objects(self, sec: CircuitSection) -> list[dict[str, Any]]:
        if sec.objects is None:
            raise PdsprjError("target sheet contains undecoded records and cannot be edited")
        return sec.objects

    def _new_wire_key(self, objs: list[dict[str, Any]]) -> int:
        used = {o["start"] for o in objs if o["type"] == "wire"}
        for o in objs:
            for p in o.get("pointers", ()):
                if p:
                    used.add(p)
        k = 0x70000001
        while k in used:
            k += 1
        return k

    def _wire_style(self, objs, is_bus: bool) -> bytes:
        wanted = b"BUS WIRE\x00" if is_bus else b"WIRE\x00"
        for obj in objs:
            if obj.get("type") == "wire" and obj.get("style", b"").endswith(wanted):
                if bool(obj.get("flags") & 1) == bool(is_bus):
                    return obj["style"]
        for sec in self.dsn.sections:
            for obj in sec.objects or []:
                if obj.get("type") == "wire" and obj.get("style", b"").endswith(wanted):
                    if bool(obj.get("flags") & 1) == bool(is_bus):
                        return obj["style"]
        return DEFAULT_BUS_STYLE if is_bus else DEFAULT_WIRE_STYLE

    def _wire_label_template(self, objs):
        for obj in objs:
            if obj.get("type") == "wire":
                for label in obj.get("labels") or []:
                    if b"WIRE LABEL" in (label.get("style") or b""):
                        return label
        for sec in self.dsn.sections:
            for obj in sec.objects or []:
                if obj.get("type") != "wire":
                    continue
                for label in obj.get("labels") or []:
                    if b"WIRE LABEL" in (label.get("style") or b""):
                        return label
        return None

    def _terminal_template(self, device: str, donor=None):
        pools = [self]
        if donor is not None:
            pools.append(donor if isinstance(donor, PdsprjProject) else PdsprjProject.open(donor))
        for project in pools:
            for sec in project.dsn.sections:
                for obj in sec.objects or []:
                    if obj.get("type") == "terminal" and obj.get("device") == device:
                        return obj
        return None

    def _new_identity(self) -> int:
        used = set()
        for sec in self.dsn.sections:
            if sec.objects:
                for o in sec.objects:
                    if o["type"] == "component":
                        used.add(o["identity"])
        return (max(used) + 1) if used else 1

    # ---- High-Level Readers ----
    def components(self, sheet: int | str = 0) -> list[dict[str, Any]]:
        de, sec = self._resolve_section(sheet)
        if sec.objects is None:
            return []
        out = []
        for o in sec.objects:
            if o["type"] != "component":
                continue
            ref = o["labels"][0]["text"]
            val = o["labels"][1]["text"]
            rot, mir = _decode_transform(o["transform"])
            props_text = o["props"].decode("latin-1", "replace")
            cdb_pins = (
                self.cdb.get_pins(o["identity"], ref, len(o["pointers"]))
                if self.cdb is not None
                else None
            )
            lib_pins = self.dsn.library.device_pins(o["device"]) if self.dsn.library else []
            pins_out = []
            for i, wptr in enumerate(o["pointers"]):
                pinfo: dict[str, Any] = {"index": i, "wire": wptr}
                if cdb_pins and i < len(cdb_pins):
                    pinfo["name"] = cdb_pins[i]["name"]
                    pinfo["number"] = cdb_pins[i]["number"]
                elif i < len(lib_pins):
                    pinfo["name"] = lib_pins[i]["name"]
                    pinfo["number"] = lib_pins[i]["number"]
                if i < len(lib_pins):
                    dx, dy = _transform_point(lib_pins[i]["conn_x"], lib_pins[i]["conn_y"], rot, mir)
                    pinfo["x"] = o["origin"][0] + dx
                    pinfo["y"] = o["origin"][1] + dy
                pins_out.append(pinfo)
            out.append({
                "ref": ref or f"{o['device']}#{o['identity']:04X}",
                "raw_ref": ref,
                "value": val,
                "device": o["device"],
                "x": o["origin"][0],
                "y": o["origin"][1],
                "rotation": rot / 10.0,
                "rotation_tenths": rot,
                "mirror": mir,
                "identity": o["identity"],
                "pin_count": len(o["pointers"]),
                "pins": pins_out,
                "properties": parse_properties(props_text),
                "sheet": de.name,
            })
        return out

    def wires(self, sheet: int | str = 0) -> list[dict[str, Any]]:
        de, sec = self._resolve_section(sheet)
        if sec.objects is None:
            return []
        out = []
        for idx, o in enumerate(o for o in sec.objects if o["type"] == "wire"):
            out.append({
                "index": idx,
                "id": o["start"],
                "is_bus": bool(o["flags"] & 1) or (b"BUS WIRE\x00" in o["style"]),
                "labels": [l["text"] for l in o["labels"] if l["text"]],
                "points": [tuple(pt) for pt in o["points"]],
                "sheet": de.name,
            })
        return out

    def terminals(self, sheet: int | str = 0) -> list[dict[str, Any]]:
        de, sec = self._resolve_section(sheet)
        if sec.objects is None:
            return []
        out = []
        for o in sec.objects:
            if o["type"] != "terminal":
                continue
            rot, mir = _decode_transform(o["transform"])
            cx, cy = _terminal_conn_point(o)
            wire = o["pointers"][0]
            if not wire:
                wire = self._wire_at_point(sec, cx, cy)
            out.append({
                "device": o["device"],
                "label": o["label"]["text"],
                "x": o["origin"][0],
                "y": o["origin"][1],
                "conn_x": cx,
                "conn_y": cy,
                "rotation": rot / 10.0,
                "mirror": mir,
                "wire": wire,
                "sheet": de.name,
            })
        return out

    def _wire_at_point(self, sec, x, y) -> int:
        for obj in sec.objects or []:
            if obj.get("type") != "wire":
                continue
            points = obj.get("points") or []
            for start, end in zip(points, points[1:]):
                if start[0] == end[0] == int(x) and min(start[1], end[1]) <= int(y) <= max(start[1], end[1]):
                    return obj["start"]
                if start[1] == end[1] == int(y) and min(start[0], end[0]) <= int(x) <= max(start[0], end[0]):
                    return obj["start"]
        return 0

    def labels(self, sheet: int | str = 0) -> list[dict[str, Any]]:
        de, sec = self._resolve_section(sheet)
        if sec.objects is None:
            return []
        out = []
        for o in sec.objects:
            if o["type"] == "wire":
                for l in o["labels"]:
                    if l["text"]:
                        out.append({"kind": "wire", "text": l["text"], "x": l["xy"][0], "y": l["xy"][1], "wire": o["start"], "sheet": de.name})
            elif o["type"] == "terminal":
                if o["label"]["text"]:
                    out.append({"kind": "terminal", "text": o["label"]["text"], "x": o["label"]["xy"][0], "y": o["label"]["xy"][1], "wire": o["pointers"][0], "sheet": de.name})
        return out

    def notes(self, sheet: int | str = 0) -> list[dict[str, Any]]:
        de, sec = self._resolve_section(sheet)
        if sec.objects is None:
            return []
        out = []
        for o in sec.objects:
            if o["type"] == "script":
                out.append({
                    "kind": "script",
                    "text": o["text"].decode("latin-1", "replace"),
                    "x": o["origin"][0],
                    "y": o["origin"][1],
                    "sheet": de.name,
                })
        return out

    def nets(self, sheet: int | str = 0) -> dict[str, list[str]]:
        """Reconstruct netlist for a sheet from wire pointers, junctions, terminals, and wire labels."""
        _, sec = self._resolve_section(sheet)
        if sec.objects is None:
            return {}
        parent: dict[int, int] = {}

        def find(x: int) -> int:
            while parent.get(x, x) != x:
                parent[x] = parent.get(parent[x], parent[x])
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        wire_names: dict[int, set[str]] = {}
        wire_endpoints: dict[int, list[str]] = {}

        wires = [o for o in sec.objects if o["type"] == "wire"]
        for o in wires:
            wid = o["start"]
            parent.setdefault(wid, wid)
            for l in o["labels"]:
                if l["text"]:
                    wire_names.setdefault(wid, set()).add(l["text"])

        def on_segment(point, wire) -> bool:
            px, py = int(point[0]), int(point[1])
            for start, end in zip(wire["points"], wire["points"][1:]):
                if start[0] == end[0] == px and min(start[1], end[1]) <= py <= max(start[1], end[1]):
                    return True
                if start[1] == end[1] == py and min(start[0], end[0]) <= px <= max(start[0], end[0]):
                    return True
            return False

        for o in sec.objects:
            if o["type"] == "junction":
                ptrs = [p for p in o["pointers"] if p]
                for p in ptrs[1:]:
                    union(ptrs[0], p)
                for wire in wires:
                    if on_segment(o["origin"], wire):
                        parent.setdefault(wire["start"], wire["start"])
                        if ptrs:
                            union(ptrs[0], wire["start"])
                        else:
                            union(wire["start"], wire["start"])
        for index, wire in enumerate(wires):
            for other in wires[index + 1:]:
                ends = list(wire["points"][:1]) + list(wire["points"][-1:])
                other_ends = list(other["points"][:1]) + list(other["points"][-1:])
                if any(on_segment(point, other) for point in ends) or any(on_segment(point, wire) for point in other_ends):
                    union(wire["start"], other["start"])
        for o in sec.objects:
            if o["type"] == "terminal":
                p = o["pointers"][0]
                if not p:
                    conn = _terminal_conn_point(o)
                    p = next((wire["start"] for wire in wires if on_segment(conn, wire)), 0)
                if p:
                    parent.setdefault(p, p)
                    lbl = o["label"]["text"]
                    if not lbl:
                        if o["device"].upper() == "$TERGROUND":
                            lbl = "GND"
                        elif o["device"].upper() == "$TERPOWER":
                            lbl = "VCC"
                    if lbl:
                        wire_names.setdefault(p, set()).add(lbl)
                    wire_endpoints.setdefault(p, []).append(f"TERM:{o['device']}:{lbl}")
            elif o["type"] == "component":
                ref = o["labels"][0]["text"] or f"{o['device']}#{o['identity']:04X}"
                cdb_pins = (
                    self.cdb.get_pins(o["identity"], o["labels"][0]["text"], len(o["pointers"]))
                    if self.cdb is not None
                    else None
                )
                lib_pins = self.dsn.library.device_pins(o["device"]) if self.dsn.library else []
                rot, mir = _decode_transform(o["transform"])
                for idx, p in enumerate(o["pointers"]):
                    pname = cdb_pins[idx]["name"] if (cdb_pins and idx < len(cdb_pins)) else str(idx + 1)
                    # A pin with no wire pointer is still connected when it sits on
                    # a junction. A wire that merely crosses the pin is not a connection.
                    if not p and idx < len(lib_pins):
                        dx, dy = _transform_point(lib_pins[idx]["conn_x"], lib_pins[idx]["conn_y"], rot, mir)
                        point = (o["origin"][0] + dx, o["origin"][1] + dy)
                        junction = next(
                            (item for item in sec.objects if item["type"] == "junction" and item["origin"] == [point[0], point[1]]),
                            None,
                        )
                        if junction:
                            ptrs = [ptr for ptr in junction["pointers"] if ptr]
                            p = ptrs[0] if ptrs else next((wire["start"] for wire in wires if on_segment(point, wire)), 0)
                    if p:
                        parent.setdefault(p, p)
                        wire_endpoints.setdefault(p, []).append(f"{ref}.{pname}")

        groups: dict[int, dict[str, Any]] = {}
        for wid in list(parent.keys()):
            root = find(wid)
            g = groups.setdefault(root, {"names": set(), "endpoints": []})
            g["names"].update(wire_names.get(wid, ()))
            g["endpoints"].extend(wire_endpoints.get(wid, ()))

        named_nets: dict[str, list[str]] = {}
        anon_idx = 1
        for g in groups.values():
            if not g["endpoints"]:
                continue
            if g["names"]:
                name = sorted(g["names"])[0]
            else:
                name = f"NET_{anon_idx:03d}"
                anon_idx += 1
            named_nets.setdefault(name, []).extend(g["endpoints"])
        return {k: sorted(set(v)) for k, v in sorted(named_nets.items())}

    # ---- Write Operations ----

    # (a) Rename sheet or set its title
    def rename_sheet(self, sheet: int | str, title: str, dsn_name: str | None = None) -> dict[str, Any]:
        """Set a sheet's display title in ROOT.CDB (and optionally its DSN section name)."""
        de, _ = self._resolve_section(sheet)
        if self.cdb is None:
            raise PdsprjError("ROOT.CDB not present; cannot set sheet title")
        cs = self._cdb_sheet_by_uid(de.uid)
        if cs is None:
            raise PdsprjError(f"sheet uid {de.uid} not found in ROOT.CDB")
        old_title = cs.title
        cs.title = title
        if dsn_name is not None:
            de.name = dsn_name
        return {"uid": de.uid, "dsn_name": de.name, "old_title": old_title, "title": cs.title}

    # (b) Add a new root sheet
    def add_sheet(self, title: str = "", width: int | None = None, height: int | None = None) -> dict[str, Any]:
        """Insert a new root sheet before __DEFAULT__ in ROOT.DSN and register it in ROOT.CDB."""
        def_dir_idx = next((i for i, d in enumerate(self.dsn.directory) if d.name == "__DEFAULT__"), len(self.dsn.directory))
        root_sec = self.dsn.sections[0]
        w = width if width is not None else root_sec.width
        h = height if height is not None else root_sec.height

        existing_names = {d.name for d in self.dsn.directory}
        n = 1
        while f"CCT{n:03d}" in existing_names:
            n += 1
        new_name = f"CCT{n:03d}"
        new_uid = max((d.uid for d in self.dsn.directory), default=0) + 1

        header = (
            CIRCUIT_MAGIC
            + b"\x00\x01\x00\x01\x00\x01\x00"
            + struct.pack("<ii", int(w), int(h))
            + b"\x00\x00"
            + OBJECT_DATA
        )
        new_sec = CircuitSection(header=header, objects=[], post_ff=b"", original_offset=0)

        if def_dir_idx < len(self.dsn.directory):
            insert_sec_idx = self.dsn.directory[def_dir_idx].section_index
        else:
            insert_sec_idx = len(self.dsn.sections)

        self.dsn.sections.insert(insert_sec_idx, new_sec)
        for d in self.dsn.directory:
            if d.section_index >= insert_sec_idx:
                d.section_index += 1
        self.dsn.directory.insert(
            def_dir_idx,
            SheetDirEntry(uid=new_uid, name=new_name, flags=0x0002, section_index=insert_sec_idx),
        )

        if self.cdb is not None:
            new_cdb_sid = max((s.cdb_sheet_id for s in self.cdb.sheets), default=0) + 1
            root_orders = [s.page_order for s in self.cdb.sheets if s.parent_node_id == 1]
            new_order = (max(root_orders) + 10) if root_orders else 10
            ins_cdb = next((i for i, s in enumerate(self.cdb.sheets) if s.parent_node_id == 0), len(self.cdb.sheets))
            self.cdb.sheets.insert(
                ins_cdb,
                CdbSheet(
                    cdb_sheet_id=new_cdb_sid,
                    dsn_uid=new_uid,
                    parent_node_id=1,
                    title=title,
                    page_order=new_order,
                    flags=0,
                ),
            )

        return {"index": def_dir_idx, "dsn_name": new_name, "uid": new_uid, "title": title, "width": w, "height": h}

    # (c) Add a component by cloning from a donor project
    def add_component_from_donor(
        self,
        donor: "PdsprjProject | str | Path",
        device: str,
        ref: str,
        value: str,
        x: int,
        y: int,
        rotation: float = 0.0,
        mirror: int = 0,
        sheet: int | str = 0,
        properties: dict[str, str | None] | None = None,
    ) -> dict[str, Any]:
        """Clone a component of 'device' from 'donor' (including library entry if needed)."""
        donor_proj = donor if isinstance(donor, PdsprjProject) else PdsprjProject.open(donor)
        template: dict[str, Any] | None = None
        for sec in donor_proj.dsn.sections:
            if not sec.objects:
                continue
            for o in sec.objects:
                if o["type"] == "component" and o["device"].upper() == device.upper():
                    template = o
                    break
            if template is not None:
                break
        if template is None:
            raise PdsprjError(f"device {device!r} not found as a placed component in donor project")

        actual_device = template["device"]
        if self.dsn.library is not None and donor_proj.dsn.library is not None:
            if not self.dsn.library.has_device(actual_device):
                dev_ent = donor_proj.dsn.library.get_device(actual_device)
                if dev_ent is None:
                    raise PdsprjError(f"device {actual_device!r} missing from donor embedded library")
                self.dsn.library.add_device(dev_ent)
                for pin in donor_proj.dsn.library.device_pins(actual_device):
                    g = pin["glyph"]
                    if g and not self.dsn.library.has_symbol(g):
                        sym = donor_proj.dsn.library.get_symbol(g)
                        if sym is not None:
                            self.dsn.library.add_symbol(sym)

        de, sec = self._resolve_section(sheet)
        objs = self._require_objects(sec)

        comp = copy.deepcopy(template)
        old_ox, old_oy = comp["origin"]
        dx, dy = int(x) - old_ox, int(y) - old_oy
        comp["origin"] = [int(x), int(y)]
        comp["transform"] = _encode_transform(round(rotation * 10), mirror)
        comp["identity"] = self._new_identity()
        comp["pointers"] = [0] * len(comp["pointers"])

        for lbl in comp["labels"]:
            lbl["xy"] = [lbl["xy"][0] + dx, lbl["xy"][1] + dy]
        if template["transform"] != comp["transform"]:
            # Donor label offsets belong to its original orientation.
            comp["labels"][0]["xy"] = [int(x) - GRID, int(y) + 2 * GRID]
            comp["labels"][1]["xy"] = [int(x) - GRID, int(y) - GRID]
            comp["labels"][2]["xy"] = [int(x) - GRID, int(y) - 2 * GRID]
            comp["labels"][3]["xy"] = [int(x) - GRID, int(y) - 2 * GRID]
        comp["labels"][0]["text"] = ref
        comp["labels"][1]["text"] = value

        existing_comps = [o for o in objs if o["type"] == "component"]
        if existing_comps:
            target_hlen = len(existing_comps[0]["pin_header"])
            if len(comp["pin_header"]) != target_hlen:
                comp["pin_header"] = b"\x00" * target_hlen

        if properties:
            cur_text = comp["props"].decode("latin-1", "replace")
            new_text = format_properties(cur_text, properties)
            enc = new_text.encode("latin-1")
            comp["props"] = enc
            comp["props_n"] = len(enc)
            if comp["props_inline"]:
                if len(enc) <= 255:
                    comp["labels"][3]["text"] = new_text
                else:
                    comp["labels"][3]["text"] = ""
                    comp["props_inline"] = False

        if self.cdb is not None:
            candidates = [cs for cs in self.cdb.sheets if cs.dsn_uid == de.uid]
            if candidates:
                try:
                    _cdb_tables(self.cdb)
                    supported = True
                except PdsprjError:
                    supported = False
                if supported:
                    # Shared hierarchical sheets have one CDB entry per instance;
                    # register the component in the first matching sheet instance.
                    self.cdb.register_cloned_component(comp, donor_proj, template, candidates[0].cdb_sheet_id)

        objs.append(comp)
        return {
            "ref": ref,
            "value": value,
            "device": actual_device,
            "x": int(x),
            "y": int(y),
            "rotation": rotation,
            "identity": comp["identity"],
            "pin_count": len(comp["pointers"]),
            "sheet": de.name,
        }

    # (d) Edit component ref / value / properties
    def edit_component(
        self,
        ref: str,
        new_ref: str | None = None,
        new_value: str | None = None,
        properties: dict[str, str | None] | None = None,
        sheet: int | str | None = None,
    ) -> dict[str, Any]:
        """Edit a component's reference designator, value, and/or properties."""
        matches: list[tuple[SheetDirEntry, dict[str, Any]]] = []
        search_dirs = [self._resolve_section(sheet)[0]] if sheet is not None else self.dsn.directory
        for de in search_dirs:
            sec = self.dsn.sections[de.section_index]
            if sec.objects is None:
                continue
            for o in sec.objects:
                if o["type"] == "component":
                    cur = o["labels"][0]["text"] or f"{o['device']}#{o['identity']:04X}"
                    if cur.upper() == ref.upper():
                        matches.append((de, o))
        if not matches:
            raise PdsprjError(f"component {ref!r} not found")
        if len(matches) > 1:
            raise PdsprjError(f"component {ref!r} is ambiguous across sheets; pass sheet=")

        de, comp = matches[0]
        old_ref = comp["labels"][0]["text"]
        old_val = comp["labels"][1]["text"]
        old_props = comp["props"].decode("latin-1", "replace")

        if new_ref is not None:
            comp["labels"][0]["text"] = new_ref
        if new_value is not None:
            comp["labels"][1]["text"] = new_value
            if len(comp["labels"]) > 2 and b"COMPONENT VALUE\x00" in comp["labels"][2]["style"]:
                comp["labels"][2]["text"] = new_value
        new_props_text: str | None = None
        if properties:
            new_props_text = format_properties(old_props, properties)
            enc = new_props_text.encode("latin-1")
            comp["props"] = enc
            comp["props_n"] = len(enc)
            if comp["props_inline"]:
                if len(enc) <= 255:
                    comp["labels"][3]["text"] = new_props_text
                else:
                    comp["labels"][3]["text"] = ""
                    comp["props_inline"] = False

        if self.cdb is not None and old_ref:
            if new_ref is not None and new_ref != old_ref:
                self.cdb.rename_pin_list(comp["identity"], old_ref, new_ref, len(comp["pointers"]))
            self.cdb.update_part_record(
                old_ref=old_ref,
                old_value=old_val,
                device=comp["device"],
                new_ref=new_ref,
                new_value=new_value,
                new_props=new_props_text,
                property_changes=properties,
            )

        return {
            "sheet": de.name,
            "old_ref": old_ref,
            "ref": comp["labels"][0]["text"],
            "old_value": old_val,
            "value": comp["labels"][1]["text"],
            "device": comp["device"],
        }

    # (e) Delete a component
    def delete_component(self, ref: str, sheet: int | str | None = None) -> dict[str, Any]:
        """Delete a component and cleanly remove wires attached to it."""
        search_dirs = [self._resolve_section(sheet)[0]] if sheet is not None else self.dsn.directory
        found: tuple[SheetDirEntry, CircuitSection, int, dict[str, Any]] | None = None
        for de in search_dirs:
            sec = self.dsn.sections[de.section_index]
            if sec.objects is None:
                continue
            for idx, o in enumerate(sec.objects):
                if o["type"] == "component":
                    cur = o["labels"][0]["text"] or f"{o['device']}#{o['identity']:04X}"
                    if cur.upper() == ref.upper():
                        found = (de, sec, idx, o)
                        break
            if found:
                break
        if found is None:
            raise PdsprjError(f"component {ref!r} not found")

        de, sec, comp_idx, comp = found
        objs = self._require_objects(sec)
        dead_wires = {p for p in comp["pointers"] if p != 0}
        objs.pop(comp_idx)
        if self.cdb is not None:
            sheet_ids = {cs.cdb_sheet_id for cs in self.cdb.sheets if cs.dsn_uid == de.uid}
            self.cdb.remove_component_records(comp, sheet_ids)

        if dead_wires:
            for o in objs:
                if "pointers" in o:
                    o["pointers"] = [0 if p in dead_wires else p for p in o["pointers"]]
            objs[:] = [o for o in objs if not (o["type"] == "wire" and o["start"] in dead_wires)]
            objs[:] = [
                o for o in objs
                if not (o["type"] == "junction" and all(p == 0 for p in o["pointers"]))
            ]

        return {
            "deleted_ref": comp["labels"][0]["text"] or ref,
            "device": comp["device"],
            "removed_wires": len(dead_wires),
            "sheet": de.name,
        }

    def _resolve_pin_holder(
        self, sec: CircuitSection, spec: tuple[str, int | str]
    ) -> tuple[dict[str, Any], int, tuple[int, int]]:
        ref, pin_id = spec
        objs = self._require_objects(sec)
        comp = None
        for o in objs:
            if o["type"] == "component":
                cur = o["labels"][0]["text"] or f"{o['device']}#{o['identity']:04X}"
                if cur.upper() == ref.upper():
                    comp = o
                    break
        if comp is None:
            raise PdsprjError(f"component {ref!r} not found on sheet")

        lib_pins = self.dsn.library.device_pins(comp["device"]) if self.dsn.library else []
        cdb_pins = (
            self.cdb.get_pins(comp["identity"], comp["labels"][0]["text"], len(comp["pointers"]))
            if self.cdb is not None
            else None
        )
        slot: int | None = None
        # JSON integers are zero-based pin indexes. Strings match pin name or
        # pin number exactly, so "1" is pin number 1 rather than index 1.
        if isinstance(pin_id, int) and not isinstance(pin_id, bool):
            if 0 <= pin_id < len(comp["pointers"]):
                slot = pin_id
        else:
            pid_u = str(pin_id).upper()
            for i in range(len(comp["pointers"])):
                if cdb_pins and i < len(cdb_pins) and (cdb_pins[i]["name"].upper() == pid_u or cdb_pins[i]["number"].upper() == pid_u):
                    slot = i
                    break
                if i < len(lib_pins) and (lib_pins[i]["name"].upper() == pid_u or lib_pins[i]["number"].upper() == pid_u):
                    slot = i
                    break
        if slot is None:
            raise PdsprjError(f"pin {pin_id!r} not found on {ref}")

        rot, mir = _decode_transform(comp["transform"])
        if slot < len(lib_pins):
            dx, dy = _transform_point(lib_pins[slot]["conn_x"], lib_pins[slot]["conn_y"], rot, mir)
            pt = (comp["origin"][0] + dx, comp["origin"][1] + dy)
        else:
            pt = (comp["origin"][0], comp["origin"][1])
        return comp, slot, pt

    def _insert_wire_ordered(
        self,
        objs: list[dict[str, Any]],
        h1: dict[str, Any],
        slot1: int,
        h2: dict[str, Any],
        slot2: int,
        points: list[tuple[int, int]],
        label: str | None = None,
        is_bus: bool = False,
    ) -> dict[str, Any]:
        """Insert wire obeying both first-holder orientation rule and second-holder ordering rule."""
        i1 = objs.index(h1)
        i2 = objs.index(h2)
        if i1 > i2 or (i1 == i2 and slot1 > slot2):
            h1, h2 = h2, h1
            slot1, slot2 = slot2, slot1
            i1, i2 = i2, i1
            points = list(reversed(points))

        wkey = self._new_wire_key(objs)
        h1["pointers"][slot1] = wkey
        h2["pointers"][slot2] = wkey

        labels = []
        if label:
            mid = _wire_label_position(points, label)
            labels.append(make_text(
                label, mid[0], mid[1], "WIRE LABEL", visible=True,
                transform=_wire_label_transform(points),
            ))

        wire = {
            "type": "wire",
            "start": wkey,
            "flags": 1 if is_bus else 0,
            "style": self._wire_style(objs, is_bus),
            "labels": labels,
            "points": [[int(x), int(y)] for x, y in points],
            "pointers": [],
        }

        insert_at = i2 + 1
        while insert_at < len(objs) and objs[insert_at]["type"] == "wire":
            insert_at += 1
        objs.insert(insert_at, wire)
        return wire

    # (f) Add a wire between two pins or two points
    def add_wire(
        self,
        points: list[tuple[int, int]] | None = None,
        from_pin: tuple[str, int | str] | None = None,
        to_pin: tuple[str, int | str] | None = None,
        label: str | None = None,
        is_bus: bool = False,
        sheet: int | str = 0,
    ) -> dict[str, Any]:
        """Add a wire connecting two component pins or arbitrary polyline points."""
        de, sec = self._resolve_section(sheet)
        objs = self._require_objects(sec)

        if from_pin is not None and to_pin is not None:
            h1, s1, p1 = self._resolve_pin_holder(sec, from_pin)
            h2, s2, p2 = self._resolve_pin_holder(sec, to_pin)
            if h1["pointers"][s1] != 0 or h2["pointers"][s2] != 0:
                raise PdsprjError("one of the target pins is already wired")
            if points is None:
                pts = [p1, p2] if (p1[0] == p2[0] or p1[1] == p2[1]) else [p1, (p2[0], p1[1]), p2]
            else:
                pts = [(int(a), int(b)) for a, b in points]
            wire = self._insert_wire_ordered(objs, h1, s1, h2, s2, pts, label=label, is_bus=is_bus)
            return {"wire_id": wire["start"], "points": wire["points"], "label": label, "sheet": de.name}

        if not points or len(points) < 2:
            raise PdsprjError("add_wire requires either (from_pin, to_pin) or at least 2 points")

        pts = [(int(a), int(b)) for a, b in points]
        j1 = {"type": "junction", "start": 0, "origin": [pts[0][0], pts[0][1]], "pointers": [0, 0, 0, 0]}
        j2 = {"type": "junction", "start": 0, "origin": [pts[-1][0], pts[-1][1]], "pointers": [0, 0, 0, 0]}
        objs.append(j1)
        objs.append(j2)
        wire = self._insert_wire_ordered(objs, j1, 0, j2, 0, pts, label=label, is_bus=is_bus)
        return {"wire_id": wire["start"], "points": wire["points"], "label": label, "sheet": de.name}

    # (g) Add a terminal (ground, power, input, output, default, bus)
    def add_terminal(
        self,
        kind: str,
        x: int,
        y: int,
        label: str = "",
        rotation: float = 0.0,
        mirror: int = 0,
        donor: "PdsprjProject | str | Path | None" = None,
        connect_to_pin: tuple[str, int | str] | None = None,
        sheet: int | str = 0,
    ) -> dict[str, Any]:
        """Add a terminal ($TERGROUND, $TERPOWER, $TERINPUT, $TEROUTPUT, $TERDEFAULT, etc.)."""
        sym_name = TERMINAL_SYMBOLS.get(kind.lower(), kind.upper())
        if not sym_name.startswith("$TER"):
            raise PdsprjError(f"unknown terminal kind {kind!r}")

        if self.dsn.library is not None and not self.dsn.library.has_symbol(sym_name):
            if donor is None:
                raise PdsprjError(f"terminal symbol {sym_name} not in target library; provide donor=")
            donor_proj = donor if isinstance(donor, PdsprjProject) else PdsprjProject.open(donor)
            if donor_proj.dsn.library is None:
                raise PdsprjError("donor has no embedded library")
            sym = donor_proj.dsn.library.get_symbol(sym_name)
            if sym is None:
                raise PdsprjError(f"terminal symbol {sym_name} not found in donor library")
            self.dsn.library.add_symbol(sym)

        de, sec = self._resolve_section(sheet)
        objs = self._require_objects(sec)

        lx = int(x) + (0 if sym_name == "$TERGROUND" else GRID)
        ly = int(y) - 50_800
        template = self._terminal_template(sym_name, donor)
        label_record = make_text(label, lx, ly, "TERMINAL LABEL", visible=bool(label))
        if template is not None:
            label_record["style"] = template["label"]["style"]
            label_record["transform"] = template["label"]["transform"]
        term = {
            "type": "terminal",
            "start": 0,
            "origin": [int(x), int(y)],
            "transform": _encode_transform(round(rotation * 10), mirror),
            "device": sym_name,
            "attributes": (template or {}).get("attributes") or TERMINAL_ATTRIBUTES.get(sym_name, b"\x0d\x00\x00\x00\x00\x00"),
            "label": label_record,
            "pointers": [0],
        }
        objs.append(term)

        wire_id = None
        if connect_to_pin is not None:
            h1, s1, p1 = self._resolve_pin_holder(sec, connect_to_pin)
            if h1["pointers"][s1] != 0:
                raise PdsprjError(f"pin {connect_to_pin} is already wired")
            p2 = _terminal_conn_point(term)
            pts = [p1, p2] if (p1[0] == p2[0] or p1[1] == p2[1]) else [p1, (p2[0], p1[1]), p2]
            w = self._insert_wire_ordered(objs, h1, s1, term, 0, pts)
            wire_id = w["start"]

        return {
            "device": sym_name,
            "label": label,
            "x": int(x),
            "y": int(y),
            "wire_id": wire_id,
            "sheet": de.name,
        }

    # (h) Add a net label to a wire
    def add_net_label(
        self,
        wire_index: int,
        label: str,
        x: int | None = None,
        y: int | None = None,
        sheet: int | str = 0,
    ) -> dict[str, Any]:
        """Attach a WIRE LABEL to the wire at 'wire_index' on 'sheet'."""
        de, sec = self._resolve_section(sheet)
        objs = self._require_objects(sec)
        wires = [o for o in objs if o["type"] == "wire"]
        if not (0 <= wire_index < len(wires)):
            raise PdsprjError(f"wire_index {wire_index} out of range (0..{len(wires) - 1})")
        w = wires[wire_index]
        if x is None or y is None:
            lx, ly = _wire_label_position(w["points"], label)
        else:
            lx, ly = int(x), int(y)
        label_record = make_text(
            label, lx, ly, "WIRE LABEL", visible=True,
            transform=_wire_label_transform(w["points"]),
        )
        donor_label = self._wire_label_template(objs)
        if donor_label is not None:
            label_record["style"] = donor_label["style"]
        w["labels"].append(label_record)
        return {"wire_index": wire_index, "wire_id": w["start"], "label": label, "x": lx, "y": ly, "sheet": de.name}

    # (i) Add a text note (script/notes block kind 0x02)
    def add_note(self, text: str, x: int, y: int, sheet: int | str = 0) -> dict[str, Any]:
        """Add a text note block (kind 0x02) at (x, y) on 'sheet'."""
        de, sec = self._resolve_section(sheet)
        objs = self._require_objects(sec)
        enc = text.encode("latin-1")
        inline = len(enc) <= 255
        lbl_text = text if inline else ""
        note = {
            "type": "script",
            "start": 0,
            "kind": 0x02,
            "origin": [int(x), int(y)],
            "transform": b"\x00\x00\x00\x00",
            "label": make_text(lbl_text, int(x), int(y), "SCRIPT", visible=True),
            "text_n": len(enc),
            "text": enc,
            "text_inline": inline,
            "pointers": [],
        }
        objs.append(note)
        return {"text": text, "x": int(x), "y": int(y), "sheet": de.name}
