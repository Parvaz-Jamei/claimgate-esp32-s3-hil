"""Unit tests for the Hovorka (2004) nonlinear T1D model and PD+IOB controller.

Scientific background:
Hovorka et al. (2004, Physiological Measurement 25(4):905-920) is a standard
ten-state nonlinear Type 1 diabetes simulator linking two-compartment subcutaneous
insulin absorption (S1, S2), plasma insulin kinetics (I), three remote insulin
actions (x1 transport, x2 disposal, x3 EGP suppression), two-compartment gut
carbohydrate absorption (D1, D2), and two-compartment glucose kinetics (Q1, Q2).
"""

from __future__ import annotations

import math

import pytest

from hil_study.hovorka import (
    CALIBRATION_SEEDS,
    DEFAULT_STEP_MINUTES,
    MG_DL_PER_MMOL_L,
    MW_GLUCOSE_G_PER_MOL,
    NOMINAL_EGP0_PER_KG,
    NOMINAL_F01_PER_KG,
    NOMINAL_K12,
    NOMINAL_KA1,
    NOMINAL_KA2,
    NOMINAL_KA3,
    NOMINAL_KE,
    NOMINAL_SID,
    NOMINAL_SIE,
    NOMINAL_SIT,
    NOMINAL_TAU_G_MIN,
    NOMINAL_TAU_I_MIN,
    NOMINAL_VG_PER_KG,
    NOMINAL_VI_PER_KG,
    HovorkaMeal,
    HovorkaParams,
    PDIOBConfig,
    PDIOBController,
    carbs_g_to_mmol,
    compute_glycemic_metrics_v2,
    mg_dl_to_mmol_l,
    mmol_l_to_mg_dl,
    mu_per_min_to_u_per_h,
    pd_iob_control,
    rk4_advance,
    sample_hovorka_patient,
    solve_basal_equilibrium,
    u_per_h_to_mu_per_min,
)


def test_unit_conversion_helpers() -> None:
    """Verify exact SI/clinical unit conversions required by Hovorka (2004).

    Plasma glucose converts via 18.0182 mg/dL per mmol/L, oral glucose grams
    convert via MW = 180.1559 g/mol, and pump rates convert between U/h and mU/min.
    """
    assert math.isclose(mmol_l_to_mg_dl(mg_dl_to_mmol_l(110.0)), 110.0, rel_tol=1e-12)
    assert math.isclose(mg_dl_to_mmol_l(MG_DL_PER_MMOL_L), 1.0, rel_tol=1e-12)
    assert math.isclose(carbs_g_to_mmol(MW_GLUCOSE_G_PER_MOL), 1000.0, rel_tol=1e-12)
    assert math.isclose(u_per_h_to_mu_per_min(0.6), 10.0, rel_tol=1e-12)
    assert math.isclose(mu_per_min_to_u_per_h(u_per_h_to_mu_per_min(1.25)), 1.25, rel_tol=1e-12)


def test_zero_meal_24h_fasting_equilibrium_all_calibration_seeds() -> None:
    """Verify zero-meal 24-h basal steady state stays flat (< 1e-6 mg/dL drift).

    Under an exact fasting basal equilibrium (u_b = ke * V_I * I_b solving EGP = F01 +
    F_R + disposal), all ten ODE derivatives vanish identically over 288 control steps.
    """
    max_drift = 0.0
    for seed in CALIBRATION_SEEDS:
        params = sample_hovorka_patient(seed, include_meals=False)
        u_b, state = solve_basal_equilibrium(params, params.target_g_mmol_l)
        g0 = state.glucose_mg_dl(params)
        for k in range(288):
            state = rk4_advance(params, state, k * DEFAULT_STEP_MINUTES, u_b)
            drift = abs(state.glucose_mg_dl(params) - g0)
            max_drift = max(max_drift, drift)
    assert max_drift < 1e-6, f"Expected zero-meal equilibrium drift < 1e-6 mg/dL, got {max_drift:.3e}"


