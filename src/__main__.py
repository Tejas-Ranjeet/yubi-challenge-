"""Module fallback entrypoint (`python -m src [run|bench]`)."""

from __future__ import annotations

import sys

from src.report.cli import main

if __name__ == "__main__":
    sys.exit(main())
