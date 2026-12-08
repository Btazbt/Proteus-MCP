"""Checks that do not need Windows or Proteus."""

import json
import os
import unittest

from proteus_mcp.server import (
    _elapsed_seconds,
    _output_text,
    blocking_dialog_title,
    choose_models_dir,
    classify_prospice_log,
    classify_status_bar,
    clock_field_rect,
    coerce_tool_args,
    find_doc_tab_strip,
    run_for_sleep,
    schematic_tab_click_point,
    pause_plan,
    prospice_timeout_payload,
    run_for_elapsed,
    status_bar_left,
    stop_clicks_first,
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
        log = classify_prospice_log("#I: ok\n#W: check\n#E: missing model\n#F: abort\n#X: access violation\n")
        self.assertEqual(log["errors"], ["missing model"])
        self.assertEqual(log["fatal"], ["abort", "access violation"])

    def test_elapsed_uses_the_sim_clock_only(self):
        noisy = "ANIMATING: (CPU load 10%) | -6100.0 y: | +4100.0"
        self.assertIsNone(_elapsed_seconds(noisy))
        self.assertIsNone(_elapsed_seconds("ANIMATING: load 97.)"))
        self.assertAlmostEqual(_elapsed_seconds("ANIMATING: 00:00:01.65 (CPU load 10%)"), 1.65)
        self.assertAlmostEqual(_elapsed_seconds("PAUSED: 00:00:02.00"), 2.0)
        self.assertAlmostEqual(_elapsed_seconds("ANIMATING: OO:OO:29.9 (CPU load 5%)"), 29.9)
        self.assertAlmostEqual(_elapsed_seconds("PAUSED: 0 0:00:02.00"), 2.0)
        self.assertAlmostEqual(_elapsed_seconds("ANIMATING: O0:0O:1O.5"), 10.5)
        self.assertAlmostEqual(_elapsed_seconds("00:00:02.400000"), 2.4)
        self.assertAlmostEqual(_elapsed_seconds("coco 03 400000"), 3.4)
        self.assertAlmostEqual(_elapsed_seconds("ssage(s) | PAUSED: coco 03 400000"), 3.4)
        self.assertAlmostEqual(_elapsed_seconds("03.400000"), 3.4)
        self.assertIsNone(_elapsed_seconds("450000"))
        self.assertIsNone(_elapsed_seconds("ANIMATING: 450000 {CPU load"))
        self.assertLess(_elapsed_seconds("ANIMATING: 00:00:01.65"), 2)
        self.assertEqual(run_for_elapsed(None, 2.1, 2), (2.1, "wall_clock"))
        self.assertEqual(run_for_elapsed(None, 1.7, 2)[1], "wall_clock")
        self.assertEqual(run_for_elapsed(None, 1.0, 2), (None, None))
        self.assertEqual(run_for_elapsed(1.65, 17, 2)[1], None)
        self.assertEqual(run_for_elapsed(29.9, 2, 2), (29.9, "ocr"))
        paused = clock_field_rect(350, 700, 900, 724, "PAUSED: 00:00:03.400000")
        animating = clock_field_rect(350, 700, 900, 724, "ANIMATING:")
        self.assertLess(paused[0], animating[0])
        self.assertLess(animating[0], 350 + 168)
        self.assertGreater(paused[2] - paused[0], 80)
        self.assertEqual(run_for_sleep(1.8, 1.8, 2), 0.05)
        self.assertEqual(run_for_sleep(None, 1.2, 2), 0.1)
        self.assertEqual(run_for_sleep(None, None, 2), 0.25)

    def test_dialog_and_missing_stdout(self):
        title = blocking_dialog_title(["Reports Uploading"])
        self.assertEqual(title, "Reports Uploading")
        body = blocking_dialog_title([
            "Do you want reports regarding recently experienced problems to be uploaded to Labcenter server?",
        ])
        self.assertIn("Labcenter", body)
        self.assertIsNone(blocking_dialog_title(["Schematic Capture"]))
        self.assertEqual(_output_text(None), "")
        strip = find_doc_tab_strip([
            {"class": "LX_APPLN_DClkNoDC", "rect": (183, 181, 1884, 212), "text": ""},
            {"class": "LX_APPLN_DClkNoDC", "rect": (10, 10, 40, 20), "text": ""},
        ])
        self.assertEqual(strip["rect"][0], 183)
        self.assertEqual(schematic_tab_click_point(strip["rect"]), (263, 196))
        payload = prospice_timeout_payload(60, "PROSPICE banner\n", None)
        self.assertEqual(payload["status"], "prospice_timeout")
        self.assertIn("banner", payload["log_tail"])
        self.assertTrue(payload["killed"])

    def test_status_crop_starts_at_the_toolbar_not_the_band(self):
        band = (194, 700, 440, 724)
        toolbar = (194, 700, 346, 724)
        self.assertEqual(status_bar_left(band, [toolbar]), 350)
        self.assertEqual(status_bar_left(band, []), 350)

    def test_pause_resumes_with_f12_and_paused_stop_clicks_first(self):
        self.assertEqual(pause_plan("paused")["vk"], "F12")
        self.assertEqual(pause_plan("paused")["success"], "resumed")
        self.assertEqual(pause_plan("running")["vk"], "PAUSE")
        self.assertTrue(stop_clicks_first("paused"))
        self.assertFalse(stop_clicks_first("running"))
        self.assertFalse(stop_clicks_first("paused", no_fallback=True))

    def test_models_prefer_programdata(self):
        program = r"C:\ProgramData\Labcenter Electronics\Proteus 8 Professional"
        install = r"C:\Program Files (x86)\Labcenter Electronics\Proteus 8 Professional"
        program_models = os.path.join(program, "MODELS")
        install_models = os.path.join(install, "DATA", "MODELS")
        present = {program_models, install_models}
        chosen = choose_models_dir(program, install, exists=present.__contains__)
        self.assertEqual(chosen, program_models)
        fallback = choose_models_dir("", install, exists=lambda path: path == install_models)
        self.assertEqual(fallback, install_models)

    def test_screenshot_script_saves_before_upscale(self):
        with open("proteus_mcp/ocr_region.ps1", encoding="utf-8") as handle:
            script = handle.read()
        self.assertLess(script.index("$bmp.Save($Out"), script.index("$big.Save($ocrOut"))
        self.assertIn("HighQualityBicubic", script)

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
