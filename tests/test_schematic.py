"""Schematic editing tools with a mocked Proteus GUI. No Windows or Proteus."""

import os
import tempfile
import unittest

from proteus_mcp.gui import set_gui
from proteus_mcp.project_read import parse_dsn, read_project
from proteus_mcp.schematic import (
    _picker_results,
    cdb_root_name,
    choose_library_hit,
    parse_cursor_coords,
    parse_sheet_status,
    sheet_status_matches,
    snapshot_project,
    terminal_placement,
    tool_proteus_add_note,
    tool_proteus_create_sheet,
    tool_proteus_delete_component,
    tool_proteus_draw_wire,
    tool_proteus_edit_component,
    tool_proteus_place_device,
    tool_proteus_place_net_label,
    tool_proteus_place_terminal,
    tool_proteus_save_project,
    tool_proteus_switch_sheet,
)
from proteus_mcp.server import TOOL_MAP, coerce_tool_args
try:
    from fake_proteus import FakeProteus, write_project
except ImportError:
    from tests.fake_proteus import FakeProteus, write_project


class SchematicToolTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".pdsprj", delete=False)
        handle.close()
        self.path = handle.name
        self.gui = FakeProteus(self.path)
        set_gui(self.gui)
        self.addCleanup(lambda: os.path.exists(self.path) and os.unlink(self.path))
        self.addCleanup(lambda: set_gui(None))

    def _args(self, **extra):
        payload = {"project_path": self.path}
        payload.update(extra)
        return payload

    def test_fake_project_round_trip(self):
        self.gui.state["sheets"][0]["components"].append({
            "ref": "R1", "value": "10k", "device": "RES", "x": 1000, "y": 2000,
            "rotation": 90, "object_index": 1,
            "pins": [{"name": "1", "number": "1"}, {"name": "2", "number": "2"}],
            "props": "{TOL=1%}",
        })
        write_project(self.path, self.gui.state)
        report = read_project(self.path)
        self.assertNotIn("error", report)
        self.assertEqual(report["sheets"][0]["name"], "Root")
        self.assertEqual(report["components"][0]["ref"], "R1")
        self.assertEqual(report["components"][0]["x"], 1000)
        self.assertEqual(report["components"][0]["rotation_deg"], 90)
        parsed = parse_dsn(__import__("zipfile").ZipFile(self.path).read("ROOT.DSN"))
        self.assertEqual(parsed["components"][0]["device"], "RES")

    def test_library_choice_and_terminal_substitution(self):
        chosen, sub = choose_library_hit("RES", ["RES", "RES-SMALL"])
        self.assertEqual(chosen, "RES")
        self.assertIsNone(sub)
        chosen, sub = choose_library_hit("BAT85", ["BAT54", "1N4148"])
        self.assertEqual(chosen, "BAT54")
        self.assertEqual(sub["requested"], "BAT85")
        kind, name, sub = terminal_placement("ground", "SENSE")
        self.assertEqual(kind, "OUTPUT")
        self.assertEqual(name, "SENSE")
        self.assertEqual(sub["placed_kind"], "output")
        kind, name, sub = terminal_placement("ground", "GND")
        self.assertEqual(kind, "GROUND")
        self.assertIsNone(sub)
        self.assertEqual(parse_cursor_coords("x: +1000.0 y: -2000.0"), (1000.0, -2000.0))
        self.assertEqual(parse_cursor_coords("+800.0 y: +700.0"), (800.0, 700.0))
        self.assertEqual(parse_cursor_coords("+100.0 y: +0.0"), (100.0, 0.0))
        self.assertEqual(parse_cursor_coords("x: +100.0 y: +0.0"), (100.0, 0.0))
        self.assertEqual(parse_cursor_coords("x: +800.0 +700.0"), (800.0, 700.0))
        self.assertEqual(parse_sheet_status("No Messages ROOT - Root sheet 1"), ("ROOT", "Root sheet 1"))
        self.assertEqual(parse_sheet_status("ROOT | \u0007 Root 1"), ("ROOT", "Root 1"))
        self.assertTrue(sheet_status_matches("ROOT | \u0007 Root 1", "ROOT"))
        self.assertIsNone(parse_sheet_status(
            "Design Toolbar | Edit Toolbar | View Toolbar | Global Toolbar | Animation | Orientation | 0° | Mode | Schematic Capture | DEVICES"
        ))
        self.assertTrue(sheet_status_matches("Power - Power stage", "Power", "Power stage"))
        self.assertFalse(sheet_status_matches("ROOT - Root sheet 1", "Power"))

    def test_tools_are_registered(self):
        for name in (
            "proteus_create_sheet",
            "proteus_switch_sheet",
            "proteus_place_device",
            "proteus_edit_component",
            "proteus_draw_wire",
            "proteus_place_terminal",
            "proteus_place_net_label",
            "proteus_add_note",
            "proteus_save_project",
            "proteus_delete_component",
        ):
            self.assertIn(name, TOOL_MAP)

    def test_create_and_switch_sheet(self):
        created = tool_proteus_create_sheet(self._args(name="Power", title="Power stage"))
        self.assertTrue(created.get("verified"), created)
        self.assertEqual(created["status"], "sheet_created")
        snap = snapshot_project(self.path)
        names = [sheet["name"] for sheet in snap["sheets"]]
        self.assertIn("Power", names)
        self.assertEqual(cdb_root_name(self.path), "Root")
        switched = tool_proteus_switch_sheet(self._args(name="Root"))
        self.assertTrue(switched.get("verified"), switched)
        self.assertIn("Root", switched["sheet_status"])
        missing = tool_proteus_switch_sheet(self._args(name="NoSuchSheet"))
        self.assertIn("error", missing)
        self.assertFalse(missing.get("verified"))

    def test_create_sheet_fails_if_root_name_changes(self):
        original = self.gui.close_dialog_ok

        def rename_root(hwnd):
            title = self.gui.dialog_title(hwnd).lower()
            ok = original(hwnd)
            if "sheet properties" in title:
                self.gui.state["sheets"][0]["name"] = "Power"
                self.gui._save()
            return ok

        self.gui.close_dialog_ok = rename_root
        result = tool_proteus_create_sheet(self._args(name="Power", title="Power stage"))
        self.assertIn("error", result)
        self.assertFalse(result.get("verified"))
        self.assertEqual(result.get("root_name_after"), "Power")

    def test_create_sheet_fails_when_dialog_missing(self):
        original = self.gui.invoke_menu

        def blocked(*path):
            if path and path[-1] in ("New Sheet", "New (Root) Sheet"):
                return False
            return original(*path)

        self.gui.invoke_menu = blocked
        result = tool_proteus_create_sheet(self._args(name="Power"))
        self.assertIn("error", result)
        self.assertNotEqual(result.get("status"), "sheet_created")

    def test_place_edit_wire_and_delete(self):
        first = tool_proteus_place_device(self._args(device="RES", x=100000, y=0, rotation=0))
        self.assertTrue(first.get("verified"), first)
        second = tool_proteus_place_device(self._args(device="RES", x=800000, y=0, rotation=90))
        self.assertTrue(second.get("verified"), second)
        self.assertEqual(second.get("rotation_deg"), 90)
        edited = tool_proteus_edit_component(self._args(ref=first["ref"], new_ref="R10", value="4k7", properties={"TOL": "1%"}))
        self.assertTrue(edited.get("verified"), edited)
        self.assertEqual(edited["ref"], "R10")
        self.assertEqual(edited["value"], "4k7")
        wired = tool_proteus_draw_wire(self._args(from_ref="R10", from_pin="1", to_ref=second["ref"], to_pin="1"))
        self.assertTrue(wired.get("verified"), wired)
        deleted = tool_proteus_delete_component(self._args(ref="R10"))
        self.assertTrue(deleted.get("verified"), deleted)
        snap = snapshot_project(self.path)
        refs = [item["ref"] for item in snap["components"]]
        self.assertNotIn("R10", refs)
        self.assertIn(second["ref"], refs)

    def test_place_reports_missing_library_substitution(self):
        self.gui.library = ["BAT54", "1N4148"]
        result = tool_proteus_place_device(self._args(device="BAT85", x=120000, y=40000, rotation=0))
        self.assertTrue(result.get("verified"), result)
        self.assertEqual(result["device"], "BAT54")
        self.assertEqual(result["substitution"]["requested"], "BAT85")

    def test_place_fails_when_picker_never_opens(self):
        self.gui.fail_pick = True
        original = self.gui.key

        def no_pick(name):
            if str(name).lower() == "p":
                self.gui.keys.append(name)
                return True
            return original(name)

        self.gui.key = no_pick
        result = tool_proteus_place_device(self._args(device="RES", x=1, y=2))
        self.assertIn("error", result)
        self.assertFalse(result.get("verified"))

    def test_place_fails_when_reread_does_not_show_part(self):
        self.gui.skip_place = True
        result = tool_proteus_place_device(self._args(device="RES", x=100000, y=0))
        self.assertIn("error", result)
        self.assertEqual(result.get("status"), "place_not_verified")

    def test_wire_by_points_and_unverified_wire(self):
        drawn = tool_proteus_draw_wire(self._args(points=[{"x": 0, "y": 0}, {"x": 254000, "y": 0}]))
        self.assertTrue(drawn.get("verified"), drawn)
        self.gui.skip_wire = True
        failed = tool_proteus_draw_wire(self._args(points=[{"x": 900000, "y": 900000}, {"x": 1200000, "y": 900000}]))
        self.assertIn("error", failed)

    def test_terminals_labels_notes_and_save(self):
        ground = tool_proteus_place_terminal(self._args(kind="ground", x=50000, y=50000))
        self.assertTrue(ground.get("verified"), ground)
        named = tool_proteus_place_terminal(self._args(kind="ground", name="SENSE", x=80000, y=50000))
        self.assertTrue(named.get("verified"), named)
        self.assertEqual(named["substitution"]["placed_kind"], "output")
        output = tool_proteus_place_terminal(self._args(kind="output", name="OUT", x=90000, y=10000))
        self.assertTrue(output.get("verified"), output)
        tool_proteus_draw_wire(self._args(points=[{"x": 0, "y": 0}, {"x": 100000, "y": 0}]))
        label = tool_proteus_place_net_label(self._args(name="NETA", x=0, y=0))
        self.assertTrue(label.get("verified"), label)
        note = tool_proteus_add_note(self._args(text="bias network", kind="text", x=10000, y=20000))
        self.assertTrue(note.get("verified"), note)
        script = tool_proteus_add_note(self._args(text="*DC SWEEP", kind="script", x=11000, y=21000))
        self.assertTrue(script.get("verified"), script)
        saved = tool_proteus_save_project(self._args())
        self.assertTrue(saved.get("verified"), saved)
        self.assertEqual(saved["status"], "saved")

    def test_save_accepts_the_816_format_prompt(self):
        self.gui.format_prompt = True
        saved = tool_proteus_save_project(self._args())
        self.assertTrue(saved.get("verified"), saved)
        self.assertEqual(saved["status"], "saved")
        self.assertFalse(self.gui.leftover_dialogs())

    def test_edit_ignores_junk_from_control_257(self):
        placed = tool_proteus_place_device(self._args(device="RES", x=100000, y=0))
        self.assertTrue(placed.get("verified"), placed)
        self.gui.junk_ref_field = True
        edited = tool_proteus_edit_component(self._args(ref=placed["ref"], value="2k2"))
        self.assertTrue(edited.get("verified"), edited)
        self.assertEqual(edited["value"], "2k2")

    def test_picker_filter_ignores_proteus_window_title(self):
        class _Gui:
            def control(self, dialog, class_substr=None):
                return None

            def control_text(self, hwnd):
                return ""

            def screenshot_ocr(self, output_path=None):
                return {"ocr_text": "Comb01.pdsprj - Proteus 8 Professional\nRES\nAND"}

        kept = _picker_results(_Gui(), 1, "RES")
        self.assertEqual(kept, ["RES"])
        self.assertNotIn("Comb01.pdsprj - Proteus 8 Professional", kept)

    def test_debug_dump_on_failure(self):
        folder = tempfile.mkdtemp()
        old = os.environ.get("PROTEUS_MCP_DEBUG")
        os.environ["PROTEUS_MCP_DEBUG"] = "1"
        self.addCleanup(lambda: os.environ.__setitem__("PROTEUS_MCP_DEBUG", old) if old is not None else os.environ.pop("PROTEUS_MCP_DEBUG", None))

        def dump(payload):
            path = os.path.join(folder, "fail.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(payload.get("error") or "")
            return folder

        self.gui.dump_debug = dump
        result = tool_proteus_create_sheet(self._args(name=""))
        self.assertIn("error", result)
        self.assertEqual(result.get("debug_dir"), folder)
        self.assertTrue(os.path.exists(os.path.join(folder, "fail.json")))

    def test_win32_gui_does_not_replace_sendinput_types(self):
        with open("proteus_mcp/win32_gui.py", encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("SendInput.argtypes", source)
        self.assertNotIn("class INPUT", source)
        self.assertIn("server.INPUT", source)

    def test_save_fails_when_dialog_remains(self):
        self.gui.stuck_dialog = True
        self.gui._open("Save As", {1: "OK"})
        result = tool_proteus_save_project(self._args())
        self.assertIn("error", result)

    def test_edit_and_delete_require_existing_ref(self):
        missing = tool_proteus_edit_component(self._args(ref="R99", value="1k"))
        self.assertIn("error", missing)
        gone = tool_proteus_delete_component(self._args(ref="R99"))
        self.assertIn("error", gone)

    def test_bad_args_and_missing_project(self):
        self.assertIn("error", tool_proteus_create_sheet({}))
        self.assertIn("error", tool_proteus_place_device(self._args(device="RES")))
        self.assertIn("error", tool_proteus_draw_wire(self._args()))
        self.assertIn("error", tool_proteus_place_terminal(self._args(kind="clock", x=1, y=2)))
        self.assertEqual(coerce_tool_args({"device": "RES"})["device"], "RES")

    def test_simulation_must_be_stopped(self):
        self.gui.sim = "running"
        result = tool_proteus_save_project(self._args())
        self.assertIn("error", result)
        self.assertIn("Stop the simulation", result["error"])

    def test_delete_fails_when_part_remains(self):
        placed = tool_proteus_place_device(self._args(device="CAP", x=100000, y=0))
        self.assertTrue(placed.get("verified"), placed)
        self.gui.skip_delete = True
        result = tool_proteus_delete_component(self._args(ref=placed["ref"]))
        self.assertIn("error", result)
        self.assertEqual(result.get("status"), "delete_not_verified")


if __name__ == "__main__":
    unittest.main()
