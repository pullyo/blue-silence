"""Regression coverage for moving optional presentation modules."""
import importlib
import subprocess
import sys
import unittest
from unittest.mock import patch

from ownerchef import console
from ownerchef.visual import ui


class VisualLayoutTests(unittest.TestCase):
    def test_legacy_imports_are_module_aliases(self):
        for name in ("cauldron", "split", "fullvideo", "ui"):
            with self.subTest(module=name):
                legacy = importlib.import_module(f"ownerchef.{name}")
                moved = importlib.import_module(f"ownerchef.visual.{name}")
                self.assertIs(legacy, moved)

    def test_legacy_patch_reaches_console(self):
        with patch("ownerchef.ui.invoke") as mocked:
            self.assertIs(console.ui.invoke, mocked)

    def test_assets_and_demo_still_resolve(self):
        self.assertTrue(console.SPLASH_GIF.is_file())
        self.assertTrue(ui.DEMO.is_file())

    def test_json_cli_import_does_not_load_video(self):
        subprocess.run(
            [sys.executable, "-B", "-c",
             "import ownerchef.__main__, sys; "
             "assert not {'ownerchef.visual.split', 'ownerchef.visual.fullvideo'} & sys.modules.keys()"],
            check=True,
        )
