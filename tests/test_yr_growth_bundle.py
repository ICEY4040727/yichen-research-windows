"""A single portable skill must expose the recipes and their runnable commands."""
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


class RecipeBundleTests(unittest.TestCase):
    def test_bundle_has_one_entry_five_bilingual_recipes_and_runnable_examples(self):
        root = Path(__file__).resolve().parents[1]
        package = runpy.run_path(str(root / "scripts/package_skill.py"))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "yichen-research"
            package["build"](target)
            self.assertEqual(list(target.rglob("SKILL.md")), [target / "SKILL.md"])
            docs = sorted((target / "recipes").glob("*.md"))
            self.assertEqual([p.stem for p in docs], ["agency-weekly", "brand-feedback", "creator-review",
                                                       "tiktok-comments", "xiaohongshu"])
            guide = (target / "SKILL.md").read_text(encoding="utf-8")
            parser = build_parser()
            for doc in docs:
                self.assertIn("recipes/" + doc.name, guide)
                for readme in ("README.zh-CN.md", "README.md"):
                    self.assertIn("skills/yichen-research/recipes/" + doc.name, (root / readme).read_text())
                content = doc.read_text(encoding="utf-8")
                self.assertIn("## 中文", content)
                self.assertIn("## English", content)
                for line in re.findall(r"^yichen-research (.+)$", content, re.M):
                    args = shlex.split(line.replace('"$CREDITS"', "1"))
                    with redirect_stdout(io.StringIO()):
                        parser.parse_args(args)
                for link in re.findall(r"\]\(([^)]+\.md)\)", content):
                    self.assertTrue((doc.parent / link).is_file(), link)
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
