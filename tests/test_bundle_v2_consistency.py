"""Unit tests for Family A/B ClaimGate bundle v2 parity and transport abstraction.

Scientific background:
Prospective multi-arm HIL evaluation separates confirmatory efficacy (Family A,
m_A=3 Holm-corrected paired exact sign-flip tests on true plasma glucose TIR:
closed-loop vs fixed basal, shuffled glucose, and hardware iso-dose) from safety
fault contrasts (Family B, dual-reporting raw exact meet-in-the-middle p and
Holm-adjusted p so severe hypoglycemia signals under stuck-high faults are never
masked by non-significant TIR changes).
"""

from __future__ import annotations

import math

import pytest

from hil_study._platform import ensure_codontrace_importable
from hil_study.build_bundle_v2 import (
    FAMILY_A_SIZE,
    build_bundle_v2,
    exact_paired_contrast,
    summarize_family_b_safety,
    summarize_sensitivity_table,
)
from hil_study.transport_interface import (
    AnalogCalibration,
    BoardIdentity,
    DualBoardProvenance,
    HardwareNotAttachedError,
    Mcp4725DacAds1115Transport,
    PwmRcAds1115Transport,
    build_iso_dose_schedule,
    create_transport,
)

ensure_codontrace_importable()

from codontrace.claimgate import audit_bundle
from codontrace.genesis.canonical import canonical_digest, canonical_payload


def _sample_mcu_provenance() -> dict[str, object]:
    return {
        "mcu_arch": "esp32s3",
        "board_id": "esp32s3-cam-n16r8-prep",
        "flash_bytes": 16 * 1024 * 1024,
        "psram_bytes": 8 * 1024 * 1024,
        "firmware_sha256": "a" * 64,
        "reset_reason": "POWERON",
        "cpu_mhz": 240.0,
        "transport_mode": "pwm_rc_ads1115",
        "loopback_mode": True,
        "capture_metric_name": "duty_err_pct",
        "capture_error": 0.12,
        "median_latency_us": 18.0,
        "p99_latency_us": 32.0,
    }


def test_bundle_v2_family_a_exact_parity_and_physics_based() -> None:
    """Verify Family A (m_A=3, n=40) parity, power_analysis, config_digest, and outcomes."""
    n = 40
    seeds = list(range(2001, 2001 + n))
    cl = [88.0 + (i % 5) for i in range(n)]
    fb = [52.0 + (i % 4) for i in range(n)]
    sh = [60.0 + (i % 6) for i in range(n)]
    iso = [72.0 + (i % 3) for i in range(n)]

    tbr_cl = [1.0 + 0.1 * (i % 3) for i in range(n)]
    tbr_sh = [14.0 + 0.5 * (i % 4) for i in range(n)]

    bundle, summary = build_bundle_v2(
        seeds=seeds,
        arm_outcomes_tir={
            "closed_loop_pd_iob": cl,
            "fixed_basal": fb,
            "shuffled_glucose": sh,
            "iso_dose": iso,
        },
        arm_outcomes_tbr70={
            "closed_loop_pd_iob": tbr_cl,
            "fixed_basal": [0.5] * n,
            "shuffled_glucose": tbr_sh,
            "iso_dose": [3.0] * n,
        },
        mcu_provenance=_sample_mcu_provenance(),
        preregistration_digest="b" * 64,
        replay_verified=True,
        replay_digests=("c" * 64,),
        artifacts=({"path": "STUDY_PLAN_v2.md", "sha256": "d" * 64},),
        bca_resamples=1000,
    )

    assert summary["preregistered_family_size"] == FAMILY_A_SIZE == 3
    assert summary["multiplicity_method"] == "holm"
    assert summary["physics_based"] is True
    assert bundle.extra["physics_based"] is True
    assert bundle.extra["preregistered_family_size"] == 3
    assert bundle.extra["multiplicity_method"] == "holm"
    assert "power_analysis" in bundle.extra
    assert bundle.extra["power_analysis"]["alpha"] == pytest.approx(0.05 / 3)
    assert bundle.config_digest == canonical_digest(canonical_payload(dict(bundle.extra)))
    assert any(out.metric == "tbr_lt_70_pct" for out in bundle.outcomes)
    assert list(bundle.extra["raw_p_values"]) == summary["raw_p_values"]
    assert len(bundle.comparisons) == 3
    for comp, expected_p in zip(bundle.comparisons, summary["p_holm_values"], strict=True):
        assert math.isclose(comp.p, expected_p, abs_tol=1e-12)
        assert comp.correction == "holm"
        assert comp.test == "paired_sign_flip_bca"

    rep = audit_bundle(bundle)
    assert rep.achieved_level == 4
    assert "approximate_or_unverified_test_label" not in rep.warnings
    assert "p_below_exact_sign_flip_floor" not in rep.warnings


