"""The journey scorer's closure hash, for the tests: `src/qualgentbench/scorer_closure.py`
loaded by path and re-exported (QUA-3834 moved it into the package, where the scoring
release hashes it at run time).

Loaded by path, never through `import qualgentbench`, so the file stays what it was:
stdlib only, runnable under any interpreter with no package installed
(`python3.11 -I tests/scorer_closure.py [--list]` prints the version and the hash).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "src" / "qualgentbench" / "scorer_closure.py"
_NAME = "_qualgentbench_scorer_closure"

if _NAME in sys.modules:
    _mod = sys.modules[_NAME]
else:
    _spec = importlib.util.spec_from_file_location(_NAME, _PATH)
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod            # a dataclass needs its module registered
    _spec.loader.exec_module(_mod)

globals().update({k: v for k, v in vars(_mod).items() if not k.startswith("__")})

if __name__ == "__main__":
    _mod.main(sys.argv)
