"""Pluggable single- and dual-board HIL transport abstraction for Phase 2 preparation.

Supports three transport modes without fabricating bench telemetry:
1. ``single_board_pwm``: legacy single-board bare-wire PWM reference (GPIO21 -> GPIO1).
2. ``pwm_rc_ads1115``: dual-board analog loopback (ESP32-S3 PWM -> RC low-pass filter
   -> ADS1115 ADC) PLUS a parallel digital edge-capture channel so Board 2 remains
   sensitive to 2 kHz ``mode=3`` frequency glitches that an RC filter attenuates.
3. ``mcp4725_dac_ads1115``: dual-board true-analog loopback (ESP32-S3 I2C 12-bit
   MCP4725 DAC -> ADS1115 ADC) with optional parallel frequency-fault trigger pin.

Also defines hardware ``iso_dose`` arm support (replaying a recorded per-step dose
schedule over physical actuator hardware instead of SIL-only math) and structured
multi-replicate dual-board provenance metadata.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

TransportMode = Literal["single_board_pwm", "pwm_rc_ads1115", "mcp4725_dac_ads1115"]
VALID_TRANSPORT_MODES: tuple[TransportMode, ...] = (
    "single_board_pwm",
    "pwm_rc_ads1115",
    "mcp4725_dac_ads1115",
)


@dataclass(frozen=True, slots=True)
class AnalogCalibration:
    """Linear calibration constants mapping raw ADC/DAC codes to voltage/rate."""

    adc_slope_v_per_count: float = 1.25e-4  # ADS1115 +/-4.096 V PGA nominal (0.125 mV/LSB)
    adc_intercept_v: float = 0.0
    vref_v: float = 3.3
    rc_tau_ms: float | None = None
    dac_bits: int | None = None

    def voltage_from_code(self, code: int) -> float:
        return self.adc_slope_v_per_count * float(code) + self.adc_intercept_v

    def u_from_voltage(self, volts: float, u_max_mu_min: float = 120.0) -> float:
        if self.vref_v <= 0.0:
            raise ValueError("vref_v must be positive")
        frac = max(0.0, min(1.0, volts / self.vref_v))
        return frac * u_max_mu_min


@dataclass(frozen=True, slots=True)
class BoardIdentity:
    """Immutable provenance identity for one ESP32-S3 board in a HIL rig."""

    role: str  # "controller_board1" | "monitor_plant_board2"
    mac: str
    firmware_sha256: str
    port: str = ""
    chip_rev: str = "esp32s3"


@dataclass(frozen=True, slots=True)
class DualBoardProvenance:
    """Multi-replicate provenance metadata for Phase 2 two-board analog HIL runs."""

    transport_mode: TransportMode
    replicate_id: str
    board1: BoardIdentity
    board2: BoardIdentity | None = None
    calibration: AnalogCalibration = field(default_factory=AnalogCalibration)
    edge_capture_enabled: bool = True
    hardware_iso_dose_supported: bool = True
    bench_executed: bool = False
    status_tag: str = "PREPARED_NOT_RUN"

    def __post_init__(self) -> None:
        if self.transport_mode not in VALID_TRANSPORT_MODES:
            raise ValueError(f"Unknown transport_mode {self.transport_mode!r}")
        if self.transport_mode == "pwm_rc_ads1115" and not self.edge_capture_enabled:
            raise ValueError(
                "pwm_rc_ads1115 requires edge_capture_enabled=True so Board 2 stays "
                "sensitive to 2 kHz mode=3 frequency glitches attenuated by the RC filter."
            )
        if self.transport_mode in ("pwm_rc_ads1115", "mcp4725_dac_ads1115") and self.board2 is None:
            raise ValueError(f"{self.transport_mode} requires board2 identity metadata.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "transport_mode": self.transport_mode,
            "replicate_id": self.replicate_id,
            "board1": {
                "role": self.board1.role,
                "mac": self.board1.mac,
                "firmware_sha256": self.board1.firmware_sha256,
                "port": self.board1.port,
                "chip_rev": self.board1.chip_rev,
            },
            "board2": (
                None
                if self.board2 is None
                else {
                    "role": self.board2.role,
                    "mac": self.board2.mac,
                    "firmware_sha256": self.board2.firmware_sha256,
                    "port": self.board2.port,
                    "chip_rev": self.board2.chip_rev,
                }
            ),
            "calibration": {
                "adc_slope_v_per_count": self.calibration.adc_slope_v_per_count,
                "adc_intercept_v": self.calibration.adc_intercept_v,
                "vref_v": self.calibration.vref_v,
                "rc_tau_ms": self.calibration.rc_tau_ms,
                "dac_bits": self.calibration.dac_bits,
            },
            "edge_capture_enabled": self.edge_capture_enabled,
            "hardware_iso_dose_supported": self.hardware_iso_dose_supported,
            "bench_executed": self.bench_executed,
            "status_tag": self.status_tag,
        }


@dataclass(frozen=True, slots=True)
class StepResponse:
    """Normalized transport response across single- and dual-board HIL rigs."""

    seed: int
    step: int
    arm: int
    mode: int
    u_cmd: float
    u_eff: float
    duty_cmd: int
    duty_cap: float
    voltage_v: float | None
    adc_raw: int | None
    edges: int | None
    period_us: float | None
    step_fault_flag: int
    session_fault_latched: bool
    guard_fault: str
    guard_mode: str
    transport_mode: TransportMode
    iso_dose_override: bool = False
    status_tag: str = "SIM_PREPARATION"


class HardwareTransport(ABC):
    """Abstract interface implemented by single-board and dual-board HIL rigs."""

    @property
    @abstractmethod
    def mode(self) -> TransportMode:
        """Return active transport mode identifier."""

    @property
    @abstractmethod
    def provenance(self) -> DualBoardProvenance:
        """Return board and calibration provenance metadata."""

    @abstractmethod
    def hello(self) -> dict[str, Any]:
        """Query firmware and board metadata."""

    @abstractmethod
    def reset(self) -> dict[str, Any]:
        """Reset controller state and session fault latch."""

    @abstractmethod
    def step(
        self,
        seed: int,
        step: int,
        g_x100: int,
        arm: int,
        mode: int = 0,
        *,
        iso_dose_u_mu_min: float | None = None,
    ) -> StepResponse:
        """Execute one HIL control/actuation/measurement step.

        When ``iso_dose_u_mu_min`` is supplied, the actuator drives the specified
        dose schedule physically through the hardware path (hardware ``iso_dose``
        arm replacing SIL-only dose matching).
        """


class HardwareNotAttachedError(RuntimeError):
    """Raised honestly when Phase 2 dual-board hardware commands run without attached boards."""


class BasePreparedTransport(HardwareTransport):
    """Fail-closed placeholder transport carrying validated Phase 2 configuration.

    Prevents silent fabrication of real hardware bench readings before Board 1 /
    Board 2 wiring is attached.
    """

    def __init__(self, provenance: DualBoardProvenance) -> None:
        self._provenance = provenance

    @property
    def mode(self) -> TransportMode:
        return self._provenance.transport_mode

    @property
    def provenance(self) -> DualBoardProvenance:
        return self._provenance

    def hello(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "NOT_RUN",
            "reason": "physical_hardware_not_attached",
            "transport_mode": self.mode,
            "provenance": self._provenance.to_dict(),
        }

    def reset(self) -> dict[str, Any]:
        raise HardwareNotAttachedError(f"{self.mode} reset requires attached hardware (status=NOT_RUN).")

    def step(
        self,
        seed: int,
        step: int,
        g_x100: int,
        arm: int,
        mode: int = 0,
        *,
        iso_dose_u_mu_min: float | None = None,
    ) -> StepResponse:
        raise HardwareNotAttachedError(f"{self.mode} step requires attached hardware (status=NOT_RUN).")


class SingleBoardPWMTransport(BasePreparedTransport):
    """Legacy bare-wire single-board PWM reference transport (GPIO21 -> GPIO1)."""


class PwmRcAds1115Transport(BasePreparedTransport):
    """Dual-board PWM -> RC LPF -> ADS1115 transport with mandatory parallel digital edge capture."""

    period_min_us: float = 1_000_000.0 / 1150.0
    period_max_us: float = 1_000_000.0 / 850.0

    def __init__(self, provenance: DualBoardProvenance) -> None:
        if provenance.transport_mode != "pwm_rc_ads1115":
            raise ValueError("Expected transport_mode='pwm_rc_ads1115'")
        if not provenance.edge_capture_enabled:
            raise ValueError("Parallel digital edge capture must be enabled for pwm_rc_ads1115")
        if provenance.calibration.rc_tau_ms is None or provenance.calibration.rc_tau_ms <= 0.0:
            raise ValueError("rc_tau_ms > 0 is required for pwm_rc_ads1115 calibration")
        super().__init__(provenance)

    @staticmethod
    def expected_rc_settle_ms(rc_tau_ms: float, n_tau: float = 5.0) -> float:
        """Return settle duration for RC filter to reach ``1 - exp(-n_tau)`` of step target."""
        return float(rc_tau_ms) * float(n_tau)

    def detect_edge_channel_freq_fault(
        self,
        period_us: float,
        *,
        is_rail: bool = False,
        min_period_us: float | None = None,
        max_period_us: float | None = None,
    ) -> bool:
        """Check parallel digital edge capture channel for frequency glitches or missing edges.

        Non-finite or negative periods always fault. A zero period (no edges) is
        accepted on constant DC rails (``is_rail=True``) and flagged as a fault on
        interior PWM steps (``is_rail=False``).
        """
        if not math.isfinite(period_us) or period_us < 0.0:
            return True
        if period_us == 0.0:
            return not is_rail
        lo = self.period_min_us if min_period_us is None else min_period_us
        hi = self.period_max_us if max_period_us is None else max_period_us
        if lo > hi:
            raise ValueError(f"min_period_us ({lo}) must be <= max_period_us ({hi})")
        return period_us < lo or period_us > hi


class Mcp4725DacAds1115Transport(BasePreparedTransport):
    """Dual-board I2C 12-bit MCP4725 DAC -> ADS1115 ADC true-analog transport."""

    def __init__(self, provenance: DualBoardProvenance) -> None:
        if provenance.transport_mode != "mcp4725_dac_ads1115":
            raise ValueError("Expected transport_mode='mcp4725_dac_ads1115'")
        if provenance.calibration.dac_bits != 12:
            raise ValueError("MCP4725 DAC requires calibration.dac_bits == 12")
        super().__init__(provenance)

    @staticmethod
    def dac_code_from_u(u_mu_min: float, u_max_mu_min: float = 120.0) -> int:
        """Quantize insulin rate [mU/min] to 12-bit MCP4725 code (0..4095)."""
        frac = max(0.0, min(1.0, u_mu_min / u_max_mu_min))
        return math.floor(frac * 4095.0 + 0.5)


def build_iso_dose_schedule(u_delivered_trace: Sequence[float]) -> tuple[float, ...]:
    """Validate and freeze a per-step dose schedule for the hardware ``iso_dose`` arm."""
    out: list[float] = []
    for idx, val in enumerate(u_delivered_trace):
        fval = float(val)
        if not math.isfinite(fval) or fval < 0.0:
            raise ValueError(f"iso_dose trace[{idx}] must be finite and >= 0; got {val!r}")
        out.append(fval)
    return tuple(out)


def create_transport(provenance: DualBoardProvenance) -> HardwareTransport:
    """Factory returning the appropriate transport implementation for ``provenance``."""
    mode = provenance.transport_mode
    if mode == "single_board_pwm":
        return SingleBoardPWMTransport(provenance)
    if mode == "pwm_rc_ads1115":
        return PwmRcAds1115Transport(provenance)
    if mode == "mcp4725_dac_ads1115":
        return Mcp4725DacAds1115Transport(provenance)
    raise ValueError(f"Unsupported transport_mode: {mode!r}")
