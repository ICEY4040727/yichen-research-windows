"""Run the bundled CLI from any working directory, without installing a wheel."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    root = Path(__file__).resolve().parents[1]
    src = root / "src"
    if not (src / "yichen_research" / "cli.py").is_file() and root.parent.name == "skills":
        src = root.parents[1] / "src"
    if not (src / "yichen_research" / "cli.py").is_file():
        raise SystemExit("Missing CLI sources. Rebuild the bundle with scripts/package_skill.py.")
    sys.path.insert(0, str(src))
    from yichen_research.cli import main
    raise SystemExit(main())
