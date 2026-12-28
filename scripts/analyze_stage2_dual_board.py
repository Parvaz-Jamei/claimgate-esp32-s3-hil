"""Comprehensive scientific analysis for Stage 2 dual-board ESP32-S3 HIL v2 (pwm_rc_ads1115).

Author: parvaz-jamie

Ingests all 44 immutable real-silicon files in
``data/raw_v2/dual_board_pwm_rc_ads1115/`` (40 interior d=102 sessions +
3 clean_40 non-reset PD+IOB ramps + 1 diagnostics JSON; 2,770 STEP records
total) and computes:
- Full provenance, hardware identity, CRC-16, and analog_status integrity checks
- Block A/B/C detection matrices, blind vs non-blind observability, exact McNemar
  (dual-channel vs ADS1115-only on mode=3), and hierarchy-aware 0/N bounds
- Block F clean_40 autocorrelation, Marriott-Pope rho_1, N_eff, and CUSUM
- Block G stationary 3x60 (50 ms & 100 ms) Type A s_A, JCGM 100:2008 GUM U_c/U(k=2),
  CUSUM, and exploratory one-sample TOST equivalence (analog vs digital)
- Block H 13-point arm=3 linearity sweep: /1024 vs /1023, linear gain/offset fit,
  Bland-Altman, Lin's CCC, Passing-Bablok (with tie count), Deming regression
- Block D settle-time transient stress (5/50/100 ms) vs RC theory (+10 ms capture)
- Block E non-ratiometric vref_mv ablation (3284 / 3300 / 3310 mV)
- Block I hardened dual_board2 mode=3 aliasing/metastability cliff (9x20 = 180)
- Block J1 multi-duty 3x4x3, Block J2 adversarial probe (blind & non-blind),
  Block K1 session latch persistence, Block K2 CRC-16 bad-frame rejections
- Plug-in MDF_90 / POD detectability frontier parameterized by measured bench stats

Engineering research analysis only -- NOT clinical validation, FDA/CE clearance,
IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.
"""

from __future__ import annotations

import hashlib
import json
import math
import pathlib
import statistics
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import numpy as np
from scipy.stats import t as student_t

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from hil_study import fault_free_frontier as fff
from hil_study.dual_board_v2 import (
    bland_altman_stats,
    fault_detection_metrics,
    lins_ccc,
)

# Optional Genesis TOST helper (imported lazily if CODONTRACE_SRC is configured)
try:
    from codontrace.genesis.statistical_protocol import one_sample_tost as _genesis_tost
except ImportError:
    _genesis_tost = None

DATA_DIR = REPO_ROOT / "data" / "raw_v2" / "dual_board_pwm_rc_ads1115"
OUT_JSON = REPO_ROOT / "analysis_v2" / "stage2_dual_board_summary.json"
ALPHA = 0.05
PWM_MAX = 1023
PWM_MOD = 1024
VREF_B1_V = 3.284
R1_OHM = 10000.0
C1_F = 946.7e-9
RC_TAU_MS = 9.467
Z_CM_TYP_OHM = 6.0e6
Z_DIFF_TYP_OHM = 15.0e6
Z_IN_SE_TYP_OHM = (Z_CM_TYP_OHM * Z_DIFF_TYP_OHM) / (Z_CM_TYP_OHM + Z_DIFF_TYP_OHM)
ADC_SPAN_MS = 12.877
ADC_MID_MS = ADC_SPAN_MS / 2.0
EXPECTED_B1_MAC = "fc:01:2c:d2:08:44"
EXPECTED_B2_MAC = "fc:01:2c:d2:2d:98"
EXPECTED_B1_FW = "87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b"
EXPECTED_B2_FW = "ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911"


