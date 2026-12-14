"""The Skill folder in the repository must install on its own.

Installers such as `npx skills add mcncarl/yichen-research-skill` copy only skills/yichen-research.
Before 2026-12-14 that folder had no runtime, so the installed Skill stopped with "Missing CLI sources".
If this fails after a change under src/, run: python3 -IB scripts/package_skill.py --sync-skill
"""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

from yichen_research import __version__

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / "skills" / "yichen-research"


def tree(root: Path) -> dict:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts}


class SkillFolderInstallableTests(unittest.TestCase):
    def test_folder_matches_the_bundle(self):
        package = runpy.run_path(str(REPO / "scripts" / "package_skill.py"))
        self.assertEqual(package["skill_drift"](), [], "Run: python3 -IB scripts/package_skill.py --sync-skill")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "yichen-research"
            package["build"](target)
            self.assertEqual(tree(SKILL), tree(target))
        for path in SKILL.rglob("*"):
            self.assertFalse(path.is_symlink(), path)

    def test_copy_of_the_folder_runs_where_an_installer_puts_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A project that happens to have its own pyproject.toml and src/ must not confuse the launcher.
            project = Path(tmp) / "project"
            other = project / "src" / "yichen_research"
            other.mkdir(parents=True)
            (other / "__init__.py").write_text("")
            (other / "cli.py").write_text("raise RuntimeError('loaded the host project')\n")
            (project / "pyproject.toml").write_text("[project]\nname = \"other\"\n")
            for agent_dir in (Path(tmp) / "home" / ".claude", project / ".agents", project):
                installed = agent_dir / "skills" / "yichen-research"
                shutil.copytree(SKILL, installed, ignore=shutil.ignore_patterns("__pycache__"))
                options = {"cwd": tmp, "capture_output": True, "text": True, "timeout": 30,
                           "env": {"HOME": tmp, "PATH": os.defpath, "LANG": "en_US.UTF-8"}}
                binary = [sys.executable, "-IB", str(installed / "scripts" / "run.py")]
                version = subprocess.run(binary + ["--version"], **options)
                self.assertEqual(version.returncode, 0, version.stderr)
                self.assertEqual(version.stdout.strip(), "yichen-research " + __version__)
                plan = subprocess.run(binary + ["--tier", "free", "search", "--query", "youtube:coffee",
                                                "--limit", "3", "--plan"], **options)
                self.assertEqual(plan.returncode, 0, plan.stderr)
                result = json.loads(plan.stdout)
                self.assertEqual((result["status"], result["network_requests"]), ("plan", 0))
                self.assertFalse(list(installed.rglob("__pycache__")))

    def test_sync_repairs_stale_files_but_never_writes_through_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "checkout"
            for name in ("scripts", "src", "skills"):
                shutil.copytree(REPO / name, repo / name, ignore=shutil.ignore_patterns("__pycache__"))
            cli = [sys.executable, "-IB", str(repo / "scripts/package_skill.py")]
            skill = repo / "skills/yichen-research"
            license_copy = skill / "LICENSE"
            license_copy.write_text("old")
            shutil.copyfile(REPO / "LICENSE", repo / "LICENSE")

            def run(*args):
                return subprocess.run(cli + list(args), cwd=tmp, capture_output=True, text=True, timeout=20)

            self.assertNotEqual(run("--check").returncode, 0)
            self.assertNotEqual(run("--check", "--sync-skill").returncode, 0)
            self.assertEqual(license_copy.read_text(), "old")
            self.assertEqual(run("--sync-skill").returncode, 0)
            self.assertEqual(license_copy.read_bytes(), (REPO / "LICENSE").read_bytes())
            self.assertEqual(run("--check").returncode, 0)
            # Mimic a developer pointing a generated directory at a different checkout.
            external = repo / "other-src"
            (skill / "src").rename(external)
            (skill / "src").symlink_to(external, target_is_directory=True)
            other = external / "yichen_research" / "cli.py"
            other.write_text("keep me")
            self.assertNotEqual(run("--sync-skill").returncode, 0)
            self.assertEqual(other.read_text(), "keep me")

    def test_checkout_runs_the_sources_being_edited(self):
        # In the repository itself the launcher must not silently run the mirrored copy.
        launcher = str(SKILL / "scripts" / "run.py")
        probe = ("import runpy, sys\n"
                 f"sys.argv = [{launcher!r}, '--version']\n"
                 "try:\n"
                 f"    runpy.run_path({launcher!r}, run_name='__main__')\n"
                 "except SystemExit:\n"
                 "    pass\n"
                 "import yichen_research\n"
                 "print(yichen_research.__file__)\n")
        out = subprocess.run([sys.executable, "-IB", "-c", probe], capture_output=True, text=True, timeout=30,
                             cwd=str(REPO), env={"HOME": str(REPO), "PATH": os.defpath, "LANG": "en_US.UTF-8"})
        self.assertEqual(out.returncode, 0, out.stderr)
        loaded = Path(out.stdout.strip().splitlines()[-1]).resolve()
        self.assertEqual(loaded, (REPO / "src" / "yichen_research" / "__init__.py").resolve())


if __name__ == "__main__":
    unittest.main()
