"""Run the bundled CLI from any working directory, without installing a wheel."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    root = Path(__file__).resolve().parents[1]
    src = root / "src"
    if root.parent.name == "skills" and len(root.parents) >= 2:
        checkout = root.parents[1]
        # Use live sources only in the development checkout. A host project may
        # have its own pyproject.toml and even a package with the same name.
        if ((checkout / "scripts" / "package_skill.py").is_file()
                and (checkout / "pyproject.toml").is_file()
                and (checkout / "src" / "yichen_research" / "cli.py").is_file()):
            src = checkout / "src"
    if not (src / "yichen_research" / "cli.py").is_file():
        raise SystemExit("Missing CLI sources. Rebuild the bundle with scripts/package_skill.py.")
    sys.path.insert(0, str(src))
    from yichen_research.cli import main
    raise SystemExit(main())
