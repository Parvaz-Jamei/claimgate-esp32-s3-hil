"""Post-hoc exploratory runs addressing reviewer requests without touching locked protocol/data.

1. ``basal_plus_bolus_30`` (``EXPLORATORY_SIL_ONLY``): zero-tuning textbook 500-rule announced
   meal bolus with 10-bit PWM quantization, executed purely in Python (no firmware change,
   no peeking at ``closed_loop_pd``). Written under ``data/sim_smoke/`` (NOT ``data/raw/``)
   so ``data/raw/`` remains strictly live hardware telemetry.
2. ``midday_fault_30`` (``LIVE_ESP32S3_HARDWARE``): full 30-seed dynamic mid-day stuck-LOW
   (``mode=1``) and stuck-HIGH (``mode=2``) faults on ``k=144..167`` over ``COM14`` with
   ``CodonTraceSwarm 0.13.0`` CRC-16 framing on unchanged ``build_v2`` firmware. Tracks
   independent hardware fault bits (``fault_flag & 0x07``) strictly separately from the
   injected-mode bit (``0x08``).
"""

from __future__ import annotations

import argparse
import json
import math
import time
from collections import Counter
from pathlib import Path
from statistics import mean, median, stdev
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.bergman import (
    duty_from_u,
    rk4_advance,
    sample_virtual_patient,
    u_from_duty_pct,
)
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
    PWM_MAX_DUTY,
    STEP_MINUTES,
    SWARM_LIB_COMMIT,
    SWARM_LIB_VERSION,
    U_BASAL_MU_MIN,
    U_MAX_MU_MIN,
    sha256_file,
)
from hil_study.runner import SerialHilTransport

ensure_codontrace_importable()

from codontrace.genesis.statistical_protocol import (
    bootstrap_ci_paired,
    sign_flip_permutation_detail,
)

EXPECTED_FW_SHA256 = "854e464dfb24c0b92f5a5a48b0cc7f3183a087571e0d28ea720668cad4661c12"
FAULT_K_START = 144
FAULT_K_END = 168  # exclusive -> 24 steps: k=144..167
RECOVERY_K = 191  # 2 h post-fault
INDEP_MASK = FAULT_NO_EDGES | FAULT_DUTY_MISMATCH | FAULT_FREQ_DRIFT  # 0x07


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
    n = len(g_post)
    mean_g = mean(g_post)
    sd_g = stdev(g_post) if n > 1 else 0.0
    cv_pct = (100.0 * sd_g / mean_g) if mean_g > 0.0 else 0.0
    tdi_eff = sum(u * STEP_MINUTES for u in u_eff) / 1000.0
    tdi_cmd = sum(u * STEP_MINUTES for u in u_cmd) / 1000.0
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


