"""Unified exact-equilibrium (I_b = u_basal/(n*V_I)) live HIL run, audits, and figures_v5.

Does NOT modify STUDY_PLAN.md, src/hil_study/bergman.py, src/hil_study/protocol.py, or any
existing data/raw/{live_01,joint_30,joint_eq_30,midday_fault_01,midday_fault_30}/ directory.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import time
from collections import Counter
from pathlib import Path
from statistics import mean, median, stdev
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

from hil_study._platform import ensure_codontrace_importable
from hil_study.bergman import rk4_advance
from hil_study.equilibrium_run import sample_eq_patient, verify_zero_meal_drift
from hil_study.fault_suite import run_fault_suite
from hil_study.heldout_faults import run_heldout_faults
from hil_study.protocol import (
    BCA_RESAMPLES,
    DEFAULT_SEEDS,
    FAULT_DUTY_MISMATCH,
    FAULT_FREQ_DRIFT,
    FAULT_INJECTED_MODE,
    FAULT_NO_EDGES,
    HARDWARE_SPEC,
    INFERENTIAL_SEED,
    N_STEPS,
    POWER_SPEC,
    PWM_MAX_DUTY,
    STEP_MINUTES,
    SWARM_LIB_COMMIT,
    SWARM_LIB_VERSION,
    sha256_file,
)
from hil_study.runner import SerialHilTransport

PLATFORM_VERSION, _ = ensure_codontrace_importable()

from codontrace.claimgate import audit_bundle, parse_claimgate_bundle
from codontrace.claimgate.adapters.biomedical import audit_biomedical_study
from codontrace.claimgate.power import power_t_test
from codontrace.genesis.statistical_protocol import (
    bootstrap_ci_paired,
    holm_correction,
    sign_flip_permutation_detail,
)

EXPECTED_FW_SHA256 = "854e464dfb24c0b92f5a5a48b0cc7f3183a087571e0d28ea720668cad4661c12"
FAULT_K_START = 144
FAULT_K_END = 168
RECOVERY_K = 191
INDEP_MASK = FAULT_NO_EDGES | FAULT_DUTY_MISMATCH | FAULT_FREQ_DRIFT  # 0x07
PREFIX_NS: tuple[int, ...] = (5, 8, 12, 15, 16, 20, 21, 25, 30)
STEP_HOURS = STEP_MINUTES / 60.0

COL_BLUE = "#0072B2"
COL_ORANGE = "#D55E00"
COL_GREEN = "#009E73"
COL_PURPLE = "#CC79A7"
COL_GREY = "#7A7A7A"
COL_GOLD = "#E69F00"
COL_INK = "#1E293B"


def _stats(vals: list[float]) -> dict[str, float]:
    return {
        "n": len(vals),
        "mean": round(mean(vals), 4),
        "sd": round(stdev(vals), 4) if len(vals) > 1 else 0.0,
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
    }


def _pct(sorted_vals: list[float], q: float) -> float:
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(q * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def _consensus(g_post: list[float], u_eff: list[float], u_cmd: list[float]) -> dict[str, float]:
    n = len(g_post)
    mg = mean(g_post)
    sg = stdev(g_post) if n > 1 else 0.0
    cv = (100.0 * sg / mg) if mg > 0.0 else 0.0
    return {
        "tir_70_180_pct": 100.0 * sum(70.0 <= v <= 180.0 for v in g_post) / n,
        "titr_70_140_pct": 100.0 * sum(70.0 <= v <= 140.0 for v in g_post) / n,
        "tbr_lt_70_pct": 100.0 * sum(v < 70.0 for v in g_post) / n,
        "tbr_lt_54_pct": 100.0 * sum(v < 54.0 for v in g_post) / n,
        "tar_gt_180_pct": 100.0 * sum(v > 180.0 for v in g_post) / n,
        "tar_gt_250_pct": 100.0 * sum(v > 250.0 for v in g_post) / n,
        "mean_g_mg_dl": mg,
        "sd_g_mg_dl": sg,
        "cv_pct": cv,
        "tdi_eff_U_24h": sum(u * STEP_MINUTES for u in u_eff) / 1000.0,
        "tdi_cmd_U_24h": sum(u * STEP_MINUTES for u in u_cmd) / 1000.0,
        "descriptive_gmi_24h_pct": 3.31 + 0.02392 * mg,
        "peak_g_mg_dl": max(g_post),
        "nadir_g_mg_dl": min(g_post),
    }


def _paired_stat(left: list[float], right: list[float]) -> dict[str, Any]:
    deltas = [a - b for a, b in zip(left, right, strict=True)]
    dm = mean(deltas)
    dsd = stdev(deltas) if len(deltas) > 1 else 0.0
    dz = dm / dsd if dsd > 0.0 else 0.0
    if dsd == 0.0:
        return {
            "mean_delta": round(dm, 4),
            "sd_delta": 0.0,
            "dz": 0.0,
            "ci95_low": round(dm, 4),
            "ci95_high": round(dm, 4),
            "exact_mitm_p_raw": 1.0,
        }
    ci_lo, ci_hi = bootstrap_ci_paired(
        deltas,
        method="bca",
        resamples=BCA_RESAMPLES,
        seed=INFERENTIAL_SEED,
        confidence=0.95,
    )
    det = sign_flip_permutation_detail(deltas, seed=INFERENTIAL_SEED, method="meet_in_the_middle")
    return {
        "mean_delta": round(dm, 4),
        "sd_delta": round(dsd, 4),
        "dz": round(dz, 4),
        "ci95_low": round(ci_lo, 4),
        "ci95_high": round(ci_hi, 4),
        "exact_mitm_p_raw": det.p,
    }


def _load_tel(path: Path, arms: set[str]) -> dict[str, dict[int, list[dict[str, Any]]]]:
    out: dict[str, dict[int, list[dict[str, Any]]]] = {a: {} for a in arms}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            r = json.loads(line)
            arm = str(r["arm"])
            if arm in arms:
                out[arm].setdefault(int(r["seed"]), []).append(r)
    for arm_map in out.values():
        for rows in arm_map.values():
            rows.sort(key=lambda x: int(x["step"] if "step" in x else x["k"]))
    return out


def _summarize_midday_arm(
    arm_name: str,
    seed_records: dict[int, list[dict[str, Any]]],
    seeds: list[int],
) -> tuple[dict[str, Any], dict[int, dict[str, float]]]:
    per_seed_cm: dict[int, dict[str, float]] = {}
    recovery_vals: list[float] = []
    window_total = 0
    clean_total = 0
    indep_hits = 0
    inj_hits = 0
    per_bit = {"no_edges_0x01": 0, "duty_mismatch_0x02": 0, "freq_drift_0x04": 0}
    fp_indep = 0
    fp_any = 0
    guard_latched = 0
    guard_skipped = 0
    guard_hist: Counter[str] = Counter()
    lags: list[int] = []

    for seed in seeds:
        steps = seed_records[seed]
        cm = _consensus(
            [float(s["g_next_mg_dl"]) for s in steps],
            [float(s["u_eff"]) for s in steps],
            [float(s["u_cmd"]) for s in steps],
        )
        per_seed_cm[seed] = cm
        recovery_vals.append(float(steps[RECOVERY_K]["g_next_mg_dl"]))

        first_k: int | None = None
        for st in steps:
            k = int(st["k"])
            ff = int(st["fault_flag"])
            indep = ff & INDEP_MASK
            if FAULT_K_START <= k < FAULT_K_END:
                window_total += 1
                if ff & FAULT_INJECTED_MODE:
                    inj_hits += 1
                if indep != 0:
                    indep_hits += 1
                    if first_k is None:
                        first_k = k
                if ff & FAULT_NO_EDGES:
                    per_bit["no_edges_0x01"] += 1
                if ff & FAULT_DUTY_MISMATCH:
                    per_bit["duty_mismatch_0x02"] += 1
                if ff & FAULT_FREQ_DRIFT:
                    per_bit["freq_drift_0x04"] += 1
                if bool(st["guard_latched"]):
                    guard_latched += 1
                dcmd = int(st["duty_cmd"])
                if dcmd < 5 or dcmd > PWM_MAX_DUTY - 5:
                    guard_skipped += 1
                guard_hist[str(st["guard_fault"])] += 1
            else:
                clean_total += 1
                if indep != 0:
                    fp_indep += 1
                if ff != 0:
                    fp_any += 1
        if first_k is not None:
            lags.append(first_k - FAULT_K_START)

    mkeys = (
        "tir_70_180_pct",
        "titr_70_140_pct",
        "tbr_lt_70_pct",
        "tbr_lt_54_pct",
        "tar_gt_180_pct",
        "tar_gt_250_pct",
        "mean_g_mg_dl",
        "cv_pct",
        "peak_g_mg_dl",
        "nadir_g_mg_dl",
        "tdi_eff_U_24h",
        "descriptive_gmi_24h_pct",
    )
    summary = {
        "arm": arm_name,
        "n_seeds": len(seeds),
        "duty_mismatch_threshold_pp": 5.0,
        "window_steps_total": window_total,
        "clean_steps_total": clean_total,
        "independent_detection": {
            "mask_hex": "0x07",
            "hits_any_indep": indep_hits,
            "rate_pct": round(100.0 * indep_hits / max(1, window_total), 4),
            "per_bit_counts": per_bit,
            "detection_lag_steps": {
                "min": min(lags) if lags else None,
                "median": median(lags) if lags else None,
                "max": max(lags) if lags else None,
                "n_seeds_detected": len(lags),
            },
            "false_positives_outside_window": fp_indep,
        },
        "injected_bit_0x08_hits": inj_hits,
        "false_positives_any_bit_outside_window": fp_any,
        "loopback_guard": {
            "latched_in_window": guard_latched,
            "rail_skipped_in_window": guard_skipped,
            "window_fault_hist": dict(sorted(guard_hist.items())),
        },
        "glycemic_metrics": {k: _stats([per_seed_cm[s][k] for s in seeds]) for k in mkeys},
        "recovery_g_after_2h_k191": _stats(recovery_vals),
    }
    return summary, per_seed_cm


def run_midday_eq_live(
    *,
    port: str,
    joint_eq_dir: Path,
    out_dir: Path,
    seeds: tuple[int, ...] = DEFAULT_SEEDS,
) -> dict[str, Any]:
    drift = verify_zero_meal_drift(seeds)
    print(f"Zero-meal 24-h drift check PASS: max |dG| = {drift['max_abs_g_drift_mg_dl']:.3e} mg/dL", flush=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_cl = _load_tel(joint_eq_dir / "telemetry.jsonl", {"closed_loop_pd"})["closed_loop_pd"]

    transport = SerialHilTransport(port=port, baud=int(HARDWARE_SPEC["baud"]), crc16=True)
    t0 = time.monotonic()
    try:
        hello = transport.hello()
        if not hello.get("ok") or hello.get("firmware_sha256") != EXPECTED_FW_SHA256:
            raise RuntimeError(f"Unexpected HELLO: {hello}")
        if hello.get("swarm_lib_version") != SWARM_LIB_VERSION or hello.get("swarm_lib_commit") != SWARM_LIB_COMMIT:
            raise RuntimeError(f"Unexpected Swarm pin: {hello}")
        selftest = transport.selftest()
        if not selftest.get("pass"):
            raise RuntimeError(f"SELFTEST failed: {selftest}")

        tel_path = out_dir / "telemetry.jsonl"
        by_arm_seed: dict[str, dict[int, list[dict[str, Any]]]] = {
            "midday_stuck_low": {},
            "midday_stuck_high": {},
        }
        pre_diffs: list[float] = []
        max_pre_key = ""
        max_pre = 0.0
        dev_crc_max = 0
        total_steps = 0

        with tel_path.open("w", encoding="utf-8", newline="\n") as fh:
            for seed in seeds:
                p = sample_eq_patient(seed)
                ref_steps = ref_cl[seed]
                for arm_name, fmode_win in (("midday_stuck_low", 1), ("midday_stuck_high", 2)):
                    if not transport.reset().get("ok"):
                        raise RuntimeError(f"RESET failed seed={seed} arm={arm_name}")
                    g, x, ins = p.gb, 0.0, p.ib
                    steps_out: list[dict[str, Any]] = []
                    for k in range(N_STEPS):
                        fmode = fmode_win if (FAULT_K_START <= k < FAULT_K_END) else 0
                        g_x100 = math.floor(max(0.0, min(1000.0, g)) * 100.0 + 0.5)
                        resp = transport.step(seed, k, g_x100, 1, fmode)
                        if not resp.get("ok"):
                            raise RuntimeError(f"STEP failed seed={seed} arm={arm_name} k={k}: {resp}")
                        u_eff = float(resp["u_eff"])
                        ff = int(resp["fault_flag"])
                        crc_e = int(resp.get("crc_errors", 0))
                        dev_crc_max = max(dev_crc_max, crc_e)
                        g_obs = g
                        g, x, ins = rk4_advance(p, g, x, ins, k * STEP_MINUTES, u_eff)
                        if k < FAULT_K_START:
                            d = abs(g - float(ref_steps[k]["g_next_mg_dl"]))
                            pre_diffs.append(d)
                            if d > max_pre:
                                max_pre = d
                                max_pre_key = f"seed={seed},arm={arm_name},k={k}"
                        rec = {
                            "data_source": "LIVE_ESP32S3_HARDWARE",
                            "equilibrium_ib": True,
                            "seed": seed,
                            "arm": arm_name,
                            "k": k,
                            "fault_mode": fmode,
                            "g_obs_mg_dl": round(g_obs, 4),
                            "g_next_mg_dl": round(g, 4),
                            "u_cmd": float(resp["u_cmd"]),
                            "u_eff": u_eff,
                            "duty_cmd": int(resp["duty_cmd"]),
                            "duty_cap": float(resp["duty_cap"]),
                            "edges": int(resp["edges"]),
                            "window_us": int(resp.get("window_us", 0)),
                            "period_us": float(resp["period_us"]),
                            "latency_us": float(resp["latency_us"]),
                            "fault_flag": ff,
                            "indep_fault_bits": ff & INDEP_MASK,
                            "injected_bit": bool(ff & FAULT_INJECTED_MODE),
                            "guard_fault": str(resp.get("guard_fault", "none")),
                            "guard_latched": bool(resp.get("guard_latched", False)),
                            "crc_errors": crc_e,
                        }
                        steps_out.append(rec)
                        fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
                        total_steps += 1
                    by_arm_seed[arm_name][seed] = steps_out
                    hits = sum(1 for r in steps_out[FAULT_K_START:FAULT_K_END] if r["indep_fault_bits"] != 0)
                    print(
                        f"  [eq-midday seed {seed} | {arm_name}] indep={hits}/24 "
                        f"peak={max(r['g_next_mg_dl'] for r in steps_out):.1f} "
                        f"nadir={min(r['g_next_mg_dl'] for r in steps_out):.1f} crc={dev_crc_max}",
                        flush=True,
                    )

        elapsed_s = time.monotonic() - t0
        host_crc = int(transport.host_crc_errors)
    finally:
        transport.close()

    pre_diffs.sort()
    seed_list = list(seeds)
    s_low, _ = _summarize_midday_arm("midday_stuck_low", by_arm_seed["midday_stuck_low"], seed_list)
    s_high, _ = _summarize_midday_arm("midday_stuck_high", by_arm_seed["midday_stuck_high"], seed_list)

    ps_path = out_dir / "per_seed_summary.json"
    ps_path.write_text(
        json.dumps(
            {
                "schema": "claimgate_midday_fault_eq_30_per_seed_v1",
                "data_source": "LIVE_ESP32S3_HARDWARE",
                "synthetic": False,
                "equilibrium_ib": True,
                "arms": {"midday_stuck_low": s_low, "midday_stuck_high": s_high},
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    manifest = {
        "schema": "claimgate_midday_fault_eq_30_manifest_v1",
        "data_source": "LIVE_ESP32S3_HARDWARE",
        "synthetic": False,
        "equilibrium_ib": True,
        "ib_formula": "u_basal / (n * V_I)",
        "mode": "serial",
        "port": port,
        "crc16_framing": True,
        "host_crc_errors": host_crc,
        "device_crc_errors_max": dev_crc_max,
        "firmware_sha256": hello["firmware_sha256"],
        "swarm_lib_version": hello["swarm_lib_version"],
        "swarm_lib_commit": hello["swarm_lib_commit"],
        "seeds": seed_list,
        "n_steps_per_trace": N_STEPS,
        "fault_window_k": [FAULT_K_START, FAULT_K_END],
        "total_steps": total_steps,
        "elapsed_s": round(elapsed_s, 3),
        "mean_t_hil_step_ms": round((elapsed_s * 1000.0) / max(1, total_steps), 3),
        "healthy_baseline_ref": "data/raw/joint_eq_30 (closed_loop_pd)",
        "pre_fault_diff_vs_joint_eq_30_mg_dl": {
            "n_steps": len(pre_diffs),
            "median": round(median(pre_diffs), 4),
            "p95": round(_pct(pre_diffs, 0.95), 4),
            "p99": round(_pct(pre_diffs, 0.99), 4),
            "max": round(max_pre, 4),
            "max_key": max_pre_key,
            "n_gt_0p5": sum(1 for d in pre_diffs if d > 0.5),
        },
        "hello": hello,
        "selftest": selftest,
        "files": {
            "telemetry.jsonl": sha256_file(tel_path),
            "per_seed_summary.json": sha256_file(ps_path),
        },
    }
    man_path = out_dir / "run_manifest.json"
    man_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "SHA256SUMS").write_text(
        "\n".join(f"{sha256_file(p)}  {p.name}" for p in sorted([tel_path, ps_path, man_path], key=lambda x: x.name)) + "\n",
        encoding="utf-8",
    )
    return {"manifest": manifest, "arms": {"midday_stuck_low": s_low, "midday_stuck_high": s_high}}


# ---- Figures v5 ----
def _box(ax: plt.Axes, x: float, y: float, w: float, h: float, title: str, body: str, *, fc: str, ec: str, title_fs: float = 8.0, body_fs: float = 6.5) -> None:
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.004,rounding_size=0.014", facecolor=fc, edgecolor=ec, linewidth=1.4, zorder=3))
    ax.text(x + w / 2, y + h - 0.022, title, ha="center", va="top", fontsize=title_fs, fontweight="bold", color=COL_INK, zorder=4)
    ax.text(x + w / 2, y + (h - 0.052) / 2 + 0.004, body, ha="center", va="center", fontsize=body_fs, color="#334155", linespacing=1.34, zorder=4)


def _make_fig0_v5(out_path: Path, *, doi_archived: bool = False) -> Path:
    fig, ax = plt.subplots(figsize=(12.6, 5.5))
    fig.patch.set_facecolor("white")
    ax.set_facecolor("white")
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    ax.text(0.5, 0.96, "ClaimGate Bare-Wire ESP32-S3 HIL Verification Architecture", ha="center", va="top", fontsize=12.4, fontweight="bold", color=COL_INK)
    ax.text(0.5, 0.908, "Non-clinical bench testbed  |  Single bare jumper GPIO21 -> GPIO1  |  No DAC / No RC filter / No physical pump / Wi-Fi OFF", ha="center", va="top", fontsize=8.2, color="#475569")

    ax.add_patch(FancyBboxPatch((0.02, 0.145), 0.39, 0.71, boxstyle="round,pad=0.006,rounding_size=0.018", facecolor="#F1F7FC", edgecolor=COL_BLUE, linewidth=1.6, zorder=1))
    ax.add_patch(FancyBboxPatch((0.59, 0.145), 0.39, 0.71, boxstyle="round,pad=0.006,rounding_size=0.018", facecolor="#FCF5F9", edgecolor=COL_PURPLE, linewidth=1.6, zorder=1))
    ax.text(0.215, 0.828, "HOST PC (Python 3.14, codontrace-genesis)", ha="center", va="center", fontsize=8.7, fontweight="bold", color=COL_BLUE)
    ax.text(0.785, 0.828, "ESP32-S3 CAM (N16R8, CodonTraceSwarm 0.13.0)", ha="center", va="center", fontsize=8.7, fontweight="bold", color="#8B3A62")

    # Host blocks.
    _box(ax, 0.04, 0.615, 0.35, 0.168, "Bergman 3-State ODE Plant (RK4, dt = 0.5 min)",
         "dG/dt, dX/dt, dI/dt  |  30 paired seeds (1001..1030)\nExact equilibrium: I_b = u_basal / (n*V_I)  (drift 0.00e0)\n3 daily gamma meals  |  5-min control step (288/day)",
         fc="white", ec=COL_BLUE)
    _box(ax, 0.04, 0.40, 0.162, 0.162, "Local SHA-256 Lock",
         "STUDY_PLAN.md\nLocal SHA-256\nconfig_digest",
         fc="#EEF8F4", ec=COL_GREEN)
    _box(ax, 0.228, 0.40, 0.162, 0.162, "HashChainedJournal",
         "Append-only WAL\nSHA-256 tip chain\nfsync replay check",
         fc="#EEF8F4", ec=COL_GREEN)
    zenodo_tag = "Zenodo DOI" if doi_archived else "Zenodo draft"
    _box(ax, 0.04, 0.175, 0.35, 0.17, "ClaimGate v2 Auditor & Provenance Export",
         f"Paired sign-flip (exact MITM / MC) + BCa CI + Holm\n16 baseline + 5 extra [E] checks  |  PIRT / risk bar\nRO-Crate 1.1 JSON-LD  +  SHA256SUMS  +  {zenodo_tag}",
         fc="white", ec=COL_BLUE)
    ax.add_patch(FancyArrowPatch((0.215, 0.61), (0.215, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.1, color=COL_GREY, linestyle="--", zorder=2))
    ax.add_patch(FancyArrowPatch((0.121, 0.395), (0.121, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_GREEN, zorder=4))
    ax.add_patch(FancyArrowPatch((0.309, 0.395), (0.309, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_GREEN, zorder=4))

    # MCU blocks (extra horizontal gap between LEDC and Capture so "Bare jumper" never clips!).
    _box(ax, 0.61, 0.615, 0.35, 0.168, "On-Chip PD Controller & Fault Injector",
         "IEEE-754 double  |  K_p = 0.45, K_d = 1.80, hypo < 80\nClamp [0, 120] mU/min  |  mode 0..3 (stuck-L/H, 2 kHz)\nZero heap in loop  |  Hardware TWDT (3 s reset test)",
         fc="white", ec=COL_PURPLE)
    _box(ax, 0.61, 0.395, 0.138, 0.155, "LEDC PWM Out",
         "GPIO21 | 1 kHz\n10-bit (0..1023)\n0-100% duty",
         fc="#FFF7F0", ec=COL_ORANGE, title_fs=7.6, body_fs=6.2)
    _box(ax, 0.822, 0.395, 0.138, 0.155, "Edge Capture ISR",
         "GPIO1 PULLDOWN\nIRAM_ATTR + timer\n10 ms window",
         fc="#FFF7F0", ec=COL_ORANGE, title_fs=7.6, body_fs=6.2)
    _box(ax, 0.61, 0.175, 0.35, 0.17, "CodonTraceSwarm 0.13.0 Safety Core",
         "cts::LoopbackGuard (850-1150 Hz, 2 edges/cycle)\ncts::LineFrameDecoder<256> / formatLineFrame\napp_elf_sha256 + eFuse MAC + reset_reason (HELLO)",
         fc="white", ec=COL_PURPLE)

    # Plenty of open gap x=0.752..0.818 (0.066 wide) for arrow + pill label cleanly above arrow.
    ax.add_patch(FancyArrowPatch((0.752, 0.468), (0.818, 0.468), arrowstyle="-|>", mutation_scale=12, lw=2.3, color=COL_ORANGE, zorder=5))
    ax.text(
        0.785,
        0.492,
        "Bare jumper\nGPIO21->GPIO1",
        ha="center",
        va="bottom",
        fontsize=5.6,
        fontweight="bold",
        color=COL_ORANGE,
        linespacing=1.18,
        bbox={"boxstyle": "round,pad=0.18", "facecolor": "white", "edgecolor": COL_ORANGE, "linewidth": 0.7},
        zorder=6,
    )
    ax.add_patch(FancyArrowPatch((0.679, 0.61), (0.679, 0.555), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_ORANGE, zorder=4))
    ax.add_patch(FancyArrowPatch((0.891, 0.39), (0.891, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_PURPLE, zorder=4))

    # Central UART bridge.
    ax.add_patch(FancyBboxPatch((0.442, 0.45), 0.116, 0.195, boxstyle="round,pad=0.005,rounding_size=0.012", facecolor="#FFFBF0", edgecolor=COL_GOLD, linewidth=1.6, zorder=4))
    ax.text(0.50, 0.615, "UART0", ha="center", va="center", fontsize=8.0, fontweight="bold", color="#9A6700", zorder=5)
    ax.text(0.50, 0.525, "CH343 COM14\n115,200 8N1\nLineFrame CRC-16\nCCITT-FALSE\n<json>*XXXX\\n", ha="center", va="center", fontsize=5.9, color="#5C4300", linespacing=1.30, zorder=5)

    ax.add_patch(FancyArrowPatch((0.395, 0.705), (0.605, 0.705), arrowstyle="-|>", mutation_scale=12, lw=1.8, color=COL_BLUE, zorder=5))
    ax.text(0.50, 0.722, "STEP(seed, k,\nG_x100, arm, mode)", ha="center", va="bottom", fontsize=6.0, fontweight="bold", color=COL_BLUE, linespacing=1.2)
    ax.add_patch(FancyArrowPatch((0.605, 0.365), (0.395, 0.365), arrowstyle="-|>", mutation_scale=12, lw=1.8, color=COL_PURPLE, zorder=5))
    ax.text(0.50, 0.348, "u_eff, duty_cap, edges,\nperiod_us, fault_flag,\nguard_fault, latency_us", ha="center", va="top", fontsize=5.8, fontweight="bold", color="#8B3A62", linespacing=1.22)

    ax.add_patch(FancyBboxPatch((0.02, 0.032), 0.96, 0.068, boxstyle="round,pad=0.005,rounding_size=0.012", facecolor="#F8FAFC", edgecolor="#CBD5E1", linewidth=1.0, zorder=2))
    grade_footer = "ClaimGate Grade 5 (Zenodo DOI archived)" if doi_archived else "ClaimGate Grade capped at 4 until DOI archived"
    ax.text(0.50, 0.066, f"Untouched Octal PSRAM pins: GPIO35, GPIO36, GPIO37  |  No internal DAC  |  No RC filter  |  No analogRead()  |  No Wi-Fi / MQTT  |  {grade_footer}",
            ha="center", va="center", fontsize=6.4, color="#334155", fontweight="bold")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _make_fig2_eq(joint_dir: Path, fault_rep: dict[str, Any], heldout_rep: dict[str, Any], out_path: Path) -> Path:
    duty_errors: list[float] = []
    with (joint_dir / "telemetry.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            duty_cmd_pct = (float(row["duty_cmd"]) / PWM_MAX_DUTY) * 100.0
            duty_errors.append(float(row["duty_cap"]) - duty_cmd_pct)

    all_cases = list(fault_rep["cases"]) + list(heldout_rep["cases"])
    labels = [c["fault_id"].replace("heldout_", "[E] ") for c in all_cases]
    states: list[str] = []
    for c in all_cases:
        if c["passed"]:
            states.append("PASS")
        elif "approximate_or_unverified_test_label" in c.get("warnings", []) and "grade=1," in str(c.get("actual", "")):
            states.append("G1 CAP*")
        else:
            states.append("FAIL")
    n_g1_cap = sum(1 for s in states if s == "G1 CAP*")
    y = np.arange(len(all_cases))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.9, 6.2), gridspec_kw={"width_ratios": [1.55, 1.0]})
    fig.patch.set_facecolor("white")

    colors = [COL_GREEN if s == "PASS" else (COL_GOLD if s == "G1 CAP*" else COL_ORANGE) for s in states]
    ax1.barh(y, [1] * len(y), color=colors, height=0.72, alpha=0.88, edgecolor="white")
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=7.6)
    ax1.invert_yaxis()
    ax1.set_xticks([0.5])
    ax1.set_xticklabels(["ClaimGate / Integrity Verdict"])
    ax1.set_xlim(0, 1.0)
    for idx, st in enumerate(states):
        txt_col = COL_INK if st == "G1 CAP*" else "white"
        ax1.text(0.5, idx, st, ha="center", va="center", color=txt_col, fontsize=7.2, fontweight="bold")
    ax1.axhline(len(fault_rep["cases"]) - 0.5, color="#111111", linestyle="--", linewidth=1.0)
    title_a = (
        f"A. Fault suite ({fault_rep['passed_cases']}/{fault_rep['total_cases']} exact + {n_g1_cap} G1-capped*, "
        f"{heldout_rep['passed_cases']}/{heldout_rep['total_cases']} [E])"
        if n_g1_cap > 0
        else f"A. Fault-injection suite ({fault_rep['total_cases']} baseline + {heldout_rep['total_cases']} extra [E] checks)"
    )
    ax1.set_title(title_a, fontsize=9.5, fontweight="bold", loc="left")
    if n_g1_cap > 0:
        ax1.text(
            0.0,
            -0.11,
            "*f81e6cf3 caps unrecognized test labels (two_sample_summary, welch_t) at G1 for n<=5 (legacy test expected G3); warnings still fire.",
            transform=ax1.transAxes,
            fontsize=6.5,
            color="#475569",
            ha="left",
            va="top",
        )
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    arr = np.array(duty_errors, dtype=float)
    ax2.hist(arr, bins=33, range=(-0.5, 0.5), color=COL_BLUE, alpha=0.84, edgecolor="white")
    ax2.axvline(0.0, color="#111111", linestyle="--", linewidth=1.0)
    ax2.set_title("B. joint_eq_30 PWM duty error (cap - cmd)", fontsize=9.8, fontweight="bold", loc="left")
    ax2.set_xlabel("Duty error (percentage points)")
    ax2.set_ylabel("Control steps")
    ax2.grid(True, axis="y", linestyle=":", linewidth=0.6, alpha=0.6)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    note = f"n = {len(arr):,}\nMAE = {np.mean(np.abs(arr)):.4f}%\nMax |e| = {np.max(np.abs(arr)):.4f}%"
    ax2.text(0.97, 0.94, note, transform=ax2.transAxes, ha="right", va="top", fontsize=8.1,
             bbox={"boxstyle": "round,pad=0.35", "facecolor": "white", "edgecolor": "#CCCCCC"})

    fig.tight_layout(w_pad=2.0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _make_fig3_midday_eq(
    joint_dir: Path,
    midday_dir: Path,
    bb_eq_summary: dict[str, Any],
    contrasts: dict[str, Any],
    out_path: Path,
) -> Path:
    joint_cl = _load_tel(joint_dir / "telemetry.jsonl", {"closed_loop_pd"})["closed_loop_pd"]
    midday_all = _load_tel(midday_dir / "telemetry.jsonl", {"midday_stuck_low", "midday_stuck_high"})
    msum = json.loads((midday_dir / "per_seed_summary.json").read_text(encoding="utf-8"))["arms"]
    mman = json.loads((midday_dir / "run_manifest.json").read_text(encoding="utf-8"))
    seeds = sorted(joint_cl.keys())
    hours = (np.arange(N_STEPS) + 1) * STEP_HOURS

    def _mat(d: dict[int, list[dict[str, Any]]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        m = np.array([[float(r["g_next_mg_dl"]) for r in d[s]] for s in seeds], dtype=float)
        return m, 100.0 * np.mean((m >= 70.0) & (m <= 180.0), axis=1), 100.0 * np.mean(m < 54.0, axis=1), np.min(m, axis=1)

    m_cl, tir_cl, tbr_cl, _ = _mat(joint_cl)
    m_lo, tir_lo, tbr_lo, _ = _mat(midday_all["midday_stuck_low"])
    m_hi, tir_hi, tbr_hi, nad_hi = _mat(midday_all["midday_stuck_high"])

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.3, 4.8), gridspec_kw={"width_ratios": [1.44, 1.06]})
    fig.patch.set_facecolor("white")

    ax1.axhspan(70, 180, color=COL_GREEN, alpha=0.09, zorder=0, label="Target range (70-180 mg/dL)")
    ax1.axvspan(12, 14, color=COL_GOLD, alpha=0.17, zorder=0, label="Fault window (12-14 h, k=144..167)")
    ax1.axhline(70, color=COL_GREEN, linestyle="--", linewidth=0.9, alpha=0.65)
    ax1.axhline(180, color=COL_GREEN, linestyle="--", linewidth=0.9, alpha=0.65)
    ax1.axhline(54, color="#B22222", linestyle=":", linewidth=1.1, alpha=0.85, label="Level-2 hypo (54 mg/dL)")
    ax1.axhline(250, color="#8B0000", linestyle="--", linewidth=1.0, alpha=0.75, label="Level-2 hyper (250 mg/dL)")
    for mat, lbl, col in ((m_cl, "Healthy (joint_eq_30 CL)", COL_BLUE), (m_lo, "Mid-day stuck-LOW (mode=1)", COL_ORANGE), (m_hi, "Mid-day stuck-HIGH (mode=2)", COL_PURPLE)):
        q25, med, q75 = np.percentile(mat, [25, 50, 75], axis=0)
        ax1.fill_between(hours, q25, q75, color=col, alpha=0.20, zorder=2)
        ax1.plot(hours, med, color=col, linewidth=2.0, zorder=3, label=lbl)

    ax1.set_title("A. 24-h glucose median & IQR (midday_fault_eq_30, exact I_b)", fontsize=10.0, fontweight="bold", loc="left")
    ax1.set_xlabel("Elapsed time (hours)")
    ax1.set_ylabel("Plasma glucose (mg/dL)")
    ax1.set_xlim(0, 24)
    ax1.set_ylim(10, 445)
    ax1.set_xticks([0, 4, 8, 12, 14, 16, 20, 24])
    ax1.grid(True, linestyle=":", linewidth=0.55, alpha=0.55)
    ax1.legend(loc="upper left", fontsize=7.2, frameon=True, facecolor="white", framealpha=0.94)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    ax2.scatter(tir_cl, tbr_cl, s=34, color=COL_BLUE, alpha=0.74, edgecolors="white", linewidths=0.4, zorder=3, label="Healthy (joint_eq_30 CL, n=30)")
    ax2.scatter(tir_lo, tbr_lo, s=32, marker="^", color=COL_ORANGE, alpha=0.74, edgecolors="white", linewidths=0.4, zorder=3, label="Stuck-LOW (n=30)")
    ax2.scatter(tir_hi, tbr_hi, s=38, marker="o", color=COL_PURPLE, alpha=0.80, edgecolors=COL_INK, linewidths=0.45, zorder=4, label="Stuck-HIGH (n=30)")

    mc = (float(np.mean(tir_cl)), float(np.mean(tbr_cl)))
    mh = (float(np.mean(tir_hi)), float(np.mean(tbr_hi)))
    ax2.scatter([mc[0]], [mc[1]], s=95, marker="D", color=COL_BLUE, edgecolors=COL_INK, linewidths=1.0, zorder=5)
    ax2.scatter([mh[0]], [mh[1]], s=95, marker="D", color=COL_PURPLE, edgecolors=COL_INK, linewidths=1.0, zorder=5)
    ax2.annotate("", xy=mh, xytext=mc, arrowprops={"arrowstyle": "->", "color": COL_INK, "lw": 1.35}, zorder=6)

    d_tir = contrasts["stuck_high_minus_healthy"]["tir_70_180_pct"]["mean_delta"]
    d_tbr = contrasts["stuck_high_minus_healthy"]["tbr_lt_54_pct"]["mean_delta"]
    bb_tir = float(bb_eq_summary["metrics"]["tir_70_180_pct"]["mean"])
    bb_sd = float(bb_eq_summary["metrics"]["tir_70_180_pct"]["sd"])
    bb_tbr = float(bb_eq_summary["metrics"]["tbr_lt_54_pct"]["mean"])
    ax2.scatter([bb_tir], [bb_tbr], s=85, marker="P", color=COL_GREEN, edgecolors=COL_INK, linewidths=0.8, zorder=5, label=f"500-rule eq SIL ({bb_tir:.2f}%, SD {bb_sd:.2f}%)")

    ax2.text(
        0.97,
        0.72,
        f"Mean shift (paired):\ndTIR: {d_tir:+.2f} pp\ndTBR<54: {d_tbr:+.2f} pp\n(max {float(np.max(tbr_hi)):.2f}%,\n nadir {float(np.min(nad_hi)):.0f} mg/dL)",
        transform=ax2.transAxes,
        fontsize=6.5,
        ha="right",
        va="top",
        color=COL_INK,
        bbox={"boxstyle": "round,pad=0.28", "facecolor": "#FFF7FB", "edgecolor": COL_PURPLE, "linewidth": 0.9, "alpha": 0.96},
        zorder=7,
    )

    lo_i = msum["midday_stuck_low"]["independent_detection"]
    hi_i = msum["midday_stuck_high"]["independent_detection"]
    fp_tot = lo_i["false_positives_outside_window"] + hi_i["false_positives_outside_window"]
    clean_tot = msum["midday_stuck_low"]["clean_steps_total"] + msum["midday_stuck_high"]["clean_steps_total"]
    ax2.text(
        0.025,
        0.965,
        f"HW Fault Bits (0x07 only)\nLOW:  {lo_i['hits_any_indep']}/{msum['midday_stuck_low']['window_steps_total']} ({lo_i['rate_pct']:.0f}%), lag {lo_i['detection_lag_steps']['median']:.0f}\nHIGH: {hi_i['hits_any_indep']}/{msum['midday_stuck_high']['window_steps_total']} ({hi_i['rate_pct']:.0f}%), lag {hi_i['detection_lag_steps']['median']:.0f}\nFP: {fp_tot}/{clean_tot:,} | CRC: {mman['host_crc_errors']}/{mman['device_crc_errors_max']}",
        transform=ax2.transAxes,
        fontsize=6.4,
        fontfamily="monospace",
        ha="left",
        va="top",
        color=COL_INK,
        bbox={"boxstyle": "round,pad=0.30", "facecolor": "#F4F8F6", "edgecolor": COL_GREEN, "linewidth": 0.9, "alpha": 0.96},
        zorder=7,
    )

    x_lo = min(float(np.min(tir_lo)), float(np.min(tir_cl))) - 4.0
    x_hi = max(bb_tir, float(np.max(tir_cl)), float(np.max(tir_hi))) + 1.5
    y_hi = max(float(np.max(tbr_hi)) + 2.2, 8.8)
    ax2.set_title("B. TIR safety paradox & 0x07 detection (exact I_b)", fontsize=10.0, fontweight="bold", loc="left")
    ax2.set_xlabel("Time in range 70-180 mg/dL (%)")
    ax2.set_ylabel("Level-2 hypoglycemia TBR <54 mg/dL (%)")
    ax2.set_xlim(x_lo, x_hi)
    ax2.set_ylim(-0.55, y_hi)
    ax2.grid(True, linestyle=":", linewidth=0.55, alpha=0.55)
    ax2.legend(loc="upper center", bbox_to_anchor=(0.5, -0.18), ncol=2, fontsize=6.6, frameon=True, facecolor="white", framealpha=0.96)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.tight_layout(w_pad=2.2, rect=[0.0, 0.06, 1.0, 1.0])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _compute_prefix_eq(joint_dir: Path) -> dict[str, Any]:
    base_bundle = json.loads((joint_dir / "claimgate_bundle.json").read_text(encoding="utf-8"))
    primary_metric = base_bundle["extra"]["primary_outcome"]
    out = next(o for o in base_bundle["outcomes"] if o["metric"] == primary_metric)
    cl_all = [float(v) for v in out["values_by_arm"]["closed_loop_pd"]]
    fb_all = [float(v) for v in out["values_by_arm"]["fixed_basal"]]
    sh_all = [float(v) for v in out["values_by_arm"]["shuffled_glucose"]]

    rows = []
    for n in PREFIX_NS:
        d_fb = [a - b for a, b in zip(cl_all[:n], fb_all[:n], strict=True)]
        d_sh = [a - b for a, b in zip(cl_all[:n], sh_all[:n], strict=True)]

        def _ct(deltas: list[float]) -> dict[str, Any]:
            dm = mean(deltas)
            dsd = stdev(deltas) if len(deltas) > 1 else 0.0
            dz = dm / dsd if dsd > 0.0 else 0.0
            lo, hi = bootstrap_ci_paired(deltas, method="bca", resamples=BCA_RESAMPLES, seed=INFERENTIAL_SEED, confidence=0.95)
            auto_d = sign_flip_permutation_detail(deltas, seed=INFERENTIAL_SEED, method="auto")
            mitm_d = sign_flip_permutation_detail(deltas, seed=INFERENTIAL_SEED, method="meet_in_the_middle")
            return {"mean_delta_pp": round(dm, 4), "dz": dz, "ci95_low_pp": lo, "ci95_high_pp": hi, "ci95_width_pp": round(hi - lo, 4), "auto_p_raw": auto_d.p, "auto_method": auto_d.method, "exact_mitm_p_raw": mitm_d.p}

        c_fb = _ct(d_fb)
        c_sh = _ct(d_sh)
        raw_ps = [c_fb["auto_p_raw"], c_sh["auto_p_raw"]]
        adj_ps = list(holm_correction(raw_ps))

        b_sub = copy.deepcopy(base_bundle)
        b_sub["seeds"] = base_bundle["seeds"][:n]
        for arm in b_sub["arms"]:
            arm["n"] = n
        for o_item in b_sub["outcomes"]:
            for k in list(o_item["values_by_arm"]):
                o_item["values_by_arm"][k] = o_item["values_by_arm"][k][:n]
        b_sub["extra"]["raw_p_values"] = raw_ps
        b_sub["comparisons"][0].update(effect_size=c_fb["dz"], ci_low=c_fb["ci95_low_pp"], ci_high=c_fb["ci95_high_pp"], p=adj_ps[0])
        b_sub["comparisons"][1].update(effect_size=c_sh["dz"], ci_low=c_sh["ci95_low_pp"], ci_high=c_sh["ci95_high_pp"], p=adj_ps[1])
        rep = audit_bundle(b_sub)
        pwr = power_t_test(float(POWER_SPEC["effect_size"]), n, alpha=float(POWER_SPEC["alpha"]), kind=str(POWER_SPEC["test"]), alternative=str(POWER_SPEC["alternative"]))
        rows.append({
            "n": n,
            "apriori_power_dz055": round(pwr, 6),
            "achieved_level": rep.achieved_level,
            "public_name": rep.public_name,
            "missing_for_next": list(rep.missing_for_next),
            "cl_vs_fixed": {**c_fb, "dz": round(c_fb["dz"], 4), "ci95_low_pp": round(c_fb["ci95_low_pp"], 4), "ci95_high_pp": round(c_fb["ci95_high_pp"], 4), "p_holm_auto": adj_ps[0]},
            "cl_vs_shuffled": {**c_sh, "dz": round(c_sh["dz"], 4), "ci95_low_pp": round(c_sh["ci95_low_pp"], 4), "ci95_high_pp": round(c_sh["ci95_high_pp"], 4), "p_holm_auto": adj_ps[1]},
        })
    return {"disclaimer": "Post-hoc nested prefix subsets from joint_eq_30; NOT independent experiments or optional stopping.", "rows": rows}


def _make_fig4_prefix_eq(prefix_data: dict[str, Any], out_path: Path) -> Path:
    rows = prefix_data["rows"]
    ns = np.array([int(r["n"]) for r in rows], dtype=float)
    d_fb = np.array([float(r["cl_vs_fixed"]["mean_delta_pp"]) for r in rows])
    lo_fb = np.array([float(r["cl_vs_fixed"]["ci95_low_pp"]) for r in rows])
    hi_fb = np.array([float(r["cl_vs_fixed"]["ci95_high_pp"]) for r in rows])
    d_sh = np.array([float(r["cl_vs_shuffled"]["mean_delta_pp"]) for r in rows])
    lo_sh = np.array([float(r["cl_vs_shuffled"]["ci95_low_pp"]) for r in rows])
    hi_sh = np.array([float(r["cl_vs_shuffled"]["ci95_high_pp"]) for r in rows])
    pwr = np.array([float(r["apriori_power_dz055"]) for r in rows])
    grades = np.array([int(r["achieved_level"]) for r in rows])
    p_mitm = np.array([float(r["cl_vs_shuffled"]["exact_mitm_p_raw"]) for r in rows])
    p_auto = np.array([float(r["cl_vs_shuffled"]["auto_p_raw"]) for r in rows])
    methods = [str(r["cl_vs_shuffled"]["auto_method"]) for r in rows]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 4.7))
    fig.patch.set_facecolor("white")

    ax1.axvspan(6.5, 27.5, color=COL_ORANGE, alpha=0.06, label="Grade 3 zone (n=8..25)")
    ax1.axvspan(27.5, 30.8, color=COL_GREEN, alpha=0.10, label="Grade 4 zone (n>=28)")
    ax1.fill_between(ns, lo_fb, hi_fb, color=COL_BLUE, alpha=0.18)
    ax1.plot(ns, d_fb, "o-", color=COL_BLUE, linewidth=1.8, markersize=4.5, label="CL - Fixed basal uncomp. (95% BCa CI)")
    ax1.fill_between(ns, lo_sh, hi_sh, color=COL_GREEN, alpha=0.20)
    ax1.plot(ns, d_sh, "s-", color=COL_GREEN, linewidth=1.8, markersize=4.5, label="CL - Shuffled (95% BCa CI)")
    ax1.axvline(16, color="#555555", linestyle="--", linewidth=1.1, label="Static L4 seed gate (n=16)")
    ax1.axvline(28, color="#B22222", linestyle="-.", linewidth=1.2, label="Power >= 0.80 gate (n=28)")

    ax1r = ax1.twinx()
    ax1r.plot(ns, pwr, "^:", color=COL_PURPLE, linewidth=1.6, markersize=5.0, label="A-priori power (d_z=0.55)")
    ax1r.axhline(0.80, color=COL_PURPLE, linestyle=":", linewidth=0.9, alpha=0.7)
    ax1r.set_ylabel("A-priori power (d_z = 0.55, alpha = 0.05)", color="#8B3A62")
    ax1r.set_ylim(0.0, 1.05)
    ax1r.tick_params(axis="y", labelcolor="#8B3A62")
    ax1r.spines["top"].set_visible(False)

    ax1.set_title("A. Nested prefix effect, power & ClaimGate grade (joint_eq_30)", fontsize=9.8, fontweight="bold", loc="left")
    ax1.set_xlabel("Prefix cohort size n (nested subsets of joint_eq_30)")
    ax1.set_ylabel("Paired dTIR (percentage points)")
    ax1.set_xlim(4.2, 31.0)
    ax1.set_ylim(8, 68)
    ax1.grid(True, linestyle=":", linewidth=0.6, alpha=0.55)
    ax1.spines["top"].set_visible(False)
    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = ax1r.get_legend_handles_labels()
    ax1.legend(h1 + h2, l1 + l2, loc="upper center", bbox_to_anchor=(0.5, -0.25), ncol=2, fontsize=6.8, frameon=True, facecolor="white", framealpha=0.94)
    for nv, gv in zip(ns, grades, strict=True):
        if int(nv) in (5, 16, 25, 30):
            y_off = 4.6 if int(nv) == 16 else 2.2
            ax1.text(nv, hi_fb[ns == nv][0] + y_off, f"G{int(gv)}", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color="#333333",
                     bbox={"boxstyle": "round,pad=0.16", "facecolor": "white", "edgecolor": "#CCCCCC", "linewidth": 0.6, "alpha": 0.94})

    ax2.plot(ns, p_mitm, "o-", color=COL_BLUE, linewidth=1.8, markersize=5.0, label="Exact meet_in_the_middle p_raw")
    ex = np.array([m != "monte_carlo" for m in methods])
    mc = ~ex
    if np.any(ex):
        ax2.scatter(ns[ex], p_auto[ex], marker="D", s=34, color=COL_GREEN, zorder=4, label="auto (exhaustive / MITM)")
    if np.any(mc):
        ax2.scatter(ns[mc], p_auto[mc], marker="x", s=52, linewidths=1.8, color=COL_ORANGE, zorder=5, label="auto (Monte Carlo, floor 4.99975e-5)")
    ax2.axhline(0.05, color="#B22222", linestyle="--", linewidth=1.0, label="alpha = 0.05")
    ax2.axvline(20.5, color="#666666", linestyle=":", linewidth=1.1, label="n=20->21 auto switch")
    ax2.set_yscale("log")
    ax2.set_title("B. Exact vs auto two-sided p_raw (CL - Shuffled, eq)", fontsize=9.8, fontweight="bold", loc="left")
    ax2.set_xlabel("Prefix cohort size n (nested subsets of joint_eq_30)")
    ax2.set_ylabel("Raw two-sided sign-flip p-value (log scale)")
    ax2.set_xlim(4.2, 31.0)
    ax2.grid(True, which="both", linestyle=":", linewidth=0.55, alpha=0.55)
    ax2.legend(loc="lower left", fontsize=7.0, frameon=True, facecolor="white", framealpha=0.94)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.suptitle("POST-HOC NESTED PREFIX SENSITIVITY — joint_eq_30 (NOT independent experiments or optional stopping)", fontsize=8.8, fontweight="bold", color="#444444", y=0.99)
    fig.tight_layout(rect=[0.0, 0.08, 1.0, 0.94])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def run_unified_analysis_and_figures(
    *,
    joint_dir: Path,
    midday_dir: Path,
    joint_eq_summary_path: Path,
    out_json: Path,
    fig_dir: Path,
) -> dict[str, Any]:
    fig_dir.mkdir(parents=True, exist_ok=True)
    jeq_sum = json.loads(joint_eq_summary_path.read_text(encoding="utf-8"))
    bundle_dict = json.loads((joint_dir / "claimgate_bundle.json").read_text(encoding="utf-8"))
    parsed_bundle = parse_claimgate_bundle(bundle_dict)

    # 1. Fault suite (16) + extra/held-out (5) on joint_eq_30.
    # Hydrate extra["hardware"] in memory from run_manifest.json without touching frozen claimgate_bundle.json.
    jman = json.loads((joint_dir / "run_manifest.json").read_text(encoding="utf-8"))
    jhello = jman["hello"]
    fault_bundle = copy.deepcopy(bundle_dict)
    fault_bundle.setdefault("extra", {}).setdefault(
        "hardware",
        {
            "firmware_sha256": jhello["firmware_sha256"],
            "mac": jhello["mac"],
            "mcu_arch": jhello["mcu_arch"],
            "pins": jhello["pins"],
            "reset_reason": jhello["reset_reason"],
            "total_fault_steps": jman.get("total_fault_steps", 0),
        },
    )
    fault_rep = run_fault_suite(fault_bundle)
    heldout_rep = run_heldout_faults(joint_dir)

    # 2. Biomedical risk-bar audit on joint_eq_30 (without modifying data/raw/joint_eq_30/).
    phenomena = (
        {"name": "glucose_feedback_timing", "importance": "high", "arm": "closed_loop_pd"},
        {"name": "pwm_bare_wire_actuator_fidelity", "importance": "high", "knowledge": "partial"},
    )
    submodels = (
        {"name": "esp32s3_pd_controller", "role": "device", "use_experiment": True, "evidence_categories": [1, 3]},
        {"name": "bergman_virtual_patient", "role": "patient", "level": 2, "evidence_categories": [2, 6]},
    )
    bio_eq = audit_biomedical_study(
        {
            "question_of_interest": "Does closed-loop PD glucose feedback on ESP32-S3 improve TIR over fixed basal (uncomp. ref.) and shuffled glucose under exact I_b equilibrium?",
            "context_of_use": "Bench-level bare-wire PWM HIL audit benchmark only; non-clinical.",
            "model_influence": 3,
            "decision_consequence": 3,
            "phenomena": phenomena,
            "submodels": submodels,
        },
        experiment=parsed_bundle,
    )

    # 3. Paired midday_fault_eq_30 vs healthy joint_eq_30 contrasts (10,000 BCa + exact MITM).
    mman = json.loads((midday_dir / "run_manifest.json").read_text(encoding="utf-8"))
    msum = json.loads((midday_dir / "per_seed_summary.json").read_text(encoding="utf-8"))
    seeds = [int(s) for s in mman["seeds"]]

    healthy_tel = _load_tel(joint_dir / "telemetry.jsonl", {"closed_loop_pd"})["closed_loop_pd"]
    midday_tel = _load_tel(midday_dir / "telemetry.jsonl", {"midday_stuck_low", "midday_stuck_high"})

    cm_healthy = {
        s: _consensus([float(r["g_next_mg_dl"]) for r in healthy_tel[s]], [float(r["u_eff"]) for r in healthy_tel[s]], [float(r["u_cmd"]) for r in healthy_tel[s]])
        for s in seeds
    }
    _, cm_low = _summarize_midday_arm("midday_stuck_low", midday_tel["midday_stuck_low"], seeds)
    _, cm_high = _summarize_midday_arm("midday_stuck_high", midday_tel["midday_stuck_high"], seeds)

    midday_contrasts = {
        "stuck_high_minus_healthy": {
            "tir_70_180_pct": _paired_stat([cm_high[s]["tir_70_180_pct"] for s in seeds], [cm_healthy[s]["tir_70_180_pct"] for s in seeds]),
            "tbr_lt_54_pct": _paired_stat([cm_high[s]["tbr_lt_54_pct"] for s in seeds], [cm_healthy[s]["tbr_lt_54_pct"] for s in seeds]),
            "tbr_lt_70_pct": _paired_stat([cm_high[s]["tbr_lt_70_pct"] for s in seeds], [cm_healthy[s]["tbr_lt_70_pct"] for s in seeds]),
            "titr_70_140_pct": _paired_stat([cm_high[s]["titr_70_140_pct"] for s in seeds], [cm_healthy[s]["titr_70_140_pct"] for s in seeds]),
        },
        "stuck_low_minus_healthy": {
            "tir_70_180_pct": _paired_stat([cm_low[s]["tir_70_180_pct"] for s in seeds], [cm_healthy[s]["tir_70_180_pct"] for s in seeds]),
            "tar_gt_250_pct": _paired_stat([cm_low[s]["tar_gt_250_pct"] for s in seeds], [cm_healthy[s]["tar_gt_250_pct"] for s in seeds]),
            "tar_gt_180_pct": _paired_stat([cm_low[s]["tar_gt_180_pct"] for s in seeds], [cm_healthy[s]["tar_gt_180_pct"] for s in seeds]),
            "cv_pct": _paired_stat([cm_low[s]["cv_pct"] for s in seeds], [cm_healthy[s]["cv_pct"] for s in seeds]),
        },
    }

    # 4. Nested prefix sensitivity on joint_eq_30.
    prefix_eq = _compute_prefix_eq(joint_dir)

    # 5. Render all 5 unified figures_v5 PNGs.
    from hil_study.make_figures_v4 import make_fig1_eq

    f0 = _make_fig0_v5(fig_dir / "fig0_system_architecture.png")
    f1 = make_fig1_eq(joint_dir, fig_dir / "fig1_eq_glucose_tir.png")
    f2 = _make_fig2_eq(joint_dir, fault_rep, heldout_rep, fig_dir / "fig2_fault_matrix_pwm_error.png")
    f3 = _make_fig3_midday_eq(joint_dir, midday_dir, jeq_sum["basal_plus_bolus_eq_30_sil"], midday_contrasts, fig_dir / "fig3_midday_fault_eq_30.png")
    f4 = _make_fig4_prefix_eq(prefix_eq, fig_dir / "fig4_nested_prefix_eq_30.png")

    # Save exact duty error summary directly from joint_eq_30 telemetry.
    with (joint_dir / "telemetry.jsonl").open("r", encoding="utf-8") as fh:
        d_errs = [float(r["duty_cap"]) - (int(r["duty_cmd"]) / PWM_MAX_DUTY) * 100.0 for r in (json.loads(l) for l in fh if l.strip())]

    out_payload = {
        "schema": "claimgate_v5_unified_eq_summary_v1",
        "codontrace_version": PLATFORM_VERSION,
        "primary_dataset": "joint_eq_30",
        "equilibrium_ib": True,
        "ib_formula": "u_basal / (n * V_I)",
        "fault_suite_joint_eq_30": {
            "total_cases": fault_rep["total_cases"],
            "passed_cases": fault_rep["passed_cases"],
            "all_passed": fault_rep["all_passed"],
            "failed_cases": [c for c in fault_rep["cases"] if not c["passed"]],
        },
        "heldout_faults_joint_eq_30": {
            "total_cases": heldout_rep["total_cases"],
            "passed_cases": heldout_rep["passed_cases"],
            "all_passed": heldout_rep["all_passed"],
            "failed_cases": [c for c in heldout_rep["cases"] if not c["passed"]],
        },
        "joint_eq_30_pwm_duty_error": {
            "n": len(d_errs),
            "mae_pct": round(sum(abs(e) for e in d_errs) / len(d_errs), 4),
            "max_abs_pct": round(max(abs(e) for e in d_errs), 4),
            "min_pct": round(min(d_errs), 4),
            "max_pct": round(max(d_errs), 4),
        },
        "biomedical_study_joint_eq_30": bio_eq.to_dict(),
        "midday_fault_eq_30": {
            "manifest": {k: mman[k] for k in ("data_source", "synthetic", "equilibrium_ib", "firmware_sha256", "swarm_lib_version", "swarm_lib_commit", "total_steps", "elapsed_s", "mean_t_hil_step_ms", "host_crc_errors", "device_crc_errors_max", "pre_fault_diff_vs_joint_eq_30_mg_dl")},
            "arms": msum["arms"],
            "paired_contrasts_vs_joint_eq_30_healthy": midday_contrasts,
        },
        "nested_prefix_eq_30": prefix_eq,
        "figures_v5": {p.name: {"path": p.as_posix(), "bytes": p.stat().st_size} for p in (f0, f1, f2, f3, f4)},
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(out_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out_payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Unified joint_eq_30 live midday faults, audits, and figures_v5.")
    parser.add_argument("--exp", choices=("smoke", "midday-eq-30", "analyze"), required=True)
    parser.add_argument("--port", default=HARDWARE_SPEC["default_port"])
    parser.add_argument("--joint-dir", type=Path, default=Path("data/raw/joint_eq_30"))
    parser.add_argument("--midday-dir", type=Path, default=Path("data/raw/midday_fault_eq_30"))
    parser.add_argument("--joint-eq-summary", type=Path, default=Path("analysis/joint_eq_30_summary.json"))
    parser.add_argument("--out-json", type=Path, default=Path("analysis/v5_unified_eq_summary.json"))
    parser.add_argument("--fig-dir", type=Path, default=Path("figures_v5"))
    args = parser.parse_args()

    if args.exp == "smoke":
        res = run_midday_eq_live(port=args.port, joint_eq_dir=args.joint_dir, out_dir=Path("data/raw/_smoke_midday_eq_1001"), seeds=(1001,))
        print(json.dumps({"pre_fault": res["manifest"]["pre_fault_diff_vs_joint_eq_30_mg_dl"], "host_crc": res["manifest"]["host_crc_errors"], "dev_crc": res["manifest"]["device_crc_errors_max"], "low_indep": res["arms"]["midday_stuck_low"]["independent_detection"], "high_indep": res["arms"]["midday_stuck_high"]["independent_detection"]}, indent=2))
        return 0
    if args.exp == "midday-eq-30":
        res = run_midday_eq_live(port=args.port, joint_eq_dir=args.joint_dir, out_dir=args.midday_dir, seeds=DEFAULT_SEEDS)
        print(json.dumps({"total_steps": res["manifest"]["total_steps"], "elapsed_s": res["manifest"]["elapsed_s"], "pre_fault": res["manifest"]["pre_fault_diff_vs_joint_eq_30_mg_dl"]}, indent=2))
        return 0
    out = run_unified_analysis_and_figures(
        joint_dir=args.joint_dir,
        midday_dir=args.midday_dir,
        joint_eq_summary_path=args.joint_eq_summary,
        out_json=args.out_json,
        fig_dir=args.fig_dir,
    )
    print(json.dumps({"out_json": str(args.out_json), "fault_suite": out["fault_suite_joint_eq_30"]["passed_cases"], "heldout": out["heldout_faults_joint_eq_30"]["passed_cases"], "figures_v5": out["figures_v5"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