def test_non_fasting_meal_and_bolus_reference_response() -> None:
    """Verify realistic meal excursion and insulin-mediated return toward baseline.

    A 60 g carbohydrate meal at t=60 min passes through gut compartments (D1, D2),
    peaks plasma glucose between 45 and 120 min post-meal, and returns smoothly toward
    baseline under a subcutaneous insulin bolus activating remote states (x1, x2, x3).
    """
    bw = 75.0
    params = HovorkaParams(
        seed=9000,
        bw_kg=bw,
        vg_l=NOMINAL_VG_PER_KG * bw,
        vi_l=NOMINAL_VI_PER_KG * bw,
        f01_mmol_min=NOMINAL_F01_PER_KG * bw,
        egp0_mmol_min=NOMINAL_EGP0_PER_KG * bw,
        k12=NOMINAL_K12,
        ka1=NOMINAL_KA1,
        ka2=NOMINAL_KA2,
        ka3=NOMINAL_KA3,
        kb1=NOMINAL_KA1 * NOMINAL_SIT,
        kb2=NOMINAL_KA2 * NOMINAL_SID,
        kb3=NOMINAL_KA3 * NOMINAL_SIE,
        ke=NOMINAL_KE,
        tau_i_min=NOMINAL_TAU_I_MIN,
        tau_g_min=NOMINAL_TAU_G_MIN,
        ag=0.8,
        target_g_mmol_l=mg_dl_to_mmol_l(110.0),
        meals=(HovorkaMeal(start_min=60.0, carbs_g=60.0),),
    )
    u_b, state = solve_basal_equilibrium(params)
    g0 = state.glucose_mg_dl(params)
    x1_0, x2_0, x3_0 = state.x1, state.x2, state.x3

    # Administer a 6 U meal bolus distributed across 5 min (1200 mU/min? No: 6 U = 6000 mU over 5 min
    # would exceed pump clamp; use 2.5 U = 500 mU/min? Use physiologically modest 1.5 U/h equivalent excess
    # plus short bolus of 3 U over 60 min: +50 mU/min during [60, 120) min).
    g_trace: list[float] = []
    d1_peak = 0.0
    d2_peak = 0.0
    x1_peak = x1_0
    x2_peak = x2_0
    x3_peak = x3_0

    for k in range(120):  # 10 hours
        t0 = k * DEFAULT_STEP_MINUTES
        u_step = u_b + (50.0 if 60.0 <= t0 < 120.0 else 0.0)
        state = rk4_advance(params, state, t0, u_step)
        g_trace.append(state.glucose_mg_dl(params))
        d1_peak = max(d1_peak, state.d1_mmol)
        d2_peak = max(d2_peak, state.d2_mmol)
        x1_peak = max(x1_peak, state.x1)
        x2_peak = max(x2_peak, state.x2)
        x3_peak = max(x3_peak, state.x3)

    # Gut compartments populated and insulin actions activated above basal.
    assert d1_peak > 100.0
    assert d2_peak > 30.0
    assert x1_peak > x1_0 * 1.5
    assert x2_peak > x2_0 * 1.5
    assert x3_peak > x3_0 * 1.5

    # Post-meal glucose peaks between 45 and 120 min after meal start (t=60 -> k=12).
    peak_val = max(g_trace[12:])
    peak_k = 12 + g_trace[12:].index(peak_val)
    post_meal_min = (peak_k + 1) * DEFAULT_STEP_MINUTES - 60.0
    assert peak_val > g0 + 30.0
    assert 45.0 <= post_meal_min <= 120.0, f"Unexpected meal peak timing: {post_meal_min} min"

    # Returns smoothly toward baseline by 8 hours post-meal (no runaway divergence).
    assert abs(g_trace[-1] - g0) < 40.0
    assert min(g_trace) > 50.0


def test_pd_iob_observer_prevents_severe_stacking_hypo_on_calibration_seeds() -> None:
    """Verify observer-mode PD+IOB reduces stacking hypoglycemia vs unguarded PD.

    Because subcutaneous insulin has a ~55 min absorption lag (tau_I), a naive PD
    controller (k_iob=0) with high gain stacks excess insulin during post-meal peaks,
    causing late hypoglycemia (TBR<54 / TBR<70). Adding an explicit observer-mode
    IOB guard driven solely by delivered insulin history attenuates stacking.
    """
    naive_cfg = PDIOBConfig(kp=0.45, kd=1.80, k_iob=0.0, hypo_cutoff_mg_dl=80.0, g_target_mg_dl=110.0)
    iob_cfg = PDIOBConfig()  # locked default cand_F

    naive_tbr54: list[float] = []
    iob_tbr54: list[float] = []
    for seed in CALIBRATION_SEEDS:
        params = sample_hovorka_patient(seed, include_meals=True)
        u_b, s0 = solve_basal_equilibrium(params)

        def run(
            cfg: PDIOBConfig,
            *,
            _params: HovorkaParams = params,
            _s0: object = s0,
            _u_b: float = u_b,
        ) -> dict[str, float]:
            state = _s0
            ctrl = PDIOBController(u_basal_mu_min=_u_b, config=cfg)
            gs: list[float] = []
            us: list[float] = []
            for k in range(288):
                u_cmd, _ = ctrl.step(state.glucose_mg_dl(_params), arm_code=1)
                state = rk4_advance(_params, state, k * DEFAULT_STEP_MINUTES, u_cmd)
                gs.append(state.glucose_mg_dl(_params))
                us.append(u_cmd)
            return compute_glycemic_metrics_v2(gs, us)

        naive_tbr54.append(run(naive_cfg)["tbr_lt_54_pct"])
        iob_tbr54.append(run(iob_cfg)["tbr_lt_54_pct"])

    assert sum(iob_tbr54) / len(iob_tbr54) <= sum(naive_tbr54) / len(naive_tbr54)
    # Functional stateless helper matches stateful PDIOBController exactly.
    ctrl = PDIOBController(u_basal_mu_min=8.0, config=iob_cfg)
    u1, _ = ctrl.step(140.0)
    u2_ctrl, iob2_ctrl = ctrl.compute(165.0)
    u2_fn, iob2_fn = pd_iob_control(165.0, 140.0, [u1], 8.0, config=iob_cfg)
    assert u2_fn == pytest.approx(u2_ctrl, abs=1e-12)
    assert iob2_fn == pytest.approx(iob2_ctrl, abs=1e-12)


