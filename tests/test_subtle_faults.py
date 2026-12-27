"""Unit tests for the subtle/baseline fault suite and step/episode detection metrics.

Scientific background:
Hard stuck-rail faults (0%/100%) are straightforward to detect with a threshold guard.
Realistic closed-loop safety validation also probes gradual sub-threshold drifts,
partial offsets, intermittent packet dropouts, near-rail PWM notches (motivated by
v6 seed=1011, k=173), and CGM PISA compression artifacts (Baysal et al., 2014,
PMID 25316716), evaluated via Precision, Recall, F1, Time-to-Detection (TTD),
False Alarm Rate (FAR per 24 h and per 1,000 clean steps), and guard coverage.
"""

from __future__ import annotations

import math

from hil_study.subtle_faults import (
    NEAR_RAIL_SWEEP_DUTIES,
    PWM_MAX_DUTY,
    build_default_subtle_fault_suite,
    compute_detection_metrics,
    guard_check_step,
    inject_actuator_fault,
    inject_cgm_fault,
    majority_vote_level,
)


def test_default_suite_covers_all_required_fault_families() -> None:
    """Verify baseline modes 1/2/3 plus all five subtle fault families are locked."""
    suite = build_default_subtle_fault_suite()
    families = {s.family for s in suite}
    assert families == {
        "baseline",
        "gradual_drift",
        "partial_offset",
        "intermittent_dropout",
        "near_rail_glitch",
        "pisa_compression",
    }
    near_rail = next(s for s in suite if s.family == "near_rail_glitch")
    assert tuple(near_rail.parameters["duties"]) == NEAR_RAIL_SWEEP_DUTIES
    pisa = next(s for s in suite if s.family == "pisa_compression")
    assert pisa.parameters["citation_pmid"] == "25316716"


def test_exact_detection_metrics_on_synthetic_trace() -> None:
    """Verify exact Precision, Recall, F1, TTD, FAR/24h, FAR/1000, and guard skip rate."""
    # Two traces of 20 steps (5 min/step -> 100 min each):
    # Trace 0: fault at [5, 10), detected at [7, 10) -> TP=3, FN=2, TTD=2 steps (10 min), FP=1 at k=2
    # Trace 1: fault at [4, 8), missed completely -> FN=4, guard skipped on 2 steps
    truth = [
        [5 <= k < 10 for k in range(20)],
        [4 <= k < 8 for k in range(20)],
    ]
    detected = [
        [(k == 2) or (7 <= k < 10) for k in range(20)],
        [False] * 20,
    ]
    skipped = [
        [False] * 20,
        [k in (0, 1) for k in range(20)],
    ]
    metrics = compute_detection_metrics(
        truth,
        detected,
        guard_skipped_episodes=skipped,
        step_minutes=5.0,
    )
    sl = metrics["step_level"]
    assert (sl["tp"], sl["fp"], sl["fn"], sl["tn"]) == (3, 1, 6, 30)
    assert math.isclose(sl["precision"], 3 / 4, abs_tol=1e-6)
    assert math.isclose(sl["recall"], 3 / 9, abs_tol=1e-6)
    assert math.isclose(sl["f1"], 2 * (3 / 4) * (3 / 9) / ((3 / 4) + (3 / 9)), abs_tol=1e-6)

    el = metrics["episode_level"]
    assert (el["tp"], el["fp"], el["fn"]) == (1, 1, 1)
    assert metrics["ttd"]["median_steps"] == 2.0
    assert metrics["ttd"]["median_min"] == 10.0

    # Clean steps = 15 + 16 = 31; 1 FP -> 32.258/1000 clean steps.
    far = metrics["false_alarm_rate"]
    assert far["clean_steps"] == 31
    assert math.isclose(far["per_1000_clean_steps"], 1000.0 / 31.0, abs_tol=1e-4)
    clean_hours = (31 * 5.0) / 60.0
    assert math.isclose(far["per_24h"], (1.0 / clean_hours) * 24.0, abs_tol=1e-4)

    assert math.isclose(metrics["guard"]["skip_rate"], 2.0 / 40.0, abs_tol=1e-6)
    assert math.isclose(metrics["guard"]["coverage_rate"], 38.0 / 40.0, abs_tol=1e-6)


