"""Live Proteus GUI backend. ctypes Win32 only; no third-party packages.

Pick Devices on Proteus 8.16 is a Qt dialog, so keyword entry uses clicks and
Unicode SendInput rather than WM_SETTEXT. Native dialogs (Edit Sheet Properties,
Edit Component) use the control ids observed on 8.16 SP3: 257, 513, OK 1.
"""

from __future__ import annotations

import ctypes
import os
import re
import time
from ctypes import wintypes

from proteus_mcp.gui import SchematicGui

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_CLOSE = 0x0010
BM_CLICK = 0x00F5
LB_GETCOUNT = 0x018B
LB_GETTEXT = 0x0189
LB_GETCURSEL = 0x0188
LB_SETCURSEL = 0x0186
MF_BYPOSITION = 0x0400
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
INPUT_KEYBOARD = 1
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_SHIFT = 0x10
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_DELETE = 0x2E
VK_BACK = 0x08
VK_TAB = 0x09
VK_ADD = 0x6B
VK_SUBTRACT = 0x6D

ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetMenu.argtypes = [wintypes.HWND]
user32.GetMenu.restype = wintypes.HMENU
user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
user32.GetSubMenu.restype = wintypes.HMENU
user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
user32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
user32.GetMenuItemID.restype = wintypes.UINT
user32.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]
user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
user32.GetDlgCtrlID.restype = ctypes.c_int
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t

WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

_NAMED_KEYS = {
    "enter": VK_RETURN,
    "esc": VK_ESCAPE,
    "escape": VK_ESCAPE,
    "delete": VK_DELETE,
    "del": VK_DELETE,
    "backspace": VK_BACK,
    "tab": VK_TAB,
    "plus": VK_ADD,
    "minus": VK_SUBTRACT,
    "ctrl": VK_CONTROL,
    "alt": VK_MENU,
    "shift": VK_SHIFT,
}


def _menu_text(menu, index):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetMenuStringW(menu, index, buf, 256, MF_BYPOSITION)
    return (buf.value or "").replace("&", "").strip()


def _norm_menu(text):
    return re.sub(r"\s+", " ", (text or "").replace("&", "")).strip().lower()


def find_menu_id(hwnd, path):
    """Return the WM_COMMAND id for a menu path such as ('Design', 'New Sheet')."""
    menu = user32.GetMenu(hwnd)
    if not menu:
        return None
    wanted = [_norm_menu(part) for part in path]
    for depth, name in enumerate(wanted):
        count = int(user32.GetMenuItemCount(menu) or 0)
        matched = None
        for index in range(count):
            label = _norm_menu(_menu_text(menu, index))
            if not label:
                continue
            if label == name or label.startswith(name) or name in label:
                matched = index
                break
        if matched is None:
            return None
        if depth == len(wanted) - 1:
            item_id = int(user32.GetMenuItemID(menu, matched))
            return item_id if item_id not in (0, 0xFFFFFFFF) else None
        submenu = user32.GetSubMenu(menu, matched)
        if not submenu:
            return None
        menu = submenu
    return None


def list_menu_labels(hwnd, top):
    menu = user32.GetMenu(hwnd)
    if not menu:
        return []
    count = int(user32.GetMenuItemCount(menu) or 0)
    target = None
    wanted = _norm_menu(top)
    for index in range(count):
        if _norm_menu(_menu_text(menu, index)) == wanted:
            target = user32.GetSubMenu(menu, index)
            break
    if not target:
        return []
    labels = []
    for index in range(int(user32.GetMenuItemCount(target) or 0)):
        text = _menu_text(target, index)
        if text:
            labels.append(text)
    return labels


def _window_text(hwnd):
    n = int(user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0) or 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    user32.SendMessageW(hwnd, WM_GETTEXT, n + 1, ctypes.addressof(buf))
    if buf.value:
        return buf.value
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _window_rect(hwnd):
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _send_vk(vk, keyup=False):
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    flags = KEYEVENTF_KEYUP if keyup else 0
    inp.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    arr = (INPUT * 1)(inp)
    user32.SendInput(1, arr, ctypes.sizeof(INPUT))


def _send_unicode(ch):
    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki = KEYBDINPUT(0, ord(ch), flags, 0, 0)
        arr = (INPUT * 1)(inp)
        user32.SendInput(1, arr, ctypes.sizeof(INPUT))
        time.sleep(0.01)


from proteus_mcp.schematic import parse_cursor_coords


