"""Offline PCB footprint and layout suggestion tests."""

import os
import tempfile
import unittest

from proteus_mcp.pcb import tool_proteus_pcb_suggest_layout, tool_proteus_set_footprint
from proteus_mcp.pcb_gui import _parse_counts, tool_proteus_pcb_auto_place
from proteus_mcp.schematic import tool_proteus_place_device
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
