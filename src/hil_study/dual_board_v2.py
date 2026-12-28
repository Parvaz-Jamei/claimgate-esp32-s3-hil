"""Host orchestrator, physics simulator, and statistical verification for Dual-Board HIL v2.

Author: parvaz-jamie

Engineering inspiration only — NOT clinical validation, FDA/CE clearance,
IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

Verified literature & datasheet references:
- Bequette, B. W. (2014). Fault Detection and Safety in Closed-Loop Artificial
  Pancreas Systems. J. Diabetes Sci. Technol. 8(6):1204-1214.
  DOI: 10.1177/1932296814543661, PMID: 25304728.
- Kovatchev, B. P., Breton, M., Dalla Man, C., & Cobelli, C. (2009). In Silico
  Preclinical Trials: A Proof of Concept in Closed-Loop Control of Type 1 Diabetes.
  J. Diabetes Sci. Technol. 3(1):44-55.
  DOI: 10.1177/193229680900300106, PMID: 19444330.
- Bland, J. M., & Altman, D. G. (1986). Statistical methods for assessing agreement
  between two methods of clinical measurement. The Lancet 1(8476):307-310.
  DOI: 10.1016/S0140-6736(86)90837-8.
- Lin, L. I. (1989). A concordance correlation coefficient to evaluate reproducibility.
  Biometrics 45(1):255-268. DOI: 10.2307/2532051.
- Texas Instruments ADS1115 Datasheet (SBAS444):
  https://www.ti.com/lit/ds/symlink/ads1115.pdf
  (ADDR->GND=0x48, f_MOD~250 kHz, Z_CM~6 Mohm typ @ +/-4.096 V PGA,
   860 SPS max, abs max analog input GND-0.3 V to VDD+0.3 V).
- Espressif ESP32-S3 Series Datasheet: weak internal pull-down ~45 kohm nominal,
  VIH = 0.75 * VDD (2.475 V @ 3.3 V), GPIO33-37 reserved for Octal SPI PSRAM.
- U.S. FDA Guidance (September 2023): Technical Considerations for Medical Devices
  with Physiologic Closed-Loop Control Technology (references ASME V&V 40-2018).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from hil_study._platform import ensure_codontrace_importable
from hil_study.line_frame import format_line_frame, parse_line_frame
from hil_study.protocol_v2 import (
    DEFAULT_CTRL_PARAMS_V2,
    MAX_STEP_INDEX_V2,
    PWM_MAX_DUTY_V2,
    U_MAX_MU_MIN_V2,
    CtrlParamsV2,
    FirmwareErrorResponse,
    LineTransport,
    ProtocolError,
    ProtocolOrderError,
)
from hil_study.subtle_faults import compute_detection_metrics
from hil_study.transport_interface import (
    AnalogCalibration,
    BoardIdentity,
    DualBoardProvenance,
)

ensure_codontrace_importable()

from codontrace.swarm.devices.esp32 import McuProvenance, parse_mcu_provenance

FW_SCHEMA_BOARD1 = "hil_dual_b1_v1"
FW_SCHEMA_BOARD2 = "hil_dual_b2_v1"
ROLE_BOARD1 = "controller_board1"
ROLE_BOARD2 = "guardian_board2"

FAULT_NO_EDGES = 0x01
FAULT_DUTY_MISMATCH = 0x02
FAULT_FREQ_DRIFT = 0x04
FAULT_CHANNEL_DISAGREE = 0x08
FAULT_RAIL_MISMATCH = 0x10
FAULT_ANALOG_NOT_READY = 0x20
FAULT_ANALOG_OVERRANGE = 0x40

DEFAULT_GUARDIAN_SETTLE_US = 50_000
DEFAULT_GUARDIAN_DUTY_TOL_PCT = 5.0
DEFAULT_GUARDIAN_CH_DISAGREE_PCT = 5.0
DEFAULT_GUARDIAN_VREF_MV = 3300
MIN_GUARDIAN_SETTLE_US = 2_000
MAX_GUARDIAN_SETTLE_US = 500_000
MIN_GUARDIAN_VREF_MV = 3000
MAX_GUARDIAN_VREF_MV = 3600

GUARD_MIN_FREQ_HZ = 850.0
GUARD_MAX_FREQ_HZ = 1150.0
PERIOD_MIN_US = 1_000_000.0 / 1150.0
PERIOD_MAX_US = 1_000_000.0 / 850.0
RAIL_MARGIN = 5
ADS1115_LSB_V = 0.000125
ADS1115_SPS = 860.0
ADS1115_SAMPLES = 8
ADS1115_ABS_MAX_V = 3.60
ADS1115_ABS_MIN_V = -0.05
BLIND_MIDSCALE_MARGIN_V = 0.30


class DualBoardIdentityError(ProtocolError):
    """Raised when Board 1 and Board 2 fail physical independence or role checks."""


def _require_strict_int(value: Any, name: str, *, min_v: int | None = None, max_v: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(f"{name} must be a strict int, got {value!r} ({type(value).__name__})")
    if min_v is not None and value < min_v:
        raise ProtocolError(f"{name} must be >= {min_v}, got {value}")
    if max_v is not None and value > max_v:
        raise ProtocolError(f"{name} must be <= {max_v}, got {value}")
    return value


def _require_finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"{name} must be a numeric value, got {value!r} ({type(value).__name__})")
    out = float(value)
    if not math.isfinite(out):
        raise ProtocolError(f"{name} must be finite, got {value!r}")
    return out


def _reject_json_const(token: str) -> Any:
    raise ProtocolError(f"Non-standard JSON constant {token!r} rejected")


def observe_pulse_window_cycles(
    edges: int,
    window_us: int,
    *,
    periods: int = 0,
    period_sum_us: int = 0,
    period_min_us: int | None = None,
    period_max_us: int | None = None,
    min_freq_hz: int = int(GUARD_MIN_FREQ_HZ),
    max_freq_hz: int = int(GUARD_MAX_FREQ_HZ),
) -> bool:
    """Exact integer mirror of board2.ino ``observe_capture_window()``.

    When >=1 complete rising-to-rising cycle is present, checks
    ``min_freq_hz <= (periods * 1_000_000) / period_sum_us <= max_freq_hz``
    using cross-multiplication (zero float rounding), matching
    ``LoopbackGuard::observePulseWindow(2 * periods, period_sum_us, end_us)``.
    When ``period_min_us`` / ``period_max_us`` are supplied alongside
    ``periods >= 1``, also enforces per-cycle bounds so partial-window glitches
    and single EMI bounces cannot hide behind reciprocal averaging.
    Falls back to ``(edges, window_us)`` when ``periods == 0`` or
    ``period_sum_us == 0``.
    """
    if periods >= 1 and period_sum_us > 0:
        lhs = (2 * periods) * 1_000_000
        span = period_sum_us
    else:
        if window_us <= 0:
            return False
        lhs = edges * 1_000_000
        span = window_us
    lo_bound = min_freq_hz * 2 * span
    hi_bound = max_freq_hz * 2 * span
    if not (lo_bound <= lhs <= hi_bound):
        return False
    if periods >= 1:
        if period_min_us is not None and (period_min_us <= 0 or period_min_us * max_freq_hz < 1_000_000):
            return False
        if period_max_us is not None and (period_max_us <= 0 or period_max_us * min_freq_hz > 1_000_000):
            return False
        if period_min_us is not None and period_max_us is not None and period_min_us > period_max_us:
            return False
    return True


@dataclass(frozen=True, slots=True)
class GuardianConfig:
    """Validated runtime configuration for Board 2 (Independent Guardian)."""

    analog_settle_us: int = DEFAULT_GUARDIAN_SETTLE_US
    duty_tol_pct: float = DEFAULT_GUARDIAN_DUTY_TOL_PCT
    ch_disagree_pct: float = DEFAULT_GUARDIAN_CH_DISAGREE_PCT
    vref_mv: int = DEFAULT_GUARDIAN_VREF_MV

    def __post_init__(self) -> None:
        _require_strict_int(
            self.analog_settle_us,
            "analog_settle_us",
            min_v=MIN_GUARDIAN_SETTLE_US,
            max_v=MAX_GUARDIAN_SETTLE_US,
        )
        duty_tol = _require_finite_float(self.duty_tol_pct, "duty_tol_pct")
        if not (0.5 < duty_tol <= 50.0):
            raise ProtocolError("duty_tol_pct must be in (0.5, 50.0]")
        ch_tol = _require_finite_float(self.ch_disagree_pct, "ch_disagree_pct")
        if not (0.5 < ch_tol <= 50.0):
            raise ProtocolError("ch_disagree_pct must be in (0.5, 50.0]")
        _require_strict_int(
            self.vref_mv,
            "vref_mv",
            min_v=MIN_GUARDIAN_VREF_MV,
            max_v=MAX_GUARDIAN_VREF_MV,
        )


def _decode_json_object(raw_line: str, *, crc16_mode: bool) -> dict[str, Any]:
    if crc16_mode:
        try:
            payload = parse_line_frame(raw_line)
        except ValueError as exc:
            raise ProtocolError(f"CRC-16 frame error: {exc}") from exc
    else:
        payload = raw_line.strip()
    try:
        parsed = json.loads(payload, parse_constant=_reject_json_const)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"Malformed JSON from firmware: {payload!r}") from exc
    if not isinstance(parsed, dict):
        raise ProtocolError(f"Expected JSON object from firmware, got {type(parsed).__name__}")
    ok = parsed.get("ok")
    if type(ok) is not bool:
        raise ProtocolError(f"Firmware response missing strict boolean 'ok': {parsed}")
    if not ok:
        err = parsed.get("err")
        if not isinstance(err, str) or not err.strip():
            raise ProtocolError(f"Firmware returned ok=false without non-empty string 'err': {parsed}")
        raise FirmwareErrorResponse(parsed, parsed)
    return parsed


def _build_mcu_provenance(
    hello_data: dict[str, Any],
    *,
    transport_mode: str,
    capture_metric_name: str,
    capture_error: float = 0.0,
    median_latency_us: float = 0.0,
    p99_latency_us: float = 0.0,
) -> McuProvenance:
    flash_bytes = _require_strict_int(hello_data.get("flash_bytes"), "flash_bytes", min_v=1)
    psram_bytes = _require_strict_int(hello_data.get("psram_bytes"), "psram_bytes", min_v=0)
    cpu_mhz = _require_finite_float(hello_data.get("cpu_mhz"), "cpu_mhz")
    raw_prov: dict[str, object] = {
        "mcu_arch": str(hello_data["mcu_arch"]),
        "board_id": str(hello_data["mac"]),
        "flash_bytes": flash_bytes,
        "psram_bytes": psram_bytes,
        "firmware_sha256": str(hello_data["firmware_sha256"]),
        "reset_reason": str(hello_data["reset_reason"]),
        "cpu_mhz": cpu_mhz,
        "transport_mode": transport_mode,
        "loopback_mode": True,
        "capture_metric_name": capture_metric_name,
        "capture_error": _require_finite_float(capture_error, "capture_error"),
        "median_latency_us": _require_finite_float(median_latency_us, "median_latency_us"),
        "p99_latency_us": _require_finite_float(p99_latency_us, "p99_latency_us"),
    }
    return parse_mcu_provenance(raw_prov)


class _FramedSerialClient:
    """Shared CRC-16/CCITT-FALSE line transport wrapper for dual-board clients."""

    def __init__(self, transport: LineTransport, *, crc16_mode: bool = False) -> None:
        self._transport = transport
        self._crc16_mode = crc16_mode

    @property
    def crc16_mode(self) -> bool:
        return self._crc16_mode

    def _send(self, cmd: str, *, expect_crc16: bool | None = None) -> dict[str, Any]:
        wire = format_line_frame(cmd).rstrip("\n") if self._crc16_mode else cmd
        resp = self._transport.send_line(wire)
        decode_crc = self._crc16_mode if expect_crc16 is None else expect_crc16
        return _decode_json_object(resp, crc16_mode=decode_crc)

    def set_frame_mode(self, mode: str) -> dict[str, Any]:
        mode_u = mode.upper()
        if mode_u not in ("CRC16", "RAW"):
            raise ProtocolError(f"Unsupported frame mode: {mode!r}")
        # Firmware switches output framing mode before emitting the FRAME reply.
        target_crc = mode_u == "CRC16"
        data = self._send(f"FRAME {mode_u}", expect_crc16=target_crc)
        if data.get("cmd") != "FRAME" or data.get("mode") != mode_u.lower():
            raise ProtocolError(f"Unexpected FRAME response: {data}")
        self._crc16_mode = target_crc
        return data


class Board1Client(_FramedSerialClient):
    """Strict host client for Board 1 (Main Controller / Actuator DUT)."""

    def __init__(
        self,
        transport: LineTransport,
        *,
        port: str = "",
        crc16_mode: bool = False,
    ) -> None:
        super().__init__(transport, crc16_mode=crc16_mode)
        self.port = port
        self._reset_done = False
        self._ctrl_done = False
        self._pending_sync = False
        self._pending_step_index: int | None = None
        self._hello_cache: dict[str, Any] | None = None

    def hello(self) -> dict[str, Any]:
        data = self._send("HELLO")
        if data.get("cmd") != "HELLO":
            raise ProtocolError(f"Board 1 HELLO unexpected cmd: {data}")
        if data.get("role") != ROLE_BOARD1:
            raise DualBoardIdentityError(
                f"Expected Board 1 role {ROLE_BOARD1!r}, got {data.get('role')!r}"
            )
        if data.get("fw_schema") != FW_SCHEMA_BOARD1:
            raise DualBoardIdentityError(
                f"Expected Board 1 schema {FW_SCHEMA_BOARD1!r}, got {data.get('fw_schema')!r}"
            )
        self._hello_cache = data
        return data

    def board_identity(self) -> BoardIdentity:
        data = self._hello_cache if self._hello_cache is not None else self.hello()
        return BoardIdentity(
            role=str(data["role"]),
            mac=str(data["mac"]).lower(),
            firmware_sha256=str(data["firmware_sha256"]).lower(),
            port=self.port,
            chip_rev=f"{data['mcu_arch']}-r{data['chip_rev']}",
        )

    def mcu_provenance(
        self,
        *,
        median_latency_us: float = 0.0,
        p99_latency_us: float = 0.0,
    ) -> McuProvenance:
        data = self._hello_cache if self._hello_cache is not None else self.hello()
        return _build_mcu_provenance(
            data,
            transport_mode="dual_board1_pwm_out",
            capture_metric_name="actuator_latency_us",
            capture_error=0.0,
            median_latency_us=median_latency_us,
            p99_latency_us=p99_latency_us,
        )

    def reset(self) -> dict[str, Any]:
        data = self._send("RESET")
        if data.get("cmd") != "RESET":
            raise ProtocolError(f"Board 1 RESET unexpected response: {data}")
        self._reset_done = True
        self._pending_sync = False
        self._pending_step_index = None
        return data

    def off(self) -> dict[str, Any]:
        data = self._send("OFF")
        if data.get("cmd") != "OFF":
            raise ProtocolError(f"Board 1 OFF unexpected response: {data}")
        self._pending_sync = False
        self._pending_step_index = None
        return data

    def ctrl_reset(self) -> dict[str, Any]:
        data = self._send("CTRL RESET")
        if data.get("cmd") != "CTRL":
            raise ProtocolError(f"Board 1 CTRL RESET unexpected response: {data}")
        self._ctrl_done = True
        self._pending_sync = False
        self._pending_step_index = None
        return data

    def ctrl(self, params: CtrlParamsV2) -> dict[str, Any]:
        cmd = (
            f"CTRL {params.kp:.6f} {params.kd:.6f} {params.k_iob:.6f} "
            f"{params.iob_tau_min:.4f} {params.hypo_cutoff_mg_dl:.4f} {params.u_basal_mu_min:.4f}"
        )
        data = self._send(cmd)
        if data.get("cmd") != "CTRL" or not isinstance(data.get("ctrl"), dict):
            raise ProtocolError(f"Board 1 CTRL unexpected response: {data}")
        echoed = data["ctrl"]
        for key, expected in params.as_dict().items():
            got_v = _require_finite_float(echoed.get(key), f"ctrl.{key}")
            if not math.isclose(got_v, expected, rel_tol=1e-4, abs_tol=1e-4):
                raise ProtocolError(f"Board 1 CTRL echo mismatch for {key}: {got_v} != {expected}")
        self._ctrl_done = True
        self._pending_sync = False
        self._pending_step_index = None
        return data

    def step(
        self,
        seed: int,
        step_i: int,
        g_x100: int,
        arm: int,
        mode: int = 0,
        *,
        iso_u_mu_min: float | None = None,
    ) -> dict[str, Any]:
        if not (self._reset_done and self._ctrl_done):
            raise ProtocolOrderError("Board 1 requires RESET and CTRL before STEP")
        seed = _require_strict_int(seed, "seed", min_v=0, max_v=2_147_483_647)
        step_i = _require_strict_int(step_i, "step", min_v=0, max_v=MAX_STEP_INDEX_V2)
        g_x100 = _require_strict_int(g_x100, "g_x100", min_v=0, max_v=100_000)
        arm = _require_strict_int(arm, "arm", min_v=0, max_v=3)
        mode = _require_strict_int(mode, "mode", min_v=0, max_v=3)
        if arm == 3:
            if iso_u_mu_min is None:
                raise ProtocolError("arm=3 requires finite iso_u_mu_min")
            iso_val = _require_finite_float(iso_u_mu_min, "iso_u_mu_min")
            if not (0.0 <= iso_val <= U_MAX_MU_MIN_V2):
                raise ProtocolError(f"iso_u_mu_min out of bounds [0, {U_MAX_MU_MIN_V2}]: {iso_val}")
            iso_x1000 = round(iso_val * 1000.0)
            cmd = f"STEP {seed} {step_i} {g_x100} {arm} {mode} {iso_x1000}"
        else:
            if iso_u_mu_min is not None:
                raise ProtocolError("iso_u_mu_min is only valid when arm == 3")
            cmd = f"STEP {seed} {step_i} {g_x100} {arm} {mode}"
        data = self._send(cmd)
        if data.get("cmd") != "STEP" or data.get("role") != ROLE_BOARD1:
            raise ProtocolError(f"Board 1 STEP unexpected response: {data}")
        echo_seed = _require_strict_int(data.get("seed"), "seed", min_v=0, max_v=2_147_483_647)
        echo_step = _require_strict_int(data.get("step"), "step", min_v=0, max_v=MAX_STEP_INDEX_V2)
        echo_arm = _require_strict_int(data.get("arm"), "arm", min_v=0, max_v=3)
        echo_mode = _require_strict_int(data.get("mode"), "mode", min_v=0, max_v=3)
        if (echo_seed, echo_step, echo_arm, echo_mode) != (seed, step_i, arm, mode):
            raise ProtocolError(
                f"Board 1 STEP echo mismatch: requested (seed={seed}, step={step_i}, arm={arm}, mode={mode}), "
                f"got (seed={echo_seed}, step={echo_step}, arm={echo_arm}, mode={echo_mode})"
            )
        _require_strict_int(data.get("duty_cmd"), "duty_cmd", min_v=0, max_v=PWM_MAX_DUTY_V2)
        self._pending_sync = True
        self._pending_step_index = step_i
        return data

    def sync_delivered(self, u_delivered_mu_min: float) -> dict[str, Any]:
        if not self._pending_sync:
            raise ProtocolOrderError("Board 1 SYNC_DELIVERED requires a preceding STEP")
        u_val = _require_finite_float(u_delivered_mu_min, "u_delivered_mu_min")
        if not (0.0 <= u_val <= U_MAX_MU_MIN_V2):
            raise ProtocolError(
                f"u_delivered_mu_min out of bounds [0, {U_MAX_MU_MIN_V2}]: {u_val}"
            )
        u_x1000 = round(u_val * 1000.0)
        data = self._send(f"SYNC_DELIVERED {u_x1000}")
        if data.get("cmd") != "SYNC_DELIVERED":
            raise ProtocolError(f"Board 1 SYNC_DELIVERED unexpected response: {data}")
        echo_step = _require_strict_int(data.get("step"), "step", min_v=0, max_v=MAX_STEP_INDEX_V2)
        if echo_step != self._pending_step_index:
            raise ProtocolError(
                f"Board 1 SYNC_DELIVERED step echo mismatch: expected {self._pending_step_index}, got {echo_step}"
            )
        self._pending_sync = False
        self._pending_step_index = None
        return data


class Board2GuardianClient(_FramedSerialClient):
    """Strict host client for Board 2 (Independent Guardian / Verifier).

    Enforces zero oracle leakage: ``measure()`` accepts only ``seq`` and an
    optional expected duty percentage (``None`` for blind mode) — never ``mode``.
    """

    def __init__(
        self,
        transport: LineTransport,
        *,
        port: str = "",
        crc16_mode: bool = False,
    ) -> None:
        super().__init__(transport, crc16_mode=crc16_mode)
        self.port = port
        self._hello_cache: dict[str, Any] | None = None

    def hello(self) -> dict[str, Any]:
        data = self._send("HELLO")
        if data.get("cmd") != "HELLO":
            raise ProtocolError(f"Board 2 HELLO unexpected cmd: {data}")
        if data.get("role") != ROLE_BOARD2:
            raise DualBoardIdentityError(
                f"Expected Board 2 role {ROLE_BOARD2!r}, got {data.get('role')!r}"
            )
        if data.get("fw_schema") != FW_SCHEMA_BOARD2:
            raise DualBoardIdentityError(
                f"Expected Board 2 schema {FW_SCHEMA_BOARD2!r}, got {data.get('fw_schema')!r}"
            )
        self._hello_cache = data
        return data

    def board_identity(self) -> BoardIdentity:
        data = self._hello_cache if self._hello_cache is not None else self.hello()
        return BoardIdentity(
            role=str(data["role"]),
            mac=str(data["mac"]).lower(),
            firmware_sha256=str(data["firmware_sha256"]).lower(),
            port=self.port,
            chip_rev=f"{data['mcu_arch']}-r{data['chip_rev']}",
        )

    def mcu_provenance(
        self,
        *,
        capture_error: float = 0.0,
        median_latency_us: float = 0.0,
        p99_latency_us: float = 0.0,
    ) -> McuProvenance:
        data = self._hello_cache if self._hello_cache is not None else self.hello()
        return _build_mcu_provenance(
            data,
            transport_mode="pwm_rc_ads1115",
            capture_metric_name="cross_channel_delta_pct",
            capture_error=capture_error,
            median_latency_us=median_latency_us,
            p99_latency_us=p99_latency_us,
        )

    def selftest(self) -> dict[str, Any]:
        data = self._send("SELFTEST")
        if data.get("cmd") != "SELFTEST" or data.get("role") != ROLE_BOARD2:
            raise ProtocolError(f"Board 2 SELFTEST unexpected response: {data}")
        return data

    def reset(self) -> dict[str, Any]:
        data = self._send("RESET")
        if data.get("cmd") != "RESET":
            raise ProtocolError(f"Board 2 RESET unexpected response: {data}")
        return data

    def cfg_reset(self) -> dict[str, Any]:
        data = self._send("CFG RESET")
        if data.get("cmd") != "CFG":
            raise ProtocolError(f"Board 2 CFG RESET unexpected response: {data}")
        return data

    def cfg(self, config: GuardianConfig) -> dict[str, Any]:
        cmd = (
            f"CFG {config.analog_settle_us} {config.duty_tol_pct:.4f} "
            f"{config.ch_disagree_pct:.4f} {config.vref_mv}"
        )
        data = self._send(cmd)
        if data.get("cmd") != "CFG" or not isinstance(data.get("cfg"), dict):
            raise ProtocolError(f"Board 2 CFG unexpected response: {data}")
        echoed = data["cfg"]
        if _require_strict_int(echoed.get("analog_settle_us"), "cfg.analog_settle_us") != config.analog_settle_us:
            raise ProtocolError(
                f"Board 2 CFG echo mismatch for analog_settle_us: {echoed.get('analog_settle_us')} != {config.analog_settle_us}"
            )
        if not math.isclose(
            _require_finite_float(echoed.get("duty_tol_pct"), "cfg.duty_tol_pct"),
            config.duty_tol_pct,
            rel_tol=1e-4,
            abs_tol=1e-4,
        ):
            raise ProtocolError(
                f"Board 2 CFG echo mismatch for duty_tol_pct: {echoed.get('duty_tol_pct')} != {config.duty_tol_pct}"
            )
        if not math.isclose(
            _require_finite_float(echoed.get("ch_disagree_pct"), "cfg.ch_disagree_pct"),
            config.ch_disagree_pct,
            rel_tol=1e-4,
            abs_tol=1e-4,
        ):
            raise ProtocolError(
                f"Board 2 CFG echo mismatch for ch_disagree_pct: {echoed.get('ch_disagree_pct')} != {config.ch_disagree_pct}"
            )
        if _require_strict_int(echoed.get("vref_mv"), "cfg.vref_mv") != config.vref_mv:
            raise ProtocolError(
                f"Board 2 CFG echo mismatch for vref_mv: {echoed.get('vref_mv')} != {config.vref_mv}"
            )
        return data

    def measure(self, seq: int, *, expected_duty_pct: float | None = None) -> dict[str, Any]:
        seq = _require_strict_int(seq, "seq", min_v=0, max_v=2_147_483_647)
        if expected_duty_pct is None:
            expected_x100 = -1
        else:
            exp_val = _require_finite_float(expected_duty_pct, "expected_duty_pct")
            if not (0.0 <= exp_val <= 100.0):
                raise ProtocolError(f"expected_duty_pct out of bounds [0, 100]: {exp_val}")
            expected_x100 = round(exp_val * 100.0)
        data = self._send(f"MEASURE {seq} {expected_x100}")
        if data.get("cmd") != "MEASURE" or data.get("role") != ROLE_BOARD2:
            raise ProtocolError(f"Board 2 MEASURE unexpected response: {data}")
        if "mode" in data or "fault_mode" in data:
            raise ProtocolError(f"Oracle leakage detected in Board 2 MEASURE payload: {data}")
        echo_seq = _require_strict_int(data.get("seq"), "seq", min_v=0, max_v=2_147_483_647)
        echo_blind = data.get("blind")
        if type(echo_blind) is not bool:
            raise ProtocolError(f"Board 2 MEASURE missing strict boolean 'blind': {data}")
        req_blind = expected_duty_pct is None
        if echo_seq != seq or echo_blind != req_blind:
            raise ProtocolError(
                f"Board 2 MEASURE echo mismatch: requested (seq={seq}, blind={req_blind}), "
                f"got (seq={echo_seq}, blind={echo_blind})"
            )
        for u_key in ("u_meas_digital_mu_min", "u_meas_analog_mu_min"):
            if u_key in data and data[u_key] is not None:
                _require_finite_float(data[u_key], u_key)
        for int_key in ("periods", "period_sum_us", "period_min_us", "period_max_us"):
            if int_key in data and data[int_key] is not None:
                _require_strict_int(data[int_key], int_key, min_v=0)
        periods_v = data.get("periods")
        pmin_v = data.get("period_min_us")
        pmax_v = data.get("period_max_us")
        if (
            periods_v is not None
            and periods_v >= 1
            and pmin_v is not None
            and pmax_v is not None
            and pmin_v > pmax_v
        ):
            raise ProtocolError(
                f"Board 2 MEASURE inconsistent cycle bounds: period_min_us={pmin_v} > period_max_us={pmax_v}"
            )
        return data


def rc_ads1115_error_budget(
    *,
    r1_ohm: float = 10_000.0,
    c1_f: float = 1.0e-6,
    z_cm_ohm: float = 6.0e6,
    pwm_hz: float = 1000.0,
    vref_v: float = 3.3,
    r_prot_ohm: float = 1_000.0,
    r_pd_ohm: float = 45_000.0,
    ads1115_sps: float = ADS1115_SPS,
    ads1115_samples: int = ADS1115_SAMPLES,
    ads1115_lsb_v: float = ADS1115_LSB_V,
) -> dict[str, float | bool]:
    """Compute analytical RC LPF, ADS1115 loading, ripple, and GPIO1 divider budget.

    Steady-state peak-to-peak PWM ripple at 50% duty follows the exact periodic RC
    solution: ``Vpp = Vref * tanh(T / (4 * tau))``.
    """
    for name, val in (
        ("r1_ohm", r1_ohm),
        ("c1_f", c1_f),
        ("z_cm_ohm", z_cm_ohm),
        ("pwm_hz", pwm_hz),
        ("vref_v", vref_v),
        ("r_pd_ohm", r_pd_ohm),
        ("ads1115_sps", ads1115_sps),
        ("ads1115_lsb_v", ads1115_lsb_v),
    ):
        fv = _require_finite_float(val, name)
        if fv <= 0.0:
            raise ValueError(f"{name} must be > 0, got {val}")
    if _require_finite_float(r_prot_ohm, "r_prot_ohm") < 0.0:
        raise ValueError(f"r_prot_ohm must be >= 0, got {r_prot_ohm}")
    _require_strict_int(ads1115_samples, "ads1115_samples", min_v=1, max_v=64)

    tau_s = r1_ohm * c1_f
    tau_ms = tau_s * 1000.0
    f_c_hz = 1.0 / (2.0 * math.pi * tau_s)
    settle_5tau_ms = 5.0 * tau_ms
    settle_5tau_fraction = 1.0 - math.exp(-5.0)
    divider_error_pct = (r1_ohm / (r1_ohm + z_cm_ohm)) * 100.0
    period_s = 1.0 / pwm_hz
    ripple_50pct_vpp_v = vref_v * math.tanh(period_s / (4.0 * tau_s))
    ripple_50pct_mvpp = ripple_50pct_vpp_v * 1000.0
    ripple_50pct_lsb = ripple_50pct_vpp_v / ads1115_lsb_v
    avg_window_ms = (ads1115_samples / ads1115_sps) * 1000.0
    avg_pwm_cycles_1khz = avg_window_ms * 1.0
    avg_pwm_cycles = avg_window_ms * (pwm_hz / 1000.0)
    v_gpio1_high_v = vref_v * (r_pd_ohm / (r_pd_ohm + r_prot_ohm))
    v_ih_min_v = 0.75 * vref_v
    gpio1_margin_v = v_gpio1_high_v - v_ih_min_v
    # First-order attenuation explicitly evaluated at 1 kHz / 2 kHz reference frequencies.
    gain_1khz_db = -20.0 * math.log10(math.sqrt(1.0 + (1000.0 / f_c_hz) ** 2))
    gain_2khz_db = -20.0 * math.log10(math.sqrt(1.0 + (2000.0 / f_c_hz) ** 2))
    gain_pwm_db = -20.0 * math.log10(math.sqrt(1.0 + (pwm_hz / f_c_hz) ** 2))
    return {
        "tau_ms": round(tau_ms, 6),
        "f_c_hz": round(f_c_hz, 4),
        "settle_5tau_ms": round(settle_5tau_ms, 4),
        "settle_5tau_fraction": round(settle_5tau_fraction, 6),
        "divider_error_pct": round(divider_error_pct, 6),
        "ripple_50pct_vpp_v": round(ripple_50pct_vpp_v, 6),
        "ripple_50pct_mvpp": round(ripple_50pct_mvpp, 4),
        "ripple_50pct_lsb": round(ripple_50pct_lsb, 2),
        "avg_window_ms": round(avg_window_ms, 4),
        "avg_pwm_cycles_at_1khz": round(avg_pwm_cycles_1khz, 3),
        "avg_pwm_cycles": round(avg_pwm_cycles, 3),
        "v_gpio1_high_v": round(v_gpio1_high_v, 4),
        "v_ih_min_v": round(v_ih_min_v, 4),
        "gpio1_margin_v": round(gpio1_margin_v, 4),
        "gpio1_logic_high_ok": v_gpio1_high_v > v_ih_min_v,
        "rc_gain_1khz_db": round(gain_1khz_db, 2),
        "rc_gain_2khz_db": round(gain_2khz_db, 2),
        "rc_gain_pwm_db": round(gain_pwm_db, 2),
    }


def bland_altman_stats(a: Sequence[float], b: Sequence[float]) -> dict[str, float]:
    """Compute Bland-Altman agreement statistics (difference = ``a - b``).

    Reference: Bland & Altman (1986), The Lancet 1(8476):307-310,
    DOI: 10.1016/S0140-6736(86)90837-8.
    """
    raw_a = np.asarray(a)
    raw_b = np.asarray(b)
    if raw_a.dtype == np.bool_ or raw_b.dtype == np.bool_:
        raise ValueError("a and b must be numeric sequences, not boolean arrays")
    arr_a = np.asarray(raw_a, dtype=np.float64)
    arr_b = np.asarray(raw_b, dtype=np.float64)
    if arr_a.shape != arr_b.shape or arr_a.ndim != 1 or arr_a.size < 2:
        raise ValueError("a and b must be 1-D sequences of identical length >= 2")
    if not (np.all(np.isfinite(arr_a)) and np.all(np.isfinite(arr_b))):
        raise ValueError("a and b must contain only finite values")
    diff = arr_a - arr_b
    mean_bias = float(np.mean(diff))
    sd_diff = float(np.std(diff, ddof=1))
    loa_lower = mean_bias - 1.96 * sd_diff
    loa_upper = mean_bias + 1.96 * sd_diff
    mae = float(np.mean(np.abs(diff)))
    rmse = float(math.sqrt(np.mean(diff**2)))
    max_abs = float(np.max(np.abs(diff)))
    return {
        "n": int(diff.size),
        "mean_bias": mean_bias,
        "sd_diff": sd_diff,
        "loa_lower": loa_lower,
        "loa_upper": loa_upper,
        "mae": mae,
        "rmse": rmse,
        "max_abs_error": max_abs,
    }


def lins_ccc(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute Lin's Concordance Correlation Coefficient (CCC).

    Reference: Lin (1989), Biometrics 45(1):255-268, DOI: 10.2307/2532051.
    """
    raw_a = np.asarray(a)
    raw_b = np.asarray(b)
    if raw_a.dtype == np.bool_ or raw_b.dtype == np.bool_:
        raise ValueError("a and b must be numeric sequences, not boolean arrays")
    arr_a = np.asarray(raw_a, dtype=np.float64)
    arr_b = np.asarray(raw_b, dtype=np.float64)
    if arr_a.shape != arr_b.shape or arr_a.ndim != 1 or arr_a.size < 2:
        raise ValueError("a and b must be 1-D sequences of identical length >= 2")
    if not (np.all(np.isfinite(arr_a)) and np.all(np.isfinite(arr_b))):
        raise ValueError("a and b must contain only finite values")
    mean_a = float(np.mean(arr_a))
    mean_b = float(np.mean(arr_b))
    var_a = float(np.var(arr_a, ddof=0))
    var_b = float(np.var(arr_b, ddof=0))
    cov_ab = float(np.mean((arr_a - mean_a) * (arr_b - mean_b)))
    denom = var_a + var_b + (mean_a - mean_b) ** 2
    if denom == 0.0:
        return 1.0 if mean_a == mean_b else 0.0
    return (2.0 * cov_ab) / denom


