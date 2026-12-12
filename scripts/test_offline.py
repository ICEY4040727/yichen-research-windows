"""Run the regression suite and fail on any DNS or socket activity in the test interpreter."""
from pathlib import Path
import sys
import unittest


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "src"))
    attempts = []

    def audit(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "socket.getnameinfo", "socket.sendto"}:
            attempts.append(event)
            raise AssertionError("Unexpected network activity during offline tests")

    sys.addaudithook(audit)
    suite = unittest.defaultTestLoader.discover(str(root / "tests"))
    result = unittest.TextTestRunner().run(suite)
    print("Test interpreter network attempts:", len(attempts))
    return int(bool(attempts) or not result.wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
