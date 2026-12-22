"""Publication-style 300 DPI Matplotlib figures (Fig 3 & Fig 4)."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from hil_study.protocol import PWM_MAX_DUTY

COLORS = {
    "closed_loop_pd": "#0072B2",
    "fixed_basal": "#D55E00",
    "shuffled_glucose": "#7A7A7A",
}
LABELS = {
    "closed_loop_pd": "Closed-loop PD (treatment)",
    "fixed_basal": "Fixed basal (ablation)",
    "shuffled_glucose": "Shuffled glucose (neg. control)",
}


def make_fig3(run_dir: Path, out_path: Path) -> Path:
    """Fig 3: 2-panel 24 h glucose trajectories (median + IQR) and paired TIR boxplot."""
    traj_data = json.loads((run_dir / "trajectories.json").read_text(encoding="utf-8"))
    synthetic = "SYNTHETIC" in str(traj_data.get("data_source", "")).upper()
    step_min = float(traj_data["step_minutes"])
    n_steps = int(traj_data["n_steps"])
    hours = np.arange(n_steps) * (step_min / 60.0)

    tir_by_arm: dict[str, dict[int, float]] = {}
    with (run_dir / "seed_summary.csv").open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            tir_by_arm.setdefault(row["arm"], {})[int(row["seed"])] = float(row["tir_70_180_pct"])
    seeds = [int(s) for s in traj_data["seeds"]]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.4), gridspec_kw={"width_ratios": [1.55, 1.0]})
    fig.patch.set_facecolor("white")

    # Panel A: 24 h glucose median and IQR band.
    ax1.axhspan(70, 180, color="#009E73", alpha=0.10, zorder=0, label="Target range (70-180 mg/dL)")
    ax1.axhline(70, color="#009E73", linestyle="--", linewidth=0.9, alpha=0.65)
    ax1.axhline(180, color="#009E73", linestyle="--", linewidth=0.9, alpha=0.65)
    for arm in ("fixed_basal", "shuffled_glucose", "closed_loop_pd"):
        mat = np.array([traj_data["trajectories"][arm][str(s)] for s in seeds], dtype=float)
        q25, med, q75 = np.percentile(mat, [25, 50, 75], axis=0)
        ax1.fill_between(hours, q25, q75, color=COLORS[arm], alpha=0.18)
        ax1.plot(hours, med, color=COLORS[arm], linewidth=2.0, label=LABELS[arm])

    ax1.set_title("A. 24 h glucose trajectories (median & IQR)", fontsize=10.5, fontweight="bold", loc="left")
    ax1.set_xlabel("Elapsed time (hours)")
    ax1.set_ylabel("Plasma glucose (mg/dL)")
    ax1.set_xlim(0, hours[-1])
    ax1.grid(True, linestyle=":", linewidth=0.6, alpha=0.6)
    ax1.legend(loc="upper right", fontsize=7.8, frameon=True, facecolor="white", framealpha=0.9)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    # Panel B: Paired TIR boxplot + individual seed trajectories.
    order = ("fixed_basal", "shuffled_glucose", "closed_loop_pd")
    series = [np.array([tir_by_arm[a][s] for s in seeds], dtype=float) for a in order]
    positions = np.array([1, 2, 3], dtype=float)
    bp = ax2.boxplot(
        series,
        positions=positions,
        widths=0.52,
        patch_artist=True,
        showfliers=False,
        medianprops={"color": "#111111", "linewidth": 1.6},
    )
    for patch, arm in zip(bp["boxes"], order, strict=True):
        patch.set_facecolor(COLORS[arm])
        patch.set_alpha(0.32)
        patch.set_edgecolor(COLORS[arm])
        patch.set_linewidth(1.3)

    for idx in range(len(seeds)):
        ys = [series[0][idx], series[1][idx], series[2][idx]]
        ax2.plot(positions, ys, color="#888888", alpha=0.28, linewidth=0.8, zorder=1)
    for pos, arr, arm in zip(positions, series, order, strict=True):
        ax2.scatter(np.full_like(arr, pos), arr, color=COLORS[arm], s=18, alpha=0.85, zorder=3)

    ax2.set_xticks(positions)
    ax2.set_xticklabels(["Fixed\nbasal", "Shuffled\nglucose", "Closed-loop\nPD"], fontsize=8.8)
    ax2.set_ylabel("Time in range 70-180 mg/dL (%)")
    ax2.set_ylim(0, 105)
    ax2.set_title(f"B. Paired TIR across n={len(seeds)} seeds", fontsize=10.5, fontweight="bold", loc="left")
    ax2.grid(True, axis="y", linestyle=":", linewidth=0.6, alpha=0.6)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    if synthetic:
        fig.suptitle("SYNTHETIC_SIM_SMOKE_ONLY — NOT LIVE ESP32-S3 HARDWARE DATA", fontsize=9.5, fontweight="bold", color="#B22222", y=0.99)
        fig.tight_layout(rect=[0.0, 0.0, 1.0, 0.94])
    else:
        fig.tight_layout()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def make_fig4(
    run_dir: Path,
    fault_report: dict[str, Any],
    heldout_report: dict[str, Any],
    out_path: Path,
) -> Path:
    """Fig 4: Fault-suite pass matrix (16 baseline + 5 held-out) and duty error histogram."""
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    synthetic = bool(manifest.get("synthetic", False))

    duty_errors: list[float] = []
    with (run_dir / "telemetry.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            duty_cmd_pct = (float(row["duty_cmd"]) / PWM_MAX_DUTY) * 100.0
            duty_errors.append(float(row["duty_cap"]) - duty_cmd_pct)

    all_cases = list(fault_report["cases"]) + list(heldout_report["cases"])
    labels = [c["fault_id"].replace("heldout_", "[H] ") for c in all_cases]
    passed = [1 if c["passed"] else 0 for c in all_cases]
    y = np.arange(len(all_cases))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 5.8), gridspec_kw={"width_ratios": [1.55, 1.0]})
    fig.patch.set_facecolor("white")

    colors = ["#009E73" if p else "#D55E00" for p in passed]
    ax1.barh(y, [1] * len(y), color=colors, height=0.72, alpha=0.85, edgecolor="white")
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=7.6)
    ax1.invert_yaxis()
    ax1.set_xticks([0.5])
    ax1.set_xticklabels(["ClaimGate / Integrity Verdict"])
    ax1.set_xlim(0, 1.0)
    for idx, p in enumerate(passed):
        ax1.text(0.5, idx, "PASS" if p else "FAIL", ha="center", va="center", color="white", fontsize=7.3, fontweight="bold")
    ax1.axhline(len(fault_report["cases"]) - 0.5, color="#111111", linestyle="--", linewidth=1.0)
    ax1.set_title("A. Fault-injection suite (16 baseline + 5 held-out [H])", fontsize=10.0, fontweight="bold", loc="left")
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    arr = np.array(duty_errors, dtype=float)
    ax2.hist(arr, bins=31, range=(-2.0, 2.0), color="#0072B2", alpha=0.82, edgecolor="white")
    ax2.axvline(0.0, color="#111111", linestyle="--", linewidth=1.0)
    ax2.set_title("B. Captured PWM duty error (cap − cmd)", fontsize=10.0, fontweight="bold", loc="left")
    ax2.set_xlabel("Duty error (percentage points)")
    ax2.set_ylabel("Control steps")
    ax2.grid(True, axis="y", linestyle=":", linewidth=0.6, alpha=0.6)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    note = f"n = {len(arr):,}\nMAE = {np.mean(np.abs(arr)):.3f}%\nMax |e| = {np.max(np.abs(arr)):.3f}%"
    ax2.text(0.97, 0.94, note, transform=ax2.transAxes, ha="right", va="top", fontsize=8.2,
             bbox={"boxstyle": "round,pad=0.35", "facecolor": "white", "edgecolor": "#CCCCCC"})

    if synthetic:
        fig.suptitle("SYNTHETIC_SIM_SMOKE_ONLY — SIMULATED ZERO-ERROR LOOPBACK (NOT LIVE SILICON)", fontsize=9.2, fontweight="bold", color="#B22222", y=0.99)
        fig.tight_layout(rect=[0.0, 0.0, 1.0, 0.95])
    else:
        fig.tight_layout()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate 300 DPI Fig 3 and Fig 4.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--fault-report", type=Path, required=True)
    parser.add_argument("--heldout-report", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("figures"))
    args = parser.parse_args()

    fault_rep = json.loads(args.fault_report.read_text(encoding="utf-8"))
    heldout_rep = json.loads(args.heldout_report.read_text(encoding="utf-8"))

    f3 = make_fig3(args.run_dir, args.out_dir / "fig3_hil_glucose_tir.png")
    f4 = make_fig4(args.run_dir, fault_rep, heldout_rep, args.out_dir / "fig4_fault_matrix_pwm_error.png")
    print(f"Wrote {f3}")
    print(f"Wrote {f4}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
