"""Pytest bootstrap: expose local src/ and codontrace-genesis v0.3.0b36 / v0.3.0b37 (pinned 66fe4585) checkout."""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from hil_study._platform import ensure_codontrace_importable

ensure_codontrace_importable()
