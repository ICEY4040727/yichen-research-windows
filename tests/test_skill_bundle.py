"""Launch a clean Skill bundle in a new isolated interpreter."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from yichen_research import __version__


class BundleTests(unittest.TestCase):
    def test_isolated_bundle_and_safe_rebuild(self):
        repo = Path(__file__).resolve().parents[1]
        self.assertIn('version = "' + __version__ + '"', (repo / "pyproject.toml").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "yichen-research"
            cmd = [sys.executable, "-IB", str(repo / "scripts" / "package_skill.py"), str(target)]
            options = {"cwd": tmp, "capture_output": True, "text": True, "timeout": 20,
                       "env": {"HOME": tmp, "PATH": os.defpath, "LANG": "en_US.UTF-8"}}
            digest = subprocess.run(cmd, **options, check=True).stdout.split()[0]
            self.assertEqual(len(digest), 64)
            self.assertNotEqual(subprocess.run(cmd, **options).returncode, 0)
            copy = subprocess.run(cmd[:-1] + [str(root / "second")], **options, check=True)
            self.assertEqual(digest, copy.stdout.split()[0])
            binary = [sys.executable, "-IB", str(target / "scripts" / "run.py")]

            def check(*args):
                return subprocess.run(binary + list(args), **options, check=True).stdout

            self.assertEqual(check("--version").strip(), "yichen-research " + __version__)
            self.assertEqual(len(json.loads(check("matrix"))["platforms"]), 16)
            self.assertIsNone(json.loads(check("doctor"))["free_tier"]["ready"])
            self.assertIn("name: yichen-research", (target / "SKILL.md").read_text())
            self.assertEqual(len(list(target.rglob("SKILL.md"))), 1)
            for path in target.rglob("*"):
                self.assertFalse(path.is_symlink())
                self.assertNotIn(path.name, {"__pycache__", "_template", "work", ".env", "tests", ".git"})
                if path.is_file() and path.name != "LICENSE":
                    self.assertIn(path.suffix, {".py", ".md"})
