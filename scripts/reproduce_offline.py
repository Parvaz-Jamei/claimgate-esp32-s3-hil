"""One-command offline reproduction and verification (no ESP32 hardware required).

Re-runs all five offline analysis scripts into a temporary workspace, compares
their semantic JSON output (ignoring generation timestamps) against the committed
``analysis_v2/`` and ``analysis_v3/`` summaries, verifies release manifests via
``scripts/verify_release_manifest.py``, and executes the five core unit-test
suites.

Never modifies raw data, locked protocol documents, firmware, or committed
summary files.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
VOLATILE_KEYS = frozenset({
    "generated_utc",
    "timestamp_utc",
    "elapsed_s",
    "file_mtime_utc",
    "mtime_utc",
    "distinct_file_mtimes_utc_count",
})
PATH_KEYS = frozenset({"data_directory"})
FLOAT_REL_TOL = 1e-12
FLOAT_ABS_TOL = 1e-12

CORE_TEST_SUITES = (
    "tests/test_dual_board_v2.py",
    "tests/test_protocol_v2.py",
    "tests/test_lineframe_interop.py",
    "tests/test_fault_free_frontier.py",
    "tests/test_release_docs_consistency.py",
)


def _normalize_data_path(val: Any) -> Any:
    if not isinstance(val, str):
        return val
    norm = val.replace("\\", "/")
    for marker in ("data/raw_v2/", "data/raw_v3/"):
        idx = norm.find(marker)
        if idx >= 0:
            return norm[idx:]
    return norm


def _strip_volatile(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in VOLATILE_KEYS:
                continue
            out[k] = _normalize_data_path(v) if k in PATH_KEYS else _strip_volatile(v)
        return out
    if isinstance(obj, list):
        return [_strip_volatile(v) for v in obj]
    return obj


def _semantic_diffs(exp: Any, act: Any, path: str = "$") -> list[str]:
    if isinstance(exp, bool) or isinstance(act, bool):
        return [] if type(exp) is type(act) and exp == act else [f"{path}: {exp!r} != {act!r}"]
    if isinstance(exp, (int, float)) and isinstance(act, (int, float)):
        fe, fa = float(exp), float(act)
        if math.isnan(fe) and math.isnan(fa):
            return []
        if math.isclose(fe, fa, rel_tol=FLOAT_REL_TOL, abs_tol=FLOAT_ABS_TOL):
            return []
        return [f"{path}: {exp!r} != {act!r}"]
    if isinstance(exp, dict) and isinstance(act, dict):
        diffs: list[str] = []
        for k in sorted(set(exp) | set(act)):
            if k not in exp:
                diffs.append(f"{path}.{k}: extra key")
            elif k not in act:
                diffs.append(f"{path}.{k}: missing key")
            else:
                diffs.extend(_semantic_diffs(exp[k], act[k], f"{path}.{k}"))
        return diffs
    if isinstance(exp, list) and isinstance(act, list):
        if len(exp) != len(act):
            return [f"{path}: len {len(exp)} != {len(act)}"]
        diffs = []
        for idx, (xe, xa) in enumerate(zip(exp, act, strict=True)):
            diffs.extend(_semantic_diffs(xe, xa, f"{path}[{idx}]"))
        return diffs
    return [] if exp == act else [f"{path}: {exp!r} != {act!r}"]


def _run(cmd: list[str], cwd: Path, env: dict[str, str], label: str) -> None:
    print(f"[RUN] {label}")
    proc = subprocess.run(cmd, cwd=cwd, env=env, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Step failed ({proc.returncode}): {label}")


def _compare_json(label: str, expected_path: Path, actual_path: Path) -> None:
    exp = _strip_volatile(json.loads(expected_path.read_text(encoding="utf-8")))
    act = _strip_volatile(json.loads(actual_path.read_text(encoding="utf-8")))
    diffs = _semantic_diffs(exp, act)
    if diffs:
        preview = "; ".join(diffs[:10])
        raise RuntimeError(f"JSON semantic mismatch for {label} ({len(diffs)} diffs): {preview}")
    print(f"[OK]  {label} matches committed summary semantically (float tol {FLOAT_REL_TOL:g})")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Re-run all five offline analysis scripts, compare semantic JSON output "
            "against committed summaries, verify release manifests, and run the "
            "five core unit-test suites (no ESP32 hardware required)."
        )
    )
    parser.add_argument(
        "--codontrace-src",
        type=Path,
        default=None,
        help="Path to codontrace-genesis src/ directory (overrides CODONTRACE_SRC).",
    )
    parser.add_argument(
        "--skip-tests",
        action="store_true",
        help="Skip the 5-file pytest step after analyses and manifest verification.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    py = sys.executable
    env = os.environ.copy()
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if args.codontrace_src is not None:
        cand = args.codontrace_src.resolve()
        if not cand.is_dir():
            raise SystemExit(f"ERROR: --codontrace-src directory not found: {cand}")
        env["CODONTRACE_SRC"] = str(cand)
    src_path = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = (
        f"{src_path}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_path
    )
    # Fail closed early and log exact resolved codontrace version/path.
    _run(
        [
            py,
            "-c",
            (
                "from hil_study._platform import check_codontrace_version; "
                "ver, path = check_codontrace_version(); "
                "print(f'[OK]  resolved codontrace {ver} from {path}')"
            ),
        ],
        REPO_ROOT,
        env,
        "Verify codontrace resolution",
    )

    with tempfile.TemporaryDirectory(prefix="claimgate_hil_repro_") as tmp_str:
        tmp = Path(tmp_str)
        r1_out = tmp / "single_board_pwm_summary.json"
        r2_out = tmp / "single_board_pwm_r2_summary.json"

        # 1. Stage 1 R1 and R2 (support explicit --out).
        _run(
            [py, "scripts/analyze_single_board_v2.py", "--out", str(r1_out)],
            REPO_ROOT,
            env,
            "Stage 1 R1 analysis (analyze_single_board_v2.py)",
        )
        _compare_json(
            "analysis_v2/single_board_pwm_summary.json",
            REPO_ROOT / "analysis_v2/single_board_pwm_summary.json",
            r1_out,
        )

        _run(
            [py, "scripts/analyze_single_board_v2_r2.py", "--out", str(r2_out)],
            REPO_ROOT,
            env,
            "Stage 1 R2 analysis (analyze_single_board_v2_r2.py)",
        )
        _compare_json(
            "analysis_v2/single_board_pwm_r2_summary.json",
            REPO_ROOT / "analysis_v2/single_board_pwm_r2_summary.json",
            r2_out,
        )

        # 2. Stage 1 R3, Stage 2, and Stage 3/3b write to fixed repo-relative paths;
        # snapshot committed summaries and restore original bytes after semantic check.
        fixed_jobs = (
            (
                "scripts/analyze_single_board_v2_r3.py",
                REPO_ROOT / "analysis_v2/single_board_pwm_r3_summary.json",
                "Stage 1 R3 analysis (analyze_single_board_v2_r3.py)",
            ),
            (
                "scripts/analyze_stage2_dual_board.py",
                REPO_ROOT / "analysis_v2/stage2_dual_board_summary.json",
                "Stage 2 dual-board analysis (analyze_stage2_dual_board.py)",
            ),
            (
                "scripts/analyze_stage3_mcpwm.py",
                REPO_ROOT / "analysis_v3/stage3_mcpwm_summary.json",
                "Stage 3/3b MCPWM analysis (analyze_stage3_mcpwm.py)",
            ),
        )
        for script_rel, out_path, label in fixed_jobs:
            backup = tmp / out_path.name
            shutil.copy2(out_path, backup)
            try:
                _run([py, script_rel], REPO_ROOT, env, label)
                _compare_json(out_path.relative_to(REPO_ROOT).as_posix(), backup, out_path)
            finally:
                shutil.copy2(backup, out_path)

    # 3. Verify release manifest, RO-Crate 1.1 flat @graph, and SHA256SUMS.
    _run(
        [py, "scripts/verify_release_manifest.py"],
        REPO_ROOT,
        env,
        "Release manifest & SHA256SUMS verifier",
    )

    # 4. Run core offline unit-test suites.
    if args.skip_tests:
        print("[SKIP] Core offline pytest suites (--skip-tests)")
    else:
        _run(
            [py, "-m", "pytest", "-q", *CORE_TEST_SUITES],
            REPO_ROOT,
            env,
            "Core offline pytest suites (5 files)",
        )
    print("[PASS] Full offline reproduction succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
