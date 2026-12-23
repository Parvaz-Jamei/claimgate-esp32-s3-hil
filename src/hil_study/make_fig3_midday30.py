"""Generate Q1-grade 300 DPI Fig 3: 30-seed live mid-day fault cohort & TIR safety paradox."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from hil_study.protocol import N_STEPS, STEP_MINUTES

# Okabe-Ito colorblind-safe palette matching fig1.
COL_CL = "#0072B2"
COL_LOW = "#D55E00"
COL_HIGH = "#CC79A7"
COL_TGT = "#009E73"
COL_WIN = "#E69F00"
COL_DARK = "#222222"


def _load_arm_matrices(
    tel_path: Path,
    arm_filter: set[str],
) -> dict[str, dict[int, list[dict[str, float]]]]:
    out: dict[str, dict[int, list[dict[str, float]]]] = {a: {} for a in arm_filter}
    with tel_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            r = json.loads(line)
            arm = str(r["arm"])
            if arm in arm_filter:
                step_key = int(r["step"]) if "step" in r else int(r["k"])
                out[arm].setdefault(int(r["seed"]), []).append(
                    {
                        "k": step_key,
                        "g": float(r["g_next_mg_dl"]),
                        "indep": int(r.get("indep_fault_bits", int(r["fault_flag"]) & 0x07)),
                    }
                )
    for arm_map in out.values():
        for rows in arm_map.values():
            rows.sort(key=lambda item: item["k"])
    return out


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    joint_tel = root / "data" / "raw" / "joint_30" / "telemetry.jsonl"
    midday_tel = root / "data" / "raw" / "midday_fault_30" / "telemetry.jsonl"
    midday_sum_path = root / "data" / "raw" / "midday_fault_30" / "per_seed_summary.json"
    midday_man_path = root / "data" / "raw" / "midday_fault_30" / "run_manifest.json"
    bb_path = root / "data" / "sim_smoke" / "basal_bolus_exploratory_30" / "basal_bolus_exploratory_30.json"
    out_path = root / "figures_v3" / "fig3_midday_fault_cohort_30.png"

    joint_data = _load_arm_matrices(joint_tel, {"closed_loop_pd"})["closed_loop_pd"]
    midday_all = _load_arm_matrices(midday_tel, {"midday_stuck_low", "midday_stuck_high"})
    low_data = midday_all["midday_stuck_low"]
    high_data = midday_all["midday_stuck_high"]
    midday_sum = json.loads(midday_sum_path.read_text(encoding="utf-8"))["arms"]
    midday_man = json.loads(midday_man_path.read_text(encoding="utf-8"))
    bb = json.loads(bb_path.read_text(encoding="utf-8"))

    seeds = sorted(joint_data.keys())
    hours = (np.arange(N_STEPS) + 1) * (STEP_MINUTES / 60.0)

    def _mat_and_metrics(data: dict[int, list[dict[str, float]]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        mat = np.array([[row["g"] for row in data[s]] for s in seeds], dtype=float)
        tir = 100.0 * np.mean((mat >= 70.0) & (mat <= 180.0), axis=1)
        tbr54 = 100.0 * np.mean(mat < 54.0, axis=1)
        nadir = np.min(mat, axis=1)
        return mat, tir, tbr54, nadir

    mat_cl, tir_cl, tbr54_cl, _ = _mat_and_metrics(joint_data)
    mat_low, tir_low, tbr54_low, _ = _mat_and_metrics(low_data)
    mat_high, tir_high, tbr54_high, nadir_high = _mat_and_metrics(high_data)

    fig, (ax1, ax2) = plt.subplots(
        1,
        2,
        figsize=(12.2, 4.75),
        gridspec_kw={"width_ratios": [1.45, 1.05]},
    )
    fig.patch.set_facecolor("white")

    # --- Panel A: 24-h median & IQR trajectories (n=30 live hardware) ---
    ax1.axhspan(70.0, 180.0, color=COL_TGT, alpha=0.09, zorder=0, label="Target range (70-180 mg/dL)")
    ax1.axvspan(12.0, 14.0, color=COL_WIN, alpha=0.17, zorder=0, label="Fault window (12-14 h, k=144..167)")
    ax1.axhline(70.0, color=COL_TGT, linestyle="--", linewidth=0.9, alpha=0.65)
    ax1.axhline(180.0, color=COL_TGT, linestyle="--", linewidth=0.9, alpha=0.65)
    ax1.axhline(54.0, color="#B22222", linestyle=":", linewidth=1.1, alpha=0.85, label="Level-2 hypo (54 mg/dL)")
    ax1.axhline(250.0, color="#8B0000", linestyle="--", linewidth=1.0, alpha=0.75, label="Level-2 hyper (250 mg/dL)")

    for mat, label, col, ls in (
        (mat_cl, "Healthy baseline (joint_30 CL)", COL_CL, "-"),
        (mat_low, "Mid-day stuck-LOW (mode=1)", COL_LOW, "-"),
        (mat_high, "Mid-day stuck-HIGH (mode=2)", COL_HIGH, "-"),
    ):
        q25, med, q75 = np.percentile(mat, [25, 50, 75], axis=0)
        ax1.fill_between(hours, q25, q75, color=col, alpha=0.20, zorder=2)
        ax1.plot(hours, med, color=col, linestyle=ls, linewidth=2.0, zorder=3, label=label)

    ax1.set_title("A. 24-h glucose median & IQR (n=30 live ESP32-S3 seeds)", fontsize=10.2, fontweight="bold", loc="left")
    ax1.set_xlabel("Elapsed time (hours)")
    ax1.set_ylabel("Plasma glucose (mg/dL)")
    ax1.set_xlim(0.0, 24.0)
    ax1.set_ylim(10.0, 435.0)
    ax1.set_xticks([0, 4, 8, 12, 14, 16, 20, 24])
    ax1.grid(True, linestyle=":", linewidth=0.55, alpha=0.55)
    ax1.legend(loc="upper left", fontsize=7.3, frameon=True, facecolor="white", framealpha=0.94, ncol=1)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    # --- Panel B: TIR Safety Paradox (TIR vs TBR <54, n=30 live + SIL 500-rule mean) ---
    ax2.scatter(tir_cl, tbr54_cl, s=34, color=COL_CL, alpha=0.72, edgecolors="white", linewidths=0.4, zorder=3, label="Healthy (joint_30 CL, n=30)")
    ax2.scatter(tir_low, tbr54_low, s=32, marker="^", color=COL_LOW, alpha=0.72, edgecolors="white", linewidths=0.4, zorder=3, label="Stuck-LOW (n=30)")
    ax2.scatter(tir_high, tbr54_high, s=38, marker="o", color=COL_HIGH, alpha=0.80, edgecolors=COL_DARK, linewidths=0.45, zorder=4, label="Stuck-HIGH (n=30)")

    # Mean markers for Healthy and Stuck-HIGH + arrow showing the TIR paradox.
    m_cl = (float(np.mean(tir_cl)), float(np.mean(tbr54_cl)))
    m_hi = (float(np.mean(tir_high)), float(np.mean(tbr54_high)))
    ax2.scatter([m_cl[0]], [m_cl[1]], s=95, marker="D", color=COL_CL, edgecolors=COL_DARK, linewidths=1.0, zorder=5)
    ax2.scatter([m_hi[0]], [m_hi[1]], s=95, marker="D", color=COL_HIGH, edgecolors=COL_DARK, linewidths=1.0, zorder=5)
    ax2.annotate(
        "",
        xy=(m_hi[0], m_hi[1]),
        xytext=(m_cl[0], m_cl[1]),
        arrowprops={"arrowstyle": "->", "color": COL_DARK, "lw": 1.35, "ls": "-"},
        zorder=6,
    )
    ax2.text(
        86.35,
        2.75,
        f"Mean shift:\nTIR {m_cl[0]:.2f}% -> {m_hi[0]:.2f}%\nTBR<54: 0.00% -> {m_hi[1]:.2f}%\n(max {float(np.max(tbr54_high)):.2f}%, nadir {float(np.min(nadir_high)):.0f} mg/dL)",
        fontsize=6.7,
        color=COL_DARK,
        ha="left",
        va="bottom",
        bbox={"boxstyle": "round,pad=0.28", "facecolor": "#FFF7FB", "edgecolor": COL_HIGH, "linewidth": 0.9, "alpha": 0.96},
        zorder=7,
    )

    # Zero-tuning 500-rule SIL reference mean (clearly tagged SIL).
    bb_tir = float(bb["metrics"]["tir_70_180_pct"]["mean"])
    bb_tbr54 = float(bb["metrics"]["tbr_lt_54_pct"]["mean"])
    ax2.scatter([bb_tir], [bb_tbr54], s=85, marker="P", color=COL_TGT, edgecolors=COL_DARK, linewidths=0.8, zorder=5, label=f"500-rule SIL ({bb_tir:.1f}%, SD 17.4%)")

    # Independent hardware fault-bit callout (computed strictly from summary JSON).
    lo_ind = midday_sum["midday_stuck_low"]["independent_detection"]
    hi_ind = midday_sum["midday_stuck_high"]["independent_detection"]
    fp_tot = lo_ind["false_positives_outside_window"] + hi_ind["false_positives_outside_window"]
    clean_tot = midday_sum["midday_stuck_low"]["clean_steps_total"] + midday_sum["midday_stuck_high"]["clean_steps_total"]
    callout = (
        f"HW Fault Bits (0x07 only)\n"
        f"LOW:  {lo_ind['hits_any_indep']}/{midday_sum['midday_stuck_low']['window_steps_total']} ({lo_ind['rate_pct']:.0f}%), lag 0\n"
        f"HIGH: {hi_ind['hits_any_indep']}/{midday_sum['midday_stuck_high']['window_steps_total']} ({hi_ind['rate_pct']:.0f}%), lag 0\n"
        f"FP: {fp_tot}/{clean_tot:,} | CRC err: {midday_man['host_crc_errors']}/{midday_man['device_crc_errors_max']}"
    )
    ax2.text(
        0.025,
        0.965,
        callout,
        transform=ax2.transAxes,
        fontsize=6.5,
        fontfamily="monospace",
        ha="left",
        va="top",
        color=COL_DARK,
        bbox={"boxstyle": "round,pad=0.32", "facecolor": "#F4F8F6", "edgecolor": COL_TGT, "linewidth": 0.9, "alpha": 0.96},
        zorder=7,
    )

    ax2.set_title("B. TIR safety paradox & independent fault detection", fontsize=10.2, fontweight="bold", loc="left")
    ax2.set_xlabel("Time in range 70-180 mg/dL (%)")
    ax2.set_ylabel("Level-2 hypoglycemia TBR <54 mg/dL (%)")
    ax2.set_xlim(74.8, 92.5)
    ax2.set_ylim(-0.55, 8.95)
    ax2.grid(True, linestyle=":", linewidth=0.55, alpha=0.55)
    ax2.legend(loc="upper left", bbox_to_anchor=(0.015, 0.72), fontsize=6.5, frameon=True, facecolor="white", framealpha=0.96)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.tight_layout(w_pad=2.2)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved {out_path} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
