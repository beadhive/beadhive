"""The isolation port (``scripts/isolation.py``) for harness code that cannot rely on ``sys.path``.

The oracle harness also runs as a script
(``PYTHONPATH=tests python tests/harness/oracle_corpus.py``) and the stateful fixtures load while
pytest is still assembling its path, so ``from scripts import isolation`` is not always importable
there. This module hands back the same stdlib-only port by file path when the package import is
not available. Harness code asks the port ``inside_fence()`` and reads ``FENCE_MARKER`` instead of
spelling the historical marker variable (bh-1e1b9k).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_PORT = Path(__file__).resolve().parents[2] / "scripts" / "isolation.py"


def _load() -> ModuleType:
    try:
        from scripts import isolation as module
    except ImportError:
        spec = importlib.util.spec_from_file_location("isolation", _PORT)
        if spec is None or spec.loader is None:
            raise
        module = importlib.util.module_from_spec(spec)
        sys.modules.setdefault(spec.name, module)
        spec.loader.exec_module(module)
    return module


isolation = _load()