def _sha256(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _load_jsonl(p: pathlib.Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _pct(vals: Sequence[float], q: float) -> float:
    s = sorted(float(v) for v in vals)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * (q / 100.0)
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _stats(vals: Sequence[float]) -> dict[str, Any]:
    xs = [float(v) for v in vals]
    n = len(xs)
    mean = math.fsum(xs) / n
    sd = math.sqrt(math.fsum((x - mean) ** 2 for x in xs) / (n - 1)) if n > 1 and len(set(xs)) > 1 else 0.0
    return {
        "n": n, "min": min(xs), "q25": _pct(xs, 25), "median": _pct(xs, 50),
        "q75": _pct(xs, 75), "p95": _pct(xs, 95), "p99": _pct(xs, 99),
        "max": max(xs), "mean": mean, "sd_ddof1": sd,
    }


def _d1024(dc: int) -> float:
    return 100.0 if dc == PWM_MAX else (dc / float(PWM_MOD)) * 100.0


def _d1023(dc: int) -> float:
    return (dc / float(PWM_MAX)) * 100.0


def _rmse(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(math.fsum((x - y) ** 2 for x, y in zip(a, b, strict=True)) / len(a))


def _ols_fit(x: Sequence[float], y: Sequence[float]) -> dict[str, float]:
    n = len(x)
    mx, my = math.fsum(x) / n, math.fsum(y) / n
    sxx = math.fsum((xi - mx) ** 2 for xi in x)
    sxy = math.fsum((xi - mx) * (yi - my) for xi, yi in zip(x, y, strict=True))
    slope = sxy / sxx
    intercept = my - slope * mx
    res = [yi - (slope * xi + intercept) for xi, yi in zip(x, y, strict=True)]
    ss_res = math.fsum(r * r for r in res)
    ss_tot = math.fsum((yi - my) ** 2 for yi in y)
    return {
        "slope": slope,
        "intercept": intercept,
        "r2": 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 1.0,
        "residual_rmse": math.sqrt(ss_res / n),
        "residual_max_abs": max(abs(r) for r in res),
    }


def _passing_bablok(x: Sequence[float], y: Sequence[float]) -> dict[str, Any]:
    """Passing & Bablok (1983) regression handling vertical ties (+/-inf) and exact -1 exclusion."""
    n = len(x)
    slopes: list[float] = []
    ties_00 = 0
    vert_pos = 0
    vert_neg = 0
    neg_one_excl = 0
    for i in range(n):
        for j in range(i + 1, n):
            dx = x[j] - x[i]
            dy = y[j] - y[i]
            if dx == 0.0 and dy == 0.0:
                ties_00 += 1
            elif dx == 0.0:
                if dy > 0.0:
                    vert_pos += 1
                    slopes.append(math.inf)
                else:
                    vert_neg += 1
                    slopes.append(-math.inf)
            else:
                s = dy / dx
                if abs(s + 1.0) <= 1e-12:
                    neg_one_excl += 1
                else:
                    slopes.append(s)
    slopes.sort()
    m = len(slopes)
    neg_count = sum(1 for s in slopes if s < -1.0)
    mid_idx = (m + 1) // 2 + neg_count - 1
    if m % 2 == 1:
        b = slopes[min(max(0, mid_idx), m - 1)]
    else:
        i1 = min(max(0, mid_idx), m - 1)
        i2 = min(max(0, mid_idx + 1), m - 1)
        b = 0.5 * (slopes[i1] + slopes[i2])
    a = statistics.median(yi - b * xi for xi, yi in zip(x, y, strict=True))
    # Passing & Bablok (1983) 95% confidence interval for slope using z=1.959964
    c_gamma = 1.959963984540054 * math.sqrt(n * (n - 1) * (2 * n + 5) / 18.0)
    m1 = round(0.5 * (m - c_gamma)) + neg_count - 1
    m2 = m - round(0.5 * (m - c_gamma)) + neg_count
    ci_lo = slopes[min(max(0, m1), m - 1)]
    ci_hi = slopes[min(max(0, m2), m - 1)]
    # Passing & Bablok (1983) 95% confidence interval for intercept
    a_lo = statistics.median(yi - ci_hi * xi for xi, yi in zip(x, y, strict=True))
    a_hi = statistics.median(yi - ci_lo * xi for xi, yi in zip(x, y, strict=True))
    # Passing & Bablok CUSUM linearity test (h = 1.36 for alpha = 0.05)
    diffs = [yi - (a + b * xi) for xi, yi in zip(x, y, strict=True)]
    n_pos = sum(1 for d in diffs if d > 0.0)
    n_neg = sum(1 for d in diffs if d < 0.0)
    order = sorted(range(n), key=lambda k: (y[k] + (1.0 / b) * x[k]) if b > 0 else x[k])
    cum = 0.0
    max_cusum = 0.0
    if n_pos > 0 and n_neg > 0:
        r_pos = math.sqrt(n_neg / n_pos)
        r_neg = -math.sqrt(n_pos / n_neg)
        for idx in order:
            if diffs[idx] > 0.0:
                cum += r_pos
            elif diffs[idx] < 0.0:
                cum += r_neg
            max_cusum = max(max_cusum, abs(cum))
        h_stat = max_cusum / math.sqrt(n_pos + n_neg)
    else:
        h_stat = 0.0
    return {
        "n": n, "total_pairs": n * (n - 1) // 2,
        "used_slopes": m, "ties_0_0": ties_00,
        "vertical_ties_total": vert_pos + vert_neg,
        "vertical_pos_inf": vert_pos, "vertical_neg_inf": vert_neg,
        "neg_one_excluded": neg_one_excl,
        "k_offset_neg_lt_minus1": neg_count,
        "slope": b, "slope_ci95": [ci_lo, ci_hi],
        "intercept": a, "intercept_ci95": [a_lo, a_hi],
        "cusum_linearity_h_stat": h_stat,
        "cusum_linearity_pass_0p05": h_stat < 1.36,
    }


def _deming_point(x: Sequence[float], y: Sequence[float], lam: float) -> tuple[float, float]:
    """Point estimate (slope, intercept) for Deming regression of y on x."""
    n = len(x)
    mx, my = math.fsum(x) / n, math.fsum(y) / n
    sxx = math.fsum((xi - mx) ** 2 for xi in x) / (n - 1)
    syy = math.fsum((yi - my) ** 2 for yi in y) / (n - 1)
    sxy = math.fsum((xi - mx) * (yi - my) for xi, yi in zip(x, y, strict=True)) / (n - 1)
    if sxy == 0.0:
        return 0.0, my
    diff = syy - lam * sxx
    sign = 1.0 if sxy > 0.0 else -1.0
    b = (diff + sign * math.sqrt(diff * diff + 4.0 * lam * sxy * sxy)) / (2.0 * sxy)
    return b, my - b * mx


def _deming(x: Sequence[float], y: Sequence[float], lam: float) -> dict[str, Any]:
    """Deming regression of y on x with lambda = var(eps_y) / var(eps_x) and Linnet (1993) jackknife SE/CI."""
    b, a = _deming_point(x, y, lam)
    n = len(x)
    if n < 3:
        return {"lambda": lam, "slope": b, "intercept": a}
    jk_b: list[float] = []
    jk_a: list[float] = []
    for i in range(n):
        bi, ai = _deming_point([*x[:i], *x[i + 1 :]], [*y[:i], *y[i + 1 :]], lam)
        jk_b.append(bi)
        jk_a.append(ai)
    mb = math.fsum(jk_b) / n
    ma = math.fsum(jk_a) / n
    scale = (n - 1) / float(n)
    se_b = math.sqrt(scale * math.fsum((v - mb) ** 2 for v in jk_b))
    se_a = math.sqrt(scale * math.fsum((v - ma) ** 2 for v in jk_a))
    t_crit = float(student_t.ppf(1.0 - ALPHA / 2.0, df=max(1, n - 2)))
    return {
        "lambda": lam,
        "df_t": max(1, n - 2),
        "slope": b,
        "slope_jackknife_se": se_b,
        "slope_ci95": [b - t_crit * se_b, b + t_crit * se_b],
        "intercept": a,
        "intercept_jackknife_se": se_a,
        "intercept_ci95": [a - t_crit * se_a, a + t_crit * se_a],
    }


def _zf(label: str, n: int) -> dict[str, Any]:
    return {
        "unit": label, "failures": 0, "n": n,
        "cp_one_sided_95_upper_pct": 100.0 * fff.exact_zero_numerator_upper(n, alpha=ALPHA),
        "rule_of_three_pct": 100.0 * fff.rule_of_three_upper(n),
        "anytime_valid_upper_pct": 100.0 * fff.anytime_valid_zero_failure_upper(n, alpha=ALPHA),
        "wilks_content_95": fff.wilks_zero_violation_content(n, confidence=1.0 - ALPHA),
    }


def _gum_budget(d_pct: float, s_a_ana_pp: float, s_a_dig_pp: float, *, n_rep: int, settle_ms: float) -> dict[str, Any]:
    """JCGM 100:2008 GUM Type A + Type B expanded uncertainty budget (k=2) for analog duty."""
    # Type A (repeatability: single-obs s_A for MDF and s_A/sqrt(n) for mean)
    u_a_single = s_a_ana_pp
    u_a_mean = s_a_ana_pp / math.sqrt(max(1, n_rep))
    # Type B (rectangular -> / sqrt(3)):
    # 1. DMM V_3V3_B1 accuracy (generic 3.5-digit DMM +/-0.8% + 2 digits on 20 V range = +/-0.04627 V)
    dmm_half_width_v = 0.008 * VREF_B1_V + 0.020
    u_vref_pp = d_pct * ((dmm_half_width_v / math.sqrt(3.0)) / VREF_B1_V)
    # 2. ADS1115 internal reference/gain error (TI SBAS444: +/-0.15% max @ 25 C, rectangular)
    u_ads_gain_pp = d_pct * (0.0015 / math.sqrt(3.0))
    # 3. ADS1115 offset (TI SBAS444: +/-3 LSB max @ 125 uV = 0.375 mV) + 1/8 LSB avg quantization
    u_ads_off_var_pp2 = ((0.000375 / VREF_B1_V * 100.0) / math.sqrt(3.0)) ** 2
    u_ads_lsb_var_pp2 = ((0.000125 / 8.0 / VREF_B1_V * 100.0) / math.sqrt(12.0)) ** 2
    u_ads_off_comb_pp = math.sqrt(u_ads_off_var_pp2 + u_ads_lsb_var_pp2)
    # 4. Single-ended loading: R1 +/-5% and Z_in_SE = Z_CM || Z_DIFF (~4.286 MOhm, +/-20%) in quadrature (JCGM 100:2008)
    u_r1_load = d_pct * (R1_OHM * 0.05 / Z_IN_SE_TYP_OHM) / math.sqrt(3.0)
    u_zin_load = d_pct * (R1_OHM * 0.20 / Z_IN_SE_TYP_OHM) / math.sqrt(3.0)
    u_r_load_pp = math.sqrt(u_r1_load * u_r1_load + u_zin_load * u_zin_load)
    # 5. Exact periodic square-wave RC ripple (unaveraged conservative bound, 1/(2*sqrt(3)))
    d_frac = max(0.0, min(1.0, d_pct / 100.0))
    x = 1.0 / RC_TAU_MS  # 1 ms PWM period / tau_ms
    denom = 1.0 - math.exp(-x)
    if 0.0 < d_frac < 1.0 and denom > 1e-12:
        atten = Z_IN_SE_TYP_OHM / (R1_OHM + Z_IN_SE_TYP_OHM)
        ripple_pp_v = (
            VREF_B1_V * atten
            * (1.0 - math.exp(-d_frac * x))
            * (1.0 - math.exp(-(1.0 - d_frac) * x))
            / denom
        )
    else:
        ripple_pp_v = 0.0
    u_ripple_pp = (ripple_pp_v / VREF_B1_V * 100.0) / (2.0 * math.sqrt(3.0))
    # 6. Residual RC transient from cfg settle + 10 ms capture + 6.4385 ms ADS1115 midpoint (12.877 ms / 2)
    t_eff_ms = settle_ms + 10.0 + ADC_MID_MS
    tau_wc_ms = RC_TAU_MS * 1.05  # R1 +5% upper tolerance
    u_settle_pp = (100.0 * math.exp(-t_eff_ms / tau_wc_ms)) / math.sqrt(3.0)
    # 7. LEDC 10-bit quantization (1/1024 / sqrt(12))
    u_quant_pp = (100.0 / 1024.0) / math.sqrt(12.0)

    u_b_pp = math.sqrt(
        sum(
            c * c
            for c in (u_vref_pp, u_ads_gain_pp, u_ads_off_comb_pp, u_r_load_pp, u_ripple_pp, u_settle_pp, u_quant_pp)
        )
    )
    u_c_single = math.sqrt(u_a_single * u_a_single + u_b_pp * u_b_pp)
    u_c_mean = math.sqrt(u_a_mean * u_a_mean + u_b_pp * u_b_pp)
    df_a = max(1, n_rep - 1)
    nu_eff_single = (u_c_single**4) / ((u_a_single**4) / df_a) if u_a_single > 0.0 else math.inf
    nu_eff_mean = (u_c_mean**4) / ((u_a_mean**4) / df_a) if u_a_mean > 0.0 else math.inf
    # JCGM 101:2008 deterministic Monte Carlo convolution (200,000 draws, centered at nominal divider drop)
    rng = np.random.default_rng(20261228 + round(d_pct * 100) + round(settle_ms))
    n_mc = 200_000
    a_vref = d_pct * (dmm_half_width_v / VREF_B1_V)
    a_gain = d_pct * 0.0015
    a_off = 0.000375 / VREF_B1_V * 100.0
    a_lsb = 0.000125 / 8.0 / VREF_B1_V * 100.0 * 0.5
    a_r1 = d_pct * (R1_OHM * 0.05 / Z_IN_SE_TYP_OHM)
    a_zin = d_pct * (R1_OHM * 0.20 / Z_IN_SE_TYP_OHM)
    a_rip = (ripple_pp_v / VREF_B1_V * 100.0) * 0.5
    a_set = 100.0 * math.exp(-t_eff_ms / tau_wc_ms)
    a_q = (100.0 / 1024.0) * 0.5
    draws = (
        rng.normal(0.0, u_a_single, n_mc)
        + rng.uniform(-a_vref, a_vref, n_mc)
        + rng.uniform(-a_gain, a_gain, n_mc)
        + rng.uniform(-a_off, a_off, n_mc)
        + rng.uniform(-a_lsb, a_lsb, n_mc)
        + rng.uniform(-a_r1, a_r1, n_mc)
        + rng.uniform(-a_zin, a_zin, n_mc)
        + rng.uniform(-a_rip, a_rip, n_mc)
        + rng.uniform(-a_set, a_set, n_mc)
        + rng.uniform(-a_q, a_q, n_mc)
    )
    mc_half_95 = float(0.5 * (np.quantile(draws, 0.975) - np.quantile(draws, 0.025)))
    gum_cov = float(np.mean(np.abs(draws) <= 2.0 * u_c_single))
    var_tot = u_c_single * u_c_single if u_c_single > 0.0 else 1.0
    return {
        "duty_pct": d_pct,
        "z_in_se_typ_ohm": Z_IN_SE_TYP_OHM,
        "nominal_divider_drop_pp": -d_pct * (R1_OHM / (R1_OHM + Z_IN_SE_TYP_OHM)),
        "settle_plus_capture_plus_adc_mid_ms": t_eff_ms,
        "adc_mid_ms": ADC_MID_MS,
        "dmm_assumed_half_width_v": dmm_half_width_v,
        "u_a_single_pp": u_a_single,
        "u_a_mean_pp": u_a_mean,
        "u_a_dig_single_pp": s_a_dig_pp,
        "u_vref_dmm_pp": u_vref_pp,
        "u_vref_dmm_var_share_pct": 100.0 * (u_vref_pp * u_vref_pp) / var_tot,
        "u_ads_gain_pp": u_ads_gain_pp,
        "u_ads_offset_and_lsb_pp": u_ads_off_comb_pp,
        "u_r1_zin_se_load_pp": u_r_load_pp,
        "ripple_pp_mv_exact": ripple_pp_v * 1000.0,
        "u_ripple_pp": u_ripple_pp,
        "u_ripple_var_share_pct": 100.0 * (u_ripple_pp * u_ripple_pp) / var_tot,
        "u_settle_transient_pp": u_settle_pp,
        "u_quant_10bit_pp": u_quant_pp,
        "u_b_combined_pp": u_b_pp,
        "u_c_single_pp": u_c_single,
        "U_k2_single_pp": 2.0 * u_c_single,
        "u_c_mean_pp": u_c_mean,
        "U_k2_mean_pp": 2.0 * u_c_mean,
        "jcgm101_mc_half_95_single_pp": mc_half_95,
        "gum_k2_mc_empirical_coverage": gum_cov,
        "nu_eff_single_formal": nu_eff_single if math.isfinite(nu_eff_single) else None,
        "nu_eff_mean_formal": nu_eff_mean if math.isfinite(nu_eff_mean) else None,
        "annex_g65_rectangular_dominant_caveat": True,
    }


def _recomp_lat(vals: Sequence[float]) -> dict[str, float | int]:
    return {
        "count": len(vals), "min_us": float(min(vals)),
        "median_us": float(statistics.median(vals)),
        "p95_us": _pct(vals, 95.0), "p99_us": _pct(vals, 99.0),
        "max_us": float(max(vals)), "mean_us": float(statistics.fmean(vals)),
    }


def _cusum_block(res: Sequence[float], sigma0_a: float, *, floor_pp: float, h: float = 5.0) -> dict[str, Any]:
    out = fff.cusum_two_sided(res, k=0.5, h=h, sigma0=sigma0_a, sigma0_floor=floor_pp, reset_on_alarm=True)
    return {
        "n": len(res), "sigma0_a": sigma0_a, "sigma0_floor": floor_pp,
        "sigma0_effective": out.sigma0_effective, "h": h,
        "alarm_count": len(out.alarm_indices), "first_alarm_index": out.first_alarm_index,
        "max_pos": max(out.s_pos) if out.s_pos else 0.0,
        "max_neg": max(out.s_neg) if out.s_neg else 0.0,
        "rho1": out.rho1, "rho1_detrended": out.rho1_detrended,
        "ar1_warning": bool(out.ar1_warning),
        "linear_trend_warning": bool(out.linear_trend_warning),
    }


def _summarize_sweep_block(steps: Sequence[dict[str, Any]], label: str) -> dict[str, Any]:
    y_true = [int(s["oracle_mode"]) != 0 for s in steps]
    y_pred = [int(s["board2"]["step_fault_flag"]) != 0 for s in steps]
    fd = fault_detection_metrics(y_true, y_pred)
    cells = {
        f"m{m}_f{f}_{gf}": int(c)
        for (m, f, gf), c in sorted(
            Counter((int(s["oracle_mode"]), int(s["board2"]["step_fault_flag"]), str(s["board2"]["guard_fault"])) for s in steps).items()
        )
    }
    m3 = [s for s in steps if int(s["oracle_mode"]) == 3]
    # Dual-channel (actual step_fault_flag) vs ADS1115-only (|duty_pct_analog - expected_1024| > 5.0 pp)
    a_b = b_d_only = c_a_only = d_n = 0
    for s in m3:
        dig_hit = int(s["board2"]["step_fault_flag"]) != 0
        ana_hit = abs(float(s["board2"]["duty_pct_analog"]) - _d1024(int(s["board1"]["duty_cmd"]))) > 5.0
        if dig_hit and ana_hit:
            a_b += 1
        elif dig_hit and not ana_hit:
            b_d_only += 1
        elif not dig_hit and ana_hit:
            c_a_only += 1
        else:
            d_n += 1
    mc = fff.exact_mcnemar_test(a_b, b_d_only, c_a_only, d_n)
    # Cluster-aware session-level exact binomial and mid-p McNemar (Fagerland et al., 2013)
    by_sess: dict[int, list[tuple[bool, bool]]] = {}
    for s in m3:
        dig_hit = int(s["board2"]["step_fault_flag"]) != 0
        ana_hit = abs(float(s["board2"]["duty_pct_analog"]) - _d1024(int(s["board1"]["duty_cmd"]))) > 5.0
        by_sess.setdefault(int(s["seed"]), []).append((dig_hit, ana_hit))
    sb = sc = 0
    for pairs in by_sess.values():
        d_any = any(dh for dh, _ in pairs)
        a_any = any(ah for _, ah in pairs)
        if d_any and not a_any:
            sb += 1
        elif not d_any and a_any:
            sc += 1
    sn = sb + sc
    if sn > 0:
        mc_s = fff.exact_mcnemar_test(0, sb, sc, 0)
        k_min = min(sb, sc)
        mid_p = 0.5 * math.comb(sn, k_min) * (0.5**sn) + math.fsum(
            math.comb(sn, i) * (0.5**sn) for i in range(k_min)
        )
        mid_p_two = min(1.0, 2.0 * mid_p)
        sess_mc = {
            "n_sessions": len(by_sess),
            "discordant_b_c": [sb, sc],
            "exact_p_value": float(mc_s.p_value),
            "mid_p_value": float(mid_p_two),
        }
    else:
        sess_mc = None
    m0 = [s for s in steps if int(s["oracle_mode"]) == 0]
    ana_res0 = [float(s["board2"]["duty_pct_analog"]) - _d1024(int(s["board1"]["duty_cmd"])) for s in m0]
    dig_res0 = [float(s["board2"]["duty_pct_digital"]) - _d1024(int(s["board1"]["duty_cmd"])) for s in m0]
    x_ch_0 = [float(s["board2"]["cross_channel_delta_pct"]) for s in m0]
    return {
        "label": label, "n_steps": len(steps),
        "fault_detection": fd, "cell_counts": cells,
        "mode3_dual_vs_ads1115_only_mcnemar": {
            "table_a_b_c_d": [a_b, b_d_only, c_a_only, d_n],
            "p_value": float(mc.p_value),
            "odds_ratio": float(mc.odds_ratio),
            "odds_ratio_haldane_anscombe_0p5": float((b_d_only + 0.5) / (c_a_only + 0.5)),
            "session_level": sess_mc,
        },
        "clean_mode0_digital_res_1024": _stats(dig_res0),
        "clean_mode0_analog_res_1024": _stats(ana_res0),
        "clean_mode0_cross_channel_delta_pct": _stats(x_ch_0),
        "analog_not_ok_count": sum(1 for s in steps if s["board2"]["analog_status"] != "ok"),
        "analog_overrange_count": sum(1 for s in steps if s["board2"].get("overrange") is True),
    }


def main() -> int:
    all_files = sorted(DATA_DIR.iterdir())
    jsonl_files = [f for f in all_files if f.suffix == ".jsonl"]
    diag_file = DATA_DIR / "d2_metrology_cliff_and_diagnostics.json"
    assert len(jsonl_files) == 43 and diag_file.is_file(), f"Unexpected file count: {len(jsonl_files)}"

    blocks: dict[str, list[dict[str, Any]]] = {
        "blind_50ms": [], "nonblind_50ms": [], "nonblind_100ms": [], "clean_40_ramp": [],
    }
    file_hashes: list[dict[str, Any]] = []
    tot_crc_b1 = tot_crc_b2 = 0
    tot_analog_bad = 0
    b1_lats_all: list[float] = []
    b2_durs_50: list[float] = []
    b2_durs_100: list[float] = []
    seeds_seen: set[int] = set()
    clean40_by_name: dict[str, list[dict[str, Any]]] = {}

    for f in jsonl_files:
        recs = _load_jsonl(f)
        prov, summ = recs[0], recs[-1]
        steps = [r for r in recs if r.get("record_type") == "step"]
        assert prov["provenance"]["board1"]["mac"].lower() == EXPECTED_B1_MAC
        assert prov["provenance"]["board2"]["mac"].lower() == EXPECTED_B2_MAC
        assert prov["provenance"]["board1"]["firmware_sha256"] == EXPECTED_B1_FW
        assert prov["provenance"]["board2"]["firmware_sha256"] == EXPECTED_B2_FW
        assert summ["complete"] is True and summ["error"] is None
        assert summ["steps_written"] == summ["steps_requested"] == len(steps) == 40
        seeds_seen.add(int(prov["seed"]))
        crc1 = sum(int(s["board1"]["crc_errors"]) for s in steps)
        crc2 = sum(int(s["board2"]["crc_errors"]) for s in steps)
        abad = sum(1 for s in steps if s["board2"]["analog_status"] != "ok")
        tot_crc_b1 += crc1
        tot_crc_b2 += crc2
        tot_analog_bad += abad
        bl = [float(s["board1"]["latency_us"]) for s in steps]
        bd = [float(s["board2"]["meas_duration_us"]) for s in steps]
        rb1 = _recomp_lat(bl)
        rb2 = _recomp_lat(bd)
        d1 = max(abs(float(rb1[k]) - float(summ["b1_latency_us_summary"][k])) for k in rb1)
        d2 = max(abs(float(rb2[k]) - float(summ["b2_meas_duration_us_summary"][k])) for k in rb2)
        assert d1 <= 1e-12 and d2 <= 1e-12, f"{f.name}: lat diff ({d1}, {d2})"
        b1_lats_all.extend(bl)
        if prov["guardian_cfg"]["analog_settle_us"] == 50_000:
            b2_durs_50.extend(bd)
        else:
            b2_durs_100.extend(bd)
        blk = str(prov["block"])
        blocks[blk].extend(steps)
        if blk == "clean_40_ramp":
            clean40_by_name[f.stem] = steps
        file_hashes.append({
            "file": f.name, "block": blk, "seed": int(prov["seed"]),
            "bytes": f.stat().st_size, "sha256": _sha256(f),
            "steps": len(steps), "crc_b1": crc1, "crc_b2": crc2,
            "analog_bad": abad, "max_lat_diff": max(d1, d2),
        })

    diag = json.loads(diag_file.read_text(encoding="utf-8"))
    file_hashes.append({"file": diag_file.name, "block": "diagnostics", "bytes": diag_file.stat().st_size, "sha256": _sha256(diag_file)})

    # Block A, B, C
    res_a = _summarize_sweep_block(blocks["blind_50ms"], "blind_50ms_10x40")
    res_b = _summarize_sweep_block(blocks["nonblind_50ms"], "nonblind_50ms_20x40")
    res_c = _summarize_sweep_block(blocks["nonblind_100ms"], "nonblind_100ms_10x40")
    nb_pooled = [*blocks["nonblind_50ms"], *blocks["nonblind_100ms"]]
    res_nb = _summarize_sweep_block(nb_pooled, "nonblind_pooled_30x40")

    # Block G: stationary 3x60 baselines (50 ms & 100 ms) + GUM + exploratory TOST + raw CUSUM
    stat_res: dict[str, Any] = {}
    stat_step_count = 0
    var_a_rep_by_settle: dict[str, float] = {}
    var_d_rep_by_settle: dict[str, float] = {}
    stat_raw_ana: dict[tuple[str, str], list[float]] = {}
    stat_ref_1024: dict[tuple[str, str], float] = {}
    for skey, sblk in diag["stationary_baselines"].items():
        settle_ms = 50.0 if "50ms" in skey else 100.0
        stat_res[skey] = {}
        ss_a = 0.0
        ss_d = 0.0
        df_rep = 0
        for lbl, item in sblk.items():
            rows = item["steps"]
            stat_step_count += len(rows)
            dc = int(item["duty_target"])
            ref1024 = _d1024(dc)
            ref1023 = _d1023(dc)
            dig = [float(r["board2"]["duty_pct_digital"]) for r in rows]
            ana = [float(r["board2"]["duty_pct_analog"]) for r in rows]
            stat_raw_ana[(skey, lbl)] = ana
            stat_ref_1024[(skey, lbl)] = ref1024
            dig_r1024 = [x - ref1024 for x in dig]
            ana_r1024 = [x - ref1024 for x in ana]
            dig_r1023 = [x - ref1023 for x in dig]
            ana_r1023 = [x - ref1023 for x in ana]
            diff_ad = [a - d for a, d in zip(ana, dig, strict=True)]
            sd_d = _stats(dig_r1024)["sd_ddof1"]
            sd_a = _stats(ana_r1024)["sd_ddof1"]
            if len(rows) > 1:
                ss_a += (len(rows) - 1) * sd_a * sd_a
                ss_d += (len(rows) - 1) * sd_d * sd_d
                df_rep += len(rows) - 1
            tost = {}
            if _genesis_tost is not None:
                for margin in (1.0, 2.0, 5.0):
                    t = _genesis_tost(diff_ad, -margin, margin)
                    p_tost = max(float(t.p_lower), float(t.p_upper))
                    tost[f"pm_{margin:.1f}pp"] = {
                        "mean": float(t.mean), "p_tost": p_tost,
                        "ci_low": float(t.ci_low), "ci_high": float(t.ci_high),
                        "equivalent": bool(p_tost < ALPHA),
                    }
            mdf_out = fff.evaluate_detectability_frontier(
                [i * 0.25 for i in range(-40, 41)],
                tol_pp=5.0, bias_pp=_stats(ana_r1024)["mean"],
                noise_sigma_pp=max(sd_a, 0.25), target_pod=0.9,
                duty_cmd_pct=ref1024, clamp_duty_bounds=(0.0, 100.0),
            )
            stat_res[skey][lbl] = {
                "duty_target": dc, "ref_1024_pct": ref1024, "n": len(rows),
                "fp_count": sum(1 for r in rows if int(r["board2"]["step_fault_flag"]) != 0),
                "digital_res_1024": _stats(dig_r1024),
                "analog_res_1024": _stats(ana_r1024),
                "digital_res_1023": _stats(dig_r1023),
                "analog_res_1023": _stats(ana_r1023),
                "analog_minus_digital_pp": _stats(diff_ad),
                "digital_rho1": fff.lag1_autocorrelation(dig_r1024),
                "analog_rho1": fff.lag1_autocorrelation(ana_r1024),
                "voltage_v": _stats([float(r["board2"]["voltage_v"]) for r in rows]),
                "cusum_dig_unfloored_1024": _cusum_block(dig_r1024, sd_d, floor_pp=1e-6),
                "cusum_dig_floored_1024": _cusum_block(dig_r1024, sd_d, floor_pp=0.25),
                "cusum_dig_unfloored_1023": _cusum_block(dig_r1023, _stats(dig_r1023)["sd_ddof1"], floor_pp=1e-6),
                "cusum_ana_unfloored_1024": _cusum_block(ana_r1024, sd_a, floor_pp=1e-6),
                "cusum_ana_floored_1024": _cusum_block(ana_r1024, sd_a, floor_pp=0.25),
                "gum_budget_k2": _gum_budget(ref1024, sd_a, sd_d, n_rep=len(rows), settle_ms=settle_ms),
                "exploratory_tost_analog_vs_digital": tost,
                "mdf90_plugin": {
                    "sigma_used_pp": max(sd_a, 0.25),
                    "bias_pp": _stats(ana_r1024)["mean"],
                    "mdf_90_pp": mdf_out.mdf_90_pp,
                    "mdf_90_neg_pp": mdf_out.mdf_90_neg_pp,
                    "mdf_90_pos_pp": mdf_out.mdf_90_pos_pp,
                    "far_at_zero": mdf_out.far_at_zero,
                    "high_far_warning": bool(mdf_out.high_far_warning),
                    "blind_band_pp": list(mdf_out.blind_band_pp),
                },
            }
        var_a_rep_by_settle[skey] = ss_a / df_rep if df_rep > 0 else 0.0
        var_d_rep_by_settle[skey] = ss_d / df_rep if df_rep > 0 else 0.0

    # Block H: 13-point linearity sweep (50 ms & 100 ms), Deming lambda from Block G Type A repeatability
    lin_res: dict[str, Any] = {}
    lin_step_count = 0
    for skey, rows in diag["linearity_sweep_13pt"].items():
        lin_step_count += len(rows)
        dcs = [int(r["board1"]["duty_cmd"]) for r in rows]
        ref1024 = [_d1024(dc) for dc in dcs]
        ref1023 = [_d1023(dc) for dc in dcs]
        dig = [float(r["board2"]["duty_pct_digital"]) for r in rows]
        ana = [float(r["board2"]["duty_pct_analog"]) for r in rows]
        volts = [float(r["board2"]["voltage_v"]) for r in rows]
        int_idx = [i for i, dc in enumerate(dcs) if dc not in (0, PWM_MAX)]
        r_ref_int = [ref1024[i] for i in int_idx]
        r_ref1023_int = [ref1023[i] for i in int_idx]
        r_dig_int = [dig[i] for i in int_idx]
        var_a_rep = var_a_rep_by_settle.get(skey, 0.0)
        var_d_rep = var_d_rep_by_settle.get(skey, 0.0)
        if var_d_rep > 0.0 and var_a_rep > 0.0:
            lam = var_a_rep / var_d_rep
            lam_src = "block_g_type_a_repeatability_var_analog_over_var_digital"
        else:
            lam = 1.0
            lam_src = "fallback_1.0_zero_repeatability_variance"
        # n=13 level-mean Passing-Bablok & Deming (removes within-level replicate clustering)
        by_dc: dict[int, list[tuple[float, float, float]]] = {}
        for dc, d_val, a_val, v_val in zip(dcs, dig, ana, volts, strict=True):
            by_dc.setdefault(dc, []).append((d_val, a_val, v_val))
        lvl_dcs = sorted(by_dc)
        lvl_dig = [math.fsum(t[0] for t in by_dc[dc]) / len(by_dc[dc]) for dc in lvl_dcs]
        lvl_ana = [math.fsum(t[1] for t in by_dc[dc]) / len(by_dc[dc]) for dc in lvl_dcs]
        lvl_v = [math.fsum(t[2] for t in by_dc[dc]) / len(by_dc[dc]) for dc in lvl_dcs]
        lvl_frac1024 = [_d1024(dc) / 100.0 for dc in lvl_dcs]
        lvl_lin = _ols_fit(lvl_frac1024, lvl_v)
        lvl_res_mv = {
            str(dc): (v - (lvl_lin["intercept"] + lvl_lin["slope"] * f)) * 1000.0
            for dc, f, v in zip(lvl_dcs, lvl_frac1024, lvl_v, strict=True)
        }
        # Quadratic bow fit b0 + b1*d + b2*d*(1-d) on d = 0..980 (excludes promoted d=1023 endpoint)
        idx_sub = [i for i, dc in enumerate(lvl_dcs) if dc < PWM_MAX]
        design = np.column_stack([
            np.ones(len(idx_sub)),
            np.array([lvl_frac1024[i] for i in idx_sub]),
            np.array([lvl_frac1024[i] * (1.0 - lvl_frac1024[i]) for i in idx_sub]),
        ])
        y_sub = np.array([lvl_v[i] for i in idx_sub])
        lin_sub = _ols_fit([lvl_frac1024[i] for i in idx_sub], [lvl_v[i] for i in idx_sub])
        beta_q, *_ = np.linalg.lstsq(design, y_sub, rcond=None)
        res_q = y_sub - design @ beta_q
        v_1023_mean = math.fsum(t[2] for t in by_dc[PWM_MAX]) / len(by_dc[PWM_MAX])
        pred_1023_raw = lin_sub["intercept"] + lin_sub["slope"] * (PWM_MAX / float(PWM_MOD))
        pred_1023_full = lin_sub["intercept"] + lin_sub["slope"] * 1.0
        lin_res[skey] = {
            "n": len(rows), "n_interior": len(int_idx),
            "fp_count": sum(1 for r in rows if int(r["board2"]["step_fault_flag"]) != 0),
            "digital_interior_rmse_1024_pp": _rmse(r_dig_int, r_ref_int),
            "digital_interior_rmse_1023_pp": _rmse(r_dig_int, r_ref1023_int),
            "digital_interior_ccc_1024": lins_ccc(r_ref_int, r_dig_int),
            "analog_all_rmse_1024_pp": _rmse(ana, ref1024),
            "analog_all_bias_1024_pp": math.fsum(a - r for a, r in zip(ana, ref1024, strict=True)) / len(ana),
            "analog_bland_altman_vs_ref1024": bland_altman_stats(ref1024, ana),
            "analog_ccc_vs_ref1024": lins_ccc(ref1024, ana),
            "analog_vs_digital_bland_altman": bland_altman_stats(dig, ana),
            "analog_vs_digital_ccc": lins_ccc(dig, ana),
            "ols_voltage_vs_frac1024": _ols_fit([r / 100.0 for r in ref1024], volts),
            "ols_voltage_13mean_residuals_mv": lvl_res_mv,
            "ledc_1023_promotion_and_bow_fit_0_to_980": {
                "lin_0_980_slope_v": lin_sub["slope"],
                "lin_0_980_intercept_mv": lin_sub["intercept"] * 1000.0,
                "lin_0_980_rmse_mv": lin_sub["residual_rmse"] * 1000.0,
                "d1023_err_vs_1023_over_1024_mv": (v_1023_mean - pred_1023_raw) * 1000.0,
                "d1023_err_vs_1024_over_1024_mv": (v_1023_mean - pred_1023_full) * 1000.0,
                "quad_b0_mv": float(beta_q[0]) * 1000.0,
                "quad_b1_v": float(beta_q[1]),
                "quad_b2_d_1md_mv": float(beta_q[2]) * 1000.0,
                "quad_midscale_sag_mv": float(beta_q[2]) * 250.0,
                "quad_rmse_mv": float(np.sqrt(np.mean(res_q * res_q))) * 1000.0,
                "d1023_err_vs_quad_mv": (v_1023_mean - float(beta_q[0] + beta_q[1])) * 1000.0,
            },
            "ols_analog_pct_vs_ref1024": _ols_fit(ref1024, ana),
            "passing_bablok_analog_vs_digital": _passing_bablok(dig, ana),
            "passing_bablok_level_means_n13": _passing_bablok(lvl_dig, lvl_ana),
            "deming_analog_vs_digital": {
                **_deming(dig, ana, lam),
                "lambda_source": lam_src,
                "var_analog_rep_pp2": var_a_rep,
                "var_digital_rep_pp2": var_d_rep,
            },
            "deming_level_means_n13": _deming(lvl_dig, lvl_ana, lam),
            "endpoint_d0_volts": _stats([v for d, v in zip(dcs, volts, strict=True) if d == 0]),
            "endpoint_d1023_volts": _stats([v for d, v in zip(dcs, volts, strict=True) if d == 1023]),
        }

    # Out-of-sample Block H linear calibration applied to Block G (matched settle) & Block F (50 ms)
    block_g_cusum_totals = {
        "n_steps_total": stat_step_count,
        "dig_unfloored_1024": 0,
        "dig_floored_0p25_1024": 0,
        "ana_raw_unfloored_1024": 0,
        "ana_raw_floored_0p25_1024": 0,
        "ana_cal_unfloored_1024": 0,
        "ana_cal_floored_0p25_1024": 0,
    }
    for skey, sblk in stat_res.items():
        fit = lin_res[skey]["ols_analog_pct_vs_ref1024"]
        slope_h, int_h = float(fit["slope"]), float(fit["intercept"])
        for lbl, entry in sblk.items():
            ref1024 = stat_ref_1024[(skey, lbl)]
            ana_cal_r = [((a - int_h) / slope_h) - ref1024 for a in stat_raw_ana[(skey, lbl)]]
            sd_ac = _stats(ana_cal_r)["sd_ddof1"]
            c_un = _cusum_block(ana_cal_r, sd_ac, floor_pp=1e-6)
            c_fl = _cusum_block(ana_cal_r, sd_ac, floor_pp=0.25)
            entry["analog_cal_res_1024"] = _stats(ana_cal_r)
            entry["analog_cal_rho1"] = fff.lag1_autocorrelation(ana_cal_r)
            entry["cusum_ana_cal_unfloored_1024"] = c_un
            entry["cusum_ana_cal_floored_1024"] = c_fl
            block_g_cusum_totals["dig_unfloored_1024"] += int(entry["cusum_dig_unfloored_1024"]["alarm_count"])
            block_g_cusum_totals["dig_floored_0p25_1024"] += int(entry["cusum_dig_floored_1024"]["alarm_count"])
            block_g_cusum_totals["ana_raw_unfloored_1024"] += int(entry["cusum_ana_unfloored_1024"]["alarm_count"])
            block_g_cusum_totals["ana_raw_floored_0p25_1024"] += int(entry["cusum_ana_floored_1024"]["alarm_count"])
            block_g_cusum_totals["ana_cal_unfloored_1024"] += int(c_un["alarm_count"])
            block_g_cusum_totals["ana_cal_floored_0p25_1024"] += int(c_fl["alarm_count"])

    # Block F: clean_40 ramps (all acquired at analog_settle_us = 50000 -> Block H settle_50ms calibration)
    fit_50 = lin_res["settle_50ms"]["ols_analog_pct_vs_ref1024"]
    slope_50, int_50 = float(fit_50["slope"]), float(fit_50["intercept"])
    clean40_res: dict[str, Any] = {}
    for kname, steps in sorted(clean40_by_name.items()):
        dig_r = [float(s["board2"]["duty_pct_digital"]) - _d1024(int(s["board1"]["duty_cmd"])) for s in steps]
        ana_r = [float(s["board2"]["duty_pct_analog"]) - _d1024(int(s["board1"]["duty_cmd"])) for s in steps]
        ana_cal_r = [
            ((float(s["board2"]["duty_pct_analog"]) - int_50) / slope_50) - _d1024(int(s["board1"]["duty_cmd"]))
            for s in steps
        ]
        dcs = [int(s["board1"]["duty_cmd"]) for s in steps]
        sd_d = _stats(dig_r)["sd_ddof1"]
        sd_a = _stats(ana_r)["sd_ddof1"]
        sd_ac = _stats(ana_cal_r)["sd_ddof1"]
        r1_d = fff.lag1_autocorrelation(dig_r)
        r1_a = fff.lag1_autocorrelation(ana_r)
        r1_ac = fff.lag1_autocorrelation(ana_cal_r)
        r1_d_mp = fff.lag1_autocorr_marriott_pope(dig_r)
        r1_a_mp = fff.lag1_autocorr_marriott_pope(ana_r)
        r1_ac_mp = fff.lag1_autocorr_marriott_pope(ana_cal_r)
        clean40_res[kname] = {
            "n": len(steps), "duty_cmd_min_max": [min(dcs), max(dcs)],
            "duty_cmd_final": dcs[-1],
            "fp_count": sum(1 for s in steps if int(s["board2"]["step_fault_flag"]) != 0),
            "digital_res_1024": _stats(dig_r),
            "analog_res_1024": _stats(ana_r),
            "analog_cal_res_1024": _stats(ana_cal_r),
            "digital_rho1": r1_d, "digital_rho1_mp": r1_d_mp,
            "digital_neff": fff.effective_sample_size_ar1(len(dig_r), max(0.0, r1_d)),
            "digital_neff_mp": fff.effective_sample_size_ar1(len(dig_r), max(0.0, r1_d_mp)),
            "analog_rho1": r1_a, "analog_rho1_mp": r1_a_mp,
            "analog_neff": fff.effective_sample_size_ar1(len(ana_r), max(0.0, r1_a)),
            "analog_neff_mp": fff.effective_sample_size_ar1(len(ana_r), max(0.0, r1_a_mp)),
            "analog_cal_rho1": r1_ac, "analog_cal_rho1_mp": r1_ac_mp,
            "analog_cal_neff": fff.effective_sample_size_ar1(len(ana_cal_r), max(0.0, r1_ac)),
            "analog_cal_neff_mp": fff.effective_sample_size_ar1(len(ana_cal_r), max(0.0, r1_ac_mp)),
            "cusum_dig_unfloored": _cusum_block(dig_r, sd_d, floor_pp=1e-6),
            "cusum_dig_floored_0p25": _cusum_block(dig_r, sd_d, floor_pp=0.25),
            "cusum_ana_unfloored": _cusum_block(ana_r, sd_a, floor_pp=1e-6),
            "cusum_ana_floored_0p25": _cusum_block(ana_r, sd_a, floor_pp=0.25),
            "cusum_ana_cal_unfloored": _cusum_block(ana_cal_r, sd_ac, floor_pp=1e-6),
            "cusum_ana_cal_floored_0p25": _cusum_block(ana_cal_r, sd_ac, floor_pp=0.25),
            "iob_after_final": float(steps[-1]["board1"]["iob_mu_after"]),
            "actual_feedback_sources": dict(Counter(str(s["actual_feedback_source"]) for s in steps)),
        }

    # Block D: Settle-time transient stress (5/50/100 ms)
    settle_res: dict[str, Any] = {}
    settle_step_count = 0
    for skey, reps in diag["settle_transient_stress"].items():
        all_s = [s for rep in reps for s in rep["steps"]]
        settle_step_count += len(all_s)
        ch_dis = sum(1 for s in all_s if (int(s["board2"]["step_fault_flag"]) & 0x08) != 0)
        m0_after_m2 = [s for rep in reps for i, s in enumerate(rep["steps"]) if i > 0 and int(s["oracle_mode"]) == 0]
        m2_after_m0 = [s for rep in reps for i, s in enumerate(rep["steps"]) if i > 0 and int(s["oracle_mode"]) == 2]
        settle_res[skey] = {
            "n_steps": len(all_s),
            "ch_disagree_flag_0x08_count": ch_dis,
            "m0_after_m2_cross_delta_pct": _stats([float(s["board2"]["cross_channel_delta_pct"]) for s in m0_after_m2]),
            "m0_after_m2_analog_pct": _stats([float(s["board2"]["duty_pct_analog"]) for s in m0_after_m2]),
            "m2_after_m0_cross_delta_pct": _stats([float(s["board2"]["cross_channel_delta_pct"]) for s in m2_after_m0]),
            "m2_after_m0_analog_pct": _stats([float(s["board2"]["duty_pct_analog"]) for s in m2_after_m0]),
        }
    if "settle_5ms" in settle_res and "settle_100ms" in settle_res:
        m0_100 = settle_res["settle_100ms"]["m0_after_m2_analog_pct"]["mean"]
        m2_100 = settle_res["settle_100ms"]["m2_after_m0_analog_pct"]["mean"]
        span_pp = m2_100 - m0_100
        if span_pp > 0.0:
            rem_m0 = (settle_res["settle_5ms"]["m0_after_m2_analog_pct"]["mean"] - m0_100) / span_pp
            rem_m2 = (m2_100 - settle_res["settle_5ms"]["m2_after_m0_analog_pct"]["mean"]) / span_pp
            settle_res["settle_5ms"]["implied_residual_vs_100ms"] = {
                "step_span_pp": span_pp,
                "m0_after_m2_fraction_remaining": rem_m0,
                "m0_after_m2_implied_t_eff_ms_at_tau_9p467": -RC_TAU_MS * math.log(rem_m0) if rem_m0 > 0.0 else None,
                "m2_after_m0_fraction_remaining": rem_m2,
                "m2_after_m0_implied_t_eff_ms_at_tau_9p467": -RC_TAU_MS * math.log(rem_m2) if rem_m2 > 0.0 else None,
            }

    # Block E: vref_mv ablation
    vref_res: dict[str, Any] = {}
    vref_step_count = 0
    for skey, vmap in diag["vref_ablation"].items():
        vref_res[skey] = {}
        for vkey, rows in vmap.items():
            vref_step_count += len(rows)
            by_d: dict[str, Any] = {}
            for dc in (102, 512, 921, 1023):
                sub = [r for r in rows if int(r["board1"]["duty_cmd"]) == dc]
                ref = _d1024(dc)
                by_d[f"d{dc}"] = {
                    "analog_bias_pp": _stats([float(r["board2"]["duty_pct_analog"]) - ref for r in sub])["mean"],
                    "voltage_mean_v": _stats([float(r["board2"]["voltage_v"]) for r in sub])["mean"],
                    "fp_count": sum(1 for r in sub if int(r["board2"]["step_fault_flag"]) != 0),
                }
            vref_res[skey][vkey] = by_d

    # Block I: Aliasing cliff (9x20 = 180)
    cliff_res: dict[str, Any] = {}
    cliff_step_count = 0
    for lbl, item in diag["aliasing_cliff_20rep"].items():
        rows = item["steps"]
        cliff_step_count += len(rows)
        caught = sum(1 for r in rows if int(r["board2"]["step_fault_flag"]) != 0)
        flags = dict(Counter(int(r["board2"]["step_fault_flag"]) for r in rows))
        edges = dict(Counter(int(r["board2"]["edges"]) for r in rows))
        periods = dict(Counter(int(r["board2"]["periods"]) for r in rows))
        guard_faults = dict(Counter(str(r["board2"]["guard_fault"]) for r in rows))
        pmins = dict(Counter(int(r["board2"]["period_min_us"]) for r in rows))
        pmaxs = dict(Counter(int(r["board2"]["period_max_us"]) for r in rows))
        pus = _stats([float(r["board2"]["period_us"]) for r in rows])
        d_ana = _stats([float(r["board2"]["duty_pct_analog"]) for r in rows])
        d_dig = _stats([float(r["board2"]["duty_pct_digital"]) for r in rows])
        dc_t = int(item["duty_target"])
        m_t = int(item["mode"])
        freq_t = 1000.0 if m_t == 0 else 2000.0
        actual_w_us = ((1024 - dc_t) if dc_t > 512 else dc_t) / 1024.0 * (1_000_000.0 / freq_t)
        cliff_res[lbl] = {
            "mode": m_t, "duty_target": dc_t, "actual_pulse_or_notch_width_us": actual_w_us, "n": len(rows),
            "caught": caught, "escaped": len(rows) - caught,
            "flags": flags, "edges": edges,
            "periods": periods, "guard_fault": guard_faults,
            "period_us_stats": pus,
            "period_min_us": pmins, "period_max_us": pmaxs,
            "duty_digital_stats": d_dig, "duty_analog_stats": d_ana,
        }

    # Block J1: multi-duty 36
    md_rows = diag["multiduty_interior_36"]
    md_res = _summarize_sweep_block(md_rows, "multiduty_3x4x3")

    # Block J2: adversarial probe 120 (separating 2 null cases and all 4 DC-invariant cases)
    physically_null_cases = {"dc0_m1", "dc1023_m2"}
    dc_invariant_null_cases = {"dc0_m1", "dc0_m3", "dc1023_m2", "dc1023_m3"}
    probe_res: dict[str, Any] = {}
    probe_step_count = 0
    for bkey, rows in diag["observability_probe_120"].items():
        probe_step_count += len(rows)
        tp = sum(1 for r in rows if int(r["mode"]) != 0 and int(r["board2"]["step_fault_flag"]) != 0)
        fp = sum(1 for r in rows if int(r["mode"]) == 0 and int(r["board2"]["step_fault_flag"]) != 0)
        fn = sum(1 for r in rows if int(r["mode"]) != 0 and int(r["board2"]["step_fault_flag"]) == 0)
        tn = sum(1 for r in rows if int(r["mode"]) == 0 and int(r["board2"]["step_fault_flag"]) == 0)
        dist_rows = [r for r in rows if int(r["mode"]) != 0 and str(r["case"]) not in physically_null_cases]
        dist_tp = sum(1 for r in dist_rows if int(r["board2"]["step_fault_flag"]) != 0)
        dist_fn = len(dist_rows) - dist_tp
        dci_rows = [r for r in rows if int(r["mode"]) != 0 and str(r["case"]) not in dc_invariant_null_cases]
        dci_tp = sum(1 for r in dci_rows if int(r["board2"]["step_fault_flag"]) != 0)
        dci_fn = len(dci_rows) - dci_tp
        dc1_m0_fp = sum(1 for r in rows if str(r["case"]) == "dc1_m0" and int(r["board2"]["step_fault_flag"]) != 0)
        by_case: dict[str, Any] = {}
        for cname in sorted({str(r["case"]) for r in rows}):
            sub = [r for r in rows if r["case"] == cname]
            by_case[cname] = {
                "flags": dict(Counter(int(r["board2"]["step_fault_flag"]) for r in sub)),
                "edges": dict(Counter(int(r["board2"]["edges"]) for r in sub)),
                "periods": dict(Counter(int(r["board2"]["periods"]) for r in sub)),
            }
        probe_res[bkey] = {
            "n": len(rows), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "recall": tp / (tp + fn) if (tp + fn) else 0.0,
            "physically_null_cases_excluded": sorted(physically_null_cases),
            "distinguishable_tp": dist_tp,
            "distinguishable_fn": dist_fn,
            "distinguishable_total": len(dist_rows),
            "distinguishable_recall": dist_tp / len(dist_rows) if dist_rows else 0.0,
            "dc_invariant_cases_excluded": sorted(dc_invariant_null_cases),
            "excl4_tp": dci_tp,
            "excl4_fn": dci_fn,
            "excl4_total": len(dci_rows),
            "excl4_recall": dci_tp / len(dci_rows) if dci_rows else 0.0,
            "dc1_m0_fp_count": dc1_m0_fp,
            "by_case": by_case,
        }

    # Block K1: latch + K2: CRC-16
    latch_ok = 0
    latch_step_count = 0
    for rep in diag["latch_persistence_3x4"]:
        st = rep["steps"]
        latch_step_count += len(st)
        ok = (
            int(st[0]["board2"]["step_fault_flag"]) != 0
            and bool(st[0]["board2"]["session_fault_latched"]) is True
            and all(int(x["board2"]["step_fault_flag"]) == 0 and bool(x["board2"]["session_fault_latched"]) is True for x in st[1:])
            and rep["after_reset_latched"] is False
        )
        if ok:
            latch_ok += 1
    crc_k2 = diag["crc16_bad_frame_checks"]
    crc_b1_bad = sum(1 for x in crc_k2["board1"] if "bad_crc" in str(x["raw_resp"]))
    crc_b2_bad = sum(1 for x in crc_k2["board2"] if "bad_crc" in str(x["raw_resp"]))

    # Audit intra-diagnostics seed reuse across paired blocks (non-JSONL)
    diag_seed_locs: dict[int, set[str]] = {}

    def _walk_seeds(node: Any, path: str = "") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "seed" and isinstance(v, int) and not isinstance(v, bool):
                    diag_seed_locs.setdefault(v, set()).add(path.split("[")[0])
                _walk_seeds(v, f"{path}.{k}" if path else str(k))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                _walk_seeds(v, f"{path}[{i}]")

    _walk_seeds(diag)
    reused_diag_seeds = sorted(s for s, locs in diag_seed_locs.items() if len(locs) > 1)

    total_steps = (
        len(blocks["blind_50ms"]) + len(blocks["nonblind_50ms"]) + len(blocks["nonblind_100ms"])
        + len(blocks["clean_40_ramp"]) + stat_step_count + lin_step_count + settle_step_count
        + vref_step_count + cliff_step_count + len(md_rows) + probe_step_count + latch_step_count
    )

    summary = {
        "schema_version": "stage2_dual_board_pwm_rc_ads1115_analysis_v3",
        "generated_utc": datetime.now(UTC).isoformat(),
        "status_tag": "BENCH_EXECUTED",
        "n_source_files": len(file_hashes),
        "n_total_steps": total_steps,
        "hardware_identity": {
            "board1_dut": {"port": "COM6", "mac": EXPECTED_B1_MAC, "firmware_sha256": EXPECTED_B1_FW, "swarm": "0.13.0/b1cd7dd"},
            "board2_guardian": {"port": "COM14", "mac": EXPECTED_B2_MAC, "firmware_sha256": EXPECTED_B2_FW, "swarm": "0.14.0/50f2d86 (tagged)", "sda": 14, "scl": 47, "ads1115": "0x48/8x/0xC3E3"},
            "dmm_metrology": diag["dmm_metrology"],
            "followup_dmm_check_2026_12_28": {
                "gnd_b1_minus_b2_mv": 1.0,
                "board1_v_3v3_v": 3.291,
                "board2_v_3v3_v": 3.310,
                "pwm_active_during_check": False,
                "gpio21_and_a0_at_d1023": "NOT_MEASURED",
                "note": "GND offset is only 1 mV; Board 1 3V3 read 3.291 V (+7 mV vs 3.284 V pre-assembly), so unloaded rail drift does not explain the -39.4 mV endpoint deficit.",
            },
        },
        "integrity": {
            "total_crc_errors_b1": tot_crc_b1,
            "total_crc_errors_b2": tot_crc_b2,
            "total_jsonl_analog_not_ok": tot_analog_bad,
            "n_jsonl_sessions_verified": len(jsonl_files),
            "seeds_jsonl_disjoint_from_prior": all(s >= 10101 for s in seeds_seen),
            "intra_diag_seed_reuse": {
                "reused_seed_count": len(reused_diag_seeds),
                "diag_seed_min_max": [min(diag_seed_locs), max(diag_seed_locs)] if diag_seed_locs else [],
                "note": "Paired settle/mode diagnostic blocks inside d2_metrology_cliff_and_diagnostics.json intentionally share seeds 10301..10703 across conditions; JSONL session seeds (10101..10203) are strictly unique.",
            },
        },
        "block_a_blind_50ms": res_a,
        "block_b_nonblind_50ms": res_b,
        "block_c_nonblind_100ms": res_c,
        "nonblind_pooled_30x40": res_nb,
        "zero_failure_bounds_nonblind": [
            _zf("nonblind_all_steps_1200", 1200),
            _zf("nonblind_faulted_steps_900", 900),
            _zf("nonblind_clean_steps_300", 300),
            _zf("nonblind_rts_sessions_30", 30),
            _zf("physical_board_pairs_1", 1),
        ],
        "block_f_clean40_ramps": clean40_res,
        "block_g_stationary_3x60": stat_res,
        "block_g_cusum_totals": block_g_cusum_totals,
        "block_h_linearity_13pt": lin_res,
        "block_d_settle_stress": settle_res,
        "block_e_vref_ablation": vref_res,
        "block_i_aliasing_cliff_20rep": cliff_res,
        "block_j1_multiduty_36": md_res,
        "block_j2_observability_probe_120": probe_res,
        "block_k_latch_and_crc16": {
            "latch_passed": latch_ok, "latch_total": len(diag["latch_persistence_3x4"]),
            "crc16_b1_rejected": crc_b1_bad, "crc16_b1_total": len(crc_k2["board1"]),
            "crc16_b2_rejected": crc_b2_bad, "crc16_b2_total": len(crc_k2["board2"]),
            "raw_crc_responses": crc_k2,
        },
        "latency_us": {
            "b1_jsonl_1720": _stats(b1_lats_all),
            "b2_meas_duration_50ms_jsonl": _stats(b2_durs_50),
            "b2_meas_duration_100ms_jsonl": _stats(b2_durs_100),
        },
        "source_file_manifest": file_hashes,
        "limitations": [
            "Single physical pair of ESP32-S3-CAM N16R8 boards (n=1 pair; 0/1 = 95.00% one-sided CP95). Homogeneous MCU architecture; heterogeneous guardian (RP2040/STM32) deferred.",
            "All 43 JSONL sessions used automated RTS hardware resets (120 ms pulse), NOT manual cold-USB unplug/replug cycles; d2_swap01 spare RC swap NOT_RUN.",
            "STUDY_PLAN_v2.md did not lock a numeric TOST margin; one_sample_tost results at +/-1.0, +/-2.0, +/-5.0 pp are explicitly exploratory (see STUDY_PLAN_v2_errata.md).",
            "MDF_90 values are plug-in estimates from measured s_A and bias_pp (NOT confidence-bounded a_90/95).",
            "Blind dc1_m0 (0.977 us pulse at 1 kHz) produces 3/3 CHANGE-ISR false positives (edges=10, periods=0, flag=4) because falling edges are dropped; do not mask with 0.30 V margin.",
            "Engineering research analysis only -- NOT clinical validation or regulatory certification.",
        ],
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_bytes((json.dumps(summary, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    print(f"WROTE {OUT_JSON} ({OUT_JSON.stat().st_size} bytes, SHA256={_sha256(OUT_JSON)})")
    print(f"TOTAL FILES={len(file_hashes)} TOTAL STEPS={total_steps} CRC=({tot_crc_b1},{tot_crc_b2}) ANALOG_BAD={tot_analog_bad}")
    print("A blind_50ms:", res_a["fault_detection"]["step_level"], "m3_mc:", res_a["mode3_dual_vs_ads1115_only_mcnemar"])
    print("B nonblind_50ms:", res_b["fault_detection"]["step_level"], "m3_mc:", res_b["mode3_dual_vs_ads1115_only_mcnemar"])
    print("C nonblind_100ms:", res_c["fault_detection"]["step_level"], "m3_mc:", res_c["mode3_dual_vs_ads1115_only_mcnemar"])
    print("NB pooled 30x40:", res_nb["fault_detection"]["step_level"], "cells:", res_nb["cell_counts"])
    print("G cusum totals:", block_g_cusum_totals)
    print("F clean40 cal:", {k: (round(v["analog_rho1"], 3), round(v["analog_cal_rho1"], 3), round(v["analog_res_1024"]["sd_ddof1"], 4), round(v["analog_cal_res_1024"]["sd_ddof1"], 4)) for k, v in clean40_res.items()})
    print("H linearity 50ms OLS V vs frac:", lin_res["settle_50ms"]["ols_voltage_vs_frac1024"], "100ms:", lin_res["settle_100ms"]["ols_voltage_vs_frac1024"])
    print("H d0/d1023 V (100ms):", lin_res["settle_100ms"]["endpoint_d0_volts"]["mean"], lin_res["settle_100ms"]["endpoint_d1023_volts"]["mean"])
    print("H PB 100ms:", lin_res["settle_100ms"]["passing_bablok_analog_vs_digital"])
    print("H Deming 100ms:", lin_res["settle_100ms"]["deming_analog_vs_digital"])
    print("D settle stress:", {k: (v["ch_disagree_flag_0x08_count"], round(v["m0_after_m2_analog_pct"]["mean"], 3), round(v["m2_after_m0_analog_pct"]["mean"], 3)) for k, v in settle_res.items()})
    print("D 5ms implied:", settle_res["settle_5ms"].get("implied_residual_vs_100ms"))
    print("E vref 100ms d1023 bias:", {k: round(v["d1023"]["analog_bias_pp"], 4) for k, v in vref_res["settle_100ms"].items()})
    print("I cliff:")
    for k, v in cliff_res.items():
        print(f"  {k:20s}: caught={v['caught']:2d}/20 flags={v['flags']} edges={v['edges']} periods={v['periods']} gf={v['guard_fault']} d_ana={v['duty_analog_stats']['mean']:.4f}")
    print("J1 multiduty:", md_res["fault_detection"]["step_level"])
    print("J2 probe:", {k: (v["tp"], v["fp"], v["fn"], v["tn"], round(v["distinguishable_recall"], 4), v["dc1_m0_fp_count"]) for k, v in probe_res.items()})
    print("K latch/crc:", summary["block_k_latch_and_crc16"]["latch_passed"], "/", summary["block_k_latch_and_crc16"]["latch_total"], "CRC B1/B2:", crc_b1_bad, crc_b2_bad)
    print("DIAG seed reuse:", summary["integrity"]["intra_diag_seed_reuse"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
