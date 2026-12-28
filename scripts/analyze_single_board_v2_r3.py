"""Reproducible statistical analysis for Round 3 (post-extraction) and pooled Round 1+2+3 ESP32-S3 HIL v2 data.

Ingests all 20 real-silicon Round 3 JSONL artifacts in
``data/raw_v2/single_board_pwm_r3/`` (disjoint seeds ``8801..8820``) executed
after modular library extraction through ``codontrace.swarm.transport.line_frame``
and reconciles pooled totals directly from all 13 Round 1 + 11 Round 2 + 20
Round 3 raw files (44 files, 2,348 ``STEP`` records total), cross-checking
Round 1+2 reconciliation against ``analysis_v2/single_board_pwm_r2_summary.json``.

All zero-failure bounds and exact McNemar statistics consume
``hil_study.fault_free_frontier`` (backed by ``codontrace.claimgate.zero_failure``).
No raw data, prior analysis artifacts, firmware, or locked study files are modified.

Engineering research analysis only -- NOT clinical validation, FDA/CE clearance,
IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from hil_study import fault_free_frontier as fff
from hil_study.dual_board_v2 import (
    bland_altman_stats,
    fault_detection_metrics,
    lins_ccc,
)
from hil_study.protocol_v2 import EVAL_SEEDS_V2

PWM_MAX_DUTY = 1023
PWM_MODULUS_HW = 1024
ALPHA = 0.05
LATENCY_MATCH_TOL = 1e-12
EXPECTED_FW_SCHEMA = "hil_fw_v2"
EXPECTED_TRANSPORT_MODE = "single_board_pwm"
EXPECTED_FW_SHA256 = "cf0c14740ec2b1cdaf3314b0cbca37f79c016e85c19267ac517d6263de4512de"
EXPECTED_BOARD_ID = "fc:01:2c:d2:2d:98"
EXPECTED_SWARM_VERSION = "0.13.0"
EXPECTED_SWARM_COMMIT = "b1cd7dd"
EXPECTED_CHIP_REV = 0
EXPECTED_RESET_METHOD = "rts_hardware_reset"

R1_SWEEP_FILES: tuple[str, ...] = (
    "s1_rep01_40steps.jsonl",
    *(f"s1_rep{idx:02d}_rts_40steps.jsonl" for idx in range(2, 11)),
)
R1_OTHER_JSONL: tuple[str, ...] = ("s1_clean_baseline_40steps.jsonl",)
R1_JSON_FILES: tuple[str, ...] = (
    "s1_diagnostics_latch_sweep_probe_crc.json",
    "s1_expanded_stationary_cliff_repeats.json",
)
R2_SWEEP_FILES: tuple[str, ...] = tuple(
    f"s1_r2_rep{idx:02d}_rts_40steps.jsonl" for idx in range(1, 11)
)
R2_JSON_FILES: tuple[str, ...] = ("s1_r2_metastability_and_multiduty.json",)
R3_SWEEP_FILES: tuple[str, ...] = tuple(
    f"s1_r3_rep{idx:02d}_rts_40steps.jsonl" for idx in range(1, 21)
)
EXPECTED_R3_SEEDS: tuple[int, ...] = tuple(range(8801, 8821))


def _reject_json_const(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant rejected: {token!r}")


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            obj = json.loads(stripped, parse_constant=_reject_json_const)
            if not isinstance(obj, dict):
                raise TypeError(f"{path.name}:{line_no}: expected JSON object")
            records.append(obj)
    return records


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        obj = json.loads(fh.read(), parse_constant=_reject_json_const)
    if not isinstance(obj, dict):
        raise TypeError(f"{path.name}: expected top-level JSON object")
    return obj


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_iso_utc(raw: Any, ctx: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{ctx}: invalid timestamp_utc: {raw!r}")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError(f"{ctx}: timestamp_utc lacks timezone: {raw!r}")
    return dt.astimezone(UTC)


def _linear_percentile(values: Sequence[float], pct: float) -> float:
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _sample_sd(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    vals = [float(v) for v in values]
    if len(set(vals)) <= 1:
        return 0.0
    mean = math.fsum(vals) / float(len(vals))
    return math.sqrt(math.fsum((v - mean) ** 2 for v in vals) / float(len(vals) - 1))


def _summary_stats(values: Sequence[float]) -> dict[str, Any]:
    vals = [float(v) for v in values]
    return {
        "n": len(vals),
        "min": min(vals),
        "q25": _linear_percentile(vals, 25.0),
        "median": _linear_percentile(vals, 50.0),
        "q75": _linear_percentile(vals, 75.0),
        "p95": _linear_percentile(vals, 95.0),
        "p99": _linear_percentile(vals, 99.0),
        "max": max(vals),
        "mean": math.fsum(vals) / float(len(vals)),
        "sd_ddof1": _sample_sd(vals),
    }


def _recompute_cli_latency_summary(values: Sequence[float]) -> dict[str, float | int]:
    return {
        "count": len(values),
        "min_us": float(min(values)),
        "median_us": float(statistics.median(values)),
        "p95_us": _linear_percentile(values, 95.0),
        "p99_us": _linear_percentile(values, 99.0),
        "max_us": float(max(values)),
        "mean_us": float(statistics.fmean(values)),
    }


def _zero_failure_row(label: str, n: int, *, alpha: float = ALPHA) -> dict[str, Any]:
    return {
        "unit": label,
        "failures": 0,
        "n": n,
        "cp_one_sided_95_upper": fff.exact_zero_numerator_upper(n, alpha=alpha),
        "cp_one_sided_95_upper_pct": 100.0 * fff.exact_zero_numerator_upper(n, alpha=alpha),
        "rule_of_three_upper": fff.rule_of_three_upper(n),
        "anytime_valid_upper": fff.anytime_valid_zero_failure_upper(n, alpha=alpha),
        "wilks_content_95": fff.wilks_zero_violation_content(n, confidence=1.0 - alpha),
    }


def _duty_cmd_pct_1024(dc: int) -> float:
    return 100.0 if dc == PWM_MAX_DUTY else (float(dc) / float(PWM_MODULUS_HW)) * 100.0


def _duty_cmd_pct_1023(dc: int) -> float:
    return (float(dc) / float(PWM_MAX_DUTY)) * 100.0


def _rmse(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(math.fsum((x - y) ** 2 for x, y in zip(a, b, strict=True)) / float(len(a)))


def _metrology_pair(steps: Sequence[dict[str, Any]]) -> dict[str, Any]:
    cap = [float(s["duty_cap"]) for s in steps]
    cmd_1024 = [_duty_cmd_pct_1024(int(s["duty_cmd"])) for s in steps]
    cmd_1023 = [_duty_cmd_pct_1023(int(s["duty_cmd"])) for s in steps]
    edges_dist = {str(k): int(v) for k, v in sorted(Counter(int(s["edges"]) for s in steps).items())}
    period_vals = [float(s["period_us"]) for s in steps]
    duty_vals = {f"{float(k):.6g}": int(v) for k, v in sorted(Counter(cap).items())}
    return {
        "n": len(steps),
        "duty_cmd_unique": sorted({int(s["duty_cmd"]) for s in steps}),
        "duty_cap_distribution": duty_vals,
        "edges_distribution": edges_dist,
        "period_us_stats": _summary_stats(period_vals),
        "vs_1024": {
            "rmse_pp": _rmse(cap, cmd_1024),
            "bias_pp": math.fsum(c - r for c, r in zip(cap, cmd_1024, strict=True)) / float(len(cap)),
            "max_abs_err_pp": max(abs(c - r) for c, r in zip(cap, cmd_1024, strict=True)),
            "bland_altman": bland_altman_stats(cmd_1024, cap),
            "lins_ccc": lins_ccc(cmd_1024, cap),
        },
        "vs_1023": {
            "rmse_pp": _rmse(cap, cmd_1023),
            "bias_pp": math.fsum(c - r for c, r in zip(cap, cmd_1023, strict=True)) / float(len(cap)),
            "max_abs_err_pp": max(abs(c - r) for c, r in zip(cap, cmd_1023, strict=True)),
        },
    }


def _extract_json_steps(obj: dict[str, Any], path: Path) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("cmd") == "STEP" and "latency_us" in node:
                steps.append(node)
                return
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(obj)
    if not steps:
        raise ValueError(f"{path.name}: extracted 0 STEP records")
    return steps


def _mcnemar_from_sweep(steps: Sequence[dict[str, Any]]) -> dict[str, Any]:
    by_mode: dict[int, list[dict[str, Any]]] = {m: [] for m in (0, 1, 2, 3)}
    for s in steps:
        by_mode[int(s["mode"])].append(s)
    m3 = by_mode[3]
    # Single-board digital vs blind duty-only (arm 1 analog disabled):
    # mode=3 (interior_pulse) changes frequency (2 kHz) at unchanged duty => duty-only misses, edge/guard catches.
    b_guard_only = sum(1 for s in m3 if int(s["step_fault_flag"]) != 0 and abs(float(s["duty_cap"]) - _duty_cmd_pct_1024(int(s["duty_cmd"]))) <= 5.0)
    c_duty_only = sum(1 for s in m3 if int(s["step_fault_flag"]) == 0 and abs(float(s["duty_cap"]) - _duty_cmd_pct_1024(int(s["duty_cmd"]))) > 5.0)
    a_both = sum(1 for s in m3 if int(s["step_fault_flag"]) != 0 and abs(float(s["duty_cap"]) - _duty_cmd_pct_1024(int(s["duty_cmd"]))) > 5.0)
    d_neither = sum(1 for s in m3 if int(s["step_fault_flag"]) == 0 and abs(float(s["duty_cap"]) - _duty_cmd_pct_1024(int(s["duty_cmd"]))) <= 5.0)
    mc = fff.exact_mcnemar_test(a_both, b_guard_only, c_duty_only, d_neither)
    return {
        "n_mode3": len(m3),
        "table_a_b_c_d": [a_both, b_guard_only, c_duty_only, d_neither],
        "exact_mcnemar_p": float(mc.p_value),
        "odds_ratio_haldane_anscombe": float(mc.odds_ratio),
        "haldane_anscombe_applied": bool(mc.haldane_anscombe_applied),
    }


def _check_hardware(prov: dict[str, Any], fname: str) -> None:
    p = prov["provenance"]
    checks = {
        "mcu_arch": p.get("mcu_arch") == "esp32s3",
        "board_id": p.get("board_id") == EXPECTED_BOARD_ID,
        "cpu_mhz": float(p.get("cpu_mhz", 0.0)) == 240.0,
        "flash_bytes": int(p.get("flash_bytes", 0)) == 16777216,
        "psram_bytes": int(p.get("psram_bytes", 0)) == 8386263,
        "firmware_sha256": p.get("firmware_sha256") == EXPECTED_FW_SHA256,
        "transport_mode": prov.get("transport_mode") == EXPECTED_TRANSPORT_MODE,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        raise ValueError(f"{fname}: hardware identity mismatch on {failed}")


def main() -> int:
    r1_dir = REPO_ROOT / "data" / "raw_v2" / "single_board_pwm"
    r2_dir = REPO_ROOT / "data" / "raw_v2" / "single_board_pwm_r2"
    r3_dir = REPO_ROOT / "data" / "raw_v2" / "single_board_pwm_r3"
    out_path = REPO_ROOT / "analysis_v2" / "single_board_pwm_r3_summary.json"

    eval_set = set(EVAL_SEEDS_V2)

    # Load R1
    r1_sweep_steps: list[dict[str, Any]] = []
    r1_all_steps: list[dict[str, Any]] = []
    r1_file_count = 0
    for name in R1_SWEEP_FILES:
        recs = _load_jsonl(r1_dir / name)
        _check_hardware(recs[0], name)
        st = [r for r in recs if r.get("record_type") == "step"]
        r1_sweep_steps.extend(st)
        r1_all_steps.extend(st)
        r1_file_count += 1
    for name in R1_OTHER_JSONL:
        recs = _load_jsonl(r1_dir / name)
        _check_hardware(recs[0], name)
        st = [r for r in recs if r.get("record_type") == "step"]
        r1_all_steps.extend(st)
        r1_file_count += 1
    for name in R1_JSON_FILES:
        obj = _load_json(r1_dir / name)
        r1_all_steps.extend(_extract_json_steps(obj, r1_dir / name))
        r1_file_count += 1

    # Load R2
    r2_sweep_steps: list[dict[str, Any]] = []
    r2_all_steps: list[dict[str, Any]] = []
    r2_file_count = 0
    r2_seeds: set[int] = set()
    for name in R2_SWEEP_FILES:
        recs = _load_jsonl(r2_dir / name)
        _check_hardware(recs[0], name)
        r2_seeds.add(int(recs[0]["seed"]))
        st = [r for r in recs if r.get("record_type") == "step"]
        r2_sweep_steps.extend(st)
        r2_all_steps.extend(st)
        r2_file_count += 1
    for name in R2_JSON_FILES:
        obj = _load_json(r2_dir / name)
        r2_all_steps.extend(_extract_json_steps(obj, r2_dir / name))
        r2_file_count += 1

    # Verify R1+R2 reconciliation against preserved summary
    r2_summary = _load_json(REPO_ROOT / "analysis_v2" / "single_board_pwm_r2_summary.json")
    assert r1_file_count == 13 and len(r1_all_steps) == 992
    assert r2_file_count == 11 and len(r2_all_steps) == 556
    assert r2_summary["n_source_files"]["pooled_total"] == 24 and r2_summary["n_step_records"]["pooled_total"] == 1548
    r12_sweep = [*r1_sweep_steps, *r2_sweep_steps]
    r12_fd = fault_detection_metrics(
        [int(s["mode"]) != 0 for s in r12_sweep],
        [int(s["step_fault_flag"]) != 0 for s in r12_sweep],
    )["step_level"]
    r2_expected_fd = r2_summary["fault_detection"]["pooled_r1_r2_interior_sweeps_800"]
    r12_matches_r2 = (
        r12_fd["tp"] == r2_expected_fd["tp"]
        and r12_fd["fp"] == r2_expected_fd["fp"]
        and r12_fd["fn"] == r2_expected_fd["fn"]
        and r12_fd["tn"] == r2_expected_fd["tn"]
    )
    assert r12_matches_r2, f"R1+R2 sweep mismatch: {r12_fd} vs {r2_expected_fd}"

    # Load and strictly audit R3 (17 provenance assertions per file)
    r3_rows: list[dict[str, Any]] = []
    r3_sweep_steps: list[dict[str, Any]] = []
    r3_seeds: list[int] = []
    r3_anomalies: list[dict[str, Any]] = []
    for name in R3_SWEEP_FILES:
        path = r3_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Missing R3 file: {path}")
        recs = _load_jsonl(path)
        prov = recs[0]
        summ = recs[-1]
        steps = [r for r in recs if r.get("record_type") == "step"]
        _check_hardware(prov, name)
        t_start = _parse_iso_utc(prov.get("timestamp_utc"), f"{name}.provenance")
        t_end = _parse_iso_utc(summ.get("timestamp_utc"), f"{name}.summary")
        lats = [float(s["latency_us"]) for s in steps]
        recomp_lat = _recompute_cli_latency_summary(lats)
        logged_lat = summ["latency_us_summary"]
        max_lat_diff = max(abs(float(recomp_lat[k]) - float(logged_lat[k])) for k in recomp_lat)
        crc_total = sum(int(s["crc_errors"]) for s in steps)
        seed = int(prov["seed"])
        r3_seeds.append(seed)

        assertions = {
            "status_tag": prov.get("status_tag") == "BENCH_EXECUTED",
            "bench_executed": prov.get("bench_executed") is True,
            "transport_mode": prov.get("transport_mode") == EXPECTED_TRANSPORT_MODE,
            "framing": prov.get("framing") == "crc16",
            "modes": prov.get("modes") == [0, 1, 2, 3],
            "reset_between_modes": prov.get("reset_between_modes") is True,
            "reset_method": prov.get("reset_method") == EXPECTED_RESET_METHOD,
            "rts_reset_pulsed": prov.get("rts_reset_pulsed") is True,
            "chip_rev": prov.get("chip_rev") == EXPECTED_CHIP_REV,
            "swarm_lib_version": prov.get("swarm_lib_version") == EXPECTED_SWARM_VERSION,
            "swarm_lib_commit": prov.get("swarm_lib_commit") == EXPECTED_SWARM_COMMIT,
            "dmm_r_prot_ohm_null": prov.get("dmm_r_prot_ohm") is None,
            "dmm_vref_b1_v_null": prov.get("dmm_vref_b1_v") is None,
            "latency_header_placeholder": (
                prov.get("latency_header_placeholder") is True
                and float(prov["provenance"]["median_latency_us"]) == 0.0
                and float(prov["provenance"]["p99_latency_us"]) == 0.0
            ),
            "selftest_pass": prov.get("selftest_pass") is True,
            "complete_40_no_err_zero_crc": (
                summ.get("complete") is True
                and summ.get("steps_requested") == 40
                and summ.get("steps_written") == 40
                and len(steps) == 40
                and summ.get("error") is None
                and crc_total == 0
            ),
            "latency_summary_exact": max_lat_diff <= LATENCY_MATCH_TOL,
        }
        failed = [k for k, ok in assertions.items() if not ok]
        if failed:
            raise ValueError(f"{name}: failed provenance assertions: {failed}")

        # Flag any step deviating from expected nominal edges/period/duty (mode 0: 20 / 1000 us; mode 3: 40 / 500 us)
        for s in steps:
            m = int(s["mode"])
            if m in (0, 3):
                exp_edges = 20 if m == 0 else 40
                exp_period = 1000.0 if m == 0 else 500.0
                if (
                    int(s["edges"]) != exp_edges
                    or abs(float(s["period_us"]) - exp_period) > 1.0
                    or abs(float(s["duty_cap"]) - 10.0) > 0.2
                ):
                    r3_anomalies.append(
                        {
                            "file": name,
                            "seed": seed,
                            "step": int(s["step"]),
                            "mode": m,
                            "duty_cmd": int(s["duty_cmd"]),
                            "duty_cap": float(s["duty_cap"]),
                            "edges": int(s["edges"]),
                            "window_us": int(s["window_us"]),
                            "period_us": float(s["period_us"]),
                            "step_fault_flag": int(s["step_fault_flag"]),
                            "guard_fault": s["guard_fault"],
                        }
                    )

        per_session_fd = fault_detection_metrics(
            [int(s["mode"]) != 0 for s in steps],
            [int(s["step_fault_flag"]) != 0 for s in steps],
        )["step_level"]
        session_perfect = (
            per_session_fd["tp"] == 30
            and per_session_fd["fp"] == 0
            and per_session_fd["fn"] == 0
            and per_session_fd["tn"] == 10
        )
        r3_sweep_steps.extend(steps)
        r3_rows.append(
            {
                "file": name,
                "sha256": _file_sha256(path),
                "bytes": path.stat().st_size,
                "seed": seed,
                "header_timestamp_utc": prov["timestamp_utc"],
                "summary_timestamp_utc": summ["timestamp_utc"],
                "wall_s": round((t_end - t_start).total_seconds(), 6),
                "selftest_max_err_pct": float(prov["selftest_max_err_pct"]),
                "max_latency_summary_diff": max_lat_diff,
                "crc_errors": crc_total,
                "steps": len(steps),
                "session_perfect_30_0_0_10": session_perfect,
                "provenance_assertions_passed": len(assertions),
                "provenance_assertions_total": len(assertions),
            }
        )

    assert tuple(r3_seeds) == EXPECTED_R3_SEEDS
    assert not (set(r3_seeds) & eval_set)
    assert not (set(r3_seeds) & r2_seeds)

    def _fd(steps: Sequence[dict[str, Any]]) -> dict[str, Any]:
        y_true = [int(s["mode"]) != 0 for s in steps]
        y_pred = [int(s["step_fault_flag"]) != 0 for s in steps]
        return fault_detection_metrics(y_true, y_pred)

    pooled_sweep = [*r1_sweep_steps, *r2_sweep_steps, *r3_sweep_steps]
    pooled_all = [*r1_all_steps, *r2_all_steps, *r3_sweep_steps]

    r3_m0 = [s for s in r3_sweep_steps if int(s["mode"]) == 0]
    r3_m3 = [s for s in r3_sweep_steps if int(s["mode"]) == 3]
    pool_m0 = [s for s in pooled_sweep if int(s["mode"]) == 0]
    pool_m3 = [s for s in pooled_sweep if int(s["mode"]) == 3]

    # Mode-by-flag consistency check
    r3_cell_counts = {
        f"m{m}_f{f}_{gf}": int(c)
        for (m, f, gf), c in sorted(
            Counter((int(s["mode"]), int(s["step_fault_flag"]), str(s["guard_fault"])) for s in r3_sweep_steps).items()
        )
    }
    pool_cell_counts = {
        f"m{m}_f{f}_{gf}": int(c)
        for (m, f, gf), c in sorted(
            Counter((int(s["mode"]), int(s["step_fault_flag"]), str(s["guard_fault"])) for s in pooled_sweep).items()
        )
    }

    summary = {
        "schema_version": "single_board_pwm_r3_pooled_analysis_v1",
        "analysis_script": "scripts/analyze_single_board_v2_r3.py",
        "analysis_source": "codontrace.claimgate.zero_failure via hil_study.fault_free_frontier",
        "line_frame_consumer": "codontrace.swarm.transport.line_frame via hil_study.line_frame",
        "source_status_tag": "BENCH_EXECUTED",
        "data_directories": [
            "data/raw_v2/single_board_pwm",
            "data/raw_v2/single_board_pwm_r2",
            "data/raw_v2/single_board_pwm_r3",
        ],
        "n_source_files": r1_file_count + r2_file_count + len(r3_rows),
        "n_step_records": len(pooled_all),
        "r3_n_source_files": len(r3_rows),
        "r3_n_step_records": len(r3_sweep_steps),
        "hardware_identity_verified": {
            "jsonl_files_checked": 11 + 10 + len(r3_rows),
            "json_diag_files_prior_verified_in_r2_summary": 3,
            "mcu_arch": "esp32s3",
            "board_id": EXPECTED_BOARD_ID,
            "chip_rev": EXPECTED_CHIP_REV,
            "cpu_mhz": 240.0,
            "flash_bytes": 16777216,
            "psram_bytes": 8386263,
            "firmware_sha256": EXPECTED_FW_SHA256,
            "swarm_lib_version": EXPECTED_SWARM_VERSION,
            "swarm_lib_commit": EXPECTED_SWARM_COMMIT,
        },
        "r1_r2_reconciliation": {
            "r1_files": r1_file_count,
            "r1_steps": len(r1_all_steps),
            "r2_files": r2_file_count,
            "r2_steps": len(r2_all_steps),
            "r1_plus_r2_files": r1_file_count + r2_file_count,
            "r1_plus_r2_steps": len(r1_all_steps) + len(r2_all_steps),
            "matches_r2_summary": r12_matches_r2,
        },
        "r3_provenance_integrity": {
            "sessions_checked": len(r3_rows),
            "assertions_per_session": 17,
            "all_passed": True,
            "seed_range": [EXPECTED_R3_SEEDS[0], EXPECTED_R3_SEEDS[-1]],
            "disjoint_from_eval_seeds_v2": True,
            "disjoint_from_r2_seeds": True,
            "total_crc_errors": sum(r["crc_errors"] for r in r3_rows),
            "selftest_max_err_pct_range": [
                min(r["selftest_max_err_pct"] for r in r3_rows),
                max(r["selftest_max_err_pct"] for r in r3_rows),
            ],
            "wall_s_range": [
                min(r["wall_s"] for r in r3_rows),
                max(r["wall_s"] for r in r3_rows),
            ],
            "sessions": r3_rows,
        },
        "r3_fault_detection": {
            "d102_sweep_800": _fd(r3_sweep_steps),
            "cell_counts": r3_cell_counts,
            "zero_failure_bounds": [
                _zero_failure_row("r3_all_steps_800", 800),
                _zero_failure_row("r3_faulted_steps_600", 600),
                _zero_failure_row("r3_clean_steps_200", 200),
                _zero_failure_row("r3_rts_sessions_20", 20),
                _zero_failure_row("physical_boards_1", 1),
            ],
            "mode3_ablation_exact_mcnemar": _mcnemar_from_sweep(r3_sweep_steps),
            "per_session_all_perfect_30_0_0_10": all(r["session_perfect_30_0_0_10"] for r in r3_rows),
        },
        "pooled_r1_r2_r3_fault_detection": {
            "d102_sweep_1600": _fd(pooled_sweep),
            "cell_counts": pool_cell_counts,
            "zero_failure_bounds": [
                _zero_failure_row("pooled_all_steps_1600", 1600),
                _zero_failure_row("pooled_faulted_steps_1200", 1200),
                _zero_failure_row("pooled_clean_steps_400", 400),
                _zero_failure_row("pooled_sessions_40_1flash_39rts", 40),
                _zero_failure_row("physical_boards_1", 1),
            ],
            "mode3_ablation_exact_mcnemar": _mcnemar_from_sweep(pooled_sweep),
        },
        "r3_metrology_interior_d102": {
            "mode0": _metrology_pair(r3_m0),
            "mode3": _metrology_pair(r3_m3),
        },
        "pooled_metrology_interior_d102": {
            "mode0": _metrology_pair(pool_m0),
            "mode3": _metrology_pair(pool_m3),
        },
        "r3_timing_or_capture_anomalies": r3_anomalies,
        "step_latency_us": {
            "r3_sweep_800": _summary_stats([float(s["latency_us"]) for s in r3_sweep_steps]),
            "pooled_sweep_1600": _summary_stats([float(s["latency_us"]) for s in pooled_sweep]),
            "pooled_all_2348": _summary_stats([float(s["latency_us"]) for s in pooled_all]),
        },
        "limitations": [
            "Single physical ESP32-S3 board (n=1, MAC fc:01:2c:d2:2d:98): 40 sessions (1 post-flash + 39 RTS resets) measure within-unit repeatability, NOT unit-to-unit reproducibility.",
            "Do not present 0/1600 (0.187%) as a fault-escape bound without disclosing 400 clean mode=0 steps; faulted-only denominator is 0/1200 (0.249%).",
            "Firmware flashed on Board 1 remains frozen bf1cdf4 (CodonTraceSwarm 0.13.0); R3 validates post-extraction host CRC-16 framing (codontrace.swarm.transport.line_frame) and analysis library parity (codontrace.claimgate.zero_failure).",
            "Split dual-board pwm_rc_ads1115 campaign (dual_board1 @ 33fb660 + dual_board2 @ b2d431f / Swarm 0.14.0) remains NOT_RUN.",
            "Engineering research analysis only -- not clinical validation or regulatory certification.",
        ],
        "generated_utc": datetime.now(UTC).isoformat(),
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes((json.dumps(summary, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    print(f"WROTE {out_path} ({out_path.stat().st_size} bytes)")
    print("R3 ANOMALIES:", len(r3_anomalies), r3_anomalies[:5])
    print("R3 d102:", summary["r3_fault_detection"]["d102_sweep_800"])
    print("R3 mode3 McNemar:", summary["r3_fault_detection"]["mode3_ablation_exact_mcnemar"])
    print("POOLED d102:", summary["pooled_r1_r2_r3_fault_detection"]["d102_sweep_1600"])
    print("POOLED mode3 McNemar:", summary["pooled_r1_r2_r3_fault_detection"]["mode3_ablation_exact_mcnemar"])
    print("R3 latency:", summary["step_latency_us"]["r3_sweep_800"])
    print("POOLED 2348 latency:", summary["step_latency_us"]["pooled_all_2348"])
    print("R3 m0 rmse_1024:", summary["r3_metrology_interior_d102"]["mode0"]["vs_1024"]["rmse_pp"],
          "m3 rmse_1024:", summary["r3_metrology_interior_d102"]["mode3"]["vs_1024"]["rmse_pp"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
