"""Public CLI routes review-run to controlled project work, no provider required."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ownerchef import project_cake


class TestProjectReviewRoute(unittest.TestCase):
    def test_public_cli_missing_state_is_controlled_error(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "missing")
            result = subprocess.run(
                [sys.executable, "-B", "blusil", "--state", missing,
                 "project", "review-run", "fictional-job"],
                cwd=Path(__file__).resolve().parents[1],
                text=True, capture_output=True, timeout=20,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("error", json.loads(result.stderr))
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(Path(missing).exists())

    def test_routes_review_run_with_same_arguments(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--state")
        project_cake.configure(parser)
        args = parser.parse_args(["--state", "unused", "review-run", "fictional-job"])
        with patch("ownerchef.project_work.cli", return_value={"status":"TEST"}) as work:
            self.assertEqual(project_cake.cli(args), {"status":"TEST"})
        work.assert_called_once_with(args)
