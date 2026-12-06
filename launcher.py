"""Standalone launcher entry point for PyInstaller Windows .exe packaging."""

from __future__ import annotations

import os
from pathlib import Path
import sys

# Ensure src/ is importable when invoked directly outside an installed venv
_ROOT = Path(__file__).resolve().parent
_SRC = _ROOT / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from petit_assistant.main import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
