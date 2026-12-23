"""Generate figures_v4: crisp 300 DPI architecture diagram (fig0) and joint_eq_30 cohort plot (fig1)."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

COL_BLUE = "#0072B2"
COL_ORANGE = "#D55E00"
COL_GREEN = "#009E73"
COL_PURPLE = "#CC79A7"
COL_GREY = "#7A7A7A"
COL_GOLD = "#E69F00"
COL_INK = "#1E293B"


def _box(
    ax: plt.Axes,
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    body: str,
    *,
    fc: str,
    ec: str,
    lw: float = 1.4,
    title_fs: float = 8.4,
    body_fs: float = 6.9,
) -> None:
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle="round,pad=0.004,rounding_size=0.014",
        facecolor=fc,
        edgecolor=ec,
        linewidth=lw,
        zorder=3,
    )
    ax.add_patch(patch)
    ax.text(x + w / 2, y + h - 0.022, title, ha="center", va="top", fontsize=title_fs, fontweight="bold", color=COL_INK, zorder=4)
    if body:
        ax.text(x + w / 2, y + (h - 0.052) / 2 + 0.004, body, ha="center", va="center", fontsize=body_fs, color="#334155", linespacing=1.34, zorder=4)


def make_fig0_architecture(out_path: Path) -> Path:
    fig, ax = plt.subplots(figsize=(12.4, 5.4))
    fig.patch.set_facecolor("white")
    ax.set_facecolor("white")
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    ax.text(
        0.5,
        0.96,
        "ClaimGate Bare-Wire ESP32-S3 HIL Verification Architecture",
        ha="center",
        va="top",
        fontsize=12.4,
        fontweight="bold",
        color=COL_INK,
    )
    ax.text(
        0.5,
        0.908,
        "Non-clinical bench testbed  |  Single bare jumper GPIO21 -> GPIO1  |  No DAC / No RC filter / No physical pump / Wi-Fi OFF",
        ha="center",
        va="top",
        fontsize=8.2,
        color="#475569",
    )

    # Outer domain panels.
    host_bg = FancyBboxPatch((0.02, 0.145), 0.39, 0.71, boxstyle="round,pad=0.006,rounding_size=0.018", facecolor="#F1F7FC", edgecolor=COL_BLUE, linewidth=1.6, zorder=1)
    mcu_bg = FancyBboxPatch((0.59, 0.145), 0.39, 0.71, boxstyle="round,pad=0.006,rounding_size=0.018", facecolor="#FCF5F9", edgecolor=COL_PURPLE, linewidth=1.6, zorder=1)
    ax.add_patch(host_bg)
    ax.add_patch(mcu_bg)

    ax.text(0.215, 0.828, "HOST PC (Python 3.14, codontrace-genesis)", ha="center", va="center", fontsize=8.7, fontweight="bold", color=COL_BLUE)
    ax.text(0.785, 0.828, "ESP32-S3 CAM (N16R8, CodonTraceSwarm 0.13.0)", ha="center", va="center", fontsize=8.7, fontweight="bold", color="#8B3A62")

    # Host blocks.
    _box(ax, 0.04, 0.615, 0.35, 0.168, "Bergman 3-State ODE Plant (RK4, dt = 0.5 min)",
         "dG/dt, dX/dt, dI/dt  |  30 paired seeds (1001..1030)\nEquilibrium check: I_b = u_basal / (n*V_I)  (drift 0.00e0)\n3 daily gamma meals  |  5-min control step (288/day)",
         fc="white", ec=COL_BLUE, title_fs=8.0, body_fs=6.5)
    _box(ax, 0.04, 0.40, 0.162, 0.162, "Analysis Plan Lock",
         "STUDY_PLAN.md\nLocal SHA-256 lock\nconfig_digest",
         fc="#EEF8F4", ec=COL_GREEN, title_fs=7.8, body_fs=6.5)
    _box(ax, 0.228, 0.40, 0.162, 0.162, "HashChainedJournal",
         "Append-only WAL\nSHA-256 tip chain\nfsync replay check",
         fc="#EEF8F4", ec=COL_GREEN, title_fs=8.0, body_fs=6.5)
    _box(ax, 0.04, 0.175, 0.35, 0.17, "ClaimGate v2 Auditor & Provenance Export",
         "Paired sign-flip (exact MITM / MC) + BCa CI + Holm\n16 baseline + 5 extra [E] checks  |  PIRT / risk bar\nRO-Crate 1.1 JSON-LD  +  SHA256SUMS  +  Zenodo draft",
         fc="white", ec=COL_BLUE, title_fs=8.0, body_fs=6.5)

    # Host internal arrows.
    ax.add_patch(FancyArrowPatch((0.215, 0.61), (0.215, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.1, color=COL_GREY, linestyle="--", zorder=2))
    ax.add_patch(FancyArrowPatch((0.121, 0.395), (0.121, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_GREEN, zorder=4))
    ax.add_patch(FancyArrowPatch((0.309, 0.395), (0.309, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_GREEN, zorder=4))

    # MCU blocks.
    _box(ax, 0.61, 0.615, 0.35, 0.168, "On-Chip PD Controller & Fault Injector",
         "IEEE-754 double  |  K_p = 0.45, K_d = 1.80, hypo < 80\nClamp [0, 120] mU/min  |  mode 0..3 (stuck-L/H, 2 kHz)\nZero heap in loop  |  Hardware TWDT (3 s reset test)",
         fc="white", ec=COL_PURPLE, title_fs=8.0, body_fs=6.5)
    _box(ax, 0.61, 0.40, 0.155, 0.162, "LEDC PWM Out",
         "GPIO21  |  1 kHz\n10-bit (0..1023)\n0-100% duty",
         fc="#FFF7F0", ec=COL_ORANGE, title_fs=8.0, body_fs=6.5)
    _box(ax, 0.805, 0.40, 0.155, 0.162, "Edge Capture ISR",
         "GPIO1 PULLDOWN\nIRAM_ATTR + esp_timer\n10 ms window",
         fc="#FFF7F0", ec=COL_ORANGE, title_fs=8.0, body_fs=6.5)
    _box(ax, 0.61, 0.175, 0.35, 0.17, "CodonTraceSwarm 0.13.0 Safety Core",
         "cts::LoopbackGuard (850-1150 Hz, 2 edges/cycle)\ncts::LineFrameDecoder<256> / formatLineFrame\napp_elf_sha256 + eFuse MAC + reset_reason (HELLO)",
         fc="white", ec=COL_PURPLE, title_fs=8.0, body_fs=6.5)

    # Bare jumper wire arrow GPIO21 -> GPIO1 (clearly inside 0.769..0.801 gap).
    ax.add_patch(FancyArrowPatch((0.769, 0.481), (0.801, 0.481), arrowstyle="-|>", mutation_scale=11, lw=2.3, color=COL_ORANGE, zorder=5))
    ax.text(0.785, 0.506, "Bare\njumper", ha="center", va="bottom", fontsize=5.2, fontweight="bold", color=COL_ORANGE, bbox={"boxstyle": "round,pad=0.1", "facecolor": "#FCF5F9", "edgecolor": "none", "alpha": 0.96}, zorder=6)

    # MCU internal arrows.
    ax.add_patch(FancyArrowPatch((0.687, 0.61), (0.687, 0.567), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_ORANGE, zorder=4))
    ax.add_patch(FancyArrowPatch((0.882, 0.395), (0.882, 0.35), arrowstyle="-|>", mutation_scale=11, lw=1.2, color=COL_PURPLE, zorder=4))

    # Central UART bridge (cleanly isolated between x=0.435..0.565, y=0.445..0.645).
    uart_box = FancyBboxPatch((0.442, 0.45), 0.116, 0.195, boxstyle="round,pad=0.005,rounding_size=0.012", facecolor="#FFFBF0", edgecolor=COL_GOLD, linewidth=1.6, zorder=4)
    ax.add_patch(uart_box)
    ax.text(0.50, 0.615, "UART0", ha="center", va="center", fontsize=8.0, fontweight="bold", color="#9A6700", zorder=5)
    ax.text(0.50, 0.525, "CH343 COM14\n115,200 8N1\nLineFrame CRC-16\nCCITT-FALSE\n<json>*XXXX\\n", ha="center", va="center", fontsize=5.9, color="#5C4300", linespacing=1.30, zorder=5)

    # Bidirectional UART arrows cleanly above and below UART0 box.
    ax.add_patch(FancyArrowPatch((0.395, 0.705), (0.605, 0.705), arrowstyle="-|>", mutation_scale=12, lw=1.8, color=COL_BLUE, zorder=5))
    ax.text(0.50, 0.722, "STEP(seed, k,\nG_x100, arm, mode)", ha="center", va="bottom", fontsize=6.0, fontweight="bold", color=COL_BLUE, linespacing=1.2)
    ax.add_patch(FancyArrowPatch((0.605, 0.365), (0.395, 0.365), arrowstyle="-|>", mutation_scale=12, lw=1.8, color=COL_PURPLE, zorder=5))
    ax.text(0.50, 0.348, "u_eff, duty_cap, edges,\nperiod_us, fault_flag,\nguard_fault, latency_us", ha="center", va="top", fontsize=5.8, fontweight="bold", color="#8B3A62", linespacing=1.22)

    # Footer hardware honesty bar (sized cleanly so all text stays well inside).
    footer = FancyBboxPatch((0.02, 0.032), 0.96, 0.068, boxstyle="round,pad=0.005,rounding_size=0.012", facecolor="#F8FAFC", edgecolor="#CBD5E1", linewidth=1.0, zorder=2)
    ax.add_patch(footer)
    ax.text(
        0.50,
        0.066,
        "Untouched Octal PSRAM pins: GPIO35, GPIO36, GPIO37  |  No internal DAC  |  No RC filter  |  No analogRead()  |  No Wi-Fi / MQTT  |  ClaimGate Grade capped at 4 until DOI archived",
        ha="center",
        va="center",
        fontsize=6.4,
        color="#334155",
        fontweight="bold",
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def make_fig1_eq(run_dir: Path, out_path: Path) -> Path:
    traj = json.loads((run_dir / "trajectories.json").read_text(encoding="utf-8"))
    seeds = [int(s) for s in traj["seeds"]]
    hours = (np.arange(int(traj["n_steps"])) + 1) * (float(traj["step_minutes"]) / 60.0)

    tir_by_arm: dict[str, dict[int, float]] = {}
    with (run_dir / "seed_summary.csv").open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            tir_by_arm.setdefault(row["arm"], {})[int(row["seed"])] = float(row["tir_70_180_pct"])

    colors = {"closed_loop_pd": COL_BLUE, "fixed_basal": COL_ORANGE, "shuffled_glucose": COL_GREY}
    labels = {
        "closed_loop_pd": "Closed-loop PD (treatment)",
        "fixed_basal": "Fixed basal (uncomp. ref.)",
        "shuffled_glucose": "Shuffled glucose (neg. control)",
    }

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 4.55), gridspec_kw={"width_ratios": [1.52, 1.0]})
    fig.patch.set_facecolor("white")

    ax1.axhspan(70, 180, color=COL_GREEN, alpha=0.10, zorder=0, label="Target range (70-180 mg/dL)")
    ax1.axhline(70, color=COL_GREEN, linestyle="--", linewidth=0.9, alpha=0.65)
    ax1.axhline(180, color=COL_GREEN, linestyle="--", linewidth=0.9, alpha=0.65)
    for arm in ("fixed_basal", "shuffled_glucose", "closed_loop_pd"):
        mat = np.array([traj["trajectories"][arm][str(s)] for s in seeds], dtype=float)
        q25, med, q75 = np.percentile(mat, [25, 50, 75], axis=0)
        ax1.fill_between(hours, q25, q75, color=colors[arm], alpha=0.18)
        ax1.plot(hours, med, color=colors[arm], linewidth=2.0, label=labels[arm])

    ax1.set_title("A. 24-h glucose median & IQR (joint_eq_30, exact I_b equilibrium)", fontsize=10.1, fontweight="bold", loc="left")
    ax1.set_xlabel("Elapsed time (hours)")
    ax1.set_ylabel("Plasma glucose (mg/dL)")
    ax1.set_xlim(0.0, 24.0)
    ax1.set_xticks([0, 4, 8, 12, 16, 20, 24])
    ax1.grid(True, linestyle=":", linewidth=0.6, alpha=0.55)
    ax1.legend(loc="upper right", fontsize=7.6, frameon=True, facecolor="white", framealpha=0.94)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    order = ("fixed_basal", "shuffled_glucose", "closed_loop_pd")
    series = [np.array([tir_by_arm[a][s] for s in seeds], dtype=float) for a in order]
    pos = np.array([1.0, 2.0, 3.0])
    bp = ax2.boxplot(series, positions=pos, widths=0.52, patch_artist=True, showfliers=False, medianprops={"color": "#111111", "linewidth": 1.6})
    for patch, arm in zip(bp["boxes"], order, strict=True):
        patch.set_facecolor(colors[arm])
        patch.set_alpha(0.32)
        patch.set_edgecolor(colors[arm])
        patch.set_linewidth(1.3)
    for i in range(len(seeds)):
        ax2.plot(pos, [series[0][i], series[1][i], series[2][i]], color="#888888", alpha=0.25, linewidth=0.8, zorder=1)
    for p_val, arr, arm in zip(pos, series, order, strict=True):
        ax2.scatter(np.full_like(arr, p_val), arr, color=colors[arm], s=18, alpha=0.85, zorder=3)

    ax2.set_xticks(pos)
    ax2.set_xticklabels(["Fixed basal\n(uncomp. ref.)", "Shuffled\nglucose", "Closed-loop\nPD"], fontsize=8.4)
    ax2.set_ylabel("Time in range 70-180 mg/dL (%)")
    ax2.set_ylim(0, 105)
    ax2.set_title(f"B. Paired TIR across n={len(seeds)} seeds (live ESP32-S3)", fontsize=10.1, fontweight="bold", loc="left")
    ax2.grid(True, axis="y", linestyle=":", linewidth=0.6, alpha=0.55)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    fig.tight_layout(w_pad=2.0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate figures_v4 PNGs.")
    parser.add_argument("--fig0-only", action="store_true")
    parser.add_argument("--run-dir", type=Path, default=Path("data/raw/joint_eq_30"))
    parser.add_argument("--out-dir", type=Path, default=Path("figures_v4"))
    args = parser.parse_args()

    f0 = make_fig0_architecture(args.out_dir / "fig0_system_architecture.png")
    print(f"Saved {f0} ({f0.stat().st_size} bytes)")
    if not args.fig0_only:
        f1 = make_fig1_eq(args.run_dir, args.out_dir / "fig1_eq_glucose_tir.png")
        print(f"Saved {f1} ({f1.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
