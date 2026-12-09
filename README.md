# Proteus-MCP

[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/Btazbt/Proteus-MCP/badge)](https://scorecard.dev/viewer/?uri=github.com/Btazbt/Proteus-MCP)

MCP server that lets AI assistants drive Labcenter Proteus 8 on Windows: launch projects, run interactive VSM simulation, inspect `.pdsprj` files, and run ProSPICE.

The server speaks stdio JSON-RPC (MCP). It finds the Proteus install, focuses the schematic window, and sends the same keyboard shortcuts the VSM manual documents. There is no official Proteus API.

## Provenance

This repository continues the MIT-licensed npm package [@shfylqlby/proteus-mcp](https://www.npmjs.com/package/@shfylqlby/proteus-mcp) version 1.0.0. The original GitHub repository (`shfylqlby/Proteus-MCP`) is gone, so the tree was unpacked from the published npm tarball.

| | |
| --- | --- |
| Upstream package | `@shfylqlby/proteus-mcp@1.0.0` |
| Tarball integrity | `sha512-3KNodD5e+v0TE87i7OHZiP2uzyODH9jKh19L6IaLzszh0Y5LOkq2rWv4bgwlQ3sCr04470FI0av9ob/AIfw05Q==` |
| Import tag | [`v1.0.0-upstream`](https://github.com/Btazbt/Proteus-MCP/tree/v1.0.0-upstream) |
| Original author | shfylqlby |
| Maintainer | Brian C Thompson (@Btazbt) |
| License | MIT ([LICENSE](LICENSE)) |

Maintained by Brian C Thompson (@Btazbt); originally created by shfylqlby. Version 1.0.5 is the maintained line in this repository.

Headless reading of `.pdsprj` sheets, parts and nets follows the format notes in [Fretzzz/proteus-mcp](https://github.com/Fretzzz/proteus-mcp) (MIT, Copyright (c) 2026 Fretzzz). The Python reader in this repository is separate from that project.

## Requirements

- Windows, with an interactive desktop session (Proteus 8 is a Windows GUI application).
- Proteus 8.x. Simulation control was tested on Proteus 8.16 SP3.
- Python 3.12.
- Node.js 18 or newer, when you use the npm launcher.

`proteus_inspect_project` only reads the project zip, so that tool runs on any host that has the file.

## Install

The server uses the Python standard library. `requirements.txt` lists no third-party packages; Dependabot watches that file.

### Virtual environment

```powershell
git clone https://github.com/Btazbt/Proteus-MCP.git
cd Proteus-MCP
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m proteus_mcp
```

The process waits on stdin. That is the MCP loop.

Point clients at the virtualenv interpreter and set the working directory to the clone so `python -m proteus_mcp` can import the package.

### npm launcher

`package.json` exposes a `proteus-mcp` command. The launcher finds Python, sets `PYTHONPATH` to the package root, and runs the module.

```powershell
npm install -g .
proteus-mcp
```

The package still published on npm as `@shfylqlby/proteus-mcp@1.0.0` is the upstream snapshot tagged `v1.0.0-upstream`. Install from this repository to get 1.0.1.

### Install path overrides

The server looks up Proteus in this order:

1. `PROTEUS_HOME` or `PROTEUS_BIN`
2. The Windows registry (`HKLM` 32-bit view, then native `HKLM`, then `HKCU`) under `Labcenter Electronics\Proteus 8 Professional`
3. The usual `C:\Program Files (x86)\Labcenter Electronics\Proteus 8 Professional` paths, including `Program Files` and `D:\` variants

Samples come from `PROTEUS_DATA`, then the registry `ProgramData` value, then `C:\ProgramData\Labcenter Electronics\Proteus 8 Professional\SAMPLES`.

## MCP client configuration

Use the same stdio command in any MCP client. Two shapes are below: the virtualenv interpreter, and the npm launcher after `npm install -g .`.

### Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "proteus": {
      "command": "C:\\path\\to\\Proteus-MCP\\.venv\\Scripts\\python.exe",
      "args": ["-m", "proteus_mcp"],
      "cwd": "C:\\path\\to\\Proteus-MCP"
    }
  }
}
```

Quit Claude Desktop from the tray and start it again after saving.

### Cursor

Project `.cursor/mcp.json`, or the user MCP config:

```json
{
  "mcpServers": {
    "proteus": {
      "command": "C:\\path\\to\\Proteus-MCP\\.venv\\Scripts\\python.exe",
      "args": ["-m", "proteus_mcp"],
      "cwd": "C:\\path\\to\\Proteus-MCP"
    }
  }
}
```

npm launcher, once `proteus-mcp` is on `PATH`:

```json
{
  "mcpServers": {
    "proteus": {
      "command": "proteus-mcp"
    }
  }
}
```

Enable the server under Cursor Settings → MCP.

An agent skill ships at [`skills/proteus-mcp/SKILL.md`](skills/proteus-mcp/SKILL.md).

## Tools

Tool results are JSON objects. Failures use an `error` string.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `proteus_status` | none | `platform`, `platform_supported`, `installed`, `executable`, `prospice_cli`, `samples_dir`, `running`, `instances` (`hwnd`, `pid`, `title`) |
| `proteus_launch` | `project_path` (optional string). Omit it to open a blank Proteus. | `status` (`launched` once a window is visible, otherwise `started`), `pid`, `project`, and `active_windows` when a window appears |
| `proteus_start_sim` | none | `status` (`simulation_running` or `start_sent_not_verified`), `action` (`sent_F12`), `events_sent`, `foreground`, `state_before`, `state_after`, `status_bar`, `message_count`, `target_window` |
| `proteus_pause_sim` | none | `status` (`simulation_running`, `simulation_paused`, `simulation_stopped`, or `pause_sent_unverified`), `action` (`sent_PAUSE`), and the same verification fields as start |
| `proteus_stop_sim` | `no_fallback` (optional boolean). `true` skips the Stop-button click. | `status` is `already_stopped`, `simulation_stopped`, `stop_sent_unverified`, or `stop_failed_still_<state>`. Also `attempts`, `foreground`, `state_before`, `state_after`, `status_bar`, `message_count`, `target_window`. `already_stopped` returns the window and the status bar from before the chord. |
| `proteus_inspect_project` | `project_path` (required string) | `file_path`, `is_valid_proteus_project`, `entries`, `files` (`filename`, `file_size`, `compress_size`), `project_xml` |
| `proteus_list_samples` | `query` (optional string, matched case-insensitively against the path) | `total`, `samples` (at most 50 items: `name`, `relative_path`, `full_path`, `category`) |
| `proteus_close` | `force` (optional boolean, default `false`) | `close_sent` with `pids`, or `force_killed` with `target` `PDS.EXE` when `force` is true |
| `proteus_run_prospice` | `sdf_path` (required), `timeout_seconds` (optional, default 30) | `status` `prospice_finished`, `prospice_failed`, or `prospice_timeout`; `returncode`, truncated `stdout`/`stderr`, and `messages` split into info, warnings, errors, fatal |
| `proteus_read_project` | `project_path` (required) | sheets, components (ref, value, device, package, pins), nets, BOM, firmware paths, warnings. Does not launch Proteus |
| `proteus_wait_sim` | `state` (`running`, `paused`, or `stopped`), `timeout_seconds` (optional, default 10) | `matched` or `timed_out`, plus the status-bar fields. Does not send keys |
| `proteus_read_messages` | none | status-bar text, animation state, and the message count. Cursor x/y readouts are removed. Does not send keys |
| `proteus_probe_status_bar` | none | child-window classes plus Win32 and UI Automation text, so a hardware test can see whether the status bar is a real control or custom-drawn |
| `proteus_calibrate_clock` | `known` (optional, default `00:00:00.000000`) | learns the visible clock glyphs and merges them into the saved set. Reports which of 0-9 are still missing. Pause first |
| `proteus_collect_clock_digits` | `known` (optional), `steps` (optional) | pauses, learns, then resumes and pauses a few times to merge digits that were not on the first frame. Does not invent digits |
| `proteus_run_for` | `seconds` (required), `timeout_seconds` (optional) | starts with the F12 tool and pauses from the sim clock. `elapsed_seconds` is the pause clock minus the clock read before F12. `clock_seconds` is the absolute clock. When the clock cannot be read, the status is `paused_sim_time_unknown` |
| `proteus_screenshot` | `output_path` (optional PNG path) | `saved` and the PNG path, plus the OCR text of that capture |

`proteus_close` sends `WM_CLOSE` first. With `force: true`, `taskkill` runs only if a window is still open. `closed` means nothing remains; `close_sent_still_open` and `force_failed` mean a window is still there.

`proteus_launch` returns `launched` when a window belongs to the new process, and `started_window_not_seen` when it does not.

Stopped simulation text is `VSM debugging session has ended.` Other unrecognized status-bar text stays `unknown`.

`state_before` and `state_after` are `running`, `paused`, `stopped`, or `unknown`.

## Keyboard and status

Labcenter's VSM manual: **PAUSE pauses, SHIFT+PAUSE stops**.

| Key | Effect | Status bar | Reported state |
| --- | --- | --- | --- |
| F12 | Start or resume | `ANIMATING: <time>` | `running` |
| Pause | Pause while running. F12 resumes a paused simulation | `PAUSED: <time>` or `ANIMATING: <time>` | `paused` or `running` |
| Shift+Pause | Stop while running. A paused simulation is stopped with the Stop button | `VSM debugging session has ended.` | `stopped` |

Chords are sent with `SendInput` and scan codes. The server attaches to the Proteus UI thread (`AttachThreadInput`) before it brings the schematic forward, so the keys land in Proteus.

If Shift+Pause leaves a running simulation going, `proteus_stop_sim` clicks the Stop button on the Animation toolbar (Run, Advance, Pause, Stop). A paused simulation is stopped with that button first. The status clock is `hh:mm:ss` after `ANIMATING:` or `PAUSED:`. Simulation keys require the Schematic Capture tab; Project Notes returns `wrong_tab`.

The status bar is custom-drawn. [`proteus_mcp/ocr_region.ps1`](proteus_mcp/ocr_region.ps1) captures that rectangle, scales it up, and reads it with Windows.Media.Ocr. The server looks for the script beside `server.py`, then in the older location three directories above `server.py`. `ANIMATING` means running, `PAUSED` means paused, and any other recognized text means stopped. A leading `N Message` count is returned as `message_count`. Empty text, or a missing helper, yields `unknown`, and the tool status stays unverified (`start_sent_not_verified`, `pause_sent_unverified`, or `stop_sent_unverified`).

On Proteus 8.16 SP3 the sequence was checked against the on-screen status bar: start → `ANIMATING`, pause → `PAUSED`, resume → `ANIMATING`, stop → `VSM debugging session has ended.`, close OK.

## Troubleshooting

**Focus.** These shortcuts affect the foreground window. The server calls `AttachThreadInput` and `SetForegroundWindow`. When `foreground` is false, or the status is an unverified value, click the Proteus schematic once so Windows accepts the focus change, then call the tool again and leave that window in front until it returns. Proteus has to be open in the interactive desktop session.

**PowerShell quoting.** Inline JSON in PowerShell breaks on quotes. Write the request to a file and pipe the file. `[System.IO.File]::WriteAllText` writes UTF-8 without a BOM; a BOM in front of the JSON line makes the parser reject it.

```powershell
$json = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"proteus_launch","arguments":{"project_path":"C:\\labs\\counter.pdsprj"}}}'
[System.IO.File]::WriteAllText("$pwd\call.json", $json)
Get-Content -Raw .\call.json | python -m proteus_mcp
```

**Proteus not found.** Set `PROTEUS_HOME` to the folder that contains `BIN\PDS.EXE`. Set `PROTEUS_DATA` when the sample library lives somewhere else.

**OCR helper missing.** Keep `ocr_region.ps1` next to `proteus_mcp/server.py`. The npm package `files` list includes `proteus_mcp/*.ps1`, so a pack of this repository ships the helper.

## Known issues

- **run_for overshoots short durations** ([#5](https://github.com/Btazbt/Proteus-MCP/issues/5)). On Proteus 8.16 hardware, `run_for 2` reliably runs about 2.15 s, `run_for 5` about 5.10 s, and `run_for 0.5` about 1.55 s. The pause lead setting (`plan_lead_seconds`) currently has no measurable effect. Likely cause: the OCR start-verification runs before polling begins. Workaround: read the clock after `run_for` and use the actual elapsed time, and avoid targets under about 1.5 s.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## Security

See [SECURITY.md](SECURITY.md). Report vulnerabilities through the Security tab → Report a vulnerability.

## License

MIT. Copyright (c) 2026 Shofiyul Qalby. Copyright (c) 2026 Brian C Thompson. See [LICENSE](LICENSE).

The `.pdsprj` record layout used by `proteus_read_project` is credited to Fretzzz, Copyright (c) 2026 Fretzzz, MIT, https://github.com/Fretzzz/proteus-mcp.

Maintained by Brian C Thompson (@Btazbt); originally created by shfylqlby.