def fault_detection_metrics(
    y_true: Sequence[bool],
    y_pred: Sequence[bool],
    *,
    step_minutes: float = 5.0,
) -> dict[str, Any]:
    """Compute step/episode Precision, Recall, F1, TTD, and FAR via ``subtle_faults``."""
    step_m = _require_finite_float(step_minutes, "step_minutes")
    if step_m <= 0.0:
        raise ValueError(f"step_minutes must be > 0, got {step_minutes}")
    yt = list(y_true)
    yp = list(y_pred)
    if not yt or len(yt) != len(yp):
        raise ValueError("y_true and y_pred must be non-empty sequences of equal length")
    if any(type(v) is not bool for v in yt) or any(type(v) is not bool for v in yp):
        raise ValueError("y_true and y_pred must contain strict booleans")
    return compute_detection_metrics([yt], [yp], step_minutes=step_m)


class DualBoardCoordinator:
    """Coordinates physically independent Board 1 (DUT) and Board 2 (Guardian)."""

    def __init__(
        self,
        board1: Board1Client,
        board2: Board2GuardianClient,
        *,
        replicate_id: str = "rep01",
        calibration: AnalogCalibration | None = None,
        bench_executed: bool = False,
        status_tag: str = "PREPARED_NOT_RUN",
    ) -> None:
        self.board1 = board1
        self.board2 = board2
        self.replicate_id = replicate_id
        self.calibration = calibration or AnalogCalibration(
            adc_slope_v_per_count=ADS1115_LSB_V,
            adc_intercept_v=0.0,
            vref_v=3.3,
            rc_tau_ms=10.0,
        )
        self.bench_executed = bench_executed
        self.status_tag = status_tag
        self._provenance: DualBoardProvenance | None = None
        self._seq = 0

    def handshake(self, *, use_crc16: bool = True) -> DualBoardProvenance:
        """Perform HELLO, optional CRC-16 switch, and anti-aliasing identity validation."""
        b1_hello = self.board1.hello()
        b2_hello = self.board2.hello()
        if use_crc16:
            self.board1.set_frame_mode("CRC16")
            self.board2.set_frame_mode("CRC16")
        b1_id = self.board1.board_identity()
        b2_id = self.board2.board_identity()
        if b1_id.mac == b2_id.mac:
            raise DualBoardIdentityError(
                f"Anti-aliasing violation: Board 1 and Board 2 share MAC {b1_id.mac!r}"
            )
        if b1_id.port and b2_id.port and b1_id.port.lower() == b2_id.port.lower():
            raise DualBoardIdentityError(
                f"Anti-aliasing violation: Board 1 and Board 2 share port {b1_id.port!r}"
            )
        if b1_hello.get("role") != ROLE_BOARD1 or b2_hello.get("role") != ROLE_BOARD2:
            raise DualBoardIdentityError("Invalid dual-board role pair")
        self._provenance = DualBoardProvenance(
            transport_mode="pwm_rc_ads1115",
            replicate_id=self.replicate_id,
            board1=b1_id,
            board2=b2_id,
            calibration=self.calibration,
            edge_capture_enabled=True,
            hardware_iso_dose_supported=True,
            bench_executed=self.bench_executed,
            status_tag=self.status_tag,
        )
        return self._provenance

    @property
    def provenance(self) -> DualBoardProvenance:
        if self._provenance is None:
            raise ProtocolOrderError("handshake() must succeed before accessing provenance")
        return self._provenance

    def prepare_episode(
        self,
        ctrl_params: CtrlParamsV2 | None = None,
        guardian_cfg: GuardianConfig | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Reset both boards and push validated CTRL / CFG settings."""
        r1 = self.board1.reset()
        r2 = self.board2.reset()
        params = ctrl_params or CtrlParamsV2(
            kp=DEFAULT_CTRL_PARAMS_V2["kp"],
            kd=DEFAULT_CTRL_PARAMS_V2["kd"],
            k_iob=DEFAULT_CTRL_PARAMS_V2["k_iob"],
            iob_tau_min=DEFAULT_CTRL_PARAMS_V2["iob_tau_min"],
            hypo_cutoff_mg_dl=DEFAULT_CTRL_PARAMS_V2["hypo_cutoff_mg_dl"],
            u_basal_mu_min=DEFAULT_CTRL_PARAMS_V2["u_basal_mu_min"],
        )
        gcfg = guardian_cfg or GuardianConfig()
        self.board1.ctrl(params)
        self.board2.cfg(gcfg)
        self._seq = 0
        return r1, r2

    def execute_step(
        self,
        seed: int,
        step_i: int,
        g_x100: int,
        arm: int,
        mode: int = 0,
        *,
        blind_guardian: bool = True,
        iso_u_mu_min: float | None = None,
        sync_feedback: bool = False,
        feedback_source: str = "digital",
        allow_digital_fallback: bool = False,
    ) -> dict[str, Any]:
        """Run one full two-board step: Board 1 STEP -> Board 2 MEASURE -> optional sync."""
        b1_resp = self.board1.step(
            seed, step_i, g_x100, arm, mode, iso_u_mu_min=iso_u_mu_min
        )
        expected_pct: float | None = None
        if not blind_guardian:
            expected_pct = (float(b1_resp["duty_cmd"]) / float(PWM_MAX_DUTY_V2)) * 100.0
        b2_resp = self.board2.measure(self._seq, expected_duty_pct=expected_pct)
        self._seq += 1

        sync_resp: dict[str, Any] | None = None
        actual_feedback_source: str | None = None
        feedback_degraded = False
        if sync_feedback:
            if feedback_source not in ("digital", "analog"):
                raise ProtocolError(
                    f"feedback_source must be 'digital' or 'analog', got {feedback_source!r}"
                )
            if feedback_source == "analog":
                if b2_resp["analog_status"] == "ok":
                    u_meas = float(b2_resp["u_meas_analog_mu_min"])
                    actual_feedback_source = "analog"
                elif allow_digital_fallback:
                    u_meas = float(b2_resp["u_meas_digital_mu_min"])
                    actual_feedback_source = "digital_fallback"
                    feedback_degraded = True
                else:
                    raise ProtocolError(
                        f"Analog feedback unavailable (analog_status={b2_resp['analog_status']!r}); "
                        "refusing silent fallback to digital channel (set allow_digital_fallback=True to opt in)."
                    )
            else:
                u_meas = float(b2_resp["u_meas_digital_mu_min"])
                actual_feedback_source = "digital"
            sync_resp = self.board1.sync_delivered(u_meas)

        return {
            "seed": seed,
            "step": step_i,
            "arm": arm,
            "oracle_mode": mode,
            "blind_guardian": blind_guardian,
            "board1": b1_resp,
            "board2": b2_resp,
            "sync_delivered": sync_resp,
            "actual_feedback_source": actual_feedback_source,
            "feedback_degraded": feedback_degraded,
            "bench_executed": self.bench_executed,
            "status_tag": self.status_tag,
        }


# ---------------------------------------------------------------------------
# Physics-based Dual-Board simulator (NEVER labeled as bench data!)
# ---------------------------------------------------------------------------


@dataclass
class _SharedWireState:
    """Physical PWM + RC LPF + fault injection wire connecting simulated Board 1 and Board 2."""

    duty_10b: int = 0
    pwm_freq_hz: float = 1000.0
    v_cap_prev_v: float = 0.0
    # Optional physical wire/sensor faults for ablation tests (invisible to Board 1).
    rc_open_wire: bool = False
    r_prot_open: bool = False
    c1_shorted: bool = False
    override_analog_status: str | None = None  # "i2c_nack" | "i2c_timeout" | "i2c_short_read"
    override_voltage_v: float | None = None
    override_duty_pct_offset: float = 0.0
    vref_true_v: float = 3.3
    r1_ohm: float = 10_000.0
    c1_f: float = 1.0e-6
    z_cm_ohm: float = 6.0e6
    r_prot_ohm: float = 1_000.0
    r_pd_ohm: float = 45_000.0
    miss_near_rail_edges: bool = True
    cycle_periods_us: tuple[int, ...] | None = None
    seed_offset: int = 0


class _SimBoard1Transport:
    """Simulated Board 1 transport strictly matching esp32s3_hil_v2_dual_board1.ino."""

    def __init__(self, wire: _SharedWireState, *, mac: str = "aa:bb:cc:dd:ee:01") -> None:
        self._wire = wire
        self.mac = mac
        self.firmware_sha256 = "1" * 64
        self.crc16_mode = False
        self.crc_errors = 0
        self.ctrl: dict[str, float] = dict(DEFAULT_CTRL_PARAMS_V2)
        self.s1_hat_mu = 0.0
        self.s2_hat_mu = 0.0
        self.s1_before_step = 0.0
        self.s2_before_step = 0.0
        self.has_prev_g = False
        self.prev_g = 0.0
        self.has_pending_sync = False
        self.pending_step_index = -1
        self.last_u_cmd = 0.0
        self.last_u_assumed = 0.0

    def _emit(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"))
        return format_line_frame(raw).rstrip("\n") if self.crc16_mode else raw

    def _update_iob(self, u_delivered: float) -> None:
        excess = max(0.0, u_delivered - self.ctrl["u_basal_mu_min"])
        tau = self.ctrl["iob_tau_min"]
        e = math.exp(-5.0 / tau)
        s1_prev = self.s1_hat_mu
        s2_prev = self.s2_hat_mu
        s1_ss = excess * tau
        self.s1_hat_mu = max(0.0, s1_ss + (s1_prev - s1_ss) * e)
        self.s2_hat_mu = max(0.0, s1_ss + (s2_prev - s1_ss + (s1_prev - s1_ss) * (5.0 / tau)) * e)

    def send_line(self, cmd: str) -> str:
        try:
            line = parse_line_frame(cmd) if self.crc16_mode else cmd.strip()
        except ValueError:
            self.crc_errors += 1
            return self._emit({"ok": False, "err": "bad_crc", "crc_errors": self.crc_errors})
        if line == "HELLO":
            return self._emit(
                {
                    "ok": True,
                    "cmd": "HELLO",
                    "fw_schema": FW_SCHEMA_BOARD1,
                    "role": ROLE_BOARD1,
                    "mcu_arch": "esp32s3",
                    "chip_rev": 2,
                    "cpu_mhz": 240,
                    "flash_bytes": 16 * 1024 * 1024,
                    "psram_bytes": 8 * 1024 * 1024,
                    "firmware_sha256": self.firmware_sha256,
                    "reset_reason": "POWERON",
                    "pwm_pin": 21,
                    "pwm_hz": 1000,
                    "pwm_bits": 10,
                    "active_pwm_hz": int(self._wire.pwm_freq_hz),
                    "active_duty": self._wire.duty_10b,
                    "mac": self.mac,
                    "swarm_lib_version": "0.13.0",
                    "swarm_lib_commit": "b1cd7dd",
                    "frame_mode": "crc16" if self.crc16_mode else "raw",
                    "crc_errors": self.crc_errors,
                    "format_errors": 0,
                    "overflows": 0,
                    "max_step": MAX_STEP_INDEX_V2,
                    "has_pending_sync": self.has_pending_sync,
                    "last_u_cmd": round(self.last_u_cmd, 4),
                    "last_u_assumed": round(self.last_u_assumed, 4),
                    "ctrl": {**self.ctrl, "g_target_mg_dl": 110.0},
                }
            )
        if line == "FRAME CRC16":
            self.crc16_mode = True
            return self._emit({"ok": True, "cmd": "FRAME", "mode": "crc16", "crc_errors": self.crc_errors})
        if line == "FRAME RAW":
            self.crc16_mode = False
            return self._emit({"ok": True, "cmd": "FRAME", "mode": "raw", "crc_errors": self.crc_errors})
        if line == "RESET":
            self.has_prev_g = False
            self.prev_g = 0.0
            self.s1_hat_mu = 0.0
            self.s2_hat_mu = 0.0
            self.has_pending_sync = False
            self.pending_step_index = -1
            self._wire.pwm_freq_hz = 1000.0
            self._wire.duty_10b = 0
            self._wire.v_cap_prev_v = 0.0
            return self._emit(
                {
                    "ok": True,
                    "cmd": "RESET",
                    "pwm_freq_hz": 1000,
                    "duty_drive": 0,
                    "ctrl": {**self.ctrl, "g_target_mg_dl": 110.0},
                }
            )
        if line == "OFF":
            self.has_pending_sync = False
            self._wire.pwm_freq_hz = 1000.0
            self._wire.duty_10b = 0
            return self._emit({"ok": True, "cmd": "OFF", "pwm_freq_hz": 1000, "duty_drive": 0})
        if line == "CTRL RESET":
            self.ctrl = dict(DEFAULT_CTRL_PARAMS_V2)
            self.has_pending_sync = False
            self.pending_step_index = -1
            return self._emit(
                {"ok": True, "cmd": "CTRL", "action": "reset", "ctrl": {**self.ctrl, "g_target_mg_dl": 110.0}}
            )
        if line.startswith("CTRL "):
            toks = line.split()[1:]
            if len(toks) != 6:
                return self._emit({"ok": False, "cmd": "CTRL", "err": "bad_args"})
            bounds = (
                ("kp", 0.0, 5.0),
                ("kd", 0.0, 50.0),
                ("k_iob", 0.0, 1.0),
                ("iob_tau_min", 10.0, 180.0),
                ("hypo_cutoff_mg_dl", 50.0, 120.0),
                ("u_basal_mu_min", 0.0, U_MAX_MU_MIN_V2),
            )
            parsed_ctrl: dict[str, float] = {}
            for (k, lo, hi), v in zip(bounds, toks, strict=True):
                try:
                    fv = float(v)
                except ValueError:
                    return self._emit({"ok": False, "cmd": "CTRL", "err": "bad_args"})
                if not math.isfinite(fv) or not (lo <= fv <= hi):
                    return self._emit({"ok": False, "cmd": "CTRL", "err": "bad_args"})
                parsed_ctrl[k] = fv
            self.ctrl.update(parsed_ctrl)
            self.has_pending_sync = False
            self.pending_step_index = -1
            return self._emit({"ok": True, "cmd": "CTRL", "ctrl": {**self.ctrl, "g_target_mg_dl": 110.0}})
        if line.startswith("STEP "):
            toks = line.split()[1:]
            if len(toks) < 5:
                return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
            try:
                seed, step_i, g_x100, arm, mode = (int(t) for t in toks[:5])
            except ValueError:
                return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
            if not (0 <= seed <= 2_147_483_647 and 0 <= step_i <= MAX_STEP_INDEX_V2 and 0 <= g_x100 <= 100_000 and arm in (0, 1, 2, 3) and mode in (0, 1, 2, 3)):
                return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
            if arm == 3:
                if len(toks) != 6:
                    return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
                try:
                    iso_x1000 = int(toks[5])
                except ValueError:
                    return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
                if not (0 <= iso_x1000 <= 120_000):
                    return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
                iso_u = iso_x1000 / 1000.0
            elif len(toks) != 5:
                return self._emit({"ok": False, "cmd": "STEP", "err": "trailing_args"})
            else:
                iso_u = 0.0
            g_mg_dl = g_x100 / 100.0
            self.s1_before_step = self.s1_hat_mu
            self.s2_before_step = self.s2_hat_mu
            iob_before = self.s1_hat_mu + self.s2_hat_mu
            if arm == 0:
                u_cmd = self.ctrl["u_basal_mu_min"]
            elif arm == 3:
                u_cmd = max(0.0, min(U_MAX_MU_MIN_V2, iso_u))
            else:
                err = g_mg_dl - 110.0
                dg_dt = ((g_mg_dl - self.prev_g) / 5.0) if self.has_prev_g else 0.0
                u_raw = (
                    self.ctrl["u_basal_mu_min"]
                    + self.ctrl["kp"] * err
                    + self.ctrl["kd"] * dg_dt
                    - self.ctrl["k_iob"] * iob_before
                )
                u_cmd = 0.0 if (g_mg_dl < self.ctrl["hypo_cutoff_mg_dl"] or u_raw < 0.0) else min(U_MAX_MU_MIN_V2, u_raw)
            self.prev_g = g_mg_dl
            self.has_prev_g = True
            # Match firmware std::lround (half away from zero) rather than banker's round().
            duty_cmd = math.floor((u_cmd / U_MAX_MU_MIN_V2) * PWM_MAX_DUTY_V2 + 0.5)
            duty_drive = duty_cmd
            u_drive = u_cmd
            freq_hz = 1000.0
            if mode == 1:
                u_drive = 0.0
                duty_drive = 0
            elif mode == 2:
                u_drive = U_MAX_MU_MIN_V2
                duty_drive = PWM_MAX_DUTY_V2
            elif mode == 3:
                freq_hz = 2000.0
            self._wire.duty_10b = duty_drive
            self._wire.pwm_freq_hz = freq_hz
            self._update_iob(u_cmd)
            self.has_pending_sync = True
            self.pending_step_index = step_i
            self.last_u_cmd = u_cmd
            self.last_u_assumed = u_cmd
            return self._emit(
                {
                    "ok": True,
                    "cmd": "STEP",
                    "role": ROLE_BOARD1,
                    "seed": seed,
                    "step": step_i,
                    "arm": arm,
                    "mode": mode,
                    "u_cmd": round(u_cmd, 4),
                    "u_drive": round(u_drive, 4),
                    "u_assumed": round(u_cmd, 4),
                    "iob_mu_before": round(iob_before, 4),
                    "iob_mu_after": round(self.s1_hat_mu + self.s2_hat_mu, 4),
                    "duty_cmd": duty_cmd,
                    "duty_drive": duty_drive,
                    "pwm_freq_hz": int(freq_hz),
                    "latency_us": 14,
                    "crc_errors": self.crc_errors,
                }
            )
        if line.startswith("SYNC_DELIVERED "):
            toks = line.split()[1:]
            if len(toks) != 1:
                return self._emit({"ok": False, "cmd": "SYNC_DELIVERED", "err": "bad_args"})
            if not self.has_pending_sync:
                return self._emit({"ok": False, "cmd": "SYNC_DELIVERED", "err": "no_pending_step"})
            u_deliv = int(toks[0]) / 1000.0
            iob_before = self.s1_hat_mu + self.s2_hat_mu
            self.s1_hat_mu = self.s1_before_step
            self.s2_hat_mu = self.s2_before_step
            self._update_iob(u_deliv)
            self.last_u_assumed = u_deliv
            self.has_pending_sync = False
            return self._emit(
                {
                    "ok": True,
                    "cmd": "SYNC_DELIVERED",
                    "step": self.pending_step_index,
                    "u_delivered": round(u_deliv, 4),
                    "iob_mu_before_sync": round(iob_before, 4),
                    "iob_mu_after_sync": round(self.s1_hat_mu + self.s2_hat_mu, 4),
                    "crc_errors": self.crc_errors,
                }
            )
        return self._emit({"ok": False, "err": "unknown_cmd"})


class _SimBoard2Transport:
    """Physics-based Guardian Board 2 transport (RC transient + ripple + ADS1115 + GPIO1).

    Explicitly models:
    - First-order RC step response ``v(t) = v_target + (v0 - v_target) * exp(-t / tau)``.
    - Exact 1 kHz / 2 kHz periodic PWM steady-state ripple averaged over 8 ADS1115
      samples spanning 12.877 ms (1.6096 ms/sample measured with OS polling + I2C overhead;
      midpoint 6.4385 ms vs nominal 8/860 = 9.302 ms).
    - R1 / Z_CM (10 kohm / 6 Mohm = 0.1664%) loading attenuation.
    - 0.125 mV/LSB quantization (+/-4.096 V PGA).
    - Parallel GPIO1 edge capture with R_prot / R_PD voltage divider check.
    """

    def __init__(
        self,
        wire: _SharedWireState,
        *,
        mac: str = "aa:bb:cc:dd:ee:02",
        i2c_scl_pin: int = 47,
    ) -> None:
        self._wire = wire
        self.mac = mac
        self.i2c_scl_pin = i2c_scl_pin
        self.firmware_sha256 = "2" * 64
        self.crc16_mode = False
        self.crc_errors = 0
        self.settle_us = DEFAULT_GUARDIAN_SETTLE_US
        self.duty_tol_pct = DEFAULT_GUARDIAN_DUTY_TOL_PCT
        self.ch_disagree_pct = DEFAULT_GUARDIAN_CH_DISAGREE_PCT
        self.vref_mv = DEFAULT_GUARDIAN_VREF_MV
        self.session_fault_latched = False

    def _emit(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"))
        return format_line_frame(raw).rstrip("\n") if self.crc16_mode else raw

    def _simulate_ads1115(self, duty_frac: float, freq_hz: float) -> tuple[str, int, float]:
        w = self._wire
        if w.override_analog_status is not None:
            return w.override_analog_status, 0, 0.0
        if w.override_voltage_v is not None:
            code = round(w.override_voltage_v / ADS1115_LSB_V)
            return "ok", code, code * ADS1115_LSB_V
        if w.c1_shorted or w.rc_open_wire:
            w.v_cap_prev_v = 0.0
            return "ok", 0, 0.0
        tau_s = w.r1_ohm * w.c1_f
        t_settle_s = self.settle_us * 1e-6
        atten = w.z_cm_ohm / (w.r1_ohm + w.z_cm_ohm)
        v_target = duty_frac * w.vref_true_v * atten
        # Compute 8 ADS1115 samples across measured 12.877 ms readout (OS polling + I2C overhead)
        # after t_settle_s + 10 ms capture window (midpoint 6.4385 ms).
        ads_total_s = 0.012877
        sample_spacing_s = ads_total_s / float(ADS1115_SAMPLES)
        period_s = 1.0 / max(1.0, freq_hz)
        x = period_s / tau_s
        denom = 1.0 - math.exp(-x)
        v_hi_ss = w.vref_true_v * atten
        code_sum = 0
        v_last = w.v_cap_prev_v
        for k in range(ADS1115_SAMPLES):
            t_k = t_settle_s + 0.010 + (k + 0.5) * sample_spacing_s
            v_env = v_target + (w.v_cap_prev_v - v_target) * math.exp(-t_k / tau_s)
            # Exact piecewise exponential RC steady-state ripple centered around v_target.
            if 0.0 < duty_frac < 1.0 and denom > 1e-12:
                e_on = math.exp(-duty_frac * x)
                e_off = math.exp(-(1.0 - duty_frac) * x)
                v_min_ss = v_hi_ss * e_off * (1.0 - e_on) / denom
                v_max_ss = v_hi_ss * (1.0 - e_on) / denom
                phase = (t_k % period_s) / period_s
                if phase < duty_frac:
                    v_ss = v_hi_ss + (v_min_ss - v_hi_ss) * math.exp(-phase * x)
                else:
                    v_ss = v_max_ss * math.exp(-(phase - duty_frac) * x)
                ripple = v_ss - v_target
            else:
                ripple = 0.0
            v_inst = max(-4.096, min(4.095875, v_env + ripple))
            code_sum += round(v_inst / ADS1115_LSB_V)
            v_last = v_env
        w.v_cap_prev_v = v_last
        avg_code = code_sum / float(ADS1115_SAMPLES)
        return "ok", round(avg_code), avg_code * ADS1115_LSB_V

    def _simulate_gpio1_capture(self, duty_frac: float, freq_hz: float) -> tuple[int, float, float, float, int]:
        w = self._wire
        v_high = w.vref_true_v * (w.r_pd_ohm / (w.r_pd_ohm + w.r_prot_ohm))
        logic_ok = (not w.r_prot_open) and (v_high > 0.75 * w.vref_true_v)
        if not logic_ok:
            return 0, 0.0, 0.0, 0.0, 0
        duty_10b = round(duty_frac * PWM_MAX_DUTY_V2)
        if duty_10b <= 0:
            return 0, 0.0, 0.0, 0.0, 0
        if duty_10b >= PWM_MAX_DUTY_V2:
            return 0, 0.0, 0.0, 100.0, 1
        near_low = 0 < duty_10b < RAIL_MARGIN
        near_high = (PWM_MAX_DUTY_V2 - RAIL_MARGIN) < duty_10b < PWM_MAX_DUTY_V2
        if w.miss_near_rail_edges and (near_low or near_high):
            lvl = 1 if near_high else 0
            return 0, 0.0, 0.0, (100.0 if lvl else 0.0), lvl
        period_us = 1_000_000.0 / freq_hz
        edges = max(2, round(2.0 * (10_000.0 / period_us)))
        duty_pct = duty_frac * 100.0
        lvl = 1 if duty_pct > 50.0 else 0
        return edges, period_us, freq_hz, duty_pct, lvl

    def send_line(self, cmd: str) -> str:
        try:
            line = parse_line_frame(cmd) if self.crc16_mode else cmd.strip()
        except ValueError:
            self.crc_errors += 1
            return self._emit({"ok": False, "err": "bad_crc", "crc_errors": self.crc_errors})
        if line == "HELLO":
            return self._emit(
                {
                    "ok": True,
                    "cmd": "HELLO",
                    "fw_schema": FW_SCHEMA_BOARD2,
                    "role": ROLE_BOARD2,
                    "mcu_arch": "esp32s3",
                    "chip_rev": 2,
                    "cpu_mhz": 240,
                    "flash_bytes": 16 * 1024 * 1024,
                    "psram_bytes": 8 * 1024 * 1024,
                    "firmware_sha256": self.firmware_sha256,
                    "reset_reason": "POWERON",
                    "mac": self.mac,
                    "capture_pin": 1,
                    "i2c_sda_pin": 14,
                    "i2c_scl_pin": self.i2c_scl_pin,
                    "ads1115_addr": "0x48",
                    "ads1115_samples": ADS1115_SAMPLES,
                    "ads1115_cfg_hex": "0xC3E3",
                    "guard_min_hz": int(GUARD_MIN_FREQ_HZ),
                    "guard_max_hz": int(GUARD_MAX_FREQ_HZ),
                    "near_rail_votes": 17,
                    "near_rail_spacing_us": 577,
                    "swarm_lib_version": "0.14.0",
                    "swarm_lib_commit": "50f2d86",
                    "frame_mode": "crc16" if self.crc16_mode else "raw",
                    "crc_errors": self.crc_errors,
                    "format_errors": 0,
                    "overflows": 0,
                    "session_fault_latched": self.session_fault_latched,
                    "cfg": {
                        "analog_settle_us": self.settle_us,
                        "duty_tol_pct": self.duty_tol_pct,
                        "ch_disagree_pct": self.ch_disagree_pct,
                        "vref_mv": self.vref_mv,
                    },
                }
            )
        if line == "FRAME CRC16":
            self.crc16_mode = True
            return self._emit({"ok": True, "cmd": "FRAME", "mode": "crc16", "crc_errors": self.crc_errors})
        if line == "FRAME RAW":
            self.crc16_mode = False
            return self._emit({"ok": True, "cmd": "FRAME", "mode": "raw", "crc_errors": self.crc_errors})
        if line == "SELFTEST":
            a_status, raw_code, v_v = self._simulate_ads1115(0.0, 1000.0)
            overrange = a_status == "ok" and (v_v > ADS1115_ABS_MAX_V or v_v < ADS1115_ABS_MIN_V)
            return self._emit(
                {
                    "ok": True,
                    "cmd": "SELFTEST",
                    "role": ROLE_BOARD2,
                    "capture_pin": 1,
                    "i2c_sda_pin": 14,
                    "i2c_scl_pin": self.i2c_scl_pin,
                    "ads1115_addr": "0x48",
                    "analog_status": a_status,
                    "adc_raw": raw_code,
                    "ads1115_voltage_v": round(v_v, 5),
                    "overrange": overrange,
                    "gpio1_level_vote": 0,
                    "gpio1_edges": 0,
                    "pass": (a_status == "ok") and not overrange,
                }
            )
        if line == "RESET":
            self.session_fault_latched = False
            return self._emit(
                {
                    "ok": True,
                    "cmd": "RESET",
                    "session_fault_latched": False,
                    "cfg": {
                        "analog_settle_us": self.settle_us,
                        "duty_tol_pct": self.duty_tol_pct,
                        "ch_disagree_pct": self.ch_disagree_pct,
                        "vref_mv": self.vref_mv,
                    },
                }
            )
        if line == "CFG RESET":
            self.settle_us = DEFAULT_GUARDIAN_SETTLE_US
            self.duty_tol_pct = DEFAULT_GUARDIAN_DUTY_TOL_PCT
            self.ch_disagree_pct = DEFAULT_GUARDIAN_CH_DISAGREE_PCT
            self.vref_mv = DEFAULT_GUARDIAN_VREF_MV
            return self._emit(
                {
                    "ok": True,
                    "cmd": "CFG",
                    "action": "reset",
                    "cfg": {
                        "analog_settle_us": self.settle_us,
                        "duty_tol_pct": self.duty_tol_pct,
                        "ch_disagree_pct": self.ch_disagree_pct,
                        "vref_mv": self.vref_mv,
                    },
                }
            )
        if line.startswith("CFG "):
            toks = line.split()[1:]
            if len(toks) != 4:
                return self._emit({"ok": False, "cmd": "CFG", "err": "bad_args"})
            try:
                settle_us = int(toks[0])
                duty_tol = float(toks[1])
                ch_tol = float(toks[2])
                vref_mv = int(toks[3])
            except ValueError:
                return self._emit({"ok": False, "cmd": "CFG", "err": "bad_args"})
            if (
                not (MIN_GUARDIAN_SETTLE_US <= settle_us <= MAX_GUARDIAN_SETTLE_US)
                or not (math.isfinite(duty_tol) and 0.5 < duty_tol <= 50.0)
                or not (math.isfinite(ch_tol) and 0.5 < ch_tol <= 50.0)
                or not (MIN_GUARDIAN_VREF_MV <= vref_mv <= MAX_GUARDIAN_VREF_MV)
            ):
                return self._emit({"ok": False, "cmd": "CFG", "err": "bad_args"})
            self.settle_us = settle_us
            self.duty_tol_pct = duty_tol
            self.ch_disagree_pct = ch_tol
            self.vref_mv = vref_mv
            return self._emit(
                {
                    "ok": True,
                    "cmd": "CFG",
                    "cfg": {
                        "analog_settle_us": self.settle_us,
                        "duty_tol_pct": self.duty_tol_pct,
                        "ch_disagree_pct": self.ch_disagree_pct,
                        "vref_mv": self.vref_mv,
                    },
                }
            )
        if line.startswith("MEASURE "):
            toks = line.split()[1:]
            if len(toks) != 2:
                return self._emit({"ok": False, "cmd": "MEASURE", "err": "bad_args"})
            try:
                seq = int(toks[0])
                expected_x100 = int(toks[1])
            except ValueError:
                return self._emit({"ok": False, "cmd": "MEASURE", "err": "bad_args"})
            if not (0 <= seq <= 2_147_483_647) or not (-1 <= expected_x100 <= 10_000):
                return self._emit({"ok": False, "cmd": "MEASURE", "err": "bad_args"})
            blind = expected_x100 < 0
            expected_pct = -1.0 if blind else (expected_x100 / 100.0)
            vref_v = self.vref_mv / 1000.0
            base_duty_frac = max(
                0.0,
                min(1.0, (self._wire.duty_10b / float(PWM_MAX_DUTY_V2)) + self._wire.override_duty_pct_offset / 100.0),
            )
            edges, period_us, freq_hz, duty_dig, level_vote = self._simulate_gpio1_capture(
                base_duty_frac, self._wire.pwm_freq_hz
            )
            if self._wire.cycle_periods_us is not None:
                cyc = self._wire.cycle_periods_us
                periods = len(cyc)
                if periods >= 1:
                    period_sum_us = sum(cyc)
                    period_min_us = min(cyc)
                    period_max_us = max(cyc)
                    period_us = period_sum_us / float(periods)
                    freq_hz = (1_000_000.0 / period_us) if period_us > 0.0 else 0.0
                    edges = 2 * periods
                else:
                    period_sum_us = 0
                    period_min_us = 0
                    period_max_us = 0
                    period_us = 0.0
                    freq_hz = 0.0
                    edges = 0
            elif edges >= 2 and period_us > 0.0:
                periods = edges // 2
                p_int = round(period_us)
                period_sum_us = periods * p_int
                period_min_us = p_int
                period_max_us = p_int
            else:
                periods = 0
                period_sum_us = 0
                period_min_us = 0
                period_max_us = 0
            cycles_ok = True
            if periods >= 1:
                cycles_ok = (
                    period_min_us > 0
                    and period_max_us > 0
                    and period_min_us <= period_max_us
                    and period_min_us * int(GUARD_MAX_FREQ_HZ) >= 1_000_000
                    and period_max_us * int(GUARD_MIN_FREQ_HZ) <= 1_000_000
                )
            avg_ok = True
            if period_us > 0.0 and (period_us < PERIOD_MIN_US or period_us > PERIOD_MAX_US):
                avg_ok = False
            if periods >= 1 and period_sum_us > 0:
                avg_ok = avg_ok and observe_pulse_window_cycles(
                    edges,
                    10000,
                    periods=periods,
                    period_sum_us=period_sum_us,
                )
            a_status, raw_code, v_v = self._simulate_ads1115(base_duty_frac, self._wire.pwm_freq_hz)

            step_fault_flag = 0
            guard_fault = "none"
            guard_mode = "blind_dual_channel" if blind else "interior_pulse"
            duty_analog = 0.0
            cross_delta = 0.0

            if a_status != "ok":
                step_fault_flag |= FAULT_ANALOG_NOT_READY
            else:
                if v_v > ADS1115_ABS_MAX_V or v_v < ADS1115_ABS_MIN_V:
                    step_fault_flag |= FAULT_ANALOG_OVERRANGE
                duty_analog = max(0.0, min(100.0, (v_v / vref_v) * 100.0))
                cross_delta = abs(duty_analog - duty_dig)
                if cross_delta > self.ch_disagree_pct:
                    step_fault_flag |= FAULT_CHANNEL_DISAGREE

            if blind:
                if edges == 0:
                    if (
                        a_status == "ok"
                        and BLIND_MIDSCALE_MARGIN_V <= v_v <= (vref_v - BLIND_MIDSCALE_MARGIN_V)
                    ):
                        step_fault_flag |= FAULT_NO_EDGES
                        guard_fault = "stuck"
                elif (not avg_ok) or (not cycles_ok):
                    step_fault_flag |= FAULT_FREQ_DRIFT
                    guard_fault = "freq_drift" if not avg_ok else "period_oob"
                elif (
                    edges < 6
                    and a_status == "ok"
                    and BLIND_MIDSCALE_MARGIN_V <= v_v <= (vref_v - BLIND_MIDSCALE_MARGIN_V)
                ):
                    # Mirror board2.ino: 1-5 edges in 10 ms at mid-scale analog voltage
                    # flags low-frequency drift (50-250 Hz) without near-rail false alarms.
                    step_fault_flag |= FAULT_FREQ_DRIFT
                    guard_fault = "freq_drift"
            else:
                exp_10b = round((expected_pct / 100.0) * PWM_MAX_DUTY_V2)
                exact_low = expected_x100 == 0
                exact_high = expected_x100 == 10_000
                near_low = (not exact_low) and exp_10b < RAIL_MARGIN
                near_high = (not exact_high) and exp_10b > PWM_MAX_DUTY_V2 - RAIL_MARGIN
                if exact_low or exact_high:
                    guard_mode = "rail_exact"
                    if level_vote != (1 if exact_high else 0):
                        step_fault_flag |= FAULT_RAIL_MISMATCH
                    if edges >= 2 and ((not avg_ok) or (not cycles_ok)):
                        step_fault_flag |= FAULT_FREQ_DRIFT
                        guard_fault = "freq_drift" if not avg_ok else "period_oob"
                elif near_low or near_high:
                    guard_mode = "rail_majority"
                    if level_vote != (1 if near_high else 0):
                        step_fault_flag |= FAULT_RAIL_MISMATCH
                    if (not avg_ok) or (not cycles_ok):
                        step_fault_flag |= FAULT_FREQ_DRIFT
                        guard_fault = "freq_drift" if not avg_ok else "period_oob"
                else:
                    guard_mode = "interior_pulse"
                    if edges == 0:
                        step_fault_flag |= FAULT_NO_EDGES
                        guard_fault = "stuck"
                    if (not avg_ok) or (not cycles_ok):
                        step_fault_flag |= FAULT_FREQ_DRIFT
                        guard_fault = "freq_drift" if not avg_ok else "period_oob"
                if abs(duty_dig - expected_pct) > self.duty_tol_pct:
                    step_fault_flag |= FAULT_DUTY_MISMATCH

            if step_fault_flag != 0:
                self.session_fault_latched = True

            return self._emit(
                {
                    "ok": True,
                    "cmd": "MEASURE",
                    "role": ROLE_BOARD2,
                    "seq": seq,
                    "blind": blind,
                    "edges": edges,
                    "window_us": 10000,
                    "periods": periods,
                    "period_sum_us": period_sum_us,
                    "period_min_us": period_min_us,
                    "period_max_us": period_max_us,
                    "period_us": round(period_us, 2),
                    "freq_hz": round(freq_hz, 2),
                    "duty_pct_digital": round(duty_dig, 4),
                    "level_vote": level_vote,
                    "analog_status": a_status,
                    "adc_raw": raw_code,
                    "voltage_v": round(v_v, 5),
                    "duty_pct_analog": round(duty_analog, 4),
                    "u_meas_digital_mu_min": round((duty_dig / 100.0) * U_MAX_MU_MIN_V2, 4),
                    "u_meas_analog_mu_min": round(((duty_analog / 100.0) * U_MAX_MU_MIN_V2) if a_status == "ok" else 0.0, 4),
                    "cross_channel_delta_pct": round(cross_delta, 4),
                    "step_fault_flag": step_fault_flag,
                    "session_fault_latched": self.session_fault_latched,
                    "guard_fault": guard_fault,
                    "guard_mode": guard_mode,
                    "settle_us": self.settle_us,
                    "meas_duration_us": self.settle_us + 10000 + 12877,
                    "crc_errors": self.crc_errors,
                }
            )
        return self._emit({"ok": False, "err": "unknown_cmd"})


class PhysicsDualBoardSim:
    """Physics-based Dual-Board HIL v2 simulator (NEVER bench data).

    Always sets ``bench_executed=False`` and
    ``status_tag="SIM_PHYSICS_MODEL_NOT_BENCH"``.
    """

    bench_executed: bool = False
    status_tag: str = "SIM_PHYSICS_MODEL_NOT_BENCH"

    def __init__(
        self,
        *,
        board1_mac: str = "aa:bb:cc:dd:ee:01",
        board2_mac: str = "aa:bb:cc:dd:ee:02",
        board1_port: str = "SIM_B1",
        board2_port: str = "SIM_B2",
        replicate_id: str = "sim_physics_rep01",
    ) -> None:
        self.wire = _SharedWireState()
        self.t1 = _SimBoard1Transport(self.wire, mac=board1_mac)
        self.t2 = _SimBoard2Transport(self.wire, mac=board2_mac)
        self.board1 = Board1Client(self.t1, port=board1_port)
        self.board2 = Board2GuardianClient(self.t2, port=board2_port)
        self.coordinator = DualBoardCoordinator(
            self.board1,
            self.board2,
            replicate_id=replicate_id,
            bench_executed=False,
            status_tag=self.status_tag,
        )


class _PySerialLineTransport:
    """Thin live pyserial adapter (lazy import so unit tests require no serial port)."""

    def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
        import serial  # type: ignore[import-not-found,import-untyped]

        if baud <= 0:
            raise ValueError(f"baud must be > 0, got {baud!r}")
        if not math.isfinite(timeout_s) or timeout_s <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0.0, got {timeout_s!r}")
        if boot_wait_s < 0.0 or not math.isfinite(boot_wait_s):
            raise ValueError(f"boot_wait_s must be finite and >= 0.0, got {boot_wait_s!r}")
        self._ser = serial.Serial(
            port=port,
            baudrate=baud,
            timeout=timeout_s,
            write_timeout=timeout_s,
        )
        try:
            # ESP32-S3 USB-UART DTR/RTS reset + ROM bootloader + setup() takes ~0.6-1.8 s.
            if boot_wait_s > 0.0:
                time.sleep(boot_wait_s)
            self._ser.reset_input_buffer()
        except BaseException:
            with contextlib.suppress(Exception):
                self._ser.close()
            raise

    def send_line(self, cmd: str) -> str:
        wire = cmd.rstrip("\r\n") + "\n"
        self._ser.write(wire.encode("utf-8"))
        self._ser.flush()
        line = self._ser.readline().decode("utf-8", errors="replace").strip()
        if not line:
            raise ProtocolError(f"Serial timeout waiting for response to {cmd.strip()!r}")
        return line

    def close(self) -> None:
        self._ser.close()


def _parse_modes(raw: str) -> tuple[int, ...]:
    """Parse a comma-separated non-empty subset of fault modes ``{0,1,2,3}``."""
    if not raw or not raw.strip():
        raise SystemExit(
            f"FAIL-CLOSED: --modes must be a non-empty comma-separated subset of {{0,1,2,3}}, got {raw!r}."
        )
    out: list[int] = []
    for tok in raw.split(","):
        cleaned = tok.strip()
        if len(cleaned) != 1 or cleaned not in "0123":
            raise SystemExit(
                f"FAIL-CLOSED: invalid mode token {tok!r} in --modes={raw!r}; expected values in {{0,1,2,3}}."
            )
        out.append(int(cleaned))
    return tuple(out)


def _parse_cli_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Live Dual-Board ESP32-S3 HIL v2 CLI runner (fail-closed; requires "
            "two distinct real serial ports)."
        )
    )
    parser.add_argument("--port-board1", required=False, default="", help="Serial port for Board 1 (DUT).")
    parser.add_argument("--port-board2", required=False, default="", help="Serial port for Board 2 (Guardian).")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--timeout-s", type=float, default=2.0)
    parser.add_argument("--boot-wait-s", type=float, default=2.0)
    parser.add_argument("--replicate-id", default="bench_rep01")
    parser.add_argument("--steps", type=int, default=10)
    parser.add_argument("--seed", type=int, default=2001)
    parser.add_argument("--glucose-x100", type=int, default=12000, help="Constant bench smoke glucose (mg/dL x 100).")
    parser.add_argument("--modes", default="0", help="Comma-separated fault modes from {0,1,2,3}.")
    parser.add_argument("--non-blind", action="store_true", help="Send expected duty to Board 2 (blind_guardian=False).")
    parser.add_argument("--cfg-settle-us", type=int, default=DEFAULT_GUARDIAN_SETTLE_US)
    parser.add_argument("--duty-tol-pct", type=float, default=DEFAULT_GUARDIAN_DUTY_TOL_PCT)
    parser.add_argument("--ch-disagree-pct", type=float, default=DEFAULT_GUARDIAN_CH_DISAGREE_PCT)
    parser.add_argument("--vref-mv", type=int, default=DEFAULT_GUARDIAN_VREF_MV)
    parser.add_argument(
        "--rc-tau-ms",
        type=float,
        default=10.0,
        help="RC low-pass filter time constant in milliseconds (default 10.0 for R=10k, C=1uF).",
    )
    parser.add_argument("--sync-feedback", action="store_true", help="Forward measured delivery to Board 1 SYNC_DELIVERED.")
    parser.add_argument("--feedback-source", choices=("digital", "analog"), default="digital")
    parser.add_argument(
        "--allow-digital-fallback",
        action="store_true",
        help="Allow explicit digital fallback when --feedback-source=analog reads unavailable.",
    )
    parser.add_argument(
        "--reset-between-modes",
        action="store_true",
        help="Call prepare_episode() (resets latches and Board 2 seq=0) when cycled mode changes.",
    )
    parser.add_argument("--out", type=Path, default=Path("dual_board_v2_bench.jsonl"))
    parser.add_argument("--raw-framing", action="store_true", help="Disable CRC-16 line framing.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Fail-closed live Dual-Board HIL CLI runner.

    Refuses to run without two distinct real serial ports (``--port-board1`` and
    ``--port-board2``). Never silently falls back to simulation or fabricates data.
    """
    args = _parse_cli_args(argv)
    p1 = str(args.port_board1).strip()
    p2 = str(args.port_board2).strip()
    if not p1 or not p2:
        raise SystemExit(
            "FAIL-CLOSED: both --port-board1 and --port-board2 are required for live dual-board HIL execution."
        )
    if p1.lower() == p2.lower():
        raise SystemExit(
            f"FAIL-CLOSED: --port-board1 and --port-board2 must be distinct serial ports (both {p1!r})."
        )
    if args.steps < 1 or args.steps > MAX_STEP_INDEX_V2 + 1:
        raise SystemExit(
            f"FAIL-CLOSED: --steps must be in [1, {MAX_STEP_INDEX_V2 + 1}], got {args.steps}."
        )
    if args.baud <= 0:
        raise SystemExit(f"FAIL-CLOSED: --baud must be > 0, got {args.baud}.")
    if not math.isfinite(args.timeout_s) or args.timeout_s <= 0.0:
        raise SystemExit(f"FAIL-CLOSED: --timeout-s must be finite and > 0.0, got {args.timeout_s!r}.")
    if not math.isfinite(args.boot_wait_s) or args.boot_wait_s < 0.0:
        raise SystemExit(f"FAIL-CLOSED: --boot-wait-s must be finite and >= 0.0, got {args.boot_wait_s!r}.")
    if not (0 <= args.seed <= 2_147_483_647):
        raise SystemExit(f"FAIL-CLOSED: --seed out of range [0, 2147483647], got {args.seed}.")
    if not (0 <= args.glucose_x100 <= 100_000):
        raise SystemExit(f"FAIL-CLOSED: --glucose-x100 out of range [0, 100000], got {args.glucose_x100}.")
    if not math.isfinite(args.rc_tau_ms) or args.rc_tau_ms <= 0.0:
        raise SystemExit(f"FAIL-CLOSED: --rc-tau-ms must be finite and > 0.0, got {args.rc_tau_ms!r}.")
    modes = _parse_modes(str(args.modes))
    try:
        gcfg = GuardianConfig(
            analog_settle_us=args.cfg_settle_us,
            duty_tol_pct=args.duty_tol_pct,
            ch_disagree_pct=args.ch_disagree_pct,
            vref_mv=args.vref_mv,
        )
    except ProtocolError as exc:
        raise SystemExit(f"FAIL-CLOSED: invalid GuardianConfig: {exc}") from exc
    min_timeout_s = (gcfg.analog_settle_us / 1_000_000.0) + 0.15
    if args.timeout_s <= min_timeout_s:
        raise SystemExit(
            f"FAIL-CLOSED: --timeout-s ({args.timeout_s}) must be > "
            f"(cfg_settle_us / 1e6) + 0.15 ({min_timeout_s:.4f} s) to avoid "
            "serial timeout during Board 2 RC settling and ADS1115 capture."
        )
    blind_guardian = not args.non_blind
    out_raw = str(args.out).strip()
    if not out_raw or out_raw == ".":
        raise SystemExit("FAIL-CLOSED: --out must specify a non-empty file path.")
    if args.out.is_symlink() or args.out.is_dir() or args.out.exists():
        raise SystemExit(
            f"FAIL-CLOSED: refusing to overwrite existing path or symlink {args.out}."
        )

    with contextlib.ExitStack() as stack:
        ser1 = _PySerialLineTransport(p1, baud=args.baud, timeout_s=args.timeout_s, boot_wait_s=args.boot_wait_s)

        def _safe_close(t: _PySerialLineTransport) -> None:
            with contextlib.suppress(Exception):
                t.close()

        stack.callback(_safe_close, ser1)
        ser2 = _PySerialLineTransport(p2, baud=args.baud, timeout_s=args.timeout_s, boot_wait_s=args.boot_wait_s)
        stack.callback(_safe_close, ser2)

        b1 = Board1Client(ser1, port=p1)
        b2 = Board2GuardianClient(ser2, port=p2)
        coord = DualBoardCoordinator(
            b1,
            b2,
            replicate_id=args.replicate_id,
            calibration=AnalogCalibration(
                adc_slope_v_per_count=ADS1115_LSB_V,
                adc_intercept_v=0.0,
                vref_v=gcfg.vref_mv / 1000.0,
                rc_tau_ms=args.rc_tau_ms,
            ),
            bench_executed=True,
            status_tag="BENCH_EXECUTED",
        )
        try:
            prov = coord.handshake(use_crc16=not args.raw_framing)
            st = b2.selftest()
            if st.get("pass") is not True:
                raise ProtocolError(
                    f"Board 2 SELFTEST failed (analog_status={st.get('analog_status')!r}, "
                    f"overrange={st.get('overrange')!r}); aborting bench run."
                )
            coord.prepare_episode(guardian_cfg=gcfg)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            guardian_cfg_dict = {
                "analog_settle_us": gcfg.analog_settle_us,
                "duty_tol_pct": gcfg.duty_tol_pct,
                "ch_disagree_pct": gcfg.ch_disagree_pct,
                "vref_mv": gcfg.vref_mv,
            }
            with args.out.open("x", encoding="utf-8", newline="\n") as fh:
                fh.write(
                    json.dumps(
                        {
                            "record_type": "provenance",
                            "provenance": prov.to_dict(),
                            "modes": list(modes),
                            "blind_guardian": blind_guardian,
                            "guardian_cfg": guardian_cfg_dict,
                            "sync_feedback": bool(args.sync_feedback),
                            "feedback_source": args.feedback_source,
                            "allow_digital_fallback": bool(args.allow_digital_fallback),
                            "reset_between_modes": bool(args.reset_between_modes),
                        }
                    )
                    + "\n"
                )
                fh.flush()
                steps_written = 0
                run_error: str | None = None
                prev_mode: int | None = None
                try:
                    for k in range(args.steps):
                        mode = modes[k % len(modes)]
                        if args.reset_between_modes and prev_mode is not None and mode != prev_mode:
                            # Re-arm both boards (clears session_fault_latched and resets Board 2 seq=0).
                            coord.prepare_episode(guardian_cfg=gcfg)
                        rec = coord.execute_step(
                            args.seed,
                            k,
                            args.glucose_x100,
                            arm=1,
                            mode=mode,
                            blind_guardian=blind_guardian,
                            sync_feedback=bool(args.sync_feedback),
                            feedback_source=args.feedback_source,
                            allow_digital_fallback=bool(args.allow_digital_fallback),
                        )
                        fh.write(json.dumps({"record_type": "step", **rec}) + "\n")
                        fh.flush()
                        steps_written += 1
                        prev_mode = mode
                except BaseException as exc:
                    run_error = f"{type(exc).__name__}: {exc}"
                    raise
                finally:
                    fh.write(
                        json.dumps(
                            {
                                "record_type": "summary",
                                "bench_executed": True,
                                "status_tag": "BENCH_EXECUTED",
                                "transport_mode": "pwm_rc_ads1115",
                                "complete": run_error is None,
                                "steps_requested": int(args.steps),
                                "steps_written": steps_written,
                                "error": run_error,
                            }
                        )
                        + "\n"
                    )
                    fh.flush()
        finally:
            with contextlib.suppress(Exception):
                b1.off()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
