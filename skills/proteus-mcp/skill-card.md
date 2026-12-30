## Description: <br>
Control Proteus 8 Professional EDA via MCP — inspect .pdsprj projects, launch schematics, edit an open ISIS schematic, control interactive simulation (F12/Shift+Pause/Pause), search sample circuits, and run batch SPICE simulations. <br>

This skill is ready for commercial/non-commercial use. <br>

## Publisher: <br>
[shfylqlby](https://github.com/shfylqlby) <br>

## Use Case: <br>
Electronic engineers, students, and educators use this skill to allow AI agents (Claude Code, Hermes Agent, OpenCode, Cline, Cursor, Antigravity, Codex) to programmatically interact with Proteus 8 Professional EDA. It enables autonomous circuit inspection, launching designs, running interactive simulation, and executing batch SPICE netlists. <br>

### Deployment Geography for Use: <br>
Global <br>

## Known Risks and Mitigations: <br>
Risk: Sending keyboard simulation events (F12 / Pause) focuses the Proteus window and simulates keystrokes. <br>
Mitigation: The skill brings the target schematic window to the foreground before dispatching virtual keys. <br>

## Reference(s): <br>
- [Proteus-MCP Repository](https://github.com/shfylqlby/Proteus-MCP) <br>

## Skill Output: <br>
**Output Type(s):** [json, text] <br>
**Output Format:** [JSON response from Proteus MCP tools] <br>

## Skill Version(s): <br>
1.0.1 <br>
