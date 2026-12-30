"""Presentation terminology changes must not rename legacy command or schema IDs."""
import argparse
import contextlib
import io
import unittest
from pathlib import Path

from ownerchef import console, project_cake, cake_loader, cake

ROOT = Path(__file__).resolve().parents[1]


class PublicTerminologyTests(unittest.TestCase):
    def test_console_commands_keep_keys_and_use_functional_labels(self):
        self.assertIn("/project-plan", console.COMMANDS)
        self.assertIn("Task Planner", console.COMMANDS["/project-plan"][1])
        self.assertIn("/project", console.COMMANDS)
        self.assertEqual(console.COMMANDS["/project-plan"][2:], (2, 2))

    def test_project_help_and_legacy_schema_identifiers(self):
        parser = argparse.ArgumentParser()
        project_cake.configure(parser)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exc:
            parser.parse_args(["--help"])
        self.assertEqual(exc.exception.code, 0)
        self.assertIn("Task Planner", output.getvalue())
        parsed = parser.parse_args(["plan", ".", "--request", "test", "--heuristic"])
        self.assertEqual(parsed.project_action, "plan")
        self.assertEqual(cake.VERSION, "cake-fixture/v1")
        self.assertEqual(cake_loader.VERSION, "cake-preview-input/v1")

    def test_public_readme_component_names(self):
        names = ("Context Retrieval", "Task Planner", "Orchestrator",
                 "Execution Engine", "Independent Verifier", "Verified Memory",
                 "Adaptive Recovery")
        for filename in ("README.md", "README.ko.md"):
            content = (ROOT / filename).read_text()
            for name in names:
                with self.subTest(filename=filename, name=name):
                    self.assertIn(name, content)
            self.assertIn("ownerchef", content)
