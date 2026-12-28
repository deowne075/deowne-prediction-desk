"""make.fun sandbox entrypoint for predicted-predictions-week-01 (program/v1, Python 3.13, stdlib only).

Copies PREDICTED.json from /bot/PREDICTED.json to /output/PREDICTED.json, byte-identical and
deterministic across runs. No network access is used or needed: everything the sandbox scores
is the bind file at the repository root.

Defaults (exactly what the harness expects):
  /bot/PREDICTED.json  ->  /output/PREDICTED.json

Test overrides (never used by the harness, which invokes `python3 main.py` with no arguments):
  python3 main.py [SRC] [DST]
  or the environment variables MAKEFUN_BOT_FILE / MAKEFUN_OUT_FILE.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_SRC = "/bot/PREDICTED.json"
DEFAULT_DST = "/output/PREDICTED.json"


def main(argv: list[str]) -> int:
    src = Path(argv[0]) if len(argv) > 0 else Path(os.environ.get("MAKEFUN_BOT_FILE", DEFAULT_SRC))
    dst = Path(argv[1]) if len(argv) > 1 else Path(os.environ.get("MAKEFUN_OUT_FILE", DEFAULT_DST))

    if not src.is_file():
        print(
            f"error: source bind file not found: {src} "
            f"(expected PREDICTED.json at {src}; run bind.py and keep PREDICTED.json at the repo root)",
            file=sys.stderr,
        )
        return 1

    try:
        data = src.read_bytes()
    except OSError as exc:
        print(f"error: cannot read {src}: {exc}", file=sys.stderr)
        return 1

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
    except OSError as exc:
        print(f"error: cannot write {dst}: {exc}", file=sys.stderr)
        return 1

    # Verify byte-identical; a divergence means the copy step itself is broken.
    if dst.read_bytes() != data:
        print(f"error: {dst} is not byte-identical to {src}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
