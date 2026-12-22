"""Run every benchmark self-test suite.

    python -m benchmark.tests.run_all

Django's test runner does not and must not execute these: discovery looks for
``test*.py``, and these are named ``check_*.py`` precisely so that
``python manage.py test`` cannot import them and fail on numpy, which is a
benchmark-only dependency and is not in the project's requirements.txt.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SUITES = ("check_harness", "check_isolation", "check_pilot", "check_annotator")


def main() -> int:
    import importlib
    failed = []
    for name in SUITES:
        print(f"\n{'=' * 68}\n{name}\n{'=' * 68}")
        module = importlib.import_module(f"benchmark.tests.{name}")
        try:
            code = module.main()
        except SystemExit as exit_code:
            code = exit_code.code or 0
        if code:
            failed.append(name)
    print(f"\n{'=' * 68}")
    if failed:
        print(f"FAILED suites: {', '.join(failed)}")
        return 1
    print(f"all {len(SUITES)} benchmark suites passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
