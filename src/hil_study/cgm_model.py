"""Decoupled continuous glucose monitor (CGM) sensor error model.

Models physiological and sensor-artifact differences between true plasma glucose
(``G_true``) and the value observed by the closed-loop controller (``G_cgm``):
1. First-order plasma-to-interstitial lag (``tau_ig_min`` in [5, 15] min;
   sensitivity grid (5.0, 10.0, 15.0) min).
2. AR(1) temporally correlated measurement noise plus calibration offset and
   linear drift (Breton & Kovatchev, 2008; Facchinetti et al., 2014).
3. Signal dropouts returning ``None`` with an explicit zero-order-hold helper.
4. Pressure-induced sensor attenuation (PISA) compression-low events modeled as
   rapid downward attenuation followed by exponential recovery (Baysal et al., 2014,
   J. Diabetes Sci. Technol. 8(6):1091-1096, PMID 25316716,
   DOI 10.1177/1932296814553267).

Strict evaluation rule: controllers see ``G_cgm`` (or held fallback on dropout),
while clinical glycemic metrics (TIR, TBR<70, TBR<54, TAR>180, %CV) are always
computed strictly on ``G_true``.

References:
- Breton, M., & Kovatchev, B. (2008). Analysis, modeling, and simulation of the
  accuracy of continuous glucose sensors. J. Diabetes Sci. Technol., 2(5), 853-862.
- Facchinetti, A., Del Favero, S., Sparacino, G., Castle, J. R., Ward, W. K., &
  Cobelli, C. (2014). Modeling the glucose sensor error. IEEE Trans. Biomed. Eng.,
  61(3), 620-629.
- Baysal, N., Cameron, F., Buckingham, B. A., Wilson, D. M., Chase, H. P., Maahs,
  D. M., & Bequette, B. W. (2014). A novel method to detect pressure-induced sensor
  attenuations (PISA) in an artificial pancreas. J. Diabetes Sci. Technol., 8(6),
  1091-1096. PMID: 25316716. DOI: 10.1177/1932296814553267.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

LAG_SENSITIVITY_GRID_MIN: tuple[float, ...] = (5.0, 10.0, 15.0)
MIN_CGM_MG_DL = 40.0
MAX_CGM_MG_DL = 400.0


@dataclass(frozen=True, slots=True)
class PisaEvent:
    """Pressure-induced sensor attenuation (compression low) event specification.

    Per Baysal et al. (2014, PMID 25316716), PISA exhibits a sharp transient drop
    in reported CGM glucose caused by tissue compression around the sensor tip,
    followed by recovery once pressure is released.
    """

    start_step: int
    duration_steps: int
    depth_mg_dl: float = 45.0
    onset_tau_steps: float = 0.8
    recovery_tau_steps: float = 1.5

    def attenuation_at(self, step: int) -> float:
        """Return non-negative downward attenuation [mg/dL] at control step ``step``."""
        if step < self.start_step:
            return 0.0
        elapsed = step - self.start_step
        if elapsed < self.duration_steps:
            # Rapid exponential descent toward plateau depth during compression.
            return self.depth_mg_dl * (1.0 - math.exp(-(elapsed + 1.0) / max(0.2, self.onset_tau_steps)))
        # Exponential recovery back toward interstitial glucose after release.
        end_level = self.depth_mg_dl * (
            1.0 - math.exp(-self.duration_steps / max(0.2, self.onset_tau_steps))
        )
        post = elapsed - self.duration_steps + 1.0
        return end_level * math.exp(-post / max(0.2, self.recovery_tau_steps))


@dataclass(frozen=True, slots=True)
class DropoutWindow:
    """Contiguous CGM signal dropout interval ``[start_step, end_step)``."""

    start_step: int
    end_step: int

    def contains(self, step: int) -> bool:
        return self.start_step <= step < self.end_step


@dataclass(frozen=True, slots=True)
class CGMConfig:
    """Configuration for the decoupled CGM sensor model."""

    tau_ig_min: float = 10.0
    step_minutes: float = 5.0
    ar1_phi: float = 0.7
    noise_sigma_mg_dl: float = 6.0
    calibration_offset_mg_dl: float = 0.0
    drift_mg_dl_per_hour: float = 0.0
    dropout_prob: float = 0.0
    dropout_windows: tuple[DropoutWindow, ...] = ()
    pisa_events: tuple[PisaEvent, ...] = ()
    min_cgm_mg_dl: float = MIN_CGM_MG_DL
    max_cgm_mg_dl: float = MAX_CGM_MG_DL
    clamp_output: bool = True

    def __post_init__(self) -> None:
        if not (5.0 <= self.tau_ig_min <= 15.0):
            raise ValueError(f"tau_ig_min must lie in [5.0, 15.0]; got {self.tau_ig_min}")
        if not (0.0 <= abs(self.ar1_phi) < 1.0):
            raise ValueError(f"ar1_phi must satisfy |phi| < 1.0; got {self.ar1_phi}")
        if self.noise_sigma_mg_dl < 0.0:
            raise ValueError("noise_sigma_mg_dl must be >= 0")
        if not (0.0 <= self.dropout_prob <= 1.0):
            raise ValueError("dropout_prob must lie in [0, 1]")


@dataclass(frozen=True, slots=True)
class CGMSample:
    """Single step sensor output preserving strict separation from ``g_true_mg_dl``."""

    step: int
    g_true_mg_dl: float
    g_ig_mg_dl: float
    g_cgm_mg_dl: float | None
    g_held_mg_dl: float | None
    dropped: bool
    pisa_attenuation_mg_dl: float
    noise_mg_dl: float
    drift_mg_dl: float


class CGMSensorModel:
    """Stateful CGM observation layer decoupled from physiological plant dynamics."""

    def __init__(self, config: CGMConfig | None = None, *, seed: int = 0) -> None:
        self.config = CGMConfig() if config is None else config
        self._seed = int(seed)
        self._rng = random.Random(self._seed)
        self._g_ig: float | None = None
        self._ar_state: float = 0.0
        self._last_valid: float | None = None
        self._step: int = 0

    def reset(self, *, initial_g_mg_dl: float | None = None, seed: int | None = None) -> None:
        if seed is not None:
            self._seed = int(seed)
        self._rng = random.Random(self._seed)
        self._g_ig = None if initial_g_mg_dl is None else float(initial_g_mg_dl)
        self._ar_state = 0.0
        self._last_valid = None if initial_g_mg_dl is None else float(initial_g_mg_dl)
        self._step = 0

    def observe(self, g_true_mg_dl: float, *, step: int | None = None) -> CGMSample:
        """Observe ``g_true_mg_dl`` and return a delayed, noisy, artifact-aware sample."""
        cfg = self.config
        k = self._step if step is None else int(step)
        g_true = float(g_true_mg_dl)

        # First-order plasma-to-interstitial lag with exact ZOH exponential discretization.
        if self._g_ig is None:
            self._g_ig = g_true
        else:
            alpha = math.exp(-cfg.step_minutes / cfg.tau_ig_min)
            self._g_ig = alpha * self._g_ig + (1.0 - alpha) * g_true

        # Stationary AR(1) noise innovation: Var(e_k) = sigma^2 when std(w) = sigma * sqrt(1 - phi^2).
        innov_sd = cfg.noise_sigma_mg_dl * math.sqrt(max(0.0, 1.0 - cfg.ar1_phi * cfg.ar1_phi))
        self._ar_state = cfg.ar1_phi * self._ar_state + self._rng.gauss(0.0, innov_sd)

        elapsed_hours = (k * cfg.step_minutes) / 60.0
        drift = cfg.calibration_offset_mg_dl + cfg.drift_mg_dl_per_hour * elapsed_hours
        pisa_drop = sum(ev.attenuation_at(k) for ev in cfg.pisa_events)

        in_window = any(w.contains(k) for w in cfg.dropout_windows)
        random_drop = cfg.dropout_prob > 0.0 and self._rng.random() < cfg.dropout_prob
        dropped = in_window or random_drop

        if dropped:
            g_cgm: float | None = None
            # Fail closed on step-0 dropout with no prior valid reading: never leak raw g_ig/g_true.
            held: float | None = self._last_valid
        else:
            raw = self._g_ig + self._ar_state + drift - pisa_drop
            if cfg.clamp_output:
                raw = max(cfg.min_cgm_mg_dl, min(cfg.max_cgm_mg_dl, raw))
            g_cgm = raw
            self._last_valid = raw
            held = raw

        self._step = k + 1
        return CGMSample(
            step=k,
            g_true_mg_dl=g_true,
            g_ig_mg_dl=self._g_ig,
            g_cgm_mg_dl=g_cgm,
            g_held_mg_dl=held,
            dropped=dropped,
            pisa_attenuation_mg_dl=pisa_drop,
            noise_mg_dl=self._ar_state,
            drift_mg_dl=drift,
        )


def apply_cgm_to_trace(
    g_true_trace: Sequence[float],
    config: CGMConfig,
    *,
    seed: int = 0,
) -> list[CGMSample]:
    """Batch-apply a ``CGMSensorModel`` over a full plasma glucose trajectory."""
    sensor = CGMSensorModel(config=config, seed=seed)
    return [sensor.observe(g, step=k) for k, g in enumerate(g_true_trace)]


def split_cgm_and_true(
    samples: Sequence[CGMSample],
) -> tuple[list[float], list[float | None], list[float | None]]:
    """Return ``(g_true, g_cgm_with_none, g_controller_held)`` preserving evaluation separation."""
    return (
        [s.g_true_mg_dl for s in samples],
        [s.g_cgm_mg_dl for s in samples],
        [s.g_held_mg_dl for s in samples],
    )
