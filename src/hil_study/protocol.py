"""Locked protocol constants and cryptographic digests matching STUDY_PLAN.md."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

STUDY_ID = "claimgate-esp32-s3-hil-v1"
SWARM_LIB_VERSION = "0.13.0"
SWARM_LIB_COMMIT = "b1cd7dd"
GENESIS_BRANCH = "main"
GENESIS_HEAD_COMMIT = "db149df0"
REPO_ROOT = Path(__file__).resolve().parents[2]
STUDY_PLAN_PATH = REPO_ROOT / "STUDY_PLAN.md"
HIL_FIRMWARE_PATH = REPO_ROOT / "firmware" / "esp32s3_hil" / "esp32s3_hil.ino"
SWARM_BENCH_PATH = REPO_ROOT / "firmware" / "swarm_s3_bench" / "swarm_s3_bench.ino"

# Hardware contract (honest ESP32-S3 CAM N16R8 bare-wire specification).
HARDWARE_SPEC: dict[str, Any] = {
    "board": "ESP32-S3 CAM (N16R8)",
    "mcu_arch": "esp32s3",
    "package_rev": "QFN56 rev v0.2",
    "flash_bytes": 16 * 1024 * 1024,
    "psram_bytes": 8 * 1024 * 1024,
    "psram_mode": "OPI",
    "expected_mac": "fc:01:2c:d2:2d:98",
    "usb_bridge": "CH343",
    "default_port": "COM14",
    "baud": 115200,
    "internal_dac": False,
    "rc_filter": False,
    "loopback_wiring": "bare jumper wire GPIO21 -> GPIO1",
    "pins": {"pwm_out": 21, "capture_in": 1},
    "untouched_psram_pins": [35, 36, 37],
    "wifi_used": False,
    "analog_read_pwm": False,
    "pwm_hz": 1000,
    "pwm_bits": 10,
    "pwm_max_duty": 1023,
    "period_min_us": 950.0,
    "period_max_us": 1050.0,
    "duty_error_tolerance_pct": 5.0,
}

# Locked simulation horizon and cohort.
DEFAULT_SEEDS: tuple[int, ...] = tuple(range(1001, 1031))  # 30 paired virtual patients
N_STEPS = 288  # 24 h / 5-min control steps
STEP_MINUTES = 5.0
RK4_SUBSTEPS = 10
RK4_DT_MINUTES = STEP_MINUTES / RK4_SUBSTEPS  # 0.5 min

# Locked PD dosing law (matches firmware/esp32s3_hil/esp32s3_hil.ino).
G_TARGET_MG_DL = 110.0
U_BASAL_MU_MIN = 15.0
KP_GAIN = 0.45
KD_GAIN = 1.80
HYPO_CUTOFF_MG_DL = 80.0
U_MAX_MU_MIN = 120.0
PWM_MAX_DUTY = 1023

# Experimental arms and ClaimGate roles.
ARMS: tuple[dict[str, Any], ...] = (
    {"name": "fixed_basal", "role": "mechanism_ablation", "fw_arm": 0},
    {"name": "closed_loop_pd", "role": "treatment", "fw_arm": 1},
    {"name": "shuffled_glucose", "role": "negative_control", "fw_arm": 2},
)
PRIMARY_OUTCOME = "tir_70_180_pct"
INFERENTIAL_SEED = 20260911
BCA_RESAMPLES = 10_000
PREREGISTERED_FAMILY_SIZE = 2
ALPHA = 0.05

# A-priori power specification (declared before experiment execution).
POWER_SPEC: dict[str, Any] = {
    "test": "paired",
    "alternative": "two-sided",
    "effect_size": 0.55,
    "alpha": 0.05,
    "target_power": 0.80,
    "planned_n": len(DEFAULT_SEEDS),
}

# Fault bitmask matching firmware.
FAULT_NO_EDGES = 0x01
FAULT_DUTY_MISMATCH = 0x02
FAULT_FREQ_DRIFT = 0x04
FAULT_INJECTED_MODE = 0x08

# Negative control safety/efficacy ceiling check.
NEG_CTRL_MIN_TIR = 70.0
NEG_CTRL_MAX_TBR = 4.0

# Shuffle salt for deterministic temporal permutation of closed_loop_pd glucose.
SHUFFLE_SEED_MULT = 9973
SHUFFLE_SEED_ADD = 17


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def preregistration_digest(study_plan_path: Path = STUDY_PLAN_PATH) -> str:
    """SHA-256 digest of STUDY_PLAN.md (LF-normalized for cross-OS stability)."""
    normalized = study_plan_path.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")
    return sha256_bytes(normalized)


def protocol_config_payload(*, mode: str, seeds: tuple[int, ...] = DEFAULT_SEEDS) -> dict[str, Any]:
    return {
        "study_id": STUDY_ID,
        "mode": mode,
        "seeds": list(seeds),
        "n_steps": N_STEPS,
        "step_minutes": STEP_MINUTES,
        "rk4_substeps": RK4_SUBSTEPS,
        "rk4_dt_minutes": RK4_DT_MINUTES,
        "controller": {
            "g_target_mg_dl": G_TARGET_MG_DL,
            "u_basal_mu_min": U_BASAL_MU_MIN,
            "kp": KP_GAIN,
            "kd": KD_GAIN,
            "hypo_cutoff_mg_dl": HYPO_CUTOFF_MG_DL,
            "u_max_mu_min": U_MAX_MU_MIN,
            "pwm_max_duty": PWM_MAX_DUTY,
        },
        "arms": [dict(a) for a in ARMS],
        "primary_outcome": PRIMARY_OUTCOME,
        "inferential_seed": INFERENTIAL_SEED,
        "preregistered_family_size": PREREGISTERED_FAMILY_SIZE,
        "power_spec": dict(POWER_SPEC),
    }


def config_digest(*, mode: str, seeds: tuple[int, ...] = DEFAULT_SEEDS) -> str:
    canonical = json.dumps(
        protocol_config_payload(mode=mode, seeds=seeds),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return sha256_bytes(canonical)