class WindowsGui(SchematicGui):
    def __init__(self):
        self._target = None

    def sleep(self, seconds):
        time.sleep(seconds)

    def prepare(self):
        from proteus_mcp import server
        if not server.IS_WINDOWS:
            return None, {"error": "Schematic editing is only supported on Windows."}
        target, err = server._prepare("schematic", require_schematic=True, auto_switch=True)
        if err:
            return None, err
        state = server.read_sim_state(target["hwnd"])
        if state.get("state") in ("running", "paused"):
            return None, {
                "error": "Stop the simulation before editing the schematic.",
                "state": state.get("state"),
                "status_bar": state.get("status_bar"),
            }
        self._target = target
        return target, None

    def _hwnd(self):
        if not self._target:
            return None
        return self._target["hwnd"]

    def invoke_menu(self, *path):
        hwnd = self._hwnd()
        if not hwnd:
            return False
        item_id = find_menu_id(hwnd, path)
        if item_id is None:
            return False
        user32.PostMessageW(hwnd, WM_COMMAND, item_id, 0)
        time.sleep(0.7)
        return True

    def menu_labels(self, top):
        hwnd = self._hwnd()
        if not hwnd:
            return []
        return list_menu_labels(hwnd, top)

    def _proteus_tops(self):
        from proteus_mcp import server
        found = []

        def cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            name = server.process_name(pid.value)
            if name in ("pds.exe", "isis.exe", "ares.exe"):
                found.append(hwnd)
            return True

        user32.EnumWindows(WNDENUMPROC(cb), 0)
        return found

    def find_dialog(self, *needles):
        main = self._hwnd()
        wanted = [n.lower() for n in needles if n]
        for hwnd in self._proteus_tops():
            if main and int(hwnd) == int(main):
                continue
            title = _window_text(hwnd).lower()
            if wanted and all(n in title for n in wanted):
                return int(hwnd)
            if wanted and any(n in title for n in wanted):
                return int(hwnd)
        return None

    def wait_dialog(self, *needles, timeout=6.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            hwnd = self.find_dialog(*needles)
            if hwnd:
                time.sleep(0.25)
                return hwnd
            time.sleep(0.15)
        return None

    def dialog_title(self, hwnd):
        return _window_text(hwnd)

    def _children(self, hwnd):
        from proteus_mcp import server
        return server.proteus_child_controls(hwnd)

    def control(self, dialog, ctrl_id=None, class_substr=None, text_substr=None):
        for child in self._children(dialog):
            if ctrl_id is not None and int(user32.GetDlgCtrlID(child["hwnd"]) or 0) != int(ctrl_id):
                continue
            if class_substr and class_substr.lower() not in (child.get("class") or "").lower():
                continue
            text = (child.get("text") or "").replace("&", "")
            if text_substr and text_substr.lower() not in text.lower():
                continue
            return child["hwnd"]
        return None

    def control_text(self, hwnd):
        return _window_text(hwnd)

    def set_control_text(self, hwnd, text):
        buf = ctypes.create_unicode_buffer(str(text))
        user32.SendMessageW(hwnd, WM_SETTEXT, 0, ctypes.addressof(buf))
        parent = user32.GetParent(hwnd)
        ctrl_id = user32.GetDlgCtrlID(hwnd)
        if parent and ctrl_id:
            user32.SendMessageW(parent, WM_COMMAND, (0x0300 << 16) | (ctrl_id & 0xFFFF), hwnd)
        time.sleep(0.15)
        current = _window_text(hwnd)
        if current == str(text):
            return True
        left, top, right, bottom = _window_rect(hwnd)
        from proteus_mcp import server
        server.send_mouse_click((left + right) // 2, (top + bottom) // 2)
        self.key("ctrl+a")
        self.type_text(str(text))
        time.sleep(0.15)
        return True

    def click_control(self, hwnd):
        user32.PostMessageW(hwnd, BM_CLICK, 0, 0)
        time.sleep(0.35)
        return True

    def dialog_open(self, hwnd):
        return bool(hwnd) and bool(user32.IsWindow(hwnd)) and bool(user32.IsWindowVisible(hwnd))

    def close_dialog_ok(self, hwnd):
        ok = self.control(hwnd, ctrl_id=1, class_substr="Button")
        if not ok:
            ok = self.control(hwnd, class_substr="Button", text_substr="ok")
        if not ok:
            return False
        self.click_control(ok)
        time.sleep(0.35)
        return not self.dialog_open(hwnd)

    def close_dialog_cancel(self, hwnd):
        cancel = self.control(hwnd, ctrl_id=2, class_substr="Button")
        if not cancel:
            cancel = self.control(hwnd, class_substr="Button", text_substr="cancel")
        if cancel:
            self.click_control(cancel)
        else:
            self.key("esc")
        time.sleep(0.3)
        return not self.dialog_open(hwnd)

    def type_text(self, text):
        for ch in str(text):
            if ch == "\n":
                self.key("enter")
                continue
            _send_unicode(ch)
        time.sleep(0.15)

    def key(self, name):
        parts = [p.strip().lower() for p in str(name).split("+") if p.strip()]
        vks = []
        for part in parts:
            if part in _NAMED_KEYS:
                vks.append(_NAMED_KEYS[part])
            elif len(part) == 1:
                vks.append(ord(part.upper()))
            else:
                return False
        for vk in vks:
            _send_vk(vk, False)
            time.sleep(0.03)
        for vk in reversed(vks):
            _send_vk(vk, True)
            time.sleep(0.03)
        time.sleep(0.2)
        return True

    def click(self, x, y, double=False):
        from proteus_mcp import server
        server.send_mouse_click(int(x), int(y))
        if double:
            time.sleep(0.05)
            server.send_mouse_click(int(x), int(y))
        time.sleep(0.25)
        return True

    def move(self, x, y):
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.12)
        return True

    def _selector_list(self):
        hwnd = self._hwnd()
        if not hwnd:
            return None
        lists = []
        for child in self._children(hwnd):
            if (child.get("class") or "") != "ListBox":
                continue
            left, top, right, bottom = child["rect"]
            if right - left < 40 or bottom - top < 40:
                continue
            lists.append(child)
        if not lists:
            return None
        lists.sort(key=lambda item: item["rect"][0])
        return lists[0]["hwnd"]

    def object_selector_items(self):
        handle = self._selector_list()
        if not handle:
            return []
        count = int(user32.SendMessageW(handle, LB_GETCOUNT, 0, 0) or 0)
        items = []
        for index in range(max(count, 0)):
            buf = ctypes.create_unicode_buffer(300)
            user32.SendMessageW(handle, LB_GETTEXT, index, ctypes.addressof(buf))
            if buf.value:
                items.append(buf.value)
        return items

    def select_object(self, name):
        handle = self._selector_list()
        if not handle:
            return False
        items = self.object_selector_items()
        wanted = (name or "").strip().lower()
        index = None
        for i, item in enumerate(items):
            if item.strip().lower() == wanted:
                index = i
                break
        if index is None:
            for i, item in enumerate(items):
                if wanted and wanted in item.strip().lower():
                    index = i
                    break
        if index is None:
            return False
        user32.SendMessageW(handle, LB_SETCURSEL, index, 0)
        left, top, right, bottom = _window_rect(handle)
        item_h = int(user32.SendMessageW(handle, 0x01A1, 0, 0) or 16)  # LB_GETITEMHEIGHT
        top_index = int(user32.SendMessageW(handle, 0x018E, 0, 0) or 0)  # LB_GETTOPINDEX
        y = top + (index - top_index) * max(item_h, 12) + max(item_h, 12) // 2
        from proteus_mcp import server
        server.send_mouse_click(left + 24, y)
        time.sleep(0.2)
        selected = int(user32.SendMessageW(handle, LB_GETCURSEL, 0, 0))
        return selected == index

    def window_title(self):
        hwnd = self._hwnd()
        if not hwnd:
            return ""
        from proteus_mcp import server
        for window in server.find_proteus_windows():
            if window["hwnd"] == hwnd or int(window["hwnd"]) == int(hwnd):
                return window.get("title") or ""
        return _window_text(hwnd)

    def editing_rect(self):
        hwnd = self._hwnd()
        if not hwnd:
            return None
        left, top, right, bottom = _window_rect(hwnd)
        # Leave the mode toolbar, object selector, and status bar out of the sheet.
        return left + 220, top + 140, right - 40, bottom - 50

    def cursor_coords(self):
        from proteus_mcp import server
        hwnd = self._hwnd()
        if not hwnd:
            return None
        left, top, right, bottom = server._status_bar_rect(hwnd)
        out = os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_cursor.png")
        code, text, _err = server._run_ocr_script(left, top, right, bottom, out, preprocess=True)
        if code != 0:
            text = server.ocr_status_bar(hwnd) or ""
        return parse_cursor_coords(text)

    def screenshot_ocr(self, output_path=None):
        from proteus_mcp import server
        result = server.tool_proteus_screenshot({"output_path": output_path} if output_path else {})
        if result.get("error"):
            return result
        return {"ocr_text": result.get("ocr_text") or "", "output_path": result.get("output_path")}

    def sim_state(self):
        from proteus_mcp import server
        hwnd = self._hwnd()
        if not hwnd:
            return {"state": "unknown"}
        return server.read_sim_state(hwnd)

    def leftover_dialogs(self):
        main = self._hwnd()
        titles = []
        for hwnd in self._proteus_tops():
            if main and int(hwnd) == int(main):
                continue
            title = _window_text(hwnd)
            if title:
                titles.append(title)
        return titles
