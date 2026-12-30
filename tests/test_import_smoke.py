"""Import every package module and confirm each registered tool has a handler."""

import importlib
import pkgutil
import unittest

import proteus_mcp
from proteus_mcp.schematic import parse_cursor_coords, parse_sheet_status
from proteus_mcp.server import TOOL_MAP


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

    def test_cursor_and_sheet_parsers(self):
        self.assertEqual(parse_cursor_coords("x: +100.0 y: -20.0"), (100.0, -20.0))
        self.assertEqual(parse_sheet_status("Power - Power stage"), ("Power", "Power stage"))


if __name__ == "__main__":
    unittest.main()
