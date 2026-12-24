import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
class DocumentCliTests(unittest.TestCase):
    def test_real_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "original.hwpx"
            section = ('<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
                       'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
                       '<hp:p><hp:run><hp:t>Old date</hp:t></hp:run></hp:p></hs:sec>')
            with ZipFile(src, "w") as z:
                z.writestr("mimetype", "application/hwp+zip")
                z.writestr("Contents/section0.xml", section)
                z.writestr("Contents/header.xml", "<header/>")
            original = src.read_bytes()
            cmd = [sys.executable, "-B", str(ROOT / "blusil"), "document", str(src),
                   "--replace", "Old date", "New date", "--output-dir", folder]
            p = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            plan = json.loads(p.stdout)
            self.assertEqual(plan["matches"], 1)
            self.assertEqual(set(Path(folder).iterdir()), {src})
            rejected = subprocess.run(cmd + ["--approve", "bad"], capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertEqual(set(Path(folder).iterdir()), {src})
            p = subprocess.run(cmd + ["--approve", plan["digest"]], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            result = json.loads(p.stdout)
            self.assertEqual(result["status"], "VERIFIED_STRUCTURE")
            self.assertEqual(src.read_bytes(), original)
            with ZipFile(result["document"]) as z:
                self.assertIn(b"New date", z.read("Contents/section0.xml"))
                self.assertEqual(z.read("Contents/header.xml"), b"<header/>")
            self.assertTrue(Path(result["receipt"]).is_file())
