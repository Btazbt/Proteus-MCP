"""Checks that do not need Windows or Proteus."""

import json
import unittest

from proteus_mcp.server import (
    classify_prospice_log,
    classify_status_bar,
    coerce_tool_args,
    tool_proteus_read_project,
    tool_proteus_run_for,
    tool_proteus_wait_sim,
)


class StatusAndArgsTests(unittest.TestCase):
    def test_status_phrases(self):
        self.assertEqual(classify_status_bar("ANIMATING: 1.2s")[0], "running")
        self.assertEqual(classify_status_bar("PAUSED: 1.2s")[0], "paused")
        self.assertEqual(classify_status_bar("VSM debugging session has ended.")[0], "stopped")
        self.assertEqual(classify_status_bar("3 Messages | READY")[0], "unknown")
        self.assertEqual(classify_status_bar("3 Messages | READY")[1], 3)
        self.assertEqual(classify_status_bar("")[0], "unknown")
        self.assertEqual(classify_status_bar(None), ("unknown", None))

    def test_json_argument_string_and_bom(self):
        self.assertEqual(coerce_tool_args('\ufeff{"project_path": "a.pdsprj"}'), {"project_path": "a.pdsprj"})
        self.assertEqual(coerce_tool_args({}), {})
        with self.assertRaises(json.JSONDecodeError):
            coerce_tool_args('{"project_path": C:\\labs}')

    def test_prospice_log_classes(self):
        log = classify_prospice_log("#I: ok\n#W: check\n#E: missing model\n#F: abort\n")
        self.assertEqual(log["errors"], ["missing model"])
        self.assertEqual(log["fatal"], ["abort"])

    def test_new_tools_reject_bad_args_without_windows(self):
        self.assertIn("error", tool_proteus_wait_sim({"state": "sideways"}))
        self.assertIn("error", tool_proteus_run_for({}))
        self.assertIn("error", tool_proteus_read_project({}))

    def test_start_pause_stop_chords_unchanged(self):
        with open("proteus_mcp/server.py", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("send_chord([], VK_F12)", source)
        self.assertIn("send_chord([VK_LSHIFT], VK_PAUSE)", source)
        self.assertIn("send_chord([], VK_PAUSE)", source)


if __name__ == "__main__":
    unittest.main()
