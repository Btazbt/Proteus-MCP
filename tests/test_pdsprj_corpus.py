"""Corpus round-trip and write checks. Skipped unless PROTEUS_CORPUS is set.

Labcenter sample projects are not committed. Point PROTEUS_CORPUS at a folder
of .pdsprj files to run these checks.
"""

import os
import unittest
from pathlib import Path

from proteus_mcp.pdsprj_format import GRID, PdsprjProject

CORPUS = os.environ.get("PROTEUS_CORPUS")


@unittest.skipUnless(CORPUS and os.path.isdir(CORPUS), "PROTEUS_CORPUS is not set")
class CorpusTests(unittest.TestCase):
    def test_corpus_roundtrip(self):
        files = sorted(Path(CORPUS).glob("*.pdsprj"))
        self.assertTrue(files, "PROTEUS_CORPUS contains no .pdsprj files")
        for path in files:
            project = PdsprjProject.open(path)
            self.assertEqual(project.dsn.build(), project.entries["ROOT.DSN"], path.name)
            if project.cdb is not None:
                self.assertEqual(project.cdb.build(), project.entries["ROOT.CDB"], path.name)

    def test_write_ops_when_fixture_names_exist(self):
        base = Path(CORPUS) / "pr12_scratch3_Comb01_scratch.pdsprj"
        donor = Path(CORPUS) / "alt_13_stageA.pdsprj"
        if not base.is_file() or not donor.is_file():
            self.skipTest("corpus does not include the hardware-test fixture names")
        project = PdsprjProject.open(base)
        project.rename_sheet(0, "Logic Gate Test")
        project.add_sheet("Power Stage")
        project.add_component_from_donor(donor, "RES", "R99", "10k", -8 * GRID, -6 * GRID)
        project.edit_component("U1", new_ref="U99", new_value="74HC08")
        out = Path(CORPUS) / "_proteus_mcp_corpus_out.pdsprj"
        project.save(out)
        again = PdsprjProject.open(out)
        self.assertEqual(again.sheets()[0]["title"], "Logic Gate Test")
        self.assertTrue(any(sheet["title"] == "Power Stage" for sheet in again.sheets()))
        refs = {component["ref"] for component in again.components(0)}
        self.assertIn("R99", refs)
        self.assertIn("U99", refs)
        out.unlink()


if __name__ == "__main__":
    unittest.main()
