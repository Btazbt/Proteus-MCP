"""GUI backends for Proteus schematic editing.

Schematic tools talk to Proteus only through SchematicGui. Tests inject a mock.
WindowsGui is the live Win32/Qt implementation and is imported only on Windows
when a schematic tool actually runs.
"""

from __future__ import annotations

import os
import platform
import time


class SchematicGui:
    """Operations the schematic tools need from an open Proteus window."""

    def prepare(self):
        raise NotImplementedError

    def invoke_menu(self, *path):
        raise NotImplementedError

    def menu_labels(self, top):
        raise NotImplementedError

    def find_dialog(self, *needles):
        raise NotImplementedError

    def wait_dialog(self, *needles, timeout=6.0):
        raise NotImplementedError

    def dialog_title(self, hwnd):
        raise NotImplementedError

    def control(self, dialog, ctrl_id=None, class_substr=None, text_substr=None):
        raise NotImplementedError

    def control_text(self, hwnd):
        raise NotImplementedError

    def set_control_text(self, hwnd, text):
        raise NotImplementedError

    def click_control(self, hwnd):
        raise NotImplementedError

    def dialog_open(self, hwnd):
        raise NotImplementedError

    def close_dialog_ok(self, hwnd):
        raise NotImplementedError

    def close_dialog_cancel(self, hwnd):
        raise NotImplementedError

    def type_text(self, text):
        raise NotImplementedError

    def key(self, name):
        raise NotImplementedError

    def click(self, x, y, double=False):
        raise NotImplementedError

    def move(self, x, y):
        raise NotImplementedError

    def object_selector_items(self):
        raise NotImplementedError

    def select_object(self, name):
        raise NotImplementedError

    def window_title(self):
        raise NotImplementedError

    def editing_rect(self):
        raise NotImplementedError

    def cursor_coords(self):
        raise NotImplementedError

    def screenshot_ocr(self, output_path=None):
        raise NotImplementedError

    def sim_state(self):
        raise NotImplementedError

    def leftover_dialogs(self):
        raise NotImplementedError

    def dialog_texts(self, hwnd):
        raise NotImplementedError

    def window_rect(self, hwnd):
        raise NotImplementedError

    def sheet_status(self):
        raise NotImplementedError

    def enter_mode(self, name):
        raise NotImplementedError

    def dismiss_save_prompt(self):
        """Click OK on the 8.16 format prompt. Never tick Remember my decision."""
        raise NotImplementedError

    def fill_keyword(self, dialog, text):
        """Focus the dialog edit, replace its text, and return the text read back."""
        raise NotImplementedError

    def replace_field(self, dialog, current, new):
        """Replace a dialog field whose current text is `current`."""
        raise NotImplementedError

    def dump_debug(self, payload):
        """Optional failure dump. Backends that cannot capture the screen return None."""
        return None

    def sleep(self, seconds):
        time.sleep(seconds)


_GUI = None


def set_gui(gui):
    """Replace the backend. Tests pass a mock; None restores the default."""
    global _GUI
    _GUI = gui


def get_gui():
    global _GUI
    if _GUI is not None:
        return _GUI
    if platform.system() != "Windows":
        return None
    from proteus_mcp.win32_gui import WindowsGui
    # Keep one backend so a failure dump still sees the window prepared by the tool.
    _GUI = WindowsGui()
    return _GUI


def schematic_unavailable():
    if platform.system() != "Windows" and _GUI is None:
        return {"error": "Schematic editing is only supported on Windows."}
    return None
