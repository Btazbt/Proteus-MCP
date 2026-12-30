"""Live Proteus GUI backend. ctypes Win32 only; no third-party packages.

Pick Devices on Proteus 8.16 is a Qt dialog, so keyword entry uses clicks and
Unicode SendInput rather than WM_SETTEXT. Native dialogs (Edit Sheet Properties,
Edit Component) use the control ids observed on 8.16 SP3: 257, 513, OK 1.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import time
from ctypes import wintypes

from proteus_mcp.gui import SchematicGui

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

def _enable_dpi_awareness():
    """Use physical pixels so GetWindowRect and clicks agree on a scaled display."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

_enable_dpi_awareness()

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

# SendInput must use proteus_mcp.server.INPUT. A second Structure class on the
# shared windll user32 object makes server.send_mouse_click raise TypeError.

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
    from proteus_mcp import server
    inp = server.INPUT()
    inp.type = server.INPUT_KEYBOARD
    flags = KEYEVENTF_KEYUP if keyup else 0
    inp.ki = server.KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    arr = (server.INPUT * 1)(inp)
    server.user32.SendInput(1, arr, ctypes.sizeof(server.INPUT))


def _send_unicode(ch):
    from proteus_mcp import server
    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
        inp = server.INPUT()
        inp.type = server.INPUT_KEYBOARD
        inp.ki = server.KEYBDINPUT(0, ord(ch), flags, 0, 0)
        arr = (server.INPUT * 1)(inp)
        server.user32.SendInput(1, arr, ctypes.sizeof(server.INPUT))
        time.sleep(0.01)


from proteus_mcp.schematic import parse_cursor_coords, parse_sheet_status


