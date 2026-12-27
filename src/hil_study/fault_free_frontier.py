"""Analytical physics and statistical helpers for fault-free claim verification.

Author: parvaz-jamie

Engineering inspiration only — NOT clinical validation, FDA/CE clearance,
IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

All model-based detectability and mismatch budget outputs carry
``STATUS_TAG = "SIM_PHYSICS_MODEL_NOT_BENCH"`` and must NEVER be mixed with
real hardware bench JSONL records.

Verified references:
- Clopper, C. J., & Pearson, E. S. (1934). The use of confidence or fiducial
  limits illustrated in the case of the binomial. Biometrika.
- Hanley, J. A., & Lippman-Hand, A. (1983). If nothing goes wrong, is
  everything all right? Interpreting zero numerators. JAMA.
- Bayley, G. V., & Hammersley, J. M. (1946). The 'effective' number of
  independent observations in an autocorrelated time series. Supplement to the
  Journal of the Royal Statistical Society.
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
- MIL-HDBK-1823A (Nondestructive Evaluation System Reliability Assessment) &
  Berens, A. P. (1989) POD signal-response framing (engineering inspiration).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

STATUS_TAG = "SIM_PHYSICS_MODEL_NOT_BENCH"
_SQRT2 = math.sqrt(2.0)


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

    Computes ``1 - alpha**(1 / n)`` under i.i.d. Bernoulli trials. For serially
    correlated or clustered runs, pass an adjusted effective sample size or
    evaluate at the independent session/cluster level.
    """
    n_i = _require_strict_int(n, "n", min_value=1)
    alpha_f = _require_finite_float(alpha, "alpha")
    if not (0.0 < alpha_f < 1.0):
        raise ValueError(f"alpha must lie strictly in (0, 1), got {alpha_f}")
    return 1.0 - (alpha_f ** (1.0 / n_i))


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
    """Stationary AR(1) effective sample size (Bayley & Hammersley, 1946).

    Uses ``n * (1 - rho1) / (1 + rho1)`` clamped to ``[1.0, float(n)]`` so
    negative lag-1 autocorrelation cannot artificially inflate ``n_eff`` past
    the actual number of observed steps. Rejects ``|rho1| >= 1.0``.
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
    ``100%`` duty. ``linear_wc_bound_pp`` adds conservative worst-case terms
    (rail ratio, divider loading, RC residual, gain error, offset error, and
    ``0.5 * LSB`` quantization) scaled by duty fraction / ``vref_cfg_v``.
    ``mdf_blind_low_pp`` and ``mdf_blind_high_pp`` give the unclamped
    steady-state fault band ``[-tol_pp - bias_ss_pp, +tol_pp - bias_ss_pp]``;
    at ``D=100%``, positive excursions above ``100%`` are physically clamped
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
    v_settled = v_ss + (v0 - v_ss) * math.exp(-t_ms / tau)
    v_meas = v_settled * (1.0 + g_err) + off_v

    raw_duty_pct = (v_meas / vref_v) * 100.0
    clamped_duty_pct = max(0.0, min(100.0, raw_duty_pct))
    diff_raw_pp = raw_duty_pct - duty
    diff_clamped_pp = clamped_duty_pct - duty
    bias_ss_pp = ((v_ss / vref_v) - duty_frac) * 100.0

    linear_wc_bound_pp = 100.0 * (
        duty_frac * abs(1.0 - (vb1 / vref_v))
        + duty_frac * (1.0 - atten)
        + duty_frac * math.exp(-t_ms / tau)
        + duty_frac * abs(g_err)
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


@dataclass(frozen=True, slots=True)
class CusumResult:
    """Trajectory and autocorrelation diagnostics for two-sided tabular CUSUM."""

    s_pos: tuple[float, ...]
    s_neg: tuple[float, ...]
    alarm_indices: tuple[int, ...]
    first_alarm_index: int | None
    far_per_1000: float
    far_per_24h: float
    rho1: float
    ar1_warning: bool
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
) -> CusumResult:
    """Two-sided tabular CUSUM (Page, 1954) with AR(1) ``ARL_0`` warning.

    Nominal i.i.d. ``N(0, 1)`` reference values are ``ARL_0 ~ 465-500`` for
    ``(k=0.5, h=5.0)`` and ``ARL_0 ~ 168`` for ``(k=0.5, h=4.0)``. Because
    serial correlation alters ``ARL_0`` materially (Johnson & Bagshaw, 1974),
    ``ar1_warning`` is set whenever ``|rho1| >= 0.1`` so a pre-whitened
    residual sensitivity check can be performed.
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

    sigma_eff = max(sig0, sig_floor)
    s_pos_list: list[float] = []
    s_neg_list: list[float] = []
    alarms: list[int] = []
    s_p = 0.0
    s_n = 0.0
    for idx, r in enumerate(res):
        z = r / sigma_eff
        s_p = max(0.0, s_p + z - k_f)
        s_n = max(0.0, s_n - z - k_f)
        s_pos_list.append(s_p)
        s_neg_list.append(s_n)
        if max(s_p, s_n) > h_f:
            alarms.append(idx)

    n = float(len(res))
    rho1 = lag1_autocorrelation(res)
    return CusumResult(
        s_pos=tuple(s_pos_list),
        s_neg=tuple(s_neg_list),
        alarm_indices=tuple(alarms),
        first_alarm_index=alarms[0] if alarms else None,
        far_per_1000=(float(len(alarms)) / n) * 1000.0,
        far_per_24h=(float(len(alarms)) / n) * float(day_steps),
        rho1=rho1,
        ar1_warning=abs(rho1) >= 0.1,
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

    Applies the Haldane-Anscombe ``+0.5`` correction (Haldane, 1956; Anscombe,
    1956) to the paired odds ratio ONLY when ``b == 0`` or ``c == 0``. The exact
    binomial p-value always remains uncorrected.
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
        tail = math.fsum(float(math.comb(n_disc, i)) for i in range(m + 1)) * (0.5**n_disc)
        p_val = min(1.0, 2.0 * tail)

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
    mdf_90_pp: float | None
    blind_band_pp: tuple[float, float]
    status_tag: str = STATUS_TAG


def evaluate_detectability_frontier(
    deltas: Sequence[float],
    *,
    tol_pp: float = 5.0,
    bias_pp: float = 0.0,
    noise_sigma_pp: float = 0.25,
    target_pod: float = 0.90,
) -> DetectabilityFrontierResult:
    """Evaluate analytical Gaussian ``POD(delta)`` across fault magnitudes.

    Models ``Y = bias_pp + delta + eps``, ``eps ~ N(0, noise_sigma_pp**2)``,
    alarming when ``|Y| > tol_pp``. ``mdf_90_pp`` returns the smallest
    evaluated ``delta >= 0.0`` achieving ``POD(delta) >= target_pod`` (or
    ``None`` if none reaches ``target_pod``). Tagged strictly with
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

    pods: list[float] = []
    for d in ds:
        mu = bias + d
        if sigma == 0.0:
            p = 1.0 if abs(mu) > tol else 0.0
        else:
            p_upper = _norm_cdf((mu - tol) / sigma)
            p_lower = _norm_cdf((-tol - mu) / sigma)
            p = max(0.0, min(1.0, p_upper + p_lower))
        pods.append(p)

    candidates = [d for d, p in zip(ds, pods, strict=True) if d >= 0.0 and p >= tgt]
    mdf_90 = min(candidates) if candidates else None
    return DetectabilityFrontierResult(
        deltas_pp=ds,
        pod_at_delta=tuple(pods),
        mdf_90_pp=mdf_90,
        blind_band_pp=(-tol - bias, tol - bias),
        status_tag=STATUS_TAG,
    )
