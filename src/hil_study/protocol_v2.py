"""Host-side protocol v2 client, strict response parser, and provenance adapter.

Independent of v1 ``hil_study.protocol``. Mirrors the exact UART JSON-line and
optional CRC-16/CCITT-FALSE wire contract of ``firmware/esp32s3_hil_v2/``:
- ``HELLO`` -> firmware identity, capabilities, and ``McuProvenance`` helper.
- ``SELFTEST`` -> 5-point PWM loopback sweep.
- ``WDT_TEST`` -> task-watchdog reboot acknowledgement.
- ``FRAME CRC16 | FRAME RAW`` -> CodonTraceSwarm ``cts::LineFrame`` framing toggle.
- ``RESET`` -> clears observer state and session fault latch; echoes active ``CTRL``.
- ``CTRL RESET`` -> restores default controller parameters (caller must reconfigure
  per-patient ``u_basal`` before stepping).
- ``CTRL <kp> <kd> <k_iob> <iob_tau_min> <hypo_cutoff_mg_dl> <u_basal_mu_min> [analog_settle_us]``
  -> configures controller parameters and verifies echoed values.
- ``STEP <seed> <step> <G_x100> <arm> <mode> [iso_u_x1000]`` -> enforces
  ``RESET -> CTRL -> STEP`` order, requires ``iso_u_mu_min`` iff ``arm == 3``,
  and strictly validates all v2 telemetry fields.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from hil_study._platform import ensure_codontrace_importable
from hil_study.line_frame import format_line_frame, parse_line_frame

ensure_codontrace_importable()

from codontrace.swarm.devices.esp32 import McuProvenance, parse_mcu_provenance

STUDY_ID_V2 = "claimgate-esp32-s3-hil-v2"
FW_SCHEMA_V2 = "hil_fw_v2"
EVAL_SEEDS_V2: tuple[int, ...] = tuple(range(2001, 2041))
MAX_STEP_INDEX_V2 = 2015
U_MAX_MU_MIN_V2 = 120.0
ISO_U_X1000_MAX_V2 = 120_000
PWM_MAX_DUTY_V2 = 1023
ANALOG_SETTLE_MIN_US = 2_000
ANALOG_SETTLE_MAX_US = 500_000
DEFAULT_ANALOG_SETTLE_US_BY_TRANSPORT: dict[str, int] = {
    "single_board_pwm": 0,
    "pwm_rc_ads1115": 50_000,
    "mcp4725_dac_ads1115": 5_000,
}
_ANALOG_TRANSPORTS: frozenset[str] = frozenset({"pwm_rc_ads1115", "mcp4725_dac_ads1115"})
ALPHA_V2 = 0.05
FAMILY_A_SIZE_V2 = 3

POWER_SPEC_V2: dict[str, object] = {
    "effect_size": 0.55,
    "alpha": ALPHA_V2 / FAMILY_A_SIZE_V2,
    "target_power": 0.80,
    "test": "paired",
    "alternative": "two-sided",
}

DEFAULT_G_TARGET_MG_DL_V2 = 110.0

DEFAULT_CTRL_PARAMS_V2: dict[str, float] = {
    "kp": 0.40,
    "kd": 4.00,
    "k_iob": 0.030,
    "iob_tau_min": 55.0,
    "hypo_cutoff_mg_dl": 95.0,
    "u_basal_mu_min": 8.0,
}

_CTRL_BOUNDS: dict[str, tuple[float, float]] = {
    "kp": (0.0, 5.0),
    "kd": (0.0, 50.0),
    "k_iob": (0.0, 1.0),
    "iob_tau_min": (10.0, 180.0),
    "hypo_cutoff_mg_dl": (50.0, 120.0),
    "u_basal_mu_min": (0.0, U_MAX_MU_MIN_V2),
}


class ProtocolError(RuntimeError):
    """Raised when host-to-firmware v2 validation or framing fails."""


def _reject_json_const(token: str) -> Any:
    raise ProtocolError(f"Non-standard JSON constant {token!r} rejected.")


class ProtocolOrderError(ProtocolError):
    """Raised when commands violate the required ``RESET -> CTRL -> STEP`` order."""


class FirmwareErrorResponse(ProtocolError):
    """Raised when firmware replies with ``ok: false``."""

    def __init__(
        self,
        parsed_error: dict[str, Any],
        raw: Mapping[str, Any],
    ) -> None:
        self.err: str = str(parsed_error["err"])
        self.cmd: str | None = parsed_error.get("cmd")
        self.crc_errors: int | None = parsed_error.get("crc_errors")
        self.format_errors: int | None = parsed_error.get("format_errors")
        self.overflows: int | None = parsed_error.get("overflows")
        self.raw: dict[str, Any] = dict(raw)
        super().__init__(f"Firmware v2 error ({self.err}): {self.raw}")


class LineTransport(Protocol):
    """Minimal line-oriented transport contract for the v2 protocol client."""

    def send_line(self, cmd: str) -> str: ...


@dataclass(frozen=True, slots=True)
class CtrlParamsV2:
    """Validated PD+IOB controller parameters sent via ``CTRL``."""

    kp: float
    kd: float
    k_iob: float
    iob_tau_min: float
    hypo_cutoff_mg_dl: float
    u_basal_mu_min: float
    analog_settle_us: int | None = None
    allow_zero_analog_settle: bool = True

    def __post_init__(self) -> None:
        for name, (lo, hi) in _CTRL_BOUNDS.items():
            val = _require_finite_float(name, getattr(self, name), minimum=lo, maximum=hi)
            object.__setattr__(self, name, val)
        if self.analog_settle_us is not None:
            settle = _validate_analog_settle_us(
                self.analog_settle_us,
                allow_zero=self.allow_zero_analog_settle,
            )
            object.__setattr__(self, "analog_settle_us", settle)

    def as_dict(self) -> dict[str, float]:
        return {
            "kp": self.kp,
            "kd": self.kd,
            "k_iob": self.k_iob,
            "iob_tau_min": self.iob_tau_min,
            "hypo_cutoff_mg_dl": self.hypo_cutoff_mg_dl,
            "u_basal_mu_min": self.u_basal_mu_min,
        }


def _validate_analog_settle_us(
    value: object,
    *,
    allow_zero: bool,
    name: str = "analog_settle_us",
) -> int:
    ival = _require_strict_int(name, value, maximum=ANALOG_SETTLE_MAX_US)
    if allow_zero and ival == 0:
        return 0
    if ival < ANALOG_SETTLE_MIN_US:
        raise ProtocolError(f"Field {name!r} must be >= {ANALOG_SETTLE_MIN_US}, got {ival}.")
    return ival


def _require_strict_int(
    name: str,
    value: object,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(f"Field {name!r} must be an integer, got {type(value).__name__}.")
    if minimum is not None and value < minimum:
        raise ProtocolError(f"Field {name!r} must be >= {minimum}, got {value}.")
    if maximum is not None and value > maximum:
        raise ProtocolError(f"Field {name!r} must be <= {maximum}, got {value}.")
    return value


def _require_strict_bool(name: str, value: object) -> bool:
    if type(value) is not bool:
        raise ProtocolError(f"Field {name!r} must be a boolean, got {type(value).__name__}.")
    return value


def _require_finite_float(
    name: str,
    value: object,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"Field {name!r} must be numeric, got {type(value).__name__}.")
    fval = float(value)
    if not math.isfinite(fval):
        raise ProtocolError(f"Field {name!r} must be finite, got {value!r}.")
    if minimum is not None and fval < minimum:
        raise ProtocolError(f"Field {name!r} must be >= {minimum}, got {fval}.")
    if maximum is not None and fval > maximum:
        raise ProtocolError(f"Field {name!r} must be <= {maximum}, got {fval}.")
    return fval


def _require_nonempty_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProtocolError(f"Field {name!r} must be a non-empty string, got {value!r}.")
    return value


def _require_key(resp: Mapping[str, Any], key: str) -> Any:
    if key not in resp:
        raise ProtocolError(f"Missing required firmware v2 field {key!r}: {dict(resp)}")
    return resp[key]


def parse_v2_error(resp: Mapping[str, Any]) -> dict[str, Any]:
    """Parse a firmware v2 error object, including framing error counters when present."""
    if not isinstance(resp, Mapping):
        raise ProtocolError(f"Error response must be a mapping, got {type(resp).__name__}.")
    err = _require_nonempty_str("err", _require_key(resp, "err"))
    parsed: dict[str, Any] = {"ok": False, "err": err}
    if "cmd" in resp and resp["cmd"] is not None:
        parsed["cmd"] = _require_nonempty_str("cmd", resp["cmd"])
    for counter_key in ("crc_errors", "format_errors", "overflows"):
        if counter_key in resp and resp[counter_key] is not None:
            parsed[counter_key] = _require_strict_int(counter_key, resp[counter_key], minimum=0)
    return parsed


def mcu_provenance_from_hello(
    hello: Mapping[str, Any],
    *,
    board_id: str,
    capture_metric_name: str,
    capture_error: float,
    median_latency_us: float,
    p99_latency_us: float,
    loopback_mode: bool = True,
) -> McuProvenance:
    """Build and validate a ClaimGate ``McuProvenance`` record from a v2 ``HELLO`` reply."""
    payload = {
        "mcu_arch": _require_nonempty_str("mcu_arch", _require_key(hello, "mcu_arch")),
        "board_id": board_id,
        "flash_bytes": _require_strict_int("flash_bytes", _require_key(hello, "flash_bytes"), minimum=1),
        "psram_bytes": _require_strict_int("psram_bytes", _require_key(hello, "psram_bytes"), minimum=0),
        "firmware_sha256": _require_nonempty_str("firmware_sha256", _require_key(hello, "firmware_sha256")),
        "reset_reason": _require_nonempty_str("reset_reason", _require_key(hello, "reset_reason")),
        "cpu_mhz": _require_finite_float("cpu_mhz", _require_key(hello, "cpu_mhz"), minimum=1e-6),
        "transport_mode": _require_nonempty_str("transport_mode", _require_key(hello, "transport_mode")),
        "loopback_mode": loopback_mode,
        "capture_metric_name": capture_metric_name,
        "capture_error": capture_error,
        "median_latency_us": median_latency_us,
        "p99_latency_us": p99_latency_us,
    }
    return parse_mcu_provenance(payload)


def _validate_ctrl_echo(ctrl_obj: object, name: str = "ctrl") -> dict[str, float]:
    if not isinstance(ctrl_obj, Mapping):
        raise ProtocolError(f"Field {name!r} must be a mapping, got {type(ctrl_obj).__name__}.")
    out: dict[str, float] = {}
    for key, (lo, hi) in _CTRL_BOUNDS.items():
        out[key] = _require_finite_float(f"{name}.{key}", _require_key(ctrl_obj, key), minimum=lo, maximum=hi)
    if "g_target_mg_dl" in ctrl_obj:
        g_target = _require_finite_float(
            f"{name}.g_target_mg_dl", ctrl_obj["g_target_mg_dl"], minimum=0.0, maximum=1000.0
        )
        if not math.isclose(g_target, DEFAULT_G_TARGET_MG_DL_V2, rel_tol=0.0, abs_tol=1e-4):
            raise ProtocolError(
                f"Field {name!r}.g_target_mg_dl mismatch: expected {DEFAULT_G_TARGET_MG_DL_V2}, got {g_target}."
            )
    return out


class HilV2Client:
    """Stateful strict client enforcing the ESP32-S3 HIL v2 UART contract."""

    def __init__(self, transport: LineTransport, *, crc16: bool = False) -> None:
        self._transport = transport
        self.crc16_enabled: bool = False
        self.reset_done: bool = False
        self.ctrl_configured: bool = False
        self.transport_mode: str | None = None
        self.analog_path_enabled: bool | None = None
        self.last_ctrl_echo: dict[str, float] | None = None
        self.last_analog_settle_us: int | None = None
        self.host_crc_errors: int = 0
        if crc16:
            self.set_frame_mode("CRC16")

    def _allow_zero_analog_settle(self) -> bool:
        return not (self.analog_path_enabled is True or self.transport_mode in _ANALOG_TRANSPORTS)

    def _decode_json_line(self, raw_line: str, *, expect_crc16: bool) -> dict[str, Any]:
        if not raw_line:
            raise ProtocolError("Empty response line from firmware v2.")
        if expect_crc16:
            try:
                text = parse_line_frame(raw_line)
            except ValueError as exc:
                self.host_crc_errors += 1
                raise ProtocolError(f"CRC-16 frame verification failed: {exc}") from exc
        else:
            text = raw_line.strip()
        try:
            decoded = json.loads(text, parse_constant=_reject_json_const)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"Invalid JSON from firmware v2: {exc.msg}") from exc
        if not isinstance(decoded, dict):
            raise ProtocolError(f"Expected JSON object from firmware v2, got {type(decoded).__name__}.")
        return decoded

    def _transact(
        self,
        command: str,
        *,
        expected_cmd: str | None = None,
        send_crc16: bool | None = None,
        expect_crc16: bool | None = None,
    ) -> dict[str, Any]:
        use_tx_crc = self.crc16_enabled if send_crc16 is None else send_crc16
        use_rx_crc = self.crc16_enabled if expect_crc16 is None else expect_crc16
        wire = format_line_frame(command) if use_tx_crc else (command + "\n")
        raw_reply = self._transport.send_line(wire)
        msg = self._decode_json_line(raw_reply, expect_crc16=use_rx_crc)
        ok_val = _require_strict_bool("ok", _require_key(msg, "ok"))
        if not ok_val:
            raise FirmwareErrorResponse(parse_v2_error(msg), msg)
        if expected_cmd is not None:
            actual_cmd = _require_nonempty_str("cmd", _require_key(msg, "cmd"))
            if actual_cmd != expected_cmd:
                raise ProtocolError(f"Expected cmd={expected_cmd!r}, got {actual_cmd!r}.")
        return msg

    def hello(self) -> dict[str, Any]:
        msg = self._transact("HELLO", expected_cmd="HELLO")
        fw_schema = _require_nonempty_str("fw_schema", _require_key(msg, "fw_schema"))
        if fw_schema != FW_SCHEMA_V2:
            raise ProtocolError(f"Expected fw_schema={FW_SCHEMA_V2!r}, got {fw_schema!r}.")
        _require_nonempty_str("mcu_arch", _require_key(msg, "mcu_arch"))
        _require_strict_int("flash_bytes", _require_key(msg, "flash_bytes"), minimum=1)
        _require_strict_int("psram_bytes", _require_key(msg, "psram_bytes"), minimum=0)
        _require_finite_float("cpu_mhz", _require_key(msg, "cpu_mhz"), minimum=1e-6)
        _require_nonempty_str("firmware_sha256", _require_key(msg, "firmware_sha256"))
        _require_nonempty_str("reset_reason", _require_key(msg, "reset_reason"))
        transport_mode = _require_nonempty_str("transport_mode", _require_key(msg, "transport_mode"))
        _require_strict_bool("session_fault_latched", _require_key(msg, "session_fault_latched"))
        if "analog_path_enabled" in msg:
            self.analog_path_enabled = _require_strict_bool(
                "analog_path_enabled", msg["analog_path_enabled"]
            )
        else:
            self.analog_path_enabled = transport_mode in _ANALOG_TRANSPORTS
        self.transport_mode = transport_mode
        if "analog_settle_us" in msg:
            self.last_analog_settle_us = _validate_analog_settle_us(
                msg["analog_settle_us"],
                allow_zero=self._allow_zero_analog_settle(),
            )
        if "crc_errors" in msg:
            _require_strict_int("crc_errors", msg["crc_errors"], minimum=0)
        return msg

    def selftest(self) -> dict[str, Any]:
        msg = self._transact("SELFTEST", expected_cmd="SELFTEST")
        overall_pass = _require_strict_bool("pass", _require_key(msg, "pass"))
        points = _require_key(msg, "points")
        if not isinstance(points, list) or len(points) != 5:
            raise ProtocolError(f"SELFTEST must return exactly 5 sweep points; got {points!r}.")
        parsed_points: list[dict[str, Any]] = []
        for idx, pt in enumerate(points):
            if not isinstance(pt, Mapping):
                raise ProtocolError(f"SELFTEST points[{idx}] must be a mapping.")
            parsed_points.append(
                {
                    "duty_cmd": _require_finite_float(f"points[{idx}].duty_cmd", _require_key(pt, "duty_cmd")),
                    "duty_cap": _require_finite_float(f"points[{idx}].duty_cap", _require_key(pt, "duty_cap")),
                    "edges": _require_strict_int(f"points[{idx}].edges", _require_key(pt, "edges"), minimum=0),
                    "period_us": _require_finite_float(f"points[{idx}].period_us", _require_key(pt, "period_us"), minimum=0.0),
                    "err_pct": _require_finite_float(f"points[{idx}].err_pct", _require_key(pt, "err_pct"), minimum=0.0),
                    "guard_fault": _require_nonempty_str(f"points[{idx}].guard_fault", _require_key(pt, "guard_fault")),
                    "pass": _require_strict_bool(f"points[{idx}].pass", _require_key(pt, "pass")),
                }
            )
        expected_pass = all(p["pass"] for p in parsed_points)
        if overall_pass != expected_pass:
            raise ProtocolError(
                f"SELFTEST overall pass={overall_pass} inconsistent with point results "
                f"{[p['pass'] for p in parsed_points]!r}."
            )
        expected_sweeps = (0.0, 25.0, 50.0, 75.0, 100.0)
        got_duties = [p["duty_cmd"] for p in parsed_points]
        if len({round(d, 2) for d in got_duties}) != 5 or any(
            not math.isclose(got, exp, rel_tol=0.0, abs_tol=0.1)
            for got, exp in zip(sorted(got_duties), expected_sweeps, strict=True)
        ):
            raise ProtocolError(
                f"SELFTEST duty_cmd sweep {got_duties!r} does not cover distinct expected points "
                f"{expected_sweeps!r}."
            )
        return {"ok": True, "cmd": "SELFTEST", "points": parsed_points, "pass": overall_pass}

    def wdt_test(self) -> dict[str, Any]:
        """Trigger a task-watchdog reboot and reset local client framing/session state.

        ``esp32s3_hil_v2.ino`` does not zero PWM output before blocking for the
        ~3 s TWDT reboot back to ``RAW`` framing and default ``CTRL``, so run
        ``WDT_TEST`` only while idle at 0% duty.
        """
        msg = self._transact("WDT_TEST", expected_cmd="WDT_TEST")
        self.crc16_enabled = False
        self.reset_done = False
        self.ctrl_configured = False
        self.last_analog_settle_us = None
        return dict(msg)

    def set_frame_mode(self, mode: str) -> dict[str, Any]:
        key = mode.strip().upper()
        if key not in ("CRC16", "RAW"):
            raise ValueError(f"Frame mode must be 'CRC16' or 'RAW', got {mode!r}.")
        expect_crc = key == "CRC16"
        msg = self._transact(
            f"FRAME {key}",
            expected_cmd="FRAME",
            send_crc16=self.crc16_enabled,
            expect_crc16=expect_crc,
        )
        reported_mode = _require_nonempty_str("mode", _require_key(msg, "mode")).lower()
        if reported_mode != key.lower():
            raise ProtocolError(f"FRAME mode mismatch: requested {key.lower()!r}, got {reported_mode!r}.")
        crc_errors = _require_strict_int("crc_errors", _require_key(msg, "crc_errors"), minimum=0)
        self.crc16_enabled = expect_crc
        return {"ok": True, "cmd": "FRAME", "mode": reported_mode, "crc_errors": crc_errors}

    def reset(self) -> dict[str, Any]:
        msg = self._transact("RESET", expected_cmd="RESET")
        latched = _require_strict_bool("session_fault_latched", _require_key(msg, "session_fault_latched"))
        if latched:
            raise ProtocolError("RESET failed to clear session_fault_latched.")
        ctrl_echo = _validate_ctrl_echo(_require_key(msg, "ctrl"))
        if self.ctrl_configured and self.last_ctrl_echo is not None:
            for key, prev_val in self.last_ctrl_echo.items():
                if not math.isclose(ctrl_echo[key], prev_val, rel_tol=0.0, abs_tol=1e-4):
                    raise ProtocolError(
                        f"RESET ctrl echo mismatch for {key}: expected {prev_val}, echoed {ctrl_echo[key]}."
                    )
        self.last_ctrl_echo = ctrl_echo
        out: dict[str, Any] = {
            "ok": True,
            "cmd": "RESET",
            "session_fault_latched": False,
            "ctrl": ctrl_echo,
        }
        if "analog_settle_us" in msg:
            settle = _validate_analog_settle_us(
                msg["analog_settle_us"],
                allow_zero=self._allow_zero_analog_settle(),
            )
            self.last_analog_settle_us = settle
            out["analog_settle_us"] = settle
        self.reset_done = True
        self.ctrl_configured = False
        return out

    def ctrl_reset(self) -> dict[str, Any]:
        msg = self._transact("CTRL RESET", expected_cmd="CTRL")
        action = _require_nonempty_str("action", _require_key(msg, "action"))
        if action != "reset":
            raise ProtocolError(f"Expected CTRL RESET action='reset', got {action!r}.")
        ctrl_echo = _validate_ctrl_echo(_require_key(msg, "ctrl"))
        for key, default_val in DEFAULT_CTRL_PARAMS_V2.items():
            if not math.isclose(ctrl_echo[key], default_val, rel_tol=0.0, abs_tol=1e-4):
                raise ProtocolError(
                    f"CTRL RESET echo mismatch for {key}: expected {default_val}, echoed {ctrl_echo[key]}."
                )
        settle = _validate_analog_settle_us(
            _require_key(msg, "analog_settle_us"),
            allow_zero=self._allow_zero_analog_settle(),
        )
        self.last_ctrl_echo = ctrl_echo
        self.last_analog_settle_us = settle
        self.ctrl_configured = False
        return {
            "ok": True,
            "cmd": "CTRL",
            "action": action,
            "ctrl": ctrl_echo,
            "analog_settle_us": settle,
        }

    def set_ctrl(
        self,
        kp: float,
        kd: float,
        k_iob: float,
        iob_tau_min: float,
        hypo_cutoff_mg_dl: float,
        u_basal_mu_min: float,
        *,
        analog_settle_us: int | None = None,
        tol: float = 1e-4,
    ) -> dict[str, Any]:
        if not self.reset_done:
            raise ProtocolOrderError("RESET must be called before CTRL.")
        allow_zero = self._allow_zero_analog_settle()
        params = CtrlParamsV2(
            kp=kp,
            kd=kd,
            k_iob=k_iob,
            iob_tau_min=iob_tau_min,
            hypo_cutoff_mg_dl=hypo_cutoff_mg_dl,
            u_basal_mu_min=u_basal_mu_min,
            analog_settle_us=analog_settle_us,
            allow_zero_analog_settle=allow_zero,
        )
        parts = [
            "CTRL",
            f"{params.kp:.6f}",
            f"{params.kd:.6f}",
            f"{params.k_iob:.6f}",
            f"{params.iob_tau_min:.6f}",
            f"{params.hypo_cutoff_mg_dl:.6f}",
            f"{params.u_basal_mu_min:.6f}",
        ]
        if params.analog_settle_us is not None:
            parts.append(str(params.analog_settle_us))
        msg = self._transact(" ".join(parts), expected_cmd="CTRL")
        ctrl_echo = _validate_ctrl_echo(_require_key(msg, "ctrl"))
        requested = params.as_dict()
        for key, req_val in requested.items():
            if not math.isclose(ctrl_echo[key], req_val, rel_tol=0.0, abs_tol=tol):
                raise ProtocolError(
                    f"CTRL echo mismatch for {key}: requested {req_val}, echoed {ctrl_echo[key]}."
                )
        echoed_settle: int | None = None
        if "analog_settle_us" in msg:
            echoed_settle = _validate_analog_settle_us(
                msg["analog_settle_us"],
                allow_zero=allow_zero,
            )
            if params.analog_settle_us is not None and echoed_settle != params.analog_settle_us:
                raise ProtocolError(
                    f"CTRL echo mismatch for analog_settle_us: "
                    f"requested {params.analog_settle_us}, echoed {echoed_settle}."
                )
        elif params.analog_settle_us is not None:
            raise ProtocolError("CTRL reply omitted analog_settle_us echo.")
        self.last_ctrl_echo = ctrl_echo
        self.last_analog_settle_us = echoed_settle
        self.ctrl_configured = True
        out: dict[str, Any] = {"ok": True, "cmd": "CTRL", "ctrl": ctrl_echo}
        if echoed_settle is not None:
            out["analog_settle_us"] = echoed_settle
        return out

    def step(
        self,
        seed: int,
        step_idx: int,
        g_x100: int,
        arm: int,
        mode: int = 0,
        *,
        iso_u_mu_min: float | None = None,
    ) -> dict[str, Any]:
        if not self.reset_done:
            raise ProtocolOrderError("RESET must be called before STEP.")
        if not self.ctrl_configured:
            raise ProtocolOrderError("CTRL must be configured after RESET before STEP.")
        seed_i = _require_strict_int("seed", seed, minimum=0, maximum=2_147_483_647)
        step_i = _require_strict_int("step_idx", step_idx, minimum=0, maximum=MAX_STEP_INDEX_V2)
        g_i = _require_strict_int("g_x100", g_x100, minimum=0, maximum=100_000)
        arm_i = _require_strict_int("arm", arm, minimum=0, maximum=3)
        mode_i = _require_strict_int("mode", mode, minimum=0, maximum=3)

        if arm_i == 3:
            if iso_u_mu_min is None:
                raise ValueError("iso_u_mu_min is required when arm == 3 (hardware iso_dose).")
            iso_val = _require_finite_float(
                "iso_u_mu_min",
                iso_u_mu_min,
                minimum=0.0,
                maximum=U_MAX_MU_MIN_V2,
            )
            iso_x1000 = round(iso_val * 1000.0)
            if not (0 <= iso_x1000 <= ISO_U_X1000_MAX_V2):
                raise ProtocolError(f"Encoded iso_u_x1000={iso_x1000} out of range [0, {ISO_U_X1000_MAX_V2}].")
            cmd = f"STEP {seed_i} {step_i} {g_i} {arm_i} {mode_i} {iso_x1000}"
        else:
            if iso_u_mu_min is not None:
                raise ValueError(f"iso_u_mu_min must be None when arm != 3; got arm={arm_i}.")
            cmd = f"STEP {seed_i} {step_i} {g_i} {arm_i} {mode_i}"

        msg = self._transact(cmd, expected_cmd="STEP")
        echo_seed = _require_strict_int("seed", _require_key(msg, "seed"), minimum=0, maximum=2_147_483_647)
        echo_step = _require_strict_int("step", _require_key(msg, "step"), minimum=0, maximum=MAX_STEP_INDEX_V2)
        echo_arm = _require_strict_int("arm", _require_key(msg, "arm"), minimum=0, maximum=3)
        echo_mode = _require_strict_int("mode", _require_key(msg, "mode"), minimum=0, maximum=3)
        if (echo_seed, echo_step, echo_arm, echo_mode) != (seed_i, step_i, arm_i, mode_i):
            raise ProtocolError(
                f"STEP echo mismatch: requested (seed={seed_i}, step={step_i}, arm={arm_i}, mode={mode_i}), "
                f"got (seed={echo_seed}, step={echo_step}, arm={echo_arm}, mode={echo_mode})."
            )
        return {
            "ok": True,
            "cmd": "STEP",
            "seed": echo_seed,
            "step": echo_step,
            "arm": echo_arm,
            "mode": echo_mode,
            "u_cmd": _require_finite_float("u_cmd", _require_key(msg, "u_cmd"), minimum=0.0),
            "u_drive": _require_finite_float("u_drive", _require_key(msg, "u_drive"), minimum=0.0),
            "u_eff": _require_finite_float("u_eff", _require_key(msg, "u_eff"), minimum=0.0),
            "iob_mu": _require_finite_float("iob_mu", _require_key(msg, "iob_mu"), minimum=0.0),
            "duty_cmd": _require_strict_int("duty_cmd", _require_key(msg, "duty_cmd"), minimum=0, maximum=PWM_MAX_DUTY_V2),
            "duty_cap": _require_finite_float("duty_cap", _require_key(msg, "duty_cap"), minimum=0.0, maximum=100.0),
            "edges": _require_strict_int("edges", _require_key(msg, "edges"), minimum=0),
            "window_us": _require_strict_int("window_us", _require_key(msg, "window_us"), minimum=0),
            "period_us": _require_finite_float("period_us", _require_key(msg, "period_us"), minimum=0.0),
            "latency_us": _require_strict_int("latency_us", _require_key(msg, "latency_us"), minimum=0),
            "step_fault_flag": _require_strict_int("step_fault_flag", _require_key(msg, "step_fault_flag"), minimum=0),
            "session_fault_latched": _require_strict_bool(
                "session_fault_latched",
                _require_key(msg, "session_fault_latched"),
            ),
            "guard_fault": _require_nonempty_str("guard_fault", _require_key(msg, "guard_fault")),
            "guard_mode": _require_nonempty_str("guard_mode", _require_key(msg, "guard_mode")),
            "transport_mode": _require_nonempty_str("transport_mode", _require_key(msg, "transport_mode")),
            "analog_status": _require_nonempty_str("analog_status", _require_key(msg, "analog_status")),
            "adc_raw": _require_strict_int("adc_raw", _require_key(msg, "adc_raw")),
            "voltage_v": _require_finite_float("voltage_v", _require_key(msg, "voltage_v")),
            "crc_errors": _require_strict_int("crc_errors", _require_key(msg, "crc_errors"), minimum=0),
        }


class MockFirmwareV2Transport:
    """In-memory mock matching the ``esp32s3_hil_v2`` UART wire contract for unit tests."""

    def __init__(
        self,
        *,
        transport_mode: str = "single_board_pwm",
        firmware_sha256: str = "a" * 64,
        mac: str = "00:11:22:33:44:55",
    ) -> None:
        self.transport_mode = transport_mode
        self.firmware_sha256 = firmware_sha256
        self.mac = mac
        self.crc16_mode = False
        self.crc_errors = 0
        self.format_errors = 0
        self.overflows = 0
        self.session_fault_latched = False
        self.ctrl = dict(DEFAULT_CTRL_PARAMS_V2)
        self.analog_settle_us = DEFAULT_ANALOG_SETTLE_US_BY_TRANSPORT.get(
            transport_mode,
            ANALOG_SETTLE_MIN_US,
        )
        self.has_prev_g = False
        self.prev_g = 0.0
        self.s1_hat_mu = 0.0
        self.s2_hat_mu = 0.0
        self.last_commands: list[str] = []
        self._next_error: dict[str, Any] | None = None

    def inject_next_error(self, payload: Mapping[str, Any]) -> None:
        self._next_error = dict(payload)

    def _emit(self, obj: Mapping[str, Any]) -> str:
        payload = json.dumps(dict(obj), separators=(",", ":"))
        return format_line_frame(payload) if self.crc16_mode else (payload + "\n")

    def _update_iob(self, u_delivered: float) -> None:
        excess = max(0.0, u_delivered - self.ctrl["u_basal_mu_min"])
        tau = self.ctrl["iob_tau_min"]
        dt = 5.0
        e = math.exp(-dt / tau)
        s1_ss = excess * tau
        s1_next = s1_ss + (self.s1_hat_mu - s1_ss) * e
        s2_next = s1_ss + (self.s2_hat_mu - s1_ss + (self.s1_hat_mu - s1_ss) * (dt / tau)) * e
        self.s1_hat_mu = max(0.0, s1_next)
        self.s2_hat_mu = max(0.0, s2_next)

    def send_line(self, cmd: str) -> str:
        if self.crc16_mode:
            try:
                line = parse_line_frame(cmd)
            except ValueError:
                self.crc_errors += 1
                return self._emit(
                    {
                        "ok": False,
                        "err": "bad_crc",
                        "crc_errors": self.crc_errors,
                        "format_errors": self.format_errors,
                        "overflows": self.overflows,
                    }
                )
        else:
            line = cmd.strip()

        self.last_commands.append(line)
        if self._next_error is not None:
            err_obj = self._next_error
            self._next_error = None
            return self._emit(err_obj)

        if line == "HELLO":
            return self._emit(
                {
                    "ok": True,
                    "cmd": "HELLO",
                    "fw_schema": FW_SCHEMA_V2,
                    "mcu_arch": "esp32s3",
                    "chip_rev": 2,
                    "cpu_mhz": 240,
                    "flash_bytes": 16 * 1024 * 1024,
                    "psram_bytes": 8 * 1024 * 1024,
                    "firmware_sha256": self.firmware_sha256,
                    "reset_reason": "POWERON",
                    "pins": {"pwm_out": 21, "capture_in": 1},
                    "pwm_hz": 1000,
                    "pwm_bits": 10,
                    "transport_mode": self.transport_mode,
                    "edge_capture_enabled": True,
                    "analog_path_enabled": self.transport_mode != "single_board_pwm",
                    "analog_settle_us": self.analog_settle_us,
                    "max_step": MAX_STEP_INDEX_V2,
                    "mac": self.mac,
                    "swarm_lib_version": "0.13.0",
                    "swarm_lib_commit": "b1cd7dd",
                    "frame_mode": "crc16" if self.crc16_mode else "raw",
                    "crc_errors": self.crc_errors,
                    "guard_min_hz": 850,
                    "guard_max_hz": 1150,
                    "session_fault_latched": self.session_fault_latched,
                    "ctrl": {**self.ctrl, "g_target_mg_dl": DEFAULT_G_TARGET_MG_DL_V2},
                }
            )
        if line == "SELFTEST":
            points = []
            for pct in (0, 25, 50, 75, 100):
                duty_hw = round((pct / 100.0) * PWM_MAX_DUTY_V2)
                cmd_pct = round((duty_hw / PWM_MAX_DUTY_V2) * 100.0, 2)
                interior = 5 <= duty_hw <= PWM_MAX_DUTY_V2 - 5
                points.append(
                    {
                        "duty_cmd": cmd_pct,
                        "duty_cap": cmd_pct,
                        "edges": 20 if interior else 0,
                        "period_us": 1000.0 if interior else 0.0,
                        "err_pct": 0.0,
                        "guard_fault": "none",
                        "pass": True,
                    }
                )
            return self._emit({"ok": True, "cmd": "SELFTEST", "points": points, "pass": True})
        if line == "WDT_TEST":
            reply = self._emit({"ok": True, "cmd": "WDT_TEST", "note": "blocking_for_hw_twdt"})
            # Mirror esp32s3_hil_v2.ino TWDT reboot back to RAW framing and default CTRL.
            self.crc16_mode = False
            self.ctrl = dict(DEFAULT_CTRL_PARAMS_V2)
            self.analog_settle_us = DEFAULT_ANALOG_SETTLE_US_BY_TRANSPORT.get(
                self.transport_mode,
                ANALOG_SETTLE_MIN_US,
            )
            self.has_prev_g = False
            self.prev_g = 0.0
            self.s1_hat_mu = 0.0
            self.s2_hat_mu = 0.0
            self.session_fault_latched = False
            return reply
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
            self.session_fault_latched = False
            return self._emit(
                {
                    "ok": True,
                    "cmd": "RESET",
                    "session_fault_latched": False,
                    "ctrl": {**self.ctrl, "g_target_mg_dl": DEFAULT_G_TARGET_MG_DL_V2},
                    "analog_settle_us": self.analog_settle_us,
                }
            )
        if line == "CTRL RESET":
            self.ctrl = dict(DEFAULT_CTRL_PARAMS_V2)
            self.analog_settle_us = DEFAULT_ANALOG_SETTLE_US_BY_TRANSPORT.get(
                self.transport_mode,
                ANALOG_SETTLE_MIN_US,
            )
            return self._emit(
                {
                    "ok": True,
                    "cmd": "CTRL",
                    "action": "reset",
                    "ctrl": {**self.ctrl, "g_target_mg_dl": DEFAULT_G_TARGET_MG_DL_V2},
                    "analog_settle_us": self.analog_settle_us,
                }
            )
        if line.startswith("CTRL "):
            toks = line.split()[1:]
            if len(toks) not in (6, 7):
                return self._emit({"ok": False, "cmd": "CTRL", "err": "bad_args"})
            vals = [float(t) for t in toks[:6]]
            next_settle = self.analog_settle_us
            if len(toks) == 7:
                next_settle = int(toks[6])
                is_analog = self.transport_mode in _ANALOG_TRANSPORTS
                valid_zero = (not is_analog) and next_settle == 0
                valid_range = ANALOG_SETTLE_MIN_US <= next_settle <= ANALOG_SETTLE_MAX_US
                if not (valid_zero or valid_range):
                    return self._emit({"ok": False, "cmd": "CTRL", "err": "bad_args"})
            keys = ("kp", "kd", "k_iob", "iob_tau_min", "hypo_cutoff_mg_dl", "u_basal_mu_min")
            for k, v in zip(keys, vals, strict=True):
                self.ctrl[k] = v
            self.analog_settle_us = next_settle
            return self._emit(
                {
                    "ok": True,
                    "cmd": "CTRL",
                    "ctrl": {**self.ctrl, "g_target_mg_dl": DEFAULT_G_TARGET_MG_DL_V2},
                    "analog_settle_us": self.analog_settle_us,
                }
            )
        if line.startswith("STEP "):
            toks = line.split()[1:]
            if len(toks) < 5:
                return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
            seed, step_i, g_x100, arm, mode = (int(t) for t in toks[:5])
            if arm == 3:
                if len(toks) != 6:
                    return self._emit({"ok": False, "cmd": "STEP", "err": "bad_args"})
                iso_u = int(toks[5]) / 1000.0
            else:
                if len(toks) != 5:
                    return self._emit({"ok": False, "cmd": "STEP", "err": "trailing_args"})
                iso_u = 0.0
            g_mg_dl = g_x100 / 100.0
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
            duty_cmd = round((u_cmd / U_MAX_MU_MIN_V2) * PWM_MAX_DUTY_V2)
            duty_drive = duty_cmd
            step_fault_flag = 0
            guard_fault = "none"
            if mode == 1:
                duty_drive = 0
                step_fault_flag |= 0x02
                self.session_fault_latched = True
            elif mode == 2:
                duty_drive = PWM_MAX_DUTY_V2
                step_fault_flag |= 0x02
                self.session_fault_latched = True
            elif mode == 3:
                step_fault_flag |= 0x04
                guard_fault = "freq_drift"
                self.session_fault_latched = True
            duty_cap = (duty_drive / PWM_MAX_DUTY_V2) * 100.0
            u_drive = (duty_drive / PWM_MAX_DUTY_V2) * U_MAX_MU_MIN_V2
            u_eff = u_drive
            interior = 5 <= duty_cmd <= PWM_MAX_DUTY_V2 - 5
            if duty_cmd in (0, PWM_MAX_DUTY_V2):
                guard_mode = "rail_exact"
            elif interior:
                guard_mode = "interior_pulse"
            else:
                guard_mode = "rail_majority"
            edges = 0 if (duty_drive in (0, PWM_MAX_DUTY_V2)) else (40 if mode == 3 else 20)
            period_us = 0.0 if (duty_drive in (0, PWM_MAX_DUTY_V2)) else (500.0 if mode == 3 else 1000.0)
            self._update_iob(u_eff)
            return self._emit(
                {
                    "ok": True,
                    "cmd": "STEP",
                    "seed": seed,
                    "step": step_i,
                    "arm": arm,
                    "mode": mode,
                    "u_cmd": round(u_cmd, 4),
                    "u_drive": round(u_drive, 4),
                    "u_eff": round(u_eff, 4),
                    "iob_mu": round(iob_before, 4),
                    "duty_cmd": duty_cmd,
                    "duty_cap": round(duty_cap, 4),
                    "edges": edges,
                    "window_us": 10000,
                    "period_us": period_us,
                    "latency_us": 14,
                    "step_fault_flag": step_fault_flag,
                    "session_fault_latched": self.session_fault_latched,
                    "guard_fault": guard_fault,
                    "guard_mode": guard_mode,
                    "transport_mode": self.transport_mode,
                    "analog_status": "disabled" if self.transport_mode == "single_board_pwm" else "NOT_RUN",
                    "adc_raw": 0,
                    "voltage_v": 0.0,
                    "crc_errors": self.crc_errors,
                }
            )
        return self._emit({"ok": False, "err": "unknown_cmd"})
