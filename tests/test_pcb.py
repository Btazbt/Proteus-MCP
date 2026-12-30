"""Offline PCB footprint and layout suggestion tests."""

import os
import tempfile
import unittest

from proteus_mcp.pcb import tool_proteus_pcb_suggest_layout, tool_proteus_set_footprint
from proteus_mcp.pcb_gui import _parse_counts, tool_proteus_pcb_auto_place
from proteus_mcp.pdsprj_format import GRID
from proteus_mcp.schematic import (
    tool_proteus_draw_wire,
    tool_proteus_place_device,
    tool_proteus_place_net_label,
    tool_proteus_place_terminal,
)
from proteus_mcp.server import TOOL_MAP

try:
    from synthetic_pdsprj import write_donor_project, write_empty_project
except ImportError:
    from tests.synthetic_pdsprj import write_donor_project, write_empty_project


class PcbOfflineTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path = write_empty_project(os.path.join(self.folder, "scratch.pdsprj"))
        self.donor = write_donor_project(os.path.join(self.folder, "donor.pdsprj"))

    def test_tools_are_registered(self):
        for name in (
            "proteus_set_footprint",
            "proteus_pcb_suggest_layout",
            "proteus_pcb_auto_place",
            "proteus_pcb_auto_route",
        ):
            self.assertIn(name, TOOL_MAP)

    def test_set_footprint_writes_package(self):
        placed = tool_proteus_place_device({
            "project_path": self.path,
            "donor_path": self.donor,
            "device": "RES",
            "x": 0,
            "y": 0,
            "ref": "R1",
        })
        self.assertTrue(placed.get("verified"), placed)
        result = tool_proteus_set_footprint({
            "project_path": self.path,
            "ref": "R1",
            "package": "RES40",
        })
        self.assertTrue(result.get("verified"), result)
        again = tool_proteus_set_footprint({
            "project_path": self.path,
            "ref": "R1",
            "package": "NOTAPACKAGE",
        })
        self.assertIn("error", again)

    def test_suggest_layout_groups_parts(self):
        tool_proteus_place_device({
            "project_path": self.path,
            "donor_path": self.donor,
            "device": "RES",
            "x": 0,
            "y": 0,
            "ref": "R1",
        })
        plan = tool_proteus_pcb_suggest_layout({"project_path": self.path})
        self.assertTrue(plan.get("verified"), plan)
        self.assertIn("routing_order", plan)
        self.assertIn("trace_widths", plan)
        self.assertIn("Suggested PCB layout", plan["plan"])
        self.assertFalse(plan["layout_file_preserved"])
        self.assertEqual(plan.get("high_current_nets") or [], [])

    def test_suggest_layout_groups_a_shared_signal_net(self):
        diode = write_donor_project(os.path.join(self.folder, "diode.pdsprj"), device="1N4148", ref="D1", value="1N4148")
        cap = write_donor_project(os.path.join(self.folder, "cap.pdsprj"), device="CAP", ref="C1", value="100p")
        for ref, donor, x in (("D1", diode, 0), ("D2", diode, 8 * GRID)):
            placed = tool_proteus_place_device({
                "project_path": self.path,
                "donor_path": donor,
                "device": "1N4148",
                "x": x,
                "y": 0,
                "ref": ref,
                "value": "1N4148",
            })
            self.assertTrue(placed.get("verified"), placed)
        placed = tool_proteus_place_device({
            "project_path": self.path,
            "donor_path": cap,
            "device": "CAP",
            "x": 6 * GRID,
            "y": 6 * GRID,
            "ref": "C1",
            "value": "100p",
        })
        self.assertTrue(placed.get("verified"), placed)
        wired = tool_proteus_draw_wire({
            "project_path": self.path,
            "from_ref": "D1",
            "from_pin": "2",
            "to_ref": "D2",
            "to_pin": "1",
        })
        self.assertTrue(wired.get("verified"), wired)
        labeled = tool_proteus_place_net_label({"project_path": self.path, "name": "CLAMP", "wire_index": 0})
        self.assertTrue(labeled.get("verified"), labeled)
        plan = tool_proteus_pcb_suggest_layout({"project_path": self.path})
        self.assertTrue(plan.get("verified"), plan)
        together = [group for group in plan["groups"] if "D1" in group["parts"] and "D2" in group["parts"]]
        self.assertTrue(together, plan["groups"])
        self.assertNotIn("VIN_12V", plan["high_current_nets"])
        self.assertNotIn("GND", plan["high_current_nets"])
        # CLAMP runs from D1 pin 2 to D2 pin 1. Land the capacitor on that wire.
        grounded = tool_proteus_draw_wire({
            "project_path": self.path,
            "points": [[4 * GRID, 6 * GRID], [4 * GRID, 0]],
        })
        self.assertTrue(grounded.get("verified"), grounded)
        gnd = tool_proteus_place_terminal({
            "project_path": self.path,
            "kind": "ground",
            "x": 10 * GRID,
            "y": 6 * GRID,
            "name": "GND",
            "connect_ref": "C1",
            "connect_pin": "2",
        })
        self.assertTrue(gnd.get("verified"), gnd)
        plan = tool_proteus_pcb_suggest_layout({"project_path": self.path})
        self.assertTrue(plan.get("decoupling"), plan)
        self.assertIn("C1", plan["decoupling"][0]["capacitors"])
        self.assertEqual(plan["decoupling"][0]["net"], "CLAMP")
        self.assertTrue(any(pin.startswith("D1.") or pin.startswith("D2.") for pin in plan["decoupling"][0]["pins"]))
        self.assertNotIn("ic", plan["decoupling"][0])

    def test_auto_place_requires_board_outline(self):
        result = tool_proteus_pcb_auto_place({"project_path": self.path})
        self.assertIn("error", result)
        self.assertFalse(result.get("verified"))

    def test_count_parser(self):
        counts = _parse_counts("Placed 4 Unplaced 1 Routed 6 Unrouted 2")
        self.assertEqual(counts["placed"], 4)
        self.assertEqual(counts["unrouted"], 2)


if __name__ == "__main__":
    unittest.main()
