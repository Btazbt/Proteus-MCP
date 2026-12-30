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

try:
    from proteus_mcp.project_read import read_project
    from proteus_mcp.clock_read import (
        accept_monotonic,
        calibrate_templates,
        elapsed_seconds,
        merge_templates,
        missing_digits,
        read_clock_glyphs,
        run_elapsed,
        reset_clock_monotonic,
        run_control,
        segment_glyphs,
        DEFAULT_SIM_WALL_RATE,
        sim_wall_rate,
        step_remainder,
        combine_status_text,
        strip_cursor_fields,
        TEMPLATE_VERSION,
        templates_valid,
        update_plan_lead,
        WALL_LEAD_S,
        wall_limit,
        wall_pause_due,
    )
except ImportError:  # running server.py as a loose file
    from project_read import read_project
    from clock_read import (
        accept_monotonic,
        calibrate_templates,
        elapsed_seconds,
        merge_templates,
        missing_digits,
        read_clock_glyphs,
        run_elapsed,
        reset_clock_monotonic,
        run_control,
        segment_glyphs,
        DEFAULT_SIM_WALL_RATE,
        sim_wall_rate,
        step_remainder,
        combine_status_text,
        strip_cursor_fields,
        TEMPLATE_VERSION,
        templates_valid,
        update_plan_lead,
        WALL_LEAD_S,
        wall_limit,
        wall_pause_due,
    )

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
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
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


