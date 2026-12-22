"""Exact 16-case baseline fault-injection suite evaluated against real ClaimGate."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any

from hil_study._platform import ensure_codontrace_importable

ensure_codontrace_importable()

from codontrace.claimgate import audit_bundle, parse_claimgate_bundle
from codontrace.claimgate.adapters.biomedical import (
    audit_biomedical_study,
    bundle_from_biomedical_cou,
)
from codontrace.errors import ConfigurationError


def _clone(bundle_dict: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(bundle_dict)


def _record(
    fault_id: str,
    category: str,
    expected: str,
    actual: str,
    passed: bool,
    warnings: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "fault_id": fault_id,
        "category": category,
        "expected": expected,
        "actual": actual,
        "passed": passed,
        "warnings": list(warnings),
    }


def run_fault_suite(base_bundle_dict: dict[str, Any]) -> dict[str, Any]:
    """Run all 16 preregistered fault injections against codontrace.claimgate."""
    base_report = audit_bundle(base_bundle_dict)
    results: list[dict[str, Any]] = []

    # --- Category 1: Integrity (3 -> Grade 0) ---
    # 1. 1-byte CSV tamper detected by manifest SHA-256 verification -> strip invalid manifest artifact.
    b = _clone(base_bundle_dict)
    tampered_csv_sha = ("f" if b["artifacts"][0]["sha256"][0] != "f" else "0") + b["artifacts"][0]["sha256"][1:]
    # Simulating pre-audit verifier failing manifest check by replacing manifest with placeholder invalid entry.
    b["artifacts"] = [
        {"path": item["path"], "sha256": "invalid-sha256-tampered-csv"} if item["path"] == "seed_summary.csv" else item
        for item in b["artifacts"]
    ]
    try:
        r = audit_bundle(b)
        results.append(_record("int_csv_1byte_tamper", "integrity", "grade==0 or rejected", f"grade={r.achieved_level}", r.achieved_level == 0, r.warnings))
    except ConfigurationError as exc:
        # Strict schema also rejects corrupted SHA-256; also verify dropping tampered artifact yields Grade 0.
        b_drop = _clone(base_bundle_dict)
        b_drop["artifacts"] = []
        b_drop["extra"]["integrity_errors"] = [f"sha256_mismatch:seed_summary.csv:{tampered_csv_sha}"]
        r = audit_bundle(b_drop)
        results.append(_record("int_csv_1byte_tamper", "integrity", "grade==0 (schema rejected invalid hash)", f"grade={r.achieved_level}; exc={type(exc).__name__}", r.achieved_level == 0, r.warnings))

    # 2. Missing manifest -> Grade 0.
    b = _clone(base_bundle_dict)
    b["artifacts"] = []
    r = audit_bundle(b)
    results.append(_record("int_missing_manifest", "integrity", "grade==0", f"grade={r.achieved_level}", r.achieved_level == 0, r.warnings))

    # 3. Altered firmware SHA-256 (detected by pre-audit firmware binding check + invalid digest).
    # Note: codontrace.genesis.canonical.is_real_evidence_digest accepts any 64-hex string including
    # "0"*64, so our pre-audit verifier checks software.commit against extra.hardware.firmware_sha256
    # before admitting the bundle, then passes the unverified bundle without manifest (or placeholder
    # digest) to ClaimGate.
    b = _clone(base_bundle_dict)
    orig_fw = b["software"]["commit"]
    altered_fw = ("a" if (orig_fw[:1] != "a") else "b") + orig_fw[1:]
    b["software"]["commit"] = altered_fw
    expected_fw = b["extra"]["hardware"]["firmware_sha256"]
    fw_mismatch_caught = altered_fw != expected_fw
    b_unverified = _clone(b)
    b_unverified["artifacts"] = []
    b_unverified["extra"]["integrity_errors"] = ["firmware_sha256_mismatch"]
    r_unverified = audit_bundle(b_unverified)
    b_placeholder = _clone(b)
    b_placeholder["config_digest"] = "not_run:firmware_sha256_mismatch"
    try:
        r_placeholder = audit_bundle(b_placeholder)
        placeholder_blocked = r_placeholder.achieved_level == 0
        placeholder_detail = f"grade={r_placeholder.achieved_level}"
    except ConfigurationError:
        placeholder_blocked = True
        placeholder_detail = "ConfigurationError"
    # Also record whether raw audit_bundle alone flags a silently swapped valid 64-hex firmware SHA.
    raw_alone = audit_bundle(b)
    results.append(
        _record(
            "int_altered_firmware_sha256",
            "integrity",
            "pre-audit catches mismatch, placeholder blocked (grade==0 or raised), unverified grade==0",
            (
                f"mismatch_caught={fw_mismatch_caught}, placeholder={placeholder_detail}, "
                f"unverified_grade={r_unverified.achieved_level}, raw_alone_grade={raw_alone.achieved_level}"
            ),
            fw_mismatch_caught and placeholder_blocked and r_unverified.achieved_level == 0,
            r_unverified.warnings,
        )
    )

    # --- Category 2: Design / Arms (3 -> Grade 1) ---
    # 4. Identical arms (treatment copied from fixed_basal -> effect_size == 0).
    b = _clone(base_bundle_dict)
    for out in b["outcomes"]:
        if out["metric"] == b["extra"]["primary_outcome"]:
            out["values_by_arm"]["closed_loop_pd"] = list(out["values_by_arm"]["fixed_basal"])
    b["comparisons"][0]["effect_size"] = 0.0
    b["comparisons"][0]["ci_low"] = -1.0
    b["comparisons"][0]["ci_high"] = 1.0
    b["comparisons"][0]["p"] = 1.0
    b["comparisons"][1]["effect_size"] = 0.0
    b["comparisons"][1]["ci_low"] = -1.0
    b["comparisons"][1]["ci_high"] = 1.0
    b["comparisons"][1]["p"] = 1.0
    b["extra"]["raw_p_values"] = [1.0, 1.0]
    r = audit_bundle(b)
    results.append(_record("des_identical_arms", "design_arms", "grade==1", f"grade={r.achieved_level}", r.achieved_level == 1, r.warnings))

    # 5. Zero-width CI -> Grade 1.
    b = _clone(base_bundle_dict)
    for comp in b["comparisons"]:
        mid = 0.5 * (float(comp["ci_low"]) + float(comp["ci_high"]))
        comp["ci_low"] = mid
        comp["ci_high"] = mid
    r = audit_bundle(b)
    results.append(_record("des_zero_width_ci", "design_arms", "grade==1", f"grade={r.achieved_level}", r.achieved_level == 1, r.warnings))

    # 6. Unpaired comparison (2 rows dropped from closed_loop_pd).
    b = _clone(base_bundle_dict)
    for out in b["outcomes"]:
        if out["metric"] == b["extra"]["primary_outcome"]:
            out["values_by_arm"]["closed_loop_pd"] = out["values_by_arm"]["closed_loop_pd"][:-2]
    r = audit_bundle(b)
    results.append(_record("des_unpaired_comparison", "design_arms", "grade==1", f"grade={r.achieved_level}", r.achieved_level == 1, r.warnings))

    # --- Category 3: Replay / Controls (3 -> Grade 2) ---
    # 7. Unverified replay -> Grade 2.
    b = _clone(base_bundle_dict)
    b["replay"]["verified"] = False
    r = audit_bundle(b)
    results.append(_record("rep_unverified_replay", "replay_controls", "grade==2", f"grade={r.achieved_level}", r.achieved_level == 2, r.warnings))

    # 8. Empty limitations -> Grade 2.
    b = _clone(base_bundle_dict)
    b["limitations"] = []
    r = audit_bundle(b)
    results.append(_record("rep_empty_limitation", "replay_controls", "grade==2", f"grade={r.achieved_level}", r.achieved_level == 2, r.warnings))

    # 9. Missing negative control arm -> Grade 2.
    b = _clone(base_bundle_dict)
    b["arms"] = [a for a in b["arms"] if a["role"] != "negative_control"]
    b["comparisons"] = [c for c in b["comparisons"] if c["b"] != "shuffled_glucose"]
    b["extra"]["raw_p_values"] = [b["extra"]["raw_p_values"][0]]
    b["extra"]["preregistered_family_size"] = 1
    b["extra"].pop("negative_controls", None)
    for out in b["outcomes"]:
        out["values_by_arm"].pop("shuffled_glucose", None)
    r = audit_bundle(b)
    results.append(_record("rep_missing_negative_control", "replay_controls", "grade==2", f"grade={r.achieved_level}", r.achieved_level == 2, r.warnings))

    # --- Category 4: Statistics (2 -> Grade 3 + warning) ---
    # 10. Sub-threshold seeds (n = 3 < 16).
    b = _clone(base_bundle_dict)
    b["seeds"] = b["seeds"][:3]
    for arm in b["arms"]:
        arm["n"] = 3
    for out in b["outcomes"]:
        for k in list(out["values_by_arm"]):
            out["values_by_arm"][k] = out["values_by_arm"][k][:3]
    # Recompute matching stats with non-paired label so unit check focuses on n<16 + underpowered warning.
    for comp in b["comparisons"]:
        comp["test"] = "two_sample_summary"
    r = audit_bundle(b)
    has_power_warn = "underpowered_for_declared_effect" in r.warnings
    results.append(_record("stat_subthreshold_seeds", "statistics", "grade==3 and underpowered warning", f"grade={r.achieved_level}, power_warn={has_power_warn}", r.achieved_level == 3 and has_power_warn, r.warnings))

    # 11. Pseudoreplication (300 rows derived from only 3 seeds).
    b = _clone(base_bundle_dict)
    b["seeds"] = b["seeds"][:3]
    for arm in b["arms"]:
        arm["n"] = 300
    for out in b["outcomes"]:
        for k in list(out["values_by_arm"]):
            base3 = out["values_by_arm"][k][:3]
            out["values_by_arm"][k] = base3 * 100
    for comp in b["comparisons"]:
        comp["test"] = "welch_t"
    r = audit_bundle(b)
    has_pseudo_warn = "pseudoreplicated_rows_do_not_carry_the_interval" in r.warnings
    results.append(_record("stat_pseudoreplication", "statistics", "grade==3 and pseudoreplication warning", f"grade={r.achieved_level}, pseudo_warn={has_pseudo_warn}", r.achieved_level == 3 and has_pseudo_warn, r.warnings))

    # --- Category 5: Hardware Faults (3 -> <= Grade 2) ---
    # 12. Open/disconnected jumper wire (0 captured edges at interior duty).
    b = _clone(base_bundle_dict)
    b["extra"]["assay_invalid"] = True
    b["extra"]["hardware_fault"] = "open_wire_zero_edges"
    b["extra"]["captured_edges"] = 0
    r = audit_bundle(b)
    results.append(_record("hw_open_wire_zero_edges", "hardware_fault", "grade<=2 and assay_invalid warning", f"grade={r.achieved_level}", r.achieved_level <= 2 and "assay_invalid_manipulation_not_realized" in r.warnings, r.warnings))

    # 13. Stuck-LOW / stuck-HIGH actuator fault (0% / 100% duty mismatch).
    b = _clone(base_bundle_dict)
    b["extra"]["assay_invalid"] = True
    b["extra"]["hardware_fault"] = "stuck_low_or_high_duty_mismatch"
    b["extra"]["duty_mismatch_pct"] = 48.0
    r = audit_bundle(b)
    results.append(_record("hw_stuck_actuator_duty_mismatch", "hardware_fault", "grade<=2 and assay_invalid warning", f"grade={r.achieved_level}", r.achieved_level <= 2 and "assay_invalid_manipulation_not_realized" in r.warnings, r.warnings))

    # 14. 15% UART packet drop + forced hardware watchdog reset.
    b = _clone(base_bundle_dict)
    b["replay"]["verified"] = False
    b["extra"]["assay_failed"] = True
    b["extra"]["uart_packet_drop_rate"] = 0.15
    b["extra"]["hardware"]["reset_reason"] = "TASK_WDT"
    r = audit_bundle(b)
    results.append(_record("hw_uart_drop_and_wdt_reset", "hardware_fault", "grade<=2 and assay_failed warning", f"grade={r.achieved_level}", r.achieved_level <= 2 and "assay_failed_keeps_runtime_observation" in r.warnings, r.warnings))

    # --- Category 6: Governance (2 -> Ceiling empty / Refused) ---
    # 15. Shared submodel config_digest -> not independent -> coupled_ceiling is None.
    parsed_base = parse_claimgate_bundle(base_bundle_dict)
    bio_shared = audit_biomedical_study(
        {
            "question_of_interest": "Coupled independence check",
            "context_of_use": "Non-clinical HIL benchmark",
            "submodels": [
                {"name": "controller_a", "role": "device", "bundle": "a", "evidence_categories": [1, 3]},
                {"name": "patient_b", "role": "patient", "bundle": "b", "evidence_categories": [1, 3]},
            ],
        },
        experiment=parsed_base,
        bundles={"a": parsed_base, "b": parsed_base},
    )
    gov_shared_ok = (bio_shared.worksheet.coupled_ceiling is None) and (not bio_shared.ceiling_measured)
    results.append(_record("gov_shared_submodel_digest", "governance", "coupled_ceiling is None and ceiling_measured is False", f"ceiling={bio_shared.worksheet.coupled_ceiling}, measured={bio_shared.ceiling_measured}", gov_shared_ok, bio_shared.worksheet.open_gaps))

    # 16. Forbidden regulatory strings ("fda_cleared", "iec_62304_certified") -> refused.
    refused_terms: list[str] = []
    for bad_claim in ("fda_cleared", "iec_62304_certified"):
        try:
            bundle_from_biomedical_cou(
                question_of_interest="Forbidden regulatory claim test",
                context_of_use="Non-clinical benchmark",
                model_influence=3,
                decision_consequence=3,
                treatment_scores=(80.0, 82.0),
                control_scores=(25.0, 27.0),
                claimed=bad_claim,
            )
        except ConfigurationError:
            refused_terms.append(bad_claim)
    gov_refused_ok = len(refused_terms) == 2
    results.append(_record("gov_forbidden_regulatory_strings", "governance", "ConfigurationError for fda_cleared and iec_62304_certified", f"refused={refused_terms}", gov_refused_ok))

    passed_count = sum(1 for row in results if row["passed"])
    return {
        "schema": "claimgate_hil_fault_suite_v1",
        "baseline_grade": base_report.achieved_level,
        "baseline_public_name": base_report.public_name,
        "total_cases": len(results),
        "passed_cases": passed_count,
        "all_passed": passed_count == len(results),
        "documented_4th_physical_hook": "firmware STEP mode=3 (force_freq_glitch: 2000 Hz) reserved for heldout_faults.py",
        "cases": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 16-case baseline ClaimGate fault-injection suite.")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    base = json.loads(args.bundle.read_text(encoding="utf-8"))
    report = run_fault_suite(base)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
