"""Minimal Proteus 8.16 projects for unit tests. Not Labcenter samples."""

from __future__ import annotations

import struct
import zipfile

from proteus_mcp.pdsprj_format import (
    CIRCUIT_MAGIC,
    DCD_MAGIC,
    DSN_MAGIC,
    GRID,
    OBJECT_DATA,
    _pack_text,
    _pstr,
    make_text,
)


def _device_entry(name, pins, graphics=None):
    pin_blob = b""
    for x, y, angle, glyph, pname, pnum in pins:
        pin_blob += b"\x00\x00\x00\x00" + struct.pack("<iihH", int(x), int(y), int(angle), 0)
        pin_blob += glyph.encode("latin-1") + b"\x00"
        pin_blob += pname.encode("latin-1") + b"\x00"
        pin_blob += pnum.encode("latin-1") + b"\x00"
    gfx_blob = b""
    graphics = graphics or []
    for x1, y1, x2, y2 in graphics:
        body = struct.pack("<iiii", int(x1), int(y1), int(x2), int(y2))
        gfx_blob += struct.pack("<I", 4 + len(body)) + body
    size = 4 + 24 + len(gfx_blob) + len(pin_blob)
    header = struct.pack("<IIIIIIII", 0, size, size, len(pins), 0x10001, 0, len(graphics), 1)
    return _pstr(name) + header + gfx_blob + pin_blob


def _symbol_entry(name):
    payload = b"\x00" * 8
    size = 4 + len(payload)
    return _pstr(name) + struct.pack("<II", 0, size) + payload


def _library(devices, symbols):
    out = b"\xfe\xff"
    for symbol in symbols:
        out += symbol
    out += b"\x00\xfe\xff"
    for device in devices:
        out += device
    out += b"\x00"
    return out


def _component(ref, value, device, x, y, identity, pins=2, props="{PACKAGE=RES40}"):
    labels = [
        make_text(ref, x - GRID, y + 2 * GRID, "COMPONENT ID"),
        make_text(value, x - GRID, y - GRID, "COMPONENT VALUE"),
        make_text("", x, y, "SUBCKT NAME"),
        make_text(props, x, y, "PROPERTIES"),
    ]
    body = b"\x00" + b"".join(_pack_text(label) for label in labels)
    body += struct.pack("<I", len(props.encode("latin-1")))
    body += struct.pack("<H", pins) + _pstr(device)
    body += struct.pack("<ii", int(x), int(y)) + struct.pack("<hH", 0, 0)
    body += struct.pack("<I", identity) + b"\x00" * 9
    body += b"\x00" * (4 * pins)
    return body


def _section(objects):
    header = (
        CIRCUIT_MAGIC
        + b"\x00\x01\x00\x01\x00\x01\x00"
        + struct.pack("<ii", 10_000_000, 8_000_000)
        + b"\x00\x00"
        + OBJECT_DATA
    )
    return header + objects + b"\xff"


def _dsn(sheets, devices, symbols):
    prefix = DSN_MAGIC + b"\x00" * 32 + DCD_MAGIC + b"\x00" * 16
    pre = prefix + _library(devices, symbols)
    blobs = [_section(objects) for _, _, _, objects in sheets]
    cursor = len(pre) + 4
    offsets = []
    for blob in blobs:
        offsets.append(cursor)
        cursor += len(blob)
    directory = struct.pack("<H", len(sheets))
    for (uid, name, flags, _), offset in zip(sheets, offsets):
        directory += struct.pack("<I", uid) + _pstr(name) + struct.pack("<HI", flags, offset)
    return pre + struct.pack("<I", cursor) + b"".join(blobs) + directory


def _cdb_instance(ins_id, sheet_id, identity, ref, pins, part_id):
    return (
        struct.pack("<IIII", ins_id, sheet_id, 0, identity)
        + _pstr(ref)
        + struct.pack("<I", len(pins))
        + b"".join(_pstr(name) + _pstr(number) for name, number in pins)
        + struct.pack("<III", 0, part_id, 0xFFFFFFFF)
    )