class WindowsGui(SchematicGui):
    def __init__(self):
        self._target = None
        self._clicks = []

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

    def pcb_layout_active(self):
        """True when the Proteus window title or the selected tab is PCB Layout."""
        from proteus_mcp import server
        hwnd = self._hwnd()
        title = ""
        if hwnd:
            title = _window_text(hwnd)
        if server._tab_kind(title) == "pcb":
            return True
        if not hwnd:
            return False
        for child in server.proteus_child_controls(hwnd):
            if child.get("class") != "SysTabControl32":
                continue
            texts, current = server._tab_texts(child["hwnd"])
            if 0 <= current < len(texts) and server._tab_kind(texts[current]) == "pcb":
                return True
        return False

    def select_pcb_tab(self):
        """Select the PCB Layout tab. Already being on that tab counts as success."""
        from proteus_mcp import server
        if not self._hwnd():
            target, err = server._prepare("pcb", require_schematic=False)
            if err or not target:
                return False
            self._target = target
        if self.pcb_layout_active():
            return True
        hwnd = self._hwnd()
        if self._select_tab_by_text(hwnd, "PCB Layout"):
            time.sleep(0.5)
            if self.pcb_layout_active():
                return True
        if self.invoke_menu("View", "PCB Layout"):
            time.sleep(0.4)
            if self.pcb_layout_active():
                return True
        if self._click_named_control(hwnd, "PCB Layout"):
            time.sleep(0.5)
            if self.pcb_layout_active():
                return True
        return self.pcb_layout_active()

    def _select_tab_by_text(self, hwnd, caption):
        from proteus_mcp import server
        wanted = caption.lower()
        for child in server.proteus_child_controls(hwnd):
            text = (child.get("text") or "").strip()
            if text.lower() == wanted or wanted in text.lower():
                left, top, right, bottom = child["rect"]
                if right > left and bottom > top:
                    server.send_mouse_click((left + right) // 2, (top + bottom) // 2)
                    return True
            if child.get("class") != "SysTabControl32":
                continue
            texts, _current = server._tab_texts(child["hwnd"])
            for index, label in enumerate(texts):
                if wanted not in (label or "").lower():
                    continue
                user32.SendMessageW(child["hwnd"], 0x130C, index, 0)  # TCM_SETCURSEL
                parent = user32.GetParent(child["hwnd"]) or hwnd
                ctrl_id = user32.GetDlgCtrlID(child["hwnd"])

                class NMHDR(ctypes.Structure):
                    _fields_ = [
                        ("hwndFrom", wintypes.HWND),
                        ("idFrom", ctypes.c_size_t),
                        ("code", ctypes.c_int),
                    ]

                notify = NMHDR(child["hwnd"], ctrl_id, -551)  # TCN_SELCHANGE
                user32.SendMessageW(parent, 0x004E, ctrl_id, ctypes.addressof(notify))  # WM_NOTIFY
                server._click_tab(child["hwnd"], index)
                return True
        return False

    def _click_named_control(self, hwnd, caption):
        from proteus_mcp import server
        wanted = caption.lower()
        for child in server.proteus_child_controls(hwnd):
            text = (child.get("text") or "").strip().lower()
            if wanted not in text:
                continue
            left, top, right, bottom = child["rect"]
            if right <= left or bottom <= top:
                continue
            server.send_mouse_click((left + right) // 2, (top + bottom) // 2)
            return True
        return False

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
        self.click((left + right) // 2, (top + bottom) // 2)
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
        if self.dialog_open(hwnd):
            left, top, right, bottom = _window_rect(ok)
            from proteus_mcp import server
            self.click((left + right) // 2, (top + bottom) // 2)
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
        hwnd = self._hwnd()
        if hwnd:
            server.force_foreground(hwnd)
        self._clicks.append((int(x), int(y), bool(double)))
        # Real SendInput click. PostMessage to the canvas is ignored by Proteus.
        server.send_mouse_click(int(x), int(y))
        if double:
            time.sleep(0.06)
            server.send_mouse_click(int(x), int(y))
        time.sleep(0.2)
        return True

    def move(self, x, y):
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.12)
        return True

    def _list_items(self, handle):
        count = int(user32.SendMessageW(handle, LB_GETCOUNT, 0, 0) or 0)
        items = []
        for index in range(max(count, 0)):
            buf = ctypes.create_unicode_buffer(300)
            user32.SendMessageW(handle, LB_GETTEXT, index, ctypes.addressof(buf))
            if buf.value:
                items.append(buf.value)
        return items

    def _selector_list(self):
        hwnd = self._hwnd()
        if not hwnd:
            return None
        children = self._children(hwnd)
        panels = []
        for child in children:
            caption = (child.get("text") or "").strip().upper()
            if caption in ("DEVICES", "TERMINALS") and (child.get("class") or "") == "LX_APPLN_DClkNoDC":
                panels.append(child)
        lists = [child for child in children if (child.get("class") or "") == "ListBox"]
        for panel in panels:
            pl, pt, pr, pb = panel["rect"]
            for child in lists:
                left, top, right, bottom = child["rect"]
                if left >= pl - 4 and right <= pr + 4 and top >= pt - 4 and bottom <= pb + 8:
                    return child["hwnd"]
        # Fallback: the tall ListBox on the left side of the schematic window.
        left_lists = []
        main = _window_rect(hwnd)
        for child in lists:
            left, top, right, bottom = child["rect"]
            if right - left >= 40 and bottom - top >= 80 and left < main[0] + 220:
                left_lists.append(child)
        if left_lists:
            left_lists.sort(key=lambda item: item["rect"][3] - item["rect"][1], reverse=True)
            return left_lists[0]["hwnd"]
        return None

    def object_selector_items(self):
        handle = self._selector_list()
        if not handle:
            return []
        return self._list_items(handle)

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
        self.click(left + 24, y)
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

    def _canvas_rect(self):
        hwnd = self._hwnd()
        if not hwnd:
            return None
        main = _window_rect(hwnd)
        best = None
        best_area = 0
        for child in self._children(hwnd):
            if (child.get("class") or "") == "LX_APPLN_OwnDC":
                left, top, right, bottom = child["rect"]
                if right - left > 200 and bottom - top > 200:
                    return left, top, right, bottom
            left, top, right, bottom = child["rect"]
            width, height = right - left, bottom - top
            if width < 200 or height < 200:
                continue
            class_name = (child.get("class") or "").lower()
            if class_name in ("toolbarwindow32", "listbox", "systabcontrol32", "button"):
                continue
            if left < main[0] + 80:
                continue
            area = width * height
            if area > best_area:
                best = (left, top, right, bottom)
                best_area = area
        return best

    def editing_rect(self):
        canvas = self._canvas_rect()
        if canvas:
            return canvas
        hwnd = self._hwnd()
        if not hwnd:
            return None
        left, top, right, bottom = _window_rect(hwnd)
        return left + 220, top + 140, right - 40, bottom - 50

    def window_rect(self, hwnd):
        if not hwnd:
            return None
        return _window_rect(hwnd)

    def dialog_texts(self, hwnd):
        texts = []
        title = _window_text(hwnd)
        if title:
            texts.append(title)
        for child in self._children(hwnd):
            text = (child.get("text") or "").strip()
            if text:
                texts.append(text)
            live = _window_text(child["hwnd"]).strip()
            if live and live not in texts:
                texts.append(live)
        return texts

    def _bottom_bar_rect(self, right_only=False):
        hwnd = self._hwnd()
        left, top, right, bottom = _window_rect(hwnd)
        bar_top = bottom - 32
        bar_bottom = bottom - 2
        if right_only:
            return max(left, right - 320), bar_top, right - 4, bar_bottom
        return left + 80, bar_top, right - 4, bar_bottom

    def _ocr_rect(self, rect, name):
        from proteus_mcp import server
        out = os.path.join(os.environ.get("TEMP", "."), name)
        code, text, _err = server._run_ocr_script(*rect, out, preprocess=True)
        if code != 0:
            return ""
        return text or ""

    def _status_panes(self):
        """Owner-drawn status children. Left pane is the sheet, right pane is the cursor."""
        hwnd = self._hwnd()
        if not hwnd:
            return None, None
        rebars = [
            child for child in self._children(hwnd)
            if (child.get("class") or "") == "ReBarWindow32"
        ]
        if not rebars:
            return None, None
        rebars.sort(key=lambda item: item["rect"][1], reverse=True)
        bar = rebars[0]["rect"]
        panes = []
        for child in self._children(hwnd):
            if (child.get("class") or "") != "LX_APPLN_NoDC":
                continue
            if (child.get("text") or "").strip():
                continue
            left, top, right, bottom = child["rect"]
            if top < bar[1] - 8 or bottom > bar[3] + 8:
                continue
            if right - left < 40:
                continue
            panes.append(child["rect"])
        panes.sort(key=lambda rect: rect[0])
        if len(panes) >= 2:
            return panes[0], panes[-1]
        if len(panes) == 1:
            return panes[0], panes[0]
        return None, None

    def sheet_status(self):
        sheet_pane, _coords = self._status_panes()
        if sheet_pane:
            text = self._ocr_rect(sheet_pane, "proteus_mcp_sheet.png")
            if text:
                return text
        return self._ocr_rect(self._bottom_bar_rect(False), "proteus_mcp_sheet.png")

    def cursor_coords(self):
        _sheet, coords_pane = self._status_panes()
        if coords_pane:
            text = self._ocr_rect(coords_pane, "proteus_mcp_cursor.png")
            coords = parse_cursor_coords(text)
            if coords:
                return coords
        text = self._ocr_rect(self._bottom_bar_rect(True), "proteus_mcp_cursor.png")
        return parse_cursor_coords(text)

    def _dialog_edits(self, dialog):
        edits = []
        for child in self._children(dialog):
            class_name = (child.get("class") or "").lower()
            if "edit" not in class_name:
                continue
            left, top, right, bottom = child["rect"]
            if right - left < 40 or bottom - top < 8:
                continue
            edits.append(child)
        edits.sort(key=lambda item: (item["rect"][1], item["rect"][0]))
        return edits

    def _clipboard_text(self):
        CF_UNICODETEXT = 13
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return ""
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def fill_keyword(self, dialog, text):
        wanted = str(text)
        edits = self._dialog_edits(dialog)
        field = edits[0]["hwnd"] if edits else self.control(dialog, class_substr="Edit")
        if field:
            left, top, right, bottom = _window_rect(field)
            self.click((left + right) // 2, (top + bottom) // 2)
        else:
            rect = _window_rect(dialog)
            self.click(rect[0] + 90, rect[1] + 52)
        time.sleep(0.15)
        self.key("ctrl+a")
        if field:
            buf = ctypes.create_unicode_buffer(wanted)
            user32.SendMessageW(field, WM_SETTEXT, 0, ctypes.addressof(buf))
            time.sleep(0.1)
            seen = _window_text(field)
            if seen.strip().lower() == wanted.lower():
                return seen
        self.key("ctrl+a")
        self.type_text(wanted)
        time.sleep(0.25)
        if field:
            seen = _window_text(field)
            if seen.strip().lower() == wanted.lower():
                return seen
        self.key("ctrl+a")
        self.key("ctrl+c")
        time.sleep(0.15)
        copied = (self._clipboard_text() or "").strip()
        if copied.lower() == wanted.lower():
            return copied
        if field:
            ocr = self._ocr_rect(_window_rect(field), "proteus_mcp_keyword.png")
        else:
            rect = _window_rect(dialog)
            ocr = self._ocr_rect((rect[0], rect[1], rect[0] + 280, rect[1] + 80), "proteus_mcp_keyword.png")
        if wanted.lower() in (ocr or "").lower():
            return wanted
        return copied

    def replace_field(self, dialog, current, new):
        field = None
        if current:
            field = self.control(dialog, text_substr=str(current))
        if not field:
            field = self.control(dialog, class_substr="Edit")
        if not field:
            return False
        left, top, right, bottom = _window_rect(field)
        from proteus_mcp import server
        self.click((left + right) // 2, (top + bottom) // 2)
        time.sleep(0.12)
        self.key("ctrl+a")
        self.type_text(str(new))
        time.sleep(0.15)
        return True

    def _mode_toolbar(self):
        hwnd = self._hwnd()
        if not hwnd:
            return None
        bars = []
        for child in self._children(hwnd):
            if child.get("class") != "ToolbarWindow32":
                continue
            left, top, right, bottom = child["rect"]
            if right - left <= 48 and bottom - top >= 120 and left <= _window_rect(hwnd)[0] + 40:
                bars.append(child)
        if not bars:
            return None
        bars.sort(key=lambda item: item["rect"][0])
        return bars[0]

    def enter_mode(self, name):
        wanted = (name or "").strip()
        if not wanted:
            return False
        labels = (
            wanted,
            wanted + " Mode",
            wanted.replace("Terminals", "Terminals Mode"),
        )
        for label in labels:
            if self.invoke_menu("Edit", "Mode", label) or self.invoke_menu("Mode", label):
                time.sleep(0.3)
                if "terminal" not in wanted.lower() or any(
                    item.upper() in ("GROUND", "POWER", "INPUT", "OUTPUT", "DEFAULT")
                    for item in self.object_selector_items()
                ):
                    return True
        order = {
            "selection": 0,
            "component": 1,
            "junction": 2,
            "wire label": 3,
            "text script": 4,
            "buses": 5,
            "subcircuit": 6,
            "terminals": 7,
            "terminal": 7,
        }
        index = None
        low = wanted.lower()
        for key, value in order.items():
            if key in low:
                index = value
                break
        if self._click_mode_icon(index):
            if "terminal" not in low:
                return True
            if self._selector_has_terminal():
                return True
        if "terminal" in low:
            return self._scan_for_terminals()
        return False

    def _selector_has_terminal(self):
        return any(
            item.upper() in ("GROUND", "POWER", "INPUT", "OUTPUT", "DEFAULT")
            for item in self.object_selector_items()
        )

    def _click_mode_icon(self, index):
        if index is None:
            return False
        bar = self._mode_toolbar()
        hwnd = self._hwnd()
        if bar:
            left, top, right, bottom = bar["rect"]
        elif hwnd:
            left, top, right, bottom = _window_rect(hwnd)
            left, right = left + 4, left + 36
            top = top + 110
            bottom = top + 420
        else:
            return False
        x = (left + right) // 2
        y = top + 12 + int(index) * 22
        if y >= bottom - 4:
            y = min(bottom - 8, top + 12 + int(index) * 22)
        from proteus_mcp import server
        self.click(x, y)
        time.sleep(0.35)
        return True

    def _scan_for_terminals(self):
        hwnd = self._hwnd()
        if not hwnd:
            return False
        bar = self._mode_toolbar()
        if bar:
            left, top, right, bottom = bar["rect"]
        else:
            left, top, right, _bottom = _window_rect(hwnd)
            right = left + 36
            top = top + 110
            bottom = top + 420
        x = (left + right) // 2
        from proteus_mcp import server
        y = top + 10
        while y < bottom - 6:
            self.click(x, y)
            time.sleep(0.2)
            if self._selector_has_terminal():
                return True
            y += 18
        return False

    def dismiss_save_prompt(self):
        dialog = self.find_dialog("Proteus 8 Professional")
        if not dialog:
            return False
        body = " ".join(self.dialog_texts(dialog)).lower()
        if "8.16" not in body and "older versions" not in body and "saved as" not in body:
            return False
        ok = self.control(dialog, class_substr="Button", text_substr="ok")
        if not ok:
            ok = self.control(dialog, ctrl_id=1, class_substr="Button")
        if not ok:
            return False
        self.click_control(ok)
        time.sleep(0.4)
        return not self.dialog_open(dialog)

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

    def dump_debug(self, payload):
        folder = os.path.join(os.environ.get("TEMP", "."), "proteus_mcp_debug")
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shot = os.path.join(folder, stamp + ".png")
        self.screenshot_ocr(shot)
        tree = []
        hwnd = self._hwnd()
        if not hwnd:
            from proteus_mcp import server
            windows = server.find_proteus_windows()
            if windows:
                hwnd = windows[0]["hwnd"]
                self._target = windows[0]
        if hwnd:
            for child in self._children(hwnd):
                tree.append({
                    "hwnd": int(child.get("hwnd") or 0),
                    "class": child.get("class"),
                    "text": child.get("text") or "",
                    "rect": list(child.get("rect") or []),
                })
        dpi = None
        try:
            dpi = int(user32.GetDpiForSystem())
        except Exception:
            dpi = None
        record = {
            "error": payload.get("error"),
            "status": payload.get("status"),
            "dpi": dpi,
            "main_hwnd": int(hwnd or 0),
            "main_rect": list(_window_rect(hwnd)) if hwnd else [],
            "canvas": list(self._canvas_rect() or []),
            "editing_rect": list(self.editing_rect() or []),
            "status_panes": [list(pane) if pane else None for pane in self._status_panes()],
            "selector": self.object_selector_items(),
            "sheet_status": self.sheet_status(),
            "cursor": self.cursor_coords(),
            "clicks": list(self._clicks),
            "children": tree,
            "screenshot": shot,
        }
        path = os.path.join(folder, stamp + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2)
        return folder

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
