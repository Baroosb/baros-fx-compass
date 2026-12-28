"""Sandbox entrypoint for Baros FX Compass (predicted-forex-week-01).

The make.fun sandbox runs offline with no secrets. All it needs is the
bind receipt: copy PREDICTED.json from the repository root (/bot) to
/output/PREDICTED.json, byte for byte, so the grader can verify the
agent binding and read the signed performance window from predicted.gg.
Live trading happens outside the sandbox in python/bot.py.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    source = bot_dir / "PREDICTED.json"
    if not source.is_file():
        # Local runs (repo root as cwd) fall back to the file beside us.
        local = Path(__file__).resolve().parent / "PREDICTED.json"
        if local.is_file():
            source = local
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(source, output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"cannot copy PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    print("PREDICTED.json copied to output")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
