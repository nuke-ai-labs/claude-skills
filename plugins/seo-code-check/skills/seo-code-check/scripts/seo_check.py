#!/usr/bin/env python3
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from seocheck.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
