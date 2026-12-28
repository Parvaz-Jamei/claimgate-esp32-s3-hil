"""Resolve the local codontrace-genesis platform checkout (commit a2461dc2+)."""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import sys
from pathlib import Path
from types import ModuleType

DEFAULT_GENESIS_SRC = Path(r"E:\Isi\repos\codontrace-genesis\src")
DEFAULT_SWARM_ROOT = Path(r"E:\Isi\repos\CodonTraceSwarm")
REQUIRED_GENESIS_COMMIT = "a2461dc2b3422e59ddc57897c7e7db830d47256e"
REQUIRED_CODONTRACE_MODULES = (
    "codontrace.swarm.transport.line_frame",
    "codontrace.claimgate.zero_failure",
)


def _sys_path_has_extracted_modules() -> bool:
    for entry in sys.path:
        if not entry:
            continue
        root = Path(entry)
        try:
            if all(
                (root / Path(*mod.split(".")).with_suffix(".py")).is_file()
                for mod in REQUIRED_CODONTRACE_MODULES
            ):
                return True
        except OSError:
            continue
    return False


def _read_codontrace_version(codontrace_mod: ModuleType) -> str:
    try:
        # Prefer pyproject version when running straight from source checkout.
        mod_file = getattr(codontrace_mod, "__file__", None)
        if mod_file is not None:
            repo_pyproject = Path(mod_file).resolve().parents[2] / "pyproject.toml"
            if repo_pyproject.is_file():
                for line in repo_pyproject.read_text(encoding="utf-8").splitlines():
                    stripped = line.strip()
                    if stripped.startswith('version = "') and stripped.endswith('"'):
                        return stripped.split('"', 2)[1]
        return importlib.metadata.version("codontrace")
    except (OSError, importlib.metadata.PackageNotFoundError, IndexError, ValueError, TypeError):
        return str(getattr(codontrace_mod, "__version__", "unknown"))


def _has_installed_extracted_codontrace() -> bool:
    """Detect pip or PEP-660 editable installs providing required modules without import side effects."""
    try:
        dist = importlib.metadata.distribution("codontrace")
    except importlib.metadata.PackageNotFoundError:
        return False
    files = dist.files or ()
    # Standard wheel / metadata file listing check.
    normalized = {str(f).replace("\\", "/") for f in files}
    if all(
        ("/".join(mod.split(".")) + ".py") in normalized
        for mod in REQUIRED_CODONTRACE_MODULES
    ):
        return True
    # PEP-660 editable installs omit source files from RECORD; inspect finder/direct_url source tree.
    try:
        direct_url = dist.read_text("direct_url.json") or ""
        if '"editable": true' in direct_url.replace(" ", "") or '"editable":true' in direct_url.replace(" ", ""):
            import json as _json
            from urllib.parse import unquote, urlparse

            info = _json.loads(direct_url)
            url = str(info.get("url", ""))
            if url.startswith("file://"):
                repo_root = Path(unquote(urlparse(url).path))
                if os.name == "nt" and str(repo_root).startswith("\\") and len(str(repo_root)) > 2:
                    repo_root = Path(str(repo_root).lstrip("\\/"))
                for base in (repo_root / "src", repo_root):
                    if all(
                        (base / Path(*mod.split(".")).with_suffix(".py")).is_file()
                        for mod in REQUIRED_CODONTRACE_MODULES
                    ):
                        return True
    except (OSError, ValueError, TypeError):
        return False
    # Also check editable/meta_path finders directly when not yet shadowed by DEFAULT_GENESIS_SRC.
    return False


def _codontrace_pkg_root(mod: ModuleType) -> Path | None:
    mod_file = getattr(mod, "__file__", None)
    if mod_file is None:
        return None
    resolved = Path(mod_file).resolve()
    parts = mod.__name__.split(".")
    try:
        # Walk up to the directory containing the top-level 'codontrace' package.
        # For package __init__.py (e.g. .../src/codontrace/__init__.py), walk len(parts)
        # levels; for a leaf module (e.g. .../src/codontrace/a/b.py), walk len(parts) - 1.
        depth = len(parts) if resolved.name == "__init__.py" else len(parts) - 1
        return resolved.parents[depth]
    except IndexError:
        return None


