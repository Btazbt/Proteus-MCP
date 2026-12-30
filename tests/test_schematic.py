"""File-based schematic tools. No Windows, Proteus, or Labcenter samples."""

import os
import tempfile
import unittest

from proteus_mcp.donor_index import build_index, clear_cache, find_device
from proteus_mcp.pdsprj_format import (
    GRID,
    PdsprjError,
    PdsprjProject,
    format_properties,
    parse_properties,
)
from proteus_mcp.schematic import (
    set_open_checker,
    tool_proteus_add_note,
    tool_proteus_create_sheet,
    tool_proteus_delete_component,
    tool_proteus_draw_wire,
    tool_proteus_edit_component,
    tool_proteus_place_device,
    tool_proteus_place_net_label,
    tool_proteus_place_terminal,
    tool_proteus_read_schematic,
    tool_proteus_save_project,
    tool_proteus_switch_sheet,
)
from proteus_mcp.server import TOOL_MAP, coerce_tool_args

try:
    from synthetic_pdsprj import write_donor_project, write_empty_project
except ImportError:
    from tests.synthetic_pdsprj import write_donor_project, write_empty_project


class FormatHelperTests(unittest.TestCase):
    def test_properties_round_trip_keeps_other_lines(self):
        text = "{PACKAGE=RES40}\n{TOL=1%}\n"
        self.assertEqual(parse_properties(text)["TOL"], "1%")
        updated = format_properties(text, {"TOL": "5%", "POWER": "0.25"})
        parsed = parse_properties(updated)
        self.assertEqual(parsed["PACKAGE"], "RES40")
        self.assertEqual(parsed["TOL"], "5%")
        self.assertEqual(parsed["POWER"], "0.25")
        removed = format_properties(updated, {"TOL": None})
        self.assertNotIn("TOL", parse_properties(removed))

    def test_truncated_project_is_rejected(self):
        with self.assertRaises(Exception):
            PdsprjProject.from_bytes(b"not a zip")

    def test_synthetic_donor_places_and_rereads(self):
        folder = tempfile.mkdtemp()
        donor = write_donor_project(os.path.join(folder, "donor.pdsprj"))
        target = write_empty_project(os.path.join(folder, "target.pdsprj"))
        project = PdsprjProject.open(target)
        placed = project.add_component_from_donor(donor, "RES", "R1", "10k", GRID, 0, rotation=90)
        self.assertEqual(placed["ref"], "R1")
        out = os.path.join(folder, "out.pdsprj")
        project.save(out)
        again = PdsprjProject.open(out)
        component = again.components(0)[0]
        self.assertEqual(component["ref"], "R1")
        self.assertEqual(component["rotation"], 90)
        self.assertEqual(len(component["pins"]), 2)


class DonorIndexTests(unittest.TestCase):
    def setUp(self):
        clear_cache()
        self.folder = tempfile.mkdtemp()
        self.donor = write_donor_project(os.path.join(self.folder, "donor.pdsprj"))
        self.addCleanup(clear_cache)

    def test_index_maps_placed_device(self):
        index = build_index(samples=self.folder, use_cache=False)
        self.assertEqual(index["projects"], 1)
        found = find_device("res", samples=self.folder)
        self.assertEqual(found["device"], "RES")
        self.assertEqual(os.path.abspath(found["path"]), os.path.abspath(self.donor))

    def test_missing_device_is_absent(self):
        self.assertIsNone(find_device("PC817", samples=self.folder))


