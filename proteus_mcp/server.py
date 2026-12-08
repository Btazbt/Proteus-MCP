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
import re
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

    # --- patched 2026-12-07: SendInput structures ---
    VK_LSHIFT = 0xA0
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_SCANCODE = 0x0008
    MAPVK_VK_TO_VSC = 0
    INPUT_KEYBOARD = 1
    INPUT_MOUSE = 0
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    MK_LBUTTON = 0x0001
    SW_SHOW = 5
    WM_GETTEXT = 0x000D
    WM_GETTEXTLENGTH = 0x000E
    SRCCOPY = 0x00CC0020

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    # Keys whose scan codes carry the E0 prefix (extended keys).
    EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
                    0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5}
else:
    user32 = None
    kernel32 = None
    WNDENUMPROC = None


# ================= KEYSTROKE / FOCUS / SIM-STATE HELPERS (patched 2026-12-07) =================

def _key_input(vk, keyup):
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    flags = 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if keyup:
        flags |= KEYEVENTF_KEYUP
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    if vk == VK_PAUSE:
        # Pause/Break is the E1 1D 45 sequence; the virtual-key form is the reliable one.
        inp.ki = KEYBDINPUT(VK_PAUSE, 0x45, flags, 0, 0)
    else:
        # Virtual-key event that also carries the real scan code (no KEYEVENTF_SCANCODE flag).
        inp.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return inp


def send_chord(modifiers, vk, delay=0.06):
    """Press modifiers, press+release vk, release modifiers in reverse order. Returns events sent."""
    seq = [_key_input(m, False) for m in modifiers]
    seq.append(_key_input(vk, False))
    seq.append(_key_input(vk, True))
    seq += [_key_input(m, True) for m in reversed(modifiers)]
    sent = 0
    for ev in seq:
        arr = (INPUT * 1)(ev)
        sent += user32.SendInput(1, arr, ctypes.sizeof(INPUT))
        time.sleep(delay)
    return sent, len(seq)


def send_mouse_click(x, y):
    """Real left click at screen coords (x, y) via SendInput (absolute, virtual-desktop aware)."""
    vx = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
    vy = user32.GetSystemMetrics(77)
    vw = user32.GetSystemMetrics(78) or user32.GetSystemMetrics(0)
    vh = user32.GetSystemMetrics(79) or user32.GetSystemMetrics(1)
    ax = int((x - vx) * 65535 / max(vw - 1, 1))
    ay = int((y - vy) * 65535 / max(vh - 1, 1))
    flags_base = 0x8000 | 0x4000  # ABSOLUTE | VIRTUALDESK
    sent = 0
    for fl in (0x0001, 0x0002, 0x0004):  # MOVE, LEFTDOWN, LEFTUP
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.mi = MOUSEINPUT(ax, ay, 0, flags_base | fl, 0, 0)
        arr = (INPUT * 1)(inp)
        sent += user32.SendInput(1, arr, ctypes.sizeof(INPUT))
        time.sleep(0.05)
    return sent


