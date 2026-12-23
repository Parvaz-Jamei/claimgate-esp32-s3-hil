"""Reproducible comparison summary of live_01 (unframed) vs joint_30 (CodonTraceSwarm 0.13.0 CRC-16)."""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean, median, stdev
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.protocol import sha256_file

ensure_codontrace_importable()

from codontrace.claimgate import parse_claimgate_bundle
from codontrace.provenance.rocrate import rocrate_digest

MINUTES_PER_24H = 1440.0


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        raise ValueError("empty series")
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(q * len(sorted_vals)) - 1))
    return sorted_vals[idx]


def _summary_stats(vals: list[float]) -> dict[str, float]:
    if not vals:
        raise ValueError("empty series")
    return {
        "n": len(vals),
        "mean": round(mean(vals), 4),
        "sd": round(stdev(vals), 4) if len(vals) > 1 else 0.0,
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
    }


def _summarize_run(run_dir: Path) -> dict[str, Any]:
    manifest_path = run_dir / "run_manifest.json"
    bundle_path = run_dir / "claimgate_bundle.json"
    audit_path = run_dir / "claimgate_audit.json"
    rocrate_path = run_dir / "ro-crate-metadata.json"
    csv_path = run_dir / "seed_summary.csv"
    tel_path = run_dir / "telemetry.jsonl"
    lock_path = run_dir / "events.journal.lock"
    fault_path = run_dir / "fault_suite_report.json"
    heldout_path = run_dir / "heldout_faults_report.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    bundle_raw = json.loads(bundle_path.read_text(encoding="utf-8"))
    parsed_bundle = parse_claimgate_bundle(bundle_raw)
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    rocrate_raw = json.loads(rocrate_path.read_text(encoding="utf-8"))
    fault_rep = json.loads(fault_path.read_text(encoding="utf-8")) if fault_path.is_file() else None
    heldout_rep = json.loads(heldout_path.read_text(encoding="utf-8")) if heldout_path.is_file() else None

    # Distinct cryptographic identifiers (never conflate verdict_digest with bundle/crate digests).
    digests = {
        "verdict_digest": audit["report"]["digest"],
        "verdict_digest_scope": "ClaimAuditReport {schema_version, achieved_level, public_name, missing_for_next, warnings}",
        "bundle_digest": parsed_bundle.digest(),
        "bundle_sha256": sha256_file(bundle_path),
        "config_digest": manifest["config_digest"],
        "preregistration_digest": manifest["preregistration_digest"],
        "rocrate_digest": rocrate_digest(rocrate_raw),
        "rocrate_sha256": sha256_file(rocrate_path),
        "journal_chain_tip": manifest["journal_chain_tip"],
        "firmware_sha256": manifest["hello"]["firmware_sha256"],
    }

    # Per-arm metrics from seed_summary.csv.
    by_arm: dict[str, list[dict[str, str]]] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            by_arm.setdefault(row["arm"], []).append(row)

    arm_summaries: dict[str, Any] = {}
    for arm_name, rows in sorted(by_arm.items()):
        tirs = [float(r["tir_70_180_pct"]) for r in rows]
        tbrs = [float(r["tbr_lt_70_pct"]) for r in rows]
        tars = [float(r["tar_gt_180_pct"]) for r in rows]
        u_cmd_rates = [float(r["mean_u_cmd_mu_min"]) for r in rows]
        u_eff_rates = [float(r["mean_u_eff_mu_min"]) for r in rows]
        u_cmd_24h = [v * MINUTES_PER_24H / 1000.0 for v in u_cmd_rates]
        u_eff_24h = [v * MINUTES_PER_24H / 1000.0 for v in u_eff_rates]
        duty_mae = [float(r["mean_abs_duty_err_pct"]) for r in rows]
        duty_max = [float(r["max_abs_duty_err_pct"]) for r in rows]
        lat_means = [float(r["mean_latency_us"]) for r in rows]
        arm_summaries[arm_name] = {
            "tir_70_180_pct": _summary_stats(tirs),
            "tbr_lt_70_pct": _summary_stats(tbrs),
            "tar_gt_180_pct": _summary_stats(tars),
            "mean_u_cmd_mu_min": _summary_stats(u_cmd_rates),
            "mean_u_eff_mu_min": _summary_stats(u_eff_rates),
            "total_insulin_cmd_U_24h": _summary_stats(u_cmd_24h),
            "total_insulin_eff_U_24h": _summary_stats(u_eff_24h),
            "mean_abs_duty_err_pct": _summary_stats(duty_mae),
            "max_abs_duty_err_pct": _summary_stats(duty_max),
            "per_seed_arm_mean_latency_us": _summary_stats(lat_means),
        }

    # Single-step and per-seed latency + PWM edge/period diagnostics from telemetry.jsonl.
    all_lats: list[float] = []
    per_seed_lats: dict[int, list[float]] = {}
    per_seed_arm_lats: dict[tuple[int, str], list[float]] = {}
    interior_edges: Counter[int] = Counter()
    interior_periods: list[float] = []
    guard_faults: Counter[str] = Counter()
    max_device_crc_errors = 0
    total_fault_steps = 0
    step_count = 0

    with tel_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            step_count += 1
            lat = float(rec["latency_us"])
            seed = int(rec["seed"])
            arm = str(rec["arm"])
            all_lats.append(lat)
            per_seed_lats.setdefault(seed, []).append(lat)
            per_seed_arm_lats.setdefault((seed, arm), []).append(lat)
            if int(rec["fault_flag"]) != 0:
                total_fault_steps += 1
            duty_cmd = int(rec["duty_cmd"])
            if 5 <= duty_cmd <= 1018:
                interior_edges[int(rec["edges"])] += 1
                p_us = float(rec["period_us"])
                if p_us > 0.0:
                    interior_periods.append(p_us)
            if "guard_fault" in rec:
                guard_faults[str(rec["guard_fault"])] += 1
            if "crc_errors" in rec:
                max_device_crc_errors = max(max_device_crc_errors, int(rec["crc_errors"]))

    all_lats.sort()
    seed_means = {s: mean(vs) for s, vs in per_seed_lats.items()}
    max_seed = max(seed_means, key=lambda s: seed_means[s])
    seed_arm_means = {k: mean(vs) for k, vs in per_seed_arm_lats.items()}
    max_sa = max(seed_arm_means, key=lambda k: seed_arm_means[k])

    wall_clock: dict[str, Any] = {"available": False}
    if lock_path.is_file():
        elapsed_s = manifest_path.stat().st_mtime - lock_path.stat().st_mtime
        if elapsed_s > 0 and step_count > 0:
            wall_clock = {
                "available": True,
                "source": "file_mtime_delta(events.journal.lock -> run_manifest.json)",
                "total_elapsed_s": round(elapsed_s, 3),
                "mean_t_hil_step_ms": round((elapsed_s * 1000.0) / step_count, 3),
            }

    raw_ps = list(bundle_raw.get("extra", {}).get("raw_p_values", []))
    comparisons = []
    for idx, comp in enumerate(bundle_raw.get("comparisons", [])):
        key = f"{comp['a']}_minus_{comp['b']}"
        comparisons.append(
            {
                "a": comp["a"],
                "b": comp["b"],
                "test": comp["test"],
                "correction": comp["correction"],
                "mean_delta_pp": bundle_raw.get("extra", {}).get("mean_deltas_pp", {}).get(key),
                "effect_size_dz": round(float(comp["effect_size"]), 4),
                "ci95_low_pp": round(float(comp["ci_low"]), 4),
                "ci95_high_pp": round(float(comp["ci_high"]), 4),
                "p_raw": raw_ps[idx] if idx < len(raw_ps) else None,
                "p_holm": comp["p"],
            }
        )

    return {
        "run_dir": str(run_dir.name),
        "data_source": manifest["data_source"],
        "synthetic": bool(manifest["synthetic"]),
        "crc16_framing": bool(manifest.get("crc16_framing", False)),
        "host_crc_errors": int(manifest.get("host_crc_errors", 0)),
        "device_crc_errors_max": max_device_crc_errors,
        "swarm_lib_version": manifest.get("swarm_lib_version"),
        "swarm_lib_commit": manifest.get("swarm_lib_commit"),
        "n_seeds": len(manifest["seeds"]),
        "n_steps_per_arm": int(manifest["n_steps"]),
        "total_steps": step_count,
        "total_fault_steps": total_fault_steps,
        "telemetry_jsonl_bytes": tel_path.stat().st_size,
        "claim_grade": audit["report"]["achieved_level"],
        "claim_public_name": audit["report"]["public_name"],
        "missing_for_next": audit["report"]["missing_for_next"],
        "risk_bar_met": audit["biomedical_study"]["risk_bar"]["met"],
        "ceiling_measured": audit["biomedical_study"]["ceiling_measured"],
        "fault_suite": (
            {"passed": fault_rep["passed_cases"], "total": fault_rep["total_cases"]}
            if fault_rep is not None
            else None
        ),
        "heldout_faults": (
            {"passed": heldout_rep["passed_cases"], "total": heldout_rep["total_cases"]}
            if heldout_rep is not None
            else None
        ),
        "digests": digests,
        "timing": {
            "t_mcu_min_us": round(all_lats[0], 2),
            "t_mcu_median_us": round(median(all_lats), 2),
            "t_mcu_mean_us": round(mean(all_lats), 2),
            "t_mcu_p95_us": round(_percentile(all_lats, 0.95), 2),
            "t_mcu_p99_us": round(_percentile(all_lats, 0.99), 2),
            "t_mcu_max_us": round(all_lats[-1], 2),
            "max_per_seed_mean_t_mcu_us": round(seed_means[max_seed], 2),
            "max_per_seed_mean_seed": max_seed,
            "max_per_seed_arm_mean_t_mcu_us": round(seed_arm_means[max_sa], 2),
            "max_per_seed_arm_key": f"seed={max_sa[0]},arm={max_sa[1]}",
            "wall_clock": wall_clock,
        },
        "pwm_interior_diagnostics": {
            "interior_step_count": sum(interior_edges.values()),
            "edges_histogram": {str(k): v for k, v in sorted(interior_edges.items())},
            "period_us_min": round(min(interior_periods), 2) if interior_periods else None,
            "period_us_max": round(max(interior_periods), 2) if interior_periods else None,
        },
        "guard_fault_counts": dict(sorted(guard_faults.items())) if guard_faults else None,
        "arms": arm_summaries,
        "comparisons": comparisons,
    }


