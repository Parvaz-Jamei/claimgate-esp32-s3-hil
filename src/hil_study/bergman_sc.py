"""Extended Bergman minimal model with two-compartment subcutaneous insulin absorption.

Used strictly for structural-model sensitivity / ablation comparisons against the
Hovorka (2004) primary model. Leaves ``src/hil_study/bergman.py`` untouched.

Equations:
    dS1/dt = u(t) - S1 / tau_I
    dS2/dt = (S1 - S2) / tau_I
    dI/dt  = S2 / (tau_I * V_I) - n * I
    dX/dt  = -p2 * X + p3 * (I - I_b)
    dG/dt  = -p1 * (G - G_b) - X * G + D(t)
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

from hil_study.bergman import MealEvent, meal_appearance

DEFAULT_TAU_I_MIN = 55.0
DEFAULT_STEP_MINUTES = 5.0
DEFAULT_SUBSTEPS = 25  # dt = 0.2 min
DEFAULT_U_BASAL_MU_MIN = 15.0


@dataclass(frozen=True, slots=True)
class BergmanSCPatient:
    """Parameters for the subcutaneous-extended Bergman minimal model."""

    seed: int
    p1: float
    p2: float
    p3: float
    n: float
    vi: float
    gb: float
    ib: float
    tau_i_min: float
    meals: tuple[MealEvent, ...]


@dataclass(frozen=True, slots=True)
class BergmanSCState:
    """5-state vector ``(S1, S2, I, X, G)``."""

    s1_mu: float
    s2_mu: float
    ins_mu_l: float
    x: float
    g_mg_dl: float


def sample_bergman_sc_patient(
    seed: int,
    *,
    tau_i_min: float = DEFAULT_TAU_I_MIN,
    u_basal_mu_min: float = DEFAULT_U_BASAL_MU_MIN,
    include_meals: bool = True,
) -> BergmanSCPatient:
    """Sample a deterministic Bergman-SC patient with exact fasting equilibrium ``I_b``."""
    rng = random.Random(seed)
    p1 = 0.008 * rng.uniform(0.75, 1.25)
    p2 = 0.025 * rng.uniform(0.80, 1.20)
    p3 = 1.3e-5 * rng.uniform(0.70, 1.30)
    n = 0.0926 * rng.uniform(0.85, 1.15)
    vi = 12.0 * rng.uniform(0.85, 1.15)
    gb = rng.uniform(100.0, 118.0)
    # Match exact zero-meal fasting equilibrium under u = u_basal_mu_min.
    ib = u_basal_mu_min / (n * vi)
    if include_meals:
        meals: tuple[MealEvent, ...] = (
            MealEvent(60.0 + rng.uniform(-15.0, 15.0), rng.uniform(45.0, 60.0), rng.uniform(35.0, 50.0)),
            MealEvent(360.0 + rng.uniform(-20.0, 20.0), rng.uniform(65.0, 85.0), rng.uniform(40.0, 55.0)),
            MealEvent(780.0 + rng.uniform(-20.0, 20.0), rng.uniform(55.0, 75.0), rng.uniform(40.0, 55.0)),
        )
    else:
        meals = ()
    return BergmanSCPatient(
        seed=seed,
        p1=p1,
        p2=p2,
        p3=p3,
        n=n,
        vi=vi,
        gb=gb,
        ib=ib,
        tau_i_min=float(tau_i_min),
        meals=meals,
    )


def solve_bergman_sc_equilibrium(patient: BergmanSCPatient) -> tuple[float, BergmanSCState]:
    """Return exact zero-meal steady-state ``(u_b_mu_min, state)`` for Bergman-SC."""
    u_b = patient.n * patient.vi * patient.ib
    s_b = u_b * patient.tau_i_min
    return u_b, BergmanSCState(
        s1_mu=s_b,
        s2_mu=s_b,
        ins_mu_l=patient.ib,
        x=0.0,
        g_mg_dl=patient.gb,
    )


def rk4_advance(
    patient: BergmanSCPatient,
    state: BergmanSCState,
    t0_min: float,
    u_mu_min: float,
    *,
    step_min: float = DEFAULT_STEP_MINUTES,
    substeps: int = DEFAULT_SUBSTEPS,
) -> BergmanSCState:
    """Advance the 5-state Bergman-SC ODE over one control step via explicit RK4."""
    dt = step_min / substeps
    half_dt = 0.5 * dt
    sixth_dt = dt / 6.0
    inv_tau = 1.0 / patient.tau_i_min
    p1, p2, p3 = patient.p1, patient.p2, patient.p3
    n, vi, gb, ib = patient.n, patient.vi, patient.gb, patient.ib
    meals: Sequence[MealEvent] = patient.meals
    u_in = max(0.0, float(u_mu_min))

    s1, s2, ins, x, g = state.s1_mu, state.s2_mu, state.ins_mu_l, state.x, state.g_mg_dl

    for sub in range(substeps):
        ts = t0_min + sub * dt
        m1 = meal_appearance(ts, meals)
        k1s1 = u_in - s1 * inv_tau
        k1s2 = (s1 - s2) * inv_tau
        k1i = (s2 * inv_tau) / vi - n * ins
        k1x = -p2 * x + p3 * (ins - ib)
        k1g = -p1 * (g - gb) - x * g + m1

        s1m = s1 + half_dt * k1s1
        s2m = s2 + half_dt * k1s2
        im = ins + half_dt * k1i
        xm = x + half_dt * k1x
        gm = g + half_dt * k1g
        mm = meal_appearance(ts + half_dt, meals)
        k2s1 = u_in - s1m * inv_tau
        k2s2 = (s1m - s2m) * inv_tau
        k2i = (s2m * inv_tau) / vi - n * im
        k2x = -p2 * xm + p3 * (im - ib)
        k2g = -p1 * (gm - gb) - xm * gm + mm

        s1m = s1 + half_dt * k2s1
        s2m = s2 + half_dt * k2s2
        im = ins + half_dt * k2i
        xm = x + half_dt * k2x
        gm = g + half_dt * k2g
        k3s1 = u_in - s1m * inv_tau
        k3s2 = (s1m - s2m) * inv_tau
        k3i = (s2m * inv_tau) / vi - n * im
        k3x = -p2 * xm + p3 * (im - ib)
        k3g = -p1 * (gm - gb) - xm * gm + mm

        s1e = s1 + dt * k3s1
        s2e = s2 + dt * k3s2
        ie = ins + dt * k3i
        xe = x + dt * k3x
        ge = g + dt * k3g
        me = meal_appearance(ts + dt, meals)
        k4s1 = u_in - s1e * inv_tau
        k4s2 = (s1e - s2e) * inv_tau
        k4i = (s2e * inv_tau) / vi - n * ie
        k4x = -p2 * xe + p3 * (ie - ib)
        k4g = -p1 * (ge - gb) - xe * ge + me

        s1 = max(0.0, s1 + sixth_dt * (k1s1 + 2.0 * k2s1 + 2.0 * k3s1 + k4s1))
        s2 = max(0.0, s2 + sixth_dt * (k1s2 + 2.0 * k2s2 + 2.0 * k3s2 + k4s2))
        ins = max(0.0, ins + sixth_dt * (k1i + 2.0 * k2i + 2.0 * k3i + k4i))
        x = x + sixth_dt * (k1x + 2.0 * k2x + 2.0 * k3x + k4x)
        g = max(20.0, g + sixth_dt * (k1g + 2.0 * k2g + 2.0 * k3g + k4g))

    if not all(math.isfinite(v) for v in (s1, s2, ins, x, g)):
        raise RuntimeError("Bergman-SC RK4 state diverged to non-finite value")
    return BergmanSCState(s1_mu=s1, s2_mu=s2, ins_mu_l=ins, x=x, g_mg_dl=g)
