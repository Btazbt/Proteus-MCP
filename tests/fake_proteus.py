"""In-memory Proteus stand-in for schematic tool tests. No Win32."""

from __future__ import annotations

import io
import os
import struct
import zipfile

from proteus_mcp.gui import SchematicGui


def _i32(value):
    return struct.pack("<i", int(value))


def _pstr(text):
    raw = str(text).encode("latin-1")
    return bytes([len(raw)]) + raw


def _label(kind, text, x=0, y=0):
    raw = str(text).encode("latin-1")
    font = b"Arial"
    return b"".join([
        b"\xff",
        bytes([len(raw)]),
        raw,
        _i32(x),
        _i32(y),
        b"\x00" * 24,
        b"\xff\x01",
        font,
        b"\x00",
        kind.encode("latin-1"),
        b"\x00",
        b"\x00" * 4,
    ])


def _wire(points, label=""):
    body = b"\x00" * 23 + b"\x02\x7fWIRE\x00"
    if label:
        body += struct.pack("<H", 1) + _label("WIRE LABEL", label)
    else:
        body += struct.pack("<H", 0)
    body += struct.pack("<H", len(points))
    for x, y in points:
        body += struct.pack("<ii", int(x), int(y))
    return body


def _component(device, ref, value, x, y, rotation, object_index, pin_count, props=""):
    labels = _label("COMPONENT ID", ref) + _label("COMPONENT VALUE", value) + _label("PROPERTIES", props)
    body = struct.pack("<i", len(props)) + struct.pack("<H", pin_count) + _pstr(device)
    body += struct.pack("<iiii", int(x), int(y), int(rotation) * 10, int(object_index))
    body += struct.pack("<ii", 0, 0) + b"\x00" + (_i32(0) * pin_count)
    return labels + body


def _terminal(name, symbol="$TEROUTPUT"):
    raw = symbol.encode("latin-1")
    return bytes([len(raw)]) + raw + b"\x00" * 6 + _label("TERMINAL LABEL", name) + _i32(0)


def build_dsn(state):
    prefix = b"ISIS SCHEMATIC FILE\x1a" + b"\x00" * 16
    sheets = state["sheets"] or [{"name": "Root", "title": "Root"}]
    body = b""
    section_offsets = []
    first_section_at = len(prefix) + 4
    for sheet in sheets:
        section = b"ISIS CIRCUIT FILE\x1a" + b"\x00" * 8 + b"OBJECT DATA\x00"
        section_at = first_section_at + len(body)
        section_offsets.append(section_at)
        objects = b""
        wire_offsets = []
        object_at = section_at + len(section)
        for wire in sheet.get("wires") or []:
            wire_offsets.append(object_at + len(objects))
            objects += _wire(wire.get("points") or [(0, 0), (1000, 0)], wire.get("label") or "")
        for component in sheet.get("components") or []:
            pins = component.get("pins") or [{"name": "1", "number": "1"}, {"name": "2", "number": "2"}]
            record = _component(
                component.get("device") or "RES",
                component.get("ref") or "R1",
                component.get("value") or "",
                component.get("x") or 0,
                component.get("y") or 0,
                component.get("rotation") or 0,
                component.get("object_index") or 1,
                len(pins),
                component.get("props") or "",
            )
            pin_at = len(record) - 4 * len(pins)
            wires = component.get("pin_wires") or []
            patched = bytearray(record)
            for index in range(len(pins)):
                target = 0
                if index < len(wires) and wires[index] is not None and wire_offsets:
                    slot = wires[index]
                    if isinstance(slot, int) and 0 <= slot < len(wire_offsets):
                        target = wire_offsets[slot]
                patched[pin_at + 4 * index:pin_at + 4 * index + 4] = _i32(target)
            objects += bytes(patched)
        for terminal in sheet.get("terminals") or []:
            record = bytearray(_terminal(terminal.get("name") or "GND", terminal.get("symbol") or "$TERGROUND"))
            target = wire_offsets[0] if wire_offsets else 0
            if not wire_offsets:
                # Keep a stub wire so the reader can attach the terminal label.
                stub_at = object_at + len(objects)
                stub = _wire([(terminal.get("x") or 0, terminal.get("y") or 0),
                              ((terminal.get("x") or 0) + 1000, terminal.get("y") or 0)])
                # The stub is written after this terminal; point at a wire that already exists if any.
                target = 0
            record[-4:] = _i32(target)
            objects += bytes(record)
        for note in sheet.get("notes") or []:
            kind = "SCRIPT" if note.get("kind") == "script" else "DESCRIPTION"
            objects += _label(kind, note.get("text") or "", note.get("x") or 0, note.get("y") or 0)
        body += section + objects
    trailer_at = first_section_at + len(body)
    blob = prefix + _i32(trailer_at) + body
    for sheet, offset in zip(sheets, section_offsets):
        blob += _pstr(sheet.get("name") or "Root") + _i32(offset)
    return blob


