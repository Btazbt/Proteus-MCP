# Changelog

## 1.1.0

### Fixed

- Component values stay beside their own body. Diode refs clear the symbol body. A net label on a bent wire follows the longest straight segment and sits 127000 off that segment. `proteus_place_net_label` returns the same stable wire id as `proteus_read_schematic`.

### Added

- `proteus_set_footprint` sets a component `PACKAGE` property.
- `proteus_pcb_suggest_layout` returns an offline placement and routing plan.
- `proteus_pcb_auto_place` and `proteus_pcb_auto_route` drive the PCB Layout menus and dialogs. They are hardware-tested-pending.
- `ROOT.LYT` stays preserved verbatim and is not decoded.

## 1.0.6

### Changed

- Schematic editing writes the `.pdsprj` file directly. The GUI-click implementations of the editing tools are removed. `proteus_launch`, simulation, screenshot, and close still drive the Proteus window.
- `proteus_switch_sheet` selects the active sheet for later edits and can rename the sheet title in `ROOT.CDB`.
- Edits refuse a project that looks open in Proteus unless `force` is true, write a dated backup before the first edit, replace the file atomically, and re-parse it before returning `verified: true`.
- `proteus_place_device` clones a placed device from a donor project. The donor index scans the Proteus samples folder and `PROTEUS_DONORS`.

### Added

- `proteus_read_schematic` returns sheets, components, wires, nets, terminals, labels, and notes.
- `proteus_mcp/pdsprj_format.py` and [`docs/PDSPRJ_FORMAT.md`](docs/PDSPRJ_FORMAT.md). Format notes are credited to Fretzzz/proteus-mcp and Xedygen/proteus-mcp (both MIT). maneeshacooray/proteus-veiwer was a read-only reference.
- Known gaps: no T-junction split of an existing wire; a part needs a donor that already places it; `0x28` graph records and legacy `0x00` probe records are kept verbatim; a new sheet has no border.

### Fixed

Hardware test of `18c7697` on Proteus 8.16:

- Edits that change schematic objects are refused on CDB versions before 7, and on older `PROJECT.XML` releases. Those writes previously reported `verified: true` and then crashed Proteus. Sheet title changes remain allowed.
- Pin strings match pin name or number. JSON integers are zero-based indexes. Wire verification checks the requested pins, not merely the two components.
- `proteus_launch` returns an error for Fatal Error, Internal Exception, and crash-report dialogs.
- Omitting `value` keeps the donor value. Component, terminal, and net labels are placed outside the rotated symbol or wire.
- A missing donor device lists the closest donor devices. `substitute: true` places the first suggestion.
- The active sheet is saved per project. `proteus_draw_wire` returns the wire id that `proteus_read_schematic` reports. `proteus_create_sheet` stores both `name` and `title`, and leaves the root sheet unchanged.
- Component labels sit outside the rotated symbol body, with room for the text width. Net labels sit half a grid off the wire. `proteus_place_terminal` returns the saved wire id. BAT85 suggestions prefer Schottky diodes and omit unrelated parts such as AT89C51.
- Diode label collision uses the symbol graphics box and a character width of 0.6 times the font height. Colliding labels are stacked above and below the body. Net labels are stored 127000 above the wire. Wire ids are hashes of endpoints and connections, so a later edit does not renumber them.
- Schematic editing tools: `proteus_create_sheet`, `proteus_switch_sheet`, `proteus_place_device`, `proteus_edit_component`, `proteus_draw_wire`, `proteus_place_terminal`, `proteus_place_net_label`, `proteus_add_note`, `proteus_save_project`, and `proteus_delete_component`.

### Fixed

Earlier GUI-click attempts on Proteus 8.16 SP3, now replaced by the file writer:

- Schematic mouse clicks reuse the server `SendInput` structures. A second `INPUT` class no longer breaks `send_mouse_click`.
- Save clicks OK on the 8.16 format prompt and does not tick Remember my decision.
- Sheet create and switch are confirmed from the status bar `Name - Title`. The file sheet ids `CCT000` and `CCT001` are not treated as the user-facing names. Properties are applied only after New Sheet has changed the current sheet.
- Find/Edit Component does not treat control 257 as the reference when `WM_GETTEXT` returns junk.
- Terminals, wire labels, and notes enter the mode from Edit > Mode or the left mode toolbar.
- Cursor coordinates are read from the bottom-right status display, including OCR text that dropped the `x:` label.
- `proteus_create_sheet` fails if the root sheet name in `ROOT.CDB` changes. It waits until the status bar shows a different sheet before editing properties.
- Pick Devices focuses the keyword box, replaces the text, and checks the read-back before choosing a result. OK is clicked with the mouse when the Qt dialog ignores `BM_CLICK`.
- Component edit types into the focused field. Delete selects the centred component before sending Delete.
- Terminals Mode is also opened by scanning the left mode toolbar until the selector lists `GROUND`.
- Cursor OCR falls back to the full window, and the parser accepts `+100.0 y: +0.0`.
- Sheet status parsing accepts `ROOT | \x07 Root 1`. Pick Devices ignores the window title, so `RES` is not confused with `Proteus`. The object selector skips a list that only holds the project name.
- Schematic clicks use per-monitor DPI awareness and the canvas child rectangle. `PROTEUS_MCP_DEBUG=1` writes a screenshot and control dump to `%TEMP%\\proteus_mcp_debug` on failure.
- Sheet status and cursor coordinates are OCR'd from the owner-drawn status panes. The device list is the ListBox inside the DEVICES or TERMINALS panel. Canvas clicks use SendInput. Debug dumps reuse the prepared Proteus window and record the child tree, click points, and DPI.