def _output_text(value):
    """subprocess stdout/stderr is None when PYTHONUTF8 leaves the pipe undecoded."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _status_bar_rect(main_hwnd):
    anim = find_animation_toolbar(main_hwnd)
    bounds = wintypes.RECT()
    user32.GetWindowRect(main_hwnd, ctypes.byref(bounds))
    if anim:
        toolbars = [
            child["rect"] for child in proteus_child_controls(main_hwnd)
            if child["class"] == "ToolbarWindow32"
        ]
        left = status_bar_left(anim["rect"], toolbars)
        top = anim["rect"][1] - 4
        bottom = anim["rect"][3] + 4
    else:
        left = bounds.left + 170
        top = bounds.bottom - 36
        bottom = bounds.bottom - 4
    right = min(left + 620, bounds.right - 250)
    return left, top, right, bottom


# Pixels from the status-strip left to the first clock digit. On Proteus 8.16
# the PAUSED: label still covered the crop when this was 100; digits began at
# column 59. ANIMATING: is three letters longer.
_CLOCK_INSET_PAUSED = 149
_CLOCK_INSET_ANIMATING = 168
_CLOCK_FIELD_WIDTH = 200


def clock_field_rect(left, top, right, bottom, label=""):
    """Crop only the time text: after ANIMATING:/PAUSED: and before (CPU or {CPU.

    The bitmap is also scanned for the label colon, so a few leftover label
    pixels do not become a glyph.
    """
    upper = (label or "").upper()
    if "ANIMATING" in upper:
        inset = _CLOCK_INSET_ANIMATING
    else:
        inset = _CLOCK_INSET_PAUSED
    clock_left = int(left) + inset
    clock_right = min(int(right), clock_left + _CLOCK_FIELD_WIDTH)
    if clock_right <= clock_left + 24:
        clock_right = min(int(right), clock_left + 160)
    return clock_left, int(top) - 4, clock_right, int(bottom) + 4


def _run_ocr_script(left, top, right, bottom, out, preprocess=False, bits_only=False):
    if not os.path.exists(OCR_SCRIPT) or right <= left or bottom <= top:
        return 1, "", "empty crop"
    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", OCR_SCRIPT,
           "-L", str(int(left)), "-T", str(int(top)), "-R", str(int(right)), "-B", str(int(bottom)),
           "-Out", out]
    if bits_only:
        cmd.append("-BitsOnly")
    elif preprocess:
        cmd.append("-Preprocess")
    try:
        completed = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        return 1, "", str(exc)
    return completed.returncode, _output_text(completed.stdout).strip(), _output_text(completed.stderr).strip()


def ocr_status_bar(main_hwnd):
    """OCR the Proteus bottom status bar (message counter + animation state) with Windows OCR.

    Returns the recognized text, or None if OCR is unavailable.
    """
    if not IS_WINDOWS or not os.path.exists(OCR_SCRIPT):
        return None
    left, top, right, bottom = _status_bar_rect(main_hwnd)
    out = os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_statusbar.png")
    code, text, _err = _run_ocr_script(left, top, right, bottom, out, preprocess=True)
    if code != 0:
        return None
    return text


def ocr_clock_field(main_hwnd, label=""):
    """OCR only the simulation clock, binarized and upscaled, when the wide strip drops digits."""
    if not IS_WINDOWS or not os.path.exists(OCR_SCRIPT):
        return None
    left, top, right, bottom = _status_bar_rect(main_hwnd)
    clock = clock_field_rect(left, top, right, bottom, label)
    out = os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_clock.png")
    code, text, _err = _run_ocr_script(*clock, out, preprocess=True)
    if code != 0:
        return None
    return text


_STATUS_CLASSES = ("msctls_statusbar32", "statusbarwindow32", "statusbar")
_CLOCK_TEMPLATES = {}
_PLAN_LEAD = 0.2
_SIM_WALL_RATE = None
# None until the first probe or read. False means Proteus is custom-drawing the bar.
_DIRECT_STATUS = None


def _template_path():
    return os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_clock_templates.json")


def _lead_path():
    return os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_pause_lead.json")


def _load_plan_lead():
    global _PLAN_LEAD, _SIM_WALL_RATE
    try:
        with open(_lead_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    lead = data.get("lead")
    if isinstance(lead, (int, float)):
        _PLAN_LEAD = min(1.5, max(0.0, float(lead)))
    rate = data.get("sim_wall_rate")
    if isinstance(rate, (int, float)) and 0.2 <= float(rate) <= 2.0:
        _SIM_WALL_RATE = float(rate)


def lead_record(lead, rate):
    """JSON body for the pause-lead file. lead is always present."""
    record = {"lead": round(float(lead), 3)}
    if isinstance(rate, (int, float)):
        record["sim_wall_rate"] = round(float(rate), 3)
    return record


def _save_plan_lead():
    path = _lead_path()
    temporary = path + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(lead_record(_PLAN_LEAD, _SIM_WALL_RATE), handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        pass


def park_pointer(hwnd):
    """Move the pointer into the schematic so a Devices tooltip does not cover the status bar."""
    if not IS_WINDOWS or not hwnd:
        return
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width < 80 or height < 80:
        return
    x = int(rect.left + width * 0.62)
    y = int(rect.top + height * 0.42)
    if user32.SetCursorPos(x, y):
        time.sleep(0.12)


def _load_clock_templates():
    """Load versioned glyph templates. An older unversioned file is ignored."""
    try:
        with open(_template_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    glyphs = None
    if isinstance(data, dict) and data.get("version") == TEMPLATE_VERSION:
        glyphs = data.get("glyphs")
    if templates_valid(glyphs):
        _CLOCK_TEMPLATES.update(glyphs)


_load_clock_templates()
_load_plan_lead()


def _sb_gettext(hwnd, part):
    """Read one status-bar part. SB_GETTEXT writes into the target process, so copy it back."""
    if not IS_WINDOWS:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    access = 0x0008 | 0x0010 | 0x0020
    handle = kernel32.OpenProcess(access, False, pid.value)
    if not handle:
        return None
    kernel32.VirtualAllocEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    kernel32.VirtualAllocEx.restype = ctypes.c_void_p
    kernel32.VirtualFreeEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    kernel32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    remote = None
    try:
        size = 512 * 2
        remote = kernel32.VirtualAllocEx(handle, None, size, 0x1000, 0x04)
        if not remote:
            return None
        user32.SendMessageW(hwnd, 0x040D, int(part), remote)  # SB_GETTEXTW
        local = ctypes.create_unicode_buffer(512)
        read = ctypes.c_size_t()
        if not kernel32.ReadProcessMemory(handle, remote, local, size, ctypes.byref(read)):
            return None
        return local.value or None
    except Exception:
        return None
    finally:
        if remote:
            kernel32.VirtualFreeEx(handle, remote, 0, 0x8000)
        kernel32.CloseHandle(handle)


def _statusbar_texts(hwnd):
    count = int(user32.SendMessageW(hwnd, 0x0406, 0, 0) or 0)  # SB_GETPARTS
    if count <= 0 or count > 32:
        text = _window_text(hwnd)
        return [text] if text else []
    parts = []
    for index in range(count):
        text = _sb_gettext(hwnd, index)
        if text:
            parts.append(text)
    return parts


def _uia_texts(hwnd):
    try:
        from pywinauto import Application
        window = Application(backend="uia").connect(handle=int(hwnd)).window(handle=int(hwnd))
        texts = []
        for descendant in window.descendants()[:80]:
            name = descendant.window_text() or ""
            if name:
                texts.append(str(name))
        return {"available": True, "backend": "pywinauto", "texts": texts}
    except Exception as pywinauto_error:
        pywinauto_note = str(pywinauto_error)
    try:
        import comtypes.client
        uia = comtypes.client.CreateObject("UIAutomationClient.CUIAutomation", dynamic=True)
        element = uia.ElementFromHandle(int(hwnd))
        texts = []
        walker = uia.RawViewWalker
        child = walker.GetFirstChildElement(element)
        seen = 0
        while child is not None and seen < 40:
            seen += 1
            name = getattr(child, "CurrentName", "") or ""
            if name:
                texts.append(str(name))
            child = walker.GetNextSiblingElement(child)
        return {"available": True, "backend": "comtypes", "texts": texts}
    except Exception as exc:
        return {"available": False, "error": pywinauto_note, "comtypes_error": str(exc), "texts": []}


def _clock_bits(main_hwnd, label=""):
    if not IS_WINDOWS or not os.path.exists(OCR_SCRIPT):
        return None
    park_pointer(main_hwnd)
    left, top, right, bottom = _status_bar_rect(main_hwnd)
    crop = clock_field_rect(left, top, right, bottom, label)
    out = os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_clock.png")
    code, text, _err = _run_ocr_script(*crop, out, preprocess=False, bits_only=True)
    if code != 0 or not text.startswith("P1"):
        return None
    rows = []
    for line in text.splitlines()[1:]:
        line = line.strip()
        if not line or " " in line or set(line) - {"0", "1"}:
            continue
        rows.append(line)
    return rows or None


def _format_clock(seconds):
    if seconds is None:
        return None
    whole = int(seconds)
    frac = int(round((seconds - whole) * 1_000_000))
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{frac:06d}"


def _template_clock(main_hwnd, label=""):
    if not _CLOCK_TEMPLATES:
        return None
    rows = _clock_bits(main_hwnd, label)
    if not rows:
        return None
    seconds = read_clock_glyphs(rows, _CLOCK_TEMPLATES)
    if seconds is None:
        return None
    whole = int(seconds)
    frac = int(round((seconds - whole) * 1_000_000))
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{frac:06d}"


def _native_status_text(main_hwnd):
    found = []
    for child in proteus_child_controls(main_hwnd):
        class_name = (child.get("class") or "").lower()
        plain = child.get("text") or ""
        status_class = any(name in class_name for name in _STATUS_CLASSES)
        looks_like_status = any(word in plain.upper() for word in ("ANIMATING", "PAUSED", "MESSAGE"))
        if status_class:
            for text in _statusbar_texts(child["hwnd"]):
                if text and text not in found:
                    found.append(text)
        if looks_like_status and plain and plain not in found:
            found.append(plain)
    if not found:
        return None
    return " | ".join(found)


def _automation_status_text(main_hwnd):
    info = _uia_texts(main_hwnd)
    found = []
    for text in info.get("texts") or []:
        upper = text.upper()
        if any(word in upper for word in ("ANIMATING", "PAUSED", "MESSAGE")) and text not in found:
            found.append(text)
    if not found:
        return None
    return " | ".join(found)


def _acquire_status_text(main_hwnd, allow_ocr=True):
    """Glyph templates, then Windows OCR. Win32 and UI Automation are skipped once unavailable."""
    global _DIRECT_STATUS
    if not IS_WINDOWS:
        return None, "unavailable", None
    native = None
    automated = None
    if _DIRECT_STATUS is not False:
        native = _native_status_text(main_hwnd)
        if native and elapsed_seconds(native) is not None:
            _DIRECT_STATUS = True
            return native, "status_text", elapsed_seconds(native)
        automated = _automation_status_text(main_hwnd)
        if automated and elapsed_seconds(automated) is not None:
            _DIRECT_STATUS = True
            return automated, "ui_automation", elapsed_seconds(automated)
        if not native and not automated:
            _DIRECT_STATUS = False
    label = native or automated
    templated = _template_clock(main_hwnd, label or "")
    template_clock = elapsed_seconds(templated) if templated else None
    if templated and allow_ocr:
        # Strip the OCR text before joining. 'y: | 00:01:19' would otherwise
        # look like a cursor coordinate and delete the minutes.
        ocr = ocr_status_bar(main_hwnd)
        if ocr:
            return combine_status_text(ocr, templated), "template", template_clock
    if templated and label:
        return combine_status_text(label, templated), "template", template_clock
    if templated:
        return templated, "template", template_clock
    if label and classify_status_bar(label)[0] != "unknown":
        return label, "status_text" if native else "ui_automation", None
    if not allow_ocr:
        return None, "custom_drawn", None
    ocr = ocr_status_bar(main_hwnd)
    if ocr:
        return ocr, "ocr", None
    return None, "custom_drawn", None


def read_sim_state(main_hwnd, allow_ocr=True):
    """Read the animation status from the Proteus status bar.

    Proteus shows 'ANIMATING: <time>' while running, 'PAUSED: <time>' while paused, and neither
    when stopped (after a stop it shows 'VSM debugging session has ended.'). The bar is often
    custom-drawn, so Win32 text and glyph templates are tried before Windows OCR.

    Returns dict: state = running | paused | stopped | unknown, the status text, message count.
    """
    park_pointer(main_hwnd)
    text, source, template_clock = _acquire_status_text(main_hwnd, allow_ocr=allow_ocr)
    text = strip_cursor_fields(text) if text else text
    if not text:
        return {
            "state": "unknown",
            "status_bar": None,
            "message_count": None,
            "text_source": source,
            "clock_seconds": None,
        }
    state, message_count = classify_status_bar(text)
    # The template value is the clock. Do not re-parse the merged status line.
    clock = template_clock if template_clock is not None else elapsed_seconds(text)
    return {
        "state": state,
        "status_bar": text,
        "message_count": message_count,
        "text_source": source,
        "clock_seconds": accept_monotonic(clock),
    }


def classify_status_bar(text):
    """Map OCR text to running, paused, stopped, or unknown.

    Stopped requires a positive phrase. Other text stays unknown so a misread
    does not count as a successful stop. ANIMATING and PAUSED are unchanged.
    """
    if text is None:
        return "unknown", None
    up = text.upper()
    if "ANIMATING" in up:
        state = "running"
    elif "PAUSED" in up:
        state = "paused"
    elif "SESSION HAS ENDED" in up or re.search(r"\bSTOPPED\b", up):
        state = "stopped"
    else:
        state = "unknown"
    match = re.search(r"(\d+)\s*Message", text, re.I)
    return state, int(match.group(1)) if match else None


def status_bar_left(anim_rect, toolbar_rects):
    """Left edge of the status text, just to the right of the animation buttons.

    The Animation band is wider than the ToolbarWindow32 inside it. On Proteus
    8.16 the band ends near x=440 and the buttons end near x=346, which is
    where the 'N Message(s)' counter starts.
    """
    if not anim_rect:
        return None
    band_l, band_t, band_r, _band_b = anim_rect
    for rect in toolbar_rects or []:
        left, top, right, _bottom = rect
        if band_l <= left and right <= band_r + 2 and abs(top - band_t) <= 4:
            return right + 4
    return max(band_l, band_r - 94) + 4


def _tab_kind(text):
    low = (text or "").strip().lower()
    if "schematic capture" in low:
        return "schematic"
    if "project notes" in low:
        return "notes"
    if "pcb layout" in low:
        return "pcb"
    return ""


def find_animation_toolbar(main_hwnd):
    for c in proteus_child_controls(main_hwnd):
        if c["text"].strip().lower() == "animation":
            return c
    return None


def _existing_drive_letters():
    """Drive letters that exist on this machine. C and D remain the fallback."""
    if not IS_WINDOWS:
        return ["C", "D"]
    found = [letter for letter in "CDEFGHIJKLMNOPQRSTUVWXYZAB" if os.path.exists(f"{letter}:\\")]
    return found or ["C", "D"]


def _hwnd_int(hwnd):
    """JSON cannot encode a ctypes handle. Store the numeric value."""
    try:
        return int(hwnd)
    except (TypeError, ValueError):
        value = getattr(hwnd, "value", None)
        return int(value) if value is not None else 0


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
        candidates = []
        for letter in _existing_drive_letters():
            for program_files in ("Program Files (x86)", "Program Files"):
                candidates.append(os.path.join(
                    f"{letter}:\\", program_files, "Labcenter Electronics", "Proteus 8 Professional"
                ))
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
        for letter in _existing_drive_letters():
            cand_samples = os.path.join(
                f"{letter}:\\", "ProgramData", "Labcenter Electronics", "Proteus 8 Professional", "SAMPLES"
            )
            if os.path.exists(cand_samples):
                samples_dir = cand_samples
                break

    return {
        "install_path": install_path or "",
        "pds_exe": pds_exe,
        "prospice_exe": prospice_exe,
        "samples_dir": samples_dir,
        "program_data": program_data or "",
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
                    results.append({"hwnd": _hwnd_int(hwnd), "pid": int(pid.value), "title": title})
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


_BLOCKING_DIALOG_MARKERS = (
    "reports uploading",
    "uploaded to labcenter",
    "recently experienced problems",
    "do you want reports",
)

_CRASH_DIALOG_MARKERS = (
    "fatal error",
    "internal exception",
    "access violation",
    "crash report",
    "proteus has stopped",
)


def blocking_dialog_title(titles):
    """Return the first title that is a known Proteus modal, or None."""
    for title in titles or []:
        low = (title or "").lower()
        if any(marker in low for marker in _BLOCKING_DIALOG_MARKERS):
            return title
    return None


def crash_dialog_title(titles):
    """Return the first title or body that is a Proteus crash dialog, or None."""
    for title in titles or []:
        low = (title or "").lower()
        if any(marker in low for marker in _CRASH_DIALOG_MARKERS):
            return title
    return None


def _dialog_body(hwnd):
    texts = []
    for child in proteus_child_controls(hwnd):
        text = (child.get("text") or "").strip()
        low = text.lower().replace("&", "")
        if not text or low in ("yes", "no", "ok", "cancel", "don't ask again", "dont ask again"):
            continue
        texts.append(text)
    return " ".join(texts)[:500]


def _click_button_named(hwnd, name):
    """Click a button whose caption is exactly name. Never clicks 'Don't ask again'."""
    wanted = name.strip().lower()
    for child in proteus_child_controls(hwnd):
        text = (child.get("text") or "").strip().lower().replace("&", "")
        if text != wanted:
            continue
        left, top, right, bottom = child["rect"]
        if right <= left or bottom <= top:
            continue
        send_mouse_click((left + right) // 2, (top + bottom) // 2)
        return True
    return False


def _blocked_by_dialog(windows, pids):
    dialog = _blocking_dialog(windows)
    if not dialog:
        return None
    title, body = dialog
    return {
        "status": "blocked_by_dialog",
        "dialog_title": title,
        "dialog_text": body,
        "pids": pids,
        "remaining": [{"pid": window["pid"], "title": window["title"]} for window in windows],
    }


def _blocking_dialog(windows):
    for window in windows or []:
        title = window.get("title") or ""
        if blocking_dialog_title([title]):
            body = _dialog_body(window["hwnd"]) if IS_WINDOWS else ""
            return title, body or title
        if IS_WINDOWS:
            body = _dialog_body(window["hwnd"])
            if blocking_dialog_title([body]):
                return title or "Reports Uploading", body
    return None


def _crash_dialog(windows):
    for window in windows or []:
        title = window.get("title") or ""
        body = ""
        if IS_WINDOWS and window.get("hwnd"):
            body = _dialog_body(window["hwnd"])
        hit = crash_dialog_title([title, body])
        if hit:
            return title or hit, body or title or hit
    return None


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
        try:
            from proteus_mcp.schematic import remember_project
            remember_project(str(p))
        except ImportError:
            pass

    existing = {window["hwnd"] for window in find_proteus_windows()}
    proc = subprocess.Popen(cmd)
    dismiss = _flag(args, "dismiss_dialogs", False)

    # A cold start can take well over 4 s, and the visible frame is sometimes
    # a child of the process we spawned. Wait, then accept that pid or any
    # Proteus window that was not already open. A Labcenter report dialog is
    # not a successful launch.
    for _ in range(40):
        time.sleep(0.5)
        wins = find_proteus_windows()
        owned = [window for window in wins if window["pid"] == proc.pid]
        fresh = [window for window in wins if window["hwnd"] not in existing]
        candidates = owned or fresh
        crash = _crash_dialog(candidates)
        if crash:
            title, body = crash
            return {
                "error": body or title,
                "status": "launch_crashed",
                "pid": proc.pid,
                "project": project_path or "blank",
                "dialog_title": title,
                "dialog_text": body,
                "active_windows": candidates,
            }
        dialog = _blocking_dialog(candidates)
        if dialog and dismiss:
            for window in candidates:
                _click_button_named(window["hwnd"], "no")
            time.sleep(0.4)
            continue
        if dialog:
            title, body = dialog
            return {
                "status": "blocked_by_dialog",
                "pid": proc.pid,
                "project": project_path or "blank",
                "dialog_title": title,
                "dialog_text": body,
                "active_windows": candidates,
            }
        if candidates:
            return {
                "status": "launched",
                "pid": proc.pid,
                "project": project_path or "blank",
                "active_windows": candidates,
            }

    return {
        "status": "started_window_not_seen",
        "pid": proc.pid,
        "project": project_path or "blank",
        "active_windows": find_proteus_windows(),
    }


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


def _tab_texts(tab_hwnd):
    count = int(user32.SendMessageW(tab_hwnd, 0x1304, 0, 0) or 0)  # TCM_GETITEMCOUNT
    texts = []
    TCIF_TEXT = 1
    for index in range(max(count, 0)):
        buf = ctypes.create_unicode_buffer(256)

        class TCITEMW(ctypes.Structure):
            _fields_ = [
                ("mask", wintypes.UINT),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("pszText", wintypes.LPWSTR),
                ("cchTextMax", ctypes.c_int),
                ("iImage", ctypes.c_int),
                ("lParam", wintypes.LPARAM),
            ]

        item = TCITEMW()
        item.mask = TCIF_TEXT
        item.pszText = ctypes.cast(buf, wintypes.LPWSTR)
        item.cchTextMax = 256
        user32.SendMessageW(tab_hwnd, 0x133C, index, ctypes.addressof(item))  # TCM_GETITEMW
        texts.append(buf.value)
    current = int(user32.SendMessageW(tab_hwnd, 0x130B, 0, 0))  # TCM_GETCURSEL
    return texts, current


def _click_tab(tab_hwnd, index):
    rect = wintypes.RECT()
    if not user32.SendMessageW(tab_hwnd, 0x130A, index, ctypes.addressof(rect)):  # TCM_GETITEMRECT
        return False
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    pt = wintypes.POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    user32.ClientToScreen(tab_hwnd, ctypes.byref(pt))
    send_mouse_click(pt.x, pt.y)
    return True


def _view_kind(target):
    title = target.get("title") or ""
    kind = _tab_kind(title)
    active = title
    tab_hwnd = None
    texts, current = [], -1
    if IS_WINDOWS:
        for child in proteus_child_controls(target["hwnd"]):
            if child["class"] == "SysTabControl32":
                tab_hwnd = child["hwnd"]
                break
        if tab_hwnd:
            texts, current = _tab_texts(tab_hwnd)
            if 0 <= current < len(texts) and texts[current]:
                active = texts[current]
                kind = _tab_kind(active) or kind
    return kind, active, tab_hwnd, texts


_DOC_TAB_CLASS = "LX_APPLN_DClkNoDC"
_SCHEMATIC_TAB_INSET = 80


def schematic_tab_click_point(rect):
    """First document tab on the Proteus 8.16 strip. rect is (left, top, right, bottom)."""
    left, top, right, bottom = rect
    return int(left) + _SCHEMATIC_TAB_INSET, (int(top) + int(bottom)) // 2


def find_doc_tab_strip(children):
    """The wide untitled LX_APPLN_DClkNoDC bar. SysTabControl32 is not used on 8.16."""
    strips = [child for child in children or [] if child.get("class") == _DOC_TAB_CLASS]
    wide = [
        child for child in strips
        if (child["rect"][2] - child["rect"][0]) > 400 and (child["rect"][3] - child["rect"][1]) < 80
    ]
    if wide:
        return max(wide, key=lambda child: child["rect"][2] - child["rect"][0])
    return strips[0] if strips else None


def _click_schematic_child(main_hwnd):
    for child in proteus_child_controls(main_hwnd):
        if _tab_kind(child.get("text") or "") != "schematic":
            continue
        left, top, right, bottom = child["rect"]
        if right <= left or bottom <= top:
            continue
        send_mouse_click((left + right) // 2, (top + bottom) // 2)
        return True
    return False


def _ensure_schematic_capture(target, auto_switch=True):
    """Simulation keys hit whatever document tab is active. Project Notes ignores them.

    auto_switch tries the Schematic Capture tab first. wrong_tab is the result
    when that click does not change the view.
    """
    title = target.get("title") or ""
    kind, active, tab_hwnd, texts = _view_kind(target)
    if kind == "schematic":
        return target, None
    if not auto_switch:
        if kind == "notes":
            return None, {
                "status": "wrong_tab",
                "error": "Proteus is on the Project Notes tab. Simulation keys need Schematic Capture.",
                "active_tab": active,
                "target_window": title,
            }
        return target, None
    switched = False
    if tab_hwnd:
        for index, text in enumerate(texts):
            if _tab_kind(text) != "schematic":
                continue
            _click_tab(tab_hwnd, index)
            switched = True
            break
    if not switched:
        switched = _click_schematic_child(target["hwnd"])
    if not switched and IS_WINDOWS:
        strip = find_doc_tab_strip(proteus_child_controls(target["hwnd"]))
        if strip:
            x, y = schematic_tab_click_point(strip["rect"])
            send_mouse_click(x, y)
            switched = True
    if switched:
        time.sleep(0.4)
        refreshed = target
        for window in find_proteus_windows():
            if window["hwnd"] == target["hwnd"]:
                refreshed = dict(target)
                refreshed["title"] = window["title"]
                break
        kind, active, _tab_hwnd, _texts = _view_kind(refreshed)
        if kind == "schematic":
            refreshed["foreground"] = force_foreground(target["hwnd"])
            return refreshed, None
        target = refreshed
    if kind == "notes" or _tab_kind(active) == "notes":
        return None, {
            "status": "wrong_tab",
            "error": "Proteus is on the Project Notes tab. Simulation keys need Schematic Capture.",
            "active_tab": active,
            "target_window": title,
        }
    return target, None


def _prepare(tool_label, require_schematic=False, auto_switch=True):
    if not IS_WINDOWS:
        return None, {"error": "Only supported on Windows."}
    target = focus_proteus()
    if not target:
        return None, {"error": "Proteus is not running or no active window found."}
    if require_schematic:
        target, tab_err = _ensure_schematic_capture(target, auto_switch=auto_switch)
        if tab_err:
            return None, tab_err
    return target, None


def _flag(args, name, default=False):
    if not isinstance(args, dict) or name not in args or args.get(name) is None:
        return default
    value = args.get(name)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off")
    return bool(value)


def tool_proteus_start_sim(args):
    """Start or resume interactive circuit simulation (sends F12)."""
    if not isinstance(args, dict):
        args = {}
    target, err = _prepare("start", require_schematic=True, auto_switch=_flag(args, "auto_switch", True))
    if err:
        return err
    before = _sim_snapshot(target)
    key_sent_at = time.time()
    sent, total = send_chord([], VK_F12)
    after = _wait_for_state(target, {"running"})
    return {
        "status": "simulation_running" if after["state"] == "running" else "start_sent_not_verified",
        "action": "sent_F12",
        "events_sent": f"{sent}/{total}",
        "key_sent_at": key_sent_at,
        "foreground": bool(target.get("foreground")),
        "state_before": before["state"],
        "state_after": after["state"],
        "status_bar": after["status_bar"],
        "message_count": after["message_count"],
        "clock_before": before.get("clock_seconds"),
        "target_window": target["title"],
    }


def tool_proteus_stop_sim(args):
    """Stop interactive circuit simulation (Proteus shortcut: Shift+Pause), then verify via the status bar.

    Falls back to clicking the Stop button on the Animation toolbar if Shift+Pause did not stop it.
    """
    target, err = _prepare("stop", require_schematic=True)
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

    # Shift+Pause does not stop a paused session. Click Stop first in that case.
    if stop_clicks_first(before["state"], args.get("no_fallback")):
        click = click_animation_stop(target["hwnd"])
        after = _wait_for_state(target, {"stopped"})
        attempts.append({"method": "click Animation toolbar Stop button", "detail": click,
                         "state_after": after["state"]})
        if after["state"] != "stopped":
            sent, total = send_chord([VK_LSHIFT], VK_PAUSE)
            after = _wait_for_state(target, {"stopped"})
            attempts.append({"method": "Shift+Pause (SendInput)", "events_sent": f"{sent}/{total}",
                             "state_after": after["state"]})
    else:
        sent, total = send_chord([VK_LSHIFT], VK_PAUSE)
        time.sleep(0.35)
        after = _wait_for_state(target, {"stopped"})
        if after["state"] == "running":
            time.sleep(0.45)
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


def pause_plan(state):
    """Pause pauses a running sim. A paused sim resumes with F12, not another Pause."""
    if state == "paused":
        return {"vk": "F12", "action": "sent_F12", "success": "resumed", "wanted": "running"}
    return {"vk": "PAUSE", "action": "sent_PAUSE", "success": "simulation_paused", "wanted": "paused"}


def stop_clicks_first(state, no_fallback=False):
    """Shift+Pause leaves a paused simulation paused. Click Stop first."""
    return state == "paused" and not no_fallback


def tool_proteus_pause_sim(_args):
    """Pause a running simulation with Pause, or resume a paused one with F12.

    Proteus does not toggle on Pause. Pause pauses, and F12 resumes.
    assume_running skips the status read before the key so the sim does not
    keep going through another OCR pass.
    """
    if not isinstance(_args, dict):
        _args = {}
    target, err = _prepare("pause", require_schematic=True)
    if err:
        return err
    if _args.get("assume_running"):
        before = {"state": "running", "status_bar": None, "message_count": None}
    else:
        before = _sim_snapshot(target)
    plan = pause_plan(before["state"])
    latency = None
    if plan["vk"] == "F12":
        sent, total = send_chord([], VK_F12)
        after = _wait_for_state(target, {plan["wanted"]})
        status = plan["success"] if after["state"] == plan["wanted"] else "resume_sent_unverified"
    else:
        key_at = time.time()
        sent, total = send_chord([], VK_PAUSE)
        time.sleep(0.5)
        latency = round(time.time() - key_at, 3)
        after = _sim_snapshot(target)
        if after["state"] == plan["wanted"]:
            status = plan["success"]
        elif after["state"] == "unknown":
            status = "pause_sent_unverified"
        else:
            status = "simulation_" + after["state"]
    action = plan["action"]
    result = {
        "status": status,
        "action": action,
        "events_sent": f"{sent}/{total}",
        "foreground": bool(target.get("foreground")),
        "state_before": before["state"],
        "state_after": after["state"],
        "status_bar": after["status_bar"],
        "message_count": after["message_count"],
        "target_window": target["title"],
    }
    if latency is not None:
        result["pause_latency_seconds"] = latency
    return result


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

            parsed = read_project(str(p))
            return {
                "file_path": str(p),
                "is_valid_proteus_project": bool(parsed.get("is_valid_proteus_project")),
                "entries": entries,
                "files": files_info,
                "project_xml": project_xml,
                "sheets": parsed.get("sheets", []),
                "component_count": len(parsed.get("components") or []),
                "net_count": len(parsed.get("nets") or []),
                "warnings": parsed.get("warnings", []),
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

    shown = samples[:50]
    return {
        "total": len(samples),
        "returned": len(shown),
        "truncated": len(samples) > len(shown),
        "samples": shown,
    }


def _remaining_proteus():
    return [{"pid": window["pid"], "title": window["title"]} for window in find_proteus_windows()]


def _taskkill_image(image):
    completed = subprocess.run(["taskkill", "/F", "/IM", image], capture_output=True, text=True)
    return {"image": image, "returncode": completed.returncode}


def tool_proteus_close(args):
    """Close running Proteus 8 instances.

    WM_CLOSE is sent first. taskkill is only the fallback when a window is
    still open, and the result says whether anything is still running.
    """
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}

    force = bool(args.get("force", False))
    wins = find_proteus_windows()
    pids = sorted({window["pid"] for window in wins})
    if not wins and not force:
        return {"status": "not_running", "pids": []}
    if not force:
        blocked = _blocked_by_dialog(wins, pids)
        if blocked:
            return blocked

    remaining_windows = wins
    for _ in range(4):
        for window in remaining_windows:
            user32.PostMessageW(window["hwnd"], WM_CLOSE, 0, 0)
        time.sleep(0.6)
        remaining_windows = find_proteus_windows()
        if not remaining_windows:
            break
    if not force:
        blocked = _blocked_by_dialog(remaining_windows, pids)
        if blocked:
            return blocked
    remaining = [{"pid": window["pid"], "title": window["title"]} for window in remaining_windows]
    if not remaining:
        return {"status": "closed", "pids": pids, "method": "WM_CLOSE"}
    if not force:
        return {
            "error": "Proteus is still open after WM_CLOSE.",
            "status": "close_sent_still_open",
            "pids": pids,
            "remaining": remaining,
        }

    killed = [_taskkill_image(image) for image in ("PDS.EXE", "ISIS.EXE", "ARES.EXE")]
    time.sleep(0.4)
    remaining = _remaining_proteus()
    if remaining:
        return {
            "status": "force_failed",
            "pids": pids,
            "taskkill": killed,
            "remaining": remaining,
        }
    return {"status": "force_killed", "pids": pids, "method": "taskkill", "taskkill": killed}


def choose_models_dir(program_data, install_path, exists=os.path.isdir):
    """PROSPICE model DLLs live under ProgramData, not the install DATA tree."""
    candidates = []
    if program_data:
        candidates.append(os.path.join(program_data, "MODELS"))
    for letter in _existing_drive_letters():
        candidates.append(os.path.join(
            f"{letter}:\\", "ProgramData", "Labcenter Electronics", "Proteus 8 Professional", "MODELS"
        ))
    if install_path:
        root = install_path
        if os.path.basename(install_path.rstrip("\\/")).upper() == "BIN":
            root = os.path.dirname(install_path)
        candidates.append(os.path.join(root, "DATA", "MODELS"))
    seen = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if exists(path):
            return path
    return ""


def _directory_snapshot(directory):
    found = {}
    if not directory or not os.path.isdir(directory):
        return found
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            found[os.path.normcase(path)] = os.path.getmtime(path)
    return found


def _new_files(before, directory, ignore=None):
    ignore = {os.path.normcase(path) for path in (ignore or set())}
    after = _directory_snapshot(directory)
    created = []
    for path, mtime in after.items():
        if path in ignore:
            continue
        if path not in before or mtime > before.get(path, 0):
            created.append(path)
    return created


def classify_prospice_log(stdout):
    """Split PROSPICE's #I/#W/#E/#F lines. A zero exit code with #E or #F is a failure."""
    info, warnings, errors, fatal = [], [], [], []
    for line in (stdout or "").splitlines():
        if line.startswith("#I:"):
            info.append(line[3:].strip())
        elif line.startswith("#W:"):
            warnings.append(line[3:].strip())
        elif line.startswith("#E:"):
            errors.append(line[3:].strip())
        elif line.startswith("#F:") or line.startswith("#X:"):
            fatal.append(line[3:].strip())
    return {"info": info, "warnings": warnings, "errors": errors, "fatal": fatal}


def coerce_tool_args(args):
    """Accept an object, or a JSON object string when a client quoted the payload."""
    if args is None:
        return {}
    if isinstance(args, str):
        text = args.strip().lstrip("\ufeff")
        if not text:
            return {}
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("tool arguments must be a JSON object")
        return parsed
    if not isinstance(args, dict):
        raise ValueError("tool arguments must be a JSON object")
    return args


def _cap(items, limit=200):
    items = list(items or [])
    return items[:limit], len(items) > limit


def tool_proteus_read_project(args):
    """List sheets, parts, nets and a BOM from a .pdsprj file. Does not launch Proteus."""
    project_path = args.get("project_path")
    if not project_path:
        return {"error": "project_path is required"}
    report = read_project(project_path)
    if report.get("error"):
        return report
    components, components_truncated = _cap(report.get("components"))
    nets, nets_truncated = _cap(report.get("nets"))
    report["components"] = components
    report["nets"] = nets
    report["truncated"] = components_truncated or nets_truncated
    return report


def tool_proteus_wait_sim(args):
    """Poll the status bar until the simulation reaches a state, or the timeout elapses."""
    wanted = args.get("state")
    if wanted not in {"running", "paused", "stopped"}:
        return {"error": "state must be running, paused, or stopped"}
    try:
        timeout = float(args.get("timeout_seconds", 10))
    except (TypeError, ValueError):
        return {"error": "timeout_seconds must be a number"}
    if timeout <= 0:
        return {"error": "timeout_seconds must be greater than zero"}
    target, err = _prepare("wait")
    if err:
        return err
    after = _wait_for_state(target, {wanted}, timeout=timeout)
    return {
        "status": "matched" if after["state"] == wanted else "timed_out",
        "wanted": wanted,
        "state": after["state"],
        "status_bar": after["status_bar"],
        "message_count": after["message_count"],
        "target_window": target["title"],
        "foreground": bool(target.get("foreground")),
    }


def tool_proteus_read_messages(args):
    """Read the status-bar animation text and message count. Does not send keys."""
    target, err = _prepare("messages")
    if err:
        return err
    state = read_sim_state(target["hwnd"])
    return {
        "status": "status_bar_read" if state["status_bar"] is not None else "ocr_unavailable",
        "state": state["state"],
        "status_bar": state["status_bar"],
        "message_count": state["message_count"],
        "text_source": state.get("text_source"),
        "clock_seconds": state.get("clock_seconds"),
        "target_window": target["title"],
        "note": "Cursor x/y readouts are removed. text_source says whether the text came from the status control, glyph templates, or OCR.",
    }


def tool_proteus_probe_status_bar(args):
    """Dump how the status bar can be read, so a hardware test can see which method works."""
    global _DIRECT_STATUS
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows.", "custom_drawn": None}
    target, err = _prepare("probe")
    if err:
        return err
    children = []
    status_parts = []
    for child in proteus_child_controls(target["hwnd"]):
        if len(children) < 80:
            children.append({
                "hwnd": child["hwnd"],
                "class": child.get("class"),
                "text": child.get("text") or "",
                "rect": list(child["rect"]),
            })
        class_name = (child.get("class") or "").lower()
        if any(name in class_name for name in _STATUS_CLASSES):
            status_parts.append({
                "hwnd": child["hwnd"],
                "class": child.get("class"),
                "wm_gettext": child.get("text") or "",
                "sb_gettext": _statusbar_texts(child["hwnd"]),
            })
    uia = _uia_texts(target["hwnd"])
    native = _native_status_text(target["hwnd"])
    got_text = bool(native) or bool(uia.get("texts")) or any(
        part.get("sb_gettext") or part.get("wm_gettext") for part in status_parts
    )
    _DIRECT_STATUS = bool(got_text)
    return {
        "target_window": target["title"],
        "children": children,
        "statusbar_controls": status_parts,
        "uia": uia,
        "native_text": strip_cursor_fields(native) if native else None,
        "templates_loaded": sorted(_CLOCK_TEMPLATES.keys()),
        "custom_drawn": not got_text,
        "direct_read": "available" if got_text else "unavailable",
        "note": (
            "At least one method returned text."
            if got_text else
            "Direct status-bar reads are unavailable. Proteus draws this status bar itself."
        ),
    }


def tool_proteus_calibrate_clock(args):
    """Learn digit glyphs from the clock crop. The on-screen clock must show `known`."""
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}
    known = (args or {}).get("known") or "00:00:00.000000"
    target, err = _prepare("calibrate")
    if err:
        return err
    state = read_sim_state(target["hwnd"])
    if state.get("state") != "paused":
        return {
            "error": "Pause the simulation before calibrating. The idle status bar has no clock, and a running clock moves between glyphs.",
            "state": state.get("state"),
            "status_bar": state.get("status_bar"),
        }
    rows = _clock_bits(target["hwnd"], state.get("status_bar") or "PAUSED:")
    if not rows:
        return {"error": "Could not capture a binarized clock crop.", "known": known}
    templates, info = calibrate_templates(rows, known)
    if not templates:
        return {
            "error": "Glyph count does not match the known clock text. The crop may still include more than the digits.",
            "known": known,
            "glyph_rows": len(rows),
            "rows_trimmed": info["rows_trimmed"],
            "cols_trimmed": info["cols_trimmed"],
            "glyph_count": info["glyph_count"],
            "rejected": info.get("rejected"),
        }
    merged = merge_templates(_CLOCK_TEMPLATES, templates)
    _CLOCK_TEMPLATES.clear()
    _CLOCK_TEMPLATES.update(merged)
    try:
        with open(_template_path(), "w", encoding="utf-8") as handle:
            json.dump({"version": TEMPLATE_VERSION, "glyphs": merged}, handle)
    except OSError:
        pass
    missing = missing_digits(merged)
    return {
        "status": "calibrated",
        "known": known,
        "glyphs": sorted(merged.keys()),
        "learned": sorted(templates.keys()),
        "missing_digits": missing,
        "rows_trimmed": info["rows_trimmed"],
        "cols_trimmed": info["cols_trimmed"],
        "saved": _template_path(),
    }


def tool_proteus_collect_clock_digits(args):
    """Merge glyphs from several paused frames. Digits that were not on screen are not invented."""
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}
    try:
        steps = int((args or {}).get("steps") or 4)
    except (TypeError, ValueError):
        return {"error": "steps must be an integer"}
    steps = max(1, min(steps, 8))
    target, err = _prepare("collect")
    if err:
        return err
    state = read_sim_state(target["hwnd"])
    if state.get("state") == "running":
        tool_proteus_pause_sim({"assume_running": True})
    frames = []
    supplied = (args or {}).get("known")
    for index in range(steps):
        state = read_sim_state(target["hwnd"])
        if state.get("state") != "paused":
            frames.append({"step": index, "error": "not paused", "state": state.get("state")})
            break
        known = supplied if index == 0 and supplied else None
        if not known:
            ocr = ocr_clock_field(target["hwnd"], state.get("status_bar") or "PAUSED:")
            known = _format_clock(elapsed_seconds(ocr)) if ocr else None
        if not known:
            frames.append({"step": index, "skipped": "clock text did not parse"})
        else:
            result = tool_proteus_calibrate_clock({"known": known})
            frames.append({
                "step": index,
                "known": known,
                "status": result.get("status"),
                "error": result.get("error"),
                "learned": result.get("learned"),
                "missing_digits": result.get("missing_digits"),
            })
        if not missing_digits(_CLOCK_TEMPLATES):
            break
        if index + 1 == steps:
            break
        tool_proteus_pause_sim({})
        time.sleep(1.2)
        tool_proteus_pause_sim({"assume_running": True})
    return {
        "glyphs": sorted(_CLOCK_TEMPLATES.keys()),
        "missing_digits": missing_digits(_CLOCK_TEMPLATES),
        "frames": frames,
    }


def _elapsed_seconds(status_bar):
    return elapsed_seconds(status_bar)


def run_for_elapsed(clock_seconds, wall_seconds, target_seconds, lead=WALL_LEAD_S):
    """Use a real clock when it reaches the target. Wall time is not reported as sim time."""
    if clock_seconds is not None:
        if clock_seconds >= target_seconds:
            return clock_seconds, "clock"
        return None, None
    if wall_seconds is not None and wall_seconds >= wall_limit(target_seconds, None, lead):
        return None, "sim_time_unknown"
    return None, None


def run_for_sleep(ocr_seconds, wall_seconds, target_seconds, lead=0.0):
    """Poll faster as the clock, or the early wall-clock fallback, nears the target."""
    remaining = None
    if ocr_seconds is not None:
        remaining = target_seconds - ocr_seconds
    elif wall_seconds is not None:
        remaining = (target_seconds - lead) - wall_seconds
    if remaining is None:
        return 0.25
    if remaining <= 0.4:
        return 0.05
    if remaining <= 1.0:
        return 0.1
    return 0.25


def tool_proteus_run_for(args):
    """Start the simulation, wait until the status bar reaches N seconds, then pause.

    Uses the existing F12 and Pause tools. It does not change their key chords.
    """
    global _PLAN_LEAD
    try:
        seconds = float(args.get("seconds"))
    except (TypeError, ValueError):
        return {"error": "seconds is required and must be a number"}
    if seconds <= 0:
        return {"error": "seconds must be greater than zero"}
    try:
        timeout = float(args.get("timeout_seconds", seconds + 15))
    except (TypeError, ValueError):
        return {"error": "timeout_seconds must be a number"}
    started = tool_proteus_start_sim({})
    if started.get("error") or started.get("state_after") != "running":
        return {"status": "run_not_confirmed", "start": started}
    deadline = time.time() + timeout
    # Count from the F12 key, including the time start spent confirming ANIMATING.
    wall_started = started.get("key_sent_at") or time.time()
    # Clock on screen before F12. elapsed_seconds is the advance from here, not the absolute clock.
    start_clock = started.get("clock_before")
    reset_clock_monotonic()
    last = {"status_bar": strip_cursor_fields(started.get("status_bar")), "state": started.get("state_after"), "clock_seconds": start_clock if start_clock is not None else _elapsed_seconds(started.get("status_bar")), "text_source": "start"}
    ocr_raw = []
    if last.get("status_bar"):
        ocr_raw.append(last["status_bar"])

    def _remember(text):
        cleaned = strip_cursor_fields(text) if text else ""
        if cleaned:
            ocr_raw.append(cleaned)
        return cleaned

    def _wall():
        return time.time() - wall_started

    def _duration(clock):
        return run_elapsed(start_clock, clock)

    def _note_clock(clock):
        global _PLAN_LEAD
        updated = update_plan_lead(_PLAN_LEAD, _duration(clock), seconds)
        _PLAN_LEAD = updated
        if _duration(clock) is not None:
            _save_plan_lead()

    def _pause_now():
        issued = _wall()
        paused = tool_proteus_pause_sim({"assume_running": True})
        return paused, issued

    def _step_if_short(hwnd, paused, issued):
        """Resume in short steps when a real clock shows the early pause was short."""
        after = read_sim_state(hwnd)
        _remember(after.get("status_bar"))
        clock = after.get("clock_seconds")
        if step_remainder(_duration(clock), seconds, _PLAN_LEAD) != "resume":
            return paused, after, clock, issued
        tool_proteus_pause_sim({})
        for _step in range(8):
            if time.time() >= deadline:
                break
            time.sleep(0.08)
            after = read_sim_state(hwnd, allow_ocr=not _CLOCK_TEMPLATES)
            _remember(after.get("status_bar"))
            clock = after.get("clock_seconds")
            if step_remainder(_duration(clock), seconds, 0.12) != "resume":
                break
        paused, issued = _pause_now()
        return paused, after, clock, issued

    def _note_rate(clock_after, issued):
        global _SIM_WALL_RATE
        rate = sim_wall_rate(last.get("clock_seconds"), clock_after, issued)
        if rate is None:
            return
        _SIM_WALL_RATE = rate
        _save_plan_lead()

    def _done(paused, after, clock, issued, source):
        global _SIM_WALL_RATE
        _note_clock(clock)
        _note_rate(clock, issued)
        # Wall time is not the simulation clock. Only a real reading is elapsed_seconds.
        rate = _SIM_WALL_RATE or DEFAULT_SIM_WALL_RATE
        return {
            "status": "ran_and_paused" if clock is not None else "paused_sim_time_unknown",
            "elapsed_seconds": _duration(clock),
            "clock_seconds": clock,
            "clock_at_start": start_clock,
            "wall_seconds": round(_wall(), 3),
            "elapsed_source": "clock" if clock is not None else "sim_time_unknown",
            "approximate": clock is None,
            "sim_wall_rate": rate,
            "pause_latency_seconds": None if not paused else paused.get("pause_latency_seconds"),
            "plan_lead_seconds": _PLAN_LEAD,
            "note": "No simulation clock was read, so this is not a sim-time pause. elapsed_seconds is unknown. wall_seconds is not sim time. The fallback waits target/0.78 wall seconds." if clock is None else None,
            "ocr_text": " | ".join(ocr_raw)[-800:],
            "start": started,
            "pause": paused,
            "status_bar": None if not after else after.get("status_bar"),
        }

    while time.time() < deadline:
        target = focus_proteus()
        if not target:
            return {"status": "proteus_disappeared", "start": started, "last": last, "ocr_text": " | ".join(ocr_raw)[-800:]}
        # No glyph templates and no clock yet: do not OCR on every tick.
        if not _CLOCK_TEMPLATES and last.get("clock_seconds") is None:
            limit = wall_limit(seconds, _SIM_WALL_RATE, _PLAN_LEAD)
            if _wall() >= limit:
                paused, issued = _pause_now()
                paused, after, clock, issued = _step_if_short(target["hwnd"], paused, issued)
                return _done(paused, after, clock, issued, after.get("text_source") if after else None)
            remaining = limit - _wall()
            time.sleep(0.05 if remaining < 0.4 else 0.1)
            continue
        last = read_sim_state(target["hwnd"], allow_ocr=not _CLOCK_TEMPLATES)
        _remember(last.get("status_bar"))
        clock = last.get("clock_seconds")
        if clock is None and last.get("text_source") == "ocr":
            clock_text = ocr_clock_field(target["hwnd"], last.get("status_bar") or "")
            _remember(clock_text)
            clock = accept_monotonic(_elapsed_seconds(clock_text))
        phase = run_control(_duration(clock), seconds, _PLAN_LEAD)
        if phase == "no_clock" and _wall() >= wall_limit(seconds, _SIM_WALL_RATE, _PLAN_LEAD):
            phase = "pause"
        if phase == "pause":
            paused, issued = _pause_now()
            paused, after, clock, issued = _step_if_short(target["hwnd"], paused, issued)
            source = "clock" if clock is not None else (after.get("text_source") if after else None)
            return _done(paused, after, clock, issued, source)
        duration = _duration(clock)
        if duration is None:
            time.sleep(0.12)
        else:
            remaining = (seconds - _PLAN_LEAD) - duration
            # Poll the sim clock closely enough that the pause lands within about 0.1 s.
            if remaining <= 0.25:
                time.sleep(0.02)
            elif remaining <= 0.6:
                time.sleep(0.05)
            else:
                time.sleep(0.12)
    return {
        "status": "timed_out",
        "start": started,
        "status_bar": None if not last else last.get("status_bar"),
        "ocr_text": " | ".join(ocr_raw)[-800:],
        "wall_seconds": round(_wall(), 3),
        "elapsed_seconds": None,
        "elapsed_source": "sim_time_unknown" if last.get("clock_seconds") is None else last.get("text_source"),
    }


def tool_proteus_screenshot(args):
    """Save a PNG of the Proteus window using the same capture helper as status OCR."""
    if not IS_WINDOWS:
        return {"error": "Only supported on Windows."}
    if not os.path.exists(OCR_SCRIPT):
        return {"error": "ocr_region.ps1 was not found next to server.py or at the legacy path."}
    target, err = _prepare("screenshot")
    if err:
        return err
    rect = wintypes.RECT()
    user32.GetWindowRect(target["hwnd"], ctypes.byref(rect))
    output = args.get("output_path") or os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_window.png")
    code, ocr_text, err_text = _run_ocr_script(rect.left, rect.top, rect.right, rect.bottom, output)
    if code != 0 or not os.path.exists(output):
        return {
            "error": "screenshot helper failed",
            "returncode": code,
            "stderr": err_text[:2000],
        }
    return {
        "status": "saved",
        "output_path": output,
        "ocr_text": ocr_text,
        "target_window": target["title"],
        "foreground": bool(target.get("foreground")),
    }


def _kill_process_tree(pid):
    """Stop PROSPICE and any child processes it spawned."""
    if not pid:
        return
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, text=True)
        return
    try:
        os.kill(pid, 15)
    except OSError:
        pass


def prospice_timeout_payload(timeout, stdout, stderr):
    text = _output_text(stdout)
    err = _output_text(stderr)
    return {
        "status": "prospice_timeout",
        "timeout_seconds": timeout,
        "stdout": text[-8000:],
        "stderr": err[-4000:],
        "log_tail": text[-2000:],
        "killed": True,
    }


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

    timeout = args.get("timeout_seconds", 30)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        return {"error": "timeout_seconds must be a number"}
    if timeout <= 0:
        return {"error": "timeout_seconds must be greater than zero"}

    env = os.environ.copy()
    if not env.get("MODELS"):
        models = choose_models_dir(PATHS.get("program_data") or "", PATHS.get("install_path") or "")
        if models:
            env["MODELS"] = models

    before = _directory_snapshot(str(p.parent))
    cmd = [prospice, str(p)]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", env=env,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_process_tree(proc.pid)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return prospice_timeout_payload(timeout, exc.stdout, exc.stderr)
    result_stdout = stdout or ""
    result_stderr = stderr or ""
    class _Result:
        def __init__(self, code, out, err):
            self.returncode = code
            self.stdout = out
            self.stderr = err
    result = _Result(proc.returncode, result_stdout, result_stderr)
    log = classify_prospice_log(result.stdout or "")
    status = "prospice_finished" if result.returncode == 0 and not log["errors"] and not log["fatal"] else "prospice_failed"
    new_files = _new_files(before, str(p.parent), ignore={str(p)})
    payload = {
        "status": status,
        "returncode": result.returncode,
        "stdout": (result.stdout or "")[:8000],
        "stderr": (result.stderr or "")[:4000],
        "stdout_truncated": len(result.stdout or "") > 8000,
        "messages": log,
        "models": env.get("MODELS") or "",
    }
    if status == "prospice_finished":
        if new_files:
            payload["results_files"] = new_files
        else:
            payload["results_note"] = "no results were produced"
    return payload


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
                },
                "dismiss_dialogs": {
                    "type": "boolean",
                    "description": "When true, click No on a known Labcenter report dialog. Never ticks Don't ask again. Default false."
                }
            },
            "required": []
        },
        "handler": tool_proteus_launch,
    },
    {
        "name": "proteus_start_sim",
        "description": "Start or resume interactive simulation in the Schematic Capture tab (F12). auto_switch selects that tab first (default true). Returns wrong_tab if Project Notes stays active.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "auto_switch": {
                    "type": "boolean",
                    "description": "Select the Schematic Capture tab before sending F12. Default true."
                }
            },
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
        "description": "Ask Proteus to close with WM_CLOSE. If force is true and a window is still open, fall back to taskkill and report whether anything remains.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {
                    "type": "boolean",
                    "description": "After WM_CLOSE, taskkill PDS.EXE, ISIS.EXE and ARES.EXE if a window remains. Default false."
                }
            },
            "required": []
        },
        "handler": tool_proteus_close,
    },
    {
        "name": "proteus_run_prospice",
        "description": "Run PROSPICE.EXE on an SDF netlist. A zero exit code is still a failure when the log contains #E or #F lines.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sdf_path": {
                    "type": "string",
                    "description": "Path to the .sdf netlist file."
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Wall-clock limit. Default 30."
                }
            },
            "required": ["sdf_path"]
        },
        "handler": tool_proteus_run_prospice,
    },
    {
        "name": "proteus_read_project",
        "description": "Read sheets, components, nets, and a BOM from a .pdsprj file without launching Proteus. Format notes credited to Fretzzz/proteus-mcp (MIT).",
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
        "handler": tool_proteus_read_project,
    },
    {
        "name": "proteus_wait_sim",
        "description": "Wait until the status bar shows running, paused, or stopped, or until timeout_seconds elapses. Does not send keys.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state": {
                    "type": "string",
                    "description": "One of running, paused, stopped."
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "How long to poll. Default 10."
                }
            },
            "required": ["state"]
        },
        "handler": tool_proteus_wait_sim,
    },
    {
        "name": "proteus_read_messages",
        "description": "Read the animation status bar and its message count with Windows OCR. Does not send keys.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": []
        },
        "handler": tool_proteus_read_messages,
    },
    {
        "name": "proteus_probe_status_bar",
        "description": "Dump child window classes and any status-bar text from Win32 and UI Automation. Does not send keys. Use this to see whether Proteus exposes the status bar or draws it itself.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
        "handler": tool_proteus_probe_status_bar,
    },
    {
        "name": "proteus_calibrate_clock",
        "description": "Learn the simulation-clock glyphs from the current clock crop. The on-screen clock must show the known text, default 00:00:00.000000.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "known": {
                    "type": "string",
                    "description": "Exact clock text on screen. Default 00:00:00.000000."
                }
            },
            "required": []
        },
        "handler": tool_proteus_calibrate_clock,
    },
    {
        "name": "proteus_collect_clock_digits",
        "description": "Learn clock glyphs from the paused frame, then resume and pause a few times to merge digits that were not on screen. Does not invent missing digits.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "known": {
                    "type": "string",
                    "description": "Exact clock text for the first frame. Later frames use the clock OCR when it parses."
                },
                "steps": {
                    "type": "number",
                    "description": "How many paused frames to learn. Default 4, maximum 8."
                }
            },
            "required": []
        },
        "handler": tool_proteus_collect_clock_digits,
    },
    {
        "name": "proteus_run_for",
        "description": "Start the simulation with F12, wait until the status-bar time reaches seconds, then press Pause. Same chords as proteus_start_sim and proteus_pause_sim.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "seconds": {
                    "type": "number",
                    "description": "Status-bar time to reach before pausing."
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Give up after this many wall-clock seconds. Default is seconds + 15."
                }
            },
            "required": ["seconds"]
        },
        "handler": tool_proteus_run_for,
    },
    {
        "name": "proteus_screenshot",
        "description": "Save a PNG of the Proteus window and return the Windows OCR text of that image.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "description": "PNG path to write. Defaults to a file in TEMP."
                }
            },
            "required": []
        },
        "handler": tool_proteus_screenshot,
    },
]