def write_project(path, state):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("PROJECT.XML", b'<TIMESTAMP RELEASE="8.16"/>')
        archive.writestr("ROOT.DSN", build_dsn(state))
        archive.writestr("ROOT.CDB", _cdb(state))
    with open(path, "wb") as handle:
        handle.write(payload.getvalue())
    return path


def _cdb(state):
    chunks = [b"CDB"]
    index = 1
    for sheet in state.get("sheets") or []:
        for component in sheet.get("components") or []:
            ref = (component.get("ref") or "").encode("latin-1")
            pins = component.get("pins") or [{"name": "1", "number": "1"}, {"name": "2", "number": "2"}]
            object_index = int(component.get("object_index") or index)
            block = struct.pack("<I", object_index) + bytes([len(ref)]) + ref + struct.pack("<I", len(pins))
            for pin in pins:
                name = str(pin.get("name") or "").encode("latin-1")
                number = str(pin.get("number") or "").encode("latin-1")
                block += bytes([len(name)]) + name + bytes([len(number)]) + number
            chunks.append(block)
            value = (component.get("value") or "").encode("latin-1")
            device = (component.get("device") or "RES").encode("latin-1")
            package = b"AXIAL"
            part = b"".join(bytes([len(item)]) + item for item in (ref, value, device, package))
            text = (component.get("props") or "").encode("latin-1")
            part += struct.pack("<I", len(text)) + text
            chunks.append(part)
            index += 1
    root = "ROOT"
    sheets = state.get("sheets") or []
    if sheets:
        root = sheets[0].get("name") or "ROOT"
    header = struct.pack("<IIII", 7, 1, 1, 0) + _pstr(root)
    return header + b"".join(chunks)