## 1.0.5

### Fixed

Hardware retest of `86186d7` on Proteus 8.16:

- A template clock is joined to the status text only after cursor fields are stripped from the OCR line, and `clock_seconds` is taken from the template itself. `y: | 00:01:19` is no longer read as a cursor coordinate.
- A later calibration merges new glyphs into the saved set instead of replacing it, and reports which of `0-9` are still missing. A template match below 0.92 is unreadable, so a missing digit cannot be reported as a neighbouring one. `proteus_collect_clock_digits` pauses, learns, and repeats a few short runs to fill the set. It does not invent digits.
- `proteus_run_for` reads the clock before F12 and polls it during the run. It pauses when the sim advance reaches `seconds` minus the learned pause latency. `elapsed_seconds` is that advance, rounded to 3 decimals. `clock_seconds` stays the absolute value. The lead grows by the sim-time error, including past 0.5 s, and is written to the pause-lead file after every clocked run.
- A template clock is combined with an OCR read of the status bar, so `PAUSED`/`ANIMATING` and the message count are still present for pause verification.
- Clock calibration no longer succeeds on a crop that still contains `PAUSED:`. The digit crop starts 149 px in (168 px for `ANIMATING:`). Leftover label ink to the left of the first digit-sized run is dropped. A glued run is split into `round(width/pitch)` equal pieces, with the pitch measured from the run widths (6 px on 8.16), so `00` is two digits and `700000` is six. Calibration still fails unless the glyph count matches the known text and every glyph has a plausible width, and it does not save templates when it fails. It also requires the simulation to be paused. Saved templates are version 2; an older file in `%TEMP%` is ignored.
- `+1200.0 y:` and a bare `+1200.0` after the session-ended line are removed from the status text.
- `proteus_run_for` uses `clock_seconds` for the pause and for `elapsed_seconds` when a clock is read. Without one, the status is `paused_sim_time_unknown`, `elapsed_seconds` is null, and the fallback waits `target / 0.78` wall seconds instead of stopping a lead early. A sim/wall rate measured from clock readings replaces that 0.78 default.
- `proteus_pause_sim` returns `simulation_paused`. A stop from the running state waits and reads the status bar once more before clicking the Stop button.

### Known issues