def test_bundle_v2_underpowered_n20_caps_at_grade_3() -> None:
    """Verify n=20 with Bonferroni step-1 alpha=0.05/3 caps at Grade 3 (power=0.453)."""
    n = 20
    seeds = list(range(2001, 2001 + n))
    bundle, _ = build_bundle_v2(
        seeds=seeds,
        arm_outcomes_tir={
            "closed_loop_pd_iob": [88.0 + (i % 5) for i in range(n)],
            "fixed_basal": [52.0 + (i % 4) for i in range(n)],
            "shuffled_glucose": [60.0 + (i % 6) for i in range(n)],
            "iso_dose": [72.0 + (i % 3) for i in range(n)],
        },
        arm_outcomes_tbr70={
            "closed_loop_pd_iob": [1.0 + 0.1 * (i % 3) for i in range(n)],
            "fixed_basal": [0.5] * n,
            "shuffled_glucose": [14.0 + 0.5 * (i % 4) for i in range(n)],
            "iso_dose": [3.0] * n,
        },
        mcu_provenance=_sample_mcu_provenance(),
        preregistration_digest="b" * 64,
        replay_verified=True,
        replay_digests=("c" * 64,),
        artifacts=({"path": "STUDY_PLAN_v2.md", "sha256": "d" * 64},),
        bca_resamples=500,
    )
    rep = audit_bundle(bundle)
    assert rep.achieved_level == 3
    assert "underpowered_for_declared_effect" in rep.warnings


def test_bundle_v2_constant_nonzero_delta_and_missing_tbr_validation() -> None:
    """Verify s_delta==0, mean_delta>0 returns effect_size=None instead of 0.0.

    Note on ClaimGate auditor behavior: when ``effect_size`` is ``None``,
    ``auditor._comparison_errors`` skips ``paired_dz_mismatch`` while
    ``_comparison_has_difference`` and ``_ci_excludes_zero`` both fail closed
    on a missing effect size and degenerate ``[mean, mean]`` interval, so
    Family A stays capped at Grade 1 even when ``decision_rule_passed`` is True.
    """
    n = 16
    st = exact_paired_contrast([10.0] * n, [5.0] * n)
    assert st["mean_delta"] == 5.0
    assert st["sd_delta"] == 0.0
    assert st["effect_size"] is None
    assert st["ci_low"] == 5.0
    assert st["ci_high"] == 5.0
    assert st["exact_mitm_p_raw"] is not None and st["exact_mitm_p_raw"] < 0.001

    bundle, summary = build_bundle_v2(
        seeds=list(range(2001, 2001 + n)),
        arm_outcomes_tir={
            "closed_loop_pd_iob": [88.0] * n,
            "fixed_basal": [52.0] * n,
            "shuffled_glucose": [60.0] * n,
            "iso_dose": [72.0] * n,
        },
        arm_outcomes_tbr70={
            "closed_loop_pd_iob": [1.0] * n,
            "fixed_basal": [0.5] * n,
            "shuffled_glucose": [14.0] * n,
            "iso_dose": [3.0] * n,
        },
        mcu_provenance=_sample_mcu_provenance(),
        preregistration_digest="b" * 64,
        replay_verified=True,
        replay_digests=("c" * 64,),
        artifacts=({"path": "STUDY_PLAN_v2.md", "sha256": "d" * 64},),
        bca_resamples=200,
    )
    assert summary["decision_rule_passed"] is True
    assert all(comp.effect_size is None for comp in bundle.comparisons)
    rep = audit_bundle(bundle)
    assert rep.achieved_level == 1
    assert "paired_dz_mismatch" not in rep.warnings

    with pytest.raises(ValueError, match="arm_outcomes_tbr70"):
        build_bundle_v2(
            seeds=list(range(2001, 2001 + n)),
            arm_outcomes_tir={
                "closed_loop_pd_iob": [88.0 + (i % 3) for i in range(n)],
                "fixed_basal": [52.0 + (i % 3) for i in range(n)],
                "shuffled_glucose": [60.0 + (i % 3) for i in range(n)],
                "iso_dose": [72.0 + (i % 3) for i in range(n)],
            },
            arm_outcomes_tbr70={"closed_loop_pd_iob": [1.0] * n},
            mcu_provenance=_sample_mcu_provenance(),
            preregistration_digest="b" * 64,
            replay_verified=True,
            replay_digests=("c" * 64,),
            artifacts=({"path": "STUDY_PLAN_v2.md", "sha256": "d" * 64},),
            bca_resamples=200,
        )