def test_iso_dose_arm3_and_stuck_high_iob_firmware_parity() -> None:
    """Verify arm_code=3 iso_dose replay and delivered-insulin IOB parity with firmware v2.

    Matches update_iob_delivered(u_eff) in firmware/esp32s3_hil_v2/esp32s3_hil_v2.ino:
      excess = max(0, u_delivered - u_basal)
      s1_ss = excess * tau
      s1_next = s1_ss + (s1_prev - s1_ss) * exp(-dt / tau)
      s2_next = s1_ss + (s2_prev - s1_ss + (s1_prev - s1_ss) * (dt / tau)) * exp(-dt / tau)
    Under a stuck-high actuator fault (u_eff = 120 mU/min, u_basal = 8 mU/min), feeding
    u_delivered rather than u_cmd tracks ~2198.7 mU after 4 steps (20 min) instead of 0 mU.
    """
    cfg = PDIOBConfig()
    ctrl_iso = PDIOBController(u_basal_mu_min=8.0, config=cfg)
    with pytest.raises(ValueError, match="iso_u_mu_min"):
        ctrl_iso.compute(110.0, arm_code=3)
    with pytest.raises(ValueError, match="iso_u_mu_min"):
        ctrl_iso.compute(110.0, arm_code=3, iso_u_mu_min=-1.0)
    u_iso, iob_iso0 = ctrl_iso.step(125.0, arm_code=3, iso_u_mu_min=22.5)
    assert u_iso == pytest.approx(22.5, abs=1e-12)
    assert iob_iso0 == pytest.approx(0.0, abs=1e-12)
    assert ctrl_iso.has_prev is True and ctrl_iso.prev_g == pytest.approx(125.0)
    # Clamps above u_max_mu_min cleanly, and stateless helper supports arm_code=3.
    u_iso_hi, _ = pd_iob_control(125.0, None, [], 8.0, config=cfg, arm_code=3, iso_u_mu_min=250.0)
    assert u_iso_hi == pytest.approx(cfg.u_max_mu_min, abs=1e-12)

    # Exact firmware ZOH parity under stuck-high (u_delivered = 120.0, u_cmd <= 8.0).
    u_b = 8.0
    dt = cfg.dt_step_min
    tau = cfg.iob_tau_min
    ctrl_del = PDIOBController(u_basal_mu_min=u_b, config=cfg)
    ctrl_cmd = PDIOBController(u_basal_mu_min=u_b, config=cfg)
    fw_s1 = 0.0
    fw_s2 = 0.0
    e = math.exp(-dt / tau)

    for _ in range(4):
        u_cmd_d, _ = ctrl_del.step(110.0, arm_code=1, u_delivered_mu_min=120.0)
        u_cmd_c, _ = ctrl_cmd.step(110.0, arm_code=1)
        assert u_cmd_d <= u_b and u_cmd_c <= u_b
        excess = max(0.0, 120.0 - u_b)
        s1_ss = excess * tau
        s1_prev, s2_prev = fw_s1, fw_s2
        fw_s1 = max(0.0, s1_ss + (s1_prev - s1_ss) * e)
        fw_s2 = max(0.0, s1_ss + (s2_prev - s1_ss + (s1_prev - s1_ss) * (dt / tau)) * e)
        assert ctrl_del.s1_hat_mu == pytest.approx(fw_s1, abs=1e-12)
        assert ctrl_del.s2_hat_mu == pytest.approx(fw_s2, abs=1e-12)
        assert ctrl_del.iob_mu == pytest.approx(fw_s1 + fw_s2, abs=1e-12)

    assert ctrl_del.iob_mu == pytest.approx(2198.70, abs=0.05)
    assert ctrl_cmd.iob_mu == pytest.approx(0.0, abs=1e-12)
    with pytest.raises(ValueError, match="u_delivered_mu_min"):
        ctrl_del.step(110.0, arm_code=1, u_delivered_mu_min=-0.5)