- `proteus_run_for` still overshoots short durations on Proteus 8.16, and `plan_lead_seconds` does not change the result. See [#5](https://github.com/Btazbt/Proteus-MCP/issues/5).

## 1.0.4

### Fixed

Hardware retest of 1.0.3 on Proteus 8.16 SP3:

- Follow-up on the family-PC retest of `519386d`: clock crops have blank rows, then a solid line, then faint junk along the bottom. Segmentation clears every full-width line and drops components that touch the top or bottom once the digits sit in between. The bitmap threshold is Otsu against the corner background. `proteus_calibrate_clock` still reports `rows_trimmed`. A clockless `proteus_run_for` pauses `0.8 s` early, and a real clock after the pause nudges that lead for the next run. `elapsed_seconds` is the sim clock, or the wall time when the pause key was sent. `wall_seconds` is how long the call took, including the status read after the sim stopped. Bare coordinates such as `+3700.0` are removed with the `x:` / `y:` labels. The pointer is moved into the schematic before each status read so a Devices tooltip does not replace the bar. `proteus_launch` waits up to 20 s and accepts a Proteus window that was not open before the launch.
- The simulation clock is read from the status bar without OCR when Proteus exposes it: a Win32 status control (`SB_GETTEXT`) first, then UI Automation. `proteus_probe_status_bar` dumps child-window classes and every text those methods return, and says when the bar is custom-drawn. If neither returns text, the clock crop is segmented into glyphs and matched to templates from `proteus_calibrate_clock` (default frame `00:00:00.000000`). Windows OCR is only the last resort. The parser requires `hh:mm:ss.ffffff` (a colon, or OCR's dotted `HH.MM SS.ffffff` with the fields kept apart). `PAUSED. CO.CO 03.CCCCCO` is 3.0. `PAUSED: CO.CO 02 50 nnnn` and a bare `450000` are rejected, including the old join that turned `00.00 03.000000` into `0.0003`. A reading that jumps backwards is dropped. `proteus_run_for` coasts to about 87% of the target, then pauses at the target minus the measured pause latency and reports `pause_latency_seconds`. With no clock it uses wall time and sets `elapsed_source` to `wall_clock_approximate`. Cursor `x:` / `y:` fields are removed from `status_bar`, `ocr_text`, and `proteus_read_messages`.
- Unannotated parts whose device name is plain `RES`, `SWITCH`, or `$IDC VOLTMETER` keep a ref of `{device}#{object_index}`. Only an empty or non-printable device is dropped.
- `proteus_screenshot` no longer crashes when PowerShell returns no stdout (`PYTHONUTF8=1`).
- `proteus_launch` returns `blocked_by_dialog` when the only window is Labcenter's report-upload prompt. `dismiss_dialogs` clicks No and does not tick Don't ask again.
- `proteus_start_sim` selects the Schematic Capture tab by default (`auto_switch`). On Proteus 8.16 the document strip is the untitled `LX_APPLN_DClkNoDC` control; the first tab is about 80 px from its left edge. `wrong_tab` remains when that click does not change the view.
- `proteus_close` returns `blocked_by_dialog` when a known Labcenter modal is up, instead of `close_sent_still_open`.
- `proteus_run_prospice` `timeout_seconds` is configurable. A timeout returns the log tail and taskkill's the process tree (`/T`).

## 1.0.3

### Fixed

Hardware test on Proteus 8.16 SP3:

- The status-bar crop starts at the right edge of the Animation `ToolbarWindow32` (about x=346), so the `N Message(s)` counter is in the image.
- Simulation time is the `hh:mm:ss` clock after `ANIMATING:` or `PAUSED:`. CPU load and cursor coordinates are ignored. `proteus_run_for` compares that clock with the requested seconds.
- `proteus_pause_sim` sends Pause while running and F12 while paused. A successful resume returns `resumed`.
- From the paused state, `proteus_stop_sim` clicks the Stop button before Shift+Pause.
- Simulation keys check the document tab. Project Notes returns `wrong_tab` unless the Schematic Capture tab can be selected.
- Components with no reference are dropped. CDB pin lookup skips indexes outside 0..65535 and ignores `OverflowError`.
- Parts whose instance is only in the device name (`RES#63`, `SWITCH#2`, `$IVOLTMETER#1`) are kept. `TERMINAL LABEL` text names the net (`110AC+`, `110AC-`, `110VAC_In`).
- `ocr_region.ps1` writes the requested PNG at 1x and OCRs a temporary 3x copy.
- ProSPICE `MODELS` prefers `ProgramData\\...\\MODELS` and falls back to `<install>\\DATA\\MODELS`. `#X:` log lines are fatal. Exit code 0 with no new results file reports `no results were produced`.

## 1.0.2

### Fixed

- `proteus_close` sends `WM_CLOSE` first. `taskkill` runs only when `force` is true and a window is still open, and the status is `force_failed` when a process remains.
- Status-bar text counts as stopped only when it says the debugging session has ended, or the word STOPPED. Other OCR text stays `unknown`, so a misread is not reported as a successful stop. `ANIMATING` and `PAUSED` are unchanged.
- Tool results that contain `error` set MCP `isError`. A JSON arguments string is accepted. A UTF-8 BOM is stripped. A bad JSON line tells the caller to pass the request from a file.
- `proteus_launch` reports `launched` only when a window belongs to the new process.
- `proteus_inspect_project` treats a zip as a Proteus project when `ROOT.DSN` or `PROJECT.XML` is present, and adds sheet and component counts.
- `proteus_list_samples` reports when the 50-item page is truncated.
- `proteus_run_prospice` reports `prospice_failed` when the log contains `#E` or `#F`, and `prospice_timeout` when the process exceeds the limit.
- Window handles are stored as integers so status and launch results can be serialized.

### Added

- `proteus_read_project` reads sheets, parts, nets and a BOM from a `.pdsprj` file without launching Proteus. The record layout follows the MIT notes in [Fretzzz/proteus-mcp](https://github.com/Fretzzz/proteus-mcp) (`docs/FORMAT.md`, Copyright (c) 2026 Fretzzz). This is a separate Python reader.
- `proteus_wait_sim`, `proteus_read_messages`, `proteus_screenshot`, and `proteus_run_for`. `proteus_run_for` calls the existing F12 and Pause tools.

Graph files (the undocumented LISA partition) are not decoded. Sheet switching, PDF export, and editing the simulation timestep are not guessed from unverified shortcuts.

## 1.0.1

### Fixed

`proteus_stop_sim` reported `simulation_stopped` without stopping the simulation. It sent Shift+F12 through `keybd_event` and left the scan code at 0. Proteus stops on Shift+Pause. Labcenter's VSM manual: PAUSE pauses, SHIFT+PAUSE stops.

Stop now sends Shift+Pause with `SendInput` and scan codes, brings the Proteus window forward with `AttachThreadInput`, and clicks the Animation toolbar Stop button when the chord does not stop the session. The status bar is read with Windows OCR (`proteus_mcp/ocr_region.ps1`). Status values are `simulation_stopped`, `already_stopped`, `stop_sent_unverified`, or `stop_failed_still_<state>`.

### Verified

On Proteus 8.16 SP3: start → `ANIMATING`, pause → `PAUSED`, resume → `ANIMATING`, stop → `VSM debugging session has ended.`, close OK.

## 1.0.0

Imported from the npm package `@shfylqlby/proteus-mcp@1.0.0`. That tree is the commit tagged `v1.0.0-upstream`.
