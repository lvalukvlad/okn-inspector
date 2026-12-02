#!/usr/bin/env python3
"""Устаревшее имя. Используйте scripts/check_llm.py."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_llm import main  # noqa: E402

if __name__ == "__main__":
    print("Примечание: check_openrouter.py переименован в check_llm.py.", file=sys.stderr)
    raise SystemExit(main())
