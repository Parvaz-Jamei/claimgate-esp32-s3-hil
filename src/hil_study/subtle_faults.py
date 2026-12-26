"""Subtle and baseline HIL fault-injection suite plus step/episode detection metrics.

Covers both hard baseline hardware faults (``mode=1`` stuck-low, ``mode=2`` stuck-high,
``mode=3`` 2 kHz frequency glitch) and challenging subtle faults designed to expose
threshold blind-spots, ramp latency, near-rail edge-sampling fragility, dropouts, and CGM
compression artifacts:
- ``gradual_drift``: multi-slope duty/rate drift crossing the 5 pp detection boundary.
- ``partial_offset``: constant sub-rail offsets (±3%, ±6%, ±10% duty or ±15/±30 mg/dL CGM bias).
- ``intermittent_dropout``: locked bursty drop/recovery windows.
- ``near_rail_glitch``: structured sweep over ``duty_cmd in {1..4, 1019..1022}``
  motivated by the v6 near-rail observation at ``seed=1011, k=173``.
- ``pisa_compression``: CGM pressure-induced sensor attenuation (Baysal et al., 2014,
  J. Diabetes Sci. Technol. 8(6):1091-1096, PMID 25316716,
  DOI 10.1177/1932296814553267).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hil_study.cgm_model import MAX_CGM_MG_DL, MIN_CGM_MG_DL, PisaEvent

PWM_MAX_DUTY = 1023
DUTY_TOLERANCE_PP = 5.0
STEP_MINUTES_DEFAULT = 5.0

NEAR_RAIL_SWEEP_DUTIES: tuple[int, ...] = (1, 2, 3, 4, 1019, 1020, 1021, 1022)
GRADUAL_DRIFT_SLOPES_PP_PER_STEP: tuple[float, ...] = (0.25, 0.5, 1.0, 2.0)
PARTIAL_OFFSET_DUTY_PP: tuple[float, ...] = (-10.0, -6.0, -3.0, 3.0, 6.0, 10.0)
PARTIAL_OFFSET_CGM_MG_DL: tuple[float, ...] = (-30.0, -15.0, 15.0, 30.0)


@dataclass(frozen=True, slots=True)
class FaultScenario:
    """Declarative specification for one deterministic HIL or CGM fault scenario."""

    name: str
    family: str  # "baseline" | "gradual_drift" | "partial_offset" | "intermittent_dropout" | "near_rail_glitch" | "pisa_compression"
    channel: str  # "actuator" | "cgm"
    start_step: int
    end_step: int  # exclusive
    parameters: dict[str, Any]


def build_default_subtle_fault_suite(
    *,
    window_start: int = 144,
    window_end: int = 168,
) -> tuple[FaultScenario, ...]:
    """Return the locked v2 fault scenario catalog (baseline + subtle faults)."""
    scenarios: list[FaultScenario] = [
        FaultScenario("stuck_low_mode1", "baseline", "actuator", window_start, window_end, {"mode": 1, "duty_override": 0}),
        FaultScenario("stuck_high_mode2", "baseline", "actuator", window_start, window_end, {"mode": 2, "duty_override": PWM_MAX_DUTY}),
        FaultScenario("freq_glitch_mode3", "baseline", "actuator", window_start, window_end, {"mode": 3, "freq_hz": 2000}),
    ]
    for slope in GRADUAL_DRIFT_SLOPES_PP_PER_STEP:
        scenarios.append(
            FaultScenario(
                f"gradual_drift_{slope:.2f}pp",
                "gradual_drift",
                "actuator",
                window_start,
                window_end,
                {"slope_pp_per_step": slope, "threshold_pp": DUTY_TOLERANCE_PP},
            )
        )
    for offset in PARTIAL_OFFSET_DUTY_PP:
        tag = f"pos{abs(offset):.0f}pp" if offset > 0 else f"neg{abs(offset):.0f}pp"
        scenarios.append(
            FaultScenario(
                f"partial_offset_duty_{tag}",
                "partial_offset",
                "actuator",
                window_start,
                window_end,
                {"duty_offset_pp": offset, "threshold_pp": DUTY_TOLERANCE_PP},
            )
        )
    for bias in PARTIAL_OFFSET_CGM_MG_DL:
        tag = f"pos{abs(bias):.0f}mgdl" if bias > 0 else f"neg{abs(bias):.0f}mgdl"
        scenarios.append(
            FaultScenario(
                f"partial_offset_cgm_{tag}",
                "partial_offset",
                "cgm",
                window_start,
                window_end,
                {"cgm_bias_mg_dl": bias},
            )
        )
    scenarios.append(
        FaultScenario(
            "intermittent_dropout_bursts",
            "intermittent_dropout",
            "cgm",
            window_start,
            window_end,
            {"burst_on_steps": 3, "burst_off_steps": 3},
        )
    )
    scenarios.append(
        FaultScenario(
            "near_rail_glitch_sweep",
            "near_rail_glitch",
            "actuator",
            window_start,
            window_start + len(NEAR_RAIL_SWEEP_DUTIES),
            {"duties": list(NEAR_RAIL_SWEEP_DUTIES), "notch_us": 5.0},
        )
    )
    scenarios.append(
        FaultScenario(
            "pisa_compression_low",
            "pisa_compression",
            "cgm",
            window_start,
            window_end,
            {
                "depth_mg_dl": 50.0,
                "duration_steps": 12,
                "onset_tau_steps": 0.8,
                "recovery_tau_steps": 1.5,
                "citation_pmid": "25316716",
                "citation_doi": "10.1177/1932296814553267",
            },
        )
    )
    return tuple(scenarios)


def inject_actuator_fault(
    scenario: FaultScenario,
    step: int,
    duty_cmd: int,
    freq_hz: float = 1000.0,
) -> tuple[float, float, bool]:
    """Apply an actuator-channel fault scenario at ``step``.

    Returns ``(measured_duty_pct, measured_freq_hz, ground_truth_fault_active)``.
    """
    cmd_pct = (max(0, min(PWM_MAX_DUTY, int(duty_cmd))) / PWM_MAX_DUTY) * 100.0
    if not (scenario.start_step <= step < scenario.end_step):
        return cmd_pct, freq_hz, False

    elapsed = step - scenario.start_step
    fam = scenario.family
    if fam == "baseline":
        mode = int(scenario.parameters["mode"])
        if mode == 1:
            return 0.0, 0.0, True
        if mode == 2:
            return 100.0, 0.0, True
        if mode == 3:
            return cmd_pct, float(scenario.parameters.get("freq_hz", 2000.0)), True
    if fam == "gradual_drift":
        slope = float(scenario.parameters["slope_pp_per_step"])
        drifted = max(0.0, min(100.0, cmd_pct + slope * (elapsed + 1)))
        return drifted, freq_hz, True
    if fam == "partial_offset":
        offset = float(scenario.parameters["duty_offset_pp"])
        shifted = max(0.0, min(100.0, cmd_pct + offset))
        return shifted, freq_hz, True
    if fam == "near_rail_glitch":
        # Stuck opposite rail on commanded near-rail band to stress majority voting.
        # Callers must synchronize duty_cmd to duties[elapsed % len(duties)] when evaluating
        # guard_check_step() so expected near-rail polarity matches the injected notch.
        duties = scenario.parameters["duties"]
        forced_cmd = int(duties[elapsed % len(duties)])
        meas = 100.0 if forced_cmd < 5 else 0.0
        return meas, 0.0, True
    raise ValueError(f"Unsupported actuator fault family: {fam}")


def _clamp_cgm(val: float) -> float:
    return max(MIN_CGM_MG_DL, min(MAX_CGM_MG_DL, val))


def inject_cgm_fault(
    scenario: FaultScenario,
    step: int,
    g_cgm_mg_dl: float,
) -> tuple[float | None, bool]:
    """Apply a CGM-channel fault scenario at ``step``.

    Returns ``(observed_g_cgm_or_none, ground_truth_fault_active)``. Non-dropped faulted
    samples are clamped to ``[MIN_CGM_MG_DL, MAX_CGM_MG_DL]`` (40..400 mg/dL) matching
    ``CGMSensorModel``. Note: ``intermittent_dropout`` alternates on/off bursts, so
    episode-level metrics count each contiguous dropout burst as its own episode rather
    than merging the whole scenario window into one episode.
    """
    if not (scenario.start_step <= step < scenario.end_step):
        return g_cgm_mg_dl, False
    fam = scenario.family
    elapsed = step - scenario.start_step
    if fam == "partial_offset":
        bias = float(scenario.parameters["cgm_bias_mg_dl"])
        return _clamp_cgm(g_cgm_mg_dl + bias), True
    if fam == "intermittent_dropout":
        on = int(scenario.parameters["burst_on_steps"])
        off = int(scenario.parameters["burst_off_steps"])
        cycle = max(1, on + off)
        is_drop = (elapsed % cycle) < on
        return (None if is_drop else _clamp_cgm(g_cgm_mg_dl)), is_drop
    if fam == "pisa_compression":
        ev = PisaEvent(
            start_step=scenario.start_step,
            duration_steps=int(scenario.parameters["duration_steps"]),
            depth_mg_dl=float(scenario.parameters["depth_mg_dl"]),
            onset_tau_steps=float(scenario.parameters.get("onset_tau_steps", 0.8)),
            recovery_tau_steps=float(scenario.parameters.get("recovery_tau_steps", 1.5)),
        )
        drop = ev.attenuation_at(step)
        return _clamp_cgm(g_cgm_mg_dl - drop), drop > 0.0
    raise ValueError(f"Unsupported CGM fault family: {fam}")


def majority_vote_level(samples: Sequence[int]) -> int:
    """Return majority digital level (0 or 1); ties fail safe to 0 matching firmware v2."""
    if not samples:
        raise ValueError("samples must be non-empty")
    ones = sum(1 for s in samples if s)
    return 1 if ones * 2 > len(samples) else 0


def guard_check_step(
    duty_cmd: int,
    measured_duty_pct: float,
    measured_freq_hz: float,
    level_samples: Sequence[int] | None = None,
    *,
    duty_tol_pp: float = DUTY_TOLERANCE_PP,
    min_freq_hz: float = 950.0,
    max_freq_hz: float = 1050.0,
    rail_margin: int = 5,
) -> tuple[bool, bool]:
    """Evaluate per-step fault detection matching firmware v2 semantics.

    Returns ``(detected, guard_skipped)``:
    - Exact rails (``duty_cmd == 0`` or ``duty_cmd == PWM_MAX_DUTY``): verifies measured
      level matches commanded rail (no false positives on healthy hypo-suspend 0%).
    - Near-rail bands (``1..rail_margin-1`` or ``PWM_MAX_DUTY-rail_margin+1..PWM_MAX_DUTY-1``):
      uses majority voting over ``level_samples`` when supplied instead of a single read.
    - Interior band: checks both duty tolerance and frequency window.
    """
    cmd_pct = (duty_cmd / PWM_MAX_DUTY) * 100.0
    duty_fault = abs(measured_duty_pct - cmd_pct) > duty_tol_pp

    if duty_cmd == 0:
        lvl = majority_vote_level(level_samples) if level_samples else (1 if measured_duty_pct >= 50.0 else 0)
        return (lvl != 0 or duty_fault), False
    if duty_cmd == PWM_MAX_DUTY:
        lvl = majority_vote_level(level_samples) if level_samples else (1 if measured_duty_pct >= 50.0 else 0)
        return (lvl != 1 or duty_fault), False

    near_low = 0 < duty_cmd < rail_margin
    near_high = (PWM_MAX_DUTY - rail_margin) < duty_cmd < PWM_MAX_DUTY
    if near_low or near_high:
        if level_samples:
            lvl = majority_vote_level(level_samples)
            expected = 0 if near_low else 1
            return (lvl != expected or duty_fault), False
        return duty_fault, True

    freq_fault = measured_freq_hz > 0.0 and not (min_freq_hz <= measured_freq_hz <= max_freq_hz)
    no_edge_fault = measured_freq_hz == 0.0
    return (duty_fault or freq_fault or no_edge_fault), False


def _contiguous_episodes(flags: Sequence[bool]) -> list[tuple[int, int]]:
    episodes: list[tuple[int, int]] = []
    start: int | None = None
    for idx, flag in enumerate(flags):
        if flag and start is None:
            start = idx
        elif not flag and start is not None:
            episodes.append((start, idx))
            start = None
    if start is not None:
        episodes.append((start, len(flags)))
    return episodes


def _quantile(sorted_vals: Sequence[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = q * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    frac = pos - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


def compute_detection_metrics(
    truth_episodes: Sequence[Sequence[bool]],
    detected_episodes: Sequence[Sequence[bool]],
    *,
    guard_skipped_episodes: Sequence[Sequence[bool]] | None = None,
    step_minutes: float = STEP_MINUTES_DEFAULT,
) -> dict[str, Any]:
    """Compute step-level and episode-level Precision/Recall/F1, TTD, FAR, and guard coverage.

    Inputs are aligned per-run/per-seed sequences of booleans (each inner sequence
    is one continuous trace of length ``n_steps``).
    """
    if len(truth_episodes) != len(detected_episodes):
        raise ValueError("truth_episodes and detected_episodes must have identical length")
    if guard_skipped_episodes is not None and len(guard_skipped_episodes) != len(truth_episodes):
        raise ValueError("guard_skipped_episodes must match truth_episodes length")

    tp = fp = fn = tn = 0
    ep_tp = ep_fp = ep_fn = 0
    clean_steps = 0
    total_steps = 0
    skipped_steps = 0
    ttd_steps: list[float] = []

    for idx, (truth, det) in enumerate(zip(truth_episodes, detected_episodes, strict=True)):
        if len(truth) != len(det):
            raise ValueError(f"trace {idx} length mismatch: {len(truth)} != {len(det)}")
        skip_seq = guard_skipped_episodes[idx] if guard_skipped_episodes is not None else [False] * len(truth)
        if len(skip_seq) != len(truth):
            raise ValueError(f"guard_skipped trace {idx} length mismatch")

        for t_flag, d_flag, s_flag in zip(truth, det, skip_seq, strict=True):
            total_steps += 1
            if s_flag:
                skipped_steps += 1
            if t_flag and d_flag:
                tp += 1
            elif not t_flag and d_flag:
                fp += 1
            elif t_flag and not d_flag:
                fn += 1
            else:
                tn += 1
            if not t_flag:
                clean_steps += 1

        t_eps = _contiguous_episodes(truth)
        d_eps = _contiguous_episodes(det)
        matched_det: set[int] = set()
        for t_start, t_end in t_eps:
            first_hit: int | None = None
            for k in range(t_start, t_end):
                if det[k]:
                    first_hit = k
                    break
            if first_hit is not None:
                ep_tp += 1
                ttd_steps.append(float(first_hit - t_start))
                for d_idx, (d_start, d_end) in enumerate(d_eps):
                    if d_start < t_end and d_end > t_start:
                        matched_det.add(d_idx)
            else:
                ep_fn += 1
        ep_fp += len(d_eps) - len(matched_det)

    def _prf(tp_v: int, fp_v: int, fn_v: int) -> tuple[float, float, float]:
        prec = tp_v / (tp_v + fp_v) if (tp_v + fp_v) > 0 else 0.0
        rec = tp_v / (tp_v + fn_v) if (tp_v + fn_v) > 0 else 0.0
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        return prec, rec, f1

    s_prec, s_rec, s_f1 = _prf(tp, fp, fn)
    e_prec, e_rec, e_f1 = _prf(ep_tp, ep_fp, ep_fn)

    clean_hours = (clean_steps * step_minutes) / 60.0
    far_per_24h = (fp / clean_hours) * 24.0 if clean_hours > 0.0 else 0.0
    far_per_1000 = (fp / clean_steps) * 1000.0 if clean_steps > 0 else 0.0

    ttd_sorted = sorted(ttd_steps)
    med_steps = _quantile(ttd_sorted, 0.5)
    q25_steps = _quantile(ttd_sorted, 0.25)
    q75_steps = _quantile(ttd_sorted, 0.75)

    skip_rate = (skipped_steps / total_steps) if total_steps > 0 else 0.0
    coverage = 1.0 - skip_rate

    return {
        "step_level": {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "precision": round(s_prec, 6),
            "recall": round(s_rec, 6),
            "f1": round(s_f1, 6),
        },
        "episode_level": {
            "tp": ep_tp,
            "fp": ep_fp,
            "fn": ep_fn,
            "precision": round(e_prec, 6),
            "recall": round(e_rec, 6),
            "f1": round(e_f1, 6),
        },
        "ttd": {
            "n_detected_episodes": len(ttd_sorted),
            "median_steps": None if med_steps is None else round(med_steps, 4),
            "q25_steps": None if q25_steps is None else round(q25_steps, 4),
            "q75_steps": None if q75_steps is None else round(q75_steps, 4),
            "median_min": None if med_steps is None else round(med_steps * step_minutes, 4),
            "q25_min": None if q25_steps is None else round(q25_steps * step_minutes, 4),
            "q75_min": None if q75_steps is None else round(q75_steps * step_minutes, 4),
        },
        "false_alarm_rate": {
            "clean_steps": clean_steps,
            "per_24h": round(far_per_24h, 6),
            "per_1000_clean_steps": round(far_per_1000, 6),
        },
        "guard": {
            "total_steps": total_steps,
            "skipped_steps": skipped_steps,
            "skip_rate": round(skip_rate, 6),
            "coverage_rate": round(coverage, 6),
        },
    }