def _ensure_same_codontrace_root(codontrace_mod: ModuleType, sub_mod: ModuleType, module_name: str) -> None:
    base_root = _codontrace_pkg_root(codontrace_mod)
    sub_root = _codontrace_pkg_root(sub_mod)
    if base_root is not None and sub_root is not None and base_root != sub_root:
        raise ImportError(
            f"Split-brain codontrace import detected: 'codontrace' loaded from {base_root} "
            f"while {module_name!r} loaded from {sub_root}. Remove conflicting paths or set "
            f"CODONTRACE_SRC explicitly to a checkout at commit {REQUIRED_GENESIS_COMMIT}."
        )


def ensure_codontrace_importable() -> tuple[str, str]:
    """Ensure the intended codontrace-genesis source tree is importable.

    Returns ``(version, module_path)``. Honors ``CODONTRACE_SRC`` strictly when
    set (failing closed if the path does not exist), preserves explicit
    ``sys.path`` source trees and PEP-660 editable/wheel installs providing the
    extracted modules, and otherwise prefers the sibling
    ``E:\\Isi\\repos\\codontrace-genesis\\src`` checkout over any older global
    site-packages install.
    """
    env_src = os.environ.get("CODONTRACE_SRC")
    if env_src:
        candidate = Path(env_src)
        if not candidate.is_dir():
            raise ImportError(
                f"CODONTRACE_SRC={env_src!r} does not exist or is not a directory. "
                f"Point CODONTRACE_SRC to a codontrace-genesis checkout at commit "
                f"{REQUIRED_GENESIS_COMMIT[:8]} or later."
            )
        cand_str = str(candidate.resolve())
        if cand_str not in sys.path:
            sys.path.insert(0, cand_str)
    elif (
        "codontrace" not in sys.modules
        and not _sys_path_has_extracted_modules()
        and not _has_installed_extracted_codontrace()
        and DEFAULT_GENESIS_SRC.is_dir()
    ):
        cand_str = str(DEFAULT_GENESIS_SRC.resolve())
        if cand_str not in sys.path:
            sys.path.insert(0, cand_str)

    import codontrace

    mod_path = str(Path(codontrace.__file__).resolve())
    version = _read_codontrace_version(codontrace)
    return version, mod_path


def require_codontrace_module(module_name: str) -> ModuleType:
    """Import a required codontrace submodule or fail closed with guidance."""
    try:
        version, mod_path = ensure_codontrace_importable()
    except ModuleNotFoundError as exc:
        raise ImportError(
            "Unable to import codontrace. Set CODONTRACE_SRC to a codontrace-genesis "
            f"checkout at commit {REQUIRED_GENESIS_COMMIT[:8]} or later, or install "
            f"codontrace from {REQUIRED_GENESIS_COMMIT}."
        ) from exc

    import codontrace

    try:
        sub_mod = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise ImportError(
            f"Loaded codontrace {version} ({mod_path}) is missing required module "
            f"{module_name!r} (older installs such as 0.3.0b30 are not supported). "
            "Set CODONTRACE_SRC to a codontrace-genesis checkout at commit "
            f"{REQUIRED_GENESIS_COMMIT[:8]} or later, or install codontrace from "
            f"{REQUIRED_GENESIS_COMMIT}."
        ) from exc
    _ensure_same_codontrace_root(codontrace, sub_mod, module_name)
    return sub_mod


def check_codontrace_version() -> tuple[str, str]:
    """Verify the loaded codontrace exposes all required extracted modules."""
    for module_name in REQUIRED_CODONTRACE_MODULES:
        require_codontrace_module(module_name)
    return ensure_codontrace_importable()