class FakeProteus(SchematicGui):
    """Scriptable Proteus window used by unit tests."""

    def __init__(self, path, library=None):
        self.path = path
        self.library = list(library or ["RES", "CAP", "BAT54", "1N4148", "LED-RED"])
        self.state = {
            "sheets": [{
                "name": "Root",
                "title": "Root",
                "components": [],
                "wires": [],
                "terminals": [],
                "notes": [],
            }],
            "current": 0,
        }
        self.dialogs = {}
        self.next_hwnd = 10
        self.selector = []
        self.mode_items = ["GROUND", "POWER", "INPUT", "OUTPUT", "DEFAULT"]
        self.pending_place = None
        self.placing = False
        self.pending_rotation = 0
        self._editing_ref = None
        self._wire_hits = []
        self.typed = ""
        self.keys = []
        self.clicks = []
        self.cursor = (0.0, 0.0)
        self.fail_pick = False
        self.fail_save = False
        self.stuck_dialog = False
        self.skip_place = False
        self.skip_wire = False
        self.skip_delete = False
        self.picker_results = None
        self.sim = "stopped"
        self.ocr_extra = ""
        self.format_prompt = False
        self.junk_ref_field = False
        self.scale = 0.001  # screen px per schematic unit
        self.origin = (400, 400)
        write_project(self.path, self.state)

    def sleep(self, seconds):
        return None

    def prepare(self):
        if self.sim in ("running", "paused"):
            return None, {
                "error": "Stop the simulation before editing the schematic.",
                "state": self.sim,
            }
        return {"hwnd": 1, "title": self.window_title(), "foreground": True}, None

    def _sheet(self):
        return self.state["sheets"][self.state["current"]]

    def invoke_menu(self, *path):
        labels = [str(part) for part in path]
        joined = " > ".join(labels).lower()
        if joined in ("design > new sheet", "design > new (root) sheet"):
            name = f"Root sheet {len(self.state['sheets']) + 1}"
            self.state["sheets"].append({
                "name": name, "title": name, "components": [], "wires": [], "terminals": [], "notes": [],
            })
            self.state["current"] = len(self.state["sheets"]) - 1
            return True
        if joined == "design > edit sheet properties":
            hwnd = self._open("Edit Sheet Properties", {
                257: self._sheet()["name"],
                513: self._sheet()["title"],
                1: "OK",
            })
            return True
        if joined == "design > goto sheet":
            self._open("Goto Sheet", {257: "", 1: "OK"})
            return True
        if labels[0].lower() == "design" and len(labels) == 2:
            wanted = labels[1]
            for index, sheet in enumerate(self.state["sheets"]):
                if sheet["name"].lower() in wanted.lower() or wanted.lower() in sheet["name"].lower():
                    self.state["current"] = index
                    return True
        if joined == "file > save":
            if self.format_prompt:
                self._open("Proteus 8 Professional", {1: "OK", "body": "File will be saved in version 8.16 format"})
                self.format_prompt = False
                return True
            self._save()
            return True
        if joined.startswith("edit > mode"):
            return self.enter_mode(labels[-1])
        if joined.startswith("library > pick"):
            self._open_picker()
            return True
        if joined.startswith("edit > find"):
            self._open("Find Component", {257: "", 1: "OK"})
            return True
        if "terminal" in joined:
            self.selector = list(self.mode_items)
            return True
        if "wire label" in joined:
            self.pending_place = {"kind": "label"}
            return True
        if joined.endswith("script"):
            self.pending_place = {"kind": "script"}
            return True
        if "text" in joined:
            self.pending_place = {"kind": "text"}
            return True
        return False

    def menu_labels(self, top):
        if str(top).lower() != "design":
            return []
        labels = ["Edit Sheet Properties", "New Sheet", "Goto Sheet"]
        for index, sheet in enumerate(self.state["sheets"], start=1):
            mark = " *" if index - 1 == self.state["current"] else ""
            labels.append(f"{index}. {sheet['name']}{mark}")
        return labels

    def _open(self, title, controls):
        hwnd = self.next_hwnd
        self.next_hwnd += 1
        mapped = {}
        for key, value in controls.items():
            mapped[key] = {"id": key if isinstance(key, int) else None, "text": str(value), "class": "Edit" if key != 1 else "Button"}
        self.dialogs[hwnd] = {"title": title, "controls": mapped, "open": True}
        return hwnd

    def _open_picker(self):
        if self.fail_pick:
            return None
        return self._open("Pick Devices", {"keyword": "", 1: "OK"})

    def find_dialog(self, *needles):
        wanted = [n.lower() for n in needles if n]
        for hwnd, dialog in self.dialogs.items():
            if not dialog["open"]:
                continue
            title = dialog["title"].lower()
            if any(n in title for n in wanted):
                return hwnd
        return None

    def wait_dialog(self, *needles, timeout=6.0):
        return self.find_dialog(*needles)

    def dialog_title(self, hwnd):
        dialog = self.dialogs.get(hwnd) or {}
        return dialog.get("title") or ""

    def control(self, dialog, ctrl_id=None, class_substr=None, text_substr=None):
        item = self.dialogs.get(dialog)
        if not item:
            return None
        if ctrl_id is not None and ctrl_id in item["controls"]:
            return (dialog, ctrl_id)
        if ctrl_id is None and class_substr and class_substr.lower() == "edit" and "props" in item["controls"]:
            return (dialog, "props")
        for key, control in item["controls"].items():
            if class_substr and class_substr.lower() not in (control.get("class") or "").lower():
                if class_substr.lower() == "list" and "pick" in item["title"].lower():
                    return (dialog, "list")
                continue
            if text_substr and text_substr.lower() not in (control.get("text") or "").lower():
                continue
            if ctrl_id is None:
                return (dialog, key)
        if class_substr and class_substr.lower() == "edit":
            if "props" in item["controls"]:
                return (dialog, "props")
            for key, control in item["controls"].items():
                if control.get("class") == "Edit":
                    return (dialog, key)
        if class_substr and class_substr.lower() == "button" and text_substr:
            for key, control in item["controls"].items():
                if text_substr.lower() in (control.get("text") or "").lower():
                    return (dialog, key)
        return None

    def _ctrl(self, hwnd):
        if not isinstance(hwnd, tuple):
            return None
        dialog, key = hwnd
        item = self.dialogs.get(dialog)
        if not item:
            return None
        if key == "list":
            return {"text": "\n".join(self._results()), "class": "List"}
        return item["controls"].get(key)

    def control_text(self, hwnd):
        control = self._ctrl(hwnd)
        if not control:
            return ""
        if self.junk_ref_field and isinstance(hwnd, tuple) and hwnd[1] == 257:
            title = (self.dialogs.get(hwnd[0]) or {}).get("title") or ""
            if "edit component" in title.lower():
                return "\u0087=,U,NS,0,50,-"
        return control.get("text") or ""

    def set_control_text(self, hwnd, text):
        control = self._ctrl(hwnd)
        if control is not None:
            control["text"] = str(text)
        if isinstance(hwnd, tuple) and hwnd[1] == 257:
            dialog = self.dialogs.get(hwnd[0])
            if dialog and "shown_ref" in dialog["controls"]:
                dialog["controls"]["shown_ref"]["text"] = str(text)
        dialog = self.dialogs.get(hwnd[0]) if isinstance(hwnd, tuple) else None
        if dialog and "pick" in dialog["title"].lower():
            dialog["keyword"] = str(text)
        return True

    def click_control(self, hwnd):
        if isinstance(hwnd, tuple) and hwnd[1] == 1:
            return self.close_dialog_ok(hwnd[0])
        return True

    def dialog_open(self, hwnd):
        dialog = self.dialogs.get(hwnd)
        return bool(dialog and dialog["open"])

    def close_dialog_ok(self, hwnd):
        dialog = self.dialogs.get(hwnd)
        if not dialog:
            return False
        title = dialog["title"].lower()
        if "sheet properties" in title:
            name = (dialog["controls"].get(257) or {}).get("text") or self._sheet()["name"]
            title_text = (dialog["controls"].get(513) or {}).get("text") or self._sheet()["title"]
            self._sheet()["name"] = name
            self._sheet()["title"] = title_text
        elif "goto sheet" in title:
            wanted = (dialog["controls"].get(257) or {}).get("text") or self.typed
            for index, sheet in enumerate(self.state["sheets"]):
                if wanted.lower() in sheet["name"].lower() or sheet["name"].lower() in wanted.lower():
                    self.state["current"] = index
                    break
        elif title.startswith("find"):
            ref = (dialog["controls"].get(257) or {}).get("text") or self.typed
            dialog["open"] = False
            component = self._component(ref)
            if component:
                self._editing_ref = component["ref"]
                self._open("Edit Component", {
                    257: component["ref"],
                    513: component.get("value") or "",
                    2560: "props",
                    "props": component.get("props") or "",
                    "shown_ref": component["ref"],
                    1: "OK",
                })
            return True
        elif "proteus 8 professional" in title:
            dialog["open"] = False
            self._save()
            return True
        elif "edit component" in title:
            ref_now = (dialog["controls"].get("shown_ref") or {}).get("text") or (dialog["controls"].get(257) or {}).get("text")
            value_now = (dialog["controls"].get(513) or {}).get("text")
            props_now = (dialog["controls"].get("props") or {}).get("text")
            target = self._editing_ref or ref_now
            component = self._component(target) or self._component(ref_now)
            if component:
                if ref_now:
                    component["ref"] = ref_now
                if value_now is not None:
                    component["value"] = value_now
                if props_now:
                    component["props"] = props_now.replace("\r\n", "")
        elif "pick" in title:
            chosen = (self._results() or [""])[0]
            if chosen and chosen not in self.selector:
                self.selector.append(chosen.split()[0])
            self.pending_place = {"kind": "device", "device": chosen.split()[0]}
        elif "terminal" in title:
            name = (dialog["controls"].get(257) or {}).get("text") or ""
            if self._sheet()["terminals"]:
                self._sheet()["terminals"][-1]["name"] = name
        elif "wire label" in title or title == "label":
            name = (dialog["controls"].get(257) or {}).get("text") or ""
            if self._sheet()["wires"]:
                self._sheet()["wires"][-1]["label"] = name
        elif "script" in title or "text" in title:
            text = (dialog["controls"].get(257) or {}).get("text") or ""
            kind = "script" if "script" in title else "text"
            self._sheet()["notes"].append({"kind": kind, "text": text.replace("\r\n", "\n"), "x": self.cursor[0], "y": self.cursor[1]})
        if self.stuck_dialog:
            return False
        dialog["open"] = False
        return True

    def close_dialog_cancel(self, hwnd):
        dialog = self.dialogs.get(hwnd)
        if dialog:
            dialog["open"] = False
        return True

    def type_text(self, text):
        self.typed += str(text)
        dialog = self.find_dialog("Pick Devices")
        if dialog:
            self.dialogs[dialog]["keyword"] = (self.dialogs[dialog].get("keyword") or "") + str(text)
            keyword = self.dialogs[dialog]["controls"].get("keyword")
            if keyword:
                keyword["text"] = self.dialogs[dialog]["keyword"]
        goto = self.find_dialog("Goto Sheet")
        if goto:
            self.dialogs[goto]["controls"][257]["text"] = self.typed
        return True

    def key(self, name):
        self.keys.append(name)
        low = str(name).lower()
        if low == "p":
            self._open_picker()
        elif low == "e":
            self._open("Find Component", {257: "", 1: "OK"})
        elif low == "ctrl+s":
            self._save()
        elif low == "ctrl+a":
            self.typed = ""
            dialog = self.find_dialog("Pick Devices")
            if dialog:
                self.dialogs[dialog]["keyword"] = ""
        elif low == "plus":
            self.pending_rotation = (self.pending_rotation + 90) % 360
        elif low == "delete":
            if not self.skip_delete and getattr(self, "_editing_ref", None):
                self._remove(self._editing_ref)
        elif low == "esc":
            self.pending_place = None
            self.placing = False
            self._wire_hits = []
        return True

    def click(self, x, y, double=False):
        self.clicks.append((x, y, double))
        sx = (x - self.origin[0]) / self.scale
        sy = (self.origin[1] - y) / self.scale
        self.cursor = (sx, sy)
        picker = self.find_dialog("Pick Devices")
        if picker and double:
            results = self._results()
            if results:
                name = results[0].split()[0]
                if name not in self.selector:
                    self.selector.append(name)
                self.pending_place = {"kind": "device", "device": name}
                self.dialogs[picker]["open"] = False
            return True
        if self.pending_place and self.pending_place.get("kind") == "device" and not self.skip_place:
            if not self.placing:
                self.placing = True
                return True
            device = self.pending_place["device"]
            ref = self._next_ref(device)
            self._sheet()["components"].append({
                "ref": ref,
                "value": "10k" if device == "RES" else device,
                "device": device,
                "x": int(round(sx)),
                "y": int(round(sy)),
                "rotation": self.pending_rotation,
                "object_index": len(self._sheet()["components"]) + 1,
                "pins": [{"name": "1", "number": "1"}, {"name": "2", "number": "2"}],
                "props": "",
            })
            self.placing = False
            return True
        if self.pending_place and self.pending_place.get("kind") in ("text", "script"):
            if not self.placing:
                self.placing = True
                return True
            title = "Edit Script Block" if self.pending_place["kind"] == "script" else "Edit Text"
            self._open(title, {257: "", 1: "OK"})
            self.pending_place = None
            self.placing = False
            return True
        if self.pending_place and self.pending_place.get("kind") == "terminal":
            if not self.placing:
                self.placing = True
                return True
            self._sheet()["terminals"].append({
                "name": "",
                "symbol": "$TER" + self.pending_place["terminal"],
                "x": int(round(sx)),
                "y": int(round(sy)),
            })
            self.placing = False
            if double:
                self._open("Edit Terminal Label", {257: "", 1: "OK"})
            return True
        if self.pending_place and self.pending_place.get("kind") == "label":
            self._open("Edit Wire Label", {257: "", 1: "OK"})
            if self._sheet()["wires"]:
                pass
            elif self._sheet()["components"]:
                comp = self._sheet()["components"][0]
                self._sheet()["wires"].append({"points": [(comp["x"], comp["y"]), (int(round(sx)), int(round(sy)))], "label": ""})
            else:
                self._sheet()["wires"].append({"points": [(int(round(sx)), int(round(sy))), (int(round(sx)) + 1000, int(round(sy)))], "label": ""})
            return True
        # Wire: two clicks near components join their pins.
        if not self.skip_wire:
            hit = self._component_at(sx, sy)
            if hit:
                self._wire_hits.append(hit)
                if len(self._wire_hits) >= 2:
                    a, b = self._wire_hits[0], self._wire_hits[1]
                    self._sheet()["wires"].append({
                        "points": [(a["x"], a["y"]), (b["x"], b["y"])],
                        "label": "",
                    })
                    slot = len(self._sheet()["wires"]) - 1
                    a["pin_wires"] = [slot, a.get("pin_wires", [None, None])[1] if a.get("pin_wires") else None]
                    b_pins = b.get("pin_wires") or [None, None]
                    b["pin_wires"] = [slot, b_pins[1] if len(b_pins) > 1 else None]
                    self._wire_hits = []
            elif len(self.clicks) >= 2 and not hit:
                pts = []
                for cx, cy, _d in self.clicks[-2:]:
                    pts.append((
                        int(round((cx - self.origin[0]) / self.scale)),
                        int(round((self.origin[1] - cy) / self.scale)),
                    ))
                if self.pending_place is None:
                    self._sheet()["wires"].append({"points": pts, "label": ""})
        if double:
            hit = self._component_at(sx, sy)
            if hit:
                self._editing_ref = hit["ref"]
                self._open("Edit Component", {257: hit["ref"], 513: hit.get("value") or "", 1: "OK"})
            term = self._terminal_at(sx, sy)
            if term:
                self._open("Edit Terminal Label", {257: term.get("name") or "", 1: "OK"})
            note_kind = None
            if self._sheet()["notes"]:
                note_kind = self._sheet()["notes"][-1]
            if note_kind and not hit:
                title = "Edit Script Block" if note_kind.get("kind") == "script" else "Edit Text"
                if not self.find_dialog("Text") and not self.find_dialog("Script"):
                    self._open(title, {257: note_kind.get("text") or "", 1: "OK"})
        return True

    def move(self, x, y):
        sx = (x - self.origin[0]) / self.scale
        sy = (self.origin[1] - y) / self.scale
        self.cursor = (sx, sy)
        return True

    def object_selector_items(self):
        return list(self.selector)

    def select_object(self, name):
        wanted = (name or "").strip().lower()
        for item in self.selector:
            if item.lower() == wanted or wanted in item.lower():
                if item.upper() in self.mode_items:
                    self.pending_place = {"kind": "terminal", "terminal": item.upper()}
                else:
                    self.pending_place = {"kind": "device", "device": item}
                self.pending_rotation = 0
                return True
        return False

    def window_title(self):
        sheet = self._sheet()
        return f"Schematic Capture - {sheet['name']} - {sheet['title']}"

    def editing_rect(self):
        return 100, 100, 900, 700

    def cursor_coords(self):
        return self.cursor

    def screenshot_ocr(self, output_path=None):
        picker = self.find_dialog("Pick Devices")
        lines = []
        if picker:
            lines.extend(self._results())
        for note in self._sheet().get("notes") or []:
            lines.append(note.get("text") or "")
        if self.ocr_extra:
            lines.append(self.ocr_extra)
        return {"ocr_text": "\n".join(lines), "output_path": output_path}

    def sim_state(self):
        return {"state": self.sim}

    def leftover_dialogs(self):
        return [dialog["title"] for dialog in self.dialogs.values() if dialog["open"]]

    def dialog_texts(self, hwnd):
        dialog = self.dialogs.get(hwnd) or {}
        texts = [dialog.get("title") or ""]
        for control in (dialog.get("controls") or {}).values():
            text = control.get("text") or ""
            if self.junk_ref_field and control.get("id") == 257 and "edit component" in (dialog.get("title") or "").lower():
                text = "\u0087=,U,NS,0,50,-"
            if text:
                texts.append(text)
        return texts

    def window_rect(self, hwnd):
        return (40, 40, 900, 700)

    def sheet_status(self):
        sheet = self._sheet()
        return f"{sheet['name']} - {sheet['title']}"

    def enter_mode(self, name):
        low = (name or "").lower()
        if "terminal" in low:
            self.selector = list(self.mode_items)
            return True
        if "wire label" in low:
            self.pending_place = {"kind": "label"}
            return True
        if "script" in low or "text" in low:
            self.pending_place = {"kind": "script" if "script" in low else "text"}
            return True
        return False

    def fill_keyword(self, dialog, text):
        item = self.dialogs.get(dialog)
        if not item:
            return ""
        item["keyword"] = str(text)
        if "keyword" in item["controls"]:
            item["controls"]["keyword"]["text"] = str(text)
        if 257 in item["controls"]:
            item["controls"][257]["text"] = str(text)
        return str(text)

    def replace_field(self, dialog, current, new):
        item = self.dialogs.get(dialog)
        if not item:
            return False
        matched = False
        for control in item["controls"].values():
            if current and control.get("text") == str(current):
                control["text"] = str(new)
                matched = True
        if matched:
            return True
        if 513 in item["controls"] and not current:
            item["controls"][513]["text"] = str(new)
            return True
        if "shown_ref" in item["controls"]:
            item["controls"]["shown_ref"]["text"] = str(new)
            return True
        return False

    def dismiss_save_prompt(self):
        dialog = self.find_dialog("Proteus 8 Professional")
        if not dialog:
            return False
        self.dialogs[dialog]["open"] = False
        self._save()
        return True

    def _results(self):
        if self.picker_results is not None:
            return list(self.picker_results)
        dialog = None
        hwnd = self.find_dialog("Pick Devices")
        keyword = ""
        if hwnd:
            keyword = (self.dialogs[hwnd].get("keyword") or "").strip().lower()
            if not keyword:
                keyword = ((self.dialogs[hwnd]["controls"].get("keyword") or {}).get("text") or "").lower()
        hits = [name for name in self.library if not keyword or keyword in name.lower()]
        return hits

    def _component(self, ref):
        for sheet in self.state["sheets"]:
            for component in sheet["components"]:
                if component.get("ref") == ref:
                    return component
        return None

    def _component_at(self, x, y, tol=80000):
        for component in self._sheet()["components"]:
            if abs(component["x"] - x) <= tol and abs(component["y"] - y) <= tol:
                return component
        return None

    def _terminal_at(self, x, y, tol=80000):
        for terminal in self._sheet()["terminals"]:
            if abs(terminal.get("x", 0) - x) <= tol and abs(terminal.get("y", 0) - y) <= tol:
                return terminal
        return None

    def _remove(self, ref):
        sheet = self._sheet()
        sheet["components"] = [item for item in sheet["components"] if item.get("ref") != ref]

    def _next_ref(self, device):
        prefix = "R" if device == "RES" else (device[:1] or "U")
        used = {component["ref"] for sheet in self.state["sheets"] for component in sheet["components"]}
        index = 1
        while f"{prefix}{index}" in used:
            index += 1
        return f"{prefix}{index}"

    def _save(self):
        if self.fail_save:
            return
        write_project(self.path, self.state)
        os.utime(self.path, None)
