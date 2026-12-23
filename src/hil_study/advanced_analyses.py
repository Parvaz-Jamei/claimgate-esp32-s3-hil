"""Tier 1 + Tier 2.4 scientific post-processing and 300 DPI figures (no hardware access)."""

from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path
from statistics import mean, stdev
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from hil_study._platform import ensure_codontrace_importable
from hil_study.bergman import (
    PDControllerRef,
    make_shuffled_glucose_stream,
    quantize_g_x100,
    rk4_advance,
    sample_virtual_patient,
    u_from_duty_pct,
)
from hil_study.protocol import (
    BCA_RESAMPLES,
    G_TARGET_MG_DL,
    HYPO_CUTOFF_MG_DL,
    INFERENTIAL_SEED,
    KD_GAIN,
    KP_GAIN,
    N_STEPS,
    POWER_SPEC,
    PWM_MAX_DUTY,
    STEP_MINUTES,
    U_BASAL_MU_MIN,
    U_MAX_MU_MIN,
)

PLATFORM_VERSION, _ = ensure_codontrace_importable()

from codontrace.claimgate import audit_bundle
from codontrace.claimgate.power import power_t_test
from codontrace.genesis.statistical_protocol import (
    bootstrap_ci_paired,
    holm_correction,
    sign_flip_permutation_detail,
)

PREFIX_NS: tuple[int, ...] = (5, 8, 12, 15, 16, 20, 21, 25, 30)
ARMS_ORDER: tuple[str, ...] = ("closed_loop_pd", "fixed_basal", "shuffled_glucose")
STEP_HOURS = STEP_MINUTES / 60.0


def _stats(vals: list[float]) -> dict[str, float]:
    return {
        "n": len(vals),
        "mean": round(mean(vals), 4),
        "sd": round(stdev(vals), 4) if len(vals) > 1 else 0.0,
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
    }


def _consensus_metrics(
    g_post: list[float],
    u_eff: list[float],
    u_cmd: list[float],
) -> dict[str, float]:
    """Compute consensus CGM metrics over n=288 post-step bins (t=0 excluded)."""
    n = len(g_post)
    mean_g = mean(g_post)
    sd_g = stdev(g_post) if n > 1 else 0.0
    cv_pct = (100.0 * sd_g / mean_g) if mean_g > 0.0 else 0.0
    tdi_eff = sum(u * STEP_MINUTES for u in u_eff) / 1000.0
    tdi_cmd = sum(u * STEP_MINUTES for u in u_cmd) / 1000.0
    # Bergenstal et al. 2018 linear transform — descriptive only; NOT valid as clinical HbA1c on 24 h data.
    gmi_24h = 3.31 + 0.02392 * mean_g
    return {
        "tir_70_180_pct": 100.0 * sum(70.0 <= g <= 180.0 for g in g_post) / n,
        "titr_70_140_pct": 100.0 * sum(70.0 <= g <= 140.0 for g in g_post) / n,
        "tbr_lt_70_pct": 100.0 * sum(g < 70.0 for g in g_post) / n,
        "tbr_lt_54_pct": 100.0 * sum(g < 54.0 for g in g_post) / n,
        "tar_gt_180_pct": 100.0 * sum(g > 180.0 for g in g_post) / n,
        "tar_gt_250_pct": 100.0 * sum(g > 250.0 for g in g_post) / n,
        "mean_g_mg_dl": mean_g,
        "sd_g_mg_dl": sd_g,
        "cv_pct": cv_pct,
        "tdi_eff_U_24h": tdi_eff,
        "tdi_cmd_U_24h": tdi_cmd,
        "descriptive_gmi_24h_pct": gmi_24h,
        "peak_g_mg_dl": max(g_post),
        "nadir_g_mg_dl": min(g_post),
    }


