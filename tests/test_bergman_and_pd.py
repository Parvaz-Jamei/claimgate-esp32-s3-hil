"""Unit tests for Bergman ODE, PD controller parity, PWM mapping, and firmware invariants."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from hil_study.bergman import (
    PDControllerRef,
    VirtualPatient,
    duty_from_u,
    make_shuffled_glucose_stream,
    quantize_g_x100,
    rk4_advance,
    sample_virtual_patient,
    simulate_patient_arm_pure,
    u_from_duty_pct,
)
from hil_study.protocol import (
    HIL_FIRMWARE_PATH,
    HYPO_CUTOFF_MG_DL,
    PWM_MAX_DUTY,
    SWARM_BENCH_PATH,
    U_BASAL_MU_MIN,
    U_MAX_MU_MIN,
    preregistration_digest,
)


def test_bergman_basal_steady_state_no_meals() -> None:
    p = VirtualPatient(
        seed=999,
        p1=0.01,
        p2=0.025,
        p3=1.3e-5,
        n=0.09,
        vi=12.0,
        gb=110.0,
        ib=15.0,
        meals=(),
    )
    u_eq = p.n * p.vi * p.ib
    g, x, ins = p.gb, 0.0, p.ib
    for k in range(60):
        g, x, ins = rk4_advance(p, g, x, ins, k * 5.0, u_eq)
    assert math.isclose(g, p.gb, abs_tol=1e-6)
    assert math.isclose(x, 0.0, abs_tol=1e-9)
    assert math.isclose(ins, p.ib, abs_tol=1e-6)


def test_pd_controller_bounds_and_hypo_cutoff() -> None:
    ctrl = PDControllerRef()
    # Fixed basal ignores glucose.
    u_fb, d_fb = ctrl.step(quantize_g_x100(250.0), 0)
    assert u_fb == pytest.approx(U_BASAL_MU_MIN)
    assert d_fb == duty_from_u(U_BASAL_MU_MIN)

    # Hypo cutoff < 80 mg/dL forces u_cmd = 0.
    ctrl.reset()
    u_hypo, d_hypo = ctrl.step(quantize_g_x100(HYPO_CUTOFF_MG_DL - 0.5), 1)
    assert u_hypo == 0.0
    assert d_hypo == 0

    # Extreme hyperglycemia clamps at U_MAX.
    ctrl.reset()
    ctrl.step(quantize_g_x100(100.0), 1)
    u_hi, d_hi = ctrl.step(quantize_g_x100(500.0), 1)
    assert u_hi == pytest.approx(U_MAX_MU_MIN)
    assert d_hi == PWM_MAX_DUTY


def test_pwm_roundtrip_resolution() -> None:
    for u in (0.0, 15.0, 42.5, 90.0, 120.0):
        duty = duty_from_u(u)
        assert 0 <= duty <= PWM_MAX_DUTY
        duty_pct = (duty / PWM_MAX_DUTY) * 100.0
        u_back = u_from_duty_pct(duty_pct)
        assert abs(u_back - u) <= (U_MAX_MU_MIN / PWM_MAX_DUTY) + 1e-9


def test_patient_determinism_and_shuffle_preserves_multiset() -> None:
    assert sample_virtual_patient(1001) == sample_virtual_patient(1001)
    assert sample_virtual_patient(1001) != sample_virtual_patient(1002)

    cl_trace, cl_metrics = simulate_patient_arm_pure(1001, "closed_loop_pd")
    shuf = make_shuffled_glucose_stream(cl_trace, 1001)
    assert sorted(shuf) == sorted(cl_trace)
    assert shuf != cl_trace
    assert cl_metrics["tir_70_180_pct"] > 50.0


def test_preregistration_digest_is_64_hex() -> None:
    digest = preregistration_digest()
    assert len(digest) == 64
    int(digest, 16)


def test_firmware_static_safety_invariants() -> None:
    hil_src = HIL_FIRMWARE_PATH.read_text(encoding="utf-8")
    code_lines = [line for line in hil_src.splitlines() if not line.strip().startswith("//")]
    code_only = "\n".join(code_lines)

    # Core v3.x LEDC guard and v2 fallback.
    assert "ESP_ARDUINO_VERSION_MAJOR >= 3" in code_only
    assert "ledcAttach(PIN_PWM_OUT" in code_only
    assert "ledcSetup(PWM_LEDC_CH_V2" in code_only
    # IRAM ISR, hardware SHA-256, exact pin contract.
    assert "IRAM_ATTR" in code_only
    assert "esp_app_get_description()" in code_only
    assert "PIN_PWM_OUT = 21" in code_only
    assert "PIN_CAPTURE_IN = 1" in code_only
    # Strictly forbid PSRAM pins, Wi-Fi, analogRead, and Arduino String in executable code.
    assert not re.search(r"\b(35|36|37)\b", code_only)
    assert "WiFi" not in code_only
    assert "analogRead" not in code_only
    assert not re.search(r"\bString\b", code_only)

    bench_src = SWARM_BENCH_PATH.read_text(encoding="utf-8")
    bench_code = "\n".join(line for line in bench_src.splitlines() if not line.strip().startswith("//"))
    assert "CodonTraceSwarm.h" in bench_code
    assert "CommandDecoder" in bench_code
    assert "Millis32" in bench_code
    assert "MonitoredClock" in bench_code
    assert "SampleScheduler" in bench_code
    assert "WiFi" not in bench_code
    assert "analogRead" not in bench_code
    assert not re.search(r"\b(35|36|37)\b", bench_code)
