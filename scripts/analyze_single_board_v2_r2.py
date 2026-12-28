"""Reproducible statistical analysis for Round 2 and pooled Round 1+2 ESP32-S3 HIL v2 data.

Ingests all 11 real-silicon Round 2 artifacts in ``data/raw_v2/single_board_pwm_r2/``
and recomputes pooled totals directly from all 13 Round 1 raw files in
``data/raw_v2/single_board_pwm/`` (24 raw files, 1,548 ``STEP`` records total),
cross-checking Round 1 reconciliation against ``analysis_v2/single_board_pwm_summary.json``.
No raw data, Round 1 analysis artifacts, firmware, or locked study files are modified.

Engineering research analysis only -- NOT clinical validation, FDA/CE clearance,
IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

References:
- Clopper, C. J., & Pearson, E. S. (1934). Biometrika 26(4):404-413.
  DOI: 10.1093/biomet/26.4.404.
- Wilson, E. B. (1927). J. Am. Stat. Assoc. 22(158):209-212.
- Hanley, J. A., & Lippman-Hand, A. (1983). JAMA 249(13):1743-1745.
- Wilks, S. S. (1941). Ann. Math. Stat. 12(1):91-96.
- Howard, S. R., Ramdas, A., McAuliffe, J. D., & Sekhon, J. S. (2021).
  Ann. Stat. 49(2):1055-1080. DOI: 10.1214/20-AOS1991.
- McNemar, Q. (1947). Psychometrika 12(2):153-157. DOI: 10.1007/BF02295996.
- Haldane, J. B. S. (1956). Ann. Hum. Genet. 20(4):309-311;
  Anscombe, F. J. (1956). Biometrika 43(3-4):461-464.
- Bland, J. M., & Altman, D. G. (1986). The Lancet 1(8476):307-310.
  DOI: 10.1016/S0140-6736(86)90837-8.
- Lin, L. I.-K. (1989). Biometrics 45(1):255-268. DOI: 10.2307/2532051.
- Raymaekers, J., & Dufey, F. (2022). Equivariant Passing-Bablok regression in
  quasilinear time. arXiv:2202.08060.
- Johnson, R. A., & Bagshaw, M. (1974). Technometrics 16(1):103-112.
  DOI: 10.1080/00401706.1974.10489155.
- NIST/SEMATECH e-Handbook of Statistical Methods, Sections 6.3.2.3 and 6.4.4.
- JCGM 100:2008 (GUM). DOI: 10.59161/JCGM100-2008E.
- ISO/IEC 17025:2017 (General requirements for testing and calibration laboratories).
- Szasz, L., Simon, B., Denes-Fazakas, L., Siket, M., Kovacs, L., & Eigner, G. (2025).
  IEEE SMC, pp. 4723-4728. DOI: 10.1109/SMC58881.2025.11342442.
- Parvinian, B., Pathmanathan, P., Daluwatte, C., Yaghouby, F., Gray, R. A.,
  Weininger, S., Morrison, T. M., & Scully, C. G. (2019). Front. Physiol. 10:220.
  DOI: 10.3389/fphys.2019.00220.
- Tan, J., Zheng, H., Meng, D., Yuan, B., Wang, X., & Liang, B. (2023).
  Automatica 155:111141. DOI: 10.1016/j.automatica.2023.111141.
"""

from __future__ import annotations

import argparse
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

from hil_study.dual_board_v2 import (
    bland_altman_stats,
    fault_detection_metrics,
    lins_ccc,
)
from hil_study.fault_free_frontier import (
    anytime_valid_zero_failure_upper,
    exact_mcnemar_test,
    exact_zero_numerator_upper,
    rule_of_three_upper,
    wilks_zero_violation_content,
)
from hil_study.protocol_v2 import EVAL_SEEDS_V2

PWM_MAX_DUTY = 1023
PWM_MODULUS_HW = 1024
DUTY_TOL_PP = 5.0
ALPHA = 0.05
LATENCY_MATCH_TOL = 1e-12
EXPECTED_FW_SCHEMA = "hil_fw_v2"
EXPECTED_TRANSPORT_MODE = "single_board_pwm"
EXPECTED_SWARM_VERSION = "0.13.0"
EXPECTED_SWARM_COMMIT = "b1cd7dd"
EXPECTED_CHIP_REV = 0
EXPECTED_RESET_METHOD = "rts_hardware_reset"

R1_SWEEP_FILES: tuple[str, ...] = (
    "s1_rep01_40steps.jsonl",
    *(f"s1_rep{idx:02d}_rts_40steps.jsonl" for idx in range(2, 11)),
)
R1_CLEAN_BASELINE_FILE = "s1_clean_baseline_40steps.jsonl"
R1_JSONL_FILES: tuple[str, ...] = (
    "s1_rep01_40steps.jsonl",
    R1_CLEAN_BASELINE_FILE,
    *(f"s1_rep{idx:02d}_rts_40steps.jsonl" for idx in range(2, 11)),
)
R1_ORIG_DIAG_FILE = "s1_diagnostics_latch_sweep_probe_crc.json"
R1_EXP_DIAG_FILE = "s1_expanded_stationary_cliff_repeats.json"
R1_ALL_FILES: tuple[str, ...] = (*R1_JSONL_FILES, R1_ORIG_DIAG_FILE, R1_EXP_DIAG_FILE)
STATIONARY_KEYS: tuple[str, ...] = ("low_10pct", "mid_50pct", "high_90pct")

R2_SWEEP_FILES: tuple[str, ...] = tuple(
    f"s1_r2_rep{idx:02d}_rts_40steps.jsonl" for idx in range(1, 11)
)
R2_DIAG_FILE = "s1_r2_metastability_and_multiduty.json"
R2_ALL_FILES: tuple[str, ...] = (*R2_SWEEP_FILES, R2_DIAG_FILE)

EXPECTED_R2_SEEDS: tuple[int, ...] = tuple(range(8501, 8511))
EXPECTED_R2_META_SEEDS: tuple[int, ...] = tuple(range(8601, 8621))
EXPECTED_R2_MULTIDUTY_SEEDS: tuple[int, ...] = (8701, 8702, 8703)
EXPECTED_R2_META_LABELS: tuple[tuple[str, int, int], ...] = (
    ("m3_d7_3p418us", 3, 7),
    ("m3_d8_3p906us", 3, 8),
    ("m3_d1016_3p906us", 3, 1016),
    ("m3_d1017_3p418us", 3, 1017),
    ("m3_d1018_2p930us", 3, 1018),
    ("m0_d1013_10p742us", 0, 1013),
)
EXPECTED_MULTIDUTY_VALUES: tuple[int, ...] = (256, 512, 768)

FAULT_BIT_NAMES: tuple[tuple[int, str], ...] = (
    (0x01, "FAULT_NO_EDGES"),
    (0x02, "FAULT_DUTY_MISMATCH"),
    (0x04, "FAULT_FREQ_DRIFT"),
    (0x08, "FAULT_CHANNEL_DISAGREE"),
    (0x10, "FAULT_RAIL_MISMATCH"),
    (0x20, "FAULT_ANALOG_NOT_READY"),
    (0x40, "FAULT_ANALOG_OVERRANGE"),
)

