"""Headless checks for the .pdsprj reader. No Proteus install required."""

import io
import struct
import unittest
import zipfile

from proteus_mcp.project_read import parse_dsn, read_project


def _i32(value):
    return struct.pack("<i", value)


def _label(kind, text, x=0, y=0):
    raw = text.encode("latin-1")
    font = b"Arial"
    return b"".join([
        b"\xff",
        bytes([len(raw)]),
        raw,
        _i32(x),
        _i32(y),
        b"\x00" * 24,
        b"\xff\x01",
        font,
        b"\x00",
        kind.encode("latin-1"),
        b"\x00",
        b"\x00" * 4,
    ])


def _pstr(text):
    raw = text.encode("latin-1")
    return bytes([len(raw)]) + raw


def _synthetic_dsn():
    """One sheet, one wire named VCC, one resistor whose pin lands on that wire."""
    section = b"ISIS CIRCUIT FILE\x1a" + b"\x00" * 8 + b"OBJECT DATA\x00"
    # 23 style bytes, then 02 7f, then WIRE\0. The wire's pointer is the first style byte.
    wire = b"\x00" * 23 + b"\x02\x7fWIRE\x00" + struct.pack("<HH", 1, 2)
    wire += _label("WIRE LABEL", "VCC")
    wire += struct.pack("<ii", 0, 0) + struct.pack("<ii", 1000, 0)
    # Rebuild wire so the point count sits after the label. The builder above
    # put the point count before the label. Construct it in the real order.
    wire = b"\x00" * 23 + b"\x02\x7fWIRE\x00" + struct.pack("<H", 1)
    wire += _label("WIRE LABEL", "VCC")
    wire += struct.pack("<H", 2) + struct.pack("<ii", 0, 0) + struct.pack("<ii", 254000, 0)

    ident = _label("COMPONENT ID", "R1")
    value = _label("COMPONENT VALUE", "10k")
    props_text = "{TOL=1%}"
    props = _label("PROPERTIES", props_text)
    # L matches the inline property text, so no separate property block follows.
    body = struct.pack("<i", len(props_text)) + struct.pack("<H", 1) + _pstr("RES")
    # x, y, rotation tenths, object index, two flag words, one flag byte, one wire ref.
    # Filled in after we know the wire offset.
    body += struct.pack("<iiii", 10, 20, 900, 7) + struct.pack("<ii", 0, 0) + b"\x00" + _i32(0)

    trailer_name = _pstr("Root")
    # Pointer slot is the four bytes immediately before the section magic.
    prefix = b"ISIS SCHEMATIC FILE\x1a" + b"\x00" * 16
    section_at = len(prefix) + 4
    objects = wire + ident + value + props + body
    trailer_at = section_at + len(section) + len(objects)
    blob = prefix + _i32(trailer_at) + section + objects
    wire_at = section_at + len(section)
    # Patch the pin's wire reference, which is the last i32 of the component body.
    pin_slot = len(blob) - 4
    blob = blob[:pin_slot] + _i32(wire_at) + blob[pin_slot + 4:]
    blob += trailer_name + _i32(section_at)
    return blob, wire_at


def _cdb():
    ref, value, device, package = b"R1", b"10k", b"RES", b"AXIAL"
    pin_list = struct.pack("<I", 7) + bytes([len(ref)]) + ref + struct.pack("<I", 1)
    pin_list += bytes([1]) + b"1" + bytes([1]) + b"1"
    part = b"".join(bytes([len(item)]) + item for item in (ref, value, device, package))
    text = b"{TOL=1%}"
    part += struct.pack("<I", len(text)) + text
    return b"CDB" + pin_list + part


class ProjectReadTests(unittest.TestCase):
    def test_synthetic_sheet_part_and_net(self):
        blob, wire_at = _synthetic_dsn()
        parsed = parse_dsn(blob)
        self.assertEqual(parsed["warnings"], [])
        self.assertEqual(parsed["sections"][0]["name"], "Root")
        self.assertEqual(len(parsed["wires"]), 1)
        self.assertEqual(parsed["wires"][0]["offset"], wire_at)
        self.assertEqual(parsed["wires"][0]["label"], "VCC")
        self.assertEqual(len(parsed["components"]), 1)
        part = parsed["components"][0]
        self.assertEqual(part["ref"], "R1")
        self.assertEqual(part["value"], "10k")
        self.assertEqual(part["device"], "RES")
        self.assertEqual(part["pin_wires"], [wire_at])
        self.assertEqual(part["properties"], {"TOL": "1%"})

    def test_zip_project_bom_and_pin_name(self):
        blob, _wire_at = _synthetic_dsn()
        xml = b'<TIMESTAMP RELEASE="8.16" FILEVER="1"/>'
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("PROJECT.XML", xml)
            archive.writestr("ROOT.DSN", blob)
            archive.writestr("ROOT.CDB", _cdb())
            archive.writestr("FIRMWARE/blink/main.ino", "void setup(){}")
        path = self._write(buffer.getvalue())
        report = read_project(path)
        self.assertNotIn("error", report)
        self.assertTrue(report["is_valid_proteus_project"])
        self.assertEqual(report["project_xml"]["RELEASE"], "8.16")
        self.assertEqual(report["sheets"][0]["name"], "Root")
        self.assertEqual(report["components"][0]["package"], "AXIAL")
        self.assertEqual(report["components"][0]["pins"][0]["name"], "1")
        self.assertEqual(report["nets"][0]["name"], "VCC")
        self.assertEqual(report["nets"][0]["pins"], ["R1.1"])
        self.assertEqual(report["bom"][0]["qty"], 1)
        self.assertEqual(report["firmware_files"], ["FIRMWARE/blink/main.ino"])
        self.assertIn("Fretzzz/proteus-mcp", report["format_credit"])

    def test_missing_and_plain_zip(self):
        self.assertIn("error", read_project("no-such-file.pdsprj"))
        path = self._write(b"not a zip")
        self.assertIn("error", read_project(path))

    def _write(self, payload):
        import tempfile
        handle = tempfile.NamedTemporaryFile(suffix=".pdsprj", delete=False)
        handle.write(payload)
        handle.close()
        self.addCleanup(lambda: __import__("os").unlink(handle.name))
        return handle.name


if __name__ == "__main__":
    unittest.main()
