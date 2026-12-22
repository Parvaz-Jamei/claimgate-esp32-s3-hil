"""A-priori statistical power check using codontrace.claimgate.power."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.protocol import POWER_SPEC, STUDY_ID

PLATFORM_VERSION, _ = ensure_codontrace_importable()

from codontrace.claimgate.power import (
    minimum_detectable_effect,
    power_t_test,
    sample_size_t_test,
)


def compute_power_report(spec: dict[str, Any] = POWER_SPEC) -> dict[str, Any]:
    """Compute exact noncentral-t a-priori power, MDE, and minimum n (never post-hoc)."""
    effect_size = float(spec["effect_size"])
    alpha = float(spec["alpha"])
    target_power = float(spec["target_power"])
    planned_n = int(spec["planned_n"])
    kind = str(spec["test"])
    alternative = str(spec["alternative"])

    achieved_power = power_t_test(
        effect_size,
        planned_n,
        alpha=alpha,
        kind=kind,
        alternative=alternative,
    )
    mde_at_planned_n = minimum_detectable_effect(
        planned_n,
        power=target_power,
        alpha=alpha,
        kind=kind,
        alternative=alternative,
    )
    min_n = sample_size_t_test(
        effect_size,
        power=target_power,
        alpha=alpha,
        kind=kind,
        alternative=alternative,
    )
    # Also compute power at ClaimGate's Level-4 seed threshold (n=16) and subthreshold (n=3).
    power_n16 = power_t_test(effect_size, 16, alpha=alpha, kind=kind, alternative=alternative)
    power_n3 = power_t_test(effect_size, 3, alpha=alpha, kind=kind, alternative=alternative)

    return {
        "schema": "hil_apriori_power_v1",
        "study_id": STUDY_ID,
        "codontrace_version": PLATFORM_VERSION,
        "post_hoc": False,
        "design": dict(spec),
        "planned_n_power": round(achieved_power, 6),
        "adequate_at_planned_n": achieved_power >= target_power,
        "min_detectable_effect_at_planned_n": round(mde_at_planned_n, 6),
        "minimum_n_for_target_power": min_n,
        "reference_power_n16": round(power_n16, 6),
        "reference_power_n3": round(power_n3, 6),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a-priori power check before HIL campaign.")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path.")
    args = parser.parse_args()

    report = compute_power_report()
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["adequate_at_planned_n"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
