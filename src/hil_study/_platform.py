"""Resolve the local codontrace-genesis platform checkout (v0.3.0b36+)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_GENESIS_SRC = Path(r"E:\Isi\repos\codontrace-genesis\src")
DEFAULT_SWARM_ROOT = Path(r"E:\Isi\repos\CodonTraceSwarm")


def ensure_codontrace_importable() -> tuple[str, str]:
    """Ensure the intended codontrace-genesis source tree is importable.

    Returns ``(version, module_path)``. Honors ``CODONTRACE_SRC`` when set,
    otherwise prefers the sibling ``E:\\Isi\\repos\\codontrace-genesis\\src``
    checkout over any older global site-packages install.
    """
    env_src = os.environ.get("CODONTRACE_SRC")
    candidate = Path(env_src) if env_src else DEFAULT_GENESIS_SRC
    if candidate.is_dir():
        cand_str = str(candidate.resolve())
        if cand_str not in sys.path:
            sys.path.insert(0, cand_str)

    import importlib.metadata

    import codontrace

    mod_path = str(Path(codontrace.__file__).resolve())
    try:
        # Prefer pyproject version when running straight from source checkout.
        repo_pyproject = Path(codontrace.__file__).resolve().parents[2] / "pyproject.toml"
        version = getattr(codontrace, "__version__", "unknown")
        if repo_pyproject.is_file():
            for line in repo_pyproject.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith('version = "') and stripped.endswith('"'):
                    version = stripped.split('"', 2)[1]
                    break
        else:
            version = importlib.metadata.version("codontrace")
    except (OSError, importlib.metadata.PackageNotFoundError, IndexError, ValueError):
        version = getattr(codontrace, "__version__", "unknown")
    return version, mod_path
