#!/usr/bin/env python3
"""
Proteus 8 Professional MCP Server (Model Context Protocol)
Connects AI agents and harnesses (Claude Code, OpenCode, Cline, Cursor, Antigravity, Codex)
to Proteus EDA for circuit simulation, project management, and automated testing.
"""

import os
import sys
import json
import time
import zipfile
import subprocess
import platform
from pathlib import Path

IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes
    try:
        import winreg
    except ImportError:
        winreg = None

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    # Win32 Virtual Key Codes and Constants
    VK_SHIFT = 0x10
    VK_PAUSE = 0x13
    VK_SPACE = 0x20
    VK_F12 = 0x7B
    KEYEVENTF_KEYUP = 0x0002
    WM_CLOSE = 0x0010
    SW_RESTORE = 9
else:
    user32 = None
    kernel32 = None
    WNDENUMPROC = None


def resolve_proteus_paths():
    """Detect Proteus 8 installation path and ProgramData samples directory."""
    install_path = os.environ.get("PROTEUS_HOME") or os.environ.get("PROTEUS_BIN")
    program_data = os.environ.get("PROTEUS_DATA")

    # 1. Try Windows Registry
    if IS_WINDOWS and winreg and not install_path:
        registry_keys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Labcenter Electronics\Proteus 8 Professional"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Labcenter Electronics\Proteus 8 Professional"),
            (winreg.HKEY_CURRENT_USER, r"Software\Labcenter Electronics\Proteus 8 Professional"),
        ]
        for root, subkey in registry_keys:
            try:
                with winreg.OpenKey(root, subkey) as k:
                    if not install_path:
                        try:
                            val, _ = winreg.QueryValueEx(k, "Path")
                            if val and os.path.exists(val):
                                install_path = val
                        except Exception:
                            pass
                    if not program_data:
                        try:
                            val, _ = winreg.QueryValueEx(k, "ProgramData")
                            if val and os.path.exists(val):
                                program_data = val
                        except Exception:
                            pass
            except Exception:
                pass

    # 2. Try Standard Known Locations
    if not install_path:
        candidates = [
            r"C:\Program Files (x86)\Labcenter Electronics\Proteus 8 Professional",
            r"C:\Program Files\Labcenter Electronics\Proteus 8 Professional",
            r"D:\Program Files (x86)\Labcenter Electronics\Proteus 8 Professional",
            r"D:\Program Files\Labcenter Electronics\Proteus 8 Professional",
        ]
        for c in candidates:
            if os.path.exists(os.path.join(c, "BIN", "PDS.EXE")):
                install_path = c
                break

    # Determine PDS.EXE and PROSPICE.EXE
    pds_exe = ""
    prospice_exe = ""
    if install_path:
        bin_dir = install_path if os.path.basename(install_path.rstrip(r"\/")).upper() == "BIN" else os.path.join(install_path, "BIN")
        cand_pds = os.path.join(bin_dir, "PDS.EXE")
        cand_spice = os.path.join(bin_dir, "PROSPICE.EXE")
        if os.path.exists(cand_pds):
            pds_exe = cand_pds
        if os.path.exists(cand_spice):
            prospice_exe = cand_spice

    # Determine Samples directory
    samples_dir = ""
    if program_data:
        cand_samples = os.path.join(program_data, "SAMPLES")
        if os.path.exists(cand_samples):
            samples_dir = cand_samples

    if not samples_dir:
        cand_samples = r"C:\ProgramData\Labcenter Electronics\Proteus 8 Professional\SAMPLES"
        if os.path.exists(cand_samples):
            samples_dir = cand_samples

    return {
        "install_path": install_path or "",
        "pds_exe": pds_exe,
        "prospice_exe": prospice_exe,
        "samples_dir": samples_dir,
    }


PATHS = resolve_proteus_paths()


def process_name(pid):
    """Read process executable name without requiring a third-party package."""
    if not IS_WINDOWS or not kernel32:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return os.path.basename(buffer.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def find_proteus_windows():
    """Find all running Proteus windows with their HWND, PID, and title."""
    if not IS_WINDOWS or not user32:
        return []

    results = []

    def enum_cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                matched = process_name(pid.value) in ("pds.exe", "isis.exe", "ares.exe")

                if matched:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buff, length + 1)
                    title = buff.value
                    results.append({"hwnd": hwnd, "pid": pid.value, "title": title})
        return True

    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return results


def focus_proteus():
    """Bring the primary active Proteus window to the foreground."""
    wins = find_proteus_windows()
    if not wins:
        return None

    # Prioritize schematic capture or pcb layout if open
    target = wins[0]
    for w in wins:
        t_low = w["title"].lower()
        if "schematic capture" in t_low or "pcb layout" in t_low:
            target = w
            break

    hwnd = target["hwnd"]
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.3)
    return target


# ================= TOOL HANDLERS =================