_NORMAL_DIST = statistics.NormalDist()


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
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_iso_utc(raw: Any, context: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{context}: missing or non-string timestamp_utc: {raw!r}")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError(f"{context}: timestamp_utc lacks timezone offset: {raw!r}")
    return dt.astimezone(UTC)


def _iso_mtime_utc(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()


def _decode_fault_bits(flag: int) -> list[str]:
    return [name for bit, name in FAULT_BIT_NAMES if (flag & bit) != 0]


def _duty_cmd_pct_1023(duty_cmd: int) -> float:
    return (float(duty_cmd) / float(PWM_MAX_DUTY)) * 100.0


def _duty_cmd_pct_1024(duty_cmd: int) -> float:
    if duty_cmd == PWM_MAX_DUTY:
        return 100.0
    return (float(duty_cmd) / float(PWM_MODULUS_HW)) * 100.0


def _narrow_pulse_width_us(duty_cmd: int, mode: int, modulus: int) -> float:
    if duty_cmd in (0, PWM_MAX_DUTY):
        return 0.0
    period_us = 500.0 if mode == 3 else 1000.0
    ticks = min(duty_cmd, modulus - duty_cmd)
    return (float(ticks) / float(modulus)) * period_us


def _linear_percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolation percentile matching ``single_board_v2._linear_percentile``."""
    if not values:
        raise ValueError("values must be non-empty")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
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
    if not values:
        raise ValueError("values must be non-empty")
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


def _log_binom_pmf(k: int, n: int, p: float) -> float:
    if p <= 0.0:
        return 0.0 if k == 0 else -math.inf
    if p >= 1.0:
        return 0.0 if k == n else -math.inf
    return (
        math.lgamma(n + 1)
        - math.lgamma(k + 1)
        - math.lgamma(n - k + 1)
        + k * math.log(p)
        + (n - k) * math.log1p(-p)
    )


def _binom_cdf_lower(k: int, n: int, p: float) -> float:
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    terms = [_log_binom_pmf(i, n, p) for i in range(k + 1)]
    log_max = max(terms)
    if not math.isfinite(log_max):
        return 0.0
    return min(1.0, math.exp(log_max + math.log(math.fsum(math.exp(t - log_max) for t in terms))))


def _binom_cdf_upper(k: int, n: int, p: float) -> float:
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    terms = [_log_binom_pmf(i, n, p) for i in range(k, n + 1)]
    log_max = max(terms)
    if not math.isfinite(log_max):
        return 0.0
    return min(1.0, math.exp(log_max + math.log(math.fsum(math.exp(t - log_max) for t in terms))))


def clopper_pearson_two_sided_ci(x: int, n: int, alpha: float = ALPHA) -> dict[str, float]:
    """Exact two-sided (1 - alpha) Clopper-Pearson binomial CI in log space."""
    if n <= 0 or not (0 <= x <= n):
        raise ValueError(f"Invalid binomial count x={x}, n={n}")
    if not (0.0 < alpha < 1.0):
        raise ValueError(f"alpha must lie in (0, 1), got {alpha}")
    half_alpha = alpha / 2.0
    if x == 0:
        lower = 0.0
    elif x == n:
        lower = math.exp(math.log(half_alpha) / float(n))
    else:
        lo, hi = 0.0, 1.0
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            if _binom_cdf_upper(x, n, mid) < half_alpha:
                lo = mid
            else:
                hi = mid
        lower = 0.5 * (lo + hi)

    if x == n:
        upper = 1.0
    elif x == 0:
        upper = -math.expm1(math.log(half_alpha) / float(n))
    else:
        lo, hi = 0.0, 1.0
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            if _binom_cdf_lower(x, n, mid) > half_alpha:
                lo = mid
            else:
                hi = mid
        upper = 0.5 * (lo + hi)

    return {
        "x": x,
        "n": n,
        "estimate": float(x) / float(n),
        "lower": lower,
        "upper": upper,
        "confidence": 1.0 - alpha,
    }


def wilson_score_ci(x: int, n: int, alpha: float = ALPHA) -> dict[str, float]:
    """Two-sided (1 - alpha) Wilson score binomial CI (1927)."""
    if n <= 0 or not (0 <= x <= n):
        raise ValueError(f"Invalid binomial count x={x}, n={n}")
    z = _NORMAL_DIST.inv_cdf(1.0 - alpha / 2.0)
    z2 = z * z
    n_f = float(n)
    p_hat = float(x) / n_f
    denom = 1.0 + z2 / n_f
    center = (p_hat + z2 / (2.0 * n_f)) / denom
    half = (z / denom) * math.sqrt((p_hat * (1.0 - p_hat)) / n_f + z2 / (4.0 * n_f * n_f))
    return {
        "x": x,
        "n": n,
        "estimate": p_hat,
        "lower": max(0.0, center - half),
        "upper": min(1.0, center + half),
        "z_critical": z,
        "confidence": 1.0 - alpha,
    }


def _safe_lins_ccc(measured: Sequence[float], reference: Sequence[float]) -> dict[str, Any]:
    ref_sd = _sample_sd(reference)
    meas_sd = _sample_sd(measured)
    if ref_sd == 0.0:
        return {
            "value": None,
            "degenerate_constant_reference": True,
            "reference_sd_ddof1": 0.0,
            "measured_sd_ddof1": meas_sd,
        }
    return {
        "value": lins_ccc(measured, reference),
        "degenerate_constant_reference": False,
        "reference_sd_ddof1": ref_sd,
        "measured_sd_ddof1": meas_sd,
    }


def _binary_detection_summary(
    records: Sequence[dict[str, Any]],
    *,
    label: str,
    step_traces: Sequence[Sequence[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    tp = fp = fn = tn = 0
    for rec in records:
        truth = int(rec["mode"]) != 0
        pred = int(rec["step_fault_flag"]) != 0
        if truth and pred:
            tp += 1
        elif not truth and pred:
            fp += 1
        elif truth and not pred:
            fn += 1
        else:
            tn += 1
    n_fault = tp + fn
    n_clean = tn + fp
    precision = float(tp) / float(tp + fp) if (tp + fp) > 0 else None
    recall = float(tp) / float(n_fault) if n_fault > 0 else None
    specificity = float(tn) / float(n_clean) if n_clean > 0 else None
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision is not None and recall is not None and (precision + recall) > 0.0)
        else 0.0
    )
    far_per_1000 = (float(fp) / float(n_clean)) * 1000.0 if n_clean > 0 else None

    out: dict[str, Any] = {
        "label": label,
        "n_total": len(records),
        "n_clean": n_clean,
        "n_fault": n_fault,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall_sensitivity": recall,
        "specificity": specificity,
        "f1": f1,
        "far_per_1000_clean_steps": far_per_1000,
    }
    if n_fault > 0:
        out["sensitivity_clopper_pearson_95_ci"] = clopper_pearson_two_sided_ci(tp, n_fault, ALPHA)
        out["sensitivity_wilson_95_ci"] = wilson_score_ci(tp, n_fault, ALPHA)
        if fn == 0:
            out["missed_fault_one_sided_95_cp_upper"] = exact_zero_numerator_upper(n_fault, ALPHA)
            out["missed_fault_rule_of_three_upper"] = rule_of_three_upper(n_fault)
    if n_clean > 0:
        out["specificity_clopper_pearson_95_ci"] = clopper_pearson_two_sided_ci(tn, n_clean, ALPHA)
        out["specificity_wilson_95_ci"] = wilson_score_ci(tn, n_clean, ALPHA)
        if fp == 0:
            out["false_alarm_one_sided_95_cp_upper"] = exact_zero_numerator_upper(n_clean, ALPHA)
            out["false_alarm_rule_of_three_upper"] = rule_of_three_upper(n_clean)

    if step_traces is not None:
        yt_flat = [int(r["mode"]) != 0 for trace in step_traces for r in trace]
        yp_flat = [int(r["step_fault_flag"]) != 0 for trace in step_traces for r in trace]
        out["trace_metrics_via_dual_board_v2"] = fault_detection_metrics(
            yt_flat, yp_flat, step_minutes=5.0
        )
    return out


def _channel_ablation(
    records: Sequence[dict[str, Any]], *, label: str, use_1024: bool = False
) -> dict[str, Any]:
    a = b = c = d = 0
    for rec in records:
        full_det = int(rec["step_fault_flag"]) != 0
        duty_cmd = int(rec["duty_cmd"])
        cmd_pct = _duty_cmd_pct_1024(duty_cmd) if use_1024 else _duty_cmd_pct_1023(duty_cmd)
        duty_only_det = abs(float(rec["duty_cap"]) - cmd_pct) > DUTY_TOL_PP
        if full_det and duty_only_det:
            a += 1
        elif full_det and not duty_only_det:
            b += 1
        elif not full_det and duty_only_det:
            c += 1
        else:
            d += 1
    res = exact_mcnemar_test(a, b, c, d)
    return {
        "label": label,
        "duty_reference": "/1024" if use_1024 else "/1023",
        "duty_tol_pp": DUTY_TOL_PP,
        "n": len(records),
        "contingency_orientation": {
            "a": "full_detect_and_duty_only_detect",
            "b": "full_detect_and_duty_only_miss",
            "c": "full_miss_and_duty_only_detect",
            "d": "both_miss",
        },
        "a": res.a,
        "b": res.b,
        "c": res.c,
        "d": res.d,
        "full_guard_detected": res.a + res.b,
        "duty_only_detected": res.a + res.c,
        "exact_two_sided_p_value": res.p_value,
        "odds_ratio_b_over_c": res.odds_ratio,
        "haldane_anscombe_applied": res.haldane_anscombe_applied,
        "flag_distribution": {
            str(k): v for k, v in sorted(Counter(int(r["step_fault_flag"]) for r in records).items())
        },
    }


def _zero_failure_bounds_table(
    counts: Sequence[tuple[str, int, str, bool]],
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, n, scope_note, single_unit_warning in counts:
        cp_upper = exact_zero_numerator_upper(n, ALPHA)
        av_upper = anytime_valid_zero_failure_upper(n, ALPHA, prior_a=1.0, prior_b=1.0)
        wilks_content = wilks_zero_violation_content(n, confidence=1.0 - ALPHA)
        rot = rule_of_three_upper(n)
        out[name] = {
            "failures": 0,
            "n": n,
            "alpha": ALPHA,
            "scope_note": scope_note,
            "pseudoreplication_single_board_warning": single_unit_warning,
            "clopper_pearson_one_sided_95_upper": cp_upper,
            "anytime_valid_beta11_95_upper": av_upper,
            "wilks_95_population_content_lower": wilks_content,
            "rule_of_three_approx": rot,
            "identity_check_wilks_plus_cp": wilks_content + cp_upper,
        }
    return out


def _residual_stats(
    residuals: Sequence[float], ref_pcts: Sequence[float], cap_pcts: Sequence[float]
) -> dict[str, Any]:
    n = len(residuals)
    mean_bias = math.fsum(residuals) / float(n)
    sd_sa = _sample_sd(residuals)
    rmse = math.sqrt(math.fsum(r * r for r in residuals) / float(n))
    mae = math.fsum(abs(r) for r in residuals) / float(n)
    return {
        "n": n,
        "mean_bias_pp": mean_bias,
        "sd_sA_pp_ddof1": sd_sa,
        "sem_pp": sd_sa / math.sqrt(float(n)),
        "min_residual_pp": min(residuals),
        "max_residual_pp": max(residuals),
        "max_abs_residual_pp": max(abs(r) for r in residuals),
        "mae_pp": mae,
        "rmse_pp": rmse,
        "bland_altman": bland_altman_stats(cap_pcts, ref_pcts),
        "lins_ccc": _safe_lins_ccc(cap_pcts, ref_pcts),
    }


def _metrology_pair(records: Sequence[dict[str, Any]], *, label: str) -> dict[str, Any]:
    duty_cmds = [int(r["duty_cmd"]) for r in records]
    cmd_1023 = [_duty_cmd_pct_1023(d) for d in duty_cmds]
    cmd_1024 = [_duty_cmd_pct_1024(d) for d in duty_cmds]
    cap_pcts = [float(r["duty_cap"]) for r in records]
    res_1023 = [cap - cmd for cap, cmd in zip(cap_pcts, cmd_1023, strict=True)]
    res_1024 = [cap - cmd for cap, cmd in zip(cap_pcts, cmd_1024, strict=True)]
    return {
        "label": label,
        "n": len(records),
        "unique_duty_cmds": sorted(set(duty_cmds)),
        "duty_cap_min_pct": min(cap_pcts),
        "duty_cap_max_pct": max(cap_pcts),
        "duty_cap_mean_pct": math.fsum(cap_pcts) / float(len(cap_pcts)),
        "duty_cap_sd_ddof1_pct": _sample_sd(cap_pcts),
        "vs_1023": _residual_stats(res_1023, cmd_1023, cap_pcts),
        "vs_1024": _residual_stats(res_1024, cmd_1024, cap_pcts),
    }


def _mode_summary_rows(records: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for mode in (0, 1, 2, 3):
        subset = [r for r in records if int(r["mode"]) == mode]
        if not subset:
            continue
        caps = [float(r["duty_cap"]) for r in subset]
        cmds = [int(r["duty_cmd"]) for r in subset]
        res_1023 = [c - _duty_cmd_pct_1023(d) for c, d in zip(caps, cmds, strict=True)]
        res_1024 = [c - _duty_cmd_pct_1024(d) for c, d in zip(caps, cmds, strict=True)]
        edges = Counter(int(r["edges"]) for r in subset)
        flags = Counter(int(r["step_fault_flag"]) for r in subset)
        g_faults = Counter(str(r["guard_fault"]) for r in subset)
        g_modes = Counter(str(r["guard_mode"]) for r in subset)
        periods = [float(r["period_us"]) for r in subset]
        windows = [int(r["window_us"]) for r in subset]
        lats = [float(r["latency_us"]) for r in subset]
        latched = sum(1 for r in subset if bool(r["session_fault_latched"]))
        detected = sum(1 for r in subset if int(r["step_fault_flag"]) != 0)
        out[f"mode_{mode}"] = {
            "mode": mode,
            "n": len(subset),
            "duty_cmd_unique": sorted(set(cmds)),
            "duty_cap_min_pct": min(caps),
            "duty_cap_max_pct": max(caps),
            "duty_cap_mean_pct": math.fsum(caps) / float(len(caps)),
            "duty_cap_sd_ddof1_pct": _sample_sd(caps),
            "err_1023_min_pp": min(res_1023),
            "err_1023_max_pp": max(res_1023),
            "err_1024_min_pp": min(res_1024),
            "err_1024_max_pp": max(res_1024),
            "edges_distribution": {str(k): v for k, v in sorted(edges.items())},
            "period_us_min": min(periods),
            "period_us_max": max(periods),
            "window_us_min": min(windows),
            "window_us_max": max(windows),
            "step_fault_flag_distribution": {str(k): v for k, v in sorted(flags.items())},
            "decoded_fault_bits_by_flag": {
                str(k): _decode_fault_bits(k) for k in sorted(flags)
            },
            "guard_fault_distribution": dict(sorted(g_faults.items())),
            "guard_mode_distribution": dict(sorted(g_modes.items())),
            "detected_count": detected,
            "latched_count": latched,
            "latency_us": _summary_stats(lats),
        }
    return out


def _distribution_summary(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    edges = Counter(int(r["edges"]) for r in records)
    periods = Counter(round(float(r["period_us"]), 4) for r in records)
    duties = Counter(round(float(r["duty_cap"]), 4) for r in records)
    flags = Counter(int(r["step_fault_flag"]) for r in records)
    g_faults = Counter(str(r["guard_fault"]) for r in records)
    g_modes = Counter(str(r["guard_mode"]) for r in records)
    latched = Counter(str(bool(r["session_fault_latched"])).lower() for r in records)
    detected = sum(1 for r in records if int(r["step_fault_flag"]) != 0)
    n = len(records)
    return {
        "n": n,
        "detected_count": detected,
        "detection_rate": float(detected) / float(n),
        "detection_clopper_pearson_95_ci": clopper_pearson_two_sided_ci(detected, n, ALPHA),
        "detection_wilson_95_ci": wilson_score_ci(detected, n, ALPHA),
        "edges_distribution": {str(k): v for k, v in sorted(edges.items())},
        "period_us_distribution": {str(k): v for k, v in sorted(periods.items())},
        "period_us_min": min(float(r["period_us"]) for r in records),
        "period_us_max": max(float(r["period_us"]) for r in records),
        "duty_cap_pct_distribution": {str(k): v for k, v in sorted(duties.items())},
        "duty_cap_pct_min": min(float(r["duty_cap"]) for r in records),
        "duty_cap_pct_max": max(float(r["duty_cap"]) for r in records),
        "step_fault_flag_distribution": {str(k): v for k, v in sorted(flags.items())},
        "decoded_fault_bits_by_flag": {str(k): _decode_fault_bits(k) for k in sorted(flags)},
        "guard_fault_distribution": dict(sorted(g_faults.items())),
        "guard_mode_distribution": dict(sorted(g_modes.items())),
        "session_fault_latched_distribution": dict(sorted(latched.items())),
        "latency_us": _summary_stats([float(r["latency_us"]) for r in records]),
    }


def _verify_dir_exact_files(data_dir: Path, expected: Sequence[str], label: str) -> None:
    present = sorted(p.name for p in data_dir.iterdir() if p.is_file())
    exp_sorted = sorted(expected)
    if present != exp_sorted:
        missing = sorted(set(exp_sorted) - set(present))
        extra = sorted(set(present) - set(exp_sorted))
        raise RuntimeError(f"{label} file mismatch: missing={missing}, extra={extra}")


def _extract_selftest_max_err(selftest_obj: dict[str, Any]) -> float:
    return max(abs(float(pt["err_pct"])) for pt in selftest_obj["points"])


def _load_and_verify_r1(r1_dir: Path) -> dict[str, Any]:
    _verify_dir_exact_files(r1_dir, R1_ALL_FILES, "Round 1")
    file_records: list[dict[str, Any]] = []
    sweep_traces: dict[str, list[dict[str, Any]]] = {}
    clean_40_steps: list[dict[str, Any]] = []
    all_seeds: set[int] = set()
    hw_sigs: set[tuple[Any, ...]] = set()

    for fname in R1_JSONL_FILES:
        path = r1_dir / fname
        objs = _load_jsonl(path)
        header = objs[0]
        trailer = objs[-1]
        steps = [r for r in objs if r.get("record_type") == "step"]
        if header.get("record_type") != "provenance" or trailer.get("record_type") != "summary":
            raise RuntimeError(f"{fname}: invalid JSONL record framing")
        if header.get("status_tag") != "BENCH_EXECUTED" or not header.get("bench_executed"):
            raise RuntimeError(f"{fname}: unexpected status_tag/bench_executed")
        if header.get("transport_mode") != EXPECTED_TRANSPORT_MODE:
            raise RuntimeError(f"{fname}: unexpected transport_mode")
        if len(steps) != 40 or not trailer.get("complete"):
            raise RuntimeError(f"{fname}: expected 40 complete steps, got {len(steps)}")
        prov = header["provenance"]
        hw_sigs.add(
            (
                prov["mcu_arch"],
                prov["board_id"],
                int(prov["flash_bytes"]),
                int(prov["psram_bytes"]),
                prov["firmware_sha256"],
                float(prov["cpu_mhz"]),
            )
        )
        step_seeds = sorted({int(s["seed"]) for s in steps})
        if len(step_seeds) != 1:
            raise RuntimeError(f"{fname}: expected single seed across steps, got {step_seeds}")
        seed = step_seeds[0]
        all_seeds.add(seed)
        if fname == R1_CLEAN_BASELINE_FILE:
            clean_40_steps = steps
        else:
            sweep_traces[fname] = steps
        file_records.append(
            {
                "round": "R1",
                "file": fname,
                "bytes": path.stat().st_size,
                "sha256": _file_sha256(path),
                "mtime_utc": _iso_mtime_utc(path),
                "embedded_timestamp_utc": header.get("timestamp_utc"),
                "seed": seed,
                "n_steps": len(steps),
                "selftest_pass": bool(header["selftest_pass"]),
                "selftest_max_err_pct": float(header["selftest_max_err_pct"]),
                "reset_method": header.get("reset_method"),
            }
        )

    orig_path = r1_dir / R1_ORIG_DIAG_FILE
    orig = _load_json(orig_path)
    if orig.get("status_tag") != "BENCH_EXECUTED" or not orig.get("bench_executed"):
        raise RuntimeError(f"{R1_ORIG_DIAG_FILE}: unexpected status_tag")
    h_orig = orig["hello"]
    hw_sigs.add(
        (
            h_orig["mcu_arch"],
            h_orig["mac"],
            int(h_orig["flash_bytes"]),
            int(h_orig["psram_bytes"]),
            h_orig["firmware_sha256"],
            float(h_orig["cpu_mhz"]),
        )
    )
    orig_steps: list[dict[str, Any]] = []
    orig_steps.extend(orig["latch_steps"])
    orig_steps.append(orig["post_reset_step"])
    orig_steps.extend(orig["duty_sweep_steps"])
    orig_steps.extend(orig["observability_probe"])
    orig_steps.append(orig["pre_wdt_zero_step"])
    orig_seeds = sorted({int(s["seed"]) for s in orig_steps})
    all_seeds.update(orig_seeds)
    file_records.append(
        {
            "round": "R1",
            "file": R1_ORIG_DIAG_FILE,
            "bytes": orig_path.stat().st_size,
            "sha256": _file_sha256(orig_path),
            "mtime_utc": _iso_mtime_utc(orig_path),
            "embedded_timestamp_utc": orig.get("timestamp_utc"),
            "seeds": orig_seeds,
            "n_steps": len(orig_steps),
            "selftest_pass": bool(orig["selftest"]["pass"]),
            "selftest_max_err_pct": _extract_selftest_max_err(orig["selftest"]),
            "reset_method": orig.get("reset_method"),
        }
    )

    exp_path = r1_dir / R1_EXP_DIAG_FILE
    exp = _load_json(exp_path)
    if exp.get("status_tag") != "BENCH_EXECUTED" or not exp.get("bench_executed"):
        raise RuntimeError(f"{R1_EXP_DIAG_FILE}: unexpected status_tag")
    h_exp = exp["hello"]
    hw_sigs.add(
        (
            h_exp["mcu_arch"],
            h_exp["mac"],
            int(h_exp["flash_bytes"]),
            int(h_exp["psram_bytes"]),
            h_exp["firmware_sha256"],
            float(h_exp["cpu_mhz"]),
        )
    )
    stat_steps = [
        step for key in STATIONARY_KEYS for step in exp["stationary_baselines"][key]["steps"]
    ]
    cliff_steps = list(exp["aliasing_cliff_results"])
    probe_rep_steps = list(exp["probe_repeats"])
    latch_rep_steps: list[dict[str, Any]] = []
    post_reset_rep_steps: list[dict[str, Any]] = []
    for entry in exp["crc_and_latch_repeats"]:
        latch_rep_steps.extend(entry["latch_steps"])
        post_reset_rep_steps.append(entry["post_reset_step"])
    exp_steps = stat_steps + cliff_steps + probe_rep_steps + latch_rep_steps + post_reset_rep_steps
    exp_seeds = sorted({int(s["seed"]) for s in exp_steps})
    all_seeds.update(exp_seeds)
    file_records.append(
        {
            "round": "R1",
            "file": R1_EXP_DIAG_FILE,
            "bytes": exp_path.stat().st_size,
            "sha256": _file_sha256(exp_path),
            "mtime_utc": _iso_mtime_utc(exp_path),
            "embedded_timestamp_utc": exp.get("timestamp_utc"),
            "seeds": exp_seeds,
            "n_steps": len(exp_steps),
            "selftest_pass": bool(exp["selftest"]["pass"]),
            "selftest_max_err_pct": _extract_selftest_max_err(exp["selftest"]),
            "reset_method": exp.get("reset_method"),
        }
    )

    if len(hw_sigs) != 1:
        raise RuntimeError(f"Round 1 hardware signature mismatch: {hw_sigs}")

    ordered_sweeps = [sweep_traces[f] for f in R1_SWEEP_FILES]
    sweep_flat = [s for tr in ordered_sweeps for s in tr]
    all_steps = sweep_flat + clean_40_steps + orig_steps + exp_steps
    if len(all_steps) != 992:
        raise RuntimeError(f"Expected 992 R1 STEP records, got {len(all_steps)}")
    if len(cliff_steps) != 192:
        raise RuntimeError(f"Expected 192 R1 aliasing cliff records, got {len(cliff_steps)}")

    return {
        "hw_signature": next(iter(hw_sigs)),
        "files": file_records,
        "sweep_traces_by_file": sweep_traces,
        "ordered_sweep_traces": ordered_sweeps,
        "sweep_steps_400": sweep_flat,
        "clean_40_steps": clean_40_steps,
        "cliff_steps_192": cliff_steps,
        "orig_diag_steps_65": orig_steps,
        "exp_diag_steps_487": exp_steps,
        "all_steps_992": all_steps,
        "all_seeds": sorted(all_seeds),
        "hello_swarm_version": h_exp["swarm_lib_version"],
        "hello_swarm_commit": h_exp["swarm_lib_commit"],
        "hello_chip_rev": int(h_exp["chip_rev"]),
        "hello_fw_schema": h_exp["fw_schema"],
        "eval_seed_overlap": sorted(all_seeds & set(EVAL_SEEDS_V2)),
        "step_count_breakdown": {
            "interior_sweeps_10x40": len(sweep_flat),
            "clean_baseline_40": len(clean_40_steps),
            "stationary_baselines_3x60": len(stat_steps),
            "aliasing_cliff_32x2x3": len(cliff_steps),
            "probe_orig_20": len(orig["observability_probe"]),
            "probe_repeats_5x20": len(probe_rep_steps),
            "duty_sweep_3x13": len(orig["duty_sweep_steps"]),
            "latch_orig_4": len(orig["latch_steps"]),
            "latch_repeats_3x4": len(latch_rep_steps),
            "post_reset_orig_1": 1,
            "pre_wdt_zero_1": 1,
            "post_reset_repeats_3": len(post_reset_rep_steps),
            "total": len(all_steps),
        },
    }


def _load_and_verify_r2(r2_dir: Path, r1_seeds: set[int]) -> dict[str, Any]:
    _verify_dir_exact_files(r2_dir, R2_ALL_FILES, "Round 2")
    file_records: list[dict[str, Any]] = []
    sweep_traces: dict[str, list[dict[str, Any]]] = {}
    jsonl_provenance_checks: list[dict[str, Any]] = []
    hw_sigs: set[tuple[Any, ...]] = set()
    r2_jsonl_seeds: list[int] = []
    all_r2_seeds: set[int] = set()
    prev_header_ts: datetime | None = None

    for expected_seed, fname in zip(EXPECTED_R2_SEEDS, R2_SWEEP_FILES, strict=True):
        path = r2_dir / fname
        objs = _load_jsonl(path)
        if len(objs) != 42:
            raise RuntimeError(f"{fname}: expected 42 JSONL lines, got {len(objs)}")
        header = objs[0]
        trailer = objs[-1]
        steps = objs[1:-1]
        if header.get("record_type") != "provenance" or trailer.get("record_type") != "summary":
            raise RuntimeError(f"{fname}: unexpected header/trailer record_type")
        if any(s.get("record_type") != "step" for s in steps):
            raise RuntimeError(f"{fname}: unexpected interior record_type")

        hdr_ts = _parse_iso_utc(header.get("timestamp_utc"), f"{fname}:header")
        trl_ts = _parse_iso_utc(trailer.get("timestamp_utc"), f"{fname}:summary")
        if trl_ts < hdr_ts:
            raise RuntimeError(f"{fname}: summary timestamp precedes header timestamp")
        if prev_header_ts is not None and hdr_ts <= prev_header_ts:
            raise RuntimeError(f"{fname}: non-increasing header timestamp across sessions")
        prev_header_ts = hdr_ts

        seed = int(header["seed"])
        if seed != expected_seed:
            raise RuntimeError(f"{fname}: expected seed {expected_seed}, got {seed}")
        if any(int(s["seed"]) != seed for s in steps):
            raise RuntimeError(f"{fname}: step seed mismatch against header {seed}")
        r2_jsonl_seeds.append(seed)
        all_r2_seeds.add(seed)

        checks = {
            "status_tag_bench_executed": header.get("status_tag") == "BENCH_EXECUTED"
            and header.get("bench_executed") is True
            and trailer.get("status_tag") == "BENCH_EXECUTED"
            and trailer.get("bench_executed") is True,
            "transport_mode_single_board_pwm": header.get("transport_mode")
            == EXPECTED_TRANSPORT_MODE
            and trailer.get("transport_mode") == EXPECTED_TRANSPORT_MODE,
            "framing_crc16": header.get("framing") == "crc16",
            "modes_0_1_2_3": header.get("modes") == [0, 1, 2, 3],
            "reset_between_modes_true": header.get("reset_between_modes") is True,
            "reset_method_rts_hardware_reset": header.get("reset_method")
            == EXPECTED_RESET_METHOD,
            "rts_reset_pulsed_true": header.get("rts_reset_pulsed") is True,
            "chip_rev_0": header.get("chip_rev") == EXPECTED_CHIP_REV
            and isinstance(header.get("chip_rev"), int)
            and not isinstance(header.get("chip_rev"), bool),
            "swarm_lib_version_0_13_0": header.get("swarm_lib_version") == EXPECTED_SWARM_VERSION,
            "swarm_lib_commit_b1cd7dd": header.get("swarm_lib_commit") == EXPECTED_SWARM_COMMIT,
            "dmm_r_prot_ohm_none": "dmm_r_prot_ohm" in header and header["dmm_r_prot_ohm"] is None,
            "dmm_vref_b1_v_none": "dmm_vref_b1_v" in header and header["dmm_vref_b1_v"] is None,
            "latency_header_placeholder_true": header.get("latency_header_placeholder") is True
            and float(header["provenance"]["median_latency_us"]) == 0.0
            and float(header["provenance"]["p99_latency_us"]) == 0.0,
            "selftest_pass_true": header.get("selftest_pass") is True,
            "summary_complete_40_no_error": trailer.get("complete") is True
            and trailer.get("steps_requested") == 40
            and trailer.get("steps_written") == 40
            and trailer.get("error") is None,
            "zero_crc_errors_all_steps": all(int(s["crc_errors"]) == 0 for s in steps),
        }

        recomp_lat = _recompute_cli_latency_summary([float(s["latency_us"]) for s in steps])
        logged_lat = trailer.get("latency_us_summary")
        if not isinstance(logged_lat, dict):
            raise TypeError(f"{fname}: missing summary.latency_us_summary")
        max_lat_diff = 0.0
        for key, recomp_val in recomp_lat.items():
            if key not in logged_lat:
                raise RuntimeError(f"{fname}: latency_us_summary missing {key!r}")
            if key == "count":
                if int(logged_lat[key]) != int(recomp_val):
                    raise RuntimeError(
                        f"{fname}: latency count mismatch {logged_lat[key]} vs {recomp_val}"
                    )
            else:
                diff = abs(float(logged_lat[key]) - float(recomp_val))
                max_lat_diff = max(max_lat_diff, diff)
                if diff > LATENCY_MATCH_TOL:
                    raise RuntimeError(
                        f"{fname}: latency_us_summary[{key}] diff {diff} > {LATENCY_MATCH_TOL}"
                    )
        checks["latency_us_summary_matches_recomputed_1e12"] = True

        failed = [k for k, v in checks.items() if not v]
        if failed:
            raise RuntimeError(f"{fname}: failed upgraded provenance checks: {failed}")

        prov = header["provenance"]
        hw_sigs.add(
            (
                prov["mcu_arch"],
                prov["board_id"],
                int(prov["flash_bytes"]),
                int(prov["psram_bytes"]),
                prov["firmware_sha256"],
                float(prov["cpu_mhz"]),
            )
        )
        sweep_traces[fname] = steps
        duration_s = (trl_ts - hdr_ts).total_seconds()
        jsonl_provenance_checks.append(
            {
                "file": fname,
                "seed": seed,
                "header_timestamp_utc": header["timestamp_utc"],
                "summary_timestamp_utc": trailer["timestamp_utc"],
                "session_wall_duration_s": duration_s,
                "selftest_max_err_pct": float(header["selftest_max_err_pct"]),
                "reset_reason_reported": prov["reset_reason"],
                "reset_method": header["reset_method"],
                "rts_reset_pulsed": header["rts_reset_pulsed"],
                "chip_rev": header["chip_rev"],
                "swarm_lib_version": header["swarm_lib_version"],
                "swarm_lib_commit": header["swarm_lib_commit"],
                "dmm_r_prot_ohm": header["dmm_r_prot_ohm"],
                "dmm_vref_b1_v": header["dmm_vref_b1_v"],
                "latency_header_placeholder": header["latency_header_placeholder"],
                "latency_us_summary_max_abs_diff": max_lat_diff,
                "latency_us_summary_logged": logged_lat,
                "all_checks_passed": True,
            }
        )
        file_records.append(
            {
                "round": "R2",
                "file": fname,
                "bytes": path.stat().st_size,
                "sha256": _file_sha256(path),
                "mtime_utc": _iso_mtime_utc(path),
                "embedded_timestamp_utc": header["timestamp_utc"],
                "summary_timestamp_utc": trailer["timestamp_utc"],
                "seed": seed,
                "n_steps": len(steps),
                "selftest_pass": bool(header["selftest_pass"]),
                "selftest_max_err_pct": float(header["selftest_max_err_pct"]),
                "reset_method": header["reset_method"],
                "rts_reset_pulsed": header["rts_reset_pulsed"],
            }
        )

    diag_path = r2_dir / R2_DIAG_FILE
    diag = _load_json(diag_path)
    diag_ts = _parse_iso_utc(diag.get("timestamp_utc"), R2_DIAG_FILE)
    hello = diag["hello"]
    diag_checks = {
        "status_tag_bench_executed": diag.get("status_tag") == "BENCH_EXECUTED"
        and diag.get("bench_executed") is True,
        "reset_method_rts_hardware_reset": diag.get("reset_method") == EXPECTED_RESET_METHOD,
        "rts_reset_pulsed_true": diag.get("rts_reset_pulsed") is True,
        "disjoint_seed_block_8601_8703": diag.get("disjoint_seed_block") == "8601..8703",
        "fw_schema_hil_fw_v2": hello.get("fw_schema") == EXPECTED_FW_SCHEMA,
        "transport_mode_single_board_pwm": hello.get("transport_mode") == EXPECTED_TRANSPORT_MODE,
        "chip_rev_0": hello.get("chip_rev") == EXPECTED_CHIP_REV,
        "swarm_lib_version_0_13_0": hello.get("swarm_lib_version") == EXPECTED_SWARM_VERSION,
        "swarm_lib_commit_b1cd7dd": hello.get("swarm_lib_commit") == EXPECTED_SWARM_COMMIT,
        "selftest_pass_true": diag["selftest"].get("pass") is True,
        "zero_crc_errors_hello": int(hello.get("crc_errors", -1)) == 0,
    }
    if not all(diag_checks.values()):
        failed = [k for k, v in diag_checks.items() if not v]
        raise RuntimeError(f"{R2_DIAG_FILE}: failed checks: {failed}")

    hw_sigs.add(
        (
            hello["mcu_arch"],
            hello["mac"],
            int(hello["flash_bytes"]),
            int(hello["psram_bytes"]),
            hello["firmware_sha256"],
            float(hello["cpu_mhz"]),
        )
    )
    if len(hw_sigs) != 1:
        raise RuntimeError(f"Round 2 hardware signature mismatch: {hw_sigs}")

    meta_steps = list(diag["metastability_results"])
    multi_steps = list(diag["multiduty_results"])
    if len(meta_steps) != 120:
        raise RuntimeError(f"Expected 120 metastability_results, got {len(meta_steps)}")
    if len(multi_steps) != 36:
        raise RuntimeError(f"Expected 36 multiduty_results, got {len(multi_steps)}")
    if any(int(s["target_duty_cmd"]) != int(s["duty_cmd"]) for s in meta_steps):
        raise RuntimeError("Metastability target_duty_cmd != duty_cmd")
    if any(int(s["target_duty_cmd"]) != int(s["duty_cmd"]) for s in multi_steps):
        raise RuntimeError("Multiduty target_duty_cmd != duty_cmd")
    if any(int(s["crc_errors"]) != 0 for s in meta_steps + multi_steps):
        raise RuntimeError("Non-zero crc_errors in Round 2 diagnostics")

    meta_seeds = sorted({int(s["seed"]) for s in meta_steps})
    multi_seeds = sorted({int(s["seed"]) for s in multi_steps})
    if tuple(meta_seeds) != EXPECTED_R2_META_SEEDS:
        raise RuntimeError(f"Unexpected metastability seeds: {meta_seeds}")
    if tuple(multi_seeds) != EXPECTED_R2_MULTIDUTY_SEEDS:
        raise RuntimeError(f"Unexpected multiduty seeds: {multi_seeds}")
    all_r2_seeds.update(meta_seeds)
    all_r2_seeds.update(multi_seeds)

    overlap_eval = sorted(all_r2_seeds & set(EVAL_SEEDS_V2))
    overlap_r1 = sorted(all_r2_seeds & r1_seeds)
    if overlap_eval or overlap_r1:
        raise RuntimeError(f"Round 2 seed overlap detected: eval={overlap_eval}, r1={overlap_r1}")

    file_records.append(
        {
            "round": "R2",
            "file": R2_DIAG_FILE,
            "bytes": diag_path.stat().st_size,
            "sha256": _file_sha256(diag_path),
            "mtime_utc": _iso_mtime_utc(diag_path),
            "embedded_timestamp_utc": diag["timestamp_utc"],
            "seeds_metastability": meta_seeds,
            "seeds_multiduty": multi_seeds,
            "n_steps": len(meta_steps) + len(multi_steps),
            "selftest_pass": bool(diag["selftest"]["pass"]),
            "selftest_max_err_pct": _extract_selftest_max_err(diag["selftest"]),
            "reset_method": diag["reset_method"],
            "rts_reset_pulsed": diag["rts_reset_pulsed"],
        }
    )

    ordered_sweeps = [sweep_traces[f] for f in R2_SWEEP_FILES]
    sweep_flat = [s for tr in ordered_sweeps for s in tr]
    all_steps = sweep_flat + meta_steps + multi_steps
    if len(all_steps) != 556:
        raise RuntimeError(f"Expected 556 R2 STEP records, got {len(all_steps)}")

    return {
        "hw_signature": next(iter(hw_sigs)),
        "files": file_records,
        "jsonl_provenance_checks": jsonl_provenance_checks,
        "diag_provenance_checks": {
            "file": R2_DIAG_FILE,
            "timestamp_utc": diag_ts.isoformat(),
            "checks": diag_checks,
            "all_checks_passed": True,
            "disjoint_seed_block": diag["disjoint_seed_block"],
            "hello_reset_reason": hello["reset_reason"],
            "hello_chip_rev": hello["chip_rev"],
            "hello_swarm_lib_version": hello["swarm_lib_version"],
            "hello_swarm_lib_commit": hello["swarm_lib_commit"],
            "selftest_max_err_pct": _extract_selftest_max_err(diag["selftest"]),
            "hardware_setup": diag["hardware_setup"],
        },
        "sweep_traces_by_file": sweep_traces,
        "ordered_sweep_traces": ordered_sweeps,
        "sweep_steps_400": sweep_flat,
        "metastability_steps_120": meta_steps,
        "multiduty_steps_36": multi_steps,
        "all_steps_556": all_steps,
        "all_seeds": sorted(all_r2_seeds),
        "disjoint_from_eval_seeds_v2": True,
        "disjoint_from_r1_seeds": True,
        "step_count_breakdown": {
            "interior_sweeps_10x40": len(sweep_flat),
            "metastability_6x20": len(meta_steps),
            "multiduty_3x4x3": len(multi_steps),
            "total": len(all_steps),
        },
    }


def _reconcile_r1_summary(
    r1_summary_path: Path, r1_data: dict[str, Any]
) -> dict[str, Any]:
    s1 = _load_json(r1_summary_path)
    r1_sweep_metrics = _binary_detection_summary(
        r1_data["sweep_steps_400"], label="r1_interior_400"
    )
    r1_lat = _summary_stats([float(s["latency_us"]) for s in r1_data["all_steps_992"]])
    s1_fd = s1["fault_detection"]["interior_sweeps_pooled_400"]
    s1_lat = s1["step_latency_us"]["all_bench_steps_pooled"]

    checks = {
        "n_source_files_13": s1["n_source_files"] == 13,
        "tp_fp_fn_tn_match_400": (
            r1_sweep_metrics["tp"] == s1_fd["tp"]
            and r1_sweep_metrics["fp"] == s1_fd["fp"]
            and r1_sweep_metrics["fn"] == s1_fd["fn"]
            and r1_sweep_metrics["tn"] == s1_fd["tn"]
        ),
        "all_bench_steps_992_match": r1_lat["n"] == s1_lat["n"] == 992,
        "latency_mean_match": math.isclose(r1_lat["mean"], s1_lat["mean"], abs_tol=1e-12),
        "latency_median_match": math.isclose(r1_lat["median"], s1_lat["median"], abs_tol=1e-12),
        "latency_p99_match": math.isclose(r1_lat["p99"], s1_lat["p99"], abs_tol=1e-12),
        "latency_sd_match": math.isclose(r1_lat["sd_ddof1"], s1_lat["sd_ddof1"], abs_tol=1e-12),
    }
    if not all(checks.values()):
        raise RuntimeError(f"Round 1 reconciliation failed: {checks}")
    return {
        "r1_summary_file": str(r1_summary_path.relative_to(REPO_ROOT)).replace("\\", "/"),
        "r1_summary_sha256": _file_sha256(r1_summary_path),
        "r1_summary_schema_version": s1["schema_version"],
        "checks": checks,
        "all_reconciled": True,
    }


def _analyze_metastability(
    r2_meta_steps: Sequence[dict[str, Any]],
    r1_cliff_steps: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    by_label_r2: dict[str, dict[str, Any]] = {}
    by_label_combined_23: dict[str, dict[str, Any]] = {}
    anomaly_records: dict[str, list[dict[str, Any]]] = {}

    for label, mode, duty_cmd in EXPECTED_R2_META_LABELS:
        r2_rows = [
            s
            for s in r2_meta_steps
            if s["label"] == label
            and int(s["mode"]) == mode
            and int(s["target_duty_cmd"]) == duty_cmd
        ]
        if len(r2_rows) != 20:
            raise RuntimeError(f"{label}: expected 20 R2 rows, got {len(r2_rows)}")
        r1_rows = [
            s
            for s in r1_cliff_steps
            if int(s["mode"]) == mode and int(s["target_duty_cmd"]) == duty_cmd
        ]
        if len(r1_rows) != 3:
            raise RuntimeError(f"{label}: expected 3 R1 rows, got {len(r1_rows)}")

        w1024 = _narrow_pulse_width_us(duty_cmd, mode, PWM_MODULUS_HW)
        w1023 = _narrow_pulse_width_us(duty_cmd, mode, PWM_MAX_DUTY)
        r2_dist = _distribution_summary(r2_rows)
        comb_rows = list(r1_rows) + list(r2_rows)
        comb_dist = _distribution_summary(comb_rows)

        meta_entry = {
            "label": label,
            "mode": mode,
            "target_duty_cmd": duty_cmd,
            "narrow_width_1024_us": w1024,
            "narrow_width_1023_us": w1023,
            "r2_20rep": r2_dist,
            "r1_3rep": _distribution_summary(r1_rows),
        }
        by_label_r2[label] = meta_entry
        by_label_combined_23[label] = {
            "label": label,
            "mode": mode,
            "target_duty_cmd": duty_cmd,
            "narrow_width_1024_us": w1024,
            "narrow_width_1023_us": w1023,
            "n_r1": len(r1_rows),
            "n_r2": len(r2_rows),
            "combined_23rep": comb_dist,
        }

        modal_edge = 40 if (mode == 3 and duty_cmd in (8, 1016)) else (30 if duty_cmd == 1017 else 20)
        anomalies = [
            {
                "round": "R1",
                "rep": int(r["rep"]),
                "seed": int(r["seed"]),
                "edges": int(r["edges"]),
                "window_us": int(r["window_us"]),
                "period_us": float(r["period_us"]),
                "duty_cap": float(r["duty_cap"]),
                "step_fault_flag": int(r["step_fault_flag"]),
                "guard_fault": str(r["guard_fault"]),
                "guard_mode": str(r["guard_mode"]),
                "session_fault_latched": bool(r["session_fault_latched"]),
                "latency_us": int(r["latency_us"]),
            }
            for r in r1_rows
            if int(r["edges"]) != modal_edge
        ] + [
            {
                "round": "R2",
                "rep": int(r["rep"]),
                "seed": int(r["seed"]),
                "edges": int(r["edges"]),
                "window_us": int(r["window_us"]),
                "period_us": float(r["period_us"]),
                "duty_cap": float(r["duty_cap"]),
                "step_fault_flag": int(r["step_fault_flag"]),
                "guard_fault": str(r["guard_fault"]),
                "guard_mode": str(r["guard_mode"]),
                "session_fault_latched": bool(r["session_fault_latched"]),
                "latency_us": int(r["latency_us"]),
            }
            for r in r2_rows
            if int(r["edges"]) != modal_edge
        ]
        anomaly_records[label] = anomalies

    d8_r2 = by_label_r2["m3_d8_3p906us"]["r2_20rep"]
    d8_drops_r2 = int(d8_r2["edges_distribution"].get("30", 0))
    d8_comb = by_label_combined_23["m3_d8_3p906us"]["combined_23rep"]
    d8_drops_comb = int(d8_comb["edges_distribution"].get("30", 0))

    d7_r2 = by_label_r2["m3_d7_3p418us"]["r2_20rep"]
    d7_e21_r2 = int(d7_r2["edges_distribution"].get("21", 0))
    d7_comb = by_label_combined_23["m3_d7_3p418us"]["combined_23rep"]
    d7_e21_comb = int(d7_comb["edges_distribution"].get("21", 0))

    d1013_r2 = by_label_r2["m0_d1013_10p742us"]["r2_20rep"]
    d1013_comb = by_label_combined_23["m0_d1013_10p742us"]["combined_23rep"]
    d1013_e22_comb = int(d1013_comb["edges_distribution"].get("22", 0))

    return {
        "n_r2_steps": len(r2_meta_steps),
        "n_repeats_r2_per_label": 20,
        "n_repeats_r1_per_label": 3,
        "n_repeats_combined_per_label": 23,
        "by_label_r2_20rep_and_r1_3rep": by_label_r2,
        "by_label_combined_23rep": by_label_combined_23,
        "non_modal_edge_events": anomaly_records,
        "key_discoveries": {
            "m3_d8_3p906us_30edge_drop": {
                "r2_count": d8_drops_r2,
                "r2_n": 20,
                "r2_rate_cp_95_ci": clopper_pearson_two_sided_ci(d8_drops_r2, 20, ALPHA),
                "r2_rate_wilson_95_ci": wilson_score_ci(d8_drops_r2, 20, ALPHA),
                "combined_count": d8_drops_comb,
                "combined_n": 23,
                "combined_rate_cp_95_ci": clopper_pearson_two_sided_ci(d8_drops_comb, 23, ALPHA),
                "combined_rate_wilson_95_ci": wilson_score_ci(d8_drops_comb, 23, ALPHA),
                "hidden_in_r1_3rep": by_label_r2["m3_d8_3p906us"]["r1_3rep"]["edges_distribution"]
                == {"40": 3},
                "flag4_on_period_1000us_mechanism": (
                    "Even when rep 17 reported avg period_us=1000.0 us with edges=30 over "
                    "a ~10 ms window, step_guard.observePulseWindow(edges, window_us, end_us) "
                    "computed edge frequency 30/(2*0.010 s) ~ 1500 Hz > 1150 Hz guard_max_hz "
                    "and raised FAULT_FREQ_DRIFT (flag=4)."
                ),
            },
            "m3_d7_3p418us_21edge_escape": {
                "r2_count": d7_e21_r2,
                "r2_n": 20,
                "r2_rate_cp_95_ci": clopper_pearson_two_sided_ci(d7_e21_r2, 20, ALPHA),
                "r2_rate_wilson_95_ci": wilson_score_ci(d7_e21_r2, 20, ALPHA),
                "combined_count": d7_e21_comb,
                "combined_n": 23,
                "combined_rate_cp_95_ci": clopper_pearson_two_sided_ci(d7_e21_comb, 23, ALPHA),
                "combined_rate_wilson_95_ci": wilson_score_ci(d7_e21_comb, 23, ALPHA),
                "detected_r2": d7_r2["detected_count"],
                "detected_combined": d7_comb["detected_count"],
                "note": (
                    "All 21-edge captures still yielded period_us=0.0, duty_cap=0.0, "
                    "step_fault_flag=0, guard_fault='none' (0/23 caught)."
                ),
            },
            "m3_d1017_3p418us_notch_metastability": {
                "r2_edges_distribution": by_label_r2["m3_d1017_3p418us"]["r2_20rep"][
                    "edges_distribution"
                ],
                "combined_23_edges_distribution": by_label_combined_23["m3_d1017_3p418us"][
                    "combined_23rep"
                ]["edges_distribution"],
                "r2_flags_distribution": by_label_r2["m3_d1017_3p418us"]["r2_20rep"][
                    "step_fault_flag_distribution"
                ],
                "r2_detected": by_label_r2["m3_d1017_3p418us"]["r2_20rep"]["detected_count"],
                "combined_23_detected": by_label_combined_23["m3_d1017_3p418us"][
                    "combined_23rep"
                ]["detected_count"],
            },
            "m0_d1013_10p742us_boundary_edge": {
                "r2_clean_20edge_count": int(d1013_r2["edges_distribution"].get("20", 0)),
                "r2_n": 20,
                "combined_22edge_count": d1013_e22_comb,
                "combined_n": 23,
                "combined_22edge_cp_95_ci": clopper_pearson_two_sided_ci(
                    d1013_e22_comb, 23, ALPHA
                ),
                "combined_22edge_wilson_95_ci": wilson_score_ci(d1013_e22_comb, 23, ALPHA),
            },
        },
    }


def _analyze_multiduty(multi_steps: Sequence[dict[str, Any]]) -> dict[str, Any]:
    overall = _binary_detection_summary(multi_steps, label="multiduty_36_all")
    m3_rows = [s for s in multi_steps if int(s["mode"]) == 3]
    fault_rows = [s for s in multi_steps if int(s["mode"]) != 0]
    clean_rows = [s for s in multi_steps if int(s["mode"]) == 0]

    by_duty: dict[str, dict[str, Any]] = {}
    for duty in EXPECTED_MULTIDUTY_VALUES:
        d_rows = [s for s in multi_steps if int(s["target_duty_cmd"]) == duty]
        if len(d_rows) != 12:
            raise RuntimeError(f"duty={duty}: expected 12 multiduty rows, got {len(d_rows)}")
        by_duty[f"d_{duty}"] = {
            "target_duty_cmd": duty,
            "duty_label": d_rows[0]["duty_label"],
            "duty_cmd_pct_1023": _duty_cmd_pct_1023(duty),
            "duty_cmd_pct_1024": _duty_cmd_pct_1024(duty),
            "detection": _binary_detection_summary(d_rows, label=f"multiduty_d{duty}_12"),
            "by_mode": _mode_summary_rows(d_rows),
            "metrology_mode0": _metrology_pair(
                [r for r in d_rows if int(r["mode"]) == 0], label=f"multiduty_d{duty}_mode0"
            ),
            "metrology_mode3": _metrology_pair(
                [r for r in d_rows if int(r["mode"]) == 3], label=f"multiduty_d{duty}_mode3"
            ),
        }

    return {
        "n_steps": len(multi_steps),
        "duty_levels": list(EXPECTED_MULTIDUTY_VALUES),
        "seeds": list(EXPECTED_R2_MULTIDUTY_SEEDS),
        "overall_detection": overall,
        "by_mode": _mode_summary_rows(multi_steps),
        "by_duty": by_duty,
        "channel_ablation_exact_mcnemar": {
            "mode3_9_vs_1023": _channel_ablation(
                m3_rows, label="multiduty_mode3_9", use_1024=False
            ),
            "mode3_9_vs_1024": _channel_ablation(
                m3_rows, label="multiduty_mode3_9_1024", use_1024=True
            ),
            "all_faults_27_vs_1023": _channel_ablation(
                fault_rows, label="multiduty_all_faults_27", use_1024=False
            ),
            "clean_9_vs_1023": _channel_ablation(
                clean_rows, label="multiduty_clean_9", use_1024=False
            ),
        },
        "metrology_pooled": {
            "mode_0_n9": _metrology_pair(clean_rows, label="multiduty_mode0_pooled_9"),
            "mode_3_n9": _metrology_pair(m3_rows, label="multiduty_mode3_pooled_9"),
        },
        "d512_mode0_exact_zero_vs_1024": (
            by_duty["d_512"]["metrology_mode0"]["vs_1024"]["max_abs_residual_pp"] == 0.0
        ),
        "d256_mode0_exact_zero_vs_1024": (
            by_duty["d_256"]["metrology_mode0"]["vs_1024"]["max_abs_residual_pp"] == 0.0
        ),
        "latency_us": _summary_stats([float(s["latency_us"]) for s in multi_steps]),
    }


def _per_session_block(
    traces_by_file: dict[str, list[dict[str, Any]]],
    ordered_files: Sequence[str],
    round_tag: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for fname in ordered_files:
        steps = traces_by_file[fname]
        det = _binary_detection_summary(steps, label=fname)
        m3 = [s for s in steps if int(s["mode"]) == 3]
        m0 = [s for s in steps if int(s["mode"]) == 0]
        mcn = _channel_ablation(m3, label=f"{fname}:mode3_10")
        rows.append(
            {
                "round": round_tag,
                "file": fname,
                "seed": int(steps[0]["seed"]),
                "tp": det["tp"],
                "fp": det["fp"],
                "fn": det["fn"],
                "tn": det["tn"],
                "mode0_duty_cap_mean_pct": math.fsum(float(s["duty_cap"]) for s in m0)
                / float(len(m0)),
                "mode0_duty_cap_sd_ddof1_pct": _sample_sd([float(s["duty_cap"]) for s in m0]),
                "mode3_duty_cap_mean_pct": math.fsum(float(s["duty_cap"]) for s in m3)
                / float(len(m3)),
                "mode3_duty_cap_sd_ddof1_pct": _sample_sd([float(s["duty_cap"]) for s in m3]),
                "mode3_exact_mcnemar": mcn,
                "latency_us": _summary_stats([float(s["latency_us"]) for s in steps]),
            }
        )
    return rows


def build_summary(r1_dir: Path, r2_dir: Path, r1_summary_path: Path) -> dict[str, Any]:
    r1 = _load_and_verify_r1(r1_dir)
    r2 = _load_and_verify_r2(r2_dir, set(r1["all_seeds"]))
    reconciliation = _reconcile_r1_summary(r1_summary_path, r1)

    if r1["hw_signature"] != r2["hw_signature"]:
        raise RuntimeError(
            f"Hardware signature mismatch R1 vs R2: {r1['hw_signature']} vs {r2['hw_signature']}"
        )

    mcu_arch, board_id, flash_bytes, psram_bytes, fw_sha256, cpu_mhz = r2["hw_signature"]

    r1_sweeps = r1["sweep_steps_400"]
    r2_sweeps = r2["sweep_steps_400"]
    pooled_sweeps = r1_sweeps + r2_sweeps
    pooled_traces = list(r1["ordered_sweep_traces"]) + list(r2["ordered_sweep_traces"])

    r2_m0 = [s for s in r2_sweeps if int(s["mode"]) == 0]
    r2_m3 = [s for s in r2_sweeps if int(s["mode"]) == 3]
    r2_faults = [s for s in r2_sweeps if int(s["mode"]) != 0]

    pooled_m0 = [s for s in pooled_sweeps if int(s["mode"]) == 0]
    pooled_m3 = [s for s in pooled_sweeps if int(s["mode"]) == 3]
    pooled_faults = [s for s in pooled_sweeps if int(s["mode"]) != 0]

    per_session_r1 = _per_session_block(r1["sweep_traces_by_file"], R1_SWEEP_FILES, "R1")
    per_session_r2 = _per_session_block(r2["sweep_traces_by_file"], R2_SWEEP_FILES, "R2")
    per_session_all_20 = per_session_r1 + per_session_r2

    all_steps_1548 = r1["all_steps_992"] + r2["all_steps_556"]
    if len(all_steps_1548) != 1548:
        raise RuntimeError(f"Expected 1548 pooled STEP records, got {len(all_steps_1548)}")

    single_board_note = (
        "n = 1 physical ESP32-S3 board (MAC fc:01:2c:d2:2d:98); "
        "1 post-flash POWERON + 19 automated RTS/EN resets (9 R1 + 10 R2), "
        "NOT 20 independent hardware units (repeatability within unit, not reproducibility)."
    )

    zero_failure_bounds = _zero_failure_bounds_table(
        [
            (
                "r2_sessions_0_of_10",
                10,
                "Round 2: 10 automated RTS sessions on Board 1 (n=1 physical board, NOT 10 units).",
                True,
            ),
            (
                "pooled_r1_r2_sessions_0_of_20",
                20,
                single_board_note,
                True,
            ),
            (
                "r2_per_mode_0_of_100",
                100,
                "Round 2: 10 sessions x 10 steps at d=102 on n=1 board (step-level, optimistic).",
                True,
            ),
            (
                "pooled_r1_r2_per_mode_0_of_200",
                200,
                "Pooled R1+R2: 20 sessions x 10 steps at d=102 on n=1 board (step-level, optimistic).",
                True,
            ),
            (
                "r2_all_interior_faults_0_of_300",
                300,
                "Round 2: modes 1,2,3 x 100 steps at d=102 on n=1 board (step-level, optimistic).",
                True,
            ),
            (
                "pooled_r1_r2_all_interior_faults_0_of_600",
                600,
                "Pooled R1+R2: modes 1,2,3 x 200 steps at d=102 on n=1 board (step-level, optimistic).",
                True,
            ),
            (
                "r2_multiduty_clean_0_of_9",
                9,
                "Round 2 multi-duty sweep: d in {256,512,768}, mode=0, 3 repeats (n=1 board).",
                True,
            ),
            (
                "r2_multiduty_faults_0_of_27",
                27,
                "Round 2 multi-duty sweep: d in {256,512,768}, modes 1,2,3, 3 repeats (n=1 board).",
                True,
            ),
        ]
    )

    metastability = _analyze_metastability(r2["metastability_steps_120"], r1["cliff_steps_192"])
    multiduty = _analyze_multiduty(r2["multiduty_steps_36"])

    pooled_all_jsonl_clean = (
        [s for s in r1_sweeps if int(s["mode"]) == 0] + list(r1["clean_40_steps"]) + r2_m0
    )
    pooled_all_jsonl_fault = [s for s in r1_sweeps if int(s["mode"]) != 0] + r2_faults
    r1_non_jsonl = r1["orig_diag_steps_65"] + r1["exp_diag_steps_487"]
    r2_non_jsonl = r2["metastability_steps_120"] + r2["multiduty_steps_36"]
    pooled_non_jsonl = r1_non_jsonl + r2_non_jsonl

    latency_block = {
        "definition": (
            "Firmware compute latency from compute_u_cmd() through duty_cmd rounding only "
            "(excludes 2 ms capture settle, 10 ms edge-capture window, and host UART round-trip)."
        ),
        "r1_all_992": _summary_stats([float(s["latency_us"]) for s in r1["all_steps_992"]]),
        "r2_all_556": _summary_stats([float(s["latency_us"]) for s in r2["all_steps_556"]]),
        "pooled_r1_r2_all_1548": _summary_stats([float(s["latency_us"]) for s in all_steps_1548]),
        "r2_interior_sweeps_400": _summary_stats([float(s["latency_us"]) for s in r2_sweeps]),
        "r2_interior_clean_100": _summary_stats([float(s["latency_us"]) for s in r2_m0]),
        "r2_interior_fault_300": _summary_stats([float(s["latency_us"]) for s in r2_faults]),
        "r2_by_mode_400": {
            f"mode_{m}": _summary_stats(
                [float(s["latency_us"]) for s in r2_sweeps if int(s["mode"]) == m]
            )
            for m in (0, 1, 2, 3)
        },
        "r2_metastability_120": _summary_stats(
            [float(s["latency_us"]) for s in r2["metastability_steps_120"]]
        ),
        "r2_multiduty_36": _summary_stats(
            [float(s["latency_us"]) for s in r2["multiduty_steps_36"]]
        ),
        "pooled_interior_sweeps_800": _summary_stats(
            [float(s["latency_us"]) for s in pooled_sweeps]
        ),
        "pooled_interior_by_mode_800": {
            f"mode_{m}": _summary_stats(
                [float(s["latency_us"]) for s in pooled_sweeps if int(s["mode"]) == m]
            )
            for m in (0, 1, 2, 3)
        },
        "pooled_all_jsonl_clean_240": _summary_stats(
            [float(s["latency_us"]) for s in pooled_all_jsonl_clean]
        ),
        "pooled_all_jsonl_fault_600": _summary_stats(
            [float(s["latency_us"]) for s in pooled_all_jsonl_fault]
        ),
        "r1_diagnostics_non_jsonl_552": _summary_stats([float(s["latency_us"]) for s in r1_non_jsonl]),
        "r2_diagnostics_non_jsonl_156": _summary_stats([float(s["latency_us"]) for s in r2_non_jsonl]),
        "pooled_diagnostics_non_jsonl_708": _summary_stats(
            [float(s["latency_us"]) for s in pooled_non_jsonl]
        ),
        "r2_by_file_jsonl": {
            fname: _summary_stats([float(s["latency_us"]) for s in r2["sweep_traces_by_file"][fname]])
            for fname in R2_SWEEP_FILES
        },
    }

    limitations = [
        (
            "Single physical device (n = 1 ESP32-S3, MAC fc:01:2c:d2:2d:98, QFN56 rev v0.2, "
            "HELLO.chip_rev = 0): stimulus, edge capture, clock, power rail, and CH343 USB-UART "
            "bridge all reside on one board."
        ),
        (
            "Pseudoreplication warning (ISO/IEC 17025 / JCGM 100:2008): pooling 20 sessions "
            "(1 post-flash POWERON + 19 automated RTS/EN resets: 9 in R1, 10 in R2) characterizes "
            "single-unit repeatability and reset-to-reset stability, NOT unit-to-unit reproducibility; "
            "0/20 session and 0/600 step bounds must NOT be read as 20 independent hardware units."
        ),
        (
            "Automated RTS/EN resets vs. cold USB power cycles: Round 2 deliberately validated the "
            "upgraded 120 ms RTS pulse on Windows CH343; physical unplug/replug cold cycles remain "
            "reserved for confirmatory dual-board runs."
        ),
        (
            "Pending DMM calibration: R_prot (1 kOhm nominal) and V_3V3_B1 supply rail await calibrated "
            "multimeter measurements (recorded explicitly as null in all 10 Round 2 JSONL headers); "
            "R1, C1, and V_3V3_B2 apply only to the pending split dual-board phase."
        ),
        (
            "Seed-tag provenance: Round 1 initial artifacts carry metadata tags "
            "{2001..2005, 2010..2012, 2020, 2030} overlapping EVAL_SEEDS_V2 (2001..2040, no tuning "
            "performed), whereas Round 1 expanded (8004..8010, 8101..8403) and all Round 2 artifacts "
            "(8501..8510, 8601..8620, 8701..8703) use strictly disjoint seed blocks."
        ),
        (
            "Frozen firmware bf1cdf4 vs. hardened dual_board2 @ c077b98: all 24 raw files ran frozen "
            "hil_fw_v2 (bf1cdf4, PERIOD_MIN_US = 870.0, PERIOD_MAX_US = 1176.5); hardened dual_board2 "
            "behavior on the aliasing cliff remains unverified on silicon."
        ),
        (
            "Round 1 vs. Round 2 JSONL schema difference: Round 1 JSONLs omitted embedded "
            "timestamp_utc, chip_rev, swarm_lib fields, DMM placeholders, and latency_us_summary "
            "(and carried 0.0 header latency placeholders); Round 2 upgrades all 10 JSONLs with those "
            "fields while retaining explicit latency_header_placeholder = true."
        ),
        (
            "Homogeneous ESP32-S3 Paper 1 scope: even the pending split dual-board rig pairs two "
            "ESP32-S3 boards; heterogeneous guardian MCU architectures are deferred beyond Paper 1."
        ),
        (
            "Non-regulatory disclaimer: engineering research analysis only -- NOT clinical validation, "
            "medical device certification, SaMD/SiMD/IVD evaluation, FDA clearance, CE mark, "
            "IEC 62304 / IEC 60601-1-10 compliance, or ASME V&V 40 certification."
        ),
        (
            "Finite sample precision on rare metastability events: R = 20 repeats (23 pooled) "
            "uncovered the 2/20 (10%) m3_d8 30-edge drop and 3/20 (15%) m3_d7 21-edge escape, "
            "yet exact binomial CIs remain wide (e.g., 2/20 CP 95% CI [1.23%, 31.70%])."
        ),
    ]

    references = [
        {
            "key": "ClopperPearson1934",
            "citation": "Clopper, C. J., & Pearson, E. S. (1934). Biometrika, 26(4), 404-413.",
            "doi": "10.1093/biomet/26.4.404",
        },
        {
            "key": "Wilson1927",
            "citation": "Wilson, E. B. (1927). J. Am. Stat. Assoc., 22(158), 209-212.",
            "doi": None,
        },
        {
            "key": "HanleyLippmanHand1983",
            "citation": "Hanley, J. A., & Lippman-Hand, A. (1983). JAMA, 249(13), 1743-1745.",
            "doi": None,
        },
        {
            "key": "Wilks1941",
            "citation": "Wilks, S. S. (1941). Ann. Math. Stat., 12(1), 91-96.",
            "doi": None,
        },
        {
            "key": "Howard2021",
            "citation": (
                "Howard, S. R., Ramdas, A., McAuliffe, J. D., & Sekhon, J. S. (2021). "
                "Ann. Stat., 49(2), 1055-1080."
            ),
            "doi": "10.1214/20-AOS1991",
        },
        {
            "key": "McNemar1947",
            "citation": "McNemar, Q. (1947). Psychometrika, 12(2), 153-157.",
            "doi": "10.1007/BF02295996",
        },
        {
            "key": "BlandAltman1986",
            "citation": "Bland, J. M., & Altman, D. G. (1986). The Lancet, 1(8476), 307-310.",
            "doi": "10.1016/S0140-6736(86)90837-8",
        },
        {
            "key": "Lin1989",
            "citation": "Lin, L. I.-K. (1989). Biometrics, 45(1), 255-268.",
            "doi": "10.2307/2532051",
        },
        {
            "key": "RaymaekersDufey2022",
            "citation": (
                "Raymaekers, J., & Dufey, F. (2022). Equivariant Passing-Bablok regression in "
                "quasilinear time. arXiv:2202.08060."
            ),
            "doi": None,
            "arxiv": "2202.08060",
        },
        {
            "key": "JohnsonBagshaw1974",
            "citation": "Johnson, R. A., & Bagshaw, M. (1974). Technometrics, 16(1), 103-112.",
            "doi": "10.1080/00401706.1974.10489155",
        },
        {
            "key": "NIST_eHandbook_6323_644",
            "citation": (
                "NIST/SEMATECH e-Handbook of Statistical Methods, Section 6.3.2.3 (CUSUM control "
                "charts) and Section 6.4.4 (univariate time-series / ARIMA residual diagnostics)."
            ),
            "doi": None,
        },
        {
            "key": "JCGM100_2008",
            "citation": (
                "JCGM 100:2008. Evaluation of measurement data -- Guide to the expression of "
                "uncertainty in measurement (GUM)."
            ),
            "doi": "10.59161/JCGM100-2008E",
        },
        {
            "key": "ISO_IEC_17025_2017",
            "citation": (
                "ISO/IEC 17025:2017. General requirements for the competence of testing and "
                "calibration laboratories."
            ),
            "doi": None,
        },
        {
            "key": "Szasz2025",
            "citation": (
                "Szasz, L., Simon, B., Denes-Fazakas, L., Siket, M., Kovacs, L., & Eigner, G. "
                "(2025). Development of Hardware-in-the-loop Testing Framework for Artificial "
                "Pancreas Systems. IEEE SMC, pp. 4723-4728."
            ),
            "doi": "10.1109/SMC58881.2025.11342442",
        },
        {
            "key": "Parvinian2019",
            "citation": (
                "Parvinian, B., Pathmanathan, P., Daluwatte, C., Yaghouby, F., Gray, R. A., "
                "Weininger, S., Morrison, T. M., & Scully, C. G. (2019). Credibility Evidence "
                "for Computational Patient Models Used in the Development of Physiological "
                "Closed-Loop Controlled Devices for Critical Care Medicine. "
                "Front. Physiol., 10, 220."
            ),
            "doi": "10.3389/fphys.2019.00220",
        },
        {
            "key": "Tan2023",
            "citation": (
                "Tan, J., Zheng, H., Meng, D., Yuan, B., Wang, X., & Liang, B. (2023). "
                "Confidence set-based analysis of minimal detectable fault under hybrid Gaussian "
                "and bounded uncertainties. Automatica, 155, 111141."
            ),
            "doi": "10.1016/j.automatica.2023.111141",
        },
    ]

    return {
        "schema_version": "single_board_pwm_r2_pooled_analysis_v1",
        "analysis_script": "scripts/analyze_single_board_v2_r2.py",
        "analysis_source": "real_silicon_bench_r1_plus_r2",
        "source_status_tag": "BENCH_EXECUTED",
        "data_directories": {
            "round_1": "data/raw_v2/single_board_pwm",
            "round_2": "data/raw_v2/single_board_pwm_r2",
        },
        "n_source_files": {
            "round_1": len(r1["files"]),
            "round_2": len(r2["files"]),
            "pooled_total": len(r1["files"]) + len(r2["files"]),
        },
        "n_step_records": {
            "round_1": r1["step_count_breakdown"],
            "round_2": r2["step_count_breakdown"],
            "pooled_total": len(all_steps_1548),
        },
        "hardware_identity_verified": {
            "mcu_arch": mcu_arch,
            "board_id_mac": board_id,
            "cpu_mhz": cpu_mhz,
            "flash_bytes": flash_bytes,
            "psram_bytes": psram_bytes,
            "firmware_sha256": fw_sha256,
            "fw_schema": r2["diag_provenance_checks"]["checks"]["fw_schema_hil_fw_v2"]
            and EXPECTED_FW_SCHEMA,
            "swarm_lib_version": EXPECTED_SWARM_VERSION,
            "swarm_lib_commit": EXPECTED_SWARM_COMMIT,
            "chip_rev_reported": EXPECTED_CHIP_REV,
            "identical_across_all_24_files": True,
            "n_physical_boards": 1,
        },
        "round_1_reconciliation": reconciliation,
        "provenance_integrity": {
            "all_24_files_present_and_verified": True,
            "round_2_upgraded_jsonl_provenance_all_10_passed": True,
            "round_2_jsonl_checks": r2["jsonl_provenance_checks"],
            "round_2_diag_checks": r2["diag_provenance_checks"],
            "round_2_seeds_disjoint_from_eval_and_r1": True,
            "round_1_eval_seed_overlap_metadata_only": r1["eval_seed_overlap"],
            "round_2_seed_ranges": {
                "jsonl_sessions": f"{EXPECTED_R2_SEEDS[0]}..{EXPECTED_R2_SEEDS[-1]}",
                "metastability_20rep": f"{EXPECTED_R2_META_SEEDS[0]}..{EXPECTED_R2_META_SEEDS[-1]}",
                "multiduty_3rep": (
                    f"{EXPECTED_R2_MULTIDUTY_SEEDS[0]}..{EXPECTED_R2_MULTIDUTY_SEEDS[-1]}"
                ),
            },
            "raw_file_manifest_24": r1["files"] + r2["files"],
        },
        "fault_detection": {
            "unit_independence_note": single_board_note,
            "r2_interior_sweeps_400": _binary_detection_summary(
                r2_sweeps, label="r2_interior_10sessions_400", step_traces=r2["ordered_sweep_traces"]
            ),
            "r2_interior_by_mode_400": _mode_summary_rows(r2_sweeps),
            "pooled_r1_r2_interior_sweeps_800": _binary_detection_summary(
                pooled_sweeps,
                label="pooled_r1_r2_interior_20sessions_800",
                step_traces=pooled_traces,
            ),
            "pooled_r1_r2_interior_by_mode_800": _mode_summary_rows(pooled_sweeps),
            "per_session_20_x_40steps": per_session_all_20,
            "zero_failure_bounds_alpha_0p05": zero_failure_bounds,
        },
        "channel_ablation_exact_mcnemar": {
            "implementation": "hil_study.fault_free_frontier.exact_mcnemar_test (log-space lgamma)",
            "r2_mode3_interior_100": _channel_ablation(
                r2_m3, label="r2_mode3_interior_100", use_1024=False
            ),
            "r2_mode3_interior_100_vs_1024": _channel_ablation(
                r2_m3, label="r2_mode3_interior_100_vs_1024", use_1024=True
            ),
            "pooled_r1_r2_mode3_interior_200": _channel_ablation(
                pooled_m3, label="pooled_r1_r2_mode3_interior_200", use_1024=False
            ),
            "pooled_r1_r2_mode3_interior_200_vs_1024": _channel_ablation(
                pooled_m3, label="pooled_r1_r2_mode3_interior_200_vs_1024", use_1024=True
            ),
            "r2_all_faults_interior_300": _channel_ablation(
                r2_faults, label="r2_all_faults_interior_300", use_1024=False
            ),
            "pooled_r1_r2_all_faults_interior_600": _channel_ablation(
                pooled_faults, label="pooled_r1_r2_all_faults_interior_600", use_1024=False
            ),
            "r2_clean_interior_100": _channel_ablation(
                r2_m0, label="r2_clean_interior_100", use_1024=False
            ),
            "pooled_r1_r2_clean_interior_200": _channel_ablation(
                pooled_m0, label="pooled_r1_r2_clean_interior_200", use_1024=False
            ),
            "per_session_mode3_10_x_20": [
                {
                    "round": row["round"],
                    "file": row["file"],
                    "seed": row["seed"],
                    **row["mode3_exact_mcnemar"],
                }
                for row in per_session_all_20
            ],
        },
        "metrology_interior_d102": {
            "r2_mode0_100": _metrology_pair(r2_m0, label="r2_mode0_d102_100"),
            "r2_mode3_100": _metrology_pair(r2_m3, label="r2_mode3_d102_100"),
            "pooled_r1_r2_mode0_200": _metrology_pair(pooled_m0, label="pooled_mode0_d102_200"),
            "pooled_r1_r2_mode3_200": _metrology_pair(pooled_m3, label="pooled_mode3_d102_200"),
        },
        "metastability_20rep_and_combined_23rep": metastability,
        "multiduty_interior_sweep_36": multiduty,
        "step_latency_us": latency_block,
        "limitations": limitations,
        "references": references,
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--r1-dir",
        type=Path,
        default=REPO_ROOT / "data" / "raw_v2" / "single_board_pwm",
    )
    parser.add_argument(
        "--r2-dir",
        type=Path,
        default=REPO_ROOT / "data" / "raw_v2" / "single_board_pwm_r2",
    )
    parser.add_argument(
        "--r1-summary",
        type=Path,
        default=REPO_ROOT / "analysis_v2" / "single_board_pwm_summary.json",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "analysis_v2" / "single_board_pwm_r2_summary.json",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    summary = build_summary(args.r1_dir, args.r2_dir, args.r1_summary)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(summary, indent=2, allow_nan=False) + "\n"
    args.out.write_bytes(payload.encode("utf-8"))
    print(f"Wrote {args.out} ({len(payload.encode('utf-8'))} bytes, LF-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