def _load_joint30_closed_loop(joint_dir: Path) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    with (joint_dir / "telemetry.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec["arm"] == "closed_loop_pd":
                grouped.setdefault(int(rec["seed"]), []).append(rec)
    for rows in grouped.values():
        rows.sort(key=lambda r: int(r["step"]))
    return grouped


def run_basal_plus_bolus_sil(
    *,
    joint_dir: Path,
    out_dir: Path,
    seeds: tuple[int, ...] = DEFAULT_SEEDS,
) -> dict[str, Any]:
    """Run zero-tuning textbook 500-rule announced meal bolus in SIL (10-bit PWM quantized)."""
    tdd_basal = U_BASAL_MU_MIN * 1440.0 / 1000.0  # 21.60 U/24 h
    tdd_est = 2.0 * tdd_basal  # 50/50 basal/bolus split -> 43.20 U/24 h
    icr_g_per_u = 500.0 / tdd_est  # 11.574074... g/U
    mu_per_g = 1000.0 / icr_g_per_u  # 86.40 mU/g carb
    max_bolus_rate = U_MAX_MU_MIN - U_BASAL_MU_MIN  # 105.0 mU/min

    joint_cl = _load_joint30_closed_loop(joint_dir)

    per_seed_bb: list[dict[str, Any]] = []
    per_seed_cl: list[dict[str, float]] = []
    per_seed_iso: list[dict[str, float]] = []

    for seed in seeds:
        p = sample_virtual_patient(seed)
        meal_schedule: dict[int, float] = {}
        for meal in p.meals:
            k_m = math.ceil(meal.start_min / STEP_MINUTES)
            bolus_mu = (meal.carbs_g / icr_g_per_u) * 1000.0
            meal_schedule[k_m] = meal_schedule.get(k_m, 0.0) + bolus_mu

        g, x, ins = p.gb, 0.0, p.ib
        bolus_rem_mu = 0.0
        gs: list[float] = []
        u_cmds: list[float] = []
        u_effs: list[float] = []
        for k in range(N_STEPS):
            if k in meal_schedule:
                bolus_rem_mu += meal_schedule[k]
            u_bolus = min(max_bolus_rate, bolus_rem_mu / STEP_MINUTES)
            u_cmd = U_BASAL_MU_MIN + u_bolus
            bolus_rem_mu = max(0.0, bolus_rem_mu - u_bolus * STEP_MINUTES)
            duty = duty_from_u(u_cmd)
            u_eff = u_from_duty_pct((duty / PWM_MAX_DUTY) * 100.0)
            g, x, ins = rk4_advance(p, g, x, ins, k * STEP_MINUTES, u_eff)
            gs.append(g)
            u_cmds.append(u_cmd)
            u_effs.append(u_eff)

        cm = _consensus_metrics(gs, u_effs, u_cmds)
        per_seed_bb.append(
            {
                "seed": seed,
                "remaining_bolus_mu_end": round(bolus_rem_mu, 6),
                **{k: round(v, 4) for k, v in cm.items()},
            }
        )

        # Matched joint_30 closed_loop_pd metrics for paired contrast.
        cl_rows = joint_cl[seed]
        cl_g = [float(r["g_next_mg_dl"]) for r in cl_rows]
        cl_ueff = [float(r["u_eff"]) for r in cl_rows]
        cl_ucmd = [float(r["u_cmd"]) for r in cl_rows]
        per_seed_cl.append(_consensus_metrics(cl_g, cl_ueff, cl_ucmd))

        # Matched iso-dose SIL reference (10-bit quantized constant u_iso = mean(u_eff_cl)).
        u_iso = mean(cl_ueff)
        d_iso = duty_from_u(u_iso)
        u_iso_q = u_from_duty_pct((d_iso / PWM_MAX_DUTY) * 100.0)
        gi, xi, ii = p.gb, 0.0, p.ib
        g_iso: list[float] = []
        for k in range(N_STEPS):
            gi, xi, ii = rk4_advance(p, gi, xi, ii, k * STEP_MINUTES, u_iso_q)
            g_iso.append(gi)
        per_seed_iso.append(_consensus_metrics(g_iso, [u_iso_q] * N_STEPS, [u_iso] * N_STEPS))

    metric_keys = (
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

    deltas_tir = [
        cl["tir_70_180_pct"] - bb["tir_70_180_pct"]
        for cl, bb in zip(per_seed_cl, per_seed_bb, strict=True)
    ]
    d_mean = mean(deltas_tir)
    d_sd = stdev(deltas_tir) if len(deltas_tir) > 1 else 0.0
    dz = d_mean / d_sd if d_sd > 0.0 else 0.0
    ci_lo, ci_hi = bootstrap_ci_paired(
        deltas_tir,
        method="bca",
        resamples=BCA_RESAMPLES,
        seed=INFERENTIAL_SEED,
        confidence=0.95,
    )
    mitm = sign_flip_permutation_detail(
        deltas_tir,
        seed=INFERENTIAL_SEED,
        method="meet_in_the_middle",
    )

    deltas_tbr = [
        cl["tbr_lt_70_pct"] - bb["tbr_lt_70_pct"]
        for cl, bb in zip(per_seed_cl, per_seed_bb, strict=True)
    ]
    deltas_titr = [
        cl["titr_70_140_pct"] - bb["titr_70_140_pct"]
        for cl, bb in zip(per_seed_cl, per_seed_bb, strict=True)
    ]

    result: dict[str, Any] = {
        "schema": "claimgate_basal_bolus_exploratory_sil_v1",
        "data_source": "EXPLORATORY_SIL_ONLY",
        "synthetic": True,
        "firmware_change": False,
        "rationale": (
            "Executed in pure Python SIL with identical RK4 Bergman plant and 10-bit PWM quantization "
            "(matching iso_dose) to avoid altering locked build_v2 firmware_sha256, since esp32s3_hil.ino "
            "has no open-loop arbitrary-dose command."
        ),
        "rule": {
            "name": "zero_tuning_500_rule_announced_meal_bolus",
            "tdd_basal_U_24h": round(tdd_basal, 4),
            "tdd_est_U_24h": round(tdd_est, 4),
            "icr_g_per_U": round(icr_g_per_u, 4),
            "mu_per_g_carb": round(mu_per_g, 4),
            "max_bolus_rate_mu_min": round(max_bolus_rate, 4),
            "pump_cap_mu_min": round(U_MAX_MU_MIN, 4),
            "peeks_at_closed_loop_pd": False,
        },
        "n_seeds": len(seeds),
        "metrics": {k: _stats([float(r[k]) for r in per_seed_bb]) for k in metric_keys},
        "iso_dose_quantized_reference": {
            "label": "EXPLORATORY_SIL_ONLY",
            "metrics": {k: _stats([float(r[k]) for r in per_seed_iso]) for k in metric_keys},
        },
        "paired_closed_loop_joint30_minus_basal_bolus": {
            "metric": "tir_70_180_pct",
            "mean_delta_pp": round(d_mean, 4),
            "sd_delta_pp": round(d_sd, 4),
            "dz": round(dz, 4),
            "ci95_low_pp": round(ci_lo, 4),
            "ci95_high_pp": round(ci_hi, 4),
            "exact_mitm_p_raw": mitm.p,
            "exact_mitm_method": mitm.method,
            "inferential_seed": INFERENTIAL_SEED,
            "bca_resamples": BCA_RESAMPLES,
            "mean_delta_titr_pp": round(mean(deltas_titr), 4),
            "mean_delta_tbr_lt_70_pp": round(mean(deltas_tbr), 4),
        },
        "gmi_warning": "Descriptive non-clinical 24-h transform only; consensus guidelines require >=10-14 days.",
        "per_seed": per_seed_bb,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "basal_bolus_exploratory_30.json"
    target.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def _summarize_midday_arm(
    arm_name: str,
    seed_records: dict[int, list[dict[str, Any]]],
    seeds: list[int],
) -> dict[str, Any]:
    cm_rows: list[dict[str, float]] = []
    recovery_vals: list[float] = []
    indep_window_total = 0
    indep_hit_any = 0
    indep_bit_counts: dict[str, int] = {"no_edges_0x01": 0, "duty_mismatch_0x02": 0, "freq_drift_0x04": 0}
    injected_bit_hits = 0
    false_pos_indep = 0
    false_pos_any = 0
    clean_steps_total = 0
    guard_latched_window = 0
    guard_rail_skipped_window = 0
    guard_fault_hist: Counter[str] = Counter()
    lags_indep: list[int] = []
    seeds_never_flagged: list[int] = []

    for seed in seeds:
        steps = seed_records[seed]
        g_post = [float(s["g_next_mg_dl"]) for s in steps]
        u_eff = [float(s["u_eff"]) for s in steps]
        u_cmd = [float(s["u_cmd"]) for s in steps]
        cm_rows.append(_consensus_metrics(g_post, u_eff, u_cmd))
        recovery_vals.append(float(steps[RECOVERY_K]["g_next_mg_dl"]))

        first_indep_k: int | None = None
        for st in steps:
            k = int(st["k"])
            ff = int(st["fault_flag"])
            indep = ff & INDEP_MASK
            in_window = FAULT_K_START <= k < FAULT_K_END
            if in_window:
                indep_window_total += 1
                if ff & FAULT_INJECTED_MODE:
                    injected_bit_hits += 1
                if indep != 0:
                    indep_hit_any += 1
                    if first_indep_k is None:
                        first_indep_k = k
                if ff & FAULT_NO_EDGES:
                    indep_bit_counts["no_edges_0x01"] += 1
                if ff & FAULT_DUTY_MISMATCH:
                    indep_bit_counts["duty_mismatch_0x02"] += 1
                if ff & FAULT_FREQ_DRIFT:
                    indep_bit_counts["freq_drift_0x04"] += 1
                if bool(st["guard_latched"]):
                    guard_latched_window += 1
                duty_cmd = int(st["duty_cmd"])
                if duty_cmd < 5 or duty_cmd > PWM_MAX_DUTY - 5:
                    guard_rail_skipped_window += 1
                guard_fault_hist[str(st["guard_fault"])] += 1
            else:
                clean_steps_total += 1
                if indep != 0:
                    false_pos_indep += 1
                if ff != 0:
                    false_pos_any += 1
        if first_indep_k is not None:
            lags_indep.append(first_indep_k - FAULT_K_START)
        else:
            seeds_never_flagged.append(seed)

    metric_keys = (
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
    )
    return {
        "arm": arm_name,
        "n_seeds": len(seeds),
        "window_steps_total": indep_window_total,
        "clean_steps_total": clean_steps_total,
        "independent_detection": {
            "mask_hex": "0x07",
            "hits_any_indep": indep_hit_any,
            "rate_pct": round(100.0 * indep_hit_any / max(1, indep_window_total), 4),
            "per_bit_counts": indep_bit_counts,
            "detection_lag_steps": (
                {
                    "min": min(lags_indep),
                    "median": median(lags_indep),
                    "max": max(lags_indep),
                    "n_seeds_detected": len(lags_indep),
                    "seeds_never_flagged": seeds_never_flagged,
                }
                if lags_indep
                else {"n_seeds_detected": 0, "seeds_never_flagged": seeds_never_flagged}
            ),
            "false_positives_outside_window": false_pos_indep,
        },
        "injected_bit_0x08_hits": injected_bit_hits,
        "false_positives_any_bit_outside_window": false_pos_any,
        "loopback_guard": {
            "latched_in_window": guard_latched_window,
            "rail_skipped_in_window": guard_rail_skipped_window,
            "window_fault_hist": dict(sorted(guard_fault_hist.items())),
        },
        "glycemic_metrics": {k: _stats([r[k] for r in cm_rows]) for k in metric_keys},
        "recovery_g_after_2h_k191": _stats(recovery_vals),
    }


def run_midday_fault_live(
    *,
    port: str,
    joint_dir: Path,
    out_dir: Path,
    seeds: tuple[int, ...] = DEFAULT_SEEDS,
    compare_midday01: Path | None = None,
) -> dict[str, Any]:
    """Run live ESP32-S3 dynamic mid-day stuck-LOW and stuck-HIGH faults on COM14."""
    out_dir.mkdir(parents=True, exist_ok=True)
    joint_cl = _load_joint30_closed_loop(joint_dir)

    transport = SerialHilTransport(port=port, baud=int(HARDWARE_SPEC["baud"]), crc16=True)
    t_start = time.monotonic()
    try:
        hello = transport.hello()
        if not hello.get("ok"):
            raise RuntimeError(f"HELLO failed: {hello}")
        if hello.get("firmware_sha256") != EXPECTED_FW_SHA256:
            raise RuntimeError(
                f"Unexpected firmware_sha256: {hello.get('firmware_sha256')} != {EXPECTED_FW_SHA256}"
            )
        if hello.get("swarm_lib_version") != SWARM_LIB_VERSION or hello.get("swarm_lib_commit") != SWARM_LIB_COMMIT:
            raise RuntimeError(f"Unexpected CodonTraceSwarm version/commit in HELLO: {hello}")

        selftest = transport.selftest()
        if not selftest.get("pass"):
            raise RuntimeError(f"SELFTEST failed: {selftest}")

        tel_path = out_dir / "telemetry.jsonl"
        modes = (("midday_stuck_low", 1), ("midday_stuck_high", 2))
        by_arm_seed: dict[str, dict[int, list[dict[str, Any]]]] = {
            "midday_stuck_low": {},
            "midday_stuck_high": {},
        }
        max_pre_fault_diff = 0.0
        max_pre_fault_key = ""
        device_crc_errors_max = 0
        total_steps = 0

        with tel_path.open("w", encoding="utf-8", newline="\n") as fh:
            for seed in seeds:
                patient = sample_virtual_patient(seed)
                ref_cl = joint_cl[seed]
                for arm_name, fault_mode_win in modes:
                    reset_resp = transport.reset()
                    if not reset_resp.get("ok"):
                        raise RuntimeError(f"RESET failed seed={seed} arm={arm_name}: {reset_resp}")

                    g, x, ins = patient.gb, 0.0, patient.ib
                    steps_out: list[dict[str, Any]] = []
                    for k in range(N_STEPS):
                        fmode = fault_mode_win if (FAULT_K_START <= k < FAULT_K_END) else 0
                        g_x100 = math.floor(max(0.0, min(1000.0, g)) * 100.0 + 0.5)
                        resp = transport.step(seed, k, g_x100, 1, fmode)
                        if not resp.get("ok"):
                            raise RuntimeError(f"STEP failed seed={seed} arm={arm_name} k={k}: {resp}")

                        u_cmd = float(resp["u_cmd"])
                        u_eff = float(resp["u_eff"])
                        duty_cmd = int(resp["duty_cmd"])
                        duty_cap = float(resp["duty_cap"])
                        fault_flag = int(resp["fault_flag"])
                        crc_errs = int(resp.get("crc_errors", 0))
                        device_crc_errors_max = max(device_crc_errors_max, crc_errs)

                        g_obs = g
                        g, x, ins = rk4_advance(patient, g, x, ins, k * STEP_MINUTES, u_eff)
                        if k < FAULT_K_START:
                            diff = abs(g - float(ref_cl[k]["g_next_mg_dl"]))
                            if diff > max_pre_fault_diff:
                                max_pre_fault_diff = diff
                                max_pre_fault_key = f"seed={seed},arm={arm_name},k={k}"

                        rec = {
                            "data_source": "LIVE_ESP32S3_HARDWARE",
                            "seed": seed,
                            "arm": arm_name,
                            "k": k,
                            "fault_mode": fmode,
                            "g_obs_mg_dl": round(g_obs, 4),
                            "g_next_mg_dl": round(g, 4),
                            "u_cmd": u_cmd,
                            "u_eff": u_eff,
                            "duty_cmd": duty_cmd,
                            "duty_cap": duty_cap,
                            "edges": int(resp["edges"]),
                            "window_us": int(resp.get("window_us", 0)),
                            "period_us": float(resp["period_us"]),
                            "latency_us": float(resp["latency_us"]),
                            "fault_flag": fault_flag,
                            "indep_fault_bits": fault_flag & INDEP_MASK,
                            "injected_bit": bool(fault_flag & FAULT_INJECTED_MODE),
                            "guard_fault": str(resp.get("guard_fault", "none")),
                            "guard_latched": bool(resp.get("guard_latched", False)),
                            "crc_errors": crc_errs,
                        }
                        steps_out.append(rec)
                        fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
                        total_steps += 1

                    by_arm_seed[arm_name][seed] = steps_out
                    indep_hits = sum(1 for r in steps_out[FAULT_K_START:FAULT_K_END] if r["indep_fault_bits"] != 0)
                    print(
                        f"  [seed {seed} | {arm_name}] indep={indep_hits}/24 "
                        f"peak={max(r['g_next_mg_dl'] for r in steps_out):.1f} "
                        f"nadir={min(r['g_next_mg_dl'] for r in steps_out):.1f} "
                        f"crc={device_crc_errors_max}",
                        flush=True,
                    )

        elapsed_s = time.monotonic() - t_start
        host_crc_errors = int(transport.host_crc_errors)
    finally:
        transport.close()

    midday01_check: dict[str, Any] | None = None
    if compare_midday01 is not None and compare_midday01.is_file() and 1001 in by_arm_seed["midday_stuck_low"]:
        m01 = json.loads(compare_midday01.read_text(encoding="utf-8"))
        diffs: dict[str, float] = {}
        for arm_name in ("midday_stuck_low", "midday_stuck_high"):
            ref_steps = m01["traces"][arm_name]["steps"]
            cur_steps = by_arm_seed[arm_name][1001]
            diffs[arm_name] = round(
                max(abs(float(a["g_next_mg_dl"]) - float(b["g_next_mg_dl"])) for a, b in zip(cur_steps, ref_steps, strict=True)),
                4,
            )
        midday01_check = {"max_abs_g_diff_vs_midday_fault_01_mg_dl": diffs}

    seed_list = list(seeds)
    summaries = {
        arm_name: _summarize_midday_arm(arm_name, by_arm_seed[arm_name], seed_list)
        for arm_name in ("midday_stuck_low", "midday_stuck_high")
    }

    per_seed_summary = {
        "schema": "claimgate_midday_fault_30_per_seed_v1",
        "data_source": "LIVE_ESP32S3_HARDWARE",
        "synthetic": False,
        "arms": summaries,
    }
    ps_path = out_dir / "per_seed_summary.json"
    ps_path.write_text(json.dumps(per_seed_summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    manifest = {
        "schema": "claimgate_midday_fault_30_manifest_v1",
        "data_source": "LIVE_ESP32S3_HARDWARE",
        "synthetic": False,
        "mode": "serial",
        "port": port,
        "crc16_framing": True,
        "host_crc_errors": host_crc_errors,
        "device_crc_errors_max": device_crc_errors_max,
        "swarm_lib_version": hello.get("swarm_lib_version"),
        "swarm_lib_commit": hello.get("swarm_lib_commit"),
        "firmware_sha256": hello.get("firmware_sha256"),
        "reset_reason": hello.get("reset_reason"),
        "seeds": seed_list,
        "n_steps_per_trace": N_STEPS,
        "fault_window_k": [FAULT_K_START, FAULT_K_END],
        "total_steps": total_steps,
        "elapsed_s": round(elapsed_s, 3),
        "mean_t_hil_step_ms": round((elapsed_s * 1000.0) / max(1, total_steps), 3),
        "healthy_baseline_ref": "data/raw/joint_30 (closed_loop_pd)",
        "pre_fault_max_abs_g_diff_vs_joint30_mg_dl": round(max_pre_fault_diff, 4),
        "pre_fault_max_abs_g_diff_key": max_pre_fault_key,
        "pre_fault_within_0p5_mg_dl": max_pre_fault_diff <= 0.5,
        "midday_fault_01_comparison": midday01_check,
        "hello": hello,
        "selftest": selftest,
        "files": {
            "telemetry.jsonl": sha256_file(tel_path),
            "per_seed_summary.json": sha256_file(ps_path),
        },
    }
    manifest_path = out_dir / "run_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    sha_files = [tel_path, ps_path, manifest_path]
    sha_lines = [f"{sha256_file(p)}  {p.name}" for p in sorted(sha_files, key=lambda x: x.name)]
    (out_dir / "SHA256SUMS").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    return {"manifest": manifest, "summary": summaries}


def write_v4_summary(
    *,
    bb_path: Path,
    midday_dir: Path,
    out_path: Path,
) -> dict[str, Any]:
    bb = json.loads(bb_path.read_text(encoding="utf-8"))
    mm = json.loads((midday_dir / "run_manifest.json").read_text(encoding="utf-8"))
    ps = json.loads((midday_dir / "per_seed_summary.json").read_text(encoding="utf-8"))
    payload = {
        "schema": "claimgate_v4_exploratory_summary_v1",
        "note": "Post-hoc exploratory analyses addressing reviewer comments; locked STUDY_PLAN.md and joint_30 remain unchanged.",
        "basal_plus_bolus_30_sil": {k: v for k, v in bb.items() if k != "per_seed"},
        "midday_fault_30_live_hw": {
            "data_source": mm["data_source"],
            "synthetic": mm["synthetic"],
            "firmware_sha256": mm["firmware_sha256"],
            "swarm_lib_version": mm["swarm_lib_version"],
            "swarm_lib_commit": mm["swarm_lib_commit"],
            "n_seeds": len(mm["seeds"]),
            "total_steps": mm["total_steps"],
            "elapsed_s": mm["elapsed_s"],
            "mean_t_hil_step_ms": mm["mean_t_hil_step_ms"],
            "host_crc_errors": mm["host_crc_errors"],
            "device_crc_errors_max": mm["device_crc_errors_max"],
            "pre_fault_max_abs_g_diff_vs_joint30_mg_dl": mm["pre_fault_max_abs_g_diff_vs_joint30_mg_dl"],
            "pre_fault_within_0p5_mg_dl": mm["pre_fault_within_0p5_mg_dl"],
            "arms": ps["arms"],
        },
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Run exploratory post-hoc SIL and live ESP32-S3 experiments.")
    parser.add_argument("--exp", choices=("basal-bolus", "midday30", "summarize"), required=True)
    parser.add_argument("--port", default=HARDWARE_SPEC["default_port"])
    parser.add_argument("--joint-dir", type=Path, default=Path("data/raw/joint_30"))
    parser.add_argument("--bb-out-dir", type=Path, default=Path("data/sim_smoke/basal_bolus_exploratory_30"))
    parser.add_argument("--midday-out-dir", type=Path, default=Path("data/raw/midday_fault_30"))
    parser.add_argument("--compare-midday01", type=Path, default=Path("data/raw/midday_fault_01/midday_traces.json"))
    parser.add_argument("--summary-out", type=Path, default=Path("analysis/v4_exploratory_summary.json"))
    parser.add_argument("--n-seeds", type=int, default=len(DEFAULT_SEEDS))
    args = parser.parse_args()

    seeds = DEFAULT_SEEDS[: args.n_seeds]
    if args.exp == "basal-bolus":
        res = run_basal_plus_bolus_sil(joint_dir=args.joint_dir, out_dir=args.bb_out_dir, seeds=seeds)
        print(json.dumps({k: v for k, v in res.items() if k != "per_seed"}, indent=2, sort_keys=True))
        return 0
    if args.exp == "midday30":
        res = run_midday_fault_live(
            port=args.port,
            joint_dir=args.joint_dir,
            out_dir=args.midday_out_dir,
            seeds=seeds,
            compare_midday01=args.compare_midday01,
        )
        print(json.dumps(res["summary"], indent=2, sort_keys=True))
        return 0
    res = write_v4_summary(
        bb_path=args.bb_out_dir / "basal_bolus_exploratory_30.json",
        midday_dir=args.midday_out_dir,
        out_path=args.summary_out,
    )
    print(f"Wrote {args.summary_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
