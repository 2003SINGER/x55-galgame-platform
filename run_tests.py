#!/usr/bin/env python3
"""One-command test runner for the X55 Platform v1 offline prototype.

Usage (from D:\\desk\\X55\\x55-platform-v1):
    python run_tests.py
    python run_tests.py -q
"""
from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-q", "--quiet", action="store_true")
    args = parser.parse_args(argv)
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    suite = unittest.defaultTestLoader.discover(
        str(root / "tests"), top_level_dir=str(root), pattern="test_*.py"
    )
    runner = unittest.TextTestRunner(verbosity=1 if args.quiet else 2)
    result = runner.run(suite)
    print(
        f"X55-PLATFORM-V1: ran={result.testsRun} "
        f"failures={len(result.failures)} errors={len(result.errors)} "
        f"skipped={len(result.skipped)}"
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