class SchematicToolTests(unittest.TestCase):
    def setUp(self):
        clear_cache()
        self.folder = tempfile.mkdtemp()
        self.path = write_empty_project(os.path.join(self.folder, "scratch.pdsprj"))
        self.donor = write_donor_project(os.path.join(self.folder, "donor.pdsprj"))
        set_open_checker(None)
        self.addCleanup(lambda: set_open_checker(None))
        self.addCleanup(clear_cache)

    def _args(self, **extra):
        payload = {"project_path": self.path, "donor_path": self.donor, "samples_dir": self.folder}
        payload.update(extra)
        return payload

    def test_tools_are_registered(self):
        for name in (
            "proteus_read_schematic",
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

    def test_read_empty_schematic(self):
        report = tool_proteus_read_schematic(self._args())
        self.assertTrue(report.get("verified"), report)
        self.assertEqual(report["sheets"][0]["dsn_name"], "CCT000")
        self.assertEqual(report["components"], [])

    def test_create_switch_and_rename_sheet(self):
        created = tool_proteus_create_sheet(self._args(name="Power", title="Power stage"))
        self.assertTrue(created.get("verified"), created)
        self.assertTrue(created.get("backup"))
        self.assertTrue(os.path.isfile(created["backup"]))
        switched = tool_proteus_switch_sheet(self._args(name="Power stage"))
        self.assertTrue(switched.get("verified"), switched)
        renamed = tool_proteus_switch_sheet(self._args(name="Power stage", title="Supply"))
        self.assertTrue(renamed.get("verified"), renamed)
        self.assertEqual(renamed["title"], "Supply")
        root = tool_proteus_read_schematic(self._args(sheet="CCT000"))
        self.assertEqual(root["sheets"][0]["title"], "Root sheet")
        missing = tool_proteus_switch_sheet(self._args(name="NoSuchSheet"))
        self.assertIn("error", missing)

    def test_place_edit_wire_label_note_and_delete(self):
        first = tool_proteus_place_device(self._args(device="RES", x=0, y=0, value="10k"))
        self.assertTrue(first.get("verified"), first)
        self.assertEqual(first["ref"], "R1")
        second = tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=0, rotation=0, value="4k7"))
        self.assertTrue(second.get("verified"), second)
        self.assertEqual(second["ref"], "R2")
        edited = tool_proteus_edit_component(self._args(ref="R1", new_ref="R10", value="1k", properties={"TOL": "1%"}))
        self.assertTrue(edited.get("verified"), edited)
        wired = tool_proteus_draw_wire(self._args(from_ref="R10", from_pin="2", to_ref="R2", to_pin="1"))
        self.assertTrue(wired.get("verified"), wired)
        label = tool_proteus_place_net_label(self._args(name="MID", wire_index=0))
        self.assertTrue(label.get("verified"), label)
        ground = tool_proteus_place_terminal(self._args(kind="ground", x=-4 * GRID, y=-2 * GRID, name="GND"))
        self.assertTrue(ground.get("verified"), ground)
        note = tool_proteus_add_note(self._args(text="divider", x=0, y=-4 * GRID))
        self.assertTrue(note.get("verified"), note)
        deleted = tool_proteus_delete_component(self._args(ref="R10"))
        self.assertTrue(deleted.get("verified"), deleted)
        report = tool_proteus_read_schematic(self._args())
        refs = [item["ref"] for item in report["components"]]
        self.assertNotIn("R10", refs)
        self.assertIn("R2", refs)
        self.assertTrue(any(item["text"] == "divider" for item in report["notes"]))
        saved = tool_proteus_save_project(self._args())
        self.assertTrue(saved.get("verified"), saved)

    def test_place_uses_donor_index_without_explicit_path(self):
        args = {"project_path": self.path, "samples_dir": self.folder, "device": "RES", "x": 0, "y": 0}
        placed = tool_proteus_place_device(args)
        self.assertTrue(placed.get("verified"), placed)
        self.assertEqual(os.path.abspath(placed["donor_path"]), os.path.abspath(self.donor))

    def test_open_project_is_refused_unless_forced(self):
        set_open_checker(lambda path: "window title")
        refused = tool_proteus_add_note(self._args(text="nope", x=0, y=0))
        self.assertIn("error", refused)
        self.assertFalse(refused.get("verified"))
        forced = tool_proteus_add_note(self._args(text="forced", x=0, y=0, force=True))
        self.assertTrue(forced.get("verified"), forced)

    def test_bad_args(self):
        self.assertIn("error", tool_proteus_create_sheet({}))
        self.assertIn("error", tool_proteus_place_device(self._args(device="RES")))
        self.assertIn("error", tool_proteus_draw_wire(self._args()))
        self.assertIn("error", tool_proteus_place_terminal(self._args(kind="ground")))
        self.assertIn("error", tool_proteus_edit_component(self._args(ref="R99", value="1k")))
        self.assertIn("error", tool_proteus_delete_component(self._args(ref="R99")))
        self.assertEqual(coerce_tool_args({"device": "RES"})["device"], "RES")

    def test_second_edit_reuses_the_first_backup(self):
        first = tool_proteus_add_note(self._args(text="one", x=0, y=0))
        second = tool_proteus_add_note(self._args(text="two", x=GRID, y=0))
        self.assertTrue(first.get("verified"), first)
        self.assertTrue(second.get("verified"), second)
        self.assertIsNone(second.get("backup"))
        backups = [name for name in os.listdir(self.folder) if ".bak." in name]
        self.assertEqual(len(backups), 1)


if __name__ == "__main__":
    unittest.main()