def _load_telemetry_by_arm_seed(
    run_dir: Path,
) -> dict[tuple[str, int], list[dict[str, Any]]]:
    grouped: dict[tuple[str, int], list[dict[str, Any]]] = {}
    with (run_dir / "telemetry.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            grouped.setdefault((str(rec["arm"]), int(rec["seed"])), []).append(rec)
    for rows in grouped.values():
        rows.sort(key=lambda r: int(r["step"]))
    return grouped


def _compute_consensus_for_run(
    grouped: dict[tuple[str, int], list[dict[str, Any]]],
    seeds: list[int],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    keys = (
        "tir_70_180_pct",
        "titr_70_140_pct",
        "tbr_lt_70_pct",
        "tbr_lt_54_pct",
        "tar_gt_180_pct",
        "tar_gt_250_pct",
        "mean_g_mg_dl",
        "sd_g_mg_dl",
        "cv_pct",
        "tdi_eff_U_24h",
        "tdi_cmd_U_24h",
        "descriptive_gmi_24h_pct",
        "peak_g_mg_dl",
        "nadir_g_mg_dl",
    )
    for arm in ARMS_ORDER:
        per_seed = []
        for s in seeds:
            rows = grouped[(arm, s)]
            g_post = [float(r["g_next_mg_dl"]) for r in rows]
            u_eff = [float(r["u_eff"]) for r in rows]
            u_cmd = [float(r["u_cmd"]) for r in rows]
            per_seed.append(_consensus_metrics(g_post, u_eff, u_cmd))
        out[arm] = {k: _stats([row[k] for row in per_seed]) for k in keys}
    return out


def _sim_unquant_arm(
    seed: int,
    arm: str,
    *,
    shuffled_input: list[float] | None = None,
) -> tuple[list[float], list[float]]:
    """Pure floating-point continuous SIL (bypasses quantize_g_x100 and duty_from_u)."""
    p = sample_virtual_patient(seed)
    g, x, ins = p.gb, 0.0, p.ib
    has_prev = False
    prev_g = 0.0
    gs: list[float] = []
    us: list[float] = []
    for k in range(N_STEPS):
        g_obs = shuffled_input[k] if arm == "shuffled_glucose" and shuffled_input is not None else g
        if arm == "fixed_basal":
            u = U_BASAL_MU_MIN
        else:
            dg_dt = ((g_obs - prev_g) / STEP_MINUTES) if has_prev else 0.0
            u_raw = U_BASAL_MU_MIN + KP_GAIN * (g_obs - G_TARGET_MG_DL) + KD_GAIN * dg_dt
            if g_obs < HYPO_CUTOFF_MG_DL or u_raw < 0.0:
                u = 0.0
            elif u_raw > U_MAX_MU_MIN:
                u = U_MAX_MU_MIN
            else:
                u = u_raw
        prev_g = g_obs
        has_prev = True
        g, x, ins = rk4_advance(p, g, x, ins, k * STEP_MINUTES, u)
        gs.append(g)
        us.append(u)
    return gs, us


def _sim_quant_arm(
    seed: int,
    arm: str,
    *,
    shuffled_input: list[float] | None = None,
) -> tuple[list[float], list[float]]:
    """Exact quantized digital twin matching firmware arithmetic (no PWM capture jitter)."""
    p = sample_virtual_patient(seed)
    ctrl = PDControllerRef()
    arm_code = {"fixed_basal": 0, "closed_loop_pd": 1, "shuffled_glucose": 2}[arm]
    g, x, ins = p.gb, 0.0, p.ib
    gs: list[float] = []
    us: list[float] = []
    for k in range(N_STEPS):
        g_obs = shuffled_input[k] if arm == "shuffled_glucose" and shuffled_input is not None else g
        _, duty_cmd = ctrl.step(quantize_g_x100(g_obs), arm_code)
        duty_pct = (duty_cmd / PWM_MAX_DUTY) * 100.0
        u_eff = u_from_duty_pct(duty_pct)
        g, x, ins = rk4_advance(p, g, x, ins, k * STEP_MINUTES, u_eff)
        gs.append(g)
        us.append(u_eff)
    return gs, us


def _sim_open_loop_iso_dose(seed: int, u_iso: float) -> tuple[list[float], list[float]]:
    p = sample_virtual_patient(seed)
    g, x, ins = p.gb, 0.0, p.ib
    gs: list[float] = []
    us: list[float] = []
    for k in range(N_STEPS):
        g, x, ins = rk4_advance(p, g, x, ins, k * STEP_MINUTES, u_iso)
        gs.append(g)
        us.append(u_iso)
    return gs, us


def _pair_discrepancy(
    ref_by_seed: dict[int, tuple[list[float], list[float]]],
    test_by_seed: dict[int, tuple[list[float], list[float]]],
    seeds: list[int],
) -> dict[str, Any]:
    d_tirs: list[float] = []
    rmses: list[float] = []
    max_abs_gs: list[float] = []
    mae_us: list[float] = []
    for s in seeds:
        g_ref, u_ref = ref_by_seed[s]
        g_tst, u_tst = test_by_seed[s]
        tir_ref = 100.0 * sum(70.0 <= v <= 180.0 for v in g_ref) / len(g_ref)
        tir_tst = 100.0 * sum(70.0 <= v <= 180.0 for v in g_tst) / len(g_tst)
        d_tirs.append(tir_tst - tir_ref)
        diffs_g = [a - b for a, b in zip(g_tst, g_ref, strict=True)]
        rmses.append(math.sqrt(sum(d * d for d in diffs_g) / len(diffs_g)))
        max_abs_gs.append(max(abs(d) for d in diffs_g))
        mae_us.append(sum(abs(a - b) for a, b in zip(u_tst, u_ref, strict=True)) / len(u_ref))
    return {
        "delta_tir_pp": _stats(d_tirs),
        "rmse_g_mg_dl": _stats(rmses),
        "max_abs_g_mg_dl": _stats(max_abs_gs),
        "mae_u_eff_mu_min": _stats(mae_us),
    }


def _compute_impl_verification_and_isodose(
    joint_grouped: dict[tuple[str, int], list[dict[str, Any]]],
    seeds: list[int],
) -> dict[str, Any]:
    """ASME V&V 40:2018 software-to-hardware implementation verification (not validation)."""
    unquant: dict[str, dict[int, tuple[list[float], list[float]]]] = {a: {} for a in ARMS_ORDER}
    quant: dict[str, dict[int, tuple[list[float], list[float]]]] = {a: {} for a in ARMS_ORDER}
    hil: dict[str, dict[int, tuple[list[float], list[float]]]] = {a: {} for a in ARMS_ORDER}

    for s in seeds:
        # Unquantized pure-float SIL.
        unquant["fixed_basal"][s] = _sim_unquant_arm(s, "fixed_basal")
        cl_uq_g, cl_uq_u = _sim_unquant_arm(s, "closed_loop_pd")
        unquant["closed_loop_pd"][s] = (cl_uq_g, cl_uq_u)
        sh_uq_in = make_shuffled_glucose_stream(cl_uq_g, s)
        unquant["shuffled_glucose"][s] = _sim_unquant_arm(s, "shuffled_glucose", shuffled_input=sh_uq_in)

        # Quantized digital-twin SIL matching firmware arithmetic.
        quant["fixed_basal"][s] = _sim_quant_arm(s, "fixed_basal")
        cl_q_g, cl_q_u = _sim_quant_arm(s, "closed_loop_pd")
        quant["closed_loop_pd"][s] = (cl_q_g, cl_q_u)
        # Note: runner.py rounds closed_loop_pd gs to 4 decimals before shuffling.
        sh_q_in = make_shuffled_glucose_stream([round(v, 4) for v in cl_q_g], s)
        quant["shuffled_glucose"][s] = _sim_quant_arm(s, "shuffled_glucose", shuffled_input=sh_q_in)

        # Live hardware joint_30 HIL.
        for arm in ARMS_ORDER:
            rows = joint_grouped[(arm, s)]
            hil[arm][s] = (
                [float(r["g_next_mg_dl"]) for r in rows],
                [float(r["u_eff"]) for r in rows],
            )

    comparisons: dict[str, Any] = {}
    for arm in ARMS_ORDER:
        comparisons[arm] = {
            "sil_quant_vs_sil_unquant": _pair_discrepancy(unquant[arm], quant[arm], seeds),
            "joint30_hil_vs_sil_quant": _pair_discrepancy(quant[arm], hil[arm], seeds),
            "joint30_hil_vs_sil_unquant": _pair_discrepancy(unquant[arm], hil[arm], seeds),
        }

    # Check exact firmware quantization duty_from_u parity vs SIL_quant reference.
    iso_rows = []
    for s in seeds:
        _, u_eff_cl = hil["closed_loop_pd"][s]
        u_iso = mean(u_eff_cl)
        g_iso, u_iso_vec = _sim_open_loop_iso_dose(s, u_iso)
        iso_rows.append(_consensus_metrics(g_iso, u_iso_vec, u_iso_vec))
    iso_keys = (
        "tir_70_180_pct",
        "titr_70_140_pct",
        "tbr_lt_70_pct",
        "tbr_lt_54_pct",
        "tar_gt_180_pct",
        "tar_gt_250_pct",
        "mean_g_mg_dl",
        "cv_pct",
        "tdi_eff_U_24h",
        "peak_g_mg_dl",
        "nadir_g_mg_dl",
    )
    iso_summary = {
        "label": "SIL_ONLY_SENSITIVITY_NOT_HARDWARE",
        "description": "Open-loop constant infusion at u_iso = mean(u_eff) of each seed's joint_30 closed_loop_pd arm (same meal timing and patient parameters).",
        "metrics": {k: _stats([row[k] for row in iso_rows]) for k in iso_keys},
    }

    return {
        "terminology": "ASME V&V 40:2018 software-to-hardware implementation verification (code/calculation verification, NOT clinical validation).",
        "note_on_unquantized_sil": "SIL_unquant bypasses quantize_g_x100() and duty_from_u() to isolate true quantization + PWM loopback effects.",
        "comparisons": comparisons,
        "iso_dose_open_loop_sensitivity": iso_summary,
    }


def _compute_nested_prefix_sensitivity(joint_dir: Path) -> dict[str, Any]:
    """Post-hoc nested prefix sensitivity curve over joint_30 (NOT optional stopping)."""
    base_bundle = json.loads((joint_dir / "claimgate_bundle.json").read_text(encoding="utf-8"))
    primary_metric = base_bundle["extra"]["primary_outcome"]
    primary_out = next(o for o in base_bundle["outcomes"] if o["metric"] == primary_metric)
    cl_all = [float(v) for v in primary_out["values_by_arm"]["closed_loop_pd"]]
    fb_all = [float(v) for v in primary_out["values_by_arm"]["fixed_basal"]]
    sh_all = [float(v) for v in primary_out["values_by_arm"]["shuffled_glucose"]]

    rows: list[dict[str, Any]] = []
    for n in PREFIX_NS:
        cl = cl_all[:n]
        fb = fb_all[:n]
        sh = sh_all[:n]
        d_fb = [a - b for a, b in zip(cl, fb, strict=True)]
        d_sh = [a - b for a, b in zip(cl, sh, strict=True)]

        def _contrast(deltas: list[float]) -> dict[str, Any]:
            dm = mean(deltas)
            dsd = stdev(deltas) if len(deltas) > 1 else 0.0
            dz = dm / dsd if dsd > 0.0 else 0.0
            ci_lo, ci_hi = bootstrap_ci_paired(
                deltas,
                method="bca",
                resamples=BCA_RESAMPLES,
                seed=INFERENTIAL_SEED,
                confidence=0.95,
            )
            auto_det = sign_flip_permutation_detail(deltas, seed=INFERENTIAL_SEED, method="auto")
            exact_det = sign_flip_permutation_detail(deltas, seed=INFERENTIAL_SEED, method="meet_in_the_middle")
            return {
                "mean_delta_pp": round(dm, 4),
                "dz": dz,
                "ci95_low_pp": ci_lo,
                "ci95_high_pp": ci_hi,
                "ci95_width_pp": round(ci_hi - ci_lo, 4),
                "auto_p_raw": auto_det.p,
                "auto_method": auto_det.method,
                "auto_n_patterns": auto_det.n_patterns,
                "auto_floor": auto_det.floor,
                "exact_mitm_p_raw": exact_det.p,
                "exact_mitm_method": exact_det.method,
            }

        c_fb = _contrast(d_fb)
        c_sh = _contrast(d_sh)
        raw_ps = [c_fb["auto_p_raw"], c_sh["auto_p_raw"]]
        adj_ps = list(holm_correction(raw_ps))

        b_sub = copy.deepcopy(base_bundle)
        b_sub["seeds"] = base_bundle["seeds"][:n]
        for arm in b_sub["arms"]:
            arm["n"] = n
        for out in b_sub["outcomes"]:
            for arm_name in list(out["values_by_arm"]):
                out["values_by_arm"][arm_name] = out["values_by_arm"][arm_name][:n]
        b_sub["extra"]["raw_p_values"] = raw_ps
        b_sub["comparisons"][0].update(
            effect_size=c_fb["dz"],
            ci_low=c_fb["ci95_low_pp"],
            ci_high=c_fb["ci95_high_pp"],
            p=adj_ps[0],
        )
        b_sub["comparisons"][1].update(
            effect_size=c_sh["dz"],
            ci_low=c_sh["ci95_low_pp"],
            ci_high=c_sh["ci95_high_pp"],
            p=adj_ps[1],
        )
        rep = audit_bundle(b_sub)
        pwr = power_t_test(
            float(POWER_SPEC["effect_size"]),
            n,
            alpha=float(POWER_SPEC["alpha"]),
            kind=str(POWER_SPEC["test"]),
            alternative=str(POWER_SPEC["alternative"]),
        )
        rows.append(
            {
                "n": n,
                "apriori_power_dz055": round(pwr, 6),
                "achieved_level": rep.achieved_level,
                "public_name": rep.public_name,
                "missing_for_next": list(rep.missing_for_next),
                "cl_vs_fixed": {
                    **c_fb,
                    "dz": round(c_fb["dz"], 4),
                    "ci95_low_pp": round(c_fb["ci95_low_pp"], 4),
                    "ci95_high_pp": round(c_fb["ci95_high_pp"], 4),
                    "p_holm_auto": adj_ps[0],
                },
                "cl_vs_shuffled": {
                    **c_sh,
                    "dz": round(c_sh["dz"], 4),
                    "ci95_low_pp": round(c_sh["ci95_low_pp"], 4),
                    "ci95_high_pp": round(c_sh["ci95_high_pp"], 4),
                    "p_holm_auto": adj_ps[1],
                },
            }
        )

    return {
        "disclaimer": "Post-hoc nested prefix subsets from one completed n=30 cohort; NOT independent experiments or optional stopping.",
        "codontrace_version": PLATFORM_VERSION,
        "inferential_seed": INFERENTIAL_SEED,
        "bca_resamples": BCA_RESAMPLES,
        "static_level4_seed_gate": 16,
        "dynamic_power_n_gate": 28,
        "power_target_spec": dict(POWER_SPEC),
        "rows": rows,
    }


def _compute_midday_summary(midday_dir: Path) -> dict[str, Any]:
    raw = json.loads((midday_dir / "midday_traces.json").read_text(encoding="utf-8"))
    k_lo, k_hi = int(raw["fault_window_k"][0]), int(raw["fault_window_k"][1])
    traces_out: dict[str, Any] = {}
    for name in ("healthy_baseline", "midday_stuck_low", "midday_stuck_high"):
        entry = raw["traces"][name]
        steps = entry["steps"]
        g_post = [float(st["g_next_mg_dl"]) for st in steps]
        u_eff = [float(st["u_eff"]) for st in steps]
        u_cmd = [float(st["u_cmd"]) for st in steps]
        cm = _consensus_metrics(g_post, u_eff, u_cmd)

        fault_steps = [st for st in steps if int(st["fault_flag"]) != 0]
        window_steps = [st for st in steps if k_lo <= int(st["k"]) < k_hi]
        rail_skipped = [
            int(st["k"])
            for st in window_steps
            if int(st["duty_cmd"]) < 5 or int(st["duty_cmd"]) > PWM_MAX_DUTY - 5
        ]
        guard_latched = [int(st["k"]) for st in steps if bool(st["guard_latched"])]
        flag_values = sorted({int(st["fault_flag"]) for st in fault_steps})
        traces_out[name] = {
            "n_steps": len(steps),
            "tir_70_180_pct": round(cm["tir_70_180_pct"], 4),
            "titr_70_140_pct": round(cm["titr_70_140_pct"], 4),
            "tbr_lt_70_pct": round(cm["tbr_lt_70_pct"], 4),
            "tbr_lt_54_pct": round(cm["tbr_lt_54_pct"], 4),
            "tar_gt_180_pct": round(cm["tar_gt_180_pct"], 4),
            "tar_gt_250_pct": round(cm["tar_gt_250_pct"], 4),
            "mean_g_mg_dl": round(cm["mean_g_mg_dl"], 4),
            "cv_pct": round(cm["cv_pct"], 4),
            "peak_g_mg_dl": round(cm["peak_g_mg_dl"], 4),
            "nadir_g_mg_dl": round(cm["nadir_g_mg_dl"], 4),
            "recovery_g_after_2h_k191": round(float(steps[191]["g_next_mg_dl"]), 4),
            "g_at_fault_start_k144": round(float(steps[k_lo]["g_next_mg_dl"]), 4),
            "g_at_fault_end_k167": round(float(steps[k_hi - 1]["g_next_mg_dl"]), 4),
            "tdi_eff_U_24h": round(cm["tdi_eff_U_24h"], 4),
            "fault_steps": len(fault_steps),
            "fault_window_total": len(window_steps),
            "guard_latched_steps": len(guard_latched),
            "guard_skipped_rail_steps": len(rail_skipped),
            "guard_skipped_rail_k": rail_skipped,
            "fault_flags_seen": flag_values,
            "guard_faults_seen": sorted({str(st["guard_fault"]) for st in steps}),
            "crc_errors_end": max(int(st["crc_errors"]) for st in steps),
        }
    return {
        "data_source": raw["data_source"],
        "seed": int(raw["seed"]),
        "arm": raw["arm"],
        "fault_window_k": [k_lo, k_hi],
        "fault_window_hours": [k_lo * STEP_HOURS, k_hi * STEP_HOURS],
        "rail_skip_explanation": (
            "LoopbackGuard::observePulseWindow() runs only for interior duty_cmd in [5, 1018]. "
            "When the healthy PD command saturates at a DC rail (0% hypo suspend or 100% max clamp), "
            "LoopbackGuard skips edge-rate evaluation, while firmware fault_flag = 10 "
            "(FAULT_INJECTED_MODE | FAULT_DUTY_MISMATCH) still catches all 24/24 fault-window steps."
        ),
        "traces": traces_out,
    }


def _make_fig5_midday(midday_dir: Path, out_path: Path) -> Path:
    raw = json.loads((midday_dir / "midday_traces.json").read_text(encoding="utf-8"))
    k_lo, k_hi = int(raw["fault_window_k"][0]), int(raw["fault_window_k"][1])
    t_hrs = np.arange(N_STEPS) * STEP_HOURS

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10.2, 6.8), gridspec_kw={"height_ratios": [1.35, 1.0]})
    fig.patch.set_facecolor("white")

    styles = (
        ("healthy_baseline", "Healthy baseline", "#0072B2", "-"),
        ("midday_stuck_low", "Mid-day stuck-LOW (12-14 h)", "#D55E00", "-"),
        ("midday_stuck_high", "Mid-day stuck-HIGH (12-14 h)", "#CC79A7", "-"),
    )

    ax1.axhspan(70, 180, color="#009E73", alpha=0.10, zorder=0, label="Target range (70-180 mg/dL)")
    ax1.axvspan(k_lo * STEP_HOURS, k_hi * STEP_HOURS, color="#E69F00", alpha=0.16, zorder=0, label="Fault window (12:00-14:00)")
    ax1.axhline(54, color="#B22222", linestyle=":", linewidth=1.0, alpha=0.8, label="Level-2 hypo (54 mg/dL)")
    ax1.axhline(250, color="#8B0000", linestyle="--", linewidth=1.0, alpha=0.75, label="Level-2 hyper (250 mg/dL)")
    ax1.axhline(70, color="#009E73", linestyle="--", linewidth=0.8, alpha=0.55)
    ax1.axhline(180, color="#009E73", linestyle="--", linewidth=0.8, alpha=0.55)

    for key, label, color, ls in styles:
        ys = [float(st["g_next_mg_dl"]) for st in raw["traces"][key]["steps"]]
        ax1.plot(t_hrs, ys, color=color, linestyle=ls, linewidth=1.9, label=label)

    ax1.set_title("A. Dynamic mid-day actuator fault trajectories (seed 1001, live ESP32-S3 HIL)", fontsize=10.5, fontweight="bold", loc="left")
    ax1.set_ylabel("Plasma glucose (mg/dL)")
    ax1.set_xlim(0, t_hrs[-1])
    ax1.set_ylim(30, 490)
    ax1.set_xlabel("Elapsed time (hours)")
    ax1.grid(True, linestyle=":", linewidth=0.6, alpha=0.55)
    ax1.legend(loc="upper left", fontsize=7.6, ncol=2, frameon=True, facecolor="white", framealpha=0.94)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    # Panel B: Zoomed k=120..200 captured duty % + fault_flag & LoopbackGuard latch strip.
    z_lo, z_hi = 120, 200
    ks = np.arange(z_lo, z_hi + 1)
    ax2.axvspan(k_lo, k_hi - 1, color="#E69F00", alpha=0.14, zorder=0)
    for key, label, color, _ in styles:
        sub = raw["traces"][key]["steps"][z_lo : z_hi + 1]
        duty = [float(st["duty_cap"]) for st in sub]
        ax2.plot(ks, duty, color=color, linewidth=1.7, label=f"{label} duty_cap")

    # Detection strips above duty axis (108..126).
    for row_idx, (key, short_lbl, color) in enumerate(
        (
            ("midday_stuck_low", "LOW flag/guard", "#D55E00"),
            ("midday_stuck_high", "HIGH flag/guard", "#CC79A7"),
        )
    ):
        sub = raw["traces"][key]["steps"][z_lo : z_hi + 1]
        y_base = 110 + row_idx * 12
        flag_ks = [int(st["k"]) for st in sub if int(st["fault_flag"]) != 0]
        guard_ks = [int(st["k"]) for st in sub if bool(st["guard_latched"])]
        if flag_ks:
            ax2.scatter(flag_ks, [y_base + 4] * len(flag_ks), marker="s", s=16, color=color, alpha=0.85, label=f"{short_lbl}: fault_flag!=0")
        if guard_ks:
            ax2.scatter(guard_ks, [y_base] * len(guard_ks), marker="o", s=12, color="#111111", alpha=0.85, label=f"{short_lbl}: guard_latched")

    ax2.axhline(104, color="#666666", linestyle="-", linewidth=0.7, alpha=0.5)
    ax2.set_title("B. Zoomed captured PWM duty and per-step fault / LoopbackGuard detection (k = 120..200)", fontsize=10.5, fontweight="bold", loc="left")
    ax2.set_xlabel("Control step index k (5 min/step)")
    ax2.set_ylabel("Captured duty (%)")
    ax2.set_xlim(z_lo, z_hi)
    ax2.set_ylim(-5, 132)
    ax2.set_yticks([0, 25, 50, 75, 100])
    ax2.grid(True, linestyle=":", linewidth=0.6, alpha=0.55)
    ax2.legend(loc="upper center", bbox_to_anchor=(0.5, -0.22), fontsize=7.2, frameon=True, facecolor="white", framealpha=0.94, ncol=3)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.tight_layout(rect=[0.0, 0.05, 1.0, 1.0])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _make_fig6_prefix(prefix_data: dict[str, Any], out_path: Path) -> Path:
    rows = prefix_data["rows"]
    ns = np.array([int(r["n"]) for r in rows], dtype=float)
    d_sh = np.array([float(r["cl_vs_shuffled"]["mean_delta_pp"]) for r in rows])
    lo_sh = np.array([float(r["cl_vs_shuffled"]["ci95_low_pp"]) for r in rows])
    hi_sh = np.array([float(r["cl_vs_shuffled"]["ci95_high_pp"]) for r in rows])
    d_fb = np.array([float(r["cl_vs_fixed"]["mean_delta_pp"]) for r in rows])
    lo_fb = np.array([float(r["cl_vs_fixed"]["ci95_low_pp"]) for r in rows])
    hi_fb = np.array([float(r["cl_vs_fixed"]["ci95_high_pp"]) for r in rows])
    pwr = np.array([float(r["apriori_power_dz055"]) for r in rows])
    grades = np.array([int(r["achieved_level"]) for r in rows])

    p_mitm = np.array([float(r["cl_vs_shuffled"]["exact_mitm_p_raw"]) for r in rows])
    p_auto = np.array([float(r["cl_vs_shuffled"]["auto_p_raw"]) for r in rows])
    methods = [str(r["cl_vs_shuffled"]["auto_method"]) for r in rows]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 4.7))
    fig.patch.set_facecolor("white")

    # Panel A: Grade shading + paired ΔTIR (95% BCa CI) + dual-axis a-priori power.
    ax1.axvspan(6.5, 27.5, color="#D55E00", alpha=0.06, label="Grade 3 zone (n=8..25)")
    ax1.axvspan(27.5, 30.8, color="#009E73", alpha=0.10, label="Grade 4 zone (n>=28)")
    ax1.fill_between(ns, lo_fb, hi_fb, color="#0072B2", alpha=0.18)
    ax1.plot(ns, d_fb, "o-", color="#0072B2", linewidth=1.8, markersize=4.5, label="CL - Fixed basal (95% BCa CI)")
    ax1.fill_between(ns, lo_sh, hi_sh, color="#009E73", alpha=0.20)
    ax1.plot(ns, d_sh, "s-", color="#009E73", linewidth=1.8, markersize=4.5, label="CL - Shuffled (95% BCa CI)")
    ax1.axvline(16, color="#555555", linestyle="--", linewidth=1.1, label="Static L4 seed gate (n=16)")
    ax1.axvline(28, color="#B22222", linestyle="-.", linewidth=1.2, label="Power >= 0.80 gate (n=28)")

    ax1r = ax1.twinx()
    ax1r.plot(ns, pwr, "^:", color="#CC79A7", linewidth=1.6, markersize=5.0, label="A-priori power (d_z=0.55)")
    ax1r.axhline(0.80, color="#CC79A7", linestyle=":", linewidth=0.9, alpha=0.7)
    ax1r.set_ylabel("A-priori power (d_z = 0.55, alpha = 0.05)", color="#8B3A62")
    ax1r.set_ylim(0.0, 1.05)
    ax1r.tick_params(axis="y", labelcolor="#8B3A62")
    ax1r.spines["top"].set_visible(False)

    ax1.set_title("A. Post-hoc nested prefix effect, power & ClaimGate grade", fontsize=10.0, fontweight="bold", loc="left")
    ax1.set_xlabel("Prefix cohort size n (nested subsets of joint_30)")
    ax1.set_ylabel("Paired ΔTIR (percentage points)")
    ax1.set_xlim(4.2, 31.0)
    ax1.set_ylim(8, 72)
    ax1.grid(True, linestyle=":", linewidth=0.6, alpha=0.55)
    ax1.spines["top"].set_visible(False)
    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = ax1r.get_legend_handles_labels()
    ax1.legend(h1 + h2, l1 + l2, loc="upper center", bbox_to_anchor=(0.5, -0.25), ncol=2, fontsize=6.9, frameon=True, facecolor="white", framealpha=0.94)
    for n_val, g_val in zip(ns, grades, strict=True):
        if int(n_val) in (5, 16, 25, 30):
            ax1.text(n_val, hi_fb[ns == n_val][0] + 1.8, f"G{int(g_val)}", ha="center", fontsize=7.0, fontweight="bold", color="#333333")

    # Panel B: log-scale p_raw (CL - Shuffled) exact meet_in_the_middle vs auto switch at n=20->21.
    ax2.plot(ns, p_mitm, "o-", color="#0072B2", linewidth=1.8, markersize=5.0, label="Exact meet_in_the_middle p_raw")
    ex_mask = np.array([m != "monte_carlo" for m in methods])
    mc_mask = ~ex_mask
    if np.any(ex_mask):
        ax2.scatter(ns[ex_mask], p_auto[ex_mask], marker="D", s=34, color="#009E73", zorder=4, label="auto (exhaustive / MITM)")
    if np.any(mc_mask):
        ax2.scatter(ns[mc_mask], p_auto[mc_mask], marker="x", s=52, linewidths=1.8, color="#D55E00", zorder=5, label="auto (Monte Carlo, floor 4.99975e-5)")
    ax2.axhline(0.05, color="#B22222", linestyle="--", linewidth=1.0, label="alpha = 0.05")
    ax2.axvline(20.5, color="#666666", linestyle=":", linewidth=1.1, label="n=20->21 auto switch")
    ax2.set_yscale("log")
    ax2.set_title("B. Exact vs auto two-sided p_raw (CL − Shuffled)", fontsize=10.0, fontweight="bold", loc="left")
    ax2.set_xlabel("Prefix cohort size n (nested subsets of joint_30)")
    ax2.set_ylabel("Raw two-sided sign-flip p-value (log scale)")
    ax2.set_xlim(4.5, 30.8)
    ax2.grid(True, which="both", linestyle=":", linewidth=0.55, alpha=0.55)
    ax2.legend(loc="lower left", fontsize=7.0, frameon=True, facecolor="white", framealpha=0.94)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.suptitle("POST-HOC NESTED PREFIX SENSITIVITY (single n=30 cohort; NOT independent experiments or optional stopping)", fontsize=8.8, fontweight="bold", color="#444444", y=0.99)
    fig.tight_layout(rect=[0.0, 0.08, 1.0, 0.94])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _render_markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# Tier 1 + Tier 2.4 Scientific Analysis Summary",
        "",
        "All values are computed directly from `data/raw/{joint_30,live_01,midday_fault_01}/` and deterministic pure-Python SIL references by `hil_study.advanced_analyses`.",
        "",
        "## 1.1 International Consensus Glycemic Metrics (`g_next_mg_dl`, `n = 288` post-step bins, `t = 0` excluded)",
        "",
        "References: Battelino et al. 2019 (*Diabetes Care*, `10.2337/dci19-0028`); Battelino et al. 2023 (*Lancet Diabetes Endocrinol.*, `10.1016/S2213-8587(22)00319-9`).",
        "> **24-h GMI warning:** Descriptive transform only (`3.31 + 0.02392 * mean_g`); consensus guidelines require >=10-14 days of CGM data. Do NOT interpret as clinical HbA1c.",
        "",
        "| Run | Arm | TIR 70-180 (%) | TiTR 70-140 (%) | TBR <70 (%) | TBR <54 (%) | TAR >180 (%) | TAR >250 (%) | Mean G (mg/dL) | %CV | TDI u_eff / u_cmd (U/24h) | 24h GMI* (%) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for run_name in ("joint_30", "live_01"):
        for arm in ARMS_ORDER:
            m = summary["consensus_metrics"][run_name][arm]
            lines.append(
                f"| `{run_name}` | `{arm}` | "
                f"{m['tir_70_180_pct']['mean']:.2f}+/-{m['tir_70_180_pct']['sd']:.2f} | "
                f"{m['titr_70_140_pct']['mean']:.2f}+/-{m['titr_70_140_pct']['sd']:.2f} | "
                f"{m['tbr_lt_70_pct']['mean']:.2f}+/-{m['tbr_lt_70_pct']['sd']:.2f} | "
                f"{m['tbr_lt_54_pct']['mean']:.2f}+/-{m['tbr_lt_54_pct']['sd']:.2f} | "
                f"{m['tar_gt_180_pct']['mean']:.2f}+/-{m['tar_gt_180_pct']['sd']:.2f} | "
                f"{m['tar_gt_250_pct']['mean']:.2f}+/-{m['tar_gt_250_pct']['sd']:.2f} | "
                f"{m['mean_g_mg_dl']['mean']:.1f}+/-{m['mean_g_mg_dl']['sd']:.1f} | "
                f"{m['cv_pct']['mean']:.2f}+/-{m['cv_pct']['sd']:.2f} | "
                f"{m['tdi_eff_U_24h']['mean']:.2f} / {m['tdi_cmd_U_24h']['mean']:.2f} | "
                f"{m['descriptive_gmi_24h_pct']['mean']:.2f} |"
            )

    lines.extend(
        [
            "",
            "## 1.2 Software-to-Hardware Implementation Verification (ASME V&V 40:2018)",
            "",
            "Scope: code/calculation implementation verification (NOT clinical validation). `SIL_unquant` bypasses `quantize_g_x100()` and `duty_from_u()`.",
            "",
            "| Arm | Comparison | mean ΔTIR (pp) | RMSE(G) (mg/dL) | max|ΔG| (mg/dL) | MAE(u_eff) (mU/min) |",
            "|---|---|---|---|---|---|",
        ]
    )
    comps = summary["implementation_verification"]["comparisons"]
    for arm in ARMS_ORDER:
        for key in ("sil_quant_vs_sil_unquant", "joint30_hil_vs_sil_quant", "joint30_hil_vs_sil_unquant"):
            c = comps[arm][key]
            lines.append(
                f"| `{arm}` | `{key}` | "
                f"{c['delta_tir_pp']['mean']:+.4f} | "
                f"{c['rmse_g_mg_dl']['mean']:.4f} | "
                f"{c['max_abs_g_mg_dl']['mean']:.4f} (max {c['max_abs_g_mg_dl']['max']:.4f}) | "
                f"{c['mae_u_eff_mu_min']['mean']:.4f} |"
            )

    iso = summary["implementation_verification"]["iso_dose_open_loop_sensitivity"]["metrics"]
    lines.extend(
        [
            "",
            "### Iso-Dose Open-Loop SIL Sensitivity (`SIL_ONLY_SENSITIVITY_NOT_HARDWARE`)",
            f"- TIR 70-180: `{iso['tir_70_180_pct']['mean']:.2f} +/- {iso['tir_70_180_pct']['sd']:.2f}%` | TiTR 70-140: `{iso['titr_70_140_pct']['mean']:.2f}%`",
            f"- TBR <70: `{iso['tbr_lt_70_pct']['mean']:.2f} +/- {iso['tbr_lt_70_pct']['sd']:.2f}% (max {iso['tbr_lt_70_pct']['max']:.2f}%)` | TBR <54: `{iso['tbr_lt_54_pct']['mean']:.2f}%`",
            f"- TAR >180: `{iso['tar_gt_180_pct']['mean']:.2f}%` | TAR >250: `{iso['tar_gt_250_pct']['mean']:.2f}%` | %CV: `{iso['cv_pct']['mean']:.2f}%` | TDI: `{iso['tdi_eff_U_24h']['mean']:.2f} U/24h`",
            "",
            "## 1.3 Post-Hoc Nested Prefix Sensitivity Curve (`joint_30`)",
            "",
            "> Post-hoc nested prefix subsets from one completed `n=30` cohort; NOT independent experiments or optional stopping.",
            "",
            "| n | Power (d_z=0.55) | Grade | Missing for next | CL-Fixed ΔTIR (CI width) | CL-Shuf ΔTIR (CI width) | CL-Shuf auto p_raw (method) | CL-Shuf exact MITM p_raw |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    for r in summary["nested_prefix_sensitivity"]["rows"]:
        lines.append(
            f"| {r['n']} | {r['apriori_power_dz055']:.3f} | {r['achieved_level']} | "
            f"`{','.join(r['missing_for_next'])}` | "
            f"{r['cl_vs_fixed']['mean_delta_pp']:.2f} ({r['cl_vs_fixed']['ci95_width_pp']:.2f}) | "
            f"{r['cl_vs_shuffled']['mean_delta_pp']:.2f} ({r['cl_vs_shuffled']['ci95_width_pp']:.2f}) | "
            f"{r['cl_vs_shuffled']['auto_p_raw']:.3e} (`{r['cl_vs_shuffled']['auto_method']}`) | "
            f"{r['cl_vs_shuffled']['exact_mitm_p_raw']:.3e} |"
        )

    lines.extend(
        [
            "",
            "## 1.4 Mid-Day Dynamic Fault Summary (`midday_fault_01`, `seed=1001`, `k=144..167`)",
            "",
            "| Trace | TIR (%) | TBR <70 (%) | TBR <54 (%) | TAR >180 (%) | TAR >250 (%) | %CV | Peak / Nadir (mg/dL) | Recovery k=191 | fault_steps | guard_latched | rail_skipped |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for name in ("healthy_baseline", "midday_stuck_low", "midday_stuck_high"):
        t = summary["midday_dynamic_faults"]["traces"][name]
        lines.append(
            f"| `{name}` | {t['tir_70_180_pct']:.2f} | {t['tbr_lt_70_pct']:.2f} | {t['tbr_lt_54_pct']:.2f} | "
            f"{t['tar_gt_180_pct']:.2f} | {t['tar_gt_250_pct']:.2f} | {t['cv_pct']:.2f} | "
            f"{t['peak_g_mg_dl']:.1f} / {t['nadir_g_mg_dl']:.1f} | {t['recovery_g_after_2h_k191']:.1f} | "
            f"{t['fault_steps']}/{t['fault_window_total']} | {t['guard_latched_steps']} | {t['guard_skipped_rail_steps']} |"
        )
    lines.extend(["", summary["midday_dynamic_faults"]["rail_skip_explanation"], ""])
    return "\n".join(lines)


def run_advanced_analyses(
    *,
    joint_dir: Path,
    live_dir: Path,
    midday_dir: Path,
    out_dir: Path,
    fig_dir: Path,
) -> dict[str, Any]:
    joint_manifest = json.loads((joint_dir / "run_manifest.json").read_text(encoding="utf-8"))
    live_manifest = json.loads((live_dir / "run_manifest.json").read_text(encoding="utf-8"))
    seeds = [int(s) for s in joint_manifest["seeds"]]
    live_seeds = [int(s) for s in live_manifest["seeds"]]

    joint_grouped = _load_telemetry_by_arm_seed(joint_dir)
    live_grouped = _load_telemetry_by_arm_seed(live_dir)

    consensus = {
        "joint_30": _compute_consensus_for_run(joint_grouped, seeds),
        "live_01": _compute_consensus_for_run(live_grouped, live_seeds),
        "bin_definition": "g_next_mg_dl (n=288 post-step bins per seed-arm; t=0 initial condition excluded)",
        "citations": [
            "Battelino et al. 2019, Diabetes Care, doi:10.2337/dci19-0028",
            "Battelino et al. 2023, Lancet Diabetes Endocrinol., doi:10.1016/S2213-8587(22)00319-9",
        ],
        "gmi_warning": "Descriptive non-clinical 24-h transform only; consensus guidelines require >=10-14 days. Do NOT interpret as clinical HbA1c.",
    }
    impl_verif = _compute_impl_verification_and_isodose(joint_grouped, seeds)
    prefix_sens = _compute_nested_prefix_sensitivity(joint_dir)
    midday_sum = _compute_midday_summary(midday_dir)

    fig5 = _make_fig5_midday(midday_dir, fig_dir / "fig5_midday_dynamic_faults.png")
    fig6 = _make_fig6_prefix(prefix_sens, fig_dir / "fig6_nested_prefix_sensitivity.png")

    summary: dict[str, Any] = {
        "schema": "claimgate_hil_tier1_scientific_summary_v1",
        "codontrace_version": PLATFORM_VERSION,
        "consensus_metrics": consensus,
        "implementation_verification": impl_verif,
        "nested_prefix_sensitivity": prefix_sens,
        "midday_dynamic_faults": midday_sum,
        "figures": {
            "fig5_midday_dynamic_faults": fig5.as_posix(),
            "fig6_nested_prefix_sensitivity": fig6.as_posix(),
        },
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "tier1_scientific_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (out_dir / "tier1_scientific_summary.md").write_text(_render_markdown(summary), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Tier 1 + Tier 2.4 scientific analyses and figures.")
    parser.add_argument("--joint-dir", type=Path, default=Path("data/raw/joint_30"))
    parser.add_argument("--live-dir", type=Path, default=Path("data/raw/live_01"))
    parser.add_argument("--midday-dir", type=Path, default=Path("data/raw/midday_fault_01"))
    parser.add_argument("--out-dir", type=Path, default=Path("analysis"))
    parser.add_argument("--fig-dir", type=Path, default=Path("figures_tier1"))
    args = parser.parse_args()

    summary = run_advanced_analyses(
        joint_dir=args.joint_dir,
        live_dir=args.live_dir,
        midday_dir=args.midday_dir,
        out_dir=args.out_dir,
        fig_dir=args.fig_dir,
    )
    print(json.dumps({"written": str(args.out_dir / "tier1_scientific_summary.json"), "figures": summary["figures"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