def test_rail_handling_and_near_rail_majority_vote() -> None:
    """Verify healthy hypo-suspend 0% raises zero false alarms and majority vote resists notches."""
    # Healthy exact 0% rail (hypo suspend): no fault, not skipped (odd 17-sample window).
    det0, skip0 = guard_check_step(0, 0.0, 0.0, level_samples=[0] * 17)
    assert det0 is False and skip0 is False
    # Stuck-HIGH when commanding 0% rail IS detected.
    det_hi, _ = guard_check_step(0, 100.0, 0.0, level_samples=[1] * 17)
    assert det_hi is True
    # Near-rail duty_cmd=2 with 1 stray high notch in 17 samples stays clean via majority vote.
    notch_samples = [0] * 16 + [1]
    assert majority_vote_level(notch_samples) == 0
    det_nr, skip_nr = guard_check_step(2, 0.2, 1000.0, level_samples=notch_samples)
    assert det_nr is False and skip_nr is False
    # Even-length tie fails safe to 0 (LOW / insulin-off), matching firmware strict '>' check.
    assert majority_vote_level([0, 1]) == 0
    assert majority_vote_level([0] * 8 + [1] * 8) == 0
    assert majority_vote_level([0] * 7 + [1] * 9) == 1
    # Near-rail duty_cmd=1021 stuck LOW triggers fault.
    det_nr_bad, _ = guard_check_step(PWM_MAX_DUTY - 2, 0.0, 0.0, level_samples=[0] * 17)
    assert det_nr_bad is True


def test_subtle_fault_injectors_gradual_partial_dropout_pisa() -> None:
    """Verify injection behavior across gradual drift, partial offset, dropout, and PISA."""
    suite = {s.name: s for s in build_default_subtle_fault_suite(window_start=10, window_end=22)}

    # Gradual drift at 1.0 pp/step crosses 5 pp threshold at elapsed=5 (step 15), not lag 0.
    d0, _, active0 = inject_actuator_fault(suite["gradual_drift_1.00pp"], 10, 512)
    d5, _, active5 = inject_actuator_fault(suite["gradual_drift_1.00pp"], 15, 512)
    cmd_pct = (512 / PWM_MAX_DUTY) * 100.0
    assert active0 and abs(d0 - cmd_pct) < 5.0
    assert active5 and abs(d5 - cmd_pct) > 5.0

    # Partial duty offset -6 pp shifts cleanly and is detected (> 5 pp).
    d_off, _, _ = inject_actuator_fault(suite["partial_offset_duty_neg6pp"], 12, 512)
    assert math.isclose(d_off, cmd_pct - 6.0, abs_tol=1e-6)

    # Intermittent dropout emits None for burst_on=3, valid for burst_off=3.
    v_drop, is_drop = inject_cgm_fault(suite["intermittent_dropout_bursts"], 10, 120.0)
    v_ok, is_drop_ok = inject_cgm_fault(suite["intermittent_dropout_bursts"], 13, 120.0)
    assert v_drop is None and is_drop is True
    assert v_ok == 120.0 and is_drop_ok is False

    # PISA compression lowers observed CGM glucose transiently and clamps to [40, 400] mg/dL.
    v_pisa, pisa_active = inject_cgm_fault(suite["pisa_compression_low"], 12, 115.0)
    assert pisa_active is True and v_pisa is not None and v_pisa < 75.0
    v_pisa_low, _ = inject_cgm_fault(suite["pisa_compression_low"], 15, 55.0)
    assert v_pisa_low == 40.0
    v_bias_low, _ = inject_cgm_fault(suite["partial_offset_cgm_neg30mgdl"], 12, 50.0)
    assert v_bias_low == 40.0
    v_bias_hi, _ = inject_cgm_fault(suite["partial_offset_cgm_pos30mgdl"], 12, 390.0)
    assert v_bias_hi == 400.0
    assert inject_cgm_fault(suite["pisa_compression_low"], 5, 115.0) == (115.0, False)


def test_guard_check_step_default_frequency_band() -> None:
    """Default frequency bounds match firmware v2/Board 2 guard band [850, 1150] Hz."""
    mid_duty = 512
    mid_pct = (mid_duty / PWM_MAX_DUTY) * 100.0
    assert guard_check_step(mid_duty, mid_pct, 850.0) == (False, False)
    assert guard_check_step(mid_duty, mid_pct, 1150.0) == (False, False)
    assert guard_check_step(mid_duty, mid_pct, 840.0) == (True, False)
    assert guard_check_step(mid_duty, mid_pct, 1160.0) == (True, False)
    assert guard_check_step(mid_duty, mid_pct, 2000.0) == (True, False)
