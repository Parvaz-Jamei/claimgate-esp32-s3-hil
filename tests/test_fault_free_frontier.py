"""Unit tests for analytical fault-free verification helpers.

Author: parvaz-jamie
"""

from __future__ import annotations

import itertools
import math
import random

import pytest

from hil_study.fault_free_frontier import (
    STATUS_TAG,
    anytime_valid_zero_failure_upper,
    cusum_two_sided,
    effective_sample_size_ar1,
    effective_sample_size_cluster,
    evaluate_detectability_frontier,
    exact_mcnemar_test,
    exact_zero_numerator_upper,
    exact_zero_numerator_upper_eff,
    lag1_autocorr_marriott_pope,
    lag1_autocorrelation,
    rule_of_three_upper,
    vref_mismatch_budget,
    wilks_zero_violation_content,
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


def test_zero_numerator_high_n_and_effective_n() -> None:
    u_16 = exact_zero_numerator_upper(10**16, alpha=0.05)
    assert u_16 == pytest.approx(2.995732273553991e-16, rel=1e-9)
    u_17 = exact_zero_numerator_upper(10**17, alpha=0.05)
    assert u_17 > 0.0
    assert u_17 == pytest.approx(2.995732273553991e-17, rel=1e-9)

    assert exact_zero_numerator_upper_eff(20.5, alpha=0.05) == pytest.approx(
        -math.expm1(math.log(0.05) / 20.5), rel=1e-12
    )
    assert exact_zero_numerator_upper_eff(59.0, alpha=0.05) == pytest.approx(
        exact_zero_numerator_upper(59, alpha=0.05), rel=1e-12
    )
    for bad_neff in (0.0, 0.5, -3.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            exact_zero_numerator_upper_eff(bad_neff)


def test_anytime_valid_zero_failure_and_wilks() -> None:
    # Closed-form uniform Beta(1, 1) mixture martingale: 1 - (alpha / (n + 1))^(1/n).
    for n in (1, 3, 10, 40, 100):
        u_av = anytime_valid_zero_failure_upper(n, alpha=0.05)
        expected = -math.expm1(math.log(0.05 / float(n + 1)) / float(n))
        assert u_av == pytest.approx(expected, rel=1e-12)
        assert u_av > exact_zero_numerator_upper(n, alpha=0.05)

    # Seeded Monte Carlo Ville maximal-inequality checks: P(exists t <= 50 : u_t < p) <= alpha.
    rng = random.Random(20261227)
    alpha = 0.05
    horizon = 50
    bounds = [anytime_valid_zero_failure_upper(t, alpha=alpha) for t in range(1, horizon + 1)]
    n_paths = 10_000
    for true_p in (0.10, 0.15):
        violations = 0
        for _ in range(n_paths):
            for t in range(horizon):
                if rng.random() < true_p:
                    break
                if bounds[t] < true_p:
                    violations += 1
                    break
        assert (violations / float(n_paths)) <= alpha
    # At p=0.15, u_t crosses below p at t=42 (u_42=0.14861), so the bound check is non-vacuous.
    assert bounds[41] < 0.15
    assert bounds[40] >= 0.15

    # Input validation for anytime-valid bound.
    with pytest.raises(ValueError):
        anytime_valid_zero_failure_upper(0)
    with pytest.raises(ValueError):
        anytime_valid_zero_failure_upper(10, prior_a=0.0)
    with pytest.raises(ValueError):
        anytime_valid_zero_failure_upper(10, prior_b=-1.0)

    # Wilks (1941) distribution-free content equals 1 - exact Clopper-Pearson upper bound.
    assert wilks_zero_violation_content(59, 0.95) == pytest.approx(0.95049, abs=1e-5)
    assert wilks_zero_violation_content(59, 0.95) == pytest.approx(
        1.0 - exact_zero_numerator_upper(59, alpha=0.05), rel=1e-12
    )
    with pytest.raises(ValueError):
        wilks_zero_violation_content(10, 1.0)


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
    assert abs(b_50_nom.diff_raw_pp) <= b_50_nom.linear_wc_bound_pp
    assert b_50_nom.linear_wc_bound_pp == pytest.approx(3.0955, abs=0.01)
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
    assert abs(b_50_wc.diff_raw_pp) <= b_50_wc.linear_wc_bound_pp
    assert b_50_wc.linear_wc_bound_pp == pytest.approx(3.5658, abs=0.01)

    b_50_wc_ng = vref_mismatch_budget(
        3.23,
        vref_mv=3300,
        duty_pct=100.0,
        settle_ms=50.0,
        tau_ms=11.11,
        r1_ohm=10_100.0,
        z_cm_ohm=4_800_000.0,
    )
    assert abs(b_50_wc_ng.diff_raw_pp) == pytest.approx(3.4113, abs=0.01)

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
    assert 2.67 <= b_60_nom.linear_wc_bound_pp <= 2.69
    assert 2.91 <= b_60_wc.linear_wc_bound_pp <= 2.93
    assert abs(b_60_wc.diff_raw_pp) <= b_60_wc.linear_wc_bound_pp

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

    # No 0.5 LSB double-count in offset_err_v (linear_wc_bound_pp already adds 0.5 * lsb / vref_v).
    # Coarser duty_frac-weighted formula gave 5.6265 -> 5.63 pp; tightened envelope gives 5.5732 pp.
    b_trap_gl = vref_mismatch_budget(
        3.23,
        vref_mv=3370,
        duty_pct=100.0,
        settle_ms=50.0,
        tau_ms=11.11,
        r1_ohm=10_100.0,
        z_cm_ohm=4_800_000.0,
        gain_err_frac=-0.0015,
        offset_err_v=0.0,
    )
    assert abs(b_trap_gl.diff_raw_pp) == pytest.approx(5.5595, abs=0.01)
    assert abs(b_trap_gl.diff_raw_pp) <= b_trap_gl.linear_wc_bound_pp
    assert b_trap_gl.linear_wc_bound_pp == pytest.approx(5.5732, abs=0.01)

    # Discharging from v0=3.3 V to D=0% and V_B1=3.37 V > vref=3300 mV both obey bound strictly.
    b_discharge = vref_mismatch_budget(
        3.23, vref_mv=3300, duty_pct=0.0, settle_ms=50.0, tau_ms=10.0, v0_v=3.3, gain_err_frac=0.0015
    )
    assert abs(b_discharge.diff_raw_pp) == pytest.approx(0.6748, abs=0.01)
    assert abs(b_discharge.diff_raw_pp) <= b_discharge.linear_wc_bound_pp

    b_high_rail = vref_mismatch_budget(
        3.37, vref_mv=3300, duty_pct=100.0, settle_ms=50.0, tau_ms=10.0, gain_err_frac=0.0015
    )
    assert abs(b_high_rail.diff_raw_pp) <= b_high_rail.linear_wc_bound_pp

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


def test_lag1_autocorrelation_marriott_pope_and_cusum() -> None:
    assert lag1_autocorrelation([]) == 0.0
    assert lag1_autocorrelation([1.0]) == 0.0
    assert lag1_autocorrelation([2.0, 2.0, 2.0, 2.0]) == 0.0

    # Marriott-Pope bias correction raises downward-biased short-series AR(1) estimates.
    short_ar1 = [1.0, 0.8, 0.6, 0.4, 0.2, 0.0, -0.2, -0.4]
    r1_biased = lag1_autocorrelation(short_ar1)
    r1_mp = lag1_autocorr_marriott_pope(short_ar1)
    expected_mp = max(-1.0 + 1e-9, min(1.0 - 1e-9, (8.0 * r1_biased + 1.0) / 5.0))
    assert r1_mp == pytest.approx(expected_mp, rel=1e-12)
    assert r1_mp > r1_biased
    with pytest.raises(ValueError):
        lag1_autocorr_marriott_pope([1.0, 2.0, 3.0])

    # Gradual 0.25 pp/step drift: CUSUM alarms before instantaneous |r| > 5.0 pp and flags linear trend.
    drift = [0.25 * (i + 1) for i in range(25)]
    res = cusum_two_sided(drift, sigma0=0.05, k=0.5, h=5.0, sigma0_floor=0.25)
    assert res.status_tag == STATUS_TAG
    assert res.sigma0_effective == 0.25
    assert res.reset_on_alarm is True
    assert res.first_alarm_index is not None
    inst_first = next(i for i, r in enumerate(drift) if abs(r) > 5.0)
    assert res.first_alarm_index < inst_first
    assert res.rho1 > 0.5
    assert res.linear_trend_warning is True
    assert res.linear_trend_r2 == pytest.approx(1.0, abs=1e-12)
    assert res.rho1_detrended == pytest.approx(0.0, abs=1e-12)
    assert res.ar1_warning is False
    assert res.episode_far_per_1000 == pytest.approx(res.far_per_1000)
    assert res.episode_far_per_1000 == pytest.approx(res.step_exceedance_per_1000)
    assert res.far_per_24h == pytest.approx((len(res.episode_start_indices) / len(drift)) * 288.0)

    # Without reset, sustained drift counts 1 episode onset vs multiple step exceedances.
    res_no_reset = cusum_two_sided(drift, sigma0=0.25, k=0.5, h=5.0, reset_on_alarm=False)
    assert len(res_no_reset.episode_start_indices) == 1
    assert len(res_no_reset.alarm_indices) > 1
    assert res_no_reset.step_exceedance_per_1000 > res_no_reset.episode_far_per_1000

    # Seeded i.i.d. N(0, 1) check verifies reset_on_alarm=True matches theoretical ARL_0 ~ 465-500.
    rng = random.Random(195405)
    iid = [rng.gauss(0.0, 1.0) for _ in range(40_000)]
    res_iid = cusum_two_sided(iid, sigma0=1.0, k=0.5, h=5.0, reset_on_alarm=True)
    assert 1.5 <= res_iid.episode_far_per_1000 <= 2.6
    assert res_iid.linear_trend_warning is False
    assert res_iid.ar1_warning is False

    # clean_mask excludes fault tail from FAR calculation and returns nan when empty.
    mask = [True] * 2 + [False] * (len(drift) - 2)
    res_masked = cusum_two_sided(drift, sigma0=0.25, k=0.5, h=5.0, clean_mask=mask)
    assert res_masked.clean_step_count == 2
    assert res_masked.episode_far_per_1000 == 0.0
    res_empty_clean = cusum_two_sided(drift, sigma0=0.25, k=0.5, h=5.0, clean_mask=[False] * len(drift))
    assert math.isnan(res_empty_clean.episode_far_per_1000)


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

    # Large discordant counts (b + c >= 1029) must not overflow or collapse to 0.0.
    r_sym = exact_mcnemar_test(0, 514, 515, 0)
    assert math.isfinite(r_sym.p_value)
    assert r_sym.p_value == pytest.approx(1.0, abs=1e-9)

    r_big = exact_mcnemar_test(0, 1000, 100, 0)
    n_disc = 1100
    ln_n = math.lgamma(n_disc + 1)
    n_ln2 = n_disc * math.log(2.0)
    log_terms = [ln_n - math.lgamma(i + 1) - math.lgamma(n_disc - i + 1) - n_ln2 for i in range(101)]
    lm = max(log_terms)
    expected_p = 2.0 * math.exp(lm + math.log(math.fsum(math.exp(lt - lm) for lt in log_terms)))
    assert math.isfinite(r_big.p_value)
    assert r_big.p_value > 0.0
    assert r_big.p_value == pytest.approx(expected_p, rel=1e-12)


def test_evaluate_detectability_frontier_monotonic_and_analytic() -> None:
    deltas = [-10.0, -5.0, -4.0, -3.5, -3.0, -2.0, 0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    sigma = 0.25
    bias = -2.0
    tol = 5.0
    f = evaluate_detectability_frontier(deltas, tol_pp=tol, bias_pp=bias, noise_sigma_pp=sigma, target_pod=0.90)
    assert f.status_tag == STATUS_TAG
    assert f.blind_band_pp == pytest.approx((-3.0, 7.0))
    assert f.high_far_warning is False
    assert f.far_at_zero < 1e-12
    # Monotonically non-decreasing across positive fault magnitudes above |bias| = 2.0.
    zero_idx = deltas.index(0.0)
    upper_slice = f.pod_at_delta[zero_idx + 2 :]
    assert all(b >= a for a, b in itertools.pairwise(upper_slice))
    # Analytical plug-in a_90: positive = (5 - (-2)) + 1.2816*0.25 = 7.3204; negative = -3.3204.
    assert f.mdf_90_pp == 8.0
    assert f.mdf_90_pos_pp == 8.0
    assert f.mdf_90_neg_pp == -3.5

    fine = [7.0 + 0.01 * i for i in range(60)]
    f_fine = evaluate_detectability_frontier(fine, tol_pp=tol, bias_pp=bias, noise_sigma_pp=sigma, target_pod=0.90)
    expected_mdf = (tol - bias) + 1.2815515655 * sigma
    assert f_fine.mdf_90_pp == pytest.approx(expected_mdf, abs=0.02)

    # High FAR at delta=0 suppresses MDF reporting.
    f_high_far = evaluate_detectability_frontier(
        [-10.0, 0.0, 10.0], tol_pp=5.0, bias_pp=6.0, noise_sigma_pp=0.25, target_pod=0.90
    )
    assert f_high_far.high_far_warning is True
    assert f_high_far.far_at_zero >= 0.90
    assert f_high_far.mdf_90_pp is None
    assert f_high_far.mdf_90_pos_pp is None
    assert f_high_far.mdf_90_neg_pp is None

    # Physical [0, 100] actuator clamping at D=100% masks positive faults completely.
    f_clamped = evaluate_detectability_frontier(
        [-10.0, -6.0, -5.0, 0.0, 6.0, 10.0],
        tol_pp=5.0,
        bias_pp=0.0,
        noise_sigma_pp=0.25,
        target_pod=0.90,
        duty_cmd_pct=100.0,
        clamp_duty_bounds=(0.0, 100.0),
    )
    assert f_clamped.mdf_90_pos_pp is None
    assert f_clamped.mdf_90_pp is None
    assert f_clamped.mdf_90_neg_pp == -6.0
    assert f_clamped.pod_at_delta[-1] == 0.0

    # Zero-noise limit matches sharp step threshold.
    f_det = evaluate_detectability_frontier([4.9, 5.0, 5.1], tol_pp=5.0, bias_pp=0.0, noise_sigma_pp=0.0)
    assert f_det.pod_at_delta == (0.0, 0.0, 1.0)
    assert f_det.mdf_90_pp == 5.1
    assert not math.isnan(f_det.pod_at_delta[0])
