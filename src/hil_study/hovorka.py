"""Hovorka et al. (2004) nonlinear Type 1 diabetes physiological model and PD+IOB controller.

References:
- Hovorka, R., Canonico, V., Chassin, L. J., Haueter, U., Massi-Benedetti, M.,
  Orsini Federici, M., Pieber, T. R., Schaller, H. C., Schaupp, L., Vering, T.,
  & Wilinska, M. E. (2004). Nonlinear model predictive control of glucose concentration
  in subjects with type 1 diabetes. Physiological Measurement, 25(4), 905-920.

State and unit conventions (strictly SI/molar internally):
- S1, S2: subcutaneous insulin compartments [mU]
- I: plasma insulin concentration [mU/L]
- x1, x2: remote insulin action on glucose transport and disposal [min^-1]
- x3: remote insulin action on endogenous glucose production [dimensionless]
- D1, D2: two-compartment gut carbohydrate absorption [mmol]
- Q1, Q2: accessible and non-accessible glucose masses [mmol]
- G = Q1 / V_G: plasma glucose concentration [mmol/L] (converted via 18.0182 mg/dL per mmol/L)
- u: subcutaneous insulin infusion rate [mU/min]
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

MG_DL_PER_MMOL_L = 18.0182
MW_GLUCOSE_G_PER_MOL = 180.1559

DEFAULT_SUBSTEPS = 25  # dt = 0.2 min per 5-min control step
DEFAULT_STEP_MINUTES = 5.0
DEFAULT_TARGET_G_MG_DL = 110.0
DEFAULT_U_MAX_MU_MIN = 120.0
DEFAULT_PWM_MAX_DUTY = 1023

# Hovorka (2004) population nominal values (Table 1 / Appendix).
NOMINAL_K12 = 0.066  # min^-1
NOMINAL_KA1 = 0.006  # min^-1
NOMINAL_KA2 = 0.06  # min^-1
NOMINAL_KA3 = 0.03  # min^-1
NOMINAL_SIT = 51.2e-4  # L / (mU * min)
NOMINAL_SID = 8.2e-4  # L / (mU * min)
NOMINAL_SIE = 520.0e-4  # L / mU
NOMINAL_KE = 0.138  # min^-1
NOMINAL_TAU_I_MIN = 55.0  # min (tmax_I)
NOMINAL_TAU_G_MIN = 40.0  # min (tmax_G)
NOMINAL_AG = 0.8  # carbohydrate bioavailability
NOMINAL_F01_PER_KG = 0.0097  # mmol / (kg * min)
NOMINAL_EGP0_PER_KG = 0.0161  # mmol / (kg * min)
NOMINAL_VG_PER_KG = 0.16  # L / kg
NOMINAL_VI_PER_KG = 0.12  # L / kg
RENAL_THRESHOLD_MMOL_L = 9.0  # mmol/L
RENAL_CLEARANCE_RATE = 0.003  # min^-1
F01_SATURATION_MMOL_L = 4.5  # mmol/L

# Locked calibration and fresh evaluation seed ranges.
CALIBRATION_SEEDS: tuple[int, ...] = tuple(range(9001, 9011))
EVALUATION_SEEDS_30: tuple[int, ...] = tuple(range(2001, 2031))
EVALUATION_SEEDS_40: tuple[int, ...] = tuple(range(2001, 2041))

# Non-negativity / numerical stability bounds applied after each RK4 substep.
MIN_Q1_MMOL_PER_L = 1.0  # 18.0182 mg/dL hard numerical floor against division collapse


def mg_dl_to_mmol_l(g_mg_dl: float) -> float:
    """Convert plasma glucose from mg/dL to mmol/L."""
    return g_mg_dl / MG_DL_PER_MMOL_L


def mmol_l_to_mg_dl(g_mmol_l: float) -> float:
    """Convert plasma glucose from mmol/L to mg/dL."""
    return g_mmol_l * MG_DL_PER_MMOL_L


def carbs_g_to_mmol(carbs_g: float) -> float:
    """Convert ingested glucose/carbohydrate mass from grams to millimoles."""
    return (1000.0 * carbs_g) / MW_GLUCOSE_G_PER_MOL


def u_per_h_to_mu_per_min(u_per_h: float) -> float:
    """Convert insulin infusion rate from U/h to mU/min."""
    return (1000.0 * u_per_h) / 60.0


def mu_per_min_to_u_per_h(mu_per_min: float) -> float:
    """Convert insulin infusion rate from mU/min to U/h."""
    return (mu_per_min * 60.0) / 1000.0


@dataclass(frozen=True, slots=True)
class HovorkaMeal:
    """Discrete carbohydrate meal event injected into gut compartment D1."""

    start_min: float
    carbs_g: float


@dataclass(frozen=True, slots=True)
class HovorkaParams:
    """Subject-specific parameters for the Hovorka (2004) nonlinear T1D model."""

    seed: int
    bw_kg: float
    vg_l: float
    vi_l: float
    f01_mmol_min: float
    egp0_mmol_min: float
    k12: float
    ka1: float
    ka2: float
    ka3: float
    kb1: float
    kb2: float
    kb3: float
    ke: float
    tau_i_min: float
    tau_g_min: float
    ag: float
    target_g_mmol_l: float
    meals: tuple[HovorkaMeal, ...]

    @property
    def sit(self) -> float:
        return self.kb1 / self.ka1

    @property
    def sid(self) -> float:
        return self.kb2 / self.ka2

    @property
    def sie(self) -> float:
        return self.kb3 / self.ka3

    def basal_equilibrium_u(self) -> float:
        u_b, _ = solve_basal_equilibrium(self, self.target_g_mmol_l)
        return u_b


@dataclass(frozen=True, slots=True)
class HovorkaState:
    """10-state physiological vector of the Hovorka (2004) model."""

    s1_mu: float
    s2_mu: float
    i_mu_l: float
    x1: float
    x2: float
    x3: float
    d1_mmol: float
    d2_mmol: float
    q1_mmol: float
    q2_mmol: float

    def glucose_mmol_l(self, params: HovorkaParams) -> float:
        return self.q1_mmol / params.vg_l

    def glucose_mg_dl(self, params: HovorkaParams) -> float:
        return mmol_l_to_mg_dl(self.q1_mmol / params.vg_l)


def _f01_corrected(g_mmol_l: float, f01_mmol_min: float) -> float:
    if g_mmol_l >= F01_SATURATION_MMOL_L:
        return f01_mmol_min
    return f01_mmol_min * max(0.0, g_mmol_l) / F01_SATURATION_MMOL_L


def _renal_clearance(g_mmol_l: float, vg_l: float) -> float:
    if g_mmol_l >= RENAL_THRESHOLD_MMOL_L:
        return RENAL_CLEARANCE_RATE * (g_mmol_l - RENAL_THRESHOLD_MMOL_L) * vg_l
    return 0.0


def solve_basal_equilibrium(
    params: HovorkaParams,
    target_g_mmol_l: float | None = None,
    *,
    max_iter: int = 100,
    tol: float = 1e-14,
) -> tuple[float, HovorkaState]:
    """Solve exact zero-meal fasting basal equilibrium ``(u_b_mu_min, state)``.

    At steady state with ``D1 = D2 = 0`` and plasma glucose ``G = G_target``:
        x1 = S_IT * I, x2 = S_ID * I, x3 = S_IE * I
        Q1 = V_G * G_target, Q2 = (x1 / (k12 + x2)) * Q1
        f(I) = EGP0 * max(0, 1 - x3) - F01_c(G_target) - F_R(G_target)
               - (x1 * x2 / (k12 + x2)) * Q1 = 0
    ``f(I)`` is strictly decreasing on ``[0, 1 / S_IE]`` whenever
    ``EGP0 > F01_c(G_target) + F_R(G_target)``, guaranteeing a unique root.
    """
    g_t = params.target_g_mmol_l if target_g_mmol_l is None else float(target_g_mmol_l)
    if g_t <= 0.0:
        raise ValueError(f"target_g_mmol_l must be positive; got {g_t}")

    q1 = params.vg_l * g_t
    f01_c = _f01_corrected(g_t, params.f01_mmol_min)
    f_r = _renal_clearance(g_t, params.vg_l)
    sit = params.sit
    sid = params.sid
    sie = params.sie

    def residual(i_val: float) -> float:
        x1 = sit * i_val
        x2 = sid * i_val
        x3 = sie * i_val
        egp = params.egp0_mmol_min * max(0.0, 1.0 - x3)
        disposal = (x1 * x2 / (params.k12 + x2)) * q1
        return egp - f01_c - f_r - disposal

    lo = 0.0
    if residual(lo) <= 0.0:
        raise ValueError("No positive basal equilibrium exists for target glucose and EGP0/F01.")

    # Upper bracket guaranteed negative since EGP drops to 0 at I = 1 / S_IE.
    hi = 1.0 / sie if sie > 0.0 else 100.0
    while residual(hi) > 0.0:
        hi *= 2.0
        if hi > 1e6:
            raise ValueError("Failed to bracket Hovorka basal equilibrium plasma insulin.")

    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        val = residual(mid)
        if abs(val) <= tol or (hi - lo) <= tol * max(1.0, mid):
            lo = hi = mid
            break
        if val > 0.0:
            lo = mid
        else:
            hi = mid

    i_b = 0.5 * (lo + hi)
    x1_b = sit * i_b
    x2_b = sid * i_b
    x3_b = sie * i_b
    q2_b = (x1_b / (params.k12 + x2_b)) * q1
    u_b = params.ke * params.vi_l * i_b
    s_b = u_b * params.tau_i_min
    state = HovorkaState(
        s1_mu=s_b,
        s2_mu=s_b,
        i_mu_l=i_b,
        x1=x1_b,
        x2=x2_b,
        x3=x3_b,
        d1_mmol=0.0,
        d2_mmol=0.0,
        q1_mmol=q1,
        q2_mmol=q2_b,
    )
    return u_b, state


def _derivatives(
    params: HovorkaParams,
    y: tuple[float, ...],
    u_mu_min: float,
) -> tuple[float, ...]:
    s1, s2, ins, x1, x2, x3, d1, d2, q1, q2 = y

    inv_tau_i = 1.0 / params.tau_i_min
    inv_tau_g = 1.0 / params.tau_g_min

    ds1 = u_mu_min - s1 * inv_tau_i
    ds2 = (s1 - s2) * inv_tau_i
    dins = (s2 * inv_tau_i) / params.vi_l - params.ke * ins

    dx1 = -params.ka1 * x1 + params.kb1 * ins
    dx2 = -params.ka2 * x2 + params.kb2 * ins
    dx3 = -params.ka3 * x3 + params.kb3 * ins

    dd1 = -d1 * inv_tau_g
    dd2 = (d1 - d2) * inv_tau_g
    u_g = d2 * inv_tau_g

    g = q1 / params.vg_l
    f01_c = _f01_corrected(g, params.f01_mmol_min)
    f_r = _renal_clearance(g, params.vg_l)
    # Clamp EGP suppression term to >= 0 to prevent unphysiological negative hepatic output.
    egp = params.egp0_mmol_min * max(0.0, 1.0 - x3)

    dq1 = -f01_c - x1 * q1 + params.k12 * q2 - f_r + u_g + egp
    dq2 = x1 * q1 - (params.k12 + x2) * q2

    return (ds1, ds2, dins, dx1, dx2, dx3, dd1, dd2, dq1, dq2)


def _rk4_segment(
    params: HovorkaParams,
    y: tuple[float, ...],
    u_mu_min: float,
    dt_min: float,
) -> tuple[float, ...]:
    half_dt = 0.5 * dt_min
    sixth_dt = dt_min / 6.0

    k1 = _derivatives(params, y, u_mu_min)
    y2 = tuple(a + half_dt * b for a, b in zip(y, k1, strict=True))
    k2 = _derivatives(params, y2, u_mu_min)
    y3 = tuple(a + half_dt * b for a, b in zip(y, k2, strict=True))
    k3 = _derivatives(params, y3, u_mu_min)
    y4 = tuple(a + dt_min * b for a, b in zip(y, k3, strict=True))
    k4 = _derivatives(params, y4, u_mu_min)

    y_next = [
        y[idx] + sixth_dt * (k1[idx] + 2.0 * k2[idx] + 2.0 * k3[idx] + k4[idx])
        for idx in range(10)
    ]
    # Positivity and numerical safety clamps documented in STUDY_PLAN_v2.md:
    # S1, S2, I, x1, x2, x3, D1, D2, Q2 >= 0; Q1 >= 1.0 mmol/L * V_G (~18.0 mg/dL).
    for idx in (0, 1, 2, 3, 4, 5, 6, 7, 9):
        y_next[idx] = max(y_next[idx], 0.0)
    q1_floor = MIN_Q1_MMOL_PER_L * params.vg_l
    y_next[8] = max(y_next[8], q1_floor)
    return tuple(y_next)


def rk4_advance(
    params: HovorkaParams,
    state: HovorkaState,
    t0_min: float,
    u_mu_min: float,
    *,
    step_min: float = DEFAULT_STEP_MINUTES,
    substeps: int = DEFAULT_SUBSTEPS,
) -> HovorkaState:
    """Advance the Hovorka (2004) ODE over ``[t0_min, t0_min + step_min)`` via RK4.

    Discrete meal impulses falling inside ``[t0_min, t0_min + step_min)`` are applied
    exactly at their ``start_min`` boundary by splitting the affected RK4 substep,
    preserving carbohydrate mass conservation regardless of step grid alignment.
    """
    if substeps < 1:
        raise ValueError("substeps must be >= 1")
    dt_sub = step_min / substeps
    if dt_sub > 0.2 + 1e-12:
        raise ValueError(f"RK4 substep dt={dt_sub:.4f} min exceeds stability limit 0.2 min")

    u_clamped = max(0.0, float(u_mu_min))
    t_end = t0_min + step_min

    # Collect meals falling strictly inside [t0_min, t_end), sorted by time.
    pending = sorted(
        (m for m in params.meals if t0_min <= m.start_min < t_end),
        key=lambda m: m.start_min,
    )
    meal_idx = 0

    y: tuple[float, ...] = (
        state.s1_mu,
        state.s2_mu,
        state.i_mu_l,
        state.x1,
        state.x2,
        state.x3,
        state.d1_mmol,
        state.d2_mmol,
        state.q1_mmol,
        state.q2_mmol,
    )

    t_cur = t0_min
    for sub in range(substeps):
        t_next = t0_min + (sub + 1) * dt_sub if sub < substeps - 1 else t_end
        while meal_idx < len(pending) and pending[meal_idx].start_min < t_next:
            m = pending[meal_idx]
            if m.start_min > t_cur:
                y = _rk4_segment(params, y, u_clamped, m.start_min - t_cur)
                t_cur = m.start_min
            bolus_mmol = params.ag * carbs_g_to_mmol(m.carbs_g)
            y = (*y[:6], y[6] + bolus_mmol, *y[7:])
            meal_idx += 1
        if t_next > t_cur:
            y = _rk4_segment(params, y, u_clamped, t_next - t_cur)
            t_cur = t_next

    return HovorkaState(
        s1_mu=y[0],
        s2_mu=y[1],
        i_mu_l=y[2],
        x1=y[3],
        x2=y[4],
        x3=y[5],
        d1_mmol=y[6],
        d2_mmol=y[7],
        q1_mmol=y[8],
        q2_mmol=y[9],
    )


def sample_hovorka_patient(
    seed: int,
    *,
    include_meals: bool = True,
) -> HovorkaParams:
    """Deterministically sample one adult T1D virtual patient from ``seed``.

    Supports calibration seeds (9001..9010) and fresh evaluation cohorts
    (2001..2030 or 2001..2040). Parameter spreads are bounded around Hovorka (2004)
    population means so fasting basal equilibrium is always well-posed.
    """
    rng = random.Random(seed)
    bw_kg = rng.uniform(60.0, 95.0)
    sit = NOMINAL_SIT * rng.uniform(0.70, 1.35)
    sid = NOMINAL_SID * rng.uniform(0.70, 1.35)
    sie = NOMINAL_SIE * rng.uniform(0.75, 1.25)
    ka1 = NOMINAL_KA1 * rng.uniform(0.85, 1.15)
    ka2 = NOMINAL_KA2 * rng.uniform(0.85, 1.15)
    ka3 = NOMINAL_KA3 * rng.uniform(0.85, 1.15)
    ke = NOMINAL_KE * rng.uniform(0.85, 1.15)
    tau_i_min = NOMINAL_TAU_I_MIN * rng.uniform(0.80, 1.25)
    tau_g_min = NOMINAL_TAU_G_MIN * rng.uniform(0.80, 1.25)
    k12 = NOMINAL_K12 * rng.uniform(0.85, 1.15)
    egp0 = NOMINAL_EGP0_PER_KG * bw_kg * rng.uniform(0.90, 1.10)
    f01 = NOMINAL_F01_PER_KG * bw_kg * rng.uniform(0.90, 1.10)
    # Keep EGP0 safely above F01 so positive basal equilibrium is guaranteed.
    if egp0 <= f01 * 1.20:
        egp0 = f01 * 1.25
    target_g_mg_dl = rng.uniform(102.0, 118.0)

    if include_meals:
        meals = (
            HovorkaMeal(60.0 + rng.uniform(-15.0, 15.0), rng.uniform(40.0, 60.0)),
            HovorkaMeal(360.0 + rng.uniform(-20.0, 20.0), rng.uniform(60.0, 85.0)),
            HovorkaMeal(780.0 + rng.uniform(-20.0, 20.0), rng.uniform(50.0, 75.0)),
        )
    else:
        meals = ()

    return HovorkaParams(
        seed=seed,
        bw_kg=bw_kg,
        vg_l=NOMINAL_VG_PER_KG * bw_kg,
        vi_l=NOMINAL_VI_PER_KG * bw_kg,
        f01_mmol_min=f01,
        egp0_mmol_min=egp0,
        k12=k12,
        ka1=ka1,
        ka2=ka2,
        ka3=ka3,
        kb1=ka1 * sit,
        kb2=ka2 * sid,
        kb3=ka3 * sie,
        ke=ke,
        tau_i_min=tau_i_min,
        tau_g_min=tau_g_min,
        ag=NOMINAL_AG,
        target_g_mmol_l=mg_dl_to_mmol_l(target_g_mg_dl),
        meals=meals,
    )


@dataclass(frozen=True, slots=True)
class PDIOBConfig:
    """Parameters for the subcutaneous-aware PD+IOB controller.

    Defaults are tuned strictly on calibration seeds 9001..9010 and locked prior
    to evaluating fresh cohorts 2001..2030 / 2001..2040.
    """

    kp: float = 0.40
    kd: float = 4.00
    k_iob: float = 0.030  # min^-1 applied to excess IOB [mU] -> mU/min
    iob_tau_min: float = 55.0  # nominal subcutaneous time constant (no patient cheating)
    hypo_cutoff_mg_dl: float = 95.0
    g_target_mg_dl: float = DEFAULT_TARGET_G_MG_DL
    u_max_mu_min: float = DEFAULT_U_MAX_MU_MIN
    dt_step_min: float = DEFAULT_STEP_MINUTES


class PDIOBController:
    """Subcutaneous-aware PD controller with an explicit observer-mode IOB estimator.

    The IOB guard uses ONLY the commanded/delivered insulin history ``u_delivered``
    (never hidden patient states ``S1, S2, I, x1, x2, x3``). A two-compartment
    excess-insulin filter tracks ``max(0, u_delivered - u_basal)`` using the fixed
    nominal time constant ``config.iob_tau_min``.
    """

    def __init__(self, u_basal_mu_min: float, config: PDIOBConfig | None = None) -> None:
        self.u_basal_mu_min = float(u_basal_mu_min)
        self.config = PDIOBConfig() if config is None else config
        self.has_prev = False
        self.prev_g = 0.0
        self.s1_hat_mu = 0.0
        self.s2_hat_mu = 0.0

    def reset(self, u_basal_mu_min: float | None = None) -> None:
        if u_basal_mu_min is not None:
            self.u_basal_mu_min = float(u_basal_mu_min)
        self.has_prev = False
        self.prev_g = 0.0
        self.s1_hat_mu = 0.0
        self.s2_hat_mu = 0.0

    @property
    def iob_mu(self) -> float:
        """Estimated excess insulin-on-board [mU] above scheduled basal."""
        return self.s1_hat_mu + self.s2_hat_mu

    def update_delivered(self, u_delivered_mu_min: float, dt_min: float | None = None) -> None:
        """Advance the observer-mode two-compartment IOB state from delivered insulin."""
        dt = self.config.dt_step_min if dt_min is None else float(dt_min)
        tau = self.config.iob_tau_min
        excess = max(0.0, float(u_delivered_mu_min) - self.u_basal_mu_min)
        # Exact zero-order-hold analytical update over interval dt for:
        #   dS1/dt = excess - S1 / tau,   dS2/dt = (S1 - S2) / tau
        e = math.exp(-dt / tau)
        s1_prev = self.s1_hat_mu
        s2_prev = self.s2_hat_mu
        s1_ss = excess * tau
        s1_next = s1_ss + (s1_prev - s1_ss) * e
        s2_next = s1_ss + (s2_prev - s1_ss + (s1_prev - s1_ss) * (dt / tau)) * e
        self.s1_hat_mu = max(0.0, s1_next)
        self.s2_hat_mu = max(0.0, s2_next)

    def compute(
        self,
        g_mg_dl: float,
        *,
        arm_code: int = 1,
        iso_u_mu_min: float | None = None,
    ) -> tuple[float, float]:
        """Compute ``(u_cmd_mu_min, iob_mu_before_step)`` from observed glucose."""
        if arm_code not in (0, 1, 2, 3):
            raise ValueError(f"arm_code must be 0, 1, 2, or 3; got {arm_code}")
        g = float(g_mg_dl)
        if not math.isfinite(g):
            raise ValueError("glucose must be finite")
        iob_before = self.iob_mu
        if arm_code == 0:
            u_cmd = self.u_basal_mu_min
        elif arm_code == 3:
            # Hardware iso_dose replay arm matching firmware/esp32s3_hil_v2/esp32s3_hil_v2.ino.
            if iso_u_mu_min is None:
                raise ValueError("iso_u_mu_min is required when arm_code == 3")
            iso_u = float(iso_u_mu_min)
            if not math.isfinite(iso_u) or iso_u < 0.0:
                raise ValueError(f"iso_u_mu_min must be finite and >= 0; got {iso_u_mu_min!r}")
            u_cmd = min(iso_u, self.config.u_max_mu_min)
        else:
            cfg = self.config
            err = g - cfg.g_target_mg_dl
            dg_dt = ((g - self.prev_g) / cfg.dt_step_min) if self.has_prev else 0.0
            u_raw = self.u_basal_mu_min + cfg.kp * err + cfg.kd * dg_dt - cfg.k_iob * iob_before
            if g < cfg.hypo_cutoff_mg_dl or u_raw < 0.0:
                u_cmd = 0.0
            elif u_raw > cfg.u_max_mu_min:
                u_cmd = cfg.u_max_mu_min
            else:
                u_cmd = u_raw
        self.prev_g = g
        self.has_prev = True
        return u_cmd, iob_before

    def step(
        self,
        g_mg_dl: float,
        *,
        arm_code: int = 1,
        iso_u_mu_min: float | None = None,
        u_delivered_mu_min: float | None = None,
    ) -> tuple[float, float]:
        """Compute command and advance IOB using delivered insulin (defaults to ``u_cmd``)."""
        u_cmd, iob_before = self.compute(g_mg_dl, arm_code=arm_code, iso_u_mu_min=iso_u_mu_min)
        if u_delivered_mu_min is None:
            u_del = u_cmd
        else:
            u_del = float(u_delivered_mu_min)
            if not math.isfinite(u_del) or u_del < 0.0:
                raise ValueError(
                    f"u_delivered_mu_min must be finite and >= 0; got {u_delivered_mu_min!r}"
                )
        self.update_delivered(u_del)
        return u_cmd, iob_before


def pd_iob_control(
    g_mg_dl: float,
    prev_g_mg_dl: float | None,
    u_hist_mu_min: Sequence[float],
    u_basal_mu_min: float,
    *,
    config: PDIOBConfig | None = None,
    arm_code: int = 1,
    iso_u_mu_min: float | None = None,
) -> tuple[float, float]:
    """Stateless functional PD+IOB law driven strictly by observed glucose and ``u_hist``.

    Returns ``(u_cmd_mu_min, iob_mu)``.
    """
    cfg = PDIOBConfig() if config is None else config
    ctrl = PDIOBController(u_basal_mu_min=u_basal_mu_min, config=cfg)
    for u_prev in u_hist_mu_min:
        ctrl.update_delivered(u_prev, dt_min=cfg.dt_step_min)
    if prev_g_mg_dl is not None:
        ctrl.prev_g = float(prev_g_mg_dl)
        ctrl.has_prev = True
    return ctrl.compute(g_mg_dl, arm_code=arm_code, iso_u_mu_min=iso_u_mu_min)


def compute_glycemic_metrics_v2(
    g_true_mg_dl: Sequence[float],
    u_delivered_mu_min: Sequence[float] | None = None,
    *,
    step_minutes: float = DEFAULT_STEP_MINUTES,
) -> dict[str, float]:
    """Compute consensus CGM metrics strictly on TRUE plasma glucose ``g_true_mg_dl``."""
    n = len(g_true_mg_dl)
    if n == 0:
        raise ValueError("empty glucose trace")
    mg = sum(g_true_mg_dl) / n
    var_g = sum((v - mg) ** 2 for v in g_true_mg_dl) / max(1, n - 1)
    sd = math.sqrt(var_g)
    cv = (100.0 * sd / mg) if mg > 0.0 else 0.0
    out = {
        "n_steps": float(n),
        "tir_70_180_pct": 100.0 * sum(70.0 <= v <= 180.0 for v in g_true_mg_dl) / n,
        "titr_70_140_pct": 100.0 * sum(70.0 <= v <= 140.0 for v in g_true_mg_dl) / n,
        "tbr_lt_70_pct": 100.0 * sum(v < 70.0 for v in g_true_mg_dl) / n,
        "tbr_lt_54_pct": 100.0 * sum(v < 54.0 for v in g_true_mg_dl) / n,
        "tar_gt_180_pct": 100.0 * sum(v > 180.0 for v in g_true_mg_dl) / n,
        "tar_gt_250_pct": 100.0 * sum(v > 250.0 for v in g_true_mg_dl) / n,
        "mean_g_mg_dl": mg,
        "sd_g_mg_dl": sd,
        "cv_pct": cv,
        "peak_g_mg_dl": max(g_true_mg_dl),
        "nadir_g_mg_dl": min(g_true_mg_dl),
    }
    if u_delivered_mu_min is not None:
        out["tdi_U"] = sum(u * step_minutes for u in u_delivered_mu_min) / 1000.0
    return out