def force_foreground(hwnd):
    """Bring hwnd to the foreground, using the AttachThreadInput trick to beat the foreground lock."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if user32.GetForegroundWindow() == hwnd:
        return True
    cur = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    attached = []
    for tid in (fg_tid, tgt_tid):
        if tid and tid != cur and tid not in attached:
            if user32.AttachThreadInput(cur, tid, True):
                attached.append(tid)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        for tid in attached:
            user32.AttachThreadInput(cur, tid, False)
    time.sleep(0.25)
    return user32.GetForegroundWindow() == hwnd


def _window_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _window_text(hwnd):
    n = user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(int(n) + 2)
    user32.SendMessageW(hwnd, WM_GETTEXT, int(n) + 1, ctypes.addressof(buf))
    return buf.value


def proteus_child_controls(main_hwnd):
    """Visible child controls of the Proteus main window: list of dicts with hwnd, class, text, rect."""
    out = []

    def cb(h, _):
        if user32.IsWindowVisible(h):
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            out.append({"hwnd": h, "class": _window_class(h), "text": _window_text(h),
                        "rect": (r.left, r.top, r.right, r.bottom)})
        return True

    user32.EnumChildWindows(main_hwnd, WNDENUMPROC(cb), 0)
    return out


# Prefer the helper shipped beside this module. Fall back to the test-machine
# layout, where ocr_region.ps1 sat three directories above server.py.
_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
_OCR_NEXT_TO_SERVER = os.path.join(_SERVER_DIR, "ocr_region.ps1")
_OCR_LEGACY = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "ocr_region.ps1",
)
OCR_SCRIPT = _OCR_NEXT_TO_SERVER if os.path.exists(_OCR_NEXT_TO_SERVER) else _OCR_LEGACY


def ocr_status_bar(main_hwnd):
    """OCR the Proteus bottom status bar (message counter + animation state) with Windows OCR.

    Returns the recognized text, or None if OCR is unavailable.
    """
    if not IS_WINDOWS or not os.path.exists(OCR_SCRIPT):
        return None
    anim = find_animation_toolbar(main_hwnd)
    r = wintypes.RECT()
    user32.GetWindowRect(main_hwnd, ctypes.byref(r))
    if anim:
        left = anim["rect"][2] + 4
        top = anim["rect"][1] - 4
        bottom = anim["rect"][3] + 4
    else:
        left = r.left + 170
        top = r.bottom - 36
        bottom = r.bottom - 4
    right = min(left + 620, r.right - 250)
    out = os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_statusbar.png")
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", OCR_SCRIPT,
             "-L", str(left), "-T", str(top), "-R", str(right), "-B", str(bottom), "-Out", out],
            capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return None
    if res.returncode != 0:
        return None
    return res.stdout.strip()


def read_sim_state(main_hwnd):
    """Read the animation status from the Proteus status bar.

    Proteus shows 'ANIMATING: <time>' while running, 'PAUSED: <time>' while paused, and neither
    when stopped (after a stop it shows 'VSM debugging session has ended.'). The status bar is
    custom-drawn, so its text is read with Windows OCR.

    Returns dict: state = running | paused | stopped | unknown, the OCR text, message count.
    """
    text = ocr_status_bar(main_hwnd)
    if text is None:
        return {"state": "unknown", "status_bar": None, "message_count": None}
    up = text.upper()
    if "ANIMATING" in up:
        state = "running"
    elif "PAUSED" in up:
        state = "paused"
    elif text.strip() == "":
        state = "unknown"
    else:
        state = "stopped"
    m = None
    mm = re.search(r"(\d+)\s*Message", text, re.I)
    if mm:
        m = int(mm.group(1))
    return {"state": state, "status_bar": text, "message_count": m}


def find_animation_toolbar(main_hwnd):
    for c in proteus_child_controls(main_hwnd):
        if c["text"].strip().lower() == "animation":
            return c
    return None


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
    target["foreground"] = force_foreground(hwnd) if IS_WINDOWS else False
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


def _sim_snapshot(target):
    st = read_sim_state(target["hwnd"])
    return st


def _wait_for_state(target, wanted, timeout=3.0):
    """Poll the status bar until the sim state is one of `wanted` or timeout. Returns last snapshot."""
    deadline = time.time() + timeout
    st = read_sim_state(target["hwnd"])
    while st["state"] not in wanted and time.time() < deadline:
        time.sleep(0.25)
        st = read_sim_state(target["hwnd"])
    return st


def _prepare(tool_label):
    if not IS_WINDOWS:
        return None, {"error": "Only supported on Windows."}
    target = focus_proteus()
    if not target:
        return None, {"error": "Proteus is not running or no active window found."}
    return target, None


def tool_proteus_start_sim(_args):
    """Start or resume interactive circuit simulation (sends F12)."""
    target, err = _prepare("start")
    if err:
        return err
    before = _sim_snapshot(target)
    sent, total = send_chord([], VK_F12)
    after = _wait_for_state(target, {"running"})
    return {
        "status": "simulation_running" if after["state"] == "running" else "start_sent_not_verified",
        "action": "sent_F12",
        "events_sent": f"{sent}/{total}",
        "foreground": bool(target.get("foreground")),
        "state_before": before["state"],
        "state_after": after["state"],
        "status_bar": after["status_bar"],
        "message_count": after["message_count"],
        "target_window": target["title"],
    }


def tool_proteus_stop_sim(args):
    """Stop interactive circuit simulation (Proteus shortcut: Shift+Pause), then verify via the status bar.

    Falls back to clicking the Stop button on the Animation toolbar if Shift+Pause did not stop it.
    """
    target, err = _prepare("stop")
    if err:
        return err
    before = _sim_snapshot(target)
    attempts = []

    if before["state"] == "stopped":
        return {
            "status": "already_stopped",
            "state_before": before["state"],
            "status_bar": before["status_bar"],
            "target_window": target["title"],
        }

    sent, total = send_chord([VK_LSHIFT], VK_PAUSE)
    after = _wait_for_state(target, {"stopped"})
    attempts.append({"method": "Shift+Pause (SendInput)", "events_sent": f"{sent}/{total}",
                     "state_after": after["state"]})

    if after["state"] != "stopped" and not args.get("no_fallback"):
        click = click_animation_stop(target["hwnd"])
        after = _wait_for_state(target, {"stopped"})
        attempts.append({"method": "click Animation toolbar Stop button", "detail": click,
                         "state_after": after["state"]})

    if after["state"] == "stopped":
        status = "simulation_stopped"
    elif after["state"] == "unknown":
        status = "stop_sent_unverified"
    else:
        status = "stop_failed_still_" + after["state"]
    return {
        "status": status,
        "attempts": attempts,
        "foreground": bool(target.get("foreground")),
        "state_before": before["state"],
        "state_after": after["state"],
        "status_bar": after["status_bar"],
        "message_count": after["message_count"],
        "target_window": target["title"],
    }


def tool_proteus_pause_sim(_args):
    """Pause or unpause interactive simulation (sends Pause key)."""
    target, err = _prepare("pause")
    if err:
        return err
    before = _sim_snapshot(target)
    sent, total = send_chord([], VK_PAUSE)
    time.sleep(0.5)
    after = _sim_snapshot(target)
    return {
        "status": "simulation_" + after["state"] if after["state"] != "unknown" else "pause_sent_unverified",
        "action": "sent_PAUSE",
        "events_sent": f"{sent}/{total}",
        "foreground": bool(target.get("foreground")),
        "state_before": before["state"],
        "state_after": after["state"],
        "status_bar": after["status_bar"],
        "message_count": after["message_count"],
        "target_window": target["title"],
    }


STOP_BUTTON_FRACTION = 0.83  # measured: Stop icon centre ~x=320 in animation toolbar 194..346


def click_animation_stop(main_hwnd):
    """Click the Stop button (4th button: Run, Advance, Pause, Stop) on the Animation toolbar."""
    tb = find_animation_toolbar(main_hwnd)
    if not tb:
        return {"error": "Animation toolbar not found"}
    l, t, r, b = tb["rect"]
    target_hwnd = tb["hwnd"]
    # Prefer the real ToolbarWindow32 inside the "Animation" band.
    for c in proteus_child_controls(main_hwnd):
        if c["class"] == "ToolbarWindow32" and l <= c["rect"][0] and c["rect"][2] <= r + 2 \
                and abs(c["rect"][1] - t) <= 4:
            l, t, r, b = c["rect"]
            target_hwnd = c["hwnd"]
            break
    w = r - l
    h = b - t
    x_screen = l + int(w * STOP_BUTTON_FRACTION)
    y_screen = t + h // 2
    pt = wintypes.POINT(x_screen, y_screen)
    user32.ScreenToClient(target_hwnd, ctypes.byref(pt))
    lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
    fg_before = user32.GetForegroundWindow()
    force_foreground(main_hwnd)
    sent = send_mouse_click(x_screen, y_screen)
    return {"toolbar_hwnd": target_hwnd, "toolbar_rect": (l, t, r, b),
            "screen_xy": (x_screen, y_screen), "client_xy": (pt.x, pt.y),
            "mouse_events_sent": f"{sent}/3"}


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
        "description": "Stop the interactive simulation in the active Proteus window (Proteus shortcut Shift+Pause; falls back to the Animation toolbar Stop button). Verifies via the status bar.",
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
                    "version": "1.0.1"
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
