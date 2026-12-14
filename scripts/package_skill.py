"""Build a clean, self-contained Skill directory. Run from the repository checkout.

`--sync-skill` copies the same bundle into skills/yichen-research, so installers that copy only
that folder, such as `npx skills add mcncarl/yichen-research-skill`, get a working Skill.
Run it after changing anything under src/. `--check` reports drift without writing.
"""
import argparse
import hashlib
from pathlib import Path
import shutil
from typing import Dict, List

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


def skill_drift(write: bool = False) -> List[str]:
    """List what differs between skills/yichen-research and the bundle.

    With write=True, missing or outdated copies are written first and are not reported.
    Files that the bundle does not contain are only reported. Remove them by hand.
    """
    wanted = bundle_files()
    drift = []
    for rel, source in sorted(wanted.items()):
        dest = SKILL / rel
        if dest.is_symlink() or dest.resolve() != dest:
            drift.append(f"{rel.as_posix()} has a linked destination")
            continue
        if dest == source or (dest.is_file() and dest.read_bytes() == source.read_bytes()):
            continue
        if write:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        else:
            drift.append(f"{rel.as_posix()} differs from {source.relative_to(ROOT).as_posix()}")
    for path in sorted(SKILL.rglob("*")):
        rel = path.relative_to(SKILL)
        if path.is_symlink() or (path.is_file() and "__pycache__" not in rel.parts and rel not in wanted):
            drift.append(f"{rel.as_posix()} is not part of the bundle")
    return drift


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("output", type=Path, nargs="?", help="New, non-existing destination directory")
    action.add_argument("--sync-skill", action="store_true",
                        help="Copy LICENSE and the runtime into skills/yichen-research")
    action.add_argument("--check", action="store_true",
                        help="Report differences between skills/yichen-research and the bundle")
    args = parser.parse_args()
    if args.sync_skill or args.check:
        remaining = skill_drift(write=args.sync_skill)
        for line in remaining:
            print(line)
        if not remaining:
            print("skills/yichen-research matches the bundle")
        raise SystemExit(1 if remaining else 0)
    print(f"{build(args.output)}  {args.output}")
