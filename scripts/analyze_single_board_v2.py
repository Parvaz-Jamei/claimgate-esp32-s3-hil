"""Reproducible statistical analysis for single-board ESP32-S3 HIL v2 bench data.

Reads all 13 real silicon bench artifacts in ``data/raw_v2/single_board_pwm/``
and emits a deterministic summary JSON without modifying any raw data, firmware,
or locked study files.

Engineering research analysis only -- NOT clinical validation, FDA/CE clearance,
IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

Verified references:
- Clopper, C. J., & Pearson, E. S. (1934). The use of confidence or fiducial
  limits illustrated in the case of the binomial. Biometrika 26(4):404-413.
  DOI: 10.1093/biomet/26.4.404.
- Wilson, E. B. (1927). Probable inference, the law of succession, and
  statistical inference. J. Am. Stat. Assoc. 22(158):209-212.
- Bland, J. M., & Altman, D. G. (1986). Statistical methods for assessing
  agreement between two methods of clinical measurement. The Lancet
  1(8476):307-310. DOI: 10.1016/S0140-6736(86)90837-8.
- Lin, L. I. (1989). A concordance correlation coefficient to evaluate
  reproducibility. Biometrics 45(1):255-268. DOI: 10.2307/2532051.
- Passing, H., & Bablok, W. (1983). A new biometrical procedure for testing the
  equality of measurements from two different analytical methods. J. Clin. Chem.
  Clin. Biochem. 21(11):709-720.
- Raymaekers, J., & Dufey, F. (2022). Equivariant Passing-Bablok regression in
  quasilinear time. arXiv:2202.08060.
- McNemar, Q. (1947). Psychometrika 12(2):153-157. DOI: 10.1007/BF02295996.
- Page, E. S. (1954). Biometrika 41(1-2):100-115. DOI: 10.1093/biomet/41.1-2.100.
- Johnson, R. A., & Bagshaw, M. (1974). The effect of serial correlation on the
  performance of CUSUM tests. Technometrics 16(1):103-112.
  DOI: 10.1080/00401706.1974.10489155.
- Bayley, G. V., & Hammersley, J. M. (1946). JRSS Suppl. 8(2):184-197.
- Marriott, F. H. C., & Pope, J. A. (1954). Biometrika 41(3-4):390-402.
- Wilks, S. S. (1941). Ann. Math. Stat. 12(1):91-96.
- Howard, S. R., Ramdas, A., McAuliffe, J. D., & Sekhon, J. S. (2021).
  Ann. Stat. 49(2):1055-1080. DOI: 10.1214/20-AOS1991.
- Hanley, J. A., & Lippman-Hand, A. (1983). JAMA 249(13):1743-1745.
- Espressif Systems (2024). ESP32-S3 LEDC Peripheral & Arduino-ESP32 v3.x API:
  10-bit resolution uses modulus 2^10 = 1024; duty = 2^N sets 100% full-on.
- NIST/SEMATECH e-Handbook of Statistical Methods, Section 6.3.2.3 (CUSUM
  control charts) and Section 6.4.4 / Johnson & Bagshaw (1974) (AR(1)
  autocorrelation and pre-whitened residual sensitivity).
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
    cusum_two_sided,
    effective_sample_size_ar1,
    exact_mcnemar_test,
    exact_zero_numerator_upper,
    exact_zero_numerator_upper_eff,
    lag1_autocorr_marriott_pope,
    lag1_autocorrelation,
    rule_of_three_upper,
    wilks_zero_violation_content,
)
from hil_study.line_frame import parse_line_frame
from hil_study.protocol_v2 import EVAL_SEEDS_V2

PWM_MAX_DUTY = 1023
PWM_MODULUS_HW = 1024
PWM_STEP_1023_PP = 100.0 / PWM_MAX_DUTY
PWM_STEP_1024_PP = 100.0 / PWM_MODULUS_HW
DUTY_TOL_PP = 5.0
ALPHA = 0.05
AR1_PREWHITEN_THRESHOLD = 0.10
EXPECTED_FW_SCHEMA = "hil_fw_v2"
EXPECTED_TRANSPORT_MODE = "single_board_pwm"

INITIAL_SWEEP_RUN_FILES: tuple[str, ...] = (
    "s1_rep01_40steps.jsonl",
    "s1_rep02_rts_40steps.jsonl",
    "s1_rep03_rts_40steps.jsonl",
)
EXPANDED_SWEEP_RUN_FILES: tuple[str, ...] = tuple(
    f"s1_rep{idx:02d}_rts_40steps.jsonl" for idx in range(4, 11)
)
ALL_SWEEP_RUN_FILES: tuple[str, ...] = (
    *INITIAL_SWEEP_RUN_FILES,
    *EXPANDED_SWEEP_RUN_FILES,
)
CLEAN_BASELINE_FILE = "s1_clean_baseline_40steps.jsonl"
DIAGNOSTICS_FILE = "s1_diagnostics_latch_sweep_probe_crc.json"
EXPANDED_DIAGNOSTICS_FILE = "s1_expanded_stationary_cliff_repeats.json"
ALL_JSONL_FILES: tuple[str, ...] = (
    "s1_rep01_40steps.jsonl",
    CLEAN_BASELINE_FILE,
    *(f"s1_rep{idx:02d}_rts_40steps.jsonl" for idx in range(2, 11)),
)
ALL_RAW_FILES: tuple[str, ...] = (
    *ALL_JSONL_FILES,
    DIAGNOSTICS_FILE,
    EXPANDED_DIAGNOSTICS_FILE,
)
STATIONARY_KEYS: tuple[str, ...] = ("low_10pct", "mid_50pct", "high_90pct")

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


def _iso_mtime_utc(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _decode_fault_bits(flag: int) -> list[str]:
    return [name for bit, name in FAULT_BIT_NAMES if (flag & bit) != 0]


def _duty_cmd_pct_1023(duty_cmd: int) -> float:
    return (float(duty_cmd) / float(PWM_MAX_DUTY)) * 100.0


def _duty_cmd_pct_1024(duty_cmd: int) -> float:
    # ESP32-S3 10-bit LEDC uses 2^10 = 1024 modulus; firmware maps duty_cmd=1023 to full-on DC.
    if duty_cmd == PWM_MAX_DUTY:
        return 100.0
    return (float(duty_cmd) / float(PWM_MODULUS_HW)) * 100.0


def _narrow_pulse_width_us(duty_cmd: int, period_us: float, modulus: int) -> float:
    if duty_cmd in (0, PWM_MAX_DUTY):
        return 0.0
    ticks = min(duty_cmd, modulus - duty_cmd)
    return (float(ticks) / float(modulus)) * period_us


def _sample_sd(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    vals = [float(v) for v in values]
    if len(set(vals)) <= 1:
        return 0.0
    mean = math.fsum(vals) / float(len(vals))
    return math.sqrt(math.fsum((v - mean) ** 2 for v in vals) / float(len(vals) - 1))


def _pearson_corr(x: Sequence[float], y: Sequence[float]) -> float | None:
    if len(x) != len(y) or len(x) < 2:
        return None
    mx = math.fsum(x) / float(len(x))
    my = math.fsum(y) / float(len(y))
    sxx = math.fsum((a - mx) ** 2 for a in x)
    syy = math.fsum((b - my) ** 2 for b in y)
    if sxx == 0.0 or syy == 0.0:
        return None
    sxy = math.fsum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    return sxy / math.sqrt(sxx * syy)


def _acf_lags(values: Sequence[float], max_lag: int = 5) -> dict[str, float]:
    n = len(values)
    if n < 2:
        return {f"lag_{lag}": 0.0 for lag in range(1, max_lag + 1)}
    mean = math.fsum(values) / float(n)
    denom = math.fsum((v - mean) ** 2 for v in values)
    out: dict[str, float] = {}
    for lag in range(1, max_lag + 1):
        if denom == 0.0 or lag >= n:
            out[f"lag_{lag}"] = 0.0
        else:
            numer = math.fsum(
                (values[t] - mean) * (values[t - lag] - mean) for t in range(lag, n)
            )
            out[f"lag_{lag}"] = numer / denom
    return out


def _safe_lins_ccc(measured: Sequence[float], reference: Sequence[float]) -> dict[str, Any]:
    ref_sd = _sample_sd(reference)
    meas_sd = _sample_sd(measured)
    if ref_sd == 0.0:
        return {
            "value": None,
            "degenerate_constant_reference": True,
            "reference_sd_ddof1": 0.0,
            "measured_sd_ddof1": meas_sd,
            "reason": (
                "Reference duty_cmd_pct has zero variance (constant setpoint); "
                "Lin's CCC is degenerate and omitted."
            ),
        }
    return {
        "value": lins_ccc(measured, reference),
        "degenerate_constant_reference": False,
        "reference_sd_ddof1": ref_sd,
        "measured_sd_ddof1": meas_sd,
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
    """Exact P(X <= k | X ~ Binomial(n, p)) computed in log space."""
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
    """Exact P(X >= k | X ~ Binomial(n, p)) computed in log space."""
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
    """Exact two-sided (1 - alpha) Clopper-Pearson binomial proportion CI."""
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
        "estimate": x / float(n),
        "lower": lower,
        "upper": upper,
        "confidence": 1.0 - alpha,
    }


def wilson_score_ci(x: int, n: int, alpha: float = ALPHA) -> dict[str, float]:
    """Two-sided (1 - alpha) Wilson score binomial proportion CI (1927)."""
    if n <= 0 or not (0 <= x <= n):
        raise ValueError(f"Invalid binomial count x={x}, n={n}")
    if not (0.0 < alpha < 1.0):
        raise ValueError(f"alpha must lie in (0, 1), got {alpha}")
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


def _quantile(values: Sequence[float], q: float) -> float:
    if not values:
        raise ValueError("values must be non-empty")
    s = sorted(float(v) for v in values)
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return s[lo] + (pos - lo) * (s[hi] - s[lo])


def _summary_stats(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        raise ValueError("values must be non-empty")
    n = len(values)
    vals = [float(v) for v in values]
    mean = math.fsum(vals) / float(n)
    sd = _sample_sd(vals)
    return {
        "n": n,
        "mean": mean,
        "sd_ddof1": sd,
        "min": min(vals),
        "q25": _quantile(vals, 0.25),
        "median": _quantile(vals, 0.50),
        "q75": _quantile(vals, 0.75),
        "p95": _quantile(vals, 0.95),
        "p99": _quantile(vals, 0.99),
        "max": max(vals),
    }


def _decimal_places(val: float) -> int:
    text = f"{val:.10f}".rstrip("0")
    if "." not in text:
        return 0
    return len(text.split(".")[1])


def _quantization_diagnostics(duty_caps: Sequence[float]) -> dict[str, Any]:
    vals = [float(v) for v in duty_caps]
    max_dec = max(_decimal_places(v) for v in vals)
    all_mult_0p1 = all(math.isclose(v * 10.0, round(v * 10.0), abs_tol=1e-9) for v in vals)
    n_mult_0p1 = sum(1 for v in vals if math.isclose(v * 10.0, round(v * 10.0), abs_tol=1e-9))
    n_mult_0p01 = sum(1 for v in vals if math.isclose(v * 100.0, round(v * 100.0), abs_tol=1e-9))
    uniq = sorted(set(vals))
    diffs = [round(uniq[i + 1] - uniq[i], 6) for i in range(len(uniq) - 1) if uniq[i + 1] > uniq[i]]
    return {
        "n_values": len(vals),
        "n_unique": len(uniq),
        "max_decimal_places_in_json": max_dec,
        "all_multiples_of_0p1_pp": all_mult_0p1,
        "count_multiples_of_0p1_pp": n_mult_0p1,
        "count_multiples_of_0p01_pp": n_mult_0p01,
        "min_nonzero_unique_gap_pp": min(diffs) if diffs else None,
        "pwm_10bit_1023_step_pp": PWM_STEP_1023_PP,
        "pwm_10bit_1024_step_pp": PWM_STEP_1024_PP,
        "timer_1us_over_1000us_single_cycle_pp": 0.1,
        "timer_1us_over_10000us_10cycle_pp": 0.01,
    }


def _passing_bablok_tie_diagnostics(x: Sequence[float], y: Sequence[float]) -> dict[str, Any]:
    if len(x) != len(y) or len(x) < 2:
        raise ValueError("x and y must have identical length >= 2")
    n = len(x)
    total_pairs = n * (n - 1) // 2
    x_ties = 0
    y_ties = 0
    both_ties = 0
    vertical_inf = 0
    horizontal_zero = 0
    slope_neg_one = 0
    distinct_finite_nonzero: set[float] = set()
    for i in range(n):
        for j in range(i + 1, n):
            dx = x[j] - x[i]
            dy = y[j] - y[i]
            tx = math.isclose(dx, 0.0, abs_tol=1e-12)
            ty = math.isclose(dy, 0.0, abs_tol=1e-12)
            if tx:
                x_ties += 1
            if ty:
                y_ties += 1
            if tx and ty:
                both_ties += 1
            elif tx and not ty:
                vertical_inf += 1
            elif not tx and ty:
                horizontal_zero += 1
            else:
                slope = dy / dx
                if math.isclose(slope, -1.0, abs_tol=1e-12):
                    slope_neg_one += 1
                distinct_finite_nonzero.add(round(slope, 8))
    return {
        "n_points": n,
        "total_pairs": total_pairs,
        "x_tie_pairs": x_ties,
        "x_tie_fraction": x_ties / float(total_pairs),
        "y_tie_pairs": y_ties,
        "y_tie_fraction": y_ties / float(total_pairs),
        "both_tie_pairs_indeterminate_0_over_0": both_ties,
        "vertical_pairs_infinite_slope": vertical_inf,
        "horizontal_pairs_zero_slope": horizontal_zero,
        "slope_neg_one_pairs": slope_neg_one,
        "distinct_finite_nonzero_slopes": len(distinct_finite_nonzero),
        "degenerate_pair_fraction": (both_ties + vertical_inf + horizontal_zero) / float(total_pairs),
        "recommendation": (
            "Avoid classical Passing-Bablok slope/intercept CIs on discrete repeated grid steps "
            "with heavy x/y ties; rely on Bland-Altman LoA, Lin's CCC, and direct residual summaries."
        ),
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
    precision = tp / float(tp + fp) if (tp + fp) > 0 else None
    recall = tp / float(n_fault) if n_fault > 0 else None
    specificity = tn / float(n_clean) if n_clean > 0 else None
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision is not None and recall is not None and (precision + recall) > 0.0)
        else 0.0
    )
    far_per_1000 = (fp / float(n_clean)) * 1000.0 if n_clean > 0 else None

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
        yt_traces = [[int(r["mode"]) != 0 for r in trace] for trace in step_traces]
        yp_traces = [[int(r["step_fault_flag"]) != 0 for r in trace] for trace in step_traces]
        out["trace_metrics_via_dual_board_v2"] = fault_detection_metrics(
            [flag for seq in yt_traces for flag in seq],
            [flag for seq in yp_traces for flag in seq],
            step_minutes=5.0,
        )
        from hil_study.subtle_faults import compute_detection_metrics

        out["per_session_episode_metrics"] = compute_detection_metrics(
            yt_traces,
            yp_traces,
            step_minutes=5.0,
        )
    return out


def _channel_ablation(records: Sequence[dict[str, Any]], *, label: str) -> dict[str, Any]:
    a = b = c = d = 0
    for rec in records:
        full_det = int(rec["step_fault_flag"]) != 0
        cmd_pct = _duty_cmd_pct_1023(int(rec["duty_cmd"]))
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


def _residual_stats(residuals: Sequence[float], ref_pcts: Sequence[float], cap_pcts: Sequence[float]) -> dict[str, Any]:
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


def _metrology_summary(
    records: Sequence[dict[str, Any]],
    *,
    label: str,
    keep_residuals: bool = False,
) -> dict[str, Any]:
    duty_cmds = [int(r["duty_cmd"]) for r in records]
    cmd_pcts_1023 = [_duty_cmd_pct_1023(d) for d in duty_cmds]
    cmd_pcts_1024 = [_duty_cmd_pct_1024(d) for d in duty_cmds]
    cap_pcts = [float(r["duty_cap"]) for r in records]
    res_1023 = [cap - cmd for cap, cmd in zip(cap_pcts, cmd_pcts_1023, strict=True)]
    res_1024 = [cap - cmd for cap, cmd in zip(cap_pcts, cmd_pcts_1024, strict=True)]

    stats_1023 = _residual_stats(res_1023, cmd_pcts_1023, cap_pcts)
    stats_1024 = _residual_stats(res_1024, cmd_pcts_1024, cap_pcts)

    n = len(res_1023)
    u_a_step = stats_1023["sd_sA_pp_ddof1"]
    u_a_mean = stats_1023["sem_pp"]
    u_a_step_1024 = stats_1024["sd_sA_pp_ddof1"]
    u_b_pwm_1023 = PWM_STEP_1023_PP / math.sqrt(12.0)
    u_b_pwm_1024 = PWM_STEP_1024_PP / math.sqrt(12.0)
    u_b_cap_single_cycle = 0.1 / math.sqrt(12.0)
    u_b_cap_10cycle = 0.01 / math.sqrt(12.0)
    u_c_step_1023 = math.sqrt(u_a_step**2 + u_b_pwm_1023**2)
    u_c_step_1023_plus_10cyc = math.sqrt(u_a_step**2 + u_b_pwm_1023**2 + u_b_cap_10cycle**2)
    u_c_step_1024 = math.sqrt(u_a_step_1024**2 + u_b_pwm_1024**2)

    out: dict[str, Any] = {
        "label": label,
        "n": n,
        "residual_definition_1023": "r_1023 = duty_cap - (duty_cmd * 100.0 / 1023.0)",
        "residual_definition_1024": (
            "r_1024 = duty_cap - (100.0 if duty_cmd == 1023 else duty_cmd * 100.0 / 1024.0)"
        ),
        "duty_cmd_min": min(duty_cmds),
        "duty_cmd_max": max(duty_cmds),
        "duty_cmd_pct_1023_min": min(cmd_pcts_1023),
        "duty_cmd_pct_1023_max": max(cmd_pcts_1023),
        "duty_cmd_pct_1024_min": min(cmd_pcts_1024),
        "duty_cmd_pct_1024_max": max(cmd_pcts_1024),
        "duty_cap_pct_min": min(cap_pcts),
        "duty_cap_pct_max": max(cap_pcts),
        "mean_bias_pp": stats_1023["mean_bias_pp"],
        "sd_sA_pp_ddof1": stats_1023["sd_sA_pp_ddof1"],
        "sem_pp": stats_1023["sem_pp"],
        "min_residual_pp": stats_1023["min_residual_pp"],
        "max_residual_pp": stats_1023["max_residual_pp"],
        "max_abs_residual_pp": stats_1023["max_abs_residual_pp"],
        "mae_pp": stats_1023["mae_pp"],
        "rmse_pp": stats_1023["rmse_pp"],
        "bland_altman": stats_1023["bland_altman"],
        "lins_ccc": stats_1023["lins_ccc"],
        "vs_hw_modulus_1024": stats_1024,
        "quantization": _quantization_diagnostics(cap_pcts),
        "u_gum_digital_only_budget": {
            "u_A_repeatability_step_1023_pp": u_a_step,
            "u_A_repeatability_step_1024_pp": u_a_step_1024,
            "u_A_repeatability_mean_1023_pp": u_a_mean,
            "u_B_pwm_1023_pp": u_b_pwm_1023,
            "u_B_pwm_1024_pp": u_b_pwm_1024,
            "u_B_capture_1us_over_1000us_rect_pp": u_b_cap_single_cycle,
            "u_B_capture_1us_over_10000us_rect_pp": u_b_cap_10cycle,
            "u_c_step_sA_plus_pwm_1023_pp": u_c_step_1023,
            "U_GUM_k2_step_sA_plus_pwm_1023_pp": 2.0 * u_c_step_1023,
            "u_c_step_sA_plus_pwm_1023_plus_10cyc_pp": u_c_step_1023_plus_10cyc,
            "U_GUM_k2_step_sA_plus_pwm_1023_plus_10cyc_pp": 2.0 * u_c_step_1023_plus_10cyc,
            "u_c_step_sA_plus_pwm_1024_pp": u_c_step_1024,
            "U_GUM_k2_step_sA_plus_pwm_1024_pp": 2.0 * u_c_step_1024,
            "caveats": [
                "(a) clean_40 s_A mixes a non-stationary PD+IOB ramp (d=102->75->76) with quantization scatter.",
                "(b) arm=3 sweep s_A is deterministic /1024 vs /1023 modulus bias (SD=0 across repeated grid points).",
                "(c) Adding u_B_pwm in quadrature with empirical s_A double-counts quantization (not a formal variance decomposition).",
                "(d) Stationary low_10pct, mid_50pct, and high_90pct s_A values measure true fixed-setpoint digital repeatability.",
                "(e) mean_bias is uncorrected and excludes unmeasured R_prot, V_3V3_B1 supply rail, and analog RC/ADS1115 terms.",
            ],
        },
    }
    if keep_residuals:
        out["_residuals_1023"] = res_1023
        out["_residuals_1024"] = res_1024
    return out


def _zero_failure_bounds_table(counts: Sequence[tuple[str, int, str]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, n, scope_note in counts:
        cp_upper = exact_zero_numerator_upper(n, ALPHA)
        av_upper = anytime_valid_zero_failure_upper(n, ALPHA, prior_a=1.0, prior_b=1.0)
        wilks_content = wilks_zero_violation_content(n, confidence=1.0 - ALPHA)
        rot = rule_of_three_upper(n)
        out[name] = {
            "failures": 0,
            "n": n,
            "alpha": ALPHA,
            "scope_note": scope_note,
            "clopper_pearson_one_sided_95_upper": cp_upper,
            "anytime_valid_beta11_95_upper": av_upper,
            "wilks_95_population_content_lower": wilks_content,
            "rule_of_three_approx": rot,
            "identity_check_wilks_plus_cp": wilks_content + cp_upper,
        }
    return out


def _autocorr_block(residuals: Sequence[float], *, label: str, regime_note: str) -> dict[str, Any]:
    n = len(residuals)
    rho1_raw = lag1_autocorrelation(residuals)
    rho1_mp = lag1_autocorr_marriott_pope(residuals)
    n_eff_raw = effective_sample_size_ar1(n, rho1_raw)
    n_eff_mp = effective_sample_size_ar1(n, rho1_mp)
    cusum_ref = cusum_two_sided(
        residuals,
        sigma0=_sample_sd(residuals),
        k=0.5,
        h=5.0,
        sigma0_floor=0.25,
        steps_per_24h=288,
        reset_on_alarm=True,
    )
    return {
        "label": label,
        "regime_note": regime_note,
        "n": n,
        "mean_pp": math.fsum(residuals) / float(n),
        "sd_ddof1_pp": _sample_sd(residuals),
        "lag1_autocorrelation_raw": rho1_raw,
        "lag1_autocorr_marriott_pope": rho1_mp,
        "lag1_autocorr_ols_detrended": cusum_ref.rho1_detrended,
        "linear_trend_slope_pp_per_step": cusum_ref.linear_trend_slope,
        "linear_trend_r2": cusum_ref.linear_trend_r2,
        "linear_trend_warning": cusum_ref.linear_trend_warning,
        "ar1_warning_abs_rho1_det_ge_0p10": cusum_ref.ar1_warning,
        "acf_lags_1_to_5": _acf_lags(residuals, max_lag=5),
        "effective_sample_size_ar1_raw": n_eff_raw,
        "effective_sample_size_ar1_marriott_pope": n_eff_mp,
        "zero_num_95_cp_upper_naive": exact_zero_numerator_upper(n, ALPHA),
        "zero_num_95_cp_upper_eff_raw": exact_zero_numerator_upper_eff(n_eff_raw, ALPHA),
        "zero_num_95_cp_upper_eff_marriott_pope": exact_zero_numerator_upper_eff(n_eff_mp, ALPHA),
    }


def _cusum_summary(
    residuals: Sequence[float],
    sigma0: float,
    *,
    k: float,
    h: float,
    sigma0_floor: float,
    series_kind: str,
) -> dict[str, Any]:
    res = cusum_two_sided(
        residuals,
        sigma0=sigma0,
        k=k,
        h=h,
        sigma0_floor=sigma0_floor,
        steps_per_24h=288,
        reset_on_alarm=True,
    )
    return {
        "series_kind": series_kind,
        "k": res.k,
        "h": res.h,
        "sigma0_input_pp": sigma0,
        "sigma0_floor_pp": sigma0_floor,
        "sigma0_effective_pp": res.sigma0_effective,
        "empirical_sA_over_floor_ratio": sigma0 / sigma0_floor if sigma0_floor > 0.0 else None,
        "reset_on_alarm": res.reset_on_alarm,
        "clean_step_count": res.clean_step_count,
        "max_s_pos": max(res.s_pos),
        "max_s_neg": max(res.s_neg),
        "alarm_indices": list(res.alarm_indices),
        "episode_start_indices": list(res.episode_start_indices),
        "first_alarm_index": res.first_alarm_index,
        "n_alarms": len(res.alarm_indices),
        "episode_far_per_1000": res.episode_far_per_1000,
        "episode_far_per_24h": res.episode_far_per_24h,
        "step_exceedance_per_1000": res.step_exceedance_per_1000,
        "rho1": res.rho1,
        "rho1_detrended": res.rho1_detrended,
        "ar1_warning": res.ar1_warning,
        "linear_trend_slope_pp_per_step": res.linear_trend_slope,
        "linear_trend_r2": res.linear_trend_r2,
        "linear_trend_warning": res.linear_trend_warning,
        "input_data_status": "BENCH_EXECUTED",
        "helper_module": "hil_study.fault_free_frontier.cusum_two_sided",
    }


def _cusum_suite_with_prewhitening(residuals: Sequence[float], *, label: str) -> dict[str, Any]:
    s_a = _sample_sd(residuals)
    raw_primary = _cusum_summary(
        residuals, sigma0=s_a, k=0.5, h=5.0, sigma0_floor=0.25, series_kind="raw"
    )
    raw_h4 = _cusum_summary(
        residuals, sigma0=s_a, k=0.5, h=4.0, sigma0_floor=0.25, series_kind="raw"
    )
    raw_unfloored = _cusum_summary(
        residuals, sigma0=s_a, k=0.5, h=5.0, sigma0_floor=1e-6, series_kind="raw"
    )
    rho1_det = float(raw_primary["rho1_detrended"])
    suite: dict[str, Any] = {
        "label": label,
        "n_raw": len(residuals),
        "s_A_ddof1_pp": s_a,
        "locked_k0p5_h5p0_floor0p25": raw_primary,
        "sensitivity_k0p5_h4p0_floor0p25": raw_h4,
        "sensitivity_unfloored_k0p5_h5p0_floor1e6": raw_unfloored,
    }
    if abs(rho1_det) >= AR1_PREWHITEN_THRESHOLD:
        e_vals = [residuals[t] - rho1_det * residuals[t - 1] for t in range(1, len(residuals))]
        s_e = _sample_sd(e_vals)
        sigma_theory = s_a * math.sqrt(max(0.0, 1.0 - rho1_det * rho1_det))
        suite["prewhitened_ar1_sensitivity"] = {
            "triggered": True,
            "rule": "e_t = r_t - rho1_det * r_{t-1} for t >= 1 whenever |rho1_det| >= 0.10 (Addendum section 2.5)",
            "rho1_det_used": rho1_det,
            "n_residuals": len(e_vals),
            "mean_e_pp": math.fsum(e_vals) / float(len(e_vals)),
            "sd_e_ddof1_pp": s_e,
            "theoretical_ar1_sd_sqrt_1_minus_rho2_pp": sigma_theory,
            "rho1_of_e": lag1_autocorrelation(e_vals),
            "locked_k0p5_h5p0_floor0p25": _cusum_summary(
                e_vals,
                sigma0=s_e,
                k=0.5,
                h=5.0,
                sigma0_floor=0.25,
                series_kind="prewhitened_ar1",
            ),
            "sensitivity_k0p5_h4p0_floor0p25": _cusum_summary(
                e_vals,
                sigma0=s_e,
                k=0.5,
                h=4.0,
                sigma0_floor=0.25,
                series_kind="prewhitened_ar1",
            ),
            "sensitivity_unfloored_k0p5_h5p0_floor1e6": _cusum_summary(
                e_vals,
                sigma0=s_e,
                k=0.5,
                h=5.0,
                sigma0_floor=1e-6,
                series_kind="prewhitened_ar1",
            ),
        }
    else:
        suite["prewhitened_ar1_sensitivity"] = {
            "triggered": False,
            "rule": "e_t = r_t - rho1_det * r_{t-1} for t >= 1 whenever |rho1_det| >= 0.10 (Addendum section 2.5)",
            "rho1_det_observed": rho1_det,
            "reason": "|rho1_det| < 0.10; AR(1) pre-whitening not triggered.",
            "locked_k0p5_h5p0_floor0p25": None,
            "sensitivity_k0p5_h4p0_floor0p25": None,
            "sensitivity_unfloored_k0p5_h5p0_floor1e6": None,
        }
    return suite


def _classify_probe_case(rec: dict[str, Any]) -> tuple[str, str]:
    label = str(rec["label"])
    mode = int(rec["mode"])
    duty_cmd = int(rec["duty_cmd"])
    edges = int(rec["edges"])
    guard_mode = str(rec["guard_mode"])
    flag = int(rec["step_fault_flag"])
    if mode == 0:
        if "near_" in label:
            w1023 = _narrow_pulse_width_us(duty_cmd, 1000.0, PWM_MAX_DUTY)
            w1024 = _narrow_pulse_width_us(duty_cmd, 1000.0, PWM_MODULUS_HW)
            return (
                "clean_near_rail",
                (
                    f"Clean near-rail pulse ({w1023:.3f} us on /1023, {w1024:.3f} us on /1024 at 1 kHz) "
                    f"under {guard_mode}; captured edges={edges} vs ~20 expected (period_us={rec['period_us']})."
                ),
            )
        if "exact_" in label:
            return ("clean_exact_rail", f"Clean DC rail ({duty_cmd}/1023) verified via {guard_mode}.")
        return ("clean_interior", "Clean interior 1 kHz PWM case.")

    if flag != 0:
        return (
            "detected_fault",
            f"Detected via flag={flag} ({', '.join(_decode_fault_bits(flag))}) in {guard_mode}.",
        )

    if duty_cmd in (0, PWM_MAX_DUTY):
        if mode in (1, 2):
            return (
                "rail_indistinguishable_exact",
                "Fault forces the exact same DC level as the commanded rail; physically unobservable from pin voltage/edges.",
            )
        return (
            "dc_carrier_undefined_mode3",
            "2 kHz frequency glitch applied to a 0%/100% DC rail has zero transitions; frequency fault is physically undefined on DC.",
        )

    if mode in (1, 2):
        return (
            "near_rail_indistinguishable_majority",
            f"Near-rail command ({duty_cmd}/1023) under {guard_mode} matches the majority DC level of stuck-rail mode={mode} within 5.0 pp duty tolerance.",
        )

    w1023 = _narrow_pulse_width_us(duty_cmd, 500.0, PWM_MAX_DUTY)
    w1024 = _narrow_pulse_width_us(duty_cmd, 500.0, PWM_MODULUS_HW)
    return (
        "near_rail_edge_aliasing_mode3",
        (
            f"2 kHz narrow pulse/notch ({w1023:.3f} us on /1023, {w1024:.3f} us on /1024) "
            f"yielded edges={edges} vs ~40 expected (period_us={rec['period_us']}), consistent with edge-ISR turnaround aliasing, "
            f"while {guard_mode} skips frequency/edge checks and |duty_cap - duty_cmd_pct| stays < 5.0 pp."
        ),
    )


def _probe_case_row(rec: dict[str, Any]) -> dict[str, Any]:
    mode = int(rec["mode"])
    duty_cmd = int(rec["duty_cmd"])
    cmd_pct_1023 = _duty_cmd_pct_1023(duty_cmd)
    cmd_pct_1024 = _duty_cmd_pct_1024(duty_cmd)
    duty_cap = float(rec["duty_cap"])
    flag = int(rec["step_fault_flag"])
    detected = flag != 0
    truth = mode != 0
    if truth and detected:
        outcome = "TP"
    elif not truth and detected:
        outcome = "FP"
    elif truth and not detected:
        outcome = "FN"
    else:
        outcome = "TN"
    window_us = int(rec["window_us"])
    if mode in (1, 2) or duty_cmd in (0, PWM_MAX_DUTY):
        expected_edges = 0.0
        pulse_width_1023 = 0.0
        pulse_width_1024 = 0.0
    else:
        period_nom_us = 500.0 if mode == 3 else 1000.0
        expected_edges = 2.0 * (float(window_us) / period_nom_us)
        pulse_width_1023 = _narrow_pulse_width_us(duty_cmd, period_nom_us, PWM_MAX_DUTY)
        pulse_width_1024 = _narrow_pulse_width_us(duty_cmd, period_nom_us, PWM_MODULUS_HW)
    category, explanation = _classify_probe_case(rec)
    return {
        "label": rec["label"],
        "step": int(rec["step"]),
        "mode": mode,
        "u_cmd": float(rec["u_cmd"]),
        "u_drive": float(rec["u_drive"]),
        "u_eff": float(rec["u_eff"]),
        "duty_cmd": duty_cmd,
        "duty_cmd_pct_1023": cmd_pct_1023,
        "duty_cmd_pct_1024": cmd_pct_1024,
        "duty_cap": duty_cap,
        "abs_duty_err_1023_pp": abs(duty_cap - cmd_pct_1023),
        "abs_duty_err_1024_pp": abs(duty_cap - cmd_pct_1024),
        "edges": int(rec["edges"]),
        "expected_edges_approx": expected_edges,
        "narrow_pulse_width_us_1023": pulse_width_1023,
        "narrow_pulse_width_us_1024": pulse_width_1024,
        "window_us": window_us,
        "period_us": float(rec["period_us"]),
        "latency_us": int(rec["latency_us"]),
        "step_fault_flag": flag,
        "fault_bits": _decode_fault_bits(flag),
        "guard_mode": rec["guard_mode"],
        "guard_fault": rec["guard_fault"],
        "session_fault_latched": bool(rec["session_fault_latched"]),
        "detected": detected,
        "outcome": outcome,
        "physical_category": category,
        "explanation": explanation,
    }


def _build_aliasing_cliff_analysis(
    cliff_duties: Sequence[int],
    cliff_records: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    target_mismatches = [
        {
            "rep": int(r["rep"]),
            "mode": int(r["mode"]),
            "target_duty_cmd": int(r["target_duty_cmd"]),
            "duty_cmd": int(r["duty_cmd"]),
        }
        for r in cliff_records
        if int(r["target_duty_cmd"]) != int(r["duty_cmd"])
    ]
    rows: list[dict[str, Any]] = []
    by_mode: dict[str, list[dict[str, Any]]] = {"mode_0": [], "mode_3": []}

    for mode in (0, 3):
        period_nom_us = 1000.0 if mode == 0 else 500.0
        expected_edges = 20 if mode == 0 else 40
        for d_target in sorted(int(d) for d in cliff_duties):
            grp = sorted(
                (r for r in cliff_records if int(r["mode"]) == mode and int(r["target_duty_cmd"]) == d_target),
                key=lambda x: int(x["rep"]),
            )
            is_dc = d_target in (0, PWM_MAX_DUTY)
            w_1024 = 0.0 if is_dc else _narrow_pulse_width_us(d_target, period_nom_us, PWM_MODULUS_HW)
            w_1023 = 0.0 if is_dc else _narrow_pulse_width_us(d_target, period_nom_us, PWM_MAX_DUTY)
            edges_list = [int(r["edges"]) for r in grp]
            periods_list = [float(r["period_us"]) for r in grp]
            caps_list = [float(r["duty_cap"]) for r in grp]
            flags_list = [int(r["step_fault_flag"]) for r in grp]
            gf_list = [str(r["guard_fault"]) for r in grp]
            gm_list = [str(r["guard_mode"]) for r in grp]
            det_count = sum(1 for fl in flags_list if fl != 0)
            if is_dc:
                edge_status = "dc_exact"
            elif all(e == expected_edges // 2 for e in edges_list):
                edge_status = "aliased_half_edges"
            elif all(e >= expected_edges for e in edges_list):
                edge_status = "resolved_full_edges" if all(e == expected_edges for e in edges_list) else "resolved_with_extra_boundary_edge"
            else:
                edge_status = "metastable_partial_edges"
            row = {
                "mode": mode,
                "carrier_period_us": period_nom_us,
                "duty_cmd": d_target,
                "is_exact_dc": is_dc,
                "narrow_ticks_1024": 0 if is_dc else min(d_target, PWM_MODULUS_HW - d_target),
                "w_us_1024": w_1024,
                "w_us_1024_label": "DC" if is_dc else f"{w_1024:.3f} us",
                "w_us_1023": w_1023,
                "expected_edges_10ms": 0 if is_dc else expected_edges,
                "n_repeats": len(grp),
                "edges_by_rep": edges_list,
                "period_us_by_rep": periods_list,
                "duty_cap_by_rep": caps_list,
                "step_fault_flag_by_rep": flags_list,
                "guard_fault_by_rep": gf_list,
                "guard_mode_by_rep": gm_list,
                "guard_mode_unique": sorted(set(gm_list)),
                "detected_count": det_count,
                "detection_rate": det_count / float(len(grp)) if grp else 0.0,
                "edge_status": edge_status,
            }
            rows.append(row)
            by_mode[f"mode_{mode}"].append(row)

    def _cliff_bounds(mode_rows: list[dict[str, Any]], *, predicate_key: str) -> dict[str, Any]:
        low_rows = [r for r in mode_rows if not r["is_exact_dc"] and r["duty_cmd"] < 512]
        high_rows = [r for r in mode_rows if not r["is_exact_dc"] and r["duty_cmd"] > 512]

        def _is_active(row: dict[str, Any]) -> bool:
            if predicate_key == "detected":
                return row["detection_rate"] == 1.0
            return row["edge_status"] in ("resolved_full_edges", "resolved_with_extra_boundary_edge")

        low_silent = [r for r in low_rows if not _is_active(r)]
        low_active = [r for r in low_rows if _is_active(r)]
        high_active = [r for r in high_rows if _is_active(r)]
        high_silent = [r for r in high_rows if not _is_active(r)]
        metastable = [r for r in mode_rows if r["edge_status"] == "metastable_partial_edges"]
        extra_edge = [r for r in mode_rows if r["edge_status"] == "resolved_with_extra_boundary_edge"]
        return {
            "low_side_last_silent": low_silent[-1] if low_silent else None,
            "low_side_first_active": low_active[0] if low_active else None,
            "high_side_last_active": high_active[-1] if high_active else None,
            "high_side_first_silent": high_silent[0] if high_silent else None,
            "metastable_transition_points": [
                {
                    "duty_cmd": r["duty_cmd"],
                    "w_us_1024": r["w_us_1024"],
                    "edges_by_rep": r["edges_by_rep"],
                    "period_us_by_rep": r["period_us_by_rep"],
                    "duty_cap_by_rep": r["duty_cap_by_rep"],
                    "step_fault_flag_by_rep": r["step_fault_flag_by_rep"],
                    "detection_rate": r["detection_rate"],
                }
                for r in metastable
            ],
            "extra_boundary_edge_points": [
                {
                    "duty_cmd": r["duty_cmd"],
                    "w_us_1024": r["w_us_1024"],
                    "edges_by_rep": r["edges_by_rep"],
                    "step_fault_flag_by_rep": r["step_fault_flag_by_rep"],
                }
                for r in extra_edge
            ],
        }

    m0_cliff = _cliff_bounds(by_mode["mode_0"], predicate_key="resolved")
    m3_cliff = _cliff_bounds(by_mode["mode_3"], predicate_key="detected")
    m3_edge_cliff = _cliff_bounds(by_mode["mode_3"], predicate_key="resolved")

    def _compact_pair(bound_dict: dict[str, Any]) -> dict[str, Any]:
        return {
            key: (
                {
                    "duty_cmd": val["duty_cmd"],
                    "w_us_1024": val["w_us_1024"],
                    "edges_by_rep": val["edges_by_rep"],
                    "detection_rate": val["detection_rate"],
                    "guard_mode_unique": val["guard_mode_unique"],
                }
                if isinstance(val, dict)
                else val
            )
            for key, val in bound_dict.items()
        }

    m3_non_dc = [r for r in cliff_records if int(r["mode"]) == 3 and int(r["duty_cmd"]) not in (0, PWM_MAX_DUTY)]
    m0_fp = sum(1 for r in cliff_records if int(r["mode"]) == 0 and int(r["step_fault_flag"]) != 0)
    m3_det = sum(1 for r in m3_non_dc if int(r["step_fault_flag"]) != 0)
    return {
        "n_steps_total": len(cliff_records),
        "n_duty_levels": len(cliff_duties),
        "duty_levels": sorted(int(d) for d in cliff_duties),
        "modes": [0, 3],
        "n_repeats_per_level_mode": 3,
        "target_vs_echoed_duty_cmd_mismatches": len(target_mismatches),
        "target_vs_echoed_mismatch_records": target_mismatches,
        "mode_0_false_alarms": m0_fp,
        "mode_3_non_dc_detected": m3_det,
        "mode_3_non_dc_total": len(m3_non_dc),
        "empirical_cliff_summary": {
            "mode_0_1khz_edge_resolution": _compact_pair(m0_cliff),
            "mode_3_2khz_fault_detection": _compact_pair(m3_cliff),
            "mode_3_2khz_clean_full_edge_resolution": _compact_pair(m3_edge_cliff),
            "physical_interpretation": (
                "Both 1 kHz (mode=0) and 2 kHz (mode=3) show the GPIO CHANGE-ISR turnaround cliff between "
                "~2.93 us (aliased to half edges, period_us=0.0) and ~3.91 us (clean full edges on /1024). "
                "At mode=3 d=1017 (7/1024 * 500 us = 3.418 us notch), partial/metastable capture occurs "
                "(edges=[30, 30, 29], period_us=[1000.11, 1000.0, 1187.38], duty_cap=[49.73, 49.67, 41.87], "
                "flag=[6, 6, 6]), whereas symmetric d=7 (7/1024 * 500 us = 3.418 us pulse) aliases cleanly "
                "to edges=20 (flag=0), indicating mild rising-vs-falling edge asymmetry near 3.42 us."
            ),
        },
        "table_by_mode_and_duty": rows,
    }


def _verify_bad_crc_response(raw_resp: str, expected_crc_errors: int) -> dict[str, Any]:
    payload_str = parse_line_frame(raw_resp)
    payload = json.loads(payload_str, parse_constant=_reject_json_const)
    ok = (
        payload.get("ok") is False
        and payload.get("err") == "bad_crc"
        and int(payload["crc_errors"]) == expected_crc_errors
        and int(payload["format_errors"]) == 0
        and int(payload["overflows"]) == 0
    )
    return {
        "pass": ok,
        "raw_response": raw_resp,
        "response_crc16_valid": True,
        "parsed_payload": payload,
        "expected_crc_errors": expected_crc_errors,
    }


def _verify_latch_sequence(
    latch_steps: Sequence[dict[str, Any]],
    post_reset_step: dict[str, Any],
    *,
    expected_modes: Sequence[int] = (2, 0, 0, 0),
    post_latch_reset_latched: bool | None = None,
) -> dict[str, Any]:
    flags = [int(s["step_fault_flag"]) for s in latch_steps]
    states = [bool(s["session_fault_latched"]) for s in latch_steps]
    modes = [int(s["mode"]) for s in latch_steps]
    ok = (
        modes == list(expected_modes)
        and flags == [7, 0, 0, 0]
        and states == [True, True, True, True]
        and int(post_reset_step["step_fault_flag"]) == 0
        and post_reset_step.get("session_fault_latched") is False
        and (post_latch_reset_latched is None or post_latch_reset_latched is False)
    )
    return {
        "pass": ok,
        "latch_sequence_modes": modes,
        "step_fault_flag": flags,
        "session_fault_latched": states,
        "post_latch_reset_latched": post_latch_reset_latched,
        "post_reset_step_fault_flag": int(post_reset_step["step_fault_flag"]),
        "post_reset_step_latched": post_reset_step.get("session_fault_latched"),
    }


def analyze_single_board_v2(data_dir: Path, *, strict_mtimes: bool = False) -> dict[str, Any]:
    present_files = sorted(p.name for p in data_dir.iterdir() if p.is_file())
    missing_files = sorted(set(ALL_RAW_FILES) - set(present_files))
    extra_files = sorted(set(present_files) - set(ALL_RAW_FILES))
    if missing_files:
        raise FileNotFoundError(f"Missing required bench files in {data_dir}: {missing_files}")

    jsonl_loaded: dict[str, list[dict[str, Any]]] = {}
    jsonl_meta: dict[str, dict[str, Any]] = {}
    for fname in ALL_JSONL_FILES:
        path = data_dir / fname
        records = _load_jsonl(path)
        if not records:
            raise ValueError(f"Empty JSONL file: {path}")
        prov_rows = [r for r in records if r.get("record_type") == "provenance"]
        step_rows = [r for r in records if r.get("record_type") == "step"]
        summ_rows = [r for r in records if r.get("record_type") == "summary"]
        if len(prov_rows) != 1 or len(summ_rows) != 1:
            raise ValueError(f"{fname}: expected 1 provenance and 1 summary record")
        if len(records) != len(prov_rows) + len(step_rows) + len(summ_rows):
            raise ValueError(f"{fname}: unexpected record_type encountered")
        jsonl_loaded[fname] = step_rows
        jsonl_meta[fname] = {
            "provenance_record": prov_rows[0],
            "summary_record": summ_rows[0],
            "file_bytes": path.stat().st_size,
            "file_sha256": _file_sha256(path),
            "file_mtime_utc": _iso_mtime_utc(path),
        }

    diag_path = data_dir / DIAGNOSTICS_FILE
    exp_path = data_dir / EXPANDED_DIAGNOSTICS_FILE
    diag = _load_json(diag_path)
    exp = _load_json(exp_path)

    # 1. Provenance integrity checks across all 13 files.
    fw_hashes: set[str] = set()
    macs: set[str] = set()
    chip_revs: set[int] = set()
    flash_sizes: set[int] = set()
    psram_sizes: set[int] = set()
    mtimes_utc: list[str] = []
    per_file_prov: dict[str, Any] = {}
    integrity_errors: list[str] = []

    if extra_files:
        integrity_errors.append(f"Unexpected extra files in raw directory: {extra_files}")

    for fname in ALL_JSONL_FILES:
        meta = jsonl_meta[fname]
        prov_rec = meta["provenance_record"]
        summ_rec = meta["summary_record"]
        steps = jsonl_loaded[fname]
        prov = prov_rec["provenance"]

        all_rows = [prov_rec, *steps, summ_rec]
        all_bench_true = all(r.get("bench_executed") is True for r in all_rows)
        all_status_bench = all(r.get("status_tag") == "BENCH_EXECUTED" for r in all_rows)
        all_transport_ok = all(r.get("transport_mode") == EXPECTED_TRANSPORT_MODE for r in all_rows)
        complete_ok = (
            summ_rec.get("complete") is True
            and summ_rec.get("steps_requested") == 40
            and summ_rec.get("steps_written") == 40
            and len(steps) == 40
            and summ_rec.get("error") is None
        )
        step_crc_counts = sorted({int(s["crc_errors"]) for s in steps})
        seeds = sorted({int(s["seed"]) for s in steps})
        if not all_bench_true:
            integrity_errors.append(f"{fname}: bench_executed not True on all records")
        if not all_status_bench:
            integrity_errors.append(f"{fname}: status_tag not BENCH_EXECUTED on all records")
        if not all_transport_ok:
            integrity_errors.append(f"{fname}: transport_mode mismatch")
        if not complete_ok:
            integrity_errors.append(f"{fname}: incomplete run or step count != 40")
        if prov_rec.get("selftest_pass") is not True:
            integrity_errors.append(f"{fname}: selftest_pass is not True")
        if step_crc_counts != [0]:
            integrity_errors.append(f"{fname}: unexpected crc_errors={step_crc_counts}")

        fw_hashes.add(str(prov["firmware_sha256"]))
        macs.add(str(prov["board_id"]).lower())
        flash_sizes.add(int(prov["flash_bytes"]))
        psram_sizes.add(int(prov["psram_bytes"]))
        mtimes_utc.append(str(meta["file_mtime_utc"]))

        per_file_prov[fname] = {
            "record_type": "jsonl_run",
            "file_bytes": meta["file_bytes"],
            "file_sha256": meta["file_sha256"],
            "file_mtime_utc": meta["file_mtime_utc"],
            "embedded_timestamp_utc": None,
            "bench_executed_all_records": all_bench_true,
            "status_tag_all_records": "BENCH_EXECUTED" if all_status_bench else "MISMATCH",
            "transport_mode": prov_rec.get("transport_mode"),
            "framing": prov_rec.get("framing"),
            "modes": prov_rec.get("modes"),
            "reset_between_modes": prov_rec.get("reset_between_modes"),
            "seeds": seeds,
            "overlaps_eval_seeds_v2": bool(set(seeds) & set(EVAL_SEEDS_V2)),
            "complete": summ_rec.get("complete"),
            "steps_requested": summ_rec.get("steps_requested"),
            "steps_written": summ_rec.get("steps_written"),
            "steps_loaded": len(steps),
            "error": summ_rec.get("error"),
            "mcu_arch": prov.get("mcu_arch"),
            "mac": str(prov["board_id"]).lower(),
            "chip_rev": None,
            "cpu_mhz": prov.get("cpu_mhz"),
            "flash_bytes": int(prov["flash_bytes"]),
            "psram_bytes": int(prov["psram_bytes"]),
            "firmware_sha256": str(prov["firmware_sha256"]),
            "reset_reason": prov.get("reset_reason"),
            "selftest_pass": prov_rec.get("selftest_pass"),
            "selftest_max_err_pct": float(prov_rec["selftest_max_err_pct"]),
            "crc_errors_unique": step_crc_counts,
            "analog_status_unique": sorted({str(s["analog_status"]) for s in steps}),
        }

    def _register_diag_json(fname: str, path: Path, obj: dict[str, Any], pre_crc_steps: Sequence[dict[str, Any]]) -> None:
        hello = obj["hello"]
        selftest = obj["selftest"]
        selftest_max_err = max(float(pt["err_pct"]) for pt in selftest["points"])
        crc_pre = sorted({int(s["crc_errors"]) for s in pre_crc_steps})
        mtime = _iso_mtime_utc(path)
        mtimes_utc.append(mtime)

        fw_hashes.add(str(hello["firmware_sha256"]))
        macs.add(str(hello["mac"]).lower())
        chip_revs.add(int(hello["chip_rev"]))
        flash_sizes.add(int(hello["flash_bytes"]))
        psram_sizes.add(int(hello["psram_bytes"]))

        if obj.get("bench_executed") is not True or obj.get("status_tag") != "BENCH_EXECUTED":
            integrity_errors.append(f"{fname}: missing BENCH_EXECUTED provenance")
        if hello.get("fw_schema") != EXPECTED_FW_SCHEMA:
            integrity_errors.append(f"{fname}: unexpected fw_schema={hello.get('fw_schema')}")
        if hello.get("transport_mode") != EXPECTED_TRANSPORT_MODE:
            integrity_errors.append(f"{fname}: unexpected transport_mode={hello.get('transport_mode')}")
        if selftest.get("pass") is not True:
            integrity_errors.append(f"{fname}: selftest pass is not True")
        if crc_pre != [0]:
            integrity_errors.append(f"{fname}: unexpected pre-CRC crc_errors={crc_pre}")

        per_file_prov[fname] = {
            "record_type": obj.get("record_type"),
            "file_bytes": path.stat().st_size,
            "file_sha256": _file_sha256(path),
            "file_mtime_utc": mtime,
            "embedded_timestamp_utc": obj.get("timestamp_utc"),
            "bench_executed": obj.get("bench_executed"),
            "status_tag": obj.get("status_tag"),
            "reset_method": obj.get("reset_method"),
            "hardware_setup": obj.get("hardware_setup"),
            "fw_schema": hello.get("fw_schema"),
            "transport_mode": hello.get("transport_mode"),
            "mcu_arch": hello.get("mcu_arch"),
            "mac": str(hello["mac"]).lower(),
            "chip_rev": int(hello["chip_rev"]),
            "cpu_mhz": hello.get("cpu_mhz"),
            "flash_bytes": int(hello["flash_bytes"]),
            "psram_bytes": int(hello["psram_bytes"]),
            "firmware_sha256": str(hello["firmware_sha256"]),
            "reset_reason_initial": hello.get("reset_reason"),
            "swarm_lib_version": hello.get("swarm_lib_version"),
            "swarm_lib_commit": hello.get("swarm_lib_commit"),
            "pins": hello.get("pins"),
            "pwm_hz": hello.get("pwm_hz"),
            "pwm_bits": hello.get("pwm_bits"),
            "guard_min_hz": hello.get("guard_min_hz"),
            "guard_max_hz": hello.get("guard_max_hz"),
            "edge_capture_enabled": hello.get("edge_capture_enabled"),
            "analog_path_enabled": hello.get("analog_path_enabled"),
            "analog_settle_us": hello.get("analog_settle_us"),
            "max_step": hello.get("max_step"),
            "selftest_pass": selftest.get("pass"),
            "selftest_max_err_pct": selftest_max_err,
            "crc_errors_pre_crc_test": crc_pre,
        }

    diag_pre_crc = [
        *diag["latch_steps"],
        diag["post_reset_step"],
        *diag["duty_sweep_steps"],
        *diag["observability_probe"],
    ]
    _register_diag_json(DIAGNOSTICS_FILE, diag_path, diag, diag_pre_crc)
    per_file_prov[DIAGNOSTICS_FILE]["crc_errors_after_bad_crc"] = int(
        diag["hello_after_crc_reject"]["crc_errors"]
    )
    per_file_prov[DIAGNOSTICS_FILE]["crc_errors_after_wdt_reboot"] = int(
        diag["hello_after_wdt"]["crc_errors"]
    )

    exp_stationary_steps = [
        s for key in STATIONARY_KEYS for s in exp["stationary_baselines"][key]["steps"]
    ]
    exp_probe_repeats = list(exp["probe_repeats"])
    exp_cliff_results = list(exp["aliasing_cliff_results"])
    exp_crc_latch_repeats = list(exp["crc_and_latch_repeats"])
    exp_crc_latch_steps = [
        s
        for item in exp_crc_latch_repeats
        for s in (*item["latch_steps"], item["post_reset_step"])
    ]
    exp_pre_crc = [
        *exp_stationary_steps,
        *exp_probe_repeats,
        *exp_cliff_results,
    ]
    _register_diag_json(EXPANDED_DIAGNOSTICS_FILE, exp_path, exp, exp_pre_crc)
    per_file_prov[EXPANDED_DIAGNOSTICS_FILE]["disjoint_seed_block"] = exp.get("disjoint_seed_block")
    exp_all_seeds = sorted(
        {
            *(int(exp["stationary_baselines"][k]["seed"]) for k in STATIONARY_KEYS),
            *(int(r["seed"]) for r in exp_probe_repeats),
            *(int(r["seed"]) for r in exp_cliff_results),
            *(int(item["seed"]) for item in exp_crc_latch_repeats),
        }
    )
    per_file_prov[EXPANDED_DIAGNOSTICS_FILE]["seeds_min_max"] = [min(exp_all_seeds), max(exp_all_seeds)]
    per_file_prov[EXPANDED_DIAGNOSTICS_FILE]["overlaps_eval_seeds_v2"] = bool(
        set(exp_all_seeds) & set(EVAL_SEEDS_V2)
    )
    per_file_prov[EXPANDED_DIAGNOSTICS_FILE]["crc_errors_in_repeat_steps"] = sorted(
        {int(s["crc_errors"]) for s in exp_crc_latch_steps}
    )

    if len(fw_hashes) != 1:
        integrity_errors.append(f"firmware_sha256 mismatch across files: {sorted(fw_hashes)}")
    if len(macs) != 1:
        integrity_errors.append(f"MAC mismatch across files: {sorted(macs)}")
    if len(flash_sizes) != 1 or len(psram_sizes) != 1:
        integrity_errors.append("flash_bytes or psram_bytes mismatch across files")
    if len(set(mtimes_utc)) != len(ALL_RAW_FILES):
        msg = (
            f"Expected {len(ALL_RAW_FILES)} distinct file UTC mtimes, got {len(set(mtimes_utc))}"
        )
        if strict_mtimes:
            integrity_errors.append(msg)
        else:
            # Fresh git clones and ZIP extractions share filesystem mtimes; preserve
            # the count in provenance_integrity without failing offline replay.
            print(f"[WARN] {msg} (pass --strict-mtimes to enforce)")

    # Check aliasing cliff target_duty_cmd vs echoed duty_cmd
    cliff_analysis = _build_aliasing_cliff_analysis(
        exp["aliasing_cliff_duties"],
        exp_cliff_results,
    )
    if cliff_analysis["target_vs_echoed_duty_cmd_mismatches"] != 0:
        integrity_errors.append(
            f"Aliasing cliff target_duty_cmd mismatch count={cliff_analysis['target_vs_echoed_duty_cmd_mismatches']}"
        )

    if integrity_errors:
        raise RuntimeError(f"Provenance integrity check FAILED: {integrity_errors}")

    # 2. Fault-detection metrics: 10-session (400-step) primary + 3-session (120-step) continuity subset.
    rep_traces_3 = [jsonl_loaded[f] for f in INITIAL_SWEEP_RUN_FILES]
    pooled_interior_120 = [rec for trace in rep_traces_3 for rec in trace]
    rep_traces_10 = [jsonl_loaded[f] for f in ALL_SWEEP_RUN_FILES]
    pooled_interior_400 = [rec for trace in rep_traces_10 for rec in trace]

    per_run_detection = {
        fname: _binary_detection_summary(jsonl_loaded[fname], label=fname, step_traces=[jsonl_loaded[fname]])
        for fname in ALL_SWEEP_RUN_FILES
    }
    pooled_120_detection = _binary_detection_summary(
        pooled_interior_120,
        label="pooled_interior_sweeps_rep01_to_rep03_120",
        step_traces=rep_traces_3,
    )
    pooled_400_detection = _binary_detection_summary(
        pooled_interior_400,
        label="pooled_interior_sweeps_rep01_to_rep10_400",
        step_traces=rep_traces_10,
    )

    def _by_mode_table(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
        table: dict[str, Any] = {}
        for m in (0, 1, 2, 3):
            recs_m = [r for r in records if int(r["mode"]) == m]
            n_m = len(recs_m)
            n_det = sum(1 for r in recs_m if int(r["step_fault_flag"]) != 0)
            n_miss = n_m - n_det
            flag_counts = {
                str(k): v for k, v in sorted(Counter(int(r["step_fault_flag"]) for r in recs_m).items())
            }
            entry: dict[str, Any] = {
                "mode": m,
                "n_steps": n_m,
                "n_detected": n_det,
                "n_not_detected": n_miss,
                "step_fault_flag_counts": flag_counts,
                "guard_fault_counts": dict(sorted(Counter(str(r["guard_fault"]) for r in recs_m).items())),
                "guard_mode_counts": dict(sorted(Counter(str(r["guard_mode"]) for r in recs_m).items())),
            }
            if m == 0:
                entry["far_per_1000_clean_steps"] = (n_det / float(n_m)) * 1000.0
                entry["specificity_cp_95_ci"] = clopper_pearson_two_sided_ci(n_miss, n_m, ALPHA)
                entry["specificity_wilson_95_ci"] = wilson_score_ci(n_miss, n_m, ALPHA)
                if n_det == 0:
                    entry["false_alarm_one_sided_95_cp_upper"] = exact_zero_numerator_upper(n_m, ALPHA)
                    entry["false_alarm_anytime_valid_beta11_95_upper"] = anytime_valid_zero_failure_upper(n_m, ALPHA)
                    entry["false_alarm_rule_of_three_upper"] = rule_of_three_upper(n_m)
            else:
                entry["recall"] = n_det / float(n_m)
                entry["recall_cp_95_ci"] = clopper_pearson_two_sided_ci(n_det, n_m, ALPHA)
                entry["recall_wilson_95_ci"] = wilson_score_ci(n_det, n_m, ALPHA)
                if n_miss == 0:
                    entry["missed_fault_one_sided_95_cp_upper"] = exact_zero_numerator_upper(n_m, ALPHA)
                    entry["missed_fault_anytime_valid_beta11_95_upper"] = anytime_valid_zero_failure_upper(n_m, ALPHA)
                    entry["missed_fault_rule_of_three_upper"] = rule_of_three_upper(n_m)
            table[f"mode_{m}"] = entry
        return table

    per_mode_120 = _by_mode_table(pooled_interior_120)
    per_mode_400 = _by_mode_table(pooled_interior_400)

    session_ok_10 = [
        all((int(r["step_fault_flag"]) != 0) == (int(r["mode"]) != 0) for r in jsonl_loaded[f])
        for f in ALL_SWEEP_RUN_FILES
    ]
    session_ok_3 = session_ok_10[:3]
    n_failed_10 = sum(1 for ok in session_ok_10 if not ok)
    n_failed_3 = sum(1 for ok in session_ok_3 if not ok)

    # 3. Adversarial observability probe: original 20 + 5 repeats = 120 cases (6 x 20)
    orig_probe_records = list(diag["observability_probe"])
    probe_all_120_records = [*orig_probe_records, *exp_probe_repeats]
    probe_table_20 = [_probe_case_row(r) for r in orig_probe_records]
    probe_misses_20 = [row for row in probe_table_20 if row["outcome"] == "FN"]

    rep_by_label: dict[str, list[dict[str, Any]]] = {}
    for rec in exp_probe_repeats:
        rep_by_label.setdefault(str(rec["label"]), []).append(rec)

    probe_consistency_6x20: list[dict[str, Any]] = []
    for orec in orig_probe_records:
        lbl = str(orec["label"])
        grp = [orec, *sorted(rep_by_label[lbl], key=lambda x: int(x["rep"]))]
        if len(grp) != 6:
            raise ValueError(f"Expected 6 total repeats for probe label {lbl!r}, got {len(grp)}")
        mode = int(orec["mode"])
        duty_cmd = int(orec["duty_cmd"])
        period_nom_us = 0.0 if (mode in (1, 2) or duty_cmd in (0, PWM_MAX_DUTY)) else (500.0 if mode == 3 else 1000.0)
        edges_vals = [int(r["edges"]) for r in grp]
        per_vals = [float(r["period_us"]) for r in grp]
        cap_vals = [float(r["duty_cap"]) for r in grp]
        flag_vals = [int(r["step_fault_flag"]) for r in grp]
        gf_vals = [str(r["guard_fault"]) for r in grp]
        gm_vals = [str(r["guard_mode"]) for r in grp]
        outcomes = [_probe_case_row(r)["outcome"] for r in grp]
        det_count = sum(1 for fl in flag_vals if fl != 0)
        all_identical = (
            len(set(edges_vals)) == 1
            and len(set(per_vals)) == 1
            and len(set(cap_vals)) == 1
            and len(set(flag_vals)) == 1
            and len(set(gf_vals)) == 1
            and len(set(gm_vals)) == 1
        )
        probe_consistency_6x20.append(
            {
                "label": lbl,
                "mode": mode,
                "duty_cmd": duty_cmd,
                "is_exact_dc": duty_cmd in (0, PWM_MAX_DUTY),
                "narrow_pulse_width_us_1023": (
                    0.0 if period_nom_us == 0.0 else _narrow_pulse_width_us(duty_cmd, period_nom_us, PWM_MAX_DUTY)
                ),
                "narrow_pulse_width_us_1024": (
                    0.0 if period_nom_us == 0.0 else _narrow_pulse_width_us(duty_cmd, period_nom_us, PWM_MODULUS_HW)
                ),
                "n_repeats": len(grp),
                "edges_min": min(edges_vals),
                "edges_max": max(edges_vals),
                "edges_unique": sorted(set(edges_vals)),
                "period_us_min": min(per_vals),
                "period_us_max": max(per_vals),
                "period_us_unique": sorted(set(per_vals)),
                "duty_cap_min": min(cap_vals),
                "duty_cap_max": max(cap_vals),
                "duty_cap_unique": sorted(set(cap_vals)),
                "step_fault_flag_min": min(flag_vals),
                "step_fault_flag_max": max(flag_vals),
                "step_fault_flag_unique": sorted(set(flag_vals)),
                "guard_fault_unique": sorted(set(gf_vals)),
                "guard_mode_unique": sorted(set(gm_vals)),
                "outcome_unique": sorted(set(outcomes)),
                "detected_count_of_6": det_count,
                "all_6_repeats_identical": all_identical,
            }
        )

    probe_summary_20 = _binary_detection_summary(orig_probe_records, label="adversarial_observability_probe_orig_20")
    probe_summary_120 = _binary_detection_summary(probe_all_120_records, label="adversarial_observability_probe_6x20_120")
    probe_excl_dc_18 = [
        r for r in orig_probe_records if not (int(r["duty_cmd"]) in (0, PWM_MAX_DUTY) and int(r["mode"]) == 3)
    ]
    probe_excl_exact_14 = [
        r for r in orig_probe_records if not (int(r["duty_cmd"]) in (0, PWM_MAX_DUTY) and int(r["mode"]) != 0)
    ]
    probe_excl_dc_108 = [
        r for r in probe_all_120_records if not (int(r["duty_cmd"]) in (0, PWM_MAX_DUTY) and int(r["mode"]) == 3)
    ]
    probe_excl_exact_84 = [
        r for r in probe_all_120_records if not (int(r["duty_cmd"]) in (0, PWM_MAX_DUTY) and int(r["mode"]) != 0)
    ]

    pooled_120_plus_probe20 = [*pooled_interior_120, *orig_probe_records]
    pooled_400_plus_probe20 = [*pooled_interior_400, *orig_probe_records]
    pooled_400_plus_probe120 = [*pooled_interior_400, *probe_all_120_records]

    # 4. Zero-failure bounds (alpha = 0.05)
    clean_baseline_steps = jsonl_loaded[CLEAN_BASELINE_FILE]
    sweep_steps = list(diag["duty_sweep_steps"])
    stationary_all_180 = exp_stationary_steps

    zero_counts: list[tuple[str, int, str]] = []
    if n_failed_3 == 0:
        zero_counts.append(
            (
                "interior_sessions_initial_0_of_3",
                3,
                "1 physical ESP32-S3 board; 1 post-flash boot + 2 RTS resets (continuity subset).",
            )
        )
    if n_failed_10 == 0:
        zero_counts.append(
            (
                "interior_sessions_expanded_0_of_10",
                10,
                "1 physical ESP32-S3 board; 1 post-flash boot + 9 automated RTS resets (NOT cold USB power cycles or multi-board).",
            )
        )
    zero_counts.extend(
        [
            ("interior_clean_mode0_0_of_100", len([r for r in pooled_interior_400 if int(r["mode"]) == 0]), "10 sessions x 10 clean steps (constant d=102)."),
            ("interior_mode1_0_of_100", len([r for r in pooled_interior_400 if int(r["mode"]) == 1]), "10 sessions x 10 stuck-low steps."),
            ("interior_mode2_0_of_100", len([r for r in pooled_interior_400 if int(r["mode"]) == 2]), "10 sessions x 10 stuck-high steps."),
            ("interior_mode3_0_of_100", len([r for r in pooled_interior_400 if int(r["mode"]) == 3]), "10 sessions x 10 2-kHz steps."),
            ("interior_all_faults_0_of_300", len([r for r in pooled_interior_400 if int(r["mode"]) != 0]), "10 sessions x 30 interior fault steps."),
            ("interior_all_faults_initial_0_of_90", len([r for r in pooled_interior_120 if int(r["mode"]) != 0]), "Initial 3 sessions x 30 interior fault steps (continuity subset)."),
            ("stationary_clean_low_10pct_0_of_60", len(exp["stationary_baselines"]["low_10pct"]["steps"]), "Fixed setpoint d=102, mode=0, seed=8101."),
            ("stationary_clean_mid_50pct_0_of_60", len(exp["stationary_baselines"]["mid_50pct"]["steps"]), "Fixed setpoint d=512, mode=0, seed=8102."),
            ("stationary_clean_high_90pct_0_of_60", len(exp["stationary_baselines"]["high_90pct"]["steps"]), "Fixed setpoint d=921, mode=0, seed=8103."),
            ("stationary_clean_pooled_0_of_180", len(stationary_all_180), "3 fixed setpoints x 60 steps (disjoint seeds 8101..8103)."),
            ("arm3_duty_sweep_0_of_39", len(sweep_steps), "13-point duty grid x 3 repeats (seeds 2010..2012)."),
            ("clean_baseline_ramp_0_of_40", len(clean_baseline_steps), "PD+IOB ramp d=102->75->76 (seed 2002); non-stationary."),
        ]
    )
    # Verify actual zero failures for every entry before calling the zero-failure bounds table
    if sum(1 for r in pooled_interior_400 if (int(r["step_fault_flag"]) != 0) != (int(r["mode"]) != 0)) != 0:
        raise RuntimeError("Non-zero error found in pooled_interior_400; cannot emit zero-failure bounds")
    if sum(1 for r in stationary_all_180 if int(r["step_fault_flag"]) != 0) != 0:
        raise RuntimeError("Non-zero false alarm found in stationary_all_180")
    if sum(1 for r in sweep_steps if int(r["step_fault_flag"]) != 0) != 0:
        raise RuntimeError("Non-zero false alarm found in arm=3 duty sweep")
    if sum(1 for r in clean_baseline_steps if int(r["step_fault_flag"]) != 0) != 0:
        raise RuntimeError("Non-zero false alarm found in clean_baseline_40")
    zero_failure_bounds = _zero_failure_bounds_table(zero_counts)

    # 5. Channel ablation via exact McNemar test
    mode3_100 = [r for r in pooled_interior_400 if int(r["mode"]) == 3]
    mode3_30 = [r for r in pooled_interior_120 if int(r["mode"]) == 3]
    all_faults_300 = [r for r in pooled_interior_400 if int(r["mode"]) != 0]
    all_faults_90 = [r for r in pooled_interior_120 if int(r["mode"]) != 0]
    all_faults_420 = [r for r in pooled_400_plus_probe20 if int(r["mode"]) != 0]
    all_faults_520 = [r for r in pooled_400_plus_probe120 if int(r["mode"]) != 0]
    all_faults_140 = [r for r in pooled_120_plus_probe20 if int(r["mode"]) != 0]
    all_clean_100 = [r for r in pooled_interior_400 if int(r["mode"]) == 0]
    all_clean_420 = [r for r in pooled_400_plus_probe20 if int(r["mode"]) == 0]

    ablation = {
        "pooled_mode3_interior_100": _channel_ablation(mode3_100, label="pooled_mode3_interior_100"),
        "pooled_mode3_interior_initial_30": _channel_ablation(mode3_30, label="pooled_mode3_interior_initial_30"),
        "per_session_mode3_10": {
            fname: _channel_ablation(
                [r for r in jsonl_loaded[fname] if int(r["mode"]) == 3],
                label=f"{fname}_mode3_10",
            )
            for fname in ALL_SWEEP_RUN_FILES
        },
        "pooled_all_faults_interior_300": _channel_ablation(all_faults_300, label="pooled_all_faults_interior_300"),
        "pooled_all_faults_interior_initial_90": _channel_ablation(all_faults_90, label="pooled_all_faults_interior_initial_90"),
        "pooled_all_faults_interior_plus_orig_probe_315_of_420": _channel_ablation(
            all_faults_420, label="pooled_all_faults_interior_plus_orig_probe_315_of_420"
        ),
        "pooled_all_faults_interior_plus_6x20_probe_390_of_520": _channel_ablation(
            all_faults_520, label="pooled_all_faults_interior_plus_6x20_probe_390_of_520"
        ),
        "pooled_all_faults_initial_plus_orig_probe_105_of_140": _channel_ablation(
            all_faults_140, label="pooled_all_faults_initial_plus_orig_probe_105_of_140"
        ),
        "probe_orig_all_faults_15": _channel_ablation(
            [r for r in orig_probe_records if int(r["mode"]) != 0],
            label="probe_orig_all_faults_15",
        ),
        "probe_orig_mode3_5": _channel_ablation(
            [r for r in orig_probe_records if int(r["mode"]) == 3],
            label="probe_orig_mode3_5",
        ),
        "pooled_clean_interior_100": _channel_ablation(all_clean_100, label="pooled_clean_interior_100"),
        "pooled_clean_interior_plus_orig_probe_105": _channel_ablation(
            all_clean_420, label="pooled_clean_interior_plus_orig_probe_105"
        ),
        "clean_baseline_40": _channel_ablation(clean_baseline_steps, label="clean_baseline_40"),
        "stationary_clean_180": _channel_ablation(stationary_all_180, label="stationary_clean_180"),
    }

    # 6. Metrology, regime-stratified autocorrelation, pre-whitened CUSUM, and /1024 vs /1023 residuals
    clean_baseline_met = _metrology_summary(clean_baseline_steps, label="s1_clean_baseline_40steps", keep_residuals=True)
    clean_r1023 = clean_baseline_met.pop("_residuals_1023")
    clean_r1024 = clean_baseline_met.pop("_residuals_1024")
    clean_baseline_false_alarms = sum(1 for r in clean_baseline_steps if int(r["step_fault_flag"]) != 0)
    clean_baseline_latched = sum(1 for r in clean_baseline_steps if bool(r["session_fault_latched"]))

    # Verify ramp vs constant tail split on s1_clean_baseline_40steps (k=0..18 vs k=19..39)
    ramp_steps = clean_baseline_steps[:19]
    tail_steps = clean_baseline_steps[19:]
    ramp_r1023 = clean_r1023[:19]
    tail_r1023 = clean_r1023[19:]
    ramp_r1024 = clean_r1024[:19]
    tail_r1024 = clean_r1024[19:]

    clean_duty_cmds = [float(r["duty_cmd"]) for r in clean_baseline_steps]
    clean_iob_mu = [float(r["iob_mu"]) for r in clean_baseline_steps]
    clean_neg_frac_1024 = [
        -((float(int(r["duty_cmd"])) * 1000.0 / float(PWM_MODULUS_HW)) - math.floor(float(int(r["duty_cmd"])) * 1000.0 / float(PWM_MODULUS_HW)))
        for r in clean_baseline_steps
    ]

    clean_autocorr_stratified = {
        "regime_classification": (
            "NON_STATIONARY_PD_IOB_RAMP_PLUS_DETERMINISTIC_TRUNCATION_SAWTOOTH: "
            "rho_1=0.5907 on full n=40 is NOT stationary AR(1) noise; it arises from the "
            "nonlinear PD+IOB ramp (k=0..18, d=102->75->76) interacting with the deterministic "
            "1 us esp_timer truncation sawtooth. Constant d=76 tail (k=19..39, n=21) shows "
            "near-zero autocorrelation."
        ),
        "full_n40_r1023": _autocorr_block(
            clean_r1023,
            label="clean_baseline_full_n40_r1023",
            regime_note="Non-stationary ramp prefix (k=0..18) + constant d=76 tail (k=19..39).",
        ),
        "full_n40_r1024": _autocorr_block(
            clean_r1024,
            label="clean_baseline_full_n40_r1024",
            regime_note="Same non-stationary 40-step series referenced to hardware /1024 modulus.",
        ),
        "ramp_prefix_k0_to_18_n19_r1023": {
            **_autocorr_block(
                ramp_r1023,
                label="clean_baseline_ramp_k0_to_18_n19_r1023",
                regime_note="Active nonlinear PD+IOB ramp; duty_cmd sweeps 102->75->76.",
            ),
            "duty_cmd_range": [min(int(r["duty_cmd"]) for r in ramp_steps), max(int(r["duty_cmd"]) for r in ramp_steps)],
            "iob_mu_range": [min(float(r["iob_mu"]) for r in ramp_steps), max(float(r["iob_mu"]) for r in ramp_steps)],
            "r1024_lag1_autocorrelation_raw": lag1_autocorrelation(ramp_r1024),
        },
        "constant_tail_k19_to_39_n21_r1023": {
            **_autocorr_block(
                tail_r1023,
                label="clean_baseline_tail_k19_to_39_n21_r1023",
                regime_note="Stationary constant duty_cmd=76 tail.",
            ),
            "duty_cmd_unique": sorted({int(r["duty_cmd"]) for r in tail_steps}),
            "duty_cap_unique": sorted({float(r["duty_cap"]) for r in tail_steps}),
            "r1024_lag1_autocorrelation_raw": lag1_autocorrelation(tail_r1024),
        },
        "mechanistic_correlations_full_n40": {
            "corr_r1023_vs_duty_cmd": _pearson_corr(clean_r1023, clean_duty_cmds),
            "corr_r1023_vs_iob_mu": _pearson_corr(clean_r1023, clean_iob_mu),
            "corr_r1023_vs_neg_frac_d_1000_over_1024": _pearson_corr(clean_r1023, clean_neg_frac_1024),
            "corr_r1024_vs_duty_cmd": _pearson_corr(clean_r1024, clean_duty_cmds),
            "corr_r1024_vs_neg_frac_d_1000_over_1024": _pearson_corr(clean_r1024, clean_neg_frac_1024),
        },
    }

    # Stationary 3 x 60 baselines (low_10pct, mid_50pct, high_90pct)
    stationary_summary: dict[str, Any] = {}
    stationary_cusum: dict[str, Any] = {}
    for key in STATIONARY_KEYS:
        blk = exp["stationary_baselines"][key]
        steps = list(blk["steps"])
        met = _metrology_summary(steps, label=f"stationary_{key}_60", keep_residuals=True)
        r1023 = met.pop("_residuals_1023")
        r1024 = met.pop("_residuals_1024")
        stationary_summary[key] = {
            "seed": int(blk["seed"]),
            "u_mu_min": float(blk["u_mu_min"]),
            "n_steps": len(steps),
            "duty_cmd_unique": sorted({int(s["duty_cmd"]) for s in steps}),
            "duty_cap_unique": sorted({float(s["duty_cap"]) for s in steps}),
            "false_alarms": sum(1 for s in steps if int(s["step_fault_flag"]) != 0),
            "metrology": met,
            "autocorrelation_r1023": _autocorr_block(
                r1023,
                label=f"stationary_{key}_60_r1023",
                regime_note="True fixed-setpoint stationary digital PWM capture baseline.",
            ),
            "autocorrelation_r1024": _autocorr_block(
                r1024,
                label=f"stationary_{key}_60_r1024",
                regime_note="True fixed-setpoint stationary digital PWM capture baseline (/1024 reference).",
            ),
        }
        stationary_cusum[key] = {
            "r1023": _cusum_suite_with_prewhitening(r1023, label=f"stationary_{key}_60_r1023"),
            "r1024": _cusum_suite_with_prewhitening(r1024, label=f"stationary_{key}_60_r1024"),
        }

    # rep01..10 constant d=102 mode=0 (n=100) + rep01..03 continuity (n=30)
    rep_clean_100 = [r for r in pooled_interior_400 if int(r["mode"]) == 0]
    rep_clean_100_met = _metrology_summary(rep_clean_100, label="rep01_to_rep10_clean_mode0_100steps", keep_residuals=True)
    rep_clean_100_r1023 = rep_clean_100_met.pop("_residuals_1023")
    rep_clean_100_r1024 = rep_clean_100_met.pop("_residuals_1024")
    per_session_m0_rho1 = {
        fname: lag1_autocorrelation(
            [float(r["duty_cap"]) - _duty_cmd_pct_1023(int(r["duty_cmd"])) for r in jsonl_loaded[fname] if int(r["mode"]) == 0]
        )
        for fname in ALL_SWEEP_RUN_FILES
    }
    rep_clean_100_autocorr = {
        **_autocorr_block(
            rep_clean_100_r1023,
            label="rep01_to_rep10_clean_mode0_concatenated_n100_r1023",
            regime_note=(
                "10 sessions x 10 clean steps concatenated (all constant d=102 due to --reset-between-modes); "
                "inspect per_session_within_run_rho1 alongside concatenated lag-1 ACF."
            ),
        ),
        "r1024_lag1_autocorrelation_concatenated": lag1_autocorrelation(rep_clean_100_r1024),
        "per_session_within_run_rho1_r1023": per_session_m0_rho1,
        "mean_within_session_rho1_r1023": math.fsum(per_session_m0_rho1.values()) / float(len(per_session_m0_rho1)),
    }

    rep_clean_30 = [r for r in pooled_interior_120 if int(r["mode"]) == 0]
    rep_clean_30_met = _metrology_summary(rep_clean_30, label="rep01_to_rep03_clean_mode0_30steps")

    # arm=3 duty sweep (39 all / 33 interior)
    sweep_all_met = _metrology_summary(sweep_steps, label="arm3_duty_sweep_39_all_points")
    sweep_interior_steps = [r for r in sweep_steps if 0 < int(r["duty_cmd"]) < PWM_MAX_DUTY]
    sweep_interior_met = _metrology_summary(sweep_interior_steps, label="arm3_duty_sweep_33_interior_only")
    sweep_false_alarms = sum(1 for r in sweep_steps if int(r["step_fault_flag"]) != 0)
    sweep_by_u: dict[float, list[dict[str, Any]]] = {}
    for rec in sweep_steps:
        sweep_by_u.setdefault(float(rec["u_cmd"]), []).append(rec)
    sweep_grid_repeatability: list[dict[str, Any]] = []
    for u_val in sorted(sweep_by_u):
        grp = sweep_by_u[u_val]
        caps = [float(g["duty_cap"]) for g in grp]
        dc = int(grp[0]["duty_cmd"])
        cmd_1023 = _duty_cmd_pct_1023(dc)
        cmd_1024 = _duty_cmd_pct_1024(dc)
        mean_cap = math.fsum(caps) / float(len(caps))
        sweep_grid_repeatability.append(
            {
                "u_cmd": u_val,
                "duty_cmd": dc,
                "duty_cmd_pct_1023": cmd_1023,
                "duty_cmd_pct_1024": cmd_1024,
                "n_repeats": len(grp),
                "duty_caps": caps,
                "duty_cap_mean": mean_cap,
                "duty_cap_sd_ddof1": _sample_sd(caps),
                "duty_cap_range": max(caps) - min(caps),
                "mean_err_1023_pp": mean_cap - cmd_1023,
                "mean_err_1024_pp": mean_cap - cmd_1024,
                "guard_mode": grp[0]["guard_mode"],
            }
        )
    max_sweep_within_grid_sd = max(row["duty_cap_sd_ddof1"] for row in sweep_grid_repeatability)
    sweep_pb_ties = _passing_bablok_tie_diagnostics(
        [_duty_cmd_pct_1023(int(r["duty_cmd"])) for r in sweep_steps],
        [float(r["duty_cap"]) for r in sweep_steps],
    )
    sweep_int_dc = [float(r["duty_cmd"]) for r in sweep_interior_steps]
    sweep_int_r1023 = [float(r["duty_cap"]) - _duty_cmd_pct_1023(int(r["duty_cmd"])) for r in sweep_interior_steps]
    sweep_int_r1024 = [float(r["duty_cap"]) - _duty_cmd_pct_1024(int(r["duty_cmd"])) for r in sweep_interior_steps]

    cusum_clean_40 = {
        "r1023": _cusum_suite_with_prewhitening(clean_r1023, label="clean_baseline_40_r1023"),
        "r1024": _cusum_suite_with_prewhitening(clean_r1024, label="clean_baseline_40_r1024"),
    }

    # 7. Firmware compute latency across ALL pooled STEP records across all 13 files.
    all_jsonl_clean_140 = [*clean_baseline_steps, *rep_clean_100]
    all_step_records = [
        *pooled_interior_400,
        *clean_baseline_steps,
        *diag["latch_steps"],
        diag["post_reset_step"],
        *sweep_steps,
        *orig_probe_records,
        diag["pre_wdt_zero_step"],
        *exp_stationary_steps,
        *exp_probe_repeats,
        *exp_cliff_results,
        *exp_crc_latch_steps,
    ]
    latency_summary = {
        "definition": (
            "Firmware compute latency from compute_u_cmd() through duty_cmd rounding only "
            "(excludes 2 ms capture settle, 10 ms edge-capture window, and host UART round-trip)."
        ),
        "all_jsonl_clean_140": _summary_stats([float(r["latency_us"]) for r in all_jsonl_clean_140]),
        "all_jsonl_fault_300": _summary_stats([float(r["latency_us"]) for r in all_faults_300]),
        "stationary_baselines_180": _summary_stats([float(r["latency_us"]) for r in exp_stationary_steps]),
        "aliasing_cliff_192": _summary_stats([float(r["latency_us"]) for r in exp_cliff_results]),
        "probe_6x20_120": _summary_stats([float(r["latency_us"]) for r in probe_all_120_records]),
        "by_file_jsonl": {
            fname: _summary_stats([float(r["latency_us"]) for r in jsonl_loaded[fname]])
            for fname in ALL_JSONL_FILES
        },
        "by_mode_interior_sweeps_400": {
            f"mode_{m}": _summary_stats([float(r["latency_us"]) for r in pooled_interior_400 if int(r["mode"]) == m])
            for m in (0, 1, 2, 3)
        },
        "diagnostics_duty_sweep_39": _summary_stats([float(r["latency_us"]) for r in sweep_steps]),
        "diagnostics_latch_pooled_16": _summary_stats(
            [float(r["latency_us"]) for r in [*diag["latch_steps"], *(s for item in exp_crc_latch_repeats for s in item["latch_steps"])]]
        ),
        "all_bench_steps_pooled": _summary_stats([float(r["latency_us"]) for r in all_step_records]),
    }

    # 8. Protocol & fault-safety checks (pooling 1 original + 3 expanded latch + CRC-16 checks)
    orig_latch = _verify_latch_sequence(
        diag["latch_steps"],
        diag["post_reset_step"],
        expected_modes=diag["latch_sequence_modes"],
        post_latch_reset_latched=diag["post_latch_reset"].get("session_fault_latched"),
    )
    orig_crc = _verify_bad_crc_response(str(diag["crc_bad_frame_response"]), expected_crc_errors=1)
    hello_after_crc = diag["hello_after_crc_reject"]
    orig_crc["sent_frame"] = diag["crc_bad_frame_sent"]
    orig_crc["recovery_hello_ok"] = hello_after_crc.get("ok")
    orig_crc["recovery_frame_mode"] = hello_after_crc.get("frame_mode")
    orig_crc["recovery_crc_errors"] = int(hello_after_crc["crc_errors"])
    orig_crc["recovery_session_fault_latched"] = hello_after_crc.get("session_fault_latched")
    orig_crc["pass"] = bool(
        orig_crc["pass"]
        and diag["crc_bad_frame_sent"] == "HELLO*0000"
        and hello_after_crc.get("ok") is True
        and hello_after_crc.get("frame_mode") == "crc16"
        and int(hello_after_crc["crc_errors"]) == 1
        and hello_after_crc.get("session_fault_latched") is False
    )

    expanded_latch_results: list[dict[str, Any]] = []
    expanded_crc_results: list[dict[str, Any]] = []
    for item in exp_crc_latch_repeats:
        rep_idx = int(item["rep"])
        lres = _verify_latch_sequence(item["latch_steps"], item["post_reset_step"])
        lres["source"] = EXPANDED_DIAGNOSTICS_FILE
        lres["rep"] = rep_idx
        lres["seed"] = int(item["seed"])
        expanded_latch_results.append(lres)

        cres = _verify_bad_crc_response(str(item["bad_crc_resp"]), expected_crc_errors=rep_idx)
        cres["source"] = EXPANDED_DIAGNOSTICS_FILE
        cres["rep"] = rep_idx
        cres["seed"] = int(item["seed"])
        cres["crc_errors_after"] = int(item["crc_errors_after"])
        cres["pass"] = bool(cres["pass"] and int(item["crc_errors_after"]) == rep_idx)
        expanded_crc_results.append(cres)

    all_latch_checks = [{"source": DIAGNOSTICS_FILE, "rep": 0, **orig_latch}, *expanded_latch_results]
    all_crc_checks = [{"source": DIAGNOSTICS_FILE, "rep": 0, **orig_crc}, *expanded_crc_results]

    pre_wdt = diag["pre_wdt_zero_step"]
    wdt_resp = diag["wdt_test_response"]
    wdt_log = str(diag["wdt_boot_log_snippet"])
    hello_after_wdt = diag["hello_after_wdt"]
    wdt_pass = (
        int(pre_wdt["duty_cmd"]) == 0
        and float(pre_wdt["duty_cap"]) == 0.0
        and wdt_resp.get("ok") is True
        and wdt_resp.get("cmd") == "WDT_TEST"
        and "Task watchdog got triggered" in wdt_log
        and "loopTask (CPU 1)" in wdt_log
        and hello_after_wdt.get("ok") is True
        and hello_after_wdt.get("reset_reason") == "TASK_WDT"
        and hello_after_wdt.get("frame_mode") == "raw"
        and int(hello_after_wdt["crc_errors"]) == 0
        and hello_after_wdt.get("session_fault_latched") is False
        and str(hello_after_wdt["firmware_sha256"]) == next(iter(fw_hashes))
    )

    protocol_safety = {
        "selftest_5pt_diagnostics_orig": {
            "pass": bool(diag["selftest"]["pass"]),
            "max_err_pct": max(float(pt["err_pct"]) for pt in diag["selftest"]["points"]),
            "points": diag["selftest"]["points"],
        },
        "selftest_5pt_diagnostics_expanded": {
            "pass": bool(exp["selftest"]["pass"]),
            "max_err_pct": max(float(pt["err_pct"]) for pt in exp["selftest"]["points"]),
            "points": exp["selftest"]["points"],
        },
        "latch_persistence_pooled_4": {
            "n_checks": len(all_latch_checks),
            "n_passed": sum(1 for x in all_latch_checks if x["pass"]),
            "all_passed": all(x["pass"] for x in all_latch_checks),
            "checks": all_latch_checks,
        },
        "crc16_bad_frame_rejection_pooled_4": {
            "n_checks": len(all_crc_checks),
            "n_passed": sum(1 for x in all_crc_checks if x["pass"]),
            "all_passed": all(x["pass"] for x in all_crc_checks),
            "note": (
                "Original diagnostics verified crc_errors=1 after HELLO*0000; expanded suite executed "
                "3 sequential bad-CRC checks without rebooting, incrementing crc_errors 1 -> 2 -> 3."
            ),
            "checks": all_crc_checks,
        },
        "task_wdt_recovery": {
            "pass": wdt_pass,
            "pre_wdt_duty_cmd": int(pre_wdt["duty_cmd"]),
            "pre_wdt_duty_cap": float(pre_wdt["duty_cap"]),
            "pre_wdt_crc_errors": int(pre_wdt["crc_errors"]),
            "wdt_test_response": wdt_resp,
            "boot_log_contains_twdt": "Task watchdog got triggered" in wdt_log,
            "boot_log_contains_looptask": "loopTask (CPU 1)" in wdt_log,
            "post_wdt_reset_reason": hello_after_wdt.get("reset_reason"),
            "post_wdt_frame_mode": hello_after_wdt.get("frame_mode"),
            "post_wdt_crc_errors": int(hello_after_wdt["crc_errors"]),
            "post_wdt_session_fault_latched": hello_after_wdt.get("session_fault_latched"),
            "post_wdt_firmware_sha256_matches": str(hello_after_wdt["firmware_sha256"]) == next(iter(fw_hashes)),
        },
    }

    limitations = [
        (
            "Single physical unit (n = 1 ESP32-S3 board, MAC fc:01:2c:d2:2d:98); unit-to-unit "
            "variability is uncharacterized. Exact one-sided 95% Clopper-Pearson upper bounds on "
            "missed-fault probability are 63.16% (initial 0/3 sessions) and 25.89% (expanded 0/10 "
            "sessions on 1 physical board)."
        ),
        (
            "Single nominal 1 kOhm series protection resistor (GPIO21 -> R_prot -> GPIO1); "
            "DMM-measured actual R_prot and V_3V3_B1 supply rail voltage are pending."
        ),
        (
            "Session resets comprised 1 post-flash boot (s1_rep01) plus 9 automated RTS hardware "
            "resets (s1_rep02..rep10) -- NOT physical cold USB unplug/replug power cycles. On this "
            "USB-UART path, esp_reset_reason() reports POWERON across both post-flash and RTS resets."
        ),
        (
            "Both diagnostics JSON hello records report chip_rev=0 (ESP.getChipRevision() major), "
            "whereas esptool identifies silicon rev v0.2 in hardware_setup; JSONL provenance records "
            "omit chip_rev."
        ),
        (
            "The 11 JSONL bench files do not embed timestamp_utc inside the provenance line (temporal "
            "separation is evidenced by distinct filesystem UTC mtimes), whereas both diagnostics JSON "
            "files embed timestamp_utc directly."
        ),
        (
            "In s1_rep01..rep10, every mode=0 clean step sits at constant duty_cmd=102 because "
            "--reset-between-modes resets controller state before each mode block; stationary "
            "low/mid/high digital repeatability is instead characterized by the 3x60 expanded baselines."
        ),
        (
            "Seed overlap disclosure: initial bench runs overlap EVAL_SEEDS_V2 (2001..2040 in "
            "src/hil_study/protocol_v2.py; e.g., 2001, 2002, 2004, 2005), whereas expanded runs use "
            "strictly disjoint seed blocks 8004..8010 and 8101..8403."
        ),
        (
            "single_board_pwm shares the MCU, clock oscillator, power rail, and esp_timer between PWM "
            "generation and GPIO edge capture, creating a common-mode blind spot against shared-clock "
            "drift or rail shifts."
        ),
        (
            "Hardware PWM modulus vs firmware reference: ESP32-S3 10-bit LEDC uses 2^10 = 1024 "
            "modulus for intermediate values 1..1022 while duty_cmd=1023 emits DC full-on (edges=0), "
            "whereas firmware computes duty_cmd_pct as duty_cmd * 100 / 1023 (explaining systematic "
            "-0.049 pp offset at d=512 and 8x lower RMSE on arm=3 interior points against /1024)."
        ),
        (
            "Frozen single-board firmware v2 (commit bf1cdf4; CodonTraceSwarm 0.13.0 commit b1cd7dd) "
            "retains rounded period bounds (870.0 / 1176.5 us vs exact 869.565 / 1176.471 us) and the "
            "(edges, window_us) pulse-window check instead of per-cycle bounds."
        ),
        (
            "Empirical GPIO CHANGE-ISR aliasing cliff (192 steps): narrow pulses/notches <= ~2.93 us "
            "(mode=0 d=1..3, 1021..1022; mode=3 d=1..7, 1018..1022) alias to half edges with "
            "period_us=0.0, while widths >= ~3.91 us resolve full edges cleanly. Metastable partial "
            "capture occurs at mode=3 d=1017 (7/1024 * 500 = 3.418 us notch: edges=[30, 30, 29], "
            "flag=[6, 6, 6]) vs silent d=7 (3.418 us pulse: edges=20, flag=0)."
        ),
        (
            "Cross-firmware code-inspection predictions for dual_board2 @ c077b98 (NOT yet bench-"
            "verified on dual hardware): mode=3 d<=7 and d=1018 (edges=20, period_us=0.0) remain at "
            "escape risk if pulse-window/cycle checks do not fire; mode=3 d=1017 (edges=30/29, "
            "period_us=1000..1187 us, duty_cap=41.9..49.7%) is expected to trigger faults; and "
            "m0_near_high_1021 (mode=0, edges=10 single-notch capture) carries a single-notch "
            "false-positive risk if downstream logic flags half-edge captures without rail_majority."
        ),
        (
            "clean_baseline_40 lag-1 autocorrelation (rho_1=0.5907) is NOT stationary AR(1) noise; it "
            "reflects the non-stationary PD+IOB ramp (k=0..18) interacting with deterministic 1 us "
            "esp_timer truncation. Stationary constant-setpoint baselines (3x60) yield |rho_1| <= 0.059."
        ),
        (
            "U_GUM digital-only caveats: clean_40 s_A mixes ramp and quantization; arm=3 s_A is "
            "deterministic /1024 vs /1023 bias (within-grid SD=0.0); adding u_B_pwm in quadrature "
            "double-counts quantization; stationary 3x60 s_A gives true fixed-setpoint repeatability; "
            "and mean_bias is uncorrected and excludes unmeasured R_prot, V_3V3_B1, and analog terms."
        ),
        (
            "duty_cap quantization yields heavy ties on repeated arm=3 sweep points, violating "
            "continuous-data assumptions of classical Passing-Bablok regression. Step latency_us "
            "measures firmware compute time only (excluding 2 ms settle, 10 ms capture, and UART)."
        ),
        (
            "Digital-only metrology (analog_path_enabled=false, analog_status='disabled') does not "
            "evaluate RC filter settling, ADS1115 loading/noise, or non-ratiometric VREF mismatch."
        ),
        (
            "Engineering research verification only -- NOT clinical validation, FDA/CE clearance, "
            "IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification."
        ),
    ]

    return {
        "schema_version": "single_board_pwm_analysis_v2",
        "analysis_script": "scripts/analyze_single_board_v2.py",
        "analysis_source": "single_board_pwm_bench_records",
        "source_status_tag": "BENCH_EXECUTED",
        "data_directory": str(data_dir),
        "n_source_files": len(ALL_RAW_FILES),
        "all_13_raw_files_present": len(missing_files) == 0 and len(ALL_RAW_FILES) == 13,
        "provenance_integrity": {
            "all_checks_passed": True,
            "integrity_errors": integrity_errors,
            "extra_files_in_dir": extra_files,
            "identical_firmware_sha256": next(iter(fw_hashes)),
            "identical_mac": next(iter(macs)),
            "chip_rev_reported_in_diagnostics_hello": sorted(chip_revs),
            "chip_rev_note": (
                "Both diagnostics JSON hello records report chip_rev=0 (ESP.getChipRevision() major) "
                "while hardware_setup records esptool rev v0.2; JSONL provenance records omit chip_rev."
            ),
            "identical_flash_bytes": next(iter(flash_sizes)),
            "identical_psram_bytes": next(iter(psram_sizes)),
            "distinct_file_mtimes_utc_count": len(set(mtimes_utc)),
            "eval_seeds_v2_range": [min(EVAL_SEEDS_V2), max(EVAL_SEEDS_V2)],
            "per_file": per_file_prov,
        },
        "fault_detection": {
            "separation_policy": (
                "Interior sweeps (10 sessions, s1_rep01..10, duty_cmd=102, 400 steps; initial 3-session "
                "120-step subset preserved for continuity) are reported separately from the adversarial "
                "observability_probe (original 20 and repeated 6x20=120) and the 192-step aliasing cliff "
                "sweep. Probe-included pooled summaries are also reported so no miss is hidden."
            ),
            "interior_sweeps_per_run_10": per_run_detection,
            "interior_sweeps_pooled_400": pooled_400_detection,
            "interior_sweeps_by_mode_400": per_mode_400,
            "interior_sweeps_initial_pooled_120": pooled_120_detection,
            "interior_sweeps_initial_by_mode_120": per_mode_120,
            "session_level_summary": {
                "initial_3_sessions": {
                    "n_sessions": 3,
                    "sessions_with_zero_errors": sum(1 for ok in session_ok_3 if ok),
                    "sessions_with_any_error": n_failed_3,
                    "per_session_exact_match": dict(zip(INITIAL_SWEEP_RUN_FILES, session_ok_3, strict=True)),
                    "one_sided_95_cp_upper_0_of_3": exact_zero_numerator_upper(3, ALPHA) if n_failed_3 == 0 else None,
                },
                "expanded_10_sessions": {
                    "n_sessions": 10,
                    "sessions_with_zero_errors": sum(1 for ok in session_ok_10 if ok),
                    "sessions_with_any_error": n_failed_10,
                    "reset_profile": "1 physical board (n=1); 1 post-flash boot + 9 automated RTS hardware resets.",
                    "per_session_exact_match": dict(zip(ALL_SWEEP_RUN_FILES, session_ok_10, strict=True)),
                    "one_sided_95_cp_upper_0_of_10": exact_zero_numerator_upper(10, ALPHA) if n_failed_10 == 0 else None,
                },
            },
            "adversarial_observability_probe": {
                "summary_orig_20": probe_summary_20,
                "summary_orig_excl_dc_undefined_mode3_18": _binary_detection_summary(
                    probe_excl_dc_18, label="probe_orig_excl_dc_carrier_undefined_mode3_18"
                ),
                "summary_orig_excl_exact_rail_faults_14": _binary_detection_summary(
                    probe_excl_exact_14, label="probe_orig_excl_exact_rail_faults_14"
                ),
                "summary_repeated_6x20_120": probe_summary_120,
                "summary_repeated_excl_dc_undefined_mode3_108": _binary_detection_summary(
                    probe_excl_dc_108, label="probe_6x20_excl_dc_carrier_undefined_mode3_108"
                ),
                "summary_repeated_excl_exact_rail_faults_84": _binary_detection_summary(
                    probe_excl_exact_84, label="probe_6x20_excl_exact_rail_faults_84"
                ),
                "all_20_cases_6x20_identical": all(row["all_6_repeats_identical"] for row in probe_consistency_6x20),
                "n_orig_misses": len(probe_misses_20),
                "orig_misses": probe_misses_20,
                "orig_20_cases": probe_table_20,
                "consistency_6x20_table": probe_consistency_6x20,
            },
            "probe_included_pooled_140_initial": _binary_detection_summary(
                pooled_120_plus_probe20, label="pooled_initial_120_plus_orig_probe_20_140"
            ),
            "probe_included_pooled_420": _binary_detection_summary(
                pooled_400_plus_probe20, label="pooled_interior_400_plus_orig_probe_20_420"
            ),
            "probe_included_pooled_520": _binary_detection_summary(
                pooled_400_plus_probe120, label="pooled_interior_400_plus_6x20_probe_120_520"
            ),
            "zero_failure_bounds_alpha_0p05": zero_failure_bounds,
        },
        "aliasing_cliff_sweep_192": cliff_analysis,
        "channel_ablation_exact_mcnemar": ablation,
        "metrology_and_repeatability": {
            "clean_baseline_40": {
                **clean_baseline_met,
                "step_fault_flags_nonzero": clean_baseline_false_alarms,
                "session_fault_latched_true": clean_baseline_latched,
            },
            "stationary_baselines_3x60": stationary_summary,
            "interior_sweeps_clean_mode0_100": rep_clean_100_met,
            "interior_sweeps_clean_mode0_initial_30": rep_clean_30_met,
            "arm3_duty_sweep_39": {
                "false_alarms": sweep_false_alarms,
                "max_within_grid_sd_ddof1_pp": max_sweep_within_grid_sd,
                "all_39_points": sweep_all_met,
                "interior_33_points_excl_exact_rails": sweep_interior_met,
                "interior_33_corr_r1023_vs_duty_cmd": _pearson_corr(sweep_int_r1023, sweep_int_dc),
                "interior_33_corr_r1024_vs_duty_cmd": _pearson_corr(sweep_int_r1024, sweep_int_dc),
                "per_grid_point_repeatability": sweep_grid_repeatability,
                "passing_bablok_tie_diagnostics": sweep_pb_ties,
            },
            "autocorrelation_clean_baseline_40_stratified": clean_autocorr_stratified,
            "autocorrelation_rep01_to_rep10_mode0_100": rep_clean_100_autocorr,
            "prospective_cusum_clean_baseline_40": cusum_clean_40,
            "prospective_cusum_stationary_3x60": stationary_cusum,
        },
        "step_latency_us": latency_summary,
        "protocol_and_fault_safety": protocol_safety,
        "limitations": limitations,
        "references": [
            "Clopper & Pearson (1934), Biometrika 26(4):404-413, DOI:10.1093/biomet/26.4.404",
            "Wilson (1927), J. Am. Stat. Assoc. 22(158):209-212",
            "Bland & Altman (1986), The Lancet 1(8476):307-310, DOI:10.1016/S0140-6736(86)90837-8",
            "Lin (1989), Biometrics 45(1):255-268, DOI:10.2307/2532051",
            "Passing & Bablok (1983), J. Clin. Chem. Clin. Biochem. 21(11):709-720",
            "Raymaekers & Dufey (2022), arXiv:2202.08060",
            "McNemar (1947), Psychometrika 12(2):153-157, DOI:10.1007/BF02295996",
            "Page (1954), Biometrika 41(1-2):100-115, DOI:10.1093/biomet/41.1-2.100",
            "Johnson & Bagshaw (1974), Technometrics 16(1):103-112, DOI:10.1080/00401706.1974.10489155",
            "Bayley & Hammersley (1946), JRSS Suppl. 8(2):184-197",
            "Marriott & Pope (1954), Biometrika 41(3-4):390-402",
            "Wilks (1941), Ann. Math. Stat. 12(1):91-96",
            "Howard, Ramdas, McAuliffe, & Sekhon (2021), Ann. Stat. 49(2):1055-1080, DOI:10.1214/20-AOS1991",
            "Hanley & Lippman-Hand (1983), JAMA 249(13):1743-1745",
            "Espressif Systems (2024), ESP32-S3 LEDC / Arduino-ESP32 v3.x 2^duty_resolution modulus specification",
            "NIST/SEMATECH e-Handbook of Statistical Methods, Section 6.3.2.3 (CUSUM control charts); Section 6.4.4 & Johnson & Bagshaw (1974) (AR(1) autocorrelation / pre-whitened residuals)",
        ],
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze all 13 real single-board ESP32-S3 HIL v2 bench logs into a reproducible JSON summary."
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=REPO_ROOT / "data" / "raw_v2" / "single_board_pwm",
        help="Directory containing all 13 single_board_pwm bench files.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "analysis_v2" / "single_board_pwm_summary.json",
        help="Output summary JSON path.",
    )
    parser.add_argument(
        "--strict-mtimes",
        action="store_true",
        help="Fail if raw files share filesystem UTC mtimes (disabled by default for git/ZIP checkouts).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    summary = analyze_single_board_v2(args.data_dir, strict_mtimes=args.strict_mtimes)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(summary, fh, indent=2, allow_nan=False)
        fh.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
