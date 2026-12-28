"""Reproducible analysis for Stage 3 (MCPWM v1) and Stage 3b (MCPWM v2) silicon runs.

Author: parvaz-jamie

Compares frozen Stage 2 software CHANGE-ISR (ec11abac) against Stage 3 v1 (8897b04c)
and Stage 3b v2 (chronological CAP0/CAP1 timestamp merge + unclipped edge-anchored RC),
fits exponential tau_RC directly on measured on-chip adc_t_mid_us timestamps, and
fits the 14-point linearity bow (d=0..1022) + d=1022 -> d=1023 jump.

Engineering research only -- NOT clinical validation or regulatory certification.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import statistics
from typing import Any

import numpy as np
from scipy.optimize import curve_fit

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
S2_SUM_FILE = REPO_ROOT / "analysis_v2" / "stage2_dual_board_summary.json"
S2_DIAG_FILE = REPO_ROOT / "data" / "raw_v2" / "dual_board_pwm_rc_ads1115" / "d2_metrology_cliff_and_diagnostics.json"
S3_FILE = REPO_ROOT / "data" / "raw_v3" / "dual_board_mcpwm_ads1115" / "stage3_mcpwm_silicon.json"
S3B_FILE = REPO_ROOT / "data" / "raw_v3" / "dual_board_mcpwm_ads1115" / "stage3b_mcpwm_silicon.json"
OUT_DIR = REPO_ROOT / "analysis_v3"
OUT_JSON = OUT_DIR / "stage3_mcpwm_summary.json"

NOMINAL_TAU_MS = 9.467
R1_OHM = 10_000.0
C1_F = 946.7e-9
Z_IN_SE_OHM = (6e6 * 15e6) / (6e6 + 15e6)  # TI SBAS444 Z_CM || Z_DIFF = 4.286 MOhm
R_TH_OHM = (R1_OHM * Z_IN_SE_OHM) / (R1_OHM + Z_IN_SE_OHM)
TAU_EFF_MS = R_TH_OHM * C1_F * 1000.0  # 9.44496 ms incl. ADS1115 input loading


def _sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _exp_rise(t_ms: np.ndarray, v0: float, v_inf: float, tau_ms: float) -> np.ndarray:
    return v_inf - (v_inf - v0) * np.exp(-t_ms / tau_ms)


def _exp_fall(t_ms: np.ndarray, v0: float, v_inf: float, tau_ms: float) -> np.ndarray:
    return v_inf + (v0 - v_inf) * np.exp(-t_ms / tau_ms)


def _summarize_cliff(block: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for lbl, entry in block.items():
        steps = entry["steps"] if isinstance(entry, dict) else entry
        b2_list = [r.get("board2", r) for r in steps]
        caught = sum(1 for s in b2_list if int(s["step_fault_flag"]) != 0)
        hmin_vals = [int(s["high_min_ticks"]) for s in b2_list if "high_min_ticks" in s]
        lmin_vals = [int(s["low_min_ticks"]) for s in b2_list if "low_min_ticks" in s]
        h_zero = sum(1 for v in hmin_vals if v == 0)
        cap_ovf = sum(1 for s in b2_list if s.get("cap_overflow"))
        out[lbl] = {
            "n": len(b2_list),
            "caught": caught,
            "catch_rate": caught / len(b2_list),
            "edges_min": min(int(s["edges"]) for s in b2_list),
            "edges_max": max(int(s["edges"]) for s in b2_list),
            "periods_min": min(int(s["periods"]) for s in b2_list),
            "periods_max": max(int(s["periods"]) for s in b2_list),
            "freq_hz_mean": statistics.fmean(float(s["freq_hz"]) for s in b2_list),
            "duty_digital_min": min(float(s["duty_pct_digital"]) for s in b2_list),
            "duty_digital_max": max(float(s["duty_pct_digital"]) for s in b2_list),
            "duty_digital_mean": statistics.fmean(float(s["duty_pct_digital"]) for s in b2_list),
            "duty_analog_mean": statistics.fmean(float(s["duty_pct_analog"]) for s in b2_list),
            "high_min_ticks_min": min(hmin_vals) if hmin_vals else None,
            "high_min_ticks_max": max(hmin_vals) if hmin_vals else None,
            "high_min_zero_count": h_zero if hmin_vals else None,
            "low_min_ticks_min": min(lmin_vals) if lmin_vals else None,
            "low_min_ticks_max": max(lmin_vals) if lmin_vals else None,
            "high_min_ns_min": (min(hmin_vals) * 12.5) if hmin_vals else None,
            "low_min_ns_min": (min(lmin_vals) * 12.5) if lmin_vals else None,
            "cap_overflow_count": cap_ovf,
        }
    return out


def _analyze_linearity(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_d: dict[int, list[float]] = {}
    for r in rows:
        by_d.setdefault(int(r["duty_target"]), []).append(float(r["board2"]["voltage_v"]))
    level_means = {d: statistics.fmean(vs) for d, vs in sorted(by_d.items())}
    level_sds_mv = {d: (statistics.stdev(vs) * 1000.0 if len(vs) > 1 else 0.0) for d, vs in sorted(by_d.items())}

    # Fit d=0..1022 with x = d/1024 (per arduino-esp32 esp32-hal-ledc.c:90-94)
    d_sub = np.array([d for d in sorted(level_means) if d <= 1022], dtype=float)
    x_sub = d_sub / 1024.0
    y_sub = np.array([level_means[int(d)] for d in d_sub], dtype=float)
    slope_lin, intercept_lin = np.polyfit(x_sub, y_sub, 1)
    resid_lin_mv = (y_sub - (intercept_lin + slope_lin * x_sub)) * 1000.0

    # Quadratic bow fit: b0 + b1*x + b2*x*(1-x)
    design = np.column_stack([np.ones_like(x_sub), x_sub, x_sub * (1.0 - x_sub)])
    coef, _, _, _ = np.linalg.lstsq(design, y_sub, rcond=None)
    resid_quad_mv = (y_sub - design @ coef) * 1000.0
    v_d1022 = level_means[1022]
    v_d1023 = level_means[1023]
    jump_mv = (v_d1023 - v_d1022) * 1000.0
    tick_mv = slope_lin / 1024.0 * 1000.0
    pred_1023_lin_mv = (intercept_lin + slope_lin * 1.0) * 1000.0
    pred_1023_1023_mv = (intercept_lin + slope_lin * (1023.0 / 1024.0)) * 1000.0

    # Steady-state charge balance with R_OH != R_OL gives V_C ≈ V_DD*[x - x*(1-x)*dR/(R1+R_OL)].
    bow_mid_mv = float(coef[2] * 0.25 * 1000.0)
    dr_ohm_equiv = float((-coef[2] / slope_lin) * R1_OHM)
    return {
        "n_levels": len(level_means),
        "n_rows": len(rows),
        "level_means_v": {str(d): round(v, 6) for d, v in level_means.items()},
        "level_sds_mv": {str(d): round(v, 4) for d, v in level_sds_mv.items()},
        "d0_mean_mv": round(level_means[0] * 1000.0, 4),
        "d1022_mean_v": round(v_d1022, 6),
        "d1023_mean_v": round(v_d1023, 6),
        "jump_d1023_minus_d1022_mv": round(jump_mv, 4),
        "jump_in_ledc_ticks": round(jump_mv / tick_mv, 4),
        "linear_fit_d0_1022_slope_v": round(float(slope_lin), 6),
        "linear_fit_d0_1022_intercept_mv": round(float(intercept_lin * 1000.0), 4),
        "linear_fit_d0_1022_rmse_mv": round(float(np.sqrt(np.mean(resid_lin_mv**2))), 4),
        "tick_mv_1_over_1024": round(float(tick_mv), 4),
        "d1023_err_vs_1024_over_1024_mv": round(v_d1023 * 1000.0 - pred_1023_lin_mv, 4),
        "d1023_err_vs_1023_over_1024_mv": round(v_d1023 * 1000.0 - pred_1023_1023_mv, 4),
        "quad_b0_mv": round(float(coef[0] * 1000.0), 4),
        "quad_b1_v": round(float(coef[1]), 6),
        "quad_b2_mv": round(float(coef[2] * 1000.0), 4),
        "quad_midscale_sag_mv": round(bow_mid_mv, 4),
        "quad_rmse_mv": round(float(np.sqrt(np.mean(resid_quad_mv**2))), 4),
        "quad_equiv_r_oh_minus_r_ol_ohm": round(dr_ohm_equiv, 3),
    }


def _analyze_probe(probe: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for key in ("non_blind", "blind"):
        rows = probe[key]
        tp = sum(1 for r in rows if int(r["oracle_mode"]) != 0 and int(r["board2"]["step_fault_flag"]) != 0)
        fp = sum(1 for r in rows if int(r["oracle_mode"]) == 0 and int(r["board2"]["step_fault_flag"]) != 0)
        fn = sum(1 for r in rows if int(r["oracle_mode"]) != 0 and int(r["board2"]["step_fault_flag"]) == 0)
        tn = sum(1 for r in rows if int(r["oracle_mode"]) == 0 and int(r["board2"]["step_fault_flag"]) == 0)
        dc1_fp = sum(1 for r in rows if r["case"] == "dc1_m0" and int(r["board2"]["step_fault_flag"]) != 0)
        fn_cases = sorted({r["case"] for r in rows if int(r["oracle_mode"]) != 0 and int(r["board2"]["step_fault_flag"]) == 0})
        res[key] = {"n": len(rows), "tp": tp, "fp": fp, "fn": fn, "tn": tn, "dc1_m0_fp": dc1_fp, "fn_cases": fn_cases}
    return res


def _fit_rc_unclipped(rc_block: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    t_rise, v_rise, t_fall, v_fall = [], [], [], []
    adc_dur_r, adc_dur_f = [], []
    anch_r = anch_f = tot = 0
    by_delay: dict[str, Any] = {}
    for k, reps in sorted(rc_block.items(), key=lambda kv: int(kv[0].split("_")[1].rstrip("us"))):
        r_ts, r_vs, f_ts, f_vs = [], [], [], []
        for x in reps:
            tot += 1
            rb2 = x["rise_0_to_1023"]["board2"]
            fb2 = x["fall_1023_to_0"]["board2"]
            if rb2["edge_anchored"]:
                anch_r += 1
                t_rise.append(float(rb2["adc_t_mid_us"]) / 1000.0)
                v_rise.append(float(rb2["voltage_v"]))
                adc_dur_r.append((float(rb2["adc_t_end_us"]) - float(rb2["adc_t_start_us"])) / 1000.0)
                r_ts.append(float(rb2["adc_t_mid_us"]) / 1000.0)
                r_vs.append(float(rb2["voltage_v"]))
            if fb2["edge_anchored"]:
                anch_f += 1
                t_fall.append(float(fb2["adc_t_mid_us"]) / 1000.0)
                v_fall.append(float(fb2["voltage_v"]))
                adc_dur_f.append((float(fb2["adc_t_end_us"]) - float(fb2["adc_t_start_us"])) / 1000.0)
                f_ts.append(float(fb2["adc_t_mid_us"]) / 1000.0)
                f_vs.append(float(fb2["voltage_v"]))
        by_delay[k] = {
            "rise_t_mid_ms_mean": round(statistics.fmean(r_ts), 4),
            "rise_v_mean": round(statistics.fmean(r_vs), 5),
            "rise_v_sd_mv": round(statistics.stdev(r_vs) * 1000.0, 4) if len(r_vs) > 1 else 0.0,
            "fall_t_mid_ms_mean": round(statistics.fmean(f_ts), 4),
            "fall_v_mean": round(statistics.fmean(f_vs), 5),
            "fall_v_sd_mv": round(statistics.stdev(f_vs) * 1000.0, 4) if len(f_vs) > 1 else 0.0,
        }

    # Unrounded plateau endpoints from settle_100000us (avoid <= 4 uV rounding error).
    plat = rc_block["settle_100000us"]
    v_lo_raw = statistics.fmean(float(x["fall_1023_to_0"]["board2"]["voltage_v"]) for x in plat)
    v_hi_raw = statistics.fmean(float(x["rise_0_to_1023"]["board2"]["voltage_v"]) for x in plat)

    tr, vr = np.array(t_rise), np.array(v_rise)
    tf, vf = np.array(t_fall), np.array(v_fall)
    pr, cr = curve_fit(_exp_rise, tr, vr, p0=[0.001, 3.244, 9.5])
    pf, cf = curve_fit(_exp_fall, tf, vf, p0=[3.244, 0.001, 9.5])
    resid_r_mv = (vr - _exp_rise(tr, *pr)) * 1000.0
    resid_f_mv = (vf - _exp_fall(tf, *pf)) * 1000.0

    def _rise_shift(t: np.ndarray, t0: float, tau: float) -> np.ndarray:
        return v_lo_raw + (v_hi_raw - v_lo_raw) * (1.0 - np.exp(-np.maximum(0.0, t - t0) / tau))

    def _fall_shift(t: np.ndarray, t0: float, tau: float) -> np.ndarray:
        return v_lo_raw + (v_hi_raw - v_lo_raw) * np.exp(-np.maximum(0.0, t - t0) / tau)

    prs, crs = curve_fit(_rise_shift, tr, vr, p0=[0.1, 9.45])
    pfs, cfs = curve_fit(_fall_shift, tf, vf, p0=[0.09, 9.54])
    rs_mv = (vr - _rise_shift(tr, *prs)) * 1000.0
    fs_mv = (vf - _fall_shift(tf, *pfs)) * 1000.0

    # Diagnostic step-rail transient model M2: V_drive = v_hi_raw + dV on [t0, t0 + t_cut],
    # returning to v_hi_raw thereafter (exact piecewise first-order RC response).
    def _rise_step_transient(t: np.ndarray, dv: float, t_cut: float, t0: float, tau: float) -> np.ndarray:
        ts = np.maximum(0.0, t - t0)
        v_hi_1 = v_hi_raw + dv
        vc_cut = v_hi_1 - (v_hi_1 - v_lo_raw) * np.exp(-t_cut / tau)
        return np.where(
            ts <= t_cut,
            v_hi_1 - (v_hi_1 - v_lo_raw) * np.exp(-ts / tau),
            v_hi_raw - (v_hi_raw - vc_cut) * np.exp(-(ts - t_cut) / tau),
        )

    pm2, _ = curve_fit(_rise_step_transient, tr, vr, p0=[0.018, 20.1, 0.09, 9.53])
    m2_resid_mv = (vr - _rise_step_transient(tr, *pm2)) * 1000.0
    n_r = len(vr)
    rss0 = float(np.sum((resid_r_mv / 1000.0) ** 2))
    rss2 = float(np.sum((m2_resid_mv / 1000.0) ** 2))
    bic0 = n_r * float(np.log(rss0 / n_r)) + 3.0 * float(np.log(n_r))
    bic2 = n_r * float(np.log(rss2 / n_r)) + 4.0 * float(np.log(n_r))

    # Invert rise voltage at each delay using fall's exact (t_shift, tau) to show implied V_inf(t).
    f_t0, f_tau = float(pfs[0]), float(pfs[1])
    for k, reps in sorted(rc_block.items(), key=lambda kv: int(kv[0].split("_")[1].rstrip("us"))):
        r_ts_arr = np.array([float(x["rise_0_to_1023"]["board2"]["adc_t_mid_us"]) / 1000.0 for x in reps])
        r_vs_arr = np.array([float(x["rise_0_to_1023"]["board2"]["voltage_v"]) for x in reps])
        frac = 1.0 - np.exp(-np.maximum(0.0, r_ts_arr - f_t0) / f_tau)
        v_inf_imp = v_lo_raw + (r_vs_arr - v_lo_raw) / frac
        by_delay[k]["implied_rise_vinf_at_fall_tau_v"] = round(float(np.mean(v_inf_imp)), 5)

    return {
        "n_pairs": tot,
        "anchored_rise": anch_r,
        "anchored_fall": anch_f,
        "adc_duration_ms_rise_range": [round(min(adc_dur_r), 3), round(max(adc_dur_r), 3)],
        "adc_duration_ms_fall_range": [round(min(adc_dur_f), 3), round(max(adc_dur_f), 3)],
        "nominal_tau_r1_c1_ms": NOMINAL_TAU_MS,
        "effective_tau_with_ads1115_zin_ms": round(TAU_EFF_MS, 5),
        "rise_fit": {
            "v0_v": round(float(pr[0]), 6),
            "v_inf_v": round(float(pr[1]), 6),
            "tau_ms": round(float(pr[2]), 4),
            "tau_se_ms": round(float(np.sqrt(cr[2, 2])), 4),
            "rmse_mv": round(float(np.sqrt(np.mean(resid_r_mv**2))), 4),
            "pct_of_3p246v_span": round(float(np.sqrt(np.mean(resid_r_mv**2))) / (v_hi_raw * 1000.0) * 100.0, 3),
            "pct_diff_vs_tau_eff": round((float(pr[2]) - TAU_EFF_MS) / TAU_EFF_MS * 100.0, 3),
            "bic": round(bic0, 2),
        },
        "fall_fit": {
            "v0_v": round(float(pf[0]), 6),
            "v_inf_v": round(float(pf[1]), 6),
            "tau_ms": round(float(pf[2]), 4),
            "tau_se_ms": round(float(np.sqrt(cf[2, 2])), 4),
            "rmse_mv": round(float(np.sqrt(np.mean(resid_f_mv**2))), 4),
            "pct_of_3p246v_span": round(float(np.sqrt(np.mean(resid_f_mv**2))) / (v_hi_raw * 1000.0) * 100.0, 3),
            "pct_diff_vs_tau_eff": round((float(pf[2]) - TAU_EFF_MS) / TAU_EFF_MS * 100.0, 3),
        },
        "rise_tshift_fit": {
            "t_shift_ms": round(float(prs[0]), 4),
            "tau_ms": round(float(prs[1]), 4),
            "tau_se_ms": round(float(np.sqrt(crs[1, 1])), 4),
            "rmse_mv": round(float(np.sqrt(np.mean(rs_mv**2))), 4),
            "pct_diff_vs_tau_eff": round((float(prs[1]) - TAU_EFF_MS) / TAU_EFF_MS * 100.0, 3),
        },
        "fall_tshift_fit": {
            "t_shift_ms": round(float(pfs[0]), 4),
            "tau_ms": round(float(pfs[1]), 4),
            "tau_se_ms": round(float(np.sqrt(cfs[1, 1])), 4),
            "rmse_mv": round(float(np.sqrt(np.mean(fs_mv**2))), 4),
            "pct_diff_vs_tau_eff": round((float(pfs[1]) - TAU_EFF_MS) / TAU_EFF_MS * 100.0, 3),
        },
        "rise_step_transient_m2_fit": {
            "dv_mv": round(float(pm2[0] * 1000.0), 3),
            "t_cut_ms": round(float(pm2[1]), 3),
            "t_shift_ms": round(float(pm2[2]), 4),
            "tau_ms": round(float(pm2[3]), 4),
            "rmse_mv": round(float(np.sqrt(np.mean(m2_resid_mv**2))), 4),
            "bic": round(bic2, 2),
            "delta_bic_vs_m0": round(bic2 - bic0, 2),
        },
        "rise_minus_fall_tau_ms": round(float(pr[2] - pf[2]), 4),
        "by_delay": by_delay,
    }


def _bow_summary(rows: list[dict[str, Any]], d_fn: Any) -> dict[str, float]:
    by_d: dict[int, list[float]] = {}
    for r in rows:
        d = int(d_fn(r))
        if d <= 1022:
            by_d.setdefault(d, []).append(float(r["board2"]["voltage_v"]))
    ds = sorted(by_d)
    xs = np.array(ds, dtype=float) / 1024.0
    ys = np.array([statistics.fmean(by_d[d]) for d in ds], dtype=float)
    design = np.column_stack([np.ones_like(xs), xs, xs * (1.0 - xs)])
    coef, _, _, _ = np.linalg.lstsq(design, ys, rcond=None)
    resid = ys - design @ coef
    s2 = float(np.sum(resid**2) / max(1, len(ds) - 3))
    se2 = float(np.sqrt((s2 * np.linalg.inv(design.T @ design))[2, 2]))
    return {
        "n_levels_le_1022": len(ds),
        "b0_mv": round(float(coef[0] * 1000.0), 4),
        "b1_v": round(float(coef[1]), 6),
        "b2_mv": round(float(coef[2] * 1000.0), 4),
        "b2_se_mv": round(se2 * 1000.0, 4),
        "midscale_sag_mv": round(float(coef[2] * 250.0), 4),
        "rmse_mv": round(float(np.sqrt(np.mean(resid**2)) * 1000.0), 4),
    }


def main() -> int:
    s3 = json.loads(S3_FILE.read_text(encoding="utf-8"))
    s3b = json.loads(S3B_FILE.read_text(encoding="utf-8"))
    s2_sum = json.loads(S2_SUM_FILE.read_text(encoding="utf-8")) if S2_SUM_FILE.exists() else {}
    s2_diag = json.loads(S2_DIAG_FILE.read_text(encoding="utf-8")) if S2_DIAG_FILE.exists() else {}

    s2_cliff: dict[str, Any] = {}
    for k, v in s2_sum.get("block_i_aliasing_cliff_20rep", {}).items():
        s2_cliff[k] = {
            "n": 20,
            "caught": int(v["caught"]),
            "catch_rate": int(v["caught"]) / 20.0,
            "duty_digital_mean": v.get("duty_digital_stats", {}).get("mean"),
            "duty_analog_mean": v.get("duty_analog_stats", {}).get("mean"),
            "actual_pulse_or_notch_width_us": v.get("actual_pulse_or_notch_width_us"),
        }
    cross_run_bow: dict[str, Any] = {}
    if "linearity_sweep_13pt" in s2_diag:
        cross_run_bow["stage2_50ms"] = _bow_summary(s2_diag["linearity_sweep_13pt"]["settle_50ms"], lambda r: r["board1"]["duty_cmd"])
        cross_run_bow["stage2_100ms"] = _bow_summary(s2_diag["linearity_sweep_13pt"]["settle_100ms"], lambda r: r["board1"]["duty_cmd"])
    cross_run_bow["stage3_v1_100ms"] = _bow_summary(s3["s3_h_linearity_14pt_100ms"], lambda r: r["duty_target"])
    cross_run_bow["stage3b_v2_100ms"] = _bow_summary(s3b["s3b_h_linearity_14pt_100ms"], lambda r: r["duty_target"])

    summary: dict[str, Any] = {
        "schema_version": "stage3_mcpwm_analysis_v1",
        "disclaimer": "Engineering methodology research only -- NOT clinical validation or regulatory certification.",
        "inputs": {
            "stage2_summary_file": S2_SUM_FILE.relative_to(REPO_ROOT).as_posix() if S2_SUM_FILE.exists() else None,
            "stage2_summary_sha256": _sha256(S2_SUM_FILE) if S2_SUM_FILE.exists() else None,
            "stage2_diag_file": S2_DIAG_FILE.relative_to(REPO_ROOT).as_posix() if S2_DIAG_FILE.exists() else None,
            "stage2_diag_sha256": _sha256(S2_DIAG_FILE) if S2_DIAG_FILE.exists() else None,
            "stage3_v1_file": S3_FILE.relative_to(REPO_ROOT).as_posix(),
            "stage3_v1_bytes": S3_FILE.stat().st_size,
            "stage3_v1_sha256": _sha256(S3_FILE),
            "stage3_v1_b2_fw_sha256": s3["board2_hello"]["firmware_sha256"],
            "stage3b_v2_file": S3B_FILE.relative_to(REPO_ROOT).as_posix(),
            "stage3b_v2_bytes": S3B_FILE.stat().st_size,
            "stage3b_v2_sha256": _sha256(S3B_FILE),
            "stage3b_v2_b2_fw_sha256": s3b["board2_hello"]["firmware_sha256"],
            "board1_frozen_fw_sha256": s3b["board1_hello"]["firmware_sha256"],
            "board2_selftest_v2": s3b["board2_selftest"],
        },
        "stage2_change_isr_cliff": s2_cliff,
        "stage3_v1_cliff": _summarize_cliff(s3["s3_i_aliasing_cliff_20rep"]),
        "stage3b_v2_cliff": _summarize_cliff(s3b["s3b_i_aliasing_cliff_20rep"]),
        "stage3b_v2_rc_unclipped": _fit_rc_unclipped(s3b["s3b_d_edge_anchored_rc_unclipped"]),
        "stage3_v1_linearity_14pt": _analyze_linearity(s3["s3_h_linearity_14pt_100ms"]),
        "stage3b_v2_linearity_14pt": _analyze_linearity(s3b["s3b_h_linearity_14pt_100ms"]),
        "cross_run_bow_d_le_1022": cross_run_bow,
        "stage3_v1_probe_120": _analyze_probe(s3["s3_j2_observability_probe_120"]),
        "stage3b_v2_probe_120": _analyze_probe(s3b["s3b_j2_observability_probe_120"]),
        "stage3b_v2_latch_k1": {
            "all_rep_flags": [[r["board2"]["step_fault_flag"] for r in rep["steps"]] for rep in s3b["s3b_k1_latch_3x4"]],
            "all_rep_latched": [[r["board2"]["session_fault_latched"] for r in rep["steps"]] for rep in s3b["s3b_k1_latch_3x4"]],
            "after_reset_latched": [rep["after_reset_latched"] for rep in s3b["s3b_k1_latch_3x4"]],
        },
        "stage3b_v2_health_end": {
            "i2c_recoveries": s3b["board2_hello_end"]["i2c_recoveries"],
            "crc_errors_end": s3b["board2_hello_end"]["crc_errors"],
            "format_errors_end": s3b["board2_hello_end"]["format_errors"],
            "overflows_end": s3b["board2_hello_end"]["overflows"],
            "crc16_b1_all_bad_crc": all("bad_crc" in x["raw_resp"] for x in s3b["s3b_k2_crc16_checks"]["board1"]),
            "crc16_b2_all_bad_crc": all("bad_crc" in x["raw_resp"] for x in s3b["s3b_k2_crc16_checks"]["board2"]),
            "elapsed_s": s3b["elapsed_s"],
        },
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_bytes((json.dumps(summary, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    print(f"WROTE {OUT_JSON} ({OUT_JSON.stat().st_size} B, SHA256={_sha256(OUT_JSON)})")
    print(json.dumps({
        "rc_rise_fit": summary["stage3b_v2_rc_unclipped"]["rise_fit"],
        "rc_fall_fit": summary["stage3b_v2_rc_unclipped"]["fall_fit"],
        "lin_v2": summary["stage3b_v2_linearity_14pt"],
        "probe_v2": summary["stage3b_v2_probe_120"],
        "health_v2": summary["stage3b_v2_health_end"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
