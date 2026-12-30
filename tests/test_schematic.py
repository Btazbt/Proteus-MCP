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
    _ACTIVE_SHEET,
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
    from synthetic_pdsprj import write_donor_project, write_empty_project, write_legacy_project
except ImportError:
    from tests.synthetic_pdsprj import write_donor_project, write_empty_project, write_legacy_project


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
        self.state = tempfile.mkdtemp()
        self._old_state = os.environ.get("PROTEUS_MCP_STATE")
        os.environ["PROTEUS_MCP_STATE"] = self.state
        self.path = write_empty_project(os.path.join(self.folder, "scratch.pdsprj"))
        self.donor = write_donor_project(os.path.join(self.folder, "donor.pdsprj"))
        set_open_checker(None)
        self.addCleanup(self._restore_state)
        self.addCleanup(lambda: set_open_checker(None))
        self.addCleanup(clear_cache)

    def _restore_state(self):
        if self._old_state is None:
            os.environ.pop("PROTEUS_MCP_STATE", None)
        else:
            os.environ["PROTEUS_MCP_STATE"] = self._old_state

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

    def test_written_records_match_donor_label_layout(self):
        donor = PdsprjProject.open(self.donor)
        _, donor_sec = donor._resolve_section(0)
        donor_comp = next(obj for obj in donor_sec.objects if obj["type"] == "component")
        placed = tool_proteus_place_device(self._args(device="RES", x=4 * GRID, y=2 * GRID, ref="R7", value="10k"))
        self.assertTrue(placed.get("verified"), placed)
        project = PdsprjProject.open(self.path)
        _, section = project._resolve_section(0)
        written = next(obj for obj in section.objects if obj["type"] == "component" and obj["labels"][0]["text"] == "R7")
        for index in range(4):
            self.assertEqual(written["labels"][index]["style"], donor_comp["labels"][index]["style"])
            self.assertEqual(written["labels"][index]["transform"], donor_comp["labels"][index]["transform"])
        self.assertEqual(written["props"], donor_comp["props"])
        self.assertNotIn("<TEXT>", [label["text"] for label in written["labels"]])

        tool_proteus_draw_wire(self._args(points=[[0, 0], [4 * GRID, 0]]))
        labeled = tool_proteus_place_net_label(self._args(name="CLAMP", wire_index=0))
        self.assertTrue(labeled.get("verified"), labeled)
        terminal = tool_proteus_place_terminal(self._args(kind="ground", x=-4 * GRID, y=-2 * GRID, name="GND"))
        self.assertTrue(terminal.get("verified"), terminal)
        project = PdsprjProject.open(self.path)
        _, section = project._resolve_section(0)
        wire = next(obj for obj in section.objects if obj["type"] == "wire" and obj["labels"])
        self.assertEqual(wire["labels"][0]["text"], "CLAMP")
        self.assertEqual(wire["labels"][0]["transform"], b"\x00\x00\x00\x00\x00\x00")
        self.assertIn(b"WIRE LABEL", wire["labels"][0]["style"])
        self.assertEqual(wire["style"], b"\x00\xc0\x9e\x00\x00\x00\x40\x00\x00\x01\xff\xff\xff\x00\xff\xff\xff\x00\x02\x7fWIRE\x00")
        term = next(obj for obj in section.objects if obj["type"] == "terminal")
        self.assertEqual(term["label"]["text"], "GND")
        self.assertEqual(term["attributes"], b"\x0d\x00\x00\x00\x00\x00")
        self.assertEqual(term["label"]["transform"], b"\x00\x00\x00\x00\x08\x00")
        self.assertIn(b"TERMINAL LABEL", term["label"]["style"])

    def test_terminal_wire_field_follows_the_connected_wire(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1"))
        placed = tool_proteus_place_terminal(self._args(
            kind="input", x=-6 * GRID, y=0, name="GPIO_IN", connect_ref="R1", connect_pin="1",
        ))
        self.assertTrue(placed.get("verified"), placed)
        project = PdsprjProject.open(self.path)
        _, section = project._resolve_section(0)
        terminal = next(obj for obj in section.objects if obj["type"] == "terminal")
        terminal["pointers"][0] = 0
        project.save(self.path)
        report = tool_proteus_read_schematic(self._args())
        self.assertTrue(report["terminals"][0]["wire"], report["terminals"])
        self.assertEqual(report["terminals"][0]["wire"], report["wires"][0]["id"])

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

    def test_legacy_cdb_v2_refuses_component_edits(self):
        legacy = write_legacy_project(os.path.join(self.folder, "comb01.pdsprj"))
        with open(legacy, "rb") as handle:
            before = handle.read()
        refused = tool_proteus_place_device({
            "project_path": legacy,
            "donor_path": self.donor,
            "device": "RES",
            "x": 0,
            "y": 0,
        })
        self.assertIn("older Proteus format (CDB v2)", refused.get("error", ""))
        self.assertIn("Proteus 8.16", refused["error"])
        self.assertFalse(refused.get("verified"))
        with open(legacy, "rb") as handle:
            self.assertEqual(handle.read(), before)
        renamed = tool_proteus_switch_sheet({
            "project_path": legacy,
            "name": "CCT000",
            "title": "Legacy title",
        })
        self.assertTrue(renamed.get("verified"), renamed)
        self.assertEqual(renamed["title"], "Legacy title")

    def test_pin_strings_match_pin_numbers(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1"))
        tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=0, ref="R2"))
        wired = tool_proteus_draw_wire(self._args(from_ref="R1", from_pin="1", to_ref="R2", to_pin="1"))
        self.assertTrue(wired.get("verified"), wired)
        report = tool_proteus_read_schematic(self._args())
        joined = [members for members in report["nets"].values() if "R1.1" in members and "R2.1" in members]
        self.assertTrue(joined, report["nets"])
        self.assertFalse(any("R1.2" in members and "R2.1" in members for members in report["nets"].values()))
        self.assertEqual(wired["wire_id"], report["wires"][0]["id"])
        indexed = tool_proteus_draw_wire(self._args(from_ref="R1", from_pin=1, to_ref="R2", to_pin=1))
        self.assertTrue(indexed.get("verified"), indexed)
        report = tool_proteus_read_schematic(self._args())
        self.assertTrue(any("R1.2" in members and "R2.2" in members for members in report["nets"].values()), report["nets"])

    def test_omitted_value_keeps_donor_value(self):
        placed = tool_proteus_place_device(self._args(device="RES", x=0, y=0))
        self.assertTrue(placed.get("verified"), placed)
        self.assertEqual(placed["value"], "10k")

    def test_rotated_labels_clear_the_symbol(self):
        placed = tool_proteus_place_device(self._args(device="RES", x=0, y=0, rotation=90, ref="R9"))
        self.assertTrue(placed.get("verified"), placed)
        project = PdsprjProject.open(self.path)
        component = project.components(0)[0]
        pin_xs = [pin["x"] for pin in component["pins"]]
        _, section = project._resolve_section(0)
        labels = next(obj["labels"] for obj in section.objects if obj["type"] == "component")
        pin_xs = [pin["x"] for pin in component["pins"]]
        self.assertLessEqual(labels[0]["xy"][0] + len("R9") * int(0.6 * GRID), min(pin_xs))
        self.assertGreaterEqual(labels[1]["xy"][0], max(pin_xs))
        self.assertLessEqual(abs(labels[1]["xy"][0] - component["x"]), 3 * GRID)

    def test_horizontal_ref_sits_above_the_body(self):
        placed = tool_proteus_place_device(self._args(device="RES", x=0, y=0, rotation=0, ref="R1"))
        self.assertTrue(placed.get("verified"), placed)
        project = PdsprjProject.open(self.path)
        component = project.components(0)[0]
        pin_ys = [pin["y"] for pin in component["pins"]]
        _, section = project._resolve_section(0)
        labels = next(obj["labels"] for obj in section.objects if obj["type"] == "component")
        self.assertGreaterEqual(labels[0]["xy"][1], max(pin_ys) + GRID // 2)
        self.assertLessEqual(labels[1]["xy"][1], min(pin_ys) - GRID // 2)

    def test_net_label_clears_the_wire(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1"))
        tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=0, ref="R2"))
        wired = tool_proteus_draw_wire(self._args(from_ref="R1", from_pin="2", to_ref="R2", to_pin="1"))
        self.assertTrue(wired.get("verified"), wired)
        labeled = tool_proteus_place_net_label(self._args(name="NETA", wire_index=0))
        self.assertTrue(labeled.get("verified"), labeled)
        report = tool_proteus_read_schematic(self._args())
        wire_y = report["wires"][0]["points"][0][1]
        label = next(item for item in report["labels"] if item["text"] == "NETA")
        self.assertEqual(label["y"], wire_y + 127000)
        self.assertEqual(labeled["wire_id"], report["wires"][0]["id"])
        self.assertIsInstance(labeled["wire_id"], str)

    def test_bent_wire_label_uses_the_long_segment(self):
        drawn = tool_proteus_draw_wire(self._args(points=[
            {"x": 0, "y": 0},
            {"x": 4 * GRID, "y": 0},
            {"x": 4 * GRID, "y": GRID},
        ]))
        self.assertTrue(drawn.get("verified"), drawn)
        labeled = tool_proteus_place_net_label(self._args(name="NETA", wire_index=0))
        self.assertTrue(labeled.get("verified"), labeled)
        report = tool_proteus_read_schematic(self._args())
        label = next(item for item in report["labels"] if item["text"] == "NETA")
        self.assertEqual(label["y"], 127000)
        self.assertGreaterEqual(label["x"], 0)
        self.assertLessEqual(label["x"], 4 * GRID)

    def test_value_stays_beside_its_own_resistor(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1", value="10k"))
        placed = tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=0, ref="R2", value="10k"))
        self.assertTrue(placed.get("verified"), placed)
        project = PdsprjProject.open(self.path)
        _, section = project._resolve_section(0)
        labels = next(obj["labels"] for obj in section.objects if obj["type"] == "component" and obj["labels"][0]["text"] == "R2")
        self.assertLessEqual(abs(labels[1]["xy"][0] - 8 * GRID), 2 * GRID)
        self.assertLess(labels[1]["xy"][1], 0)

    def test_diode_labels_clear_body_and_each_other(self):
        write_donor_project(os.path.join(self.folder, "diode.pdsprj"), device="1N4148", ref="D2", value="1N4148")
        placed = tool_proteus_place_device({
            "project_path": self.path,
            "donor_path": os.path.join(self.folder, "diode.pdsprj"),
            "device": "1N4148",
            "x": 0,
            "y": 0,
            "ref": "D2",
            "value": "1N4148",
        })
        self.assertTrue(placed.get("verified"), placed)
        project = PdsprjProject.open(self.path)
        _, section = project._resolve_section(0)
        labels = next(obj["labels"] for obj in section.objects if obj["type"] == "component")
        char = int(0.6 * GRID)
        ref_right = labels[0]["xy"][0] + len("D2") * char
        value_left = labels[1]["xy"][0]
        self.assertGreaterEqual(labels[0]["xy"][1], GRID + GRID)
        self.assertLessEqual(abs(labels[1]["xy"][0]), 2 * GRID)
        self.assertNotIn("<TEXT>", [label["text"] for label in labels])
        self.assertTrue(all(label["text"] for label in labels[:2]))
        self.assertLessEqual(labels[1]["xy"][1] + GRID, -GRID - GRID // 2)
        separated = (
            labels[0]["xy"][1] >= labels[1]["xy"][1] + GRID
            or labels[1]["xy"][1] >= labels[0]["xy"][1] + GRID
            or ref_right + char <= value_left
            or value_left + len("1N4148") * char + char <= labels[0]["xy"][0]
        )
        self.assertTrue(separated)

    def test_new_part_labels_clear_a_neighbor(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="C1", value="100p"))
        write_donor_project(os.path.join(self.folder, "diode.pdsprj"), device="BAT42", ref="D2", value="BAT42")
        placed = tool_proteus_place_device({
            "project_path": self.path,
            "donor_path": os.path.join(self.folder, "diode.pdsprj"),
            "device": "BAT42",
            "x": 0,
            "y": 2 * GRID,
            "ref": "D2",
            "value": "BAT42",
        })
        self.assertTrue(placed.get("verified"), placed)
        project = PdsprjProject.open(self.path)
        _, section = project._resolve_section(0)
        parts = {obj["labels"][0]["text"]: obj["labels"] for obj in section.objects if obj["type"] == "component"}
        from proteus_mcp.schematic import _boxes_overlap, _label_box
        neighbor = [_label_box(label["xy"][0], label["xy"][1], label["text"]) for label in parts["C1"][:2]]
        for label in parts["D2"][:2]:
            box = _label_box(label["xy"][0], label["xy"][1], label["text"])
            self.assertFalse(any(_boxes_overlap(box, other) for other in neighbor), (label, parts["C1"]))

    def test_wire_id_stays_stable_after_a_later_label(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1"))
        tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=0, ref="R2"))
        wired = tool_proteus_draw_wire(self._args(from_ref="R1", from_pin="2", to_ref="R2", to_pin="1"))
        self.assertTrue(wired.get("verified"), wired)
        before = wired["wire_id"]
        noted = tool_proteus_add_note(self._args(text="later", x=0, y=-4 * GRID))
        self.assertTrue(noted.get("verified"), noted)
        report = tool_proteus_read_schematic(self._args())
        self.assertEqual(report["wires"][0]["id"], before)
        self.assertIsInstance(before, str)

    def test_repeated_net_labels_report_their_own_wire(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1"))
        tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=0, ref="R2"))
        tool_proteus_place_device(self._args(device="RES", x=0, y=4 * GRID, ref="R3"))
        tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=4 * GRID, ref="R4"))
        first = tool_proteus_draw_wire(self._args(from_ref="R1", from_pin="2", to_ref="R2", to_pin="1"))
        second = tool_proteus_draw_wire(self._args(from_ref="R3", from_pin="2", to_ref="R4", to_pin="1"))
        self.assertTrue(first.get("verified"), first)
        self.assertTrue(second.get("verified"), second)
        label_a = tool_proteus_place_net_label(self._args(name="CLAMP", wire_index=0))
        label_b = tool_proteus_place_net_label(self._args(name="CLAMP", wire_index=1))
        self.assertTrue(label_a.get("verified"), label_a)
        self.assertTrue(label_b.get("verified"), label_b)
        self.assertNotEqual(label_a["wire_id"], label_b["wire_id"])
        self.assertEqual(label_b["wire_id"], second["wire_id"])
        self.assertNotEqual((label_a["x"], label_a["y"]), (label_b["x"], label_b["y"]))

    def test_junction_and_mid_segment_wires_share_a_net(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1"))
        tool_proteus_place_device(self._args(device="RES", x=8 * GRID, y=0, ref="R2"))
        # A resistor pin sits two grids from the origin, so R3 pin 1 lands on x = 4 grids.
        tool_proteus_place_device(self._args(device="RES", x=6 * GRID, y=8 * GRID, ref="R3"))
        first = tool_proteus_draw_wire(self._args(from_ref="R1", from_pin="2", to_ref="R2", to_pin="1"))
        self.assertTrue(first.get("verified"), first)
        # R1 pin 2 is at two grids and R2 pin 1 is at six grids. The branch ends mid-segment.
        branch = tool_proteus_draw_wire(self._args(points=[[4 * GRID, 0], [4 * GRID, 4 * GRID]]))
        self.assertTrue(branch.get("verified"), branch)
        to_r3 = tool_proteus_draw_wire(self._args(points=[[4 * GRID, 8 * GRID], [4 * GRID, 4 * GRID]]))
        self.assertTrue(to_r3.get("verified"), to_r3)
        report = tool_proteus_read_schematic(self._args())
        self.assertFalse(any(not members for members in report["nets"].values()), report["nets"])
        project = PdsprjProject.open(self.path)
        nets = project.nets(0)
        shared = [members for members in nets.values() if "R1.2" in members and "R3.1" in members]
        self.assertTrue(shared, nets)

    def test_terminal_wire_id_matches_the_saved_wire(self):
        tool_proteus_place_device(self._args(device="RES", x=0, y=0, ref="R1"))
        placed = tool_proteus_place_terminal(self._args(
            kind="ground", x=-4 * GRID, y=-2 * GRID, name="GND", connect_ref="R1", connect_pin="1",
        ))
        self.assertTrue(placed.get("verified"), placed)
        report = tool_proteus_read_schematic(self._args())
        self.assertEqual(placed["wire_id"], report["terminals"][0]["wire"])
        self.assertIn(placed["wire_id"], [wire["id"] for wire in report["wires"]])
        self.assertNotEqual(placed["wire_id"], 1879048193)

    def test_schema_documents_substitute_and_sheet_name(self):
        place = TOOL_MAP["proteus_place_device"]["inputSchema"]["properties"]
        self.assertIn("substitute", place)
        self.assertIn("same class", place["substitute"]["description"])
        created = TOOL_MAP["proteus_create_sheet"]["inputSchema"]["properties"]["name"]["description"]
        self.assertIn("root sheet is not renamed", created)

    def test_missing_device_lists_close_donors(self):
        write_donor_project(os.path.join(self.folder, "bat54.pdsprj"), device="BAT54", ref="D1", value="BAT54")
        write_donor_project(os.path.join(self.folder, "diode.pdsprj"), device="1N4148", ref="D2", value="1N4148")
        write_donor_project(os.path.join(self.folder, "mcu.pdsprj"), device="AT89C51", ref="U1", value="AT89C51")
        clear_cache()
        result = tool_proteus_place_device({
            "project_path": self.path,
            "samples_dir": self.folder,
            "device": "BAT85",
            "x": 0,
            "y": 0,
        })
        suggestions = result.get("suggestions") or []
        self.assertIn("BAT54", result.get("error", ""))
        self.assertEqual(suggestions[0], "BAT54")
        self.assertIn("1N4148", suggestions)
        self.assertLess(suggestions.index("BAT54"), suggestions.index("1N4148"))
        self.assertNotIn("AT89C51", suggestions)

    def test_active_sheet_survives_a_new_process(self):
        created = tool_proteus_create_sheet(self._args(name="Power", title="Power stage"))
        self.assertTrue(created.get("verified"), created)
        self.assertEqual(created["sheet"], "Power")
        root = tool_proteus_read_schematic(self._args(sheet="CCT000"))
        self.assertEqual(root["sheets"][0]["dsn_name"], "CCT000")
        self.assertEqual(root["sheets"][0]["title"], "Root sheet")
        _ACTIVE_SHEET.clear()
        placed = tool_proteus_place_device({
            "project_path": self.path,
            "donor_path": self.donor,
            "device": "RES",
            "x": 0,
            "y": 0,
            "ref": "R7",
        })
        self.assertTrue(placed.get("verified"), placed)
        report = tool_proteus_read_schematic({"project_path": self.path, "sheet": "Power"})
        self.assertEqual(report["components"][0]["ref"], "R7")
        root_again = tool_proteus_read_schematic({"project_path": self.path, "sheet": "CCT000"})
        self.assertEqual(root_again["components"], [])


if __name__ == "__main__":
    unittest.main()
