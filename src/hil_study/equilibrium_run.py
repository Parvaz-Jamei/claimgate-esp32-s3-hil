"""Equilibrium-consistent live ESP32-S3 HIL sensitivity run (joint_eq_30).

Sets each virtual patient's basal insulin concentration to exact fasting equilibrium:
    I_b = u_basal / (n * V_I)   with u_basal = 15.0 mU/min
so that zero-meal 24-h glucose drift under u_eff = 15.0 mU/min is identically zero (< 1e-6 mg/dL).

Does NOT modify STUDY_PLAN.md, src/hil_study/bergman.py, src/hil_study/protocol.py, or any
existing data/raw/* directory. Runs unchanged build_v2 firmware (CodonTraceSwarm 0.13.0 / b1cd7dd)
on COM14 with CRC-16/CCITT-FALSE LineFrame framing.
"""

from __future__ import annotations

import argparse
import csv
import dataclasses
import json
import math
import time
from pathlib import Path
from statistics import mean, median, stdev
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.bergman import (
    PDControllerRef,
    VirtualPatient,
    compute_glycemic_metrics,
    duty_from_u,
    make_shuffled_glucose_stream,
    rk4_advance,
    sample_virtual_patient,
    u_from_duty_pct,
)
from hil_study.journal import HilRunJournal
from hil_study.protocol import (
    ALPHA,
    ARMS,
    BCA_RESAMPLES,
    DEFAULT_SEEDS,
    G_TARGET_MG_DL,
    HARDWARE_SPEC,
    HYPO_CUTOFF_MG_DL,
    INFERENTIAL_SEED,
    KD_GAIN,
    KP_GAIN,
    N_STEPS,
    POWER_SPEC,
    PREREGISTERED_FAMILY_SIZE,
    PRIMARY_OUTCOME,
    PWM_MAX_DUTY,
    STEP_MINUTES,
    STUDY_ID,
    SWARM_LIB_COMMIT,
    SWARM_LIB_VERSION,
    U_BASAL_MU_MIN,
    U_MAX_MU_MIN,
    preregistration_digest,
    sha256_bytes,
    sha256_file,
)
from hil_study.runner import SerialHilTransport

PLATFORM_VERSION, _ = ensure_codontrace_importable()

from codontrace.claimgate import (
    ClaimgateArm,
    ClaimgateArtifact,
    ClaimgateBundle,
    ClaimgateComparison,
    ClaimgateOutcome,
    ClaimgateReplay,
    ClaimgateSoftware,
    audit_bundle,
)
from codontrace.genesis.statistical_protocol import (
    bootstrap_ci_paired,
    holm_correction,
    sign_flip_permutation_detail,
)
from codontrace.provenance.rocrate import write_rocrate_metadata

EXPECTED_FW_SHA256 = "854e464dfb24c0b92f5a5a48b0cc7f3183a087571e0d28ea720668cad4661c12"
ARMS_ORDER: tuple[str, ...] = ("closed_loop_pd", "fixed_basal", "shuffled_glucose")


def sample_eq_patient(seed: int) -> VirtualPatient:
    p = sample_virtual_patient(seed)
    return dataclasses.replace(p, ib=U_BASAL_MU_MIN / (p.n * p.vi))


def verify_zero_meal_drift(seeds: tuple[int, ...] = DEFAULT_SEEDS) -> dict[str, Any]:
    """Assert zero-meal 24-h glucose drift under u_eff = 15.0 mU/min is < 1e-6 mg/dL."""
    max_g_drift = 0.0
    max_x_drift = 0.0
    max_i_drift = 0.0
    for seed in seeds:
        p = dataclasses.replace(sample_eq_patient(seed), meals=())
        g, x, ins = p.gb, 0.0, p.ib
        for k in range(N_STEPS):
            g, x, ins = rk4_advance(p, g, x, ins, k * STEP_MINUTES, U_BASAL_MU_MIN)
            max_g_drift = max(max_g_drift, abs(g - p.gb))
            max_x_drift = max(max_x_drift, abs(x))
            max_i_drift = max(max_i_drift, abs(ins - p.ib))
    if max_g_drift >= 1e-6:
        raise AssertionError(f"Zero-meal drift exceeded 1e-6 mg/dL: {max_g_drift}")
    return {
        "n_seeds": len(seeds),
        "max_abs_g_drift_mg_dl": max_g_drift,
        "max_abs_x_drift": max_x_drift,
        "max_abs_i_drift_mU_L": max_i_drift,
        "passed_lt_1e6": max_g_drift < 1e-6,
    }


