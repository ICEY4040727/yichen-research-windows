"""The portable Skill contains general data operations without business templates."""
import io
from contextlib import redirect_stdout
import json
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
import unittest

from yichen_research.cli import build_parser


class DataBundleTests(unittest.TestCase):
    def test_bundle_has_one_entry_no_business_recipes_and_runnable_examples(self):
        root = Path(__file__).resolve().parents[1]
        package = runpy.run_path(str(root / "scripts/package_skill.py"))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "yichen-research"
            package["build"](target)
            self.assertEqual(list(target.rglob("SKILL.md")), [target / "SKILL.md"])
            self.assertFalse((target / "recipes").exists())
            for source in target.rglob("*.py"):
                self.assertNotRegex(source.read_text(encoding="utf-8"),
                                    r"(?i)mcp[.]exa[.]ai|api[.]you[.]com|tools/call|web_(fetch|search)_exa|free_mcp",
                                    str(source))
            guide = (target / "SKILL.md").read_text(encoding="utf-8")
            parser = build_parser()
            docs = [*target.rglob("*.md"), root / "README.md", root / "README.zh-CN.md"]
            for doc in docs:
                content = doc.read_text(encoding="utf-8")
                self.assertNotRegex(content, r"recipes/|调研模板|机构周报|达人筛选|品牌反馈|Batch research recipes")
                for link in re.findall(r"\]\(([^)]+\.md)(?:#[^)]+)?\)", content):
                    if "://" not in link:
                        self.assertTrue((doc.parent / link).is_file(), link)
                for line in re.findall(r"^yichen-research (.+)$", content, re.M):
                    if line.endswith(chr(92)):
                        continue
                    args = shlex.split(line.replace("$APPROVED_CREDITS", "1"))
                    with redirect_stdout(io.StringIO()):
                        if args == ["--version"]:
                            with self.assertRaises(SystemExit) as exit_status:
                                parser.parse_args(args)
                            self.assertEqual(exit_status.exception.code, 0)
                        else:
                            parser.parse_args(args)
            self.assertNotIn("batch_quote", guide)
            self.assertNotIn("--mcp", guide)
            # Comment research uses the general commands. No platform has a private purchase path.
            for text in (guide, *(doc.read_text(encoding="utf-8") for doc in docs)):
                self.assertIsNone(re.search(r"tiktok-comments (?:plan|trial|quote|fetch|analyze)|--rest\b", text))
            self.assertIn("analyze-comments", guide)
            cmd = [sys.executable, "-IB", str(target / "scripts/run.py"), "analyze-comments", "-"]
            for stdin, platform in [
                ("status,target,comment_id,text\ncompleted,https://www.tiktok.com/@fixture/video/123456789,1,test", "tiktok"),
                ("status,platform,post_url,comment_id,text\ncompleted,youtube,https://www.youtube.com/watch?v=U14gMv-ZZeI,1,test",
                 "youtube"),
            ]:
                proc = subprocess.run(cmd, cwd=tmp, env={"HOME": tmp, "LANG": "en_US.UTF-8"},
                                      capture_output=True, text=True, input=stdin, timeout=15, check=True)
                result = json.loads(proc.stdout)
                self.assertEqual((result["unique_comments"], result["platforms"]), (1, {platform: 1}))