def tool_proteus_status(_args):
    """Check status of Proteus 8, running processes, and active window titles."""
    wins = find_proteus_windows()
    installed = bool(PATHS["pds_exe"] and os.path.exists(PATHS["pds_exe"]))
    return {
        "platform": platform.system(),
        "platform_supported": IS_WINDOWS,
        "installed": installed,
        "executable": PATHS["pds_exe"],
        "prospice_cli": PATHS["prospice_exe"],
        "samples_dir": PATHS["samples_dir"],
        "running": len(wins) > 0,
        "instances": wins,
    }


def tool_proteus_launch(args):
    """Launch Proteus 8 Professional, optionally loading a .pdsprj project file."""
    if not IS_WINDOWS:
        return {"error": "Proteus execution is only supported on Windows hosts."}

    pds = PATHS["pds_exe"]
    if not pds or not os.path.exists(pds):
        return {"error": f"Proteus executable not found. Configure PROTEUS_HOME or verify installation."}

    project_path = args.get("project_path")
    cmd = [pds]
    if project_path:
        p = Path(project_path).resolve()
        if not p.exists():
            return {"error": f"Project file not found: {project_path}"}
        cmd.append(str(p))

    proc = subprocess.Popen(cmd)

    # Wait briefly for main window to appear
    for _ in range(8):
        time.sleep(0.5)
        wins = find_proteus_windows()
        if wins:
            return {
                "status": "launched",
                "pid": proc.pid,
                "project": project_path or "blank",
                "active_windows": wins,
            }

    return {"status": "started", "pid": proc.pid, "project": project_path or "blank"}


def tool_proteus_start_sim(_args):
    """Start or resume interactive circuit simulation (sends F12)."""
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}

    target = focus_proteus()
    if not target:
        return {"error": "Proteus is not running or no active window found."}

    user32.keybd_event(VK_F12, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_F12, 0, KEYEVENTF_KEYUP, 0)

    return {
        "status": "simulation_started",
        "action": "sent_F12",
        "target_window": target["title"],
    }


def tool_proteus_stop_sim(_args):
    """Stop interactive circuit simulation (sends Shift+F12)."""
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}

    target = focus_proteus()
    if not target:
        return {"error": "Proteus is not running or no active window found."}

    user32.keybd_event(VK_SHIFT, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_F12, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_F12, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0)

    return {
        "status": "simulation_stopped",
        "action": "sent_Shift+F12",
        "target_window": target["title"],
    }


def tool_proteus_pause_sim(_args):
    """Pause or unpause interactive simulation (sends Pause key)."""
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}

    target = focus_proteus()
    if not target:
        return {"error": "Proteus is not running or no active window found."}

    user32.keybd_event(VK_PAUSE, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_PAUSE, 0, KEYEVENTF_KEYUP, 0)

    return {
        "status": "simulation_paused_or_resumed",
        "action": "sent_PAUSE",
        "target_window": target["title"],
    }


def tool_proteus_inspect_project(args):
    """Inspect inside a .pdsprj file without opening GUI."""
    p_str = args.get("project_path")
    if not p_str:
        return {"error": "project_path is required"}
    p = Path(p_str).resolve()
    if not p.exists():
        return {"error": f"File not found: {p}"}

    try:
        with zipfile.ZipFile(p, "r") as z:
            entries = z.namelist()
            project_xml = ""
            if "PROJECT.XML" in entries:
                with z.open("PROJECT.XML") as f:
                    project_xml = f.read().decode("utf-8", errors="ignore")

            files_info = []
            for info in z.infolist():
                files_info.append({
                    "filename": info.filename,
                    "file_size": info.file_size,
                    "compress_size": info.compress_size,
                })

            return {
                "file_path": str(p),
                "is_valid_proteus_project": True,
                "entries": entries,
                "files": files_info,
                "project_xml": project_xml,
            }
    except Exception as e:
        return {"error": f"Failed to parse .pdsprj file: {str(e)}"}


def tool_proteus_list_samples(args):
    """List sample projects installed with Proteus 8."""
    query = (args.get("query") or "").lower()
    samples = []
    samples_dir = PATHS["samples_dir"]

    if not samples_dir or not os.path.exists(samples_dir):
        return {"error": f"Samples directory not found. Configure PROTEUS_DATA."}

    for root, _, files in os.walk(samples_dir):
        for f in files:
            if f.lower().endswith(".pdsprj"):
                full_path = os.path.join(root, f)
                rel_path = os.path.relpath(full_path, samples_dir)
                if not query or query in rel_path.lower():
                    samples.append({
                        "name": f,
                        "relative_path": rel_path,
                        "full_path": full_path,
                        "category": os.path.basename(root),
                    })

    return {
        "total": len(samples),
        "samples": samples[:50],
    }


def tool_proteus_close(args):
    """Close running Proteus 8 instances."""
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}

    force = args.get("force", False)
    wins = find_proteus_windows()
    closed = []

    if force:
        subprocess.run(["taskkill", "/F", "/IM", "PDS.EXE"], capture_output=True)
        return {"status": "force_killed", "target": "PDS.EXE"}

    for w in wins:
        user32.PostMessageW(w["hwnd"], WM_CLOSE, 0, 0)
        closed.append(w["pid"])

    return {"status": "close_sent", "pids": list(set(closed))}