def _render_markdown(payload: dict[str, Any]) -> str:
    live = payload["runs"]["live_01"]
    joint = payload["runs"]["joint_30"]
    lines = [
        "# Live Hardware Run Comparison: `live_01` vs `joint_30`",
        "",
        "All numbers below are computed directly from raw `data/raw/live_01/` and `data/raw/joint_30/` files by `hil_study.compare_runs`.",
        "",
        "## 1. Digest Separation (`verdict_digest` vs Bundle / Crate / Journal)",
        "",
        "`verdict_digest` (`ClaimAuditReport.digest`) hashes only `{schema_version, achieved_level, public_name, missing_for_next, warnings}`. Two distinct runs that earn the same ClaimGate grade and warnings therefore share `verdict_digest` while keeping **distinct** `bundle_digest`, `bundle_sha256`, `rocrate_digest`, `journal_chain_tip`, and `firmware_sha256`.",
        "",
        "| Identifier | `live_01` (unframed baseline) | `joint_30` (primary, CRC-16 + LoopbackGuard) | Equal? |",
        "|---|---|---|---|",
    ]
    for key in (
        "verdict_digest",
        "bundle_digest",
        "bundle_sha256",
        "config_digest",
        "preregistration_digest",
        "rocrate_digest",
        "rocrate_sha256",
        "journal_chain_tip",
        "firmware_sha256",
    ):
        lv = live["digests"][key]
        jv = joint["digests"][key]
        lines.append(f"| `{key}` | `{lv}` | `{jv}` | {'yes' if lv == jv else 'no'} |")

    lines.extend(
        [
            "",
            "## 2. Primary Glycemic, Safety, and Insulin Metrics (`n = 30` Paired Seeds)",
            "",
            "| Run | Arm | TIR 70-180 (%) | TBR <70 (%) (max) | TAR >180 (%) | Mean u_eff (mU/min) | Total u_eff (U/24h) | Duty MAE (%) |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    for label, run in (("`joint_30`", joint), ("`live_01`", live)):
        for arm_name in ("closed_loop_pd", "fixed_basal", "shuffled_glucose"):
            a = run["arms"][arm_name]
            lines.append(
                f"| {label} | `{arm_name}` | "
                f"{a['tir_70_180_pct']['mean']:.2f} +/- {a['tir_70_180_pct']['sd']:.2f} | "
                f"{a['tbr_lt_70_pct']['mean']:.2f} +/- {a['tbr_lt_70_pct']['sd']:.2f} ({a['tbr_lt_70_pct']['max']:.2f}) | "
                f"{a['tar_gt_180_pct']['mean']:.2f} +/- {a['tar_gt_180_pct']['sd']:.2f} | "
                f"{a['mean_u_eff_mu_min']['mean']:.2f} +/- {a['mean_u_eff_mu_min']['sd']:.2f} | "
                f"{a['total_insulin_eff_U_24h']['mean']:.2f} +/- {a['total_insulin_eff_U_24h']['sd']:.2f} | "
                f"{a['mean_abs_duty_err_pct']['mean']:.4f} |"
            )

    lines.extend(
        [
            "",
            "## 3. MCU Timing, Wall-Clock HIL Step Time, and Framing Overhead",
            "",
            "| Metric | `live_01` (raw JSONL) | `joint_30` (CRC-16 + LoopbackGuard) |",
            "|---|---|---|",
            f"| `t_mcu` median / mean (us) | {live['timing']['t_mcu_median_us']:.2f} / {live['timing']['t_mcu_mean_us']:.2f} | {joint['timing']['t_mcu_median_us']:.2f} / {joint['timing']['t_mcu_mean_us']:.2f} |",
            f"| `t_mcu` p95 / p99 / max (us) | {live['timing']['t_mcu_p95_us']:.2f} / {live['timing']['t_mcu_p99_us']:.2f} / {live['timing']['t_mcu_max_us']:.2f} | {joint['timing']['t_mcu_p95_us']:.2f} / {joint['timing']['t_mcu_p99_us']:.2f} / {joint['timing']['t_mcu_max_us']:.2f} |",
            f"| Max per-seed mean `t_mcu` (us) | {live['timing']['max_per_seed_mean_t_mcu_us']:.2f} (seed {live['timing']['max_per_seed_mean_seed']}) | {joint['timing']['max_per_seed_mean_t_mcu_us']:.2f} (seed {joint['timing']['max_per_seed_mean_seed']}) |",
            f"| Max per-seed-arm mean `t_mcu` (us) | {live['timing']['max_per_seed_arm_mean_t_mcu_us']:.2f} ({live['timing']['max_per_seed_arm_key']}) | {joint['timing']['max_per_seed_arm_mean_t_mcu_us']:.2f} ({joint['timing']['max_per_seed_arm_key']}) |",
            f"| Total wall-clock elapsed (s, mtime delta*) | {live['timing']['wall_clock'].get('total_elapsed_s')} | {joint['timing']['wall_clock'].get('total_elapsed_s')} |",
            f"| Mean `t_hil_step` (ms/step, mtime delta*) | {live['timing']['wall_clock'].get('mean_t_hil_step_ms')} | {joint['timing']['wall_clock'].get('mean_t_hil_step_ms')} |",
            f"| `telemetry.jsonl` size (bytes) | {live['telemetry_jsonl_bytes']:,} | {joint['telemetry_jsonl_bytes']:,} |",
            f"| Device / host CRC errors | n/a / {live['host_crc_errors']} | {joint['device_crc_errors_max']} / {joint['host_crc_errors']} |",
            f"| Total fault steps | {live['total_fault_steps']} | {joint['total_fault_steps']} |",
            f"| Fault suite / held-out | {live['fault_suite']['passed']}/{live['fault_suite']['total']} / {live['heldout_faults']['passed']}/{live['heldout_faults']['total']} | {joint['fault_suite']['passed']}/{joint['fault_suite']['total']} / {joint['heldout_faults']['passed']}/{joint['heldout_faults']['total']} |",
            "",
            "*Wall-clock `t_hil_step` is derived strictly from `events.journal.lock` to `run_manifest.json` file mtime delta divided by `25,920` steps.",
            "",
            "### CRC-16 + LoopbackGuard Overhead Delta (`joint_30` vs `live_01`)",
            f"- Estimated `t_hil_step` delta: `{payload['overhead_delta']['t_hil_step_ms_delta']:+.3f} ms/step` (`{payload['overhead_delta']['t_hil_step_pct_delta']:+.2f}%`)",
            f"- `telemetry.jsonl` byte delta: `{payload['overhead_delta']['telemetry_bytes_delta']:+,} bytes`",
            "",
        ]
    )
    return "\n".join(lines)


def compare_runs(live_dir: Path, joint_dir: Path, out_dir: Path) -> dict[str, Any]:
    live = _summarize_run(live_dir)
    joint = _summarize_run(joint_dir)

    live_ms = live["timing"]["wall_clock"].get("mean_t_hil_step_ms")
    joint_ms = joint["timing"]["wall_clock"].get("mean_t_hil_step_ms")
    ms_delta = round(joint_ms - live_ms, 3) if (live_ms and joint_ms) else None
    pct_delta = round((ms_delta / live_ms) * 100.0, 2) if (ms_delta is not None and live_ms) else None

    payload: dict[str, Any] = {
        "schema": "claimgate_hil_run_comparison_v1",
        "primary_dataset": "joint_30",
        "baseline_comparison_dataset": "live_01",
        "verdict_digest_equal": live["digests"]["verdict_digest"] == joint["digests"]["verdict_digest"],
        "bundle_sha256_equal": live["digests"]["bundle_sha256"] == joint["digests"]["bundle_sha256"],
        "rocrate_digest_equal": live["digests"]["rocrate_digest"] == joint["digests"]["rocrate_digest"],
        "journal_chain_tip_equal": live["digests"]["journal_chain_tip"] == joint["digests"]["journal_chain_tip"],
        "overhead_delta": {
            "t_hil_step_ms_delta": ms_delta,
            "t_hil_step_pct_delta": pct_delta,
            "telemetry_bytes_delta": joint["telemetry_jsonl_bytes"] - live["telemetry_jsonl_bytes"],
        },
        "runs": {
            "live_01": live,
            "joint_30": joint,
        },
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "live01_vs_joint30_summary.json"
    md_path = out_dir / "live01_vs_joint30_summary.md"
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_path.write_text(_render_markdown(payload), encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare live_01 and joint_30 hardware runs.")
    parser.add_argument("--live-dir", type=Path, default=Path("data/raw/live_01"))
    parser.add_argument("--joint-dir", type=Path, default=Path("data/raw/joint_30"))
    parser.add_argument("--out-dir", type=Path, default=Path("analysis"))
    args = parser.parse_args()

    payload = compare_runs(args.live_dir, args.joint_dir, args.out_dir)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
