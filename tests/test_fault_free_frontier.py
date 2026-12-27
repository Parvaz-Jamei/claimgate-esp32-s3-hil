"""Unit tests for analytical fault-free verification helpers.

Author: parvaz-jamie
"""

from __future__ import annotations

import itertools
import math

import pytest

from hil_study.fault_free_frontier import (
    STATUS_TAG,
    cusum_two_sided,
    effective_sample_size_ar1,
    effective_sample_size_cluster,
    evaluate_detectability_frontier,
    exact_mcnemar_test,
    exact_zero_numerator_upper,
    lag1_autocorrelation,
    rule_of_three_upper,
    vref_mismatch_budget,
)


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (3, 0.63160),
        (10, 0.25887),
        (30, 0.09503),
        (40, 0.07216),
        (59, 0.04951),
        (60, 0.04870),
        (100, 0.02951),
    ],
)
def test_exact_zero_numerator_upper_reference_values(n: int, expected: float) -> None:
    assert exact_zero_numerator_upper(n, alpha=0.05) == pytest.approx(expected, abs=1e-5)


def test_zero_numerator_and_rule_of_three_validation() -> None:
    assert rule_of_three_upper(3) == pytest.approx(1.0)
    assert rule_of_three_upper(60) == pytest.approx(0.05)
    assert rule_of_three_upper(100) == pytest.approx(0.03)
    with pytest.raises(ValueError):
        exact_zero_numerator_upper(0)
    with pytest.raises(TypeError):
        exact_zero_numerator_upper(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        exact_zero_numerator_upper(10, alpha=0.0)
    with pytest.raises(ValueError):
        exact_zero_numerator_upper(10, alpha=1.0)
    with pytest.raises(ValueError):
        rule_of_three_upper(0)


def test_effective_sample_size_ar1_and_cluster() -> None:
    assert effective_sample_size_ar1(40, 0.0) == pytest.approx(40.0)
    assert effective_sample_size_ar1(40, 0.5) == pytest.approx(40.0 * 0.5 / 1.5)
    # Negative autocorrelation is conservatively capped at n.
    assert effective_sample_size_ar1(40, -0.5) == pytest.approx(40.0)
    # Very high positive autocorrelation clamps lower bound to 1.0.
    assert effective_sample_size_ar1(10, 0.99) == pytest.approx(1.0)
    for bad_rho in (-1.0, 1.0, 1.2, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            effective_sample_size_ar1(20, bad_rho)

    assert effective_sample_size_cluster(3, 10, 0.0) == pytest.approx(30.0)
    assert effective_sample_size_cluster(3, 10, 0.2) == pytest.approx(30.0 / (1.0 + 9.0 * 0.2))
    assert effective_sample_size_cluster(3, 10, 1.0) == pytest.approx(3.0)
    with pytest.raises(ValueError):
        effective_sample_size_cluster(3, 10, -0.05)


def test_vref_mismatch_budget_physics_cases() -> None:
    # D=100% has exact 0.0 V PWM ripple; 50 ms nom & tau_max linearized bounds.
    b_50_nom = vref_mismatch_budget(
        3.23, vref_mv=3300, duty_pct=100.0, settle_ms=50.0, tau_ms=10.0, gain_err_frac=-0.0015
    )
    assert b_50_nom.status_tag == STATUS_TAG
    assert b_50_nom.pwm_ripple_vpp == 0.0
    assert b_50_nom.linear_wc_bound_pp == pytest.approx(3.1133, abs=0.01)
    assert not b_50_nom.false_alarm

    b_50_wc = vref_mismatch_budget(
        3.23,
        vref_mv=3300,
        duty_pct=100.0,
        settle_ms=50.0,
        tau_ms=11.11,
        r1_ohm=10_100.0,
        z_cm_ohm=4_800_000.0,
        gain_err_frac=-0.0015,
    )
    assert b_50_wc.linear_wc_bound_pp == pytest.approx(3.5935, abs=0.01)

    b_60_nom = vref_mismatch_budget(
        3.23, vref_mv=3300, duty_pct=100.0, settle_ms=60.0, tau_ms=10.0, gain_err_frac=-0.0015
    )
    b_60_wc = vref_mismatch_budget(
        3.23,
        vref_mv=3300,
        duty_pct=100.0,
        settle_ms=60.0,
        tau_ms=11.11,
        r1_ohm=10_100.0,
        z_cm_ohm=4_800_000.0,
        gain_err_frac=-0.0015,
    )
    assert 2.68 <= b_60_nom.linear_wc_bound_pp <= 2.71
    assert 2.92 <= b_60_wc.linear_wc_bound_pp <= 2.95

    # Opposite-rail trap: V_B1=3.23 V, vref=3370 mV -> 4.31 pp SS, 5.42 pp @ 50 ms tau_max (false alarm).
    b_trap_ss = vref_mismatch_budget(3.23, vref_mv=3370, duty_pct=100.0, settle_ms=10_000.0, tau_ms=10.0)
    assert abs(b_trap_ss.diff_raw_pp) == pytest.approx(4.3138, abs=0.01)
    b_trap_50 = vref_mismatch_budget(
        3.23,
        vref_mv=3370,
        duty_pct=100.0,
        settle_ms=50.0,
        tau_ms=11.11,
        r1_ohm=10_100.0,
        z_cm_ohm=4_800_000.0,
    )
    assert abs(b_trap_50.diff_raw_pp) == pytest.approx(5.4176, abs=0.01)
    assert b_trap_50.false_alarm

    b_trap_gl = vref_mismatch_budget(
        3.23,
        vref_mv=3370,
        duty_pct=100.0,
        settle_ms=50.0,
        tau_ms=11.11,
        r1_ohm=10_100.0,
        z_cm_ohm=4_800_000.0,
        gain_err_frac=-0.0015,
        offset_err_v=-0.0000625,
    )
    assert b_trap_gl.linear_wc_bound_pp == pytest.approx(5.6284, abs=0.02)

    # Rail clamping at D=100%, V_B1=3.37 V vs 3.30 V vref.
    b_clamp = vref_mismatch_budget(3.37, vref_mv=3300, duty_pct=100.0, settle_ms=10_000.0)
    assert b_clamp.raw_duty_pct == pytest.approx(101.9513, abs=0.01)
    assert b_clamp.clamped_duty_pct == 100.0
    assert b_clamp.diff_clamped_pp == 0.0

    # Interior rail bias at D=95%, V_B1=3.37 V -> +1.85 pp (cmd - meas = -1.85 pp).
    b_95 = vref_mismatch_budget(3.37, vref_mv=3300, duty_pct=95.0, settle_ms=10_000.0)
    assert b_95.diff_raw_pp == pytest.approx(1.8537, abs=0.01)
    assert (b_95.mdf_blind_low_pp, b_95.mdf_blind_high_pp) == (
        pytest.approx(-6.8537, abs=0.01),
        pytest.approx(3.1463, abs=0.01),
    )

    # Asymmetric steady-state MDF blind zones at 3.23 V.
    b_100_323 = vref_mismatch_budget(3.23, vref_mv=3300, duty_pct=100.0, settle_ms=10_000.0)
    assert (b_100_323.mdf_blind_low_pp, b_100_323.mdf_blind_high_pp) == (
        pytest.approx(-2.7159, abs=0.01),
        pytest.approx(7.2841, abs=0.01),
    )
    b_50_323 = vref_mismatch_budget(3.23, vref_mv=3300, duty_pct=50.0, settle_ms=10_000.0)
    assert b_50_323.pwm_ripple_vpp > 0.0
    assert (b_50_323.mdf_blind_low_pp, b_50_323.mdf_blind_high_pp) == (
        pytest.approx(-3.8580, abs=0.01),
        pytest.approx(6.1420, abs=0.01),
    )


def test_lag1_autocorrelation_and_cusum() -> None:
    assert lag1_autocorrelation([]) == 0.0
    assert lag1_autocorrelation([1.0]) == 0.0
    assert lag1_autocorrelation([2.0, 2.0, 2.0, 2.0]) == 0.0

    # Gradual 0.25 pp/step drift: CUSUM alarms before instantaneous |r| > 5.0 pp.
    drift = [0.25 * (i + 1) for i in range(25)]
    res = cusum_two_sided(drift, sigma0=0.05, k=0.5, h=5.0, sigma0_floor=0.25)
    assert res.status_tag == STATUS_TAG
    assert res.sigma0_effective == 0.25
    assert res.first_alarm_index is not None
    inst_first = next(i for i, r in enumerate(drift) if abs(r) > 5.0)
    assert res.first_alarm_index < inst_first
    assert res.ar1_warning is True
    assert res.rho1 > 0.5
    assert res.far_per_1000 == pytest.approx((len(res.alarm_indices) / len(drift)) * 1000.0)
    assert res.far_per_24h == pytest.approx((len(res.alarm_indices) / len(drift)) * 288.0)


def test_exact_mcnemar_test_cases() -> None:
    r1 = exact_mcnemar_test(5, 10, 0, 5)
    assert r1.p_value == pytest.approx(2.0 / 1024.0, rel=1e-12)
    assert r1.haldane_anscombe_applied is True
    assert r1.odds_ratio == pytest.approx(10.5 / 0.5)

    r2 = exact_mcnemar_test(10, 6, 3, 10)
    assert r2.haldane_anscombe_applied is False
    assert r2.odds_ratio == pytest.approx(2.0)
    assert 0.0 < r2.p_value <= 1.0

    r3 = exact_mcnemar_test(10, 0, 0, 10)
    assert r3.p_value == 1.0
    assert r3.haldane_anscombe_applied is True
    assert r3.odds_ratio == pytest.approx(1.0)


def test_evaluate_detectability_frontier_monotonic_and_analytic() -> None:
    deltas = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    sigma = 0.25
    bias = -2.0
    tol = 5.0
    f = evaluate_detectability_frontier(deltas, tol_pp=tol, bias_pp=bias, noise_sigma_pp=sigma, target_pod=0.90)
    assert f.status_tag == STATUS_TAG
    assert f.blind_band_pp == pytest.approx((-3.0, 7.0))
    # Monotonically non-decreasing across positive fault magnitudes above |bias| = 2.0.
    upper_slice = f.pod_at_delta[2:]
    assert all(b >= a for a, b in itertools.pairwise(upper_slice))
    # Analytical MDF_90 = (tol - bias) + Phi^{-1}(0.90) * sigma = 7.0 + 1.2816 * 0.25 = 7.3204.
    assert f.mdf_90_pp == 8.0

    fine = [7.0 + 0.01 * i for i in range(60)]
    f_fine = evaluate_detectability_frontier(fine, tol_pp=tol, bias_pp=bias, noise_sigma_pp=sigma, target_pod=0.90)
    expected_mdf = (tol - bias) + 1.2815515655 * sigma
    assert f_fine.mdf_90_pp == pytest.approx(expected_mdf, abs=0.02)

    # Zero-noise limit matches sharp step threshold.
    f_det = evaluate_detectability_frontier([4.9, 5.0, 5.1], tol_pp=5.0, bias_pp=0.0, noise_sigma_pp=0.0)
    assert f_det.pod_at_delta == (0.0, 0.0, 1.0)
    assert f_det.mdf_90_pp == 5.1
    assert not math.isnan(f_det.pod_at_delta[0])
