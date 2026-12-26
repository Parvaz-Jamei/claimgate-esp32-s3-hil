"""ClaimGate v2 bundle builder and dual-reported Family B / Sensitivity tables.

Builds ``claimgate_bundle_v2`` via ``codontrace.claimgate.adapters.biomedical.bundle_from_hil_study``
with:
- ``physics_based=True`` (Hovorka 2004 mechanistic T1D physiological model),
- Family A (``m_A = 3``, Holm step-down) on TRUE plasma glucose ``tir_70_180_pct``:
  1. ``closed_loop_pd_iob`` vs ``fixed_basal`` (mechanism ablation),
  2. ``closed_loop_pd_iob`` vs ``shuffled_glucose`` (temporal negative control),
  3. ``closed_loop_pd_iob`` vs ``iso_dose`` (hardware iso-dose schedule control),
- Exact ``meet_in_the_middle`` sign-flip permutation p-values (never MC-censored auto),
- Separate ``summarize_family_b_safety(...)`` reporting BOTH ``exact_mitm_p_raw`` and
  ``p_holm`` side by side for every locked fault scenario vs healthy closed-loop across
  ``tbr_lt_54_pct``, ``tbr_lt_70_pct``, and ``tir_70_180_pct``, plus an explicit honest
  interpretation flag when ``stuck_high`` shows significant hypo elevation without a
  significant TIR drop,
- Separate ``summarize_sensitivity_tables(...)`` for ``bergman_sc`` structural ablation
  and CGM interstitial lag (5 / 10 / 15 min) with within-table Holm adjustment.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from statistics import mean, stdev
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.protocol_v2 import ALPHA_V2, FAMILY_A_SIZE_V2, POWER_SPEC_V2

ensure_codontrace_importable()

from codontrace.claimgate.adapters.biomedical import bundle_from_hil_study
from codontrace.claimgate.schema import ClaimgateOutcome, parse_claimgate_bundle
from codontrace.genesis.canonical import canonical_digest, canonical_payload
from codontrace.genesis.statistical_protocol import (
    bootstrap_ci_paired,
    holm_correction,
    sign_flip_permutation_detail,
)

FAMILY_A_SIZE = FAMILY_A_SIZE_V2
FAMILY_A_PRIMARY_METRIC = "tir_70_180_pct"
FAMILY_B_METRICS: tuple[str, ...] = ("tbr_lt_54_pct", "tbr_lt_70_pct", "tir_70_180_pct")
ALPHA = ALPHA_V2
INFERENTIAL_SEED_V2 = 20261226
BCA_RESAMPLES = 10_000


def exact_paired_contrast(
    left: Sequence[float],
    right: Sequence[float],
    *,
    seed: int = INFERENTIAL_SEED_V2,
    bca_resamples: int = BCA_RESAMPLES,
) -> dict[str, float | None]:
    """Compute paired standardized effect, BCa 95% CI, and exact meet-in-the-middle p.

    When ``s_delta == 0`` and ``mean_delta != 0``, Cohen's ``d_z`` is undefined
    (returned as ``None``, never ``0.0``), while the exact sign-flip p-value is
    still reported alongside the degenerate interval ``[mean_delta, mean_delta]``.
    """
    if len(left) != len(right) or not left:
        raise ValueError("left and right must be non-empty sequences of equal length")
    deltas = [float(a) - float(b) for a, b in zip(left, right, strict=True)]
    d_mean = mean(deltas)
    d_sd = stdev(deltas) if len(deltas) > 1 else 0.0
    if d_sd == 0.0 and d_mean == 0.0:
        return {
            "mean_delta": 0.0,
            "sd_delta": 0.0,
            "effect_size": 0.0,
            "ci_low": 0.0,
            "ci_high": 0.0,
            "exact_mitm_p_raw": 1.0,
        }
    if d_sd == 0.0:
        detail = sign_flip_permutation_detail(
            deltas,
            seed=seed,
            method="meet_in_the_middle",
        )
        return {
            "mean_delta": d_mean,
            "sd_delta": 0.0,
            "effect_size": None,
            "ci_low": d_mean,
            "ci_high": d_mean,
            "exact_mitm_p_raw": float(detail.p),
        }
    dz = d_mean / d_sd
    detail = sign_flip_permutation_detail(
        deltas,
        seed=seed,
        method="meet_in_the_middle",
    )
    ci_low, ci_high = bootstrap_ci_paired(
        deltas,
        method="bca",
        resamples=bca_resamples,
        seed=seed,
        confidence=0.95,
    )
    return {
        "mean_delta": d_mean,
        "sd_delta": d_sd,
        "effect_size": dz,
        "ci_low": float(ci_low),
        "ci_high": float(ci_high),
        "exact_mitm_p_raw": float(detail.p),
    }


def build_bundle_v2(
    *,
    seeds: Sequence[int],
    arm_outcomes_tir: Mapping[str, Sequence[float]],
    arm_outcomes_tbr70: Mapping[str, Sequence[float]],
    mcu_provenance: object,
    preregistration_digest: str,
    replay_verified: bool,
    replay_digests: Sequence[str],
    artifacts: Sequence[Mapping[str, str]],
    treatment_arm: str = "closed_loop_pd_iob",
    ablation_arm: str = "fixed_basal",
    neg_control_arm: str = "shuffled_glucose",
    iso_dose_arm: str = "iso_dose",
    question_of_interest: str = (
        "Does subcutaneous-aware PD+IOB closed-loop feedback on ESP32-S3 improve true-glucose "
        "TIR over fixed basal, shuffled glucose, and hardware iso-dose under Hovorka (2004)?"
    ),
    context_of_use: str = (
        "Bench-level HIL validation study (non-clinical, non-SaMD, non-FDA); "
        "Hovorka (2004) mechanistic plant with decoupled CGM error model."
    ),
    model_influence: int = 3,
    decision_consequence: int = 3,
    software_name: str = "claimgate-esp32-s3-hil-v2",
    software_version: str = "2.0.0-prep",
    software_commit: str = "",
    doi: str | None = None,
    limitations: Sequence[str] = (),
    inferential_seed: int = INFERENTIAL_SEED_V2,
    bca_resamples: int = BCA_RESAMPLES,
    neg_ctrl_min_tir: float = 70.0,
    neg_ctrl_max_tbr70: float = 4.0,
    selftest_pass: bool | None = None,
    total_fault_steps: int | None = None,
    assay_invalid: bool = False,
) -> tuple[Any, dict[str, Any]]:
    """Build Family A (``m_A = 3``) ``claimgate_bundle_v2`` and exact summary dict."""
    required = {treatment_arm, ablation_arm, neg_control_arm, iso_dose_arm}
    missing = required - set(arm_outcomes_tir.keys())
    if missing:
        raise ValueError(f"Missing required Family A arms in arm_outcomes_tir: {sorted(missing)}")
    missing_tbr = required - set(arm_outcomes_tbr70.keys())
    if missing_tbr:
        raise ValueError(f"Missing required Family A arms in arm_outcomes_tbr70: {sorted(missing_tbr)}")
    for arm_name, vals in arm_outcomes_tbr70.items():
        if len(vals) != len(seeds):
            raise ValueError(
                f"arm_outcomes_tbr70[{arm_name!r}] length ({len(vals)}) must match seeds ({len(seeds)})."
            )
    if type(assay_invalid) is not bool:
        raise ValueError("assay_invalid must be a boolean.")
    if selftest_pass is not None and type(selftest_pass) is not bool:
        raise ValueError("selftest_pass must be a boolean or None.")
    if total_fault_steps is not None and (
        isinstance(total_fault_steps, bool)
        or not isinstance(total_fault_steps, int)
        or total_fault_steps < 0
    ):
        raise ValueError("total_fault_steps must be a non-negative integer or None.")

    arm_roles = {
        treatment_arm: "treatment",
        ablation_arm: "mechanism_ablation",
        neg_control_arm: "negative_control",
        iso_dose_arm: "dose",
    }
    for extra_arm in arm_outcomes_tir:
        arm_roles.setdefault(extra_arm, "mechanism_ablation")

    contrasts_spec = (
        (treatment_arm, ablation_arm),
        (treatment_arm, neg_control_arm),
        (treatment_arm, iso_dose_arm),
    )
    raw_stats: list[dict[str, float | None]] = []
    raw_p_values: list[float] = []
    for a_name, b_name in contrasts_spec:
        st = exact_paired_contrast(
            arm_outcomes_tir[a_name],
            arm_outcomes_tir[b_name],
            seed=inferential_seed,
            bca_resamples=bca_resamples,
        )
        raw_stats.append(st)
        raw_p_values.append(float(st["exact_mitm_p_raw"]))  # type: ignore[arg-type]

    p_holm_list = [float(p) for p in holm_correction(raw_p_values)]
    comparisons: list[dict[str, object]] = []
    for (a_name, b_name), st, p_adj in zip(contrasts_spec, raw_stats, p_holm_list, strict=True):
        comparisons.append(
            {
                "a": a_name,
                "b": b_name,
                "effect_size": st["effect_size"],
                "ci_low": st["ci_low"],
                "ci_high": st["ci_high"],
                "p": p_adj,
                "test": "paired_sign_flip_bca",
                "correction": "holm",
            }
        )

    sh_mean_tir = mean(arm_outcomes_tir[neg_control_arm])
    sh_mean_tbr = mean(arm_outcomes_tbr70[neg_control_arm])
    cl_mean_tbr = mean(arm_outcomes_tbr70[treatment_arm])
    neg_effect_detected = bool(sh_mean_tir >= neg_ctrl_min_tir and sh_mean_tbr < neg_ctrl_max_tbr70)
    neg_passed = not neg_effect_detected

    decision_rule_passed = bool(
        all(p < ALPHA for p in p_holm_list)
        and all(
            st["ci_low"] is not None
            and st["ci_low"] > 0.0
            and st["mean_delta"] is not None
            and st["mean_delta"] > 0.0
            for st in raw_stats
        )
        and cl_mean_tbr < neg_ctrl_max_tbr70
        and neg_passed
    )

    negative_controls: dict[str, dict[str, object]] = {
        neg_control_arm: {
            "criterion": "safe_closed_loop_control_not_reproduced",
            "mean_tir_pct": round(sh_mean_tir, 4),
            "mean_tbr_lt_70_pct": round(sh_mean_tbr, 4),
            "effect_detected": neg_effect_detected,
            "passed": neg_passed,
            "status": "null" if neg_passed else "fail",
        }
    }

    default_limitations = (
        "Bench-level HIL validation only; not a medical device, SaMD, SiMD, IVD, or clinical study.",
        "Hovorka (2004) virtual patient model and CGM error layer are mechanistic simulations, not human trials.",
        "Evaluation metrics are computed strictly on true plasma glucose G_true while controller observes G_cgm.",
        "Phase 2 dual-board analog rigs (pwm_rc_ads1115, mcp4725_dac_ads1115) remain separate from legacy v6.",
    )
    merged_limitations = tuple(dict.fromkeys((*default_limitations, *limitations)))

    bundle = bundle_from_hil_study(
        question_of_interest=question_of_interest,
        context_of_use=context_of_use,
        model_influence=model_influence,
        decision_consequence=decision_consequence,
        mcu_provenance=mcu_provenance,
        seeds=list(seeds),
        arm_outcomes=arm_outcomes_tir,
        arm_roles=arm_roles,
        metric=FAMILY_A_PRIMARY_METRIC,
        treatment_arm=treatment_arm,
        baseline_arm=ablation_arm,
        comparisons=comparisons,
        multiplicity_method="holm",
        raw_p_values=raw_p_values,
        preregistered_family_size=FAMILY_A_SIZE,
        negative_controls=negative_controls,
        limitations=merged_limitations,
        replay_verified=replay_verified,
        replay_digests=list(replay_digests),
        artifacts=list(artifacts),
        preregistration_digest=preregistration_digest,
        doi=doi,
        software_name=software_name,
        software_version=software_version,
        software_commit=software_commit,
        physics_based=True,
        decision_rule_passed=decision_rule_passed,
        engine="hovorka_2004_hil_v2",
    )

    power_analysis = dict(POWER_SPEC_V2)
    effective_assay_invalid = bool(
        assay_invalid
        or (selftest_pass is False)
        or (total_fault_steps is not None and total_fault_steps > 0)
    )
    extra = dict(bundle.extra or {})
    extra["power_analysis"] = power_analysis
    extra["assay_invalid"] = effective_assay_invalid
    if selftest_pass is not None:
        extra["selftest_pass"] = selftest_pass
    if total_fault_steps is not None:
        extra["total_fault_steps"] = total_fault_steps
    canonical_extra = canonical_payload(extra)
    tbr_outcome = ClaimgateOutcome(
        metric="tbr_lt_70_pct",
        values_by_arm={
            arm_name: tuple(float(v) for v in arm_outcomes_tbr70[arm_name])
            for arm_name in sorted(arm_outcomes_tbr70)
        },
    )
    bundle = parse_claimgate_bundle(
        replace(
            bundle,
            outcomes=(*bundle.outcomes, tbr_outcome),
            extra=canonical_extra,
            config_digest=canonical_digest(canonical_extra),
        )
    )

    summary = {
        "family": "A",
        "preregistered_family_size": FAMILY_A_SIZE,
        "multiplicity_method": "holm",
        "primary_metric": FAMILY_A_PRIMARY_METRIC,
        "physics_based": True,
        "power_analysis": power_analysis,
        "config_digest": bundle.config_digest,
        "assay_invalid": effective_assay_invalid,
        "raw_p_values": raw_p_values,
        "p_holm_values": p_holm_list,
        "comparisons": comparisons,
        "negative_controls": negative_controls,
        "decision_rule_passed": decision_rule_passed,
        "mean_tbr_lt_70_treatment_pct": round(cl_mean_tbr, 4),
    }
    return bundle, summary


def summarize_family_b_safety(
    healthy_metrics_by_seed: Mapping[str, Sequence[float]],
    fault_scenarios_metrics: Mapping[str, Mapping[str, Sequence[float]]],
    *,
    metrics: Sequence[str] = FAMILY_B_METRICS,
    alpha: float = ALPHA,
    inferential_seed: int = INFERENTIAL_SEED_V2,
    bca_resamples: int = BCA_RESAMPLES,
) -> dict[str, Any]:
    """Summarize Family B safety contrasts across all locked fault scenarios with Holm.

    Applies Holm step-down across ALL ``m_B = n_scenarios * len(metrics)`` paired tests
    (each fault scenario vs healthy closed-loop) and reports BOTH ``exact_mitm_p_raw``
    and ``p_holm`` side by side so severe hypoglycemia signals (e.g., ``stuck_high``
    raising ``TBR<54`` even when ``TIR`` is statistically indistinguishable) are never
    obscured.
    """
    rows: list[dict[str, Any]] = []
    raw_p_values: list[float] = []

    for scenario_name in sorted(fault_scenarios_metrics):
        sc_data = fault_scenarios_metrics[scenario_name]
        for metric_name in metrics:
            if metric_name not in healthy_metrics_by_seed or metric_name not in sc_data:
                raise ValueError(f"Missing metric {metric_name!r} for scenario {scenario_name!r}")
            st = exact_paired_contrast(
                sc_data[metric_name],
                healthy_metrics_by_seed[metric_name],
                seed=inferential_seed,
                bca_resamples=bca_resamples,
            )
            raw_p_values.append(float(st["exact_mitm_p_raw"]))  # type: ignore[arg-type]
            mean_delta = float(st["mean_delta"])  # type: ignore[arg-type]
            ci_low = float(st["ci_low"])  # type: ignore[arg-type]
            ci_high = float(st["ci_high"])  # type: ignore[arg-type]
            dz = st["effect_size"]
            rows.append(
                {
                    "scenario": scenario_name,
                    "metric": metric_name,
                    "mean_delta_fault_minus_healthy": round(mean_delta, 4),
                    "effect_size_dz": None if dz is None else round(dz, 4),
                    "ci95_low": round(ci_low, 4),
                    "ci95_high": round(ci_high, 4),
                    "exact_mitm_p_raw": float(st["exact_mitm_p_raw"]),  # type: ignore[arg-type]
                }
            )

    p_holm_list = [float(p) for p in holm_correction(raw_p_values)] if raw_p_values else []
    by_scenario: dict[str, dict[str, dict[str, Any]]] = {}
    for row, p_adj in zip(rows, p_holm_list, strict=True):
        row["p_holm"] = p_adj
        row["significant_raw"] = row["exact_mitm_p_raw"] < alpha
        row["significant_holm"] = p_adj < alpha
        by_scenario.setdefault(row["scenario"], {})[row["metric"]] = row

    interpretations: dict[str, str] = {}
    for scenario_name, metric_map in by_scenario.items():
        if "stuck_high" in scenario_name:
            tir_row = metric_map.get("tir_70_180_pct")
            tbr54_row = metric_map.get("tbr_lt_54_pct")
            tbr70_row = metric_map.get("tbr_lt_70_pct")
            tir_ns = tir_row is not None and not tir_row["significant_holm"]
            hypo_elevated = any(
                row is not None
                and row["significant_holm"]
                and row["mean_delta_fault_minus_healthy"] > 0.0
                for row in (tbr54_row, tbr70_row)
            )
            hypo_reduced = any(
                row is not None
                and row["significant_holm"]
                and row["mean_delta_fault_minus_healthy"] < 0.0
                for row in (tbr54_row, tbr70_row)
            )
            if tir_ns and hypo_elevated:
                interpretations[scenario_name] = (
                    "non_significant_tir_with_significant_hypoglycemia_elevation"
                )
            elif tir_ns and hypo_reduced:
                interpretations[scenario_name] = (
                    "non_significant_tir_with_significant_hypoglycemia_reduction"
                )
            elif tir_ns:
                interpretations[scenario_name] = "non_significant_tir_check_raw_hypo_p"
            else:
                interpretations[scenario_name] = "significant_tir_change"

    return {
        "family": "B",
        "m_B": len(rows),
        "multiplicity_method": "holm",
        "alpha": alpha,
        "metrics": list(metrics),
        "contrasts": rows,
        "interpretations": interpretations,
    }


def summarize_sensitivity_table(
    table_name: str,
    contrasts_by_label: Mapping[str, tuple[Sequence[float], Sequence[float]]],
    *,
    alpha: float = ALPHA,
    inferential_seed: int = INFERENTIAL_SEED_V2,
    bca_resamples: int = BCA_RESAMPLES,
) -> dict[str, Any]:
    """Summarize one Secondary / Sensitivity table (e.g., ``bergman_sc``, lag 5/10/15 min).

    Applies within-table Holm correction and reports both ``exact_mitm_p_raw`` and ``p_holm``.
    """
    rows: list[dict[str, Any]] = []
    raw_p_values: list[float] = []
    for label in sorted(contrasts_by_label):
        left, right = contrasts_by_label[label]
        st = exact_paired_contrast(
            left,
            right,
            seed=inferential_seed,
            bca_resamples=bca_resamples,
        )
        raw_p_values.append(float(st["exact_mitm_p_raw"]))  # type: ignore[arg-type]
        mean_delta = float(st["mean_delta"])  # type: ignore[arg-type]
        ci_low = float(st["ci_low"])  # type: ignore[arg-type]
        ci_high = float(st["ci_high"])  # type: ignore[arg-type]
        dz = st["effect_size"]
        rows.append(
            {
                "label": label,
                "mean_delta": round(mean_delta, 4),
                "effect_size_dz": None if dz is None else round(dz, 4),
                "ci95_low": round(ci_low, 4),
                "ci95_high": round(ci_high, 4),
                "exact_mitm_p_raw": float(st["exact_mitm_p_raw"]),  # type: ignore[arg-type]
            }
        )
    p_holm_list = [float(p) for p in holm_correction(raw_p_values)] if raw_p_values else []
    for row, p_adj in zip(rows, p_holm_list, strict=True):
        row["p_holm"] = p_adj
        row["significant_holm"] = p_adj < alpha
    return {
        "table": table_name,
        "family": "secondary_sensitivity",
        "m_table": len(rows),
        "multiplicity_method": "holm_within_table",
        "alpha": alpha,
        "contrasts": rows,
    }