def _cdb_part(part_id, ref, value, device, package, props):
    header = struct.pack("<IIIII", part_id, 1, 0, 0, 0)
    raw = props.encode("latin-1")
    return (
        header
        + _pstr(ref)
        + _pstr(value)
        + _pstr(device)
        + _pstr(package)
        + struct.pack("<I", len(raw) + 5)
        + raw
        + b"\x00"
    )


def _cdb(sheets, instances, parts):
    nodes = ((0, 0, "__DEFAULT__"), (1, 0, "ROOT"))
    out = struct.pack("<II", 7, len(nodes))
    for node_id, parent_id, name in nodes:
        out += struct.pack("<II", node_id, parent_id) + _pstr(name) + b"\x00" + struct.pack("<II", 0, 0)
    out += struct.pack("<II", 1, len(sheets))
    for sheet_id, uid, parent, title, order in sheets:
        out += struct.pack("<III", sheet_id, uid, parent) + _pstr(title) + struct.pack("<II", order, 0)
    out += struct.pack("<I", len(instances)) + b"".join(instances)
    out += bytes.fromhex("0100000001000000000001000000")
    out += struct.pack("<I", len(parts)) + b"".join(parts)
    out += b"\x00\x00\x00\x00"
    return out


def write_project(path, dsn, cdb):
    xml = (
        b'<?xml version="1.0"?><PROJECT>'
        b'<TIMESTAMP RELEASE="816" FILEVER="847"/>'
        b"<TITLE>synth</TITLE></PROJECT>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("PROJECT.XML", xml)
        archive.writestr("ROOT.DSN", dsn)
        archive.writestr("ROOT.CDB", cdb)


_SYMBOLS = (
    _symbol_entry("$PINSHORT"),
    _symbol_entry("$TERGROUND"),
    _symbol_entry("$TERPOWER"),
    _symbol_entry("$TERINPUT"),
    _symbol_entry("$TEROUTPUT"),
)
_RES = _device_entry("RES", [
    (-GRID, 0, 0, "$PINSHORT", "1", "1"),
    (GRID, 0, 1800, "$PINSHORT", "2", "2"),
])
_SHEETS = ((1, 1, 1, "Root sheet", 10), (2, 2, 0, "", 0))


def write_legacy_project(path):
    """Proteus 8.0 style header: CDB version 2 and an older PROJECT.XML release."""
    dsn = _dsn(
        [(1, "CCT000", 0, b""), (2, "__DEFAULT__", 0, b"")],
        [],
        _SYMBOLS,
    )
    cdb = bytearray(_cdb(_SHEETS, [], []))
    cdb[0:4] = (2).to_bytes(4, "little")
    xml = (
        b'<?xml version="1.0"?><PROJECT>'
        b'<TIMESTAMP RELEASE="80" FILEVER="100"/>'
        b"<TITLE>legacy</TITLE></PROJECT>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("PROJECT.XML", xml)
        archive.writestr("ROOT.DSN", dsn)
        archive.writestr("ROOT.CDB", bytes(cdb))
    return path


def write_empty_project(path):
    """One empty root sheet, with terminal symbols already in the library."""
    dsn = _dsn(
        [(1, "CCT000", 0, b""), (2, "__DEFAULT__", 0, b"")],
        [],
        _SYMBOLS,
    )
    write_project(path, dsn, _cdb(_SHEETS, [], []))
    return path


def write_donor_project(path, device="RES", ref="R1", value="10k"):
    """A donor sheet with one placed resistor and its library entry."""
    props = "{PACKAGE=RES40}"
    dsn = _dsn(
        [(1, "CCT000", 0, _component(ref, value, device, 0, 0, 1, props=props)), (2, "__DEFAULT__", 0, b"")],
        [_RES if device == "RES" else _device_entry(device, [
            (-GRID, 0, 0, "$PINSHORT", "1", "1"),
            (GRID, 0, 1800, "$PINSHORT", "2", "2"),
        ], graphics=[(-GRID, -GRID, GRID, GRID)] if device != "RES" else None)],
        _SYMBOLS,
    )
    cdb = _cdb(
        _SHEETS,
        [_cdb_instance(1, 1, 1, ref, [("1", "1"), ("2", "2")], 1)],
        [_cdb_part(1, ref, value, device, "RES40", props)],
    )
    write_project(path, dsn, cdb)
    return path