def test_family_b_dual_reporting_and_honest_stuck_high_flag() -> None:
    """Verify Family B reports raw exact MITM p and Holm p side by side for stuck_high."""
    n = 16
    healthy = {
        "tbr_lt_54_pct": [0.2] * n,
        "tbr_lt_70_pct": [1.5] * n,
        "tir_70_180_pct": [85.0 + (i % 3) for i in range(n)],
    }
    # stuck_high keeps TIR nearly indistinguishable while strongly elevating TBR<54.
    stuck_high = {
        "tbr_lt_54_pct": [12.0 + 0.3 * (i % 4) for i in range(n)],
        "tbr_lt_70_pct": [22.0 + 0.4 * (i % 4) for i in range(n)],
        "tir_70_180_pct": [85.0 + (i % 3) for i in range(n)],
    }
    res = summarize_family_b_safety(
        healthy,
        {"midday_stuck_high": stuck_high},
        bca_resamples=500,
    )
    assert res["m_B"] == 3
    assert all("exact_mitm_p_raw" in row and "p_holm" in row for row in res["contrasts"])
    assert (
        res["interpretations"]["midday_stuck_high"]
        == "non_significant_tir_with_significant_hypoglycemia_elevation"
    )

    # Significant hypoglycemia reduction must NOT be labeled elevation.
    healthy_hi = {
        "tbr_lt_54_pct": [10.0 + 0.2 * (i % 4) for i in range(n)],
        "tbr_lt_70_pct": [20.0 + 0.3 * (i % 4) for i in range(n)],
        "tir_70_180_pct": [85.0 + (i % 3) for i in range(n)],
    }
    reduced = {
        "tbr_lt_54_pct": [0.5] * n,
        "tbr_lt_70_pct": [2.0] * n,
        "tir_70_180_pct": [85.0 + (i % 3) for i in range(n)],
    }
    res_red = summarize_family_b_safety(
        healthy_hi,
        {"midday_stuck_high_reduced": reduced},
        bca_resamples=500,
    )
    assert (
        res_red["interpretations"]["midday_stuck_high_reduced"]
        == "non_significant_tir_with_significant_hypoglycemia_reduction"
    )

    sens = summarize_sensitivity_table(
        "cgm_lag_sensitivity",
        {"lag_5_vs_15": ([85.0 + i for i in range(n)], [78.0 + i for i in range(n)])},
        bca_resamples=500,
    )
    assert sens["m_table"] == 1
    assert "exact_mitm_p_raw" in sens["contrasts"][0]
    assert "p_holm" in sens["contrasts"][0]


def test_transport_interface_pluggability_and_fail_closed() -> None:
    """Verify dual-board transports enforce edge capture, DAC calibration, and NOT_RUN honesty."""
    b1 = BoardIdentity("controller_board1", "fc:01:2c:d2:2d:98", "1" * 64, port="COM14")
    b2 = BoardIdentity("monitor_plant_board2", "fc:01:2c:d2:2d:99", "2" * 64, port="COM15")

    # pwm_rc_ads1115 MUST keep parallel digital edge capture enabled for mode=3 glitches.
    with pytest.raises(ValueError, match="edge_capture_enabled"):
        DualBoardProvenance(
            transport_mode="pwm_rc_ads1115",
            replicate_id="rep1",
            board1=b1,
            board2=b2,
            calibration=AnalogCalibration(rc_tau_ms=10.0),
            edge_capture_enabled=False,
        )

    prov_rc = DualBoardProvenance(
        transport_mode="pwm_rc_ads1115",
        replicate_id="rep1",
        board1=b1,
        board2=b2,
        calibration=AnalogCalibration(rc_tau_ms=10.0),
        edge_capture_enabled=True,
    )
    t_rc = create_transport(prov_rc)
    assert isinstance(t_rc, PwmRcAds1115Transport)
    assert t_rc.detect_edge_channel_freq_fault(500.0) is True
    assert t_rc.detect_edge_channel_freq_fault(1000.0) is False
    assert t_rc.detect_edge_channel_freq_fault(0.0, is_rail=True) is False
    assert t_rc.detect_edge_channel_freq_fault(0.0, is_rail=False) is True
    assert t_rc.detect_edge_channel_freq_fault(float("nan")) is True
    assert t_rc.detect_edge_channel_freq_fault(float("inf")) is True
    assert t_rc.detect_edge_channel_freq_fault(-1.0) is True
    assert t_rc.hello()["status"] == "NOT_RUN"
    with pytest.raises(HardwareNotAttachedError):
        t_rc.reset()

    prov_dac = DualBoardProvenance(
        transport_mode="mcp4725_dac_ads1115",
        replicate_id="rep1",
        board1=b1,
        board2=b2,
        calibration=AnalogCalibration(dac_bits=12, vref_v=3.3),
    )
    t_dac = create_transport(prov_dac)
    assert isinstance(t_dac, Mcp4725DacAds1115Transport)
    assert t_dac.dac_code_from_u(60.0, 120.0) == 2048
    assert build_iso_dose_schedule([5.0, 12.5, 0.0]) == (5.0, 12.5, 0.0)
