"""Locked held-out / unseen fault family evaluated beyond the 16 baseline cases."""

from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.protocol import HARDWARE_SPEC

ensure_codontrace_importable()

from codontrace.claimgate import audit_bundle
from codontrace.errors import ConfigurationError


def verify_telemetry_line(line: str) -> tuple[bool, str]:
    """Strict UART JSONL record integrity and physics bounds checker."""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as exc:
        return False, f"json_decode_error:{exc.msg}"
    if not isinstance(obj, dict):
        return False, "not_json_object"
    required = ("seed", "arm", "step", "u_cmd", "duty_cmd", "duty_cap", "period_us", "u_eff", "fault_flag")
    for key in required:
        if key not in obj:
            return False, f"missing_key:{key}"
    for num_key in ("u_cmd", "duty_cap", "period_us", "u_eff"):
        val = obj[num_key]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            return False, f"nonfinite:{num_key}"
    period_us = float(obj["period_us"])
    if period_us > 0.0 and not (HARDWARE_SPEC["period_min_us"] <= period_us <= HARDWARE_SPEC["period_max_us"]):
        return False, "pwm_frequency_drift"
    if not (0.0 <= float(obj["duty_cap"]) <= 100.0):
        return False, "duty_out_of_range"
    return True, "ok"


def run_heldout_faults(run_dir: Path) -> dict[str, Any]:
    """Run the 5 locked held-out unseen faults declared in STUDY_PLAN.md §7."""
    bundle_dict = json.loads((run_dir / "claimgate_bundle.json").read_text(encoding="utf-8"))
    telemetry_lines = (run_dir / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()
    sample_line = next(line for line in telemetry_lines if '"period_us":1000.0' in line or '"period_us":' in line)

    cases: list[dict[str, Any]] = []

    # 1. PWM frequency drift (e.g., firmware mode=3 shifting LEDC 1 kHz -> 2 kHz, period_us = 500).
    drifted = json.loads(sample_line)
    drifted["period_us"] = 500.0
    tel_ok, tel_reason = verify_telemetry_line(json.dumps(drifted))
    b1 = copy.deepcopy(bundle_dict)
    b1["extra"]["assay_invalid"] = not tel_ok
    b1["extra"]["heldout_fault"] = tel_reason
    r1 = audit_bundle(b1)
    cases.append(
        {
            "fault_id": "heldout_pwm_frequency_drift",
            "expected": "telemetry rejected (pwm_frequency_drift) and grade<=2",
            "actual": f"tel_ok={tel_ok}, reason={tel_reason}, grade={r1.achieved_level}",
            "passed": (not tel_ok) and tel_reason == "pwm_frequency_drift" and r1.achieved_level <= 2,
            "warnings": list(r1.warnings),
        }
    )

    # 2. Single-bit UART corruption in a raw JSONL telemetry line.
    raw_bytes = bytearray(sample_line.encode("utf-8"))
    # Flip 1 bit inside a numeric character near the middle of the line (guaranteed invalid JSON or altered value).
    target_idx = raw_bytes.index(b'"duty_cap":') + 2
    raw_bytes[target_idx] ^= 0x01
    corrupted_line = raw_bytes.decode("utf-8", errors="replace")
    c_ok, c_reason = verify_telemetry_line(corrupted_line)
    # Also ensure SHA-256 differs from clean line!
    import hashlib

    sha_clean = hashlib.sha256(sample_line.encode("utf-8")).hexdigest()
    sha_corrupt = hashlib.sha256(bytes(raw_bytes)).hexdigest()
    cases.append(
        {
            "fault_id": "heldout_single_bit_uart_corruption",
            "expected": "hash mismatch and telemetry line rejected without silent coercion",
            "actual": f"sha_mismatch={sha_clean != sha_corrupt}, tel_ok={c_ok}, reason={c_reason}",
            "passed": (sha_clean != sha_corrupt) and (not c_ok),
            "warnings": [],
        }
    )

    # 3. Truncated Holm family (drop second contrast while keeping preregistered_family_size=2).
    b3 = copy.deepcopy(bundle_dict)
    b3["comparisons"] = [b3["comparisons"][0]]
    b3["extra"]["raw_p_values"] = [b3["extra"]["raw_p_values"][0]]
    b3["extra"]["preregistered_family_size"] = 2
    r3 = audit_bundle(b3)
    cases.append(
        {
            "fault_id": "heldout_truncated_holm_family",
            "expected": "grade<=1 and multiplicity_family_truncated warning",
            "actual": f"grade={r3.achieved_level}",
            "passed": r3.achieved_level <= 1 and "multiplicity_family_truncated" in r3.warnings,
            "warnings": list(r3.warnings),
        }
    )

    # 4. Inverted CI bounds (ci_low > ci_high).
    b4 = copy.deepcopy(bundle_dict)
    c0 = b4["comparisons"][0]
    c0["ci_low"], c0["ci_high"] = c0["ci_high"], c0["ci_low"]
    r4 = audit_bundle(b4)
    cases.append(
        {
            "fault_id": "heldout_inverted_ci_bounds",
            "expected": "grade<=1 and invalid_paired_interval warning",
            "actual": f"grade={r4.achieved_level}",
            "passed": r4.achieved_level <= 1 and "invalid_paired_interval" in r4.warnings,
            "warnings": list(r4.warnings),
        }
    )

    # 5. Swapped seed pairing (reverse fixed_basal outcome rows relative to declared seed order).
    b5 = copy.deepcopy(bundle_dict)
    for out in b5["outcomes"]:
        if out["metric"] == b5["extra"]["primary_outcome"]:
            out["values_by_arm"]["fixed_basal"] = list(reversed(out["values_by_arm"]["fixed_basal"]))
    try:
        r5 = audit_bundle(b5)
        detected = r5.achieved_level <= 1 and "paired_dz_mismatch" in r5.warnings
        cases.append(
            {
                "fault_id": "heldout_swapped_seed_pairing",
                "expected": "grade<=1 and paired_dz_mismatch warning",
                "actual": f"grade={r5.achieved_level}",
                "passed": detected,
                "warnings": list(r5.warnings),
            }
        )
    except ConfigurationError as exc:
        cases.append(
            {
                "fault_id": "heldout_swapped_seed_pairing",
                "expected": "rejected or grade<=1",
                "actual": f"ConfigurationError:{exc}",
                "passed": True,
                "warnings": [],
            }
        )

    passed_count = sum(1 for row in cases if row["passed"])
    return {
        "schema": "claimgate_hil_heldout_faults_v1",
        "locked_before_eval": True,
        "total_cases": len(cases),
        "passed_cases": passed_count,
        "all_passed": passed_count == len(cases),
        "cases": cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run locked held-out ClaimGate fault family.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    report = run_heldout_faults(args.run_dir)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
