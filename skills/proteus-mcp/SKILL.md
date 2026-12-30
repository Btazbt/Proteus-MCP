---
name: proteus-mcp
description: Control Proteus 8 Professional EDA via MCP — inspect and edit .pdsprj schematics on disk, launch schematics, control interactive simulation (F12/Shift+Pause/Pause), search sample circuits, and run batch SPICE simulations.
---

# Proteus 8 Professional MCP Integration

Use this skill when interacting with Proteus 8 Professional (`PDS.EXE`), electronic circuit schematics, `.pdsprj` files, or running SPICE simulations.

## Quick Workflow

1. **Check Status**:
   Call `proteus_status` to see if Proteus is installed and check for any running instances or active schematic windows.

2. **Open / Launch Circuit**:
   Call `proteus_launch(project_path="path/to/circuit.pdsprj")`.
   If `project_path` is omitted, opens a blank Proteus instance.

3. **Edit the schematic file** (close the project in Proteus first; pass `project_path`):
   - `proteus_read_schematic(project_path, sheet)`
   - `proteus_create_sheet(title)` and `proteus_switch_sheet(name)` — switch selects the active sheet and can rename its title
   - `proteus_place_device(device, x, y, rotation)` — clones the device from a donor project found in the samples index
   - `proteus_edit_component(ref, new_ref, value, properties)`
   - `proteus_draw_wire(from_ref, from_pin, to_ref, to_pin)` or `points`
   - `proteus_place_terminal(kind, name, x, y)` and `proteus_place_net_label(name, wire_index)`
   - `proteus_add_note(text, x, y)`
   - `proteus_delete_component(ref)`
   - `proteus_save_project(project_path)` re-reads the file. Edits are already written.
   Treat a result without `verified: true` as a failure. A T-junction into the middle of an existing wire is not supported.

4. **Interactive Simulation Control**:
   - `proteus_start_sim`: Starts or resumes interactive simulation (sends F12).
   - `proteus_pause_sim`: Toggles pause on the simulation (sends Pause key).
   - `proteus_stop_sim`: Halts the simulation (sends Shift+Pause, then verifies the status bar).

5. **Offline Project Inspection**:
   Use `proteus_inspect_project(project_path="path/to/circuit.pdsprj")` to inspect the XML manifest, schematics, and embedded files inside the `.pdsprj` ZIP container without opening the GUI.

6. **Search Sample Circuits**:
   Use `proteus_list_samples(query="keyword")` (e.g. `query="arduino"`, `query="logic"`, `query="counter"`) to find installed example circuits.

7. **Batch SPICE Simulation**:
   Use `proteus_run_prospice(sdf_path="path/to/circuit.sdf")` to execute PROSPICE batch analysis directly via CLI.

8. **Close Proteus**:
   Use `proteus_close(force=False)` to send graceful close (`WM_CLOSE`), or `force=True` to terminate the process.

## Essential Rules

- On Windows, Proteus binary paths and sample locations are auto-detected via the Windows Registry (`HKLM\SOFTWARE\WOW6432Node\Labcenter Electronics\Proteus 8 Professional`).
- Custom paths can be specified via environment variables: `PROTEUS_HOME`, `PROTEUS_BIN`, or `PROTEUS_DATA`.
- Simulation key events target the active schematic capture window.