try:
    from proteus_mcp.schematic import SCHEMATIC_TOOLS
except ImportError:  # running server.py as a loose file
    from schematic import SCHEMATIC_TOOLS

TOOLS.extend(SCHEMATIC_TOOLS)

try:
    from proteus_mcp.pcb import PCB_FILE_TOOLS
    from proteus_mcp.pcb_gui import PCB_GUI_TOOLS
except ImportError:
    from pcb import PCB_FILE_TOOLS
    from pcb_gui import PCB_GUI_TOOLS

TOOLS.extend(PCB_FILE_TOOLS)
TOOLS.extend(PCB_GUI_TOOLS)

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
                    "version": "1.1.0"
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
        try:
            args = coerce_tool_args(params.get("arguments", {}))
        except (json.JSONDecodeError, ValueError) as exc:
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": json.dumps({
                            "error": f"Could not read tool arguments: {exc}. Write the JSON-RPC request to a UTF-8 file and pipe that file in. Inline PowerShell quoting breaks JSON.",
                        }),
                    }],
                    "isError": True,
                },
            })
            return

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
            is_error = isinstance(output, dict) and bool(output.get("error"))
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
                    "isError": is_error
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
            line = line.lstrip("\ufeff").strip()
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
        except json.JSONDecodeError as err:
            sys.stderr.write(
                f"Could not parse JSON ({err}). Write the request to a UTF-8 file and pipe that file in. "
                "Inline PowerShell quoting breaks JSON.\n"
            )
            sys.stderr.flush()
        except Exception as err:
            sys.stderr.write(f"Server error: {err}\n")
            sys.stderr.flush()

    return 0


if __name__ == "__main__":
    sys.exit(main())
