# Changelog

## 1.0.1

### Fixed

`proteus_stop_sim` reported `simulation_stopped` without stopping the simulation. It sent Shift+F12 through `keybd_event` and left the scan code at 0. Proteus stops on Shift+Pause. Labcenter's VSM manual: PAUSE pauses, SHIFT+PAUSE stops.

Stop now sends Shift+Pause with `SendInput` and scan codes, brings the Proteus window forward with `AttachThreadInput`, and clicks the Animation toolbar Stop button when the chord does not stop the session. The status bar is read with Windows OCR (`proteus_mcp/ocr_region.ps1`). Status values are `simulation_stopped`, `already_stopped`, `stop_sent_unverified`, or `stop_failed_still_<state>`.

### Verified

On Proteus 8.16 SP3: start → `ANIMATING`, pause → `PAUSED`, resume → `ANIMATING`, stop → `VSM debugging session has ended.`, close OK.

## 1.0.0

Imported from the npm package `@shfylqlby/proteus-mcp@1.0.0`. That tree is the commit tagged `v1.0.0-upstream`.
