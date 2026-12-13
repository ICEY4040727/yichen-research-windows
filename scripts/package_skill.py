"""Build a clean, self-contained Skill directory. Run from the repository checkout."""
import argparse
import hashlib
from pathlib import Path
import shutil
from typing import Dict

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "yichen-research"
RUNTIME = ROOT / "src" / "yichen_research"
PACKAGES = (
    ".", "core", "providers", "providers/social_free", "providers/social_official",
    "providers/social_local_ext", "providers/social_sba", "providers/social_tiered",
)


def bundle_files() -> Dict[Path, Path]:
    files = {Path("LICENSE"): ROOT / "LICENSE"}
    for rel in ("SKILL.md", "scripts/run.py", "references/agent-data-spec.md",
                "references/provider-contract.md", "references/access-guide.md"):
        files[Path(rel)] = SKILL / rel
    for name in ("tiktok-comments", "agency-weekly", "xiaohongshu", "creator-review", "brand-feedback"):
        rel = Path("recipes") / (name + ".md")
        files[rel] = SKILL / rel
    for package in PACKAGES:
        directory = RUNTIME / package
        if not (directory / "__init__.py").is_file():
            raise ValueError(f"Missing package {package}")
        for source in sorted(directory.glob("*.py")):
            files[source.relative_to(ROOT)] = source
    for source in files.values():
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f"Missing or linked source {source.relative_to(ROOT)}")
    return files


def build(target: Path) -> str:
    files = bundle_files()
    target.mkdir(parents=True, exist_ok=False)
    digest = hashlib.sha256()
    for rel, source in sorted(files.items()):
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        digest.update(rel.as_posix().encode() + b"\0" + hashlib.sha256(dest.read_bytes()).digest())
    return digest.hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New, non-existing destination directory")
    destination = parser.parse_args().output
    print(f"{build(destination)}  {destination}")
