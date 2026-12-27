"""Analytical physics and statistical helpers for fault-free claim verification.

Author: parvaz-jamie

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

STATUS_TAG = "SIM_PHYSICS_MODEL_NOT_BENCH"
_SQRT2 = math.sqrt(2.0)
_LN2 = math.log(2.0)


def _require_strict_int(value: int, name: str, *, min_value: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be a strict int, got {value!r} ({type(value).__name__})")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}")
    return value


def _require_finite_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be numeric, got {value!r} ({type(value).__name__})")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def _norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / _SQRT2)


def exact_zero_numerator_upper(n: int, alpha: float = 0.05) -> float:
    """Exact one-sided Clopper-Pearson upper bound on failure probability for ``0/n``.

    Uses ``-expm1(log(alpha) / n)`` for full floating-point precision through
    ``n >= 1e17`` without catastrophic cancellation. Valid under i.i.d.
    Bernoulli trials; for serially correlated or clustered runs, use
    ``exact_zero_numerator_upper_eff`` as a heuristic sensitivity bound or
    evaluate at the independent session/cluster level.
    """
    n_i = _require_strict_int(n, "n", min_value=1)
    alpha_f = _require_finite_float(alpha, "alpha")
    if not (0.0 < alpha_f < 1.0):
        raise ValueError(f"alpha must lie strictly in (0, 1), got {alpha_f}")
    return -math.expm1(math.log(alpha_f) / float(n_i))


def exact_zero_numerator_upper_eff(n_eff: float, alpha: float = 0.05) -> float:
    """Clopper-Pearson ``0/n_eff`` upper bound using a finite effective sample size.

    Evaluates ``-expm1(log(alpha) / n_eff)`` for finite ``n_eff >= 1.0``. This
    is a sensitivity approximation substituting heuristic ``n_eff`` (e.g.,
    Bayley-Hammersley or Kish) into the exact i.i.d. formula, NOT an exact
    finite-sample tail guarantee for correlated binary sequences.
    """
    n_f = _require_finite_float(n_eff, "n_eff")
    if n_f < 1.0:
        raise ValueError(f"n_eff must be >= 1.0, got {n_f}")
    alpha_f = _require_finite_float(alpha, "alpha")
    if not (0.0 < alpha_f < 1.0):
        raise ValueError(f"alpha must lie strictly in (0, 1), got {alpha_f}")
    return -math.expm1(math.log(alpha_f) / n_f)


def anytime_valid_zero_failure_upper(
    n: int,
    alpha: float = 0.05,
    prior_a: float = 1.0,
    prior_b: float = 1.0,
) -> float:
    """Anytime-valid Beta-binomial mixture martingale upper bound for ``0/n``.

    Under ``X_1, ..., X_n ~ i.i.d. Bernoulli(p)`` and a ``Beta(a, b)`` mixing
    distribution, ``M_n(p) = B(X + a, n - X + b) / (B(a, b) * p^X * (1 - p)^(n - X))``
    is a nonnegative martingale with ``E_p[M_n(p)] = 1`` for every ``p in (0, 1)``.
    By Ville's maximal inequality (Howard, Ramdas, McAuliffe, & Sekhon, 2021),
    ``P_p(exists t >= 1 : M_t(p) >= 1 / alpha) <= alpha``. Observing ``X = 0``
    yields the exact closed-form anytime-valid upper confidence sequence bound:

        ``u_n = -expm1((log(alpha) + log(B(a, n + b) / B(a, b))) / n)``.

    For the uniform prior ``Beta(1, 1)``, ``B(1, n + 1) / B(1, 1) = 1 / (n + 1)``,
    giving ``u_n = 1 - (alpha / (n + 1))^(1 / n)``, which holds uniformly across
    optional stopping times and is strictly wider than fixed-``N``
    Clopper-Pearson ``1 - alpha^(1 / n)``.
    """
    n_i = _require_strict_int(n, "n", min_value=1)
    alpha_f = _require_finite_float(alpha, "alpha")
    if not (0.0 < alpha_f < 1.0):
        raise ValueError(f"alpha must lie strictly in (0, 1), got {alpha_f}")
    a_f = _require_finite_float(prior_a, "prior_a")
    b_f = _require_finite_float(prior_b, "prior_b")
    if a_f <= 0.0:
        raise ValueError(f"prior_a must be > 0, got {a_f}")
    if b_f <= 0.0:
        raise ValueError(f"prior_b must be > 0, got {b_f}")
    log_beta_ratio = (
        math.lgamma(float(n_i) + b_f)
        + math.lgamma(a_f + b_f)
        - math.lgamma(b_f)
        - math.lgamma(float(n_i) + a_f + b_f)
    )
    return -math.expm1((math.log(alpha_f) + log_beta_ratio) / float(n_i))


def wilks_zero_violation_content(n: int, confidence: float = 0.95) -> float:
    """Distribution-free one-sided Wilks (1941) population content for ``0/n``.

    Returns the lower bound ``p = (1 - confidence)**(1 / n)`` on the population
    proportion falling at or below the maximum of ``n`` i.i.d. continuous
    observations at the specified confidence level. Satisfies
    ``wilks_zero_violation_content(n, 1 - alpha) == 1 - exact_zero_numerator_upper(n, alpha)``.
    """
    n_i = _require_strict_int(n, "n", min_value=1)
    conf_f = _require_finite_float(confidence, "confidence")
    if not (0.0 < conf_f < 1.0):
        raise ValueError(f"confidence must lie strictly in (0, 1), got {conf_f}")
    return math.exp(math.log(1.0 - conf_f) / float(n_i))


def rule_of_three_upper(n: int) -> float:
    """Hanley & Lippman-Hand (1983) Rule-of-Three approximation ``3 / n``.

    Approximates the one-sided ``95%`` upper confidence bound for ``0/n`` i.i.d.
    trials. Caveat: overstates/diverges for small ``n`` (e.g., ``3/3 = 1.0`` vs
    exact ``0.63160``, and exceeds ``1.0`` for ``n < 3``) and assumes strict
    independence across trials.
    """
    n_i = _require_strict_int(n, "n", min_value=1)
    return 3.0 / float(n_i)


def effective_sample_size_ar1(n: int, rho1: float) -> float:
    """Stationary AR(1) effective sample size heuristic (Bayley & Hammersley, 1946).

    Computes ``n * (1 - rho1) / (1 + rho1)`` clamped to ``[1.0, float(n)]`` so
    negative lag-1 autocorrelation cannot artificially inflate ``n_eff`` past
    the actual number of observed steps. Rejects ``|rho1| >= 1.0``.

    Note: this is an asymptotic mean-variance heuristic for continuous
    stationary ``AR(1)`` processes, NOT an exact tail bound for binary ``0/N``
    zero-numerator failure-rate inference. For short series (small ``n``), pair
    with ``lag1_autocorr_marriott_pope`` because sample ``r_1`` is biased
    downward.
    """
    n_i = _require_strict_int(n, "n", min_value=1)
    r = _require_finite_float(rho1, "rho1")
    if abs(r) >= 1.0:
        raise ValueError(f"rho1 must satisfy |rho1| < 1.0 for stationarity, got {r}")
    raw = float(n_i) * (1.0 - r) / (1.0 + r)
    return max(1.0, min(float(n_i), raw))


def effective_sample_size_cluster(n_clusters: int, cluster_size: int, icc: float) -> float:
    """Kish exchangeable-cluster effective sample size ``N / (1 + (m - 1) * icc)``."""
    k_c = _require_strict_int(n_clusters, "n_clusters", min_value=1)
    m_c = _require_strict_int(cluster_size, "cluster_size", min_value=1)
    rho = _require_finite_float(icc, "icc")
    if not (0.0 <= rho <= 1.0):
        raise ValueError(f"icc must lie in [0, 1], got {rho}")
    n_total = float(k_c * m_c)
    deff = 1.0 + float(m_c - 1) * rho
    return n_total / deff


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


def lag1_autocorrelation(values: Sequence[float]) -> float:
    """Sample lag-1 autocorrelation; returns ``0.0`` for ``len < 2`` or zero variance."""
    cleaned = [_require_finite_float(v, f"values[{i}]") for i, v in enumerate(values)]
    n = len(cleaned)
    if n < 2:
        return 0.0
    mean = math.fsum(cleaned) / float(n)
    denom = math.fsum((x - mean) ** 2 for x in cleaned)
    if denom == 0.0:
        return 0.0
    numer = math.fsum((cleaned[i] - mean) * (cleaned[i - 1] - mean) for i in range(1, n))
    return numer / denom


def lag1_autocorr_marriott_pope(values: Sequence[float]) -> float:
    """Bias-corrected lag-1 autocorrelation (Marriott & Pope, 1954; Kendall, 1954).

    Inverts the leading ``O(n^-1)`` stationary ``AR(1)`` sample-mean bias
    approximation ``E[r_1] ~ rho - (1 + 3 * rho) / n`` to yield
    ``r1_mp = (n * r1 + 1) / (n - 3)`` for ``n >= 4``, clamped strictly to
    ``(-1 + 1e-9, 1 - 1e-9)`` for stationarity-safe downstream use.
    """
    cleaned = [_require_finite_float(v, f"values[{i}]") for i, v in enumerate(values)]
    n = len(cleaned)
    if n < 4:
        raise ValueError(f"values must have length >= 4 for Marriott-Pope bias correction, got {n}")
    r1 = lag1_autocorrelation(cleaned)
    r1_mp = (float(n) * r1 + 1.0) / float(n - 3)
    bound = 1.0 - 1e-9
    return max(-bound, min(bound, r1_mp))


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
    clean_mask: Sequence[bool] | None = None,
) -> CusumResult:
    """Two-sided tabular CUSUM (Page, 1954) with reset/episode FAR and trend split.

    Nominal i.i.d. ``N(0, 1)`` reference values with ``reset_on_alarm=True``
    are ``ARL_0 ~ 465-500`` for ``(k=0.5, h=5.0)`` (``far_per_1000 ~ 2.0-2.15``)
    and ``ARL_0 ~ 168`` for ``(k=0.5, h=4.0)``. When ``reset_on_alarm=True``,
    ``S_t^+`` and ``S_t^-`` are logged prior to reset and then zeroed after
    each threshold crossing; when ``False``, trajectories accumulate continuously
    while ``episode_start_indices`` tracks distinct alarm-episode onsets.

    When ``clean_mask`` is supplied, ``episode_far_per_1000``,
    ``episode_far_per_24h``, ``step_exceedance_per_1000``, ``rho1``, and the
    trend/AR(1) diagnostics are evaluated strictly over clean steps (returning
    ``nan`` for FAR rates if zero clean steps remain). Deterministic linear
    drift is separated from serial correlation via OLS linear detrending on
    the clean series: ``linear_trend_warning`` flags ``R^2 >= 0.5`` with total
    span ``|slope| * (n_clean - 1) >= 0.5 * sigma0_effective``, while
    ``ar1_warning`` tests ``|rho1_detrended| >= 0.1`` (Johnson & Bagshaw, 1974).
    """
    res = [_require_finite_float(r, f"residuals[{i}]") for i, r in enumerate(residuals)]
    if not res:
        raise ValueError("residuals must be non-empty")
    sig0 = _require_finite_float(sigma0, "sigma0")
    if sig0 < 0.0:
        raise ValueError(f"sigma0 must be >= 0, got {sig0}")
    sig_floor = _require_finite_float(sigma0_floor, "sigma0_floor")
    if sig_floor <= 0.0:
        raise ValueError(f"sigma0_floor must be > 0, got {sig_floor}")
    k_f = _require_finite_float(k, "k")
    if k_f < 0.0:
        raise ValueError(f"k must be >= 0, got {k_f}")
    h_f = _require_finite_float(h, "h")
    if h_f <= 0.0:
        raise ValueError(f"h must be > 0, got {h_f}")
    day_steps = _require_strict_int(steps_per_24h, "steps_per_24h", min_value=1)
    if not isinstance(reset_on_alarm, bool):
        raise TypeError(f"reset_on_alarm must be a strict bool, got {reset_on_alarm!r}")

    if clean_mask is None:
        clean_indices = list(range(len(res)))
    else:
        if len(clean_mask) != len(res):
            raise ValueError(
                f"clean_mask length ({len(clean_mask)}) must match residuals length ({len(res)})"
            )
        for i, flag in enumerate(clean_mask):
            if not isinstance(flag, bool):
                raise TypeError(
                    f"clean_mask[{i}] must be a strict bool, got {flag!r} ({type(flag).__name__})"
                )
        clean_indices = [i for i, flag in enumerate(clean_mask) if flag]

    sigma_eff = max(sig0, sig_floor)
    s_pos_list: list[float] = []
    s_neg_list: list[float] = []
    alarms: list[int] = []
    episode_starts: list[int] = []
    s_p = 0.0
    s_n = 0.0
    in_alarm_prev = False
    for idx, r in enumerate(res):
        z = r / sigma_eff
        s_p = max(0.0, s_p + z - k_f)
        s_n = max(0.0, s_n - z - k_f)
        s_pos_list.append(s_p)
        s_neg_list.append(s_n)
        if max(s_p, s_n) > h_f:
            alarms.append(idx)
            if reset_on_alarm:
                episode_starts.append(idx)
                s_p = 0.0
                s_n = 0.0
                in_alarm_prev = False
            else:
                if not in_alarm_prev:
                    episode_starts.append(idx)
                in_alarm_prev = True
        else:
            in_alarm_prev = False

    clean_set = set(clean_indices)
    n_clean = len(clean_indices)
    if n_clean > 0:
        clean_alarms = sum(1 for i in alarms if i in clean_set)
        clean_episodes = sum(1 for i in episode_starts if i in clean_set)
        n_c_f = float(n_clean)
        step_exc_1000 = (float(clean_alarms) / n_c_f) * 1000.0
        ep_far_1000 = (float(clean_episodes) / n_c_f) * 1000.0
        ep_far_24h = (float(clean_episodes) / n_c_f) * float(day_steps)
    else:
        step_exc_1000 = math.nan
        ep_far_1000 = math.nan
        ep_far_24h = math.nan

    clean_vals = [res[i] for i in clean_indices]
    rho1_raw = lag1_autocorrelation(clean_vals)
    slope = 0.0
    r2 = 0.0
    rho1_det = rho1_raw
    linear_warn = False
    if n_clean >= 3:
        t_mean = 0.5 * float(n_clean - 1)
        y_mean = math.fsum(clean_vals) / float(n_clean)
        s_tt = math.fsum((float(t) - t_mean) ** 2 for t in range(n_clean))
        s_ty = math.fsum((float(t) - t_mean) * (y - y_mean) for t, y in enumerate(clean_vals))
        s_yy = math.fsum((y - y_mean) ** 2 for y in clean_vals)
        if s_tt > 0.0 and s_yy > 0.0:
            slope = s_ty / s_tt
            intercept = y_mean - slope * t_mean
            detrended = [y - (intercept + slope * float(t)) for t, y in enumerate(clean_vals)]
            ss_res = math.fsum(d * d for d in detrended)
            r2 = max(0.0, min(1.0, 1.0 - (ss_res / s_yy)))
            if ss_res <= 1e-24 * max(1.0, s_yy):
                rho1_det = 0.0
            else:
                rho1_det = lag1_autocorrelation(detrended)
            linear_warn = (r2 >= 0.5) and (abs(slope) * float(n_clean - 1) >= 0.5 * sigma_eff)

    return CusumResult(
        s_pos=tuple(s_pos_list),
        s_neg=tuple(s_neg_list),
        alarm_indices=tuple(alarms),
        episode_start_indices=tuple(episode_starts),
        first_alarm_index=alarms[0] if alarms else None,
        far_per_1000=ep_far_1000,
        far_per_24h=ep_far_24h,
        episode_far_per_1000=ep_far_1000,
        episode_far_per_24h=ep_far_24h,
        step_exceedance_per_1000=step_exc_1000,
        clean_step_count=n_clean,
        reset_on_alarm=reset_on_alarm,
        rho1=rho1_raw,
        rho1_detrended=rho1_det,
        ar1_warning=abs(rho1_det) >= 0.1,
        linear_trend_slope=slope,
        linear_trend_r2=r2,
        linear_trend_warning=linear_warn,
        sigma0_effective=sigma_eff,
        k=k_f,
        h=h_f,
        status_tag=STATUS_TAG,
    )


@dataclass(frozen=True, slots=True)
class McNemarResult:
    """Exact two-sided binomial McNemar test result."""

    a: int
    b: int
    c: int
    d: int
    p_value: float
    odds_ratio: float
    haldane_anscombe_applied: bool


def exact_mcnemar_test(a: int, b: int, c: int, d: int) -> McNemarResult:
    """Exact two-sided binomial McNemar test (1947) on paired ``2x2`` counts.

    Evaluates exact binomial tail probabilities in log space using
    ``math.lgamma`` and log-sum-exp so arbitrarily large discordant totals
    (including ``b + c >= 1029``) never raise ``OverflowError`` and remain
    strictly finite. Applies the Haldane-Anscombe ``+0.5`` continuity
    correction (Haldane, 1956; Anscombe, 1956) to the paired odds ratio ONLY
    when ``b == 0`` or ``c == 0`` (yielding ``OR = 1.0`` by convention when
    ``b == c == 0``). The exact binomial p-value always remains uncorrected.
    """
    a_i = _require_strict_int(a, "a", min_value=0)
    b_i = _require_strict_int(b, "b", min_value=0)
    c_i = _require_strict_int(c, "c", min_value=0)
    d_i = _require_strict_int(d, "d", min_value=0)

    n_disc = b_i + c_i
    if n_disc == 0:
        p_val = 1.0
    else:
        m = min(b_i, c_i)
        ln_n_fact = math.lgamma(float(n_disc) + 1.0)
        n_ln2 = float(n_disc) * _LN2
        log_terms = [
            ln_n_fact - math.lgamma(float(i) + 1.0) - math.lgamma(float(n_disc - i) + 1.0) - n_ln2
            for i in range(m + 1)
        ]
        log_max = max(log_terms)
        log_tail = log_max + math.log(math.fsum(math.exp(lt - log_max) for lt in log_terms))
        p_val = 1.0 if log_tail >= -_LN2 else math.exp(_LN2 + log_tail)

    if b_i == 0 or c_i == 0:
        odds_ratio = (float(b_i) + 0.5) / (float(c_i) + 0.5)
        corrected = True
    else:
        odds_ratio = float(b_i) / float(c_i)
        corrected = False

    return McNemarResult(
        a=a_i,
        b=b_i,
        c=c_i,
        d=d_i,
        p_value=p_val,
        odds_ratio=odds_ratio,
        haldane_anscombe_applied=corrected,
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
    """Evaluate analytical Gaussian ``POD(delta)`` across fault magnitudes.

    Models ``Y = duty_cmd + bias_pp + delta + eps``, ``eps ~ N(0, noise_sigma_pp**2)``
    (optionally clipped to ``clamp_duty_bounds = (lo, hi)`` when ``duty_cmd_pct``
    is supplied to capture physical ``[0, 100]`` actuator saturation), alarming
    when ``|Y - duty_cmd| > tol_pp``.

    ``mdf_90_pp`` (alias of ``mdf_90_pos_pp``) and ``mdf_90_neg_pp`` report the
    directional **plug-in ``a_90``** point estimates (NOT confidence-bounded
    ``a_90/95`` limits from ``MIL-HDBK-1823A``): smallest evaluated ``delta > 0``
    and largest evaluated ``delta < 0`` achieving ``POD(delta) >= target_pod``.
    When ``far_at_zero = POD(0.0) >= target_pod``, ``high_far_warning`` is set
    to ``True`` and all MDF fields return ``None``. Tagged strictly with
    ``SIM_PHYSICS_MODEL_NOT_BENCH``.
    """
    ds = tuple(_require_finite_float(d, f"deltas[{i}]") for i, d in enumerate(deltas))
    if not ds:
        raise ValueError("deltas must be non-empty")
    tol = _require_finite_float(tol_pp, "tol_pp")
    if tol <= 0.0:
        raise ValueError(f"tol_pp must be > 0, got {tol}")
    bias = _require_finite_float(bias_pp, "bias_pp")
    sigma = _require_finite_float(noise_sigma_pp, "noise_sigma_pp")
    if sigma < 0.0:
        raise ValueError(f"noise_sigma_pp must be >= 0, got {sigma}")
    tgt = _require_finite_float(target_pod, "target_pod")
    if not (0.0 < tgt <= 1.0):
        raise ValueError(f"target_pod must lie in (0, 1], got {tgt}")

    bounds: tuple[float, float] | None = None
    cmd_pct: float | None = None
    if clamp_duty_bounds is not None:
        if duty_cmd_pct is None:
            raise ValueError("duty_cmd_pct must be provided when clamp_duty_bounds is set")
        if len(clamp_duty_bounds) != 2:
            raise ValueError("clamp_duty_bounds must be a (lo, hi) pair")
        lo = _require_finite_float(clamp_duty_bounds[0], "clamp_duty_bounds[0]")
        hi = _require_finite_float(clamp_duty_bounds[1], "clamp_duty_bounds[1]")
        if lo >= hi:
            raise ValueError(f"clamp_duty_bounds must satisfy lo < hi, got ({lo}, {hi})")
        cmd_pct = _require_finite_float(duty_cmd_pct, "duty_cmd_pct")
        if not (lo <= cmd_pct <= hi):
            raise ValueError(
                f"duty_cmd_pct ({cmd_pct}) must lie within clamp_duty_bounds ({lo}, {hi})"
            )
        bounds = (lo, hi)
    elif duty_cmd_pct is not None:
        cmd_pct = _require_finite_float(duty_cmd_pct, "duty_cmd_pct")

    def _pod_single(delta: float) -> float:
        mu = bias + delta
        if bounds is not None and cmd_pct is not None:
            lo_b, hi_b = bounds
            upper_thresh = cmd_pct + tol
            lower_thresh = cmd_pct - tol
            mu_y = cmd_pct + mu
            if sigma == 0.0:
                y_clamped = max(lo_b, min(hi_b, mu_y))
                return 1.0 if abs(y_clamped - cmd_pct) > tol else 0.0
            if upper_thresh >= hi_b:
                p_upper = 0.0
            elif upper_thresh < lo_b:
                p_upper = 1.0
            else:
                p_upper = _norm_cdf((mu_y - upper_thresh) / sigma)
            if lower_thresh <= lo_b:
                p_lower = 0.0
            elif lower_thresh > hi_b:
                p_lower = 1.0
            else:
                p_lower = _norm_cdf((lower_thresh - mu_y) / sigma)
            return max(0.0, min(1.0, p_upper + p_lower))

        if sigma == 0.0:
            return 1.0 if abs(mu) > tol else 0.0
        p_upper = _norm_cdf((mu - tol) / sigma)
        p_lower = _norm_cdf((-tol - mu) / sigma)
        return max(0.0, min(1.0, p_upper + p_lower))

    far_at_zero = _pod_single(0.0)
    high_far_warning = far_at_zero >= tgt
    pods = tuple(_pod_single(d) for d in ds)

    if high_far_warning:
        mdf_pos = None
        mdf_neg = None
    else:
        pos_candidates = [d for d, p in zip(ds, pods, strict=True) if d > 0.0 and p >= tgt]
        neg_candidates = [d for d, p in zip(ds, pods, strict=True) if d < 0.0 and p >= tgt]
        mdf_pos = min(pos_candidates) if pos_candidates else None
        mdf_neg = max(neg_candidates) if neg_candidates else None

    return DetectabilityFrontierResult(
        deltas_pp=ds,
        pod_at_delta=pods,
        far_at_zero=far_at_zero,
        high_far_warning=high_far_warning,
        mdf_90_pp=mdf_pos,
        mdf_90_pos_pp=mdf_pos,
        mdf_90_neg_pp=mdf_neg,
        blind_band_pp=(-tol - bias, tol - bias),
        status_tag=STATUS_TAG,
    )
