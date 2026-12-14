"""`python -m qualgentbench.episode_record <folder> [...]`: validate episode records.

Prints `OK <folder>` or every problem, one per line. Exit 0 when every folder is valid,
1 when any is not, 2 on a usage error."""

from __future__ import annotations

import sys

from . import validate_record


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 2 if not args else 0
    bad = 0
    for folder in args:
        errors = validate_record(folder)
        if errors:
            bad += 1
            print(f"INVALID {folder}")
            for e in errors:
                print(f"  {e}")
        else:
            print(f"OK {folder}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