def tool_proteus_run_prospice(args):
    """Run batch SPICE simulation on an SDF netlist file using PROSPICE.EXE CLI."""
    sdf_path = args.get("sdf_path")
    if not sdf_path:
        return {"error": "sdf_path is required"}
    p = Path(sdf_path).resolve()
    if not p.exists():
        return {"error": f"SDF file not found: {sdf_path}"}

    prospice = PATHS["prospice_exe"]
    if not prospice or not os.path.exists(prospice):
        return {"error": "PROSPICE.EXE not found in Proteus BIN directory."}

    cmd = [prospice, str(p)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return {
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


TOOLS = [
    {
        "name": "proteus_status",
        "description": "Check if Proteus 8 is running, installed, and list active window titles and PIDs.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": []
        },
        "handler": tool_proteus_status,
    },
    {
        "name": "proteus_launch",
        "description": "Launch Proteus 8 Professional, optionally loading a specified .pdsprj project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Absolute or relative path to .pdsprj project file. Leave blank to open blank Proteus."
                }
            },
            "required": []
        },
        "handler": tool_proteus_launch,
    },
    {
        "name": "proteus_start_sim",
        "description": "Start or resume interactive simulation in the active Proteus schematic window (F12).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": []
        },
        "handler": tool_proteus_start_sim,
    },
    {
        "name": "proteus_stop_sim",
        "description": "Stop the interactive simulation in the active Proteus window (Shift+F12).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": []
        },
        "handler": tool_proteus_stop_sim,
    },
    {
        "name": "proteus_pause_sim",
        "description": "Pause or unpause the active Proteus simulation (Pause key).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": []
        },
        "handler": tool_proteus_pause_sim,
    },
    {
        "name": "proteus_inspect_project",
        "description": "Inspect inside a .pdsprj file to see sheets, XML config, firmware references, and files without opening GUI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path to the .pdsprj project file."
                }
            },
            "required": ["project_path"]
        },
        "handler": tool_proteus_inspect_project,
    },
    {
        "name": "proteus_list_samples",
        "description": "List built-in sample projects installed with Proteus 8 (e.g., search by 'Arduino', 'Logic', '74HC').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keyword for filtering sample projects (case-insensitive)."
                }
            },
            "required": []
        },
        "handler": tool_proteus_list_samples,
    },
    {
        "name": "proteus_close",
        "description": "Close running Proteus 8 instances.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {
                    "type": "boolean",
                    "description": "If true, kill process immediately. Default false (sends WM_CLOSE)."
                }
            },
            "required": []
        },
        "handler": tool_proteus_close,
    },
    {
        "name": "proteus_run_prospice",
        "description": "Run batch SPICE simulation on an SDF netlist file using PROSPICE.EXE CLI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sdf_path": {
                    "type": "string",
                    "description": "Path to the .sdf netlist file."
                }
            },
            "required": ["sdf_path"]
        },
        "handler": tool_proteus_run_prospice,
    }
]

TOOL_MAP = {t["name"]: t for t in TOOLS}


def send_response(resp):
    payload = json.dumps(resp)
    sys.stdout.write(payload + "\n")
    sys.stdout.flush()


def handle_request(req):
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        send_response({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {
                    "tools": {}
                },
                "serverInfo": {
                    "name": "proteus-mcp",
                    "version": "1.0.0"
                }
            }
        })
    elif method == "notifications/initialized":
        pass
    elif method == "ping":
        send_response({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {}
        })
    elif method == "tools/list":
        tool_defs = []
        for t in TOOLS:
            tool_defs.append({
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"]
            })
        send_response({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": tool_defs
            }
        })
    elif method == "tools/call":
        params = req.get("params", {})
        tool_name = params.get("name")
        args = params.get("arguments", {})

        if tool_name not in TOOL_MAP:
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32601,
                    "message": f"Tool not found: {tool_name}"
                }
            })
            return

        try:
            handler = TOOL_MAP[tool_name]["handler"]
            output = handler(args)
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(output, indent=2)
                        }
                    ],
                    "isError": False
                }
            })
        except Exception as e:
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": f"Error executing tool {tool_name}: {str(e)}"
                        }
                    ],
                    "isError": True
                }
            })
    else:
        if req_id is not None:
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32601,
                    "message": f"Method not supported: {method}"
                }
            })


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

    while True:
        try:
            line = sys.stdin.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue

            if line.lower().startswith("content-length:"):
                length = int(line.split(":")[1].strip())
                while True:
                    empty_line = sys.stdin.readline()
                    if not empty_line or empty_line in ("\r\n", "\n"):
                        break
                body = sys.stdin.read(length)
                req = json.loads(body)
            else:
                req = json.loads(line)

            handle_request(req)
        except (KeyboardInterrupt, SystemExit):
            break
        except Exception as err:
            sys.stderr.write(f"Server error: {err}\n")
            sys.stderr.flush()

    return 0


if __name__ == "__main__":
    sys.exit(main())
