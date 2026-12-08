---
name: proteus-mcp
description: Control Proteus 8 Professional EDA via MCP — inspect .pdsprj projects, launch schematics, control interactive simulation (F12/Shift+Pause/Pause), search sample circuits, and run batch SPICE simulations.
---

# Proteus 8 Professional MCP Integration

Use this skill when interacting with Proteus 8 Professional (`PDS.EXE`), electronic circuit schematics, `.pdsprj` files, or running SPICE simulations.

## Quick Workflow

1. **Check Status**:
   Call `proteus_status` to see if Proteus is installed and check for any running instances or active schematic windows.

2. **Open / Launch Circuit**:
   Call `proteus_launch(project_path="path/to/circuit.pdsprj")`.
   If `project_path` is omitted, opens a blank Proteus instance.

3. **Interactive Simulation Control**:
   - `proteus_start_sim`: Starts or resumes interactive simulation (sends F12).
   - `proteus_pause_sim`: Toggles pause on the simulation (sends Pause key).
   - `proteus_stop_sim`: Halts the simulation (sends Shift+Pause, then verifies the status bar).

4. **Offline Project Inspection**:
   Use `proteus_inspect_project(project_path="path/to/circuit.pdsprj")` to inspect the XML manifest, schematics, and embedded files inside the `.pdsprj` ZIP container without opening the GUI.

5. **Search Sample Circuits**:
   Use `proteus_list_samples(query="keyword")` (e.g. `query="arduino"`, `query="logic"`, `query="counter"`) to find installed example circuits.

6. **Batch SPICE Simulation**:
   Use `proteus_run_prospice(sdf_path="path/to/circuit.sdf")` to execute PROSPICE batch analysis directly via CLI.

7. **Close Proteus**:
   Use `proteus_close(force=False)` to send graceful close (`WM_CLOSE`), or `force=True` to terminate the process.

## Essential Rules

- On Windows, Proteus binary paths and sample locations are auto-detected via the Windows Registry (`HKLM\SOFTWARE\WOW6432Node\Labcenter Electronics\Proteus 8 Professional`).
- Custom paths can be specified via environment variables: `PROTEUS_HOME`, `PROTEUS_BIN`, or `PROTEUS_DATA`.
- Simulation key events target the active schematic capture window.
