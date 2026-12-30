"""Import every package module and confirm each registered tool has a handler."""

import ast
import importlib
import pkgutil
import unittest
from pathlib import Path

import proteus_mcp
from proteus_mcp.schematic import parse_cursor_coords, parse_sheet_status
from proteus_mcp.server import TOOL_MAP


def _defined_names(module_name):
    module = importlib.import_module(module_name)
    names = set(dir(module))
    source = Path(module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


class ImportSmokeTests(unittest.TestCase):
    def test_package_modules_import(self):
        for module in pkgutil.iter_modules(proteus_mcp.__path__):
            if module.name == "win32_gui":
                # windll exists only on Windows. The names it imports must still exist.
                self.assertTrue(callable(parse_cursor_coords))
                self.assertTrue(callable(parse_sheet_status))
                continue
            importlib.import_module("proteus_mcp." + module.name)

    def test_every_tool_handler_is_callable(self):
        self.assertGreater(len(TOOL_MAP), 10)
        for name, tool in TOOL_MAP.items():
            self.assertTrue(callable(tool.get("handler")), name)

    def test_win32_gui_referenced_names_exist(self):
        source = Path(__file__).resolve().parents[1] / "proteus_mcp" / "win32_gui.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        server = importlib.import_module("proteus_mcp.server")
        schematic = importlib.import_module("proteus_mcp.schematic")
        gui = importlib.import_module("proteus_mcp.gui")
        missing = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("proteus_mcp"):
                module = importlib.import_module(node.module)
                for alias in node.names:
                    if not hasattr(module, alias.name):
                        missing.append(f"{node.module}.{alias.name}")
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                owner_name = {"server": "proteus_mcp.server", "schematic": "proteus_mcp.schematic", "gui": "proteus_mcp.gui"}.get(node.value.id)
                if owner_name and node.attr not in _defined_names(owner_name):
                    missing.append(f"{node.value.id}.{node.attr}")
        self.assertEqual(missing, [])
        self.assertIn("def select_pcb_tab", source.read_text(encoding="utf-8"))

    def test_cursor_and_sheet_parsers(self):
        self.assertEqual(parse_cursor_coords("x: +100.0 y: -20.0"), (100.0, -20.0))
        self.assertEqual(parse_sheet_status("Power - Power stage"), ("Power", "Power stage"))


if __name__ == "__main__":
    unittest.main()
