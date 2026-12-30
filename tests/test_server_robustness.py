"""Checks that do not need Windows or Proteus."""

import json
import os
import unittest

from proteus_mcp.clock_read import (
    accept_monotonic,
    combine_status_text,
    calibrate_templates,
    digit_origin,
    glyph_width_ok,
    match_glyph,
    merge_templates,
    missing_digits,
    read_clock_glyphs,
    reset_clock_monotonic,
    run_control,
    run_elapsed,
    _column_runs,
    segment_glyphs,
    templates_valid,
    step_remainder,
    strip_cursor_fields,
    trim_solid_borders,
    update_plan_lead,
    wall_pause_due,
)
from proteus_mcp.server import (
    _elapsed_seconds,
    _output_text,
    blocking_dialog_title,
    crash_dialog_title,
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
        self.assertIsNone(_elapsed_seconds("03.400000"))
        self.assertIsNone(_elapsed_seconds("450000"))
        self.assertIsNone(_elapsed_seconds("ANIMATING: 450000 {CPU load"))
        self.assertAlmostEqual(_elapsed_seconds("PAUSED. CO.CO 03.CCCCCO"), 3.0)
        self.assertNotEqual(_elapsed_seconds("PAUSED. CO.CO 03.CCCCCO"), 0.0003)
        self.assertIsNone(_elapsed_seconds("PAUSED: CO.CO 02 50 nnnn"))
        self.assertIsNone(_elapsed_seconds("00.0003.000000"))
        self.assertLess(_elapsed_seconds("ANIMATING: 00:00:01.65"), 2)
        self.assertEqual(run_for_elapsed(None, 2.0, 2), (None, None))
        self.assertEqual(run_for_elapsed(None, 2.6, 2), (None, "sim_time_unknown"))
        self.assertEqual(run_for_elapsed(None, 1.0, 2), (None, None))
        self.assertTrue(wall_pause_due(1.4, 2, 0.6))
        self.assertFalse(wall_pause_due(1.2, 2, 0.6))
        self.assertEqual(run_for_elapsed(1.65, 17, 2)[1], None)
        self.assertEqual(run_for_elapsed(29.9, 2, 2), (29.9, "clock"))
        paused = clock_field_rect(350, 700, 900, 724, "PAUSED: 00:00:03.400000")
        animating = clock_field_rect(350, 700, 900, 724, "ANIMATING:")
        self.assertEqual(paused[0], 350 + 149)
        self.assertEqual(animating[0], 350 + 168)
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
        self.assertEqual(crash_dialog_title(["Fatal Error"]), "Fatal Error")
        self.assertIn("Internal Exception", crash_dialog_title([
            "Internal Exception: access violation in module VGDVC.DLL",
        ]))
        self.assertIsNone(crash_dialog_title(["Schematic Capture"]))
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
        self.assertEqual(pause_plan("running")["success"], "simulation_paused")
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

    def test_cursor_fields_are_stripped(self):
        raw = "0 2 Message(s) | PAUSED: 00:00:03.000000 | x: | -800.0 y: | +4100.0"
        cleaned = strip_cursor_fields(raw)
        self.assertNotIn("x:", cleaned.lower())
        self.assertNotIn("-800.0", cleaned)
        self.assertIn("PAUSED: 00:00:03.000000", cleaned)
        self.assertAlmostEqual(_elapsed_seconds(cleaned), 3.0)
        self.assertEqual(strip_cursor_fields("PAUSED: 00:00:02.000000 y:"), "PAUSED: 00:00:02.000000")
        self.assertEqual(strip_cursor_fields("0 2 Message(s) | ANIMATING: 00:00:01.00 | y:"), "0 2 Message(s) | ANIMATING: 00:00:01.00")
        self.assertFalse(strip_cursor_fields("ANIMATING: 00:00:01.00 | x:").endswith("x:"))
        leaked = "PAUSED: 00:00:02.150000 | +3700.0 | 4200.0"
        self.assertEqual(strip_cursor_fields(leaked), "PAUSED: 00:00:02.150000")
        self.assertNotIn("3700", strip_cursor_fields(leaked))
        self.assertNotIn("4200", strip_cursor_fields(leaked))
        paused_text = "0 2 Message(s) | PAUSED: 00:00:03.700000 | +1200.0 y:"
        self.assertEqual(
            strip_cursor_fields(paused_text),
            "0 2 Message(s) | PAUSED: 00:00:03.700000",
        )
        ended = "VSM debugging session has ended. | +1200.0"
        self.assertEqual(strip_cursor_fields(ended), "VSM debugging session has ended.")
        self.assertNotIn("1200", strip_cursor_fields(paused_text))
        self.assertNotIn("1200", strip_cursor_fields(ended))
        ocr = "0 2 Message(s) | PAUSED: | +1200.0 y:"
        clock = "00:01:19.750000"
        merged = combine_status_text(ocr, clock)
        self.assertEqual(merged, "0 2 Message(s) | PAUSED: 00:01:19.750000")
        self.assertNotIn("1200", merged)
        self.assertNotIn("y:", merged.lower())
        self.assertAlmostEqual(_elapsed_seconds(clock), 79.75)
        self.assertAlmostEqual(_elapsed_seconds(merged), 79.75)
        poisoned = strip_cursor_fields(ocr + " | " + clock)
        self.assertIn("00:01:19.750000", poisoned)

    def test_run_control_coasts_then_pauses_on_the_clock(self):
        self.assertEqual(run_control(None, 10, 0.3), "no_clock")
        self.assertEqual(run_control(1.0, 10, 0.3), "coast")
        self.assertEqual(run_control(9.0, 10, 0.3), "poll")
        self.assertEqual(run_control(9.8, 10, 0.3), "pause")
        self.assertEqual(step_remainder(None, 2, 0.6), "hold")
        self.assertEqual(step_remainder(1.2, 2, 0.6), "resume")
        self.assertEqual(step_remainder(1.5, 2, 0.6), "hold")
        self.assertAlmostEqual(update_plan_lead(0.2, 2.15, 2.0), 0.35)
        self.assertAlmostEqual(update_plan_lead(0.45, 2.25, 2.0), 0.70)
        self.assertEqual(update_plan_lead(0.5, 5.9, 2.0), 0.5)
        self.assertEqual(update_plan_lead(0.2, None, 2.0), 0.2)
        lead = 0.2
        key_latency = 0.25
        for _ in range(8):
            landed = (2.0 - lead) + key_latency
            lead = update_plan_lead(lead, landed, 2.0)
        self.assertAlmostEqual(lead, key_latency, delta=0.02)
        self.assertAlmostEqual((2.0 - lead) + key_latency, 2.0, delta=0.1)
        self.assertAlmostEqual(run_elapsed(3.75, 5.90), 2.15)
        self.assertIsNone(run_elapsed(None, 5.90))

    def test_clock_reading_must_stay_monotonic(self):
        reset_clock_monotonic()
        self.assertEqual(accept_monotonic(1.0), 1.0)
        self.assertIsNone(accept_monotonic(0.4))
        self.assertEqual(accept_monotonic(0.1), 0.1)

    def test_glyph_calibration_reads_the_known_clock(self):
        font = {
            "0": ["111", "101", "101", "111"],
            ":": ["010", "000", "010", "000"],
            ".": ["000", "000", "000", "010"],
        }
        gap = "0"
        rows = [""] * 4
        for char in "00:00:00.000000":
            glyph = font[char]
            for y, row in enumerate(rows):
                rows[y] = row + gap + glyph[y]
        rows = [row[1:] for row in rows]
        templates, info = calibrate_templates(rows, "00:00:00.000000")
        self.assertEqual(info["rows_trimmed"], 0)
        self.assertEqual(sorted(templates), [".", "0", ":"])
        self.assertEqual(read_clock_glyphs(rows, templates), 0.0)
        self.assertIsNone(calibrate_templates(rows, "00:00:01")[0])
        banded = [row + "00" for row in rows]
        banded.append("1" * len(banded[0]))
        banded.append("1" * len(banded[0]))
        self.assertEqual(len(_column_runs(banded)), 1)
        trimmed, rows_trimmed, _cols = trim_solid_borders(banded)
        self.assertEqual(rows_trimmed, 2)
        self.assertGreater(len(segment_glyphs(trimmed, trim=False)), 1)
        learned, border_info = calibrate_templates(banded, "00:00:00.000000")
        self.assertEqual(border_info["rows_trimmed"], 2)
        self.assertEqual(read_clock_glyphs(banded, learned), 0.0)
        width = len(rows[0])
        blank = "0" * width
        solid = "1" * width
        junk = []
        for shift in range(6):
            pattern = ["0"] * width
            for x in range(shift % 4, width, 4):
                pattern[x] = "1"
            junk.append("".join(pattern))
        laid_out = [blank, blank, blank, solid] + rows + [blank] + junk
        self.assertEqual(len(_column_runs(laid_out)), 1)
        opened, opened_rows, _opened_cols = trim_solid_borders(laid_out)
        self.assertGreaterEqual(opened_rows, 4)
        self.assertGreater(len(segment_glyphs(opened, trim=False)), 1)
        learned_layout, layout_info = calibrate_templates(laid_out, "00:00:00.000000")
        self.assertGreater(layout_info["rows_trimmed"], 0)
        self.assertIsNotNone(learned_layout)

    def test_stray_bridge_splits_a_glued_digit_pair(self):
        left = ["111111", "100001", "100001", "111111"]
        right = ["111111", "100001", "100001", "111111"]
        rows = []
        for y in range(4):
            bridge = "1" if y == 0 else "0"
            rows.append(left[y] + bridge + right[y])
        self.assertEqual(len(segment_glyphs(rows, trim=False)), 2)
        self.assertTrue(all(glyph_width_ok("0", glyph) for glyph in segment_glyphs(rows, trim=False)))
        label = ("1" * 24) + "00" + "1" + "000" + "111111"
        found = digit_origin([label, label, "0" * len(label), label])
        self.assertEqual(found, 30)
        self.assertEqual(digit_origin(["1" + "000" + "111111"]), 4)
        wide = ["1" * 12] * 4
        self.assertIsNone(calibrate_templates(wide, "0")[0])
        self.assertFalse(templates_valid({"0": ["111111111111"] * 4}))
        self.assertFalse(templates_valid({"0": ["111111"] * 4}))
        # Proteus 8.16 crop at 00:00:03.700000: leftover label ink, then
        # 12 px pairs, 1 px marks, and a 36 px '700000'. Pitch is 6.
        spans = [(0, 2), (5, 5), (10, 21), (23, 23), (25, 36), (38, 38), (40, 51), (53, 53), (55, 90)]
        width = spans[-1][1] + 1 + 50
        rows = []
        for _y in range(4):
            row = ["0"] * width
            for start, end in spans:
                for x in range(start, end + 1):
                    row[x] = "1"
            rows.append("".join(row))
        glyphs = segment_glyphs(rows, trim=False)
        self.assertEqual([len(glyph[0]) for glyph in glyphs], [6, 6, 1, 6, 6, 1, 6, 6, 1, 6, 6, 6, 6, 6, 6])
        learned, info = calibrate_templates(rows, "00:00:03.700000")
        self.assertEqual(info["glyph_count"], 15)
        self.assertIsNotNone(learned)
        kept = merge_templates({"3": ["111"], "7": ["101"]}, {"1": ["010"], "0": ["111"]})
        self.assertEqual(kept["3"], ["111"])
        self.assertEqual(kept["7"], ["101"])
        self.assertIn("1", kept)
        self.assertEqual(missing_digits(kept), ["2", "4", "5", "6", "8", "9"])
        zero = ["111", "101", "101", "111"]
        other = ["010", "010", "010", "010"]
        self.assertEqual(match_glyph(zero, {"0": zero}), "0")
        self.assertIsNone(match_glyph(other, {"0": zero}))
        combined = "0 2 Message(s) | PAUSED: | 00:00:03.750000"
        self.assertEqual(classify_status_bar(combined)[0], "paused")
        self.assertEqual(classify_status_bar(combined)[1], 2)

    def test_start_pause_stop_chords_unchanged(self):
        with open("proteus_mcp/server.py", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("send_chord([], VK_F12)", source)
        self.assertIn("send_chord([VK_LSHIFT], VK_PAUSE)", source)
        self.assertIn("send_chord([], VK_PAUSE)", source)


if __name__ == "__main__":
    unittest.main()
