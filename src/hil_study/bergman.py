"""Bergman minimal model ODE, explicit RK4 solver, and host PD parity reference."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

from hil_study.protocol import (
    G_TARGET_MG_DL,
    HYPO_CUTOFF_MG_DL,
    KD_GAIN,
    KP_GAIN,
    N_STEPS,
    PWM_MAX_DUTY,
    RK4_DT_MINUTES,
    RK4_SUBSTEPS,
    SHUFFLE_SEED_ADD,
    SHUFFLE_SEED_MULT,
    STEP_MINUTES,
    U_BASAL_MU_MIN,
    U_MAX_MU_MIN,
)


@dataclass(frozen=True, slots=True)
class MealEvent:
    start_min: float
    carbs_g: float
    tau_min: float


@dataclass(frozen=True, slots=True)
class VirtualPatient:
    seed: int
    p1: float
    p2: float
    p3: float
    n: float
    vi: float
    gb: float
    ib: float
    meals: tuple[MealEvent, MealEvent, MealEvent]


def sample_virtual_patient(seed: int) -> VirtualPatient:
    """Deterministically generate one virtual Type-1-like patient from ``seed``."""
    rng = random.Random(seed)
    p1 = 0.008 * rng.uniform(0.75, 1.25)
    p2 = 0.025 * rng.uniform(0.80, 1.20)
    p3 = 1.3e-5 * rng.uniform(0.70, 1.30)
    n = 0.0926 * rng.uniform(0.85, 1.15)
    vi = 12.0 * rng.uniform(0.85, 1.15)
    gb = rng.uniform(100.0, 118.0)
    ib = 15.0 * rng.uniform(0.85, 1.15)
    meals = (
        MealEvent(60.0 + rng.uniform(-15.0, 15.0), rng.uniform(45.0, 60.0), rng.uniform(35.0, 50.0)),
        MealEvent(360.0 + rng.uniform(-20.0, 20.0), rng.uniform(65.0, 85.0), rng.uniform(40.0, 55.0)),
        MealEvent(780.0 + rng.uniform(-20.0, 20.0), rng.uniform(55.0, 75.0), rng.uniform(40.0, 55.0)),
    )
    return VirtualPatient(
        seed=seed,
        p1=p1,
        p2=p2,
        p3=p3,
        n=n,
        vi=vi,
        gb=gb,
        ib=ib,
        meals=meals,
    )


def meal_appearance(t_min: float, meals: Sequence[MealEvent]) -> float:
    """Gamma/bi-exponential exogenous glucose rate of appearance D(t) [mg/dL/min]."""
    total = 0.0
    for meal in meals:
        if t_min >= meal.start_min:
            dt = t_min - meal.start_min
            tau = meal.tau_min
            total += (meal.carbs_g * 1000.0 * 0.8 / 120.0) * (dt / (tau * tau)) * math.exp(-dt / tau)
    return total


def rk4_advance(
    patient: VirtualPatient,
    g: float,
    x: float,
    ins: float,
    t0_min: float,
    u_eff_mu_min: float,
    *,
    substeps: int = RK4_SUBSTEPS,
    dt_min: float = RK4_DT_MINUTES,
) -> tuple[float, float, float]:
    """Advance Bergman 3-state ODE across one 5-min control interval using explicit RK4."""
    p1, p2, p3 = patient.p1, patient.p2, patient.p3
    n, vi, gb, ib = patient.n, patient.vi, patient.gb, patient.ib
    meals = patient.meals
    u_vi = u_eff_mu_min / vi
    half_dt = 0.5 * dt_min
    sixth_dt = dt_min / 6.0

    for sub in range(substeps):
        ts = t0_min + sub * dt_min
        m1 = meal_appearance(ts, meals)
        k1g = -p1 * (g - gb) - x * g + m1
        k1x = -p2 * x + p3 * (ins - ib)
        k1i = -n * ins + u_vi

        gm = g + half_dt * k1g
        xm = x + half_dt * k1x
        im = ins + half_dt * k1i
        mm = meal_appearance(ts + half_dt, meals)
        k2g = -p1 * (gm - gb) - xm * gm + mm
        k2x = -p2 * xm + p3 * (im - ib)
        k2i = -n * im + u_vi

        gm = g + half_dt * k2g
        xm = x + half_dt * k2x
        im = ins + half_dt * k2i
        k3g = -p1 * (gm - gb) - xm * gm + mm
        k3x = -p2 * xm + p3 * (im - ib)
        k3i = -n * im + u_vi

        ge = g + dt_min * k3g
        xe = x + dt_min * k3x
        ie = ins + dt_min * k3i
        me = meal_appearance(ts + dt_min, meals)
        k4g = -p1 * (ge - gb) - xe * ge + me
        k4x = -p2 * xe + p3 * (ie - ib)
        k4i = -n * ie + u_vi

        g = max(20.0, g + sixth_dt * (k1g + 2.0 * k2g + 2.0 * k3g + k4g))
        x = x + sixth_dt * (k1x + 2.0 * k2x + 2.0 * k3x + k4x)
        ins = max(0.0, ins + sixth_dt * (k1i + 2.0 * k2i + 2.0 * k3i + k4i))

    return g, x, ins


def quantize_g_x100(g_mg_dl: float) -> int:
    """Encode glucose to integer centi-mg/dL matching UART STEP protocol."""
    clamped = max(0.0, min(1000.0, g_mg_dl))
    return int(math.floor(clamped * 100.0 + 0.5))


def duty_from_u(u_cmd: float) -> int:
    """Convert insulin rate [mU/min] to 10-bit LEDC duty matching C++ std::lround."""
    scaled = (u_cmd / U_MAX_MU_MIN) * float(PWM_MAX_DUTY)
    clamped = max(0.0, min(float(PWM_MAX_DUTY), scaled))
    return int(math.floor(clamped + 0.5))


def u_from_duty_pct(duty_pct: float) -> float:
    """Convert captured PWM duty percentage [0..100] back to insulin rate [mU/min]."""
    return (duty_pct / 100.0) * U_MAX_MU_MIN


class PDControllerRef:
    """Host reference implementation matching firmware/esp32s3_hil/esp32s3_hil.ino."""

    def __init__(self) -> None:
        self.has_prev: bool = False
        self.prev_g: float = 0.0

    def reset(self) -> None:
        self.has_prev = False
        self.prev_g = 0.0

    def step(self, g_x100: int, arm_code: int) -> tuple[float, int]:
        if arm_code not in (0, 1, 2):
            raise ValueError(f"arm_code must be 0, 1, or 2; got {arm_code}")
        g = g_x100 / 100.0
        if not math.isfinite(g):
            raise ValueError("glucose must be finite")
        if arm_code == 0:
            u_cmd = U_BASAL_MU_MIN
        else:
            err = g - G_TARGET_MG_DL
            dg_dt = ((g - self.prev_g) / STEP_MINUTES) if self.has_prev else 0.0
            u_raw = U_BASAL_MU_MIN + KP_GAIN * err + KD_GAIN * dg_dt
            if g < HYPO_CUTOFF_MG_DL:
                u_cmd = 0.0
            elif u_raw < 0.0:
                u_cmd = 0.0
            elif u_raw > U_MAX_MU_MIN:
                u_cmd = U_MAX_MU_MIN
            else:
                u_cmd = u_raw
        self.prev_g = g
        self.has_prev = True
        return u_cmd, duty_from_u(u_cmd)


def make_shuffled_glucose_stream(closed_loop_g: Sequence[float], seed: int) -> list[float]:
    """Deterministically permute a patient's closed-loop glucose trace.

    Preserves the exact marginal glucose multiset while destroying temporal feedback.
    """
    stream = list(closed_loop_g)
    rng = random.Random(seed * SHUFFLE_SEED_MULT + SHUFFLE_SEED_ADD)
    rng.shuffle(stream)
    return stream


def compute_glycemic_metrics(
    glucose_trace: Sequence[float],
    u_cmd_trace: Sequence[float],
    u_eff_trace: Sequence[float],
    duty_err_trace: Sequence[float],
    latency_us_trace: Sequence[float],
) -> dict[str, float]:
    """Compute standard CGM-style summary metrics across a 24 h trajectory."""
    n = len(glucose_trace)
    if n == 0:
        raise ValueError("empty trajectory")
    tir = 100.0 * sum(70.0 <= g <= 180.0 for g in glucose_trace) / n
    tbr = 100.0 * sum(g < 70.0 for g in glucose_trace) / n
    tar = 100.0 * sum(g > 180.0 for g in glucose_trace) / n
    mean_g = sum(glucose_trace) / n
    var_g = sum((g - mean_g) ** 2 for g in glucose_trace) / max(1, n - 1)
    return {
        "n_steps": float(n),
        "tir_70_180_pct": round(tir, 4),
        "tbr_lt_70_pct": round(tbr, 4),
        "tar_gt_180_pct": round(tar, 4),
        "mean_glucose_mg_dl": round(mean_g, 4),
        "sd_glucose_mg_dl": round(math.sqrt(var_g), 4),
        "min_glucose_mg_dl": round(min(glucose_trace), 4),
        "max_glucose_mg_dl": round(max(glucose_trace), 4),
        "mean_u_cmd_mu_min": round(sum(u_cmd_trace) / n, 4),
        "mean_u_eff_mu_min": round(sum(u_eff_trace) / n, 4),
        "mean_abs_duty_err_pct": round(sum(abs(e) for e in duty_err_trace) / n, 4),
        "max_abs_duty_err_pct": round(max(abs(e) for e in duty_err_trace), 4),
        "mean_latency_us": round(sum(latency_us_trace) / n, 2),
    }


def simulate_patient_arm_pure(
    seed: int,
    arm_name: str,
    *,
    n_steps: int = N_STEPS,
    shuffled_input: Sequence[float] | None = None,
) -> tuple[list[float], dict[str, float]]:
    """Fast pure-Python reference simulation used by unit tests and calibration checks."""
    patient = sample_virtual_patient(seed)
    ctrl = PDControllerRef()
    arm_code = {"fixed_basal": 0, "closed_loop_pd": 1, "shuffled_glucose": 2}[arm_name]
    if arm_name == "shuffled_glucose" and shuffled_input is None:
        cl_trace, _ = simulate_patient_arm_pure(seed, "closed_loop_pd", n_steps=n_steps)
        shuffled_input = make_shuffled_glucose_stream(cl_trace, seed)

    g, x, ins = patient.gb, 0.0, patient.ib
    gs: list[float] = []
    u_cmds: list[float] = []
    u_effs: list[float] = []
    duty_errs: list[float] = []
    lats: list[float] = []
    for k in range(n_steps):
        g_obs = shuffled_input[k] if arm_name == "shuffled_glucose" and shuffled_input is not None else g
        u_cmd, duty_cmd = ctrl.step(quantize_g_x100(g_obs), arm_code)
        duty_pct = (duty_cmd / PWM_MAX_DUTY) * 100.0
        u_eff = u_from_duty_pct(duty_pct)
        g, x, ins = rk4_advance(patient, g, x, ins, k * STEP_MINUTES, u_eff)
        gs.append(g)
        u_cmds.append(u_cmd)
        u_effs.append(u_eff)
        duty_errs.append(0.0)
        lats.append(0.0)
    return gs, compute_glycemic_metrics(gs, u_cmds, u_effs, duty_errs, lats)
