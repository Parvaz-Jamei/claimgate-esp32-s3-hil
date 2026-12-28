"""Analytical physics and statistical helpers for fault-free claim verification.

Author: parvaz-jamie

Generic statistical routines delegate to ``codontrace.claimgate.zero_failure``
(commit ``a2461dc2``). HIL-specific ADS1115/RC/PWM mismatch modeling and
backward-compatible ``STATUS_TAG`` wrappers remain in this module.

Engineering inspiration only — NOT clinical validation, FDA/CE clearance,
IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

All model-based detectability and mismatch budget outputs carry
``STATUS_TAG = "SIM_PHYSICS_MODEL_NOT_BENCH"`` and must NEVER be mixed with
real hardware bench JSONL records.

Verified references:
- Clopper, C. J., & Pearson, E. S. (1934). The use of confidence or fiducial
  limits illustrated in the case of the binomial. Biometrika 26(4):404-413.
  DOI: 10.1093/biomet/26.4.404.
- Hanley, J. A., & Lippman-Hand, A. (1983). If nothing goes wrong, is
  everything all right? Interpreting zero numerators. JAMA 249(13):1743-1745.
  DOI: 10.1001/jama.1983.03330370053031.
- Bayley, G. V., & Hammersley, J. M. (1946). The 'effective' number of
  independent observations in an autocorrelated time series. Supplement to the
  Journal of the Royal Statistical Society 8(2):184-197.
  DOI: 10.2307/2983560.
- Marriott, F. H. C., & Pope, J. A. (1954). Bias in the estimation of
  autocorrelations. Biometrika 41(3-4):390-402.
  DOI: 10.1093/biomet/41.3-4.390.
- Kendall, M. G. (1954). Note on bias in the estimation of autocorrelation.
  Biometrika 41(3-4):403-404.
- Kish, L. (1965). Survey Sampling. New York: John Wiley & Sons.
  ISBN: 978-0-471-48900-9.
- Wilks, S. S. (1941). Determination of sample sizes for setting tolerance
  limits. The Annals of Mathematical Statistics 12(1):91-96.
  DOI: 10.1214/aoms/1177731788.
- Howard, S. R., Ramdas, A., McAuliffe, J. D., & Sekhon, J. S. (2021).
  Time-uniform, nonparametric, nonasymptotic confidence sequences. The Annals
  of Statistics 49(2):1055-1080. DOI: 10.1214/20-AOS1991.
- Page, E. S. (1954). Continuous inspection schemes. Biometrika 41(1-2):100-115.
  DOI: 10.1093/biomet/41.1-2.100.
- Johnson, R. A., & Bagshaw, M. (1974). The effect of serial correlation on the
  performance of cusum tests. Technometrics 16(1):103-112.
  DOI: 10.1080/00401706.1974.10489155.
- McNemar, Q. (1947). Note on the sampling error of the difference between
  correlated proportions or percentages. Psychometrika 12(2):153-157.
  DOI: 10.1007/BF02295996.
- Haldane, J. B. S. (1956). The estimation and significance of the logarithm of
  a ratio of frequencies. Annals of Human Genetics 20:309-311.
- Anscombe, F. J. (1956). On estimating binomial response relations.
  Biometrika 43:461-464.
- Texas Instruments ADS1115 Datasheet (SBAS444):
  https://www.ti.com/lit/ds/symlink/ads1115.pdf
- U.S. Department of Defense (2009). MIL-HDBK-1823A: Nondestructive Evaluation
  System Reliability Assessment; Berens, A. P. (1989). NDE Reliability Data
  Analysis. ASM Handbook, Vol. 17, ASM International, pp. 689-701
  (engineering inspiration).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from hil_study._platform import require_codontrace_module

_zero_failure = require_codontrace_module("codontrace.claimgate.zero_failure")

STATUS_TAG = "SIM_PHYSICS_MODEL_NOT_BENCH"

McNemarResult = _zero_failure.McNemarResult
anytime_valid_zero_failure_upper = _zero_failure.anytime_valid_zero_failure_upper
effective_sample_size_ar1 = _zero_failure.effective_sample_size_ar1
effective_sample_size_cluster = _zero_failure.effective_sample_size_cluster
exact_mcnemar_test = _zero_failure.exact_mcnemar_test
exact_zero_numerator_upper = _zero_failure.exact_zero_numerator_upper
exact_zero_numerator_upper_eff = _zero_failure.exact_zero_numerator_upper_eff
lag1_autocorr_marriott_pope = _zero_failure.lag1_autocorr_marriott_pope
lag1_autocorrelation = _zero_failure.lag1_autocorrelation
rule_of_three_upper = _zero_failure.rule_of_three_upper
wilks_zero_violation_content = _zero_failure.wilks_zero_violation_content

__all__ = [
    "STATUS_TAG",
    "CusumResult",
    "DetectabilityFrontierResult",
    "McNemarResult",
    "VrefMismatchBudget",
    "anytime_valid_zero_failure_upper",
    "cusum_two_sided",
    "effective_sample_size_ar1",
    "effective_sample_size_cluster",
    "evaluate_detectability_frontier",
    "exact_mcnemar_test",
    "exact_zero_numerator_upper",
    "exact_zero_numerator_upper_eff",
    "lag1_autocorr_marriott_pope",
    "lag1_autocorrelation",
    "rule_of_three_upper",
    "vref_mismatch_budget",
    "wilks_zero_violation_content",
]


def _require_finite_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be numeric, got {value!r} ({type(value).__name__})")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


@dataclass(frozen=True, slots=True)
class VrefMismatchBudget:
    """Non-ratiometric ADS1115 + RC filter voltage/duty mismatch budget."""

    v_b1_v: float
    vref_cfg_v: float
    duty_cmd_pct: float
    settle_ms: float
    tau_ms: float
    r1_ohm: float
    z_cm_ohm: float
    freq_hz: float
    gain_err_frac: float
    offset_err_v: float
    lsb_v: float
    tol_pp: float
    divider_atten: float
    pwm_ripple_vpp: float
    v_ss_v: float
    v_settled_v: float
    v_meas_v: float
    raw_duty_pct: float
    clamped_duty_pct: float
    diff_raw_pp: float
    diff_clamped_pp: float
    bias_ss_pp: float
    linear_wc_bound_pp: float
    mdf_blind_low_pp: float
    mdf_blind_high_pp: float
    false_alarm: bool
    status_tag: str = STATUS_TAG


def vref_mismatch_budget(
    v_b1_v: float,
    vref_mv: float = 3300.0,
    duty_pct: float = 100.0,
    *,
    settle_ms: float = 50.0,
    tau_ms: float = 10.0,
    r1_ohm: float = 10_000.0,
    z_cm_ohm: float = 6_000_000.0,
    freq_hz: float = 1000.0,
    v0_v: float = 0.0,
    gain_err_frac: float = 0.0,
    offset_err_v: float = 0.0,
    lsb_v: float = 0.000125,
    tol_pp: float = 5.0,
) -> VrefMismatchBudget:
    """Evaluate non-ratiometric ADS1115 voltage/duty bias and steady-state blind band.

    Per TI ADS1115 SBAS444, the ADC uses an internal voltage reference bundled
    into gain error (``125 uV/LSB`` on ``+/-4.096 V`` FSR) and is NOT
    ratiometric to ``VDD``. Only Board 1's output rail ``v_b1_v`` drives
    ``V_filt``, so ``vref_mv`` must be set from measured ``V_3V3_B1`` (never
    ``V_3V3_B2``).

    Exact periodic square-wave PWM ripple evaluates to ``0.0 V`` at ``0%`` and
    ``100%`` duty. ``bias_ss_pp`` captures the steady-state rail/divider bias
    ``((v_ss / vref_cfg_v) - duty_frac) * 100`` and intentionally excludes
    ``gain_err_frac`` and ``offset_err_v``. ``linear_wc_bound_pp`` adds
    conservative triangle-inequality worst-case terms covering rail ratio,
    divider loading, RC transient residual ``(|v0 - v_ss| / vref_cfg_v) * exp(-t / tau)``,
    gain error scaled by the settled-voltage upper envelope
    ``(|v_ss| + |v0 - v_ss| * exp(-t / tau)) / vref_cfg_v``, offset error, and
    ``0.5 * LSB`` quantization, guaranteeing ``|diff_raw_pp| <= linear_wc_bound_pp``
    for all valid inputs (including ``D = 0%`` discharging from ``v0 > 0`` and
    ``v_b1_v > vref_cfg_v``). ``mdf_blind_low_pp`` and ``mdf_blind_high_pp``
    give the unclamped steady-state fault band ``[-tol_pp - bias_ss_pp, +tol_pp - bias_ss_pp]``;
    at ``D = 100%``, positive excursions above ``100%`` are physically clamped
    by the actuator rail.
    """
    vb1 = _require_finite_float(v_b1_v, "v_b1_v")
    if vb1 <= 0.0:
        raise ValueError(f"v_b1_v must be > 0, got {vb1}")
    vref_mv_f = _require_finite_float(vref_mv, "vref_mv")
    if vref_mv_f <= 0.0:
        raise ValueError(f"vref_mv must be > 0, got {vref_mv_f}")
    duty = _require_finite_float(duty_pct, "duty_pct")
    if not (0.0 <= duty <= 100.0):
        raise ValueError(f"duty_pct must be in [0, 100], got {duty}")
    t_ms = _require_finite_float(settle_ms, "settle_ms")
    if t_ms < 0.0:
        raise ValueError(f"settle_ms must be >= 0, got {t_ms}")
    tau = _require_finite_float(tau_ms, "tau_ms")
    if tau <= 0.0:
        raise ValueError(f"tau_ms must be > 0, got {tau}")
    r1 = _require_finite_float(r1_ohm, "r1_ohm")
    if r1 < 0.0:
        raise ValueError(f"r1_ohm must be >= 0, got {r1}")
    z_cm = _require_finite_float(z_cm_ohm, "z_cm_ohm")
    if z_cm <= 0.0:
        raise ValueError(f"z_cm_ohm must be > 0, got {z_cm}")
    f_hz = _require_finite_float(freq_hz, "freq_hz")
    if f_hz <= 0.0:
        raise ValueError(f"freq_hz must be > 0, got {f_hz}")
    v0 = _require_finite_float(v0_v, "v0_v")
    g_err = _require_finite_float(gain_err_frac, "gain_err_frac")
    off_v = _require_finite_float(offset_err_v, "offset_err_v")
    lsb = _require_finite_float(lsb_v, "lsb_v")
    if lsb < 0.0:
        raise ValueError(f"lsb_v must be >= 0, got {lsb}")
    tol = _require_finite_float(tol_pp, "tol_pp")
    if tol <= 0.0:
        raise ValueError(f"tol_pp must be > 0, got {tol}")

    vref_v = vref_mv_f / 1000.0
    duty_frac = duty / 100.0
    atten = z_cm / (r1 + z_cm)

    # Exact steady-state square-wave RC peak-to-peak ripple (0.0 at DC rails).
    if 0.0 < duty_frac < 1.0:
        period_ms = 1000.0 / f_hz
        x = period_ms / tau
        denom = 1.0 - math.exp(-x)
        if denom > 1e-12:
            ripple_vpp = (
                vb1
                * atten
                * (1.0 - math.exp(-duty_frac * x))
                * (1.0 - math.exp(-(1.0 - duty_frac) * x))
                / denom
            )
        else:
            ripple_vpp = 0.0
    else:
        ripple_vpp = 0.0

    v_ss = duty_frac * vb1 * atten
    exp_decay = math.exp(-t_ms / tau)
    v_transient_mag = abs(v0 - v_ss) * exp_decay
    v_settled = v_ss + (v0 - v_ss) * exp_decay
    v_meas = v_settled * (1.0 + g_err) + off_v

    raw_duty_pct = (v_meas / vref_v) * 100.0
    clamped_duty_pct = max(0.0, min(100.0, raw_duty_pct))
    diff_raw_pp = raw_duty_pct - duty
    diff_clamped_pp = clamped_duty_pct - duty
    bias_ss_pp = ((v_ss / vref_v) - duty_frac) * 100.0

    v_settled_envelope = abs(v_ss) + v_transient_mag
    linear_wc_bound_pp = 100.0 * (
        duty_frac * abs(1.0 - (vb1 / vref_v))
        + duty_frac * (1.0 - atten)
        + (v_transient_mag / vref_v)
        + (v_settled_envelope / vref_v) * abs(g_err)
        + (abs(off_v) + 0.5 * lsb) / vref_v
    )

    return VrefMismatchBudget(
        v_b1_v=vb1,
        vref_cfg_v=vref_v,
        duty_cmd_pct=duty,
        settle_ms=t_ms,
        tau_ms=tau,
        r1_ohm=r1,
        z_cm_ohm=z_cm,
        freq_hz=f_hz,
        gain_err_frac=g_err,
        offset_err_v=off_v,
        lsb_v=lsb,
        tol_pp=tol,
        divider_atten=atten,
        pwm_ripple_vpp=ripple_vpp,
        v_ss_v=v_ss,
        v_settled_v=v_settled,
        v_meas_v=v_meas,
        raw_duty_pct=raw_duty_pct,
        clamped_duty_pct=clamped_duty_pct,
        diff_raw_pp=diff_raw_pp,
        diff_clamped_pp=diff_clamped_pp,
        bias_ss_pp=bias_ss_pp,
        linear_wc_bound_pp=linear_wc_bound_pp,
        mdf_blind_low_pp=-tol - bias_ss_pp,
        mdf_blind_high_pp=tol - bias_ss_pp,
        false_alarm=abs(diff_clamped_pp) > tol,
        status_tag=STATUS_TAG,
    )


@dataclass(frozen=True, slots=True)
class CusumResult:
    """Trajectory, episode FAR, trend, and autocorrelation diagnostics for CUSUM."""

    s_pos: tuple[float, ...]
    s_neg: tuple[float, ...]
    alarm_indices: tuple[int, ...]
    episode_start_indices: tuple[int, ...]
    first_alarm_index: int | None
    far_per_1000: float
    far_per_24h: float
    episode_far_per_1000: float
    episode_far_per_24h: float
    step_exceedance_per_1000: float
    clean_step_count: int
    reset_on_alarm: bool
    rho1: float
    rho1_detrended: float
    ar1_warning: bool
    linear_trend_slope: float
    linear_trend_r2: float
    linear_trend_warning: bool
    sigma0_effective: float
    k: float
    h: float
    status_tag: str = STATUS_TAG


def cusum_two_sided(
    residuals: Sequence[float],
    sigma0: float,
    k: float = 0.5,
    h: float = 5.0,
    sigma0_floor: float = 0.25,
    *,
    steps_per_24h: int = 288,
    reset_on_alarm: bool = True,
    reset_on_unmask: bool = False,
    freeze_while_masked: bool = False,
    clean_mask: Sequence[bool] | None = None,
) -> CusumResult:
    """Two-sided tabular CUSUM delegating to ``codontrace.claimgate.zero_failure``."""
    base = _zero_failure.cusum_two_sided(
        residuals,
        sigma0=sigma0,
        k=k,
        h=h,
        sigma0_floor=sigma0_floor,
        reset_on_alarm=reset_on_alarm,
        reset_on_unmask=reset_on_unmask,
        freeze_while_masked=freeze_while_masked,
        clean_mask=clean_mask,
        period_steps=steps_per_24h,
    )
    return CusumResult(
        s_pos=base.s_pos,
        s_neg=base.s_neg,
        alarm_indices=base.alarm_indices,
        episode_start_indices=base.episode_start_indices,
        first_alarm_index=base.first_alarm_index,
        far_per_1000=base.far_per_1000,
        far_per_24h=base.far_per_period,
        episode_far_per_1000=base.episode_far_per_1000,
        episode_far_per_24h=base.episode_far_per_period,
        step_exceedance_per_1000=base.step_exceedance_per_1000,
        clean_step_count=base.clean_step_count,
        reset_on_alarm=base.reset_on_alarm,
        rho1=base.rho1,
        rho1_detrended=base.rho1_detrended,
        ar1_warning=base.ar1_warning,
        linear_trend_slope=base.linear_trend_slope,
        linear_trend_r2=base.linear_trend_r2,
        linear_trend_warning=base.linear_trend_warning,
        sigma0_effective=base.sigma0_effective,
        k=base.k,
        h=base.h,
        status_tag=STATUS_TAG,
    )


@dataclass(frozen=True, slots=True)
class DetectabilityFrontierResult:
    """Analytical signal-response POD(delta) detectability frontier."""

    deltas_pp: tuple[float, ...]
    pod_at_delta: tuple[float, ...]
    far_at_zero: float
    high_far_warning: bool
    mdf_90_pp: float | None
    mdf_90_pos_pp: float | None
    mdf_90_neg_pp: float | None
    blind_band_pp: tuple[float, float]
    status_tag: str = STATUS_TAG


def evaluate_detectability_frontier(
    deltas: Sequence[float],
    *,
    tol_pp: float = 5.0,
    bias_pp: float = 0.0,
    noise_sigma_pp: float = 0.25,
    target_pod: float = 0.90,
    duty_cmd_pct: float | None = None,
    clamp_duty_bounds: tuple[float, float] | None = None,
) -> DetectabilityFrontierResult:
    """Evaluate analytical Gaussian ``POD(delta)`` via ``codontrace.claimgate.zero_failure``."""
    base = _zero_failure.evaluate_detectability_frontier(
        deltas,
        tolerance=tol_pp,
        sigma=noise_sigma_pp,
        bias=bias_pp,
        target_pod=target_pod,
        baseline_value=duty_cmd_pct,
        clamp_bounds=clamp_duty_bounds,
    )
    return DetectabilityFrontierResult(
        deltas_pp=base.deltas,
        pod_at_delta=base.pod_at_delta,
        far_at_zero=base.far_at_zero,
        high_far_warning=base.high_far_warning,
        mdf_90_pp=base.mdf_90,
        mdf_90_pos_pp=base.mdf_90_pos,
        mdf_90_neg_pp=base.mdf_90_neg,
        blind_band_pp=base.blind_band,
        status_tag=STATUS_TAG,
    )