def _stats(vals: list[float]) -> dict[str, float]:
    return {
        "n": len(vals),
        "mean": round(mean(vals), 4),
        "sd": round(stdev(vals), 4) if len(vals) > 1 else 0.0,
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
    }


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


def _sim_eq_unquant(seed: int, arm: str, shuffled_in: list[float] | None = None) -> tuple[list[float], list[float]]:
    p = sample_eq_patient(seed)
    g, x, ins = p.gb, 0.0, p.ib
    has_prev = False
    prev_g = 0.0
    gs: list[float] = []
    us: list[float] = []
    for k in range(N_STEPS):
        g_obs = shuffled_in[k] if arm == "shuffled_glucose" and shuffled_in is not None else g
        if arm == "fixed_basal":
            u = U_BASAL_MU_MIN
        else:
            dg = ((g_obs - prev_g) / STEP_MINUTES) if has_prev else 0.0
            u_raw = U_BASAL_MU_MIN + KP_GAIN * (g_obs - G_TARGET_MG_DL) + KD_GAIN * dg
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


def _sim_eq_quant(seed: int, arm: str, shuffled_in: list[float] | None = None) -> tuple[list[float], list[float]]:
    p = sample_eq_patient(seed)
    ctrl = PDControllerRef()
    arm_code = {"fixed_basal": 0, "closed_loop_pd": 1, "shuffled_glucose": 2}[arm]
    g, x, ins = p.gb, 0.0, p.ib
    gs: list[float] = []
    us: list[float] = []
    for k in range(N_STEPS):
        g_obs = shuffled_in[k] if arm == "shuffled_glucose" and shuffled_in is not None else g
        g_x100 = math.floor(max(0.0, min(1000.0, g_obs)) * 100.0 + 0.5)
        _, duty = ctrl.step(g_x100, arm_code)
        u_eff = u_from_duty_pct((duty / PWM_MAX_DUTY) * 100.0)
        g, x, ins = rk4_advance(p, g, x, ins, k * STEP_MINUTES, u_eff)
        gs.append(g)
        us.append(u_eff)
    return gs, us


def _pair_disc(
    ref: dict[int, tuple[list[float], list[float]]],
    tst: dict[int, tuple[list[float], list[float]]],
    seeds: list[int],
) -> dict[str, Any]:
    dtirs, rmses, maxgs, maeus = [], [], [], []
    for s in seeds:
        gr, ur = ref[s]
        gt, ut = tst[s]
        dtirs.append(
            100.0 * sum(70.0 <= v <= 180.0 for v in gt) / len(gt)
            - 100.0 * sum(70.0 <= v <= 180.0 for v in gr) / len(gr)
        )
        dg = [a - b for a, b in zip(gt, gr, strict=True)]
        rmses.append(math.sqrt(sum(d * d for d in dg) / len(dg)))
        maxgs.append(max(abs(d) for d in dg))
        maeus.append(sum(abs(a - b) for a, b in zip(ut, ur, strict=True)) / len(ur))
    return {
        "delta_tir_pp": _stats(dtirs),
        "rmse_g_mg_dl": _stats(rmses),
        "max_abs_g_mg_dl": _stats(maxgs),
        "mae_u_eff_mu_min": _stats(maeus),
    }


def _paired_contrast(left: list[float], right: list[float]) -> dict[str, Any]:
    deltas = [a - b for a, b in zip(left, right, strict=True)]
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
    mitm_det = sign_flip_permutation_detail(deltas, seed=INFERENTIAL_SEED, method="meet_in_the_middle")
    return {
        "mean_delta_pp": round(dm, 4),
        "sd_delta_pp": round(dsd, 4),
        "dz": dz,
        "ci95_low_pp": ci_lo,
        "ci95_high_pp": ci_hi,
        "auto_p_raw": auto_det.p,
        "auto_method": auto_det.method,
        "exact_mitm_p_raw": mitm_det.p,
    }


