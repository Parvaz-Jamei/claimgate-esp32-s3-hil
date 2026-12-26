"""Unit tests for the decoupled CGM sensor error model.

Scientific background:
Continuous glucose monitors sample interstitial fluid rather than arterial plasma,
introducing physiological transport lag (5-15 min), temporally correlated AR(1)
sensor noise and drift (Breton & Kovatchev, 2008; Facchinetti et al., 2014),
telemetry dropouts, and pressure-induced sensor attenuation (PISA) compression lows
(Baysal et al., 2014, J. Diabetes Sci. Technol. 8(6):1091-1096, PMID 25316716).
"""

from __future__ import annotations

import itertools
import math

import pytest

from hil_study.cgm_model import (
    LAG_SENSITIVITY_GRID_MIN,
    CGMConfig,
    CGMSensorModel,
    DropoutWindow,
    PisaEvent,
    apply_cgm_to_trace,
    split_cgm_and_true,
)


def test_interstitial_lag_grid_delays_step_change() -> None:
    """Verify larger tau_ig_min values across (5, 10, 15) min slow interstitial rise."""
    step_trace = [100.0] * 5 + [200.0] * 15
    responses: dict[float, float] = {}
    for tau in LAG_SENSITIVITY_GRID_MIN:
        cfg = CGMConfig(tau_ig_min=tau, ar1_phi=0.0, noise_sigma_mg_dl=0.0, clamp_output=False)
        samples = apply_cgm_to_trace(step_trace, cfg, seed=42)
        # Interstitial glucose 1 step after jump (k=6): smaller tau approaches 200 faster.
        responses[tau] = samples[6].g_ig_mg_dl
    assert responses[5.0] > responses[10.0] > responses[15.0] > 100.0
    assert responses[5.0] < 200.0

    with pytest.raises(ValueError, match="tau_ig_min"):
        CGMConfig(tau_ig_min=20.0)


def test_ar1_noise_temporal_autocorrelation_and_drift() -> None:
    """Verify AR(1) noise exhibits positive lag-1 autocorrelation and linear drift."""
    cfg = CGMConfig(
        tau_ig_min=5.0,
        ar1_phi=0.8,
        noise_sigma_mg_dl=5.0,
        calibration_offset_mg_dl=4.0,
        drift_mg_dl_per_hour=1.0,
        clamp_output=False,
    )
    samples = apply_cgm_to_trace([120.0] * 600, cfg, seed=1234)
    noises = [s.noise_mg_dl for s in samples]
    num = sum(a * b for a, b in itertools.pairwise(noises))
    den = sum(a * a for a in noises[:-1])
    rho1 = num / den
    assert 0.65 < rho1 < 0.92, f"Expected AR(1) lag-1 autocorrelation ~0.8, got {rho1:.3f}"
    # Check calibration offset + linear drift at k=120 (10 hours -> 4 + 10 = 14 mg/dL).
    assert math.isclose(samples[120].drift_mg_dl, 14.0, abs_tol=1e-9)


def test_dropout_returns_none_and_holds_last_valid_value() -> None:
    """Verify missing CGM packets yield None while held fallback preserves last valid read."""
    cfg = CGMConfig(
        tau_ig_min=5.0,
        ar1_phi=0.0,
        noise_sigma_mg_dl=0.0,
        dropout_windows=(DropoutWindow(start_step=3, end_step=6),),
    )
    samples = apply_cgm_to_trace([100.0, 110.0, 120.0, 150.0, 160.0, 170.0, 130.0], cfg, seed=1)
    g_true, g_cgm, g_held = split_cgm_and_true(samples)
    assert g_true[3:6] == [150.0, 160.0, 170.0]
    assert g_cgm[3:6] == [None, None, None]
    # Controller held fallback keeps last valid CGM reading from step 2.
    assert g_held[3] == pytest.approx(g_held[2])
    assert g_held[4] == pytest.approx(g_held[2])
    assert g_held[5] == pytest.approx(g_held[2])
    assert g_cgm[6] is not None


def test_pisa_compression_low_matches_rapid_drop_and_recovery() -> None:
    """Verify PISA compression attenuation drops sharply and recovers while G_true stays flat.

    Modeled per Baysal et al. (2014, J. Diabetes Sci. Technol. 8(6):1091-1096, PMID 25316716):
    true plasma glucose remains euglycemic while CGM exhibits a sharp temporary dip.
    """
    event = PisaEvent(start_step=10, duration_steps=6, depth_mg_dl=50.0, onset_tau_steps=0.8, recovery_tau_steps=1.5)
    cfg = CGMConfig(tau_ig_min=5.0, ar1_phi=0.0, noise_sigma_mg_dl=0.0, pisa_events=(event,))
    sensor = CGMSensorModel(config=cfg, seed=7)
    samples = [sensor.observe(110.0, step=k) for k in range(30)]

    assert all(s.g_true_mg_dl == 110.0 for s in samples)
    assert samples[9].g_cgm_mg_dl == pytest.approx(110.0)
    # Sharp downward attenuation during compression window [10, 16).
    assert samples[10].g_cgm_mg_dl is not None and samples[10].g_cgm_mg_dl < 80.0
    assert samples[15].g_cgm_mg_dl is not None and samples[15].g_cgm_mg_dl < 65.0
    # Smooth recovery back toward 110 mg/dL after pressure release.
    assert samples[29].g_cgm_mg_dl is not None and samples[29].g_cgm_mg_dl > 109.0


def test_step0_dropout_does_not_leak_true_glucose() -> None:
    """Verify step-0 dropout with no initial CGM value emits None instead of raw g_ig/g_true."""
    cfg = CGMConfig(
        tau_ig_min=10.0,
        ar1_phi=0.0,
        noise_sigma_mg_dl=0.0,
        dropout_windows=(DropoutWindow(start_step=0, end_step=2),),
    )
    sensor = CGMSensorModel(config=cfg, seed=5)
    s0 = sensor.observe(142.0, step=0)
    s1 = sensor.observe(150.0, step=1)
    s2 = sensor.observe(155.0, step=2)
    assert s0.dropped is True and s0.g_cgm_mg_dl is None and s0.g_held_mg_dl is None
    assert s1.dropped is True and s1.g_cgm_mg_dl is None and s1.g_held_mg_dl is None
    assert s2.dropped is False and s2.g_cgm_mg_dl is not None and s2.g_held_mg_dl == s2.g_cgm_mg_dl