def _eq_config_digest(seeds: tuple[int, ...]) -> str:
    payload = {
        "study_id": f"{STUDY_ID}-equilibrium-ib",
        "equilibrium_ib": True,
        "ib_formula": "u_basal / (n * V_I)",
        "mode": "serial",
        "seeds": list(seeds),
        "n_steps": N_STEPS,
        "step_minutes": STEP_MINUTES,
        "u_basal_mu_min": U_BASAL_MU_MIN,
        "kp": KP_GAIN,
        "kd": KD_GAIN,
        "hypo_cutoff_mg_dl": HYPO_CUTOFF_MG_DL,
        "u_max_mu_min": U_MAX_MU_MIN,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256_bytes(raw)


def _load_joint30_consensus(joint_dir: Path, seeds: list[int]) -> dict[str, dict[str, float]]:
    grouped: dict[tuple[str, int], list[dict[str, Any]]] = {}
    with (joint_dir / "telemetry.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            r = json.loads(line)
            grouped.setdefault((str(r["arm"]), int(r["seed"])), []).append(r)
    for rows in grouped.values():
        rows.sort(key=lambda x: int(x["step"]))
    out: dict[str, dict[str, float]] = {}
    for arm in ARMS_ORDER:
        cm_rows = [
            _consensus(
                [float(x["g_next_mg_dl"]) for x in grouped[(arm, s)]],
                [float(x["u_eff"]) for x in grouped[(arm, s)]],
                [float(x["u_cmd"]) for x in grouped[(arm, s)]],
            )
            for s in seeds
        ]
        out[arm] = {k: mean([r[k] for r in cm_rows]) for k in cm_rows[0]}
    return out


def run_equilibrium_campaign(
    *,
    port: str,
    out_dir: Path,
    joint30_dir: Path,
    summary_out: Path,
    seeds: tuple[int, ...] = DEFAULT_SEEDS,
) -> dict[str, Any]:
    drift = verify_zero_meal_drift(seeds)
    print(f"Zero-meal 24-h drift check PASS: max |dG| = {drift['max_abs_g_drift_mg_dl']:.3e} mg/dL", flush=True)

    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"{STUDY_ID}-eq-serial"
    cfg_digest = _eq_config_digest(seeds)
    prereg_digest = preregistration_digest()

    journal_path = out_dir / "events.journal"
    if journal_path.exists():
        journal_path.unlink()
    journal = HilRunJournal(journal_path, run_id=run_id, mode="serial", config_digest=cfg_digest)

    transport = SerialHilTransport(port=port, baud=int(HARDWARE_SPEC["baud"]), crc16=True)
    t_start = time.monotonic()
    try:
        hello = transport.hello()
        if not hello.get("ok"):
            raise RuntimeError(f"HELLO failed: {hello}")
        if hello.get("firmware_sha256") != EXPECTED_FW_SHA256:
            raise RuntimeError(f"Unexpected firmware_sha256: {hello.get('firmware_sha256')}")
        if hello.get("swarm_lib_version") != SWARM_LIB_VERSION or hello.get("swarm_lib_commit") != SWARM_LIB_COMMIT:
            raise RuntimeError(f"Unexpected CodonTraceSwarm version/commit: {hello}")
        selftest = transport.selftest()
        if not selftest.get("pass"):
            raise RuntimeError(f"SELFTEST failed: {selftest}")

        now_ms = 1_800_000_000_000
        journal.record("hello", {"firmware_sha256": hello["firmware_sha256"], "equilibrium_ib": True}, now_ms=now_ms)
        now_ms += 10
        journal.record("selftest", {"pass": True}, now_ms=now_ms)
        now_ms += 10

        tel_path = out_dir / "telemetry.jsonl"
        summary_rows: list[dict[str, Any]] = []
        trajectories: dict[str, dict[str, list[float]]] = {a["name"]: {} for a in ARMS}
        hil_grouped: dict[tuple[str, int], list[dict[str, Any]]] = {}
        total_fault_steps = 0
        device_crc_errors_max = 0
        all_lats: list[float] = []

        with tel_path.open("w", encoding="utf-8", newline="\n") as fh:
            for seed in seeds:
                patient = sample_eq_patient(seed)
                closed_loop_g: list[float] = []
                for arm in ARMS:
                    arm_name = str(arm["name"])
                    arm_code = int(arm["fw_arm"])
                    reset_resp = transport.reset()
                    if not reset_resp.get("ok"):
                        raise RuntimeError(f"RESET failed seed={seed} arm={arm_name}: {reset_resp}")
                    shuffled = make_shuffled_glucose_stream(closed_loop_g, seed) if arm_name == "shuffled_glucose" else None

                    g, x, ins = patient.gb, 0.0, patient.ib
                    gs: list[float] = []
                    u_cmds: list[float] = []
                    u_effs: list[float] = []
                    duty_errs: list[float] = []
                    lats: list[float] = []
                    arm_faults = 0
                    arm_recs: list[dict[str, Any]] = []

                    for k in range(N_STEPS):
                        g_obs = shuffled[k] if shuffled is not None else g
                        g_x100 = math.floor(max(0.0, min(1000.0, g_obs)) * 100.0 + 0.5)
                        resp = transport.step(seed, k, g_x100, arm_code, 0)
                        if not resp.get("ok"):
                            raise RuntimeError(f"STEP failed seed={seed} arm={arm_name} k={k}: {resp}")

                        u_cmd = float(resp["u_cmd"])
                        duty_cmd = int(resp["duty_cmd"])
                        duty_cap = float(resp["duty_cap"])
                        u_eff = float(resp["u_eff"])
                        lat_us = float(resp["latency_us"])
                        ff = int(resp["fault_flag"])
                        crc_e = int(resp.get("crc_errors", 0))
                        device_crc_errors_max = max(device_crc_errors_max, crc_e)

                        g, x, ins = rk4_advance(patient, g, x, ins, k * STEP_MINUTES, u_eff)
                        gs.append(round(g, 4))
                        u_cmds.append(u_cmd)
                        u_effs.append(u_eff)
                        duty_errs.append(duty_cap - (duty_cmd / PWM_MAX_DUTY) * 100.0)
                        lats.append(lat_us)
                        all_lats.append(lat_us)
                        if ff != 0:
                            arm_faults += 1

                        rec = {
                            "data_source": "LIVE_ESP32S3_HARDWARE",
                            "equilibrium_ib": True,
                            "seed": seed,
                            "arm": arm_name,
                            "arm_code": arm_code,
                            "step": k,
                            "g_obs_mg_dl": round(g_obs, 4),
                            "g_next_mg_dl": round(g, 4),
                            "u_cmd": u_cmd,
                            "duty_cmd": duty_cmd,
                            "duty_cap": duty_cap,
                            "edges": int(resp["edges"]),
                            "window_us": int(resp.get("window_us", 0)),
                            "period_us": float(resp["period_us"]),
                            "u_eff": u_eff,
                            "latency_us": lat_us,
                            "fault_flag": ff,
                            "guard_fault": str(resp.get("guard_fault", "none")),
                            "guard_latched": bool(resp.get("guard_latched", False)),
                            "crc_errors": crc_e,
                        }
                        arm_recs.append(rec)
                        fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")

                    if arm_name == "closed_loop_pd":
                        closed_loop_g = list(gs)

                    metrics = compute_glycemic_metrics(gs, u_cmds, u_effs, duty_errs, lats)
                    summary_rows.append(
                        {
                            "data_source": "LIVE_ESP32S3_HARDWARE",
                            "seed": seed,
                            "arm": arm_name,
                            "role": arm["role"],
                            "fault_steps": arm_faults,
                            **metrics,
                        }
                    )
                    trajectories[arm_name][str(seed)] = gs
                    hil_grouped[(arm_name, seed)] = arm_recs
                    total_fault_steps += arm_faults
                    journal.record(
                        "step_batch",
                        {"seed": seed, "arm": arm_name, "count": N_STEPS, "faults": arm_faults, "tir_70_180_pct": metrics["tir_70_180_pct"]},
                        now_ms=now_ms,
                    )
                    now_ms += 10
                    print(
                        f"  [eq seed {seed} | {arm_name}] TIR={metrics['tir_70_180_pct']:.2f}% "
                        f"TBR={metrics['tbr_lt_70_pct']:.2f}% faults={arm_faults} crc={device_crc_errors_max}",
                        flush=True,
                    )

        elapsed_s = time.monotonic() - t_start
        host_crc_errors = int(transport.host_crc_errors)
    finally:
        transport.close()

    csv_path = out_dir / "seed_summary.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as cf:
        writer = csv.DictWriter(cf, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        writer.writerows(summary_rows)

    traj_path = out_dir / "trajectories.json"
    traj_path.write_text(
        json.dumps(
            {
                "data_source": "LIVE_ESP32S3_HARDWARE",
                "equilibrium_ib": True,
                "study_id": STUDY_ID,
                "step_minutes": STEP_MINUTES,
                "n_steps": N_STEPS,
                "seeds": list(seeds),
                "trajectories": trajectories,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    jsnap = journal.snapshot()
    manifest_path = out_dir / "run_manifest.json"
    manifest = {
        "schema": "claimgate_hil_manifest_v1",
        "study_id": STUDY_ID,
        "run_id": run_id,
        "mode": "serial",
        "data_source": "LIVE_ESP32S3_HARDWARE",
        "synthetic": False,
        "equilibrium_ib": True,
        "ib_formula": "u_basal / (n * V_I)",
        "zero_meal_drift_check": drift,
        "crc16_framing": True,
        "host_crc_errors": host_crc_errors,
        "device_crc_errors_max": device_crc_errors_max,
        "swarm_lib_version": hello.get("swarm_lib_version"),
        "swarm_lib_commit": hello.get("swarm_lib_commit"),
        "firmware_sha256": hello.get("firmware_sha256"),
        "seeds": list(seeds),
        "n_steps": N_STEPS,
        "total_steps": len(all_lats),
        "total_fault_steps": total_fault_steps,
        "elapsed_s": round(elapsed_s, 3),
        "mean_t_hil_step_ms": round((elapsed_s * 1000.0) / max(1, len(all_lats)), 3),
        "config_digest": cfg_digest,
        "preregistration_digest": prereg_digest,
        "hardware_spec": HARDWARE_SPEC,
        "hello": hello,
        "selftest": selftest,
        "journal_chain_tip": jsnap["chain_tip"],
        "journal_state": jsnap["state"],
        "files": {
            "seed_summary.csv": sha256_file(csv_path),
            "telemetry.jsonl": sha256_file(tel_path),
            "trajectories.json": sha256_file(traj_path),
            "events.journal": sha256_file(journal_path),
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # --- Post-processing: consensus metrics, SIL baselines, contrasts, V&V 40, joint_eq_30 - joint_30 ---
    seed_list = list(seeds)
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

    hw_consensus: dict[str, Any] = {}
    hw_per_seed: dict[str, list[dict[str, float]]] = {}
    for arm in ARMS_ORDER:
        rows = [
            _consensus(
                [float(r["g_next_mg_dl"]) for r in hil_grouped[(arm, s)]],
                [float(r["u_eff"]) for r in hil_grouped[(arm, s)]],
                [float(r["u_cmd"]) for r in hil_grouped[(arm, s)]],
            )
            for s in seed_list
        ]
        hw_per_seed[arm] = rows
        hw_consensus[arm] = {k: _stats([r[k] for r in rows]) for k in metric_keys}

    # SIL iso_dose_eq_30 and basal_plus_bolus_eq_30 (500-rule, ICR=11.5741 g/U, zero peeking).
    tdd_est = 2.0 * (U_BASAL_MU_MIN * 1440.0 / 1000.0)
    icr = 500.0 / tdd_est
    max_bolus_rate = U_MAX_MU_MIN - U_BASAL_MU_MIN
    iso_rows, bb_rows = [], []
    unquant: dict[str, dict[int, tuple[list[float], list[float]]]] = {a: {} for a in ARMS_ORDER}
    quant: dict[str, dict[int, tuple[list[float], list[float]]]] = {a: {} for a in ARMS_ORDER}
    hil_map: dict[str, dict[int, tuple[list[float], list[float]]]] = {a: {} for a in ARMS_ORDER}

    for s in seed_list:
        p = sample_eq_patient(s)
        # Iso-dose eq SIL.
        u_iso = mean([float(r["u_eff"]) for r in hil_grouped[("closed_loop_pd", s)]])
        u_iso_q = u_from_duty_pct((duty_from_u(u_iso) / PWM_MAX_DUTY) * 100.0)
        gi, xi, ii = p.gb, 0.0, p.ib
        gis: list[float] = []
        for k in range(N_STEPS):
            gi, xi, ii = rk4_advance(p, gi, xi, ii, k * STEP_MINUTES, u_iso_q)
            gis.append(gi)
        iso_rows.append(_consensus(gis, [u_iso_q] * N_STEPS, [u_iso] * N_STEPS))

        # Basal+bolus eq SIL (500-rule).
        sched: dict[int, float] = {}
        for meal in p.meals:
            km = math.ceil(meal.start_min / STEP_MINUTES)
            sched[km] = sched.get(km, 0.0) + (meal.carbs_g / icr) * 1000.0
        gb, xb, ib_s = p.gb, 0.0, p.ib
        rem = 0.0
        gbs, ucb, ueb = [], [], []
        for k in range(N_STEPS):
            if k in sched:
                rem += sched[k]
            ub = min(max_bolus_rate, rem / STEP_MINUTES)
            uc = U_BASAL_MU_MIN + ub
            rem = max(0.0, rem - ub * STEP_MINUTES)
            ue = u_from_duty_pct((duty_from_u(uc) / PWM_MAX_DUTY) * 100.0)
            gb, xb, ib_s = rk4_advance(p, gb, xb, ib_s, k * STEP_MINUTES, ue)
            gbs.append(gb)
            ucb.append(uc)
            ueb.append(ue)
        bb_rows.append(_consensus(gbs, ueb, ucb))

        # Implementation verification references.
        unquant["fixed_basal"][s] = _sim_eq_unquant(s, "fixed_basal")
        clu_g, clu_u = _sim_eq_unquant(s, "closed_loop_pd")
        unquant["closed_loop_pd"][s] = (clu_g, clu_u)
        unquant["shuffled_glucose"][s] = _sim_eq_unquant(s, "shuffled_glucose", make_shuffled_glucose_stream(clu_g, s))

        quant["fixed_basal"][s] = _sim_eq_quant(s, "fixed_basal")
        clq_g, clq_u = _sim_eq_quant(s, "closed_loop_pd")
        quant["closed_loop_pd"][s] = (clq_g, clq_u)
        quant["shuffled_glucose"][s] = _sim_eq_quant(s, "shuffled_glucose", make_shuffled_glucose_stream([round(v, 4) for v in clq_g], s))

        for arm in ARMS_ORDER:
            hil_map[arm][s] = (
                [float(r["g_next_mg_dl"]) for r in hil_grouped[(arm, s)]],
                [float(r["u_eff"]) for r in hil_grouped[(arm, s)]],
            )

    cl_tir = [r["tir_70_180_pct"] for r in hw_per_seed["closed_loop_pd"]]
    fb_tir = [r["tir_70_180_pct"] for r in hw_per_seed["fixed_basal"]]
    sh_tir = [r["tir_70_180_pct"] for r in hw_per_seed["shuffled_glucose"]]
    bb_tir = [r["tir_70_180_pct"] for r in bb_rows]

    c_fb = _paired_contrast(cl_tir, fb_tir)
    c_sh = _paired_contrast(cl_tir, sh_tir)
    c_bb = _paired_contrast(cl_tir, bb_tir)
    raw_ps = [c_fb["auto_p_raw"], c_sh["auto_p_raw"]]
    holm_ps = list(holm_correction(raw_ps))
    c_fb["p_holm_auto"] = holm_ps[0]
    c_sh["p_holm_auto"] = holm_ps[1]

    # Build ClaimGate v2 bundle + audit + RO-Crate.
    sh_mean_tir = mean(sh_tir)
    sh_mean_tbr = mean([r["tbr_lt_70_pct"] for r in hw_per_seed["shuffled_glucose"]])
    cl_mean_tbr = mean([r["tbr_lt_70_pct"] for r in hw_per_seed["closed_loop_pd"]])
    neg_effect = sh_mean_tir >= 70.0 and sh_mean_tbr < 4.0
    neg_passed = not neg_effect
    dec_passed = (
        holm_ps[0] < ALPHA
        and holm_ps[1] < ALPHA
        and c_fb["ci95_low_pp"] > 0.0
        and c_sh["ci95_low_pp"] > 0.0
        and c_fb["dz"] > 0.0
        and c_sh["dz"] > 0.0
        and cl_mean_tbr < 4.0
    )
    artifacts = tuple(ClaimgateArtifact(path=k, sha256=v) for k, v in sorted(manifest["files"].items())) + (
        ClaimgateArtifact(path="run_manifest.json", sha256=sha256_file(manifest_path)),
    )
    bundle = ClaimgateBundle(
        schema="claimgate_bundle_v2",
        software=ClaimgateSoftware(
            name="codontrace-genesis+claimgate-esp32-s3-hil",
            version=PLATFORM_VERSION,
            commit=str(hello["firmware_sha256"]),
        ),
        seeds=seeds,
        config_digest=cfg_digest,
        arms=(
            ClaimgateArm(name="closed_loop_pd", role="treatment", n=len(cl_tir)),
            ClaimgateArm(name="fixed_basal", role="mechanism_ablation", n=len(fb_tir)),
            ClaimgateArm(name="shuffled_glucose", role="negative_control", n=len(sh_tir)),
        ),
        outcomes=(
            ClaimgateOutcome(
                metric=PRIMARY_OUTCOME,
                values_by_arm={
                    "closed_loop_pd": tuple(cl_tir),
                    "fixed_basal": tuple(fb_tir),
                    "shuffled_glucose": tuple(sh_tir),
                },
            ),
        ),
        comparisons=(
            ClaimgateComparison(
                a="closed_loop_pd", b="fixed_basal", effect_size=c_fb["dz"],
                ci_low=c_fb["ci95_low_pp"], ci_high=c_fb["ci95_high_pp"],
                p=holm_ps[0], test="paired_sign_flip_bca", correction="holm",
            ),
            ClaimgateComparison(
                a="closed_loop_pd", b="shuffled_glucose", effect_size=c_sh["dz"],
                ci_low=c_sh["ci95_low_pp"], ci_high=c_sh["ci95_high_pp"],
                p=holm_ps[1], test="paired_sign_flip_bca", correction="holm",
            ),
        ),
        replay=ClaimgateReplay(
            verified=(total_fault_steps == 0 and host_crc_errors == 0 and device_crc_errors_max == 0),
            digests=(str(jsnap["chain_tip"]), manifest["files"]["telemetry.jsonl"]),
        ),
        artifacts=artifacts,
        limitations=(
            "Post-hoc equilibrium-consistent sensitivity run (I_b = u_basal / (n * V_I)); STUDY_PLAN.md and joint_30 remain frozen.",
            "Bench-level bare-wire PWM HIL benchmark (GPIO21->GPIO1, no DAC/RC/Wi-Fi); non-clinical.",
            "No Zenodo DOI minted yet; ClaimGate caps unarchived bundles below Grade 5.",
        ),
        preregistration_digest=prereg_digest,
        extra={
            "study_id": f"{STUDY_ID}-eq",
            "data_source": "LIVE_ESP32S3_HARDWARE",
            "equilibrium_ib": True,
            "primary_outcome": PRIMARY_OUTCOME,
            "raw_p_values": raw_ps,
            "preregistered_family_size": PREREGISTERED_FAMILY_SIZE,
            "decision_rule_passed": dec_passed,
            "falsification_rules_passed": neg_passed and total_fault_steps == 0,
            "assay_invalid": total_fault_steps > 0,
            "assay_failed": False,
            "power_analysis": {
                "test": POWER_SPEC["test"],
                "alternative": POWER_SPEC["alternative"],
                "effect_size": POWER_SPEC["effect_size"],
                "alpha": POWER_SPEC["alpha"],
                "target_power": POWER_SPEC["target_power"],
            },
            "negative_controls": {
                "shuffled_glucose": {
                    "criterion": "safe_closed_loop_control_not_reproduced",
                    "mean_tir_pct": round(sh_mean_tir, 4),
                    "mean_tbr_pct": round(sh_mean_tbr, 4),
                    "effect_detected": neg_effect,
                    "passed": neg_passed,
                    "status": "null" if neg_passed else "fail",
                }
            },
        },
    )
    report = audit_bundle(bundle)
    bundle_path = out_dir / "claimgate_bundle.json"
    bundle_path.write_text(json.dumps(bundle.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    audit_path = out_dir / "claimgate_audit.json"
    audit_path.write_text(json.dumps({"data_source": "LIVE_ESP32S3_HARDWARE", "report": report.to_dict()}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    rocrate_path = write_rocrate_metadata(
        out_dir, bundle, name=f"ClaimGate ESP32-S3 HIL ({run_id})",
        description="Equilibrium-consistent live ESP32-S3 HIL sensitivity dataset (I_b = u_basal/(n*V_I)).",
        run_id=run_id, report=report, extra_artifact_paths=(bundle_path, audit_path),
    )

    sha_files = [csv_path, tel_path, traj_path, journal_path, manifest_path, bundle_path, audit_path, rocrate_path]
    (out_dir / "SHA256SUMS").write_text(
        "\n".join(f"{sha256_file(p)}  {p.name}" for p in sorted(sha_files, key=lambda x: x.name)) + "\n",
        encoding="utf-8",
    )

    # Deltas: joint_eq_30 - joint_30.
    j30 = _load_joint30_consensus(joint30_dir, seed_list)
    deltas_vs_j30: dict[str, dict[str, float]] = {}
    for arm in ARMS_ORDER:
        deltas_vs_j30[arm] = {
            k: round(hw_consensus[arm][k]["mean"] - j30[arm][k], 4)
            for k in ("tir_70_180_pct", "titr_70_140_pct", "tbr_lt_70_pct", "tbr_lt_54_pct", "tar_gt_180_pct", "tar_gt_250_pct", "mean_g_mg_dl", "cv_pct", "tdi_eff_U_24h", "peak_g_mg_dl", "nadir_g_mg_dl")
        }

    all_lats.sort()
    p99 = all_lats[min(len(all_lats) - 1, max(0, math.ceil(0.99 * len(all_lats)) - 1))]
    impl_verif = {
        arm: {
            "sil_quant_vs_sil_unquant": _pair_disc(unquant[arm], quant[arm], seed_list),
            "joint_eq30_hil_vs_sil_quant": _pair_disc(quant[arm], hil_map[arm], seed_list),
            "joint_eq30_hil_vs_sil_unquant": _pair_disc(unquant[arm], hil_map[arm], seed_list),
        }
        for arm in ARMS_ORDER
    }

    summary = {
        "schema": "claimgate_joint_eq_30_summary_v1",
        "data_source": "LIVE_ESP32S3_HARDWARE",
        "synthetic": False,
        "equilibrium_ib": True,
        "ib_formula": "u_basal / (n * V_I)",
        "zero_meal_drift_check": drift,
        "firmware_sha256": hello["firmware_sha256"],
        "swarm_lib_version": hello["swarm_lib_version"],
        "swarm_lib_commit": hello["swarm_lib_commit"],
        "total_steps": len(all_lats),
        "total_fault_steps": total_fault_steps,
        "host_crc_errors": host_crc_errors,
        "device_crc_errors_max": device_crc_errors_max,
        "elapsed_s": round(elapsed_s, 3),
        "mean_t_hil_step_ms": round((elapsed_s * 1000.0) / max(1, len(all_lats)), 3),
        "timing_us": {
            "median": round(median(all_lats), 2),
            "mean": round(mean(all_lats), 2),
            "p99": round(p99, 2),
            "max": round(all_lats[-1], 2),
        },
        "claimgate": {
            "achieved_level": report.achieved_level,
            "public_name": report.public_name,
            "missing_for_next": list(report.missing_for_next),
            "verdict_digest": report.digest,
            "bundle_sha256": sha256_file(bundle_path),
            "journal_chain_tip": jsnap["chain_tip"],
        },
        "arms_live_hw": hw_consensus,
        "iso_dose_eq_30_sil": {"label": "EXPLORATORY_SIL_ONLY", "metrics": {k: _stats([r[k] for r in iso_rows]) for k in metric_keys}},
        "basal_plus_bolus_eq_30_sil": {"label": "EXPLORATORY_SIL_ONLY", "icr_g_per_U": round(icr, 4), "metrics": {k: _stats([r[k] for r in bb_rows]) for k in metric_keys}},
        "paired_contrasts": {
            "closed_loop_pd_vs_fixed_basal": {**c_fb, "dz": round(c_fb["dz"], 4), "ci95_low_pp": round(c_fb["ci95_low_pp"], 4), "ci95_high_pp": round(c_fb["ci95_high_pp"], 4)},
            "closed_loop_pd_vs_shuffled_glucose": {**c_sh, "dz": round(c_sh["dz"], 4), "ci95_low_pp": round(c_sh["ci95_low_pp"], 4), "ci95_high_pp": round(c_sh["ci95_high_pp"], 4)},
            "closed_loop_pd_vs_basal_plus_bolus_eq_sil": {**c_bb, "dz": round(c_bb["dz"], 4), "ci95_low_pp": round(c_bb["ci95_low_pp"], 4), "ci95_high_pp": round(c_bb["ci95_high_pp"], 4)},
        },
        "implementation_verification": impl_verif,
        "deltas_joint_eq_30_minus_joint_30": deltas_vs_j30,
    }
    summary_out.parent.mkdir(parents=True, exist_ok=True)
    summary_out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run equilibrium-consistent joint_eq_30 live HIL campaign.")
    parser.add_argument("--port", default=HARDWARE_SPEC["default_port"])
    parser.add_argument("--out-dir", type=Path, default=Path("data/raw/joint_eq_30"))
    parser.add_argument("--joint30-dir", type=Path, default=Path("data/raw/joint_30"))
    parser.add_argument("--summary-out", type=Path, default=Path("analysis/joint_eq_30_summary.json"))
    parser.add_argument("--drift-only", action="store_true")
    parser.add_argument("--n-seeds", type=int, default=len(DEFAULT_SEEDS))
    args = parser.parse_args()

    seeds = DEFAULT_SEEDS[: args.n_seeds]
    if args.drift_only:
        print(json.dumps(verify_zero_meal_drift(seeds), indent=2))
        return 0
    summary = run_equilibrium_campaign(
        port=args.port,
        out_dir=args.out_dir,
        joint30_dir=args.joint30_dir,
        summary_out=args.summary_out,
        seeds=seeds,
    )
    print(json.dumps({"achieved_level": summary["claimgate"]["achieved_level"], "elapsed_s": summary["elapsed_s"], "summary_out": str(args.summary_out)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
