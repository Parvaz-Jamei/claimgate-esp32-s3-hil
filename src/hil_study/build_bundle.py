"""Build claimgate_bundle_v2, biomedical PIRT/risk worksheet, RO-Crate 1.1, SHA256SUMS, and .zenodo.json draft."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.protocol import (
    ALPHA,
    BCA_RESAMPLES,
    INFERENTIAL_SEED,
    NEG_CTRL_MAX_TBR,
    NEG_CTRL_MIN_TIR,
    POWER_SPEC,
    PREREGISTERED_FAMILY_SIZE,
    PRIMARY_OUTCOME,
    STUDY_ID,
    sha256_file,
)

PLATFORM_VERSION, _ = ensure_codontrace_importable()

from codontrace.claimgate import (
    ClaimgateArm,
    ClaimgateArtifact,
    ClaimgateBundle,
    ClaimgateComparison,
    ClaimgateOutcome,
    ClaimgateReplay,
    ClaimgateSoftware,
    audit_bundle,
    parse_claimgate_bundle,
)
from codontrace.claimgate.adapters.biomedical import (
    attach_credibility_worksheet,
    audit_biomedical_study,
)
from codontrace.genesis.statistical_protocol import (
    bootstrap_ci_paired,
    holm_correction,
    sign_flip_permutation_detail,
)
from codontrace.provenance.rocrate import write_rocrate_metadata


def verify_run_integrity(run_dir: Path, manifest: dict[str, Any]) -> tuple[bool, list[str]]:
    """Verify SHA-256 digests of every file recorded in run_manifest.json."""
    errors: list[str] = []
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        return False, ["missing_manifest_files"]
    for rel_name, expected_sha in sorted(files.items()):
        path = run_dir / rel_name
        if not path.is_file():
            errors.append(f"missing_file:{rel_name}")
            continue
        actual_sha = sha256_file(path)
        if actual_sha != expected_sha:
            errors.append(f"sha256_mismatch:{rel_name}")
    return (len(errors) == 0), errors


def _load_arm_series(csv_path: Path, seeds: list[int], metric: str) -> dict[str, list[float]]:
    by_arm_seed: dict[str, dict[int, float]] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            arm = row["arm"]
            seed = int(row["seed"])
            by_arm_seed.setdefault(arm, {})[seed] = float(row[metric])
    out: dict[str, list[float]] = {}
    for arm, mapping in sorted(by_arm_seed.items()):
        out[arm] = [mapping[s] for s in seeds if s in mapping]
    return out


def _paired_contrast(
    left: list[float], right: list[float], a_name: str, b_name: str
) -> tuple[float, float, float, float, float]:
    deltas = [x - y for x, y in zip(left, right, strict=True)]
    d_mean = mean(deltas)
    d_sd = stdev(deltas) if len(deltas) > 1 else 0.0
    dz = (d_mean / d_sd) if d_sd > 0.0 else 0.0
    detail = sign_flip_permutation_detail(deltas, seed=INFERENTIAL_SEED)
    ci_low, ci_high = bootstrap_ci_paired(
        deltas,
        method="bca",
        resamples=BCA_RESAMPLES,
        seed=INFERENTIAL_SEED,
        confidence=0.95,
    )
    return dz, ci_low, ci_high, detail.p, d_mean


def build_and_audit(run_dir: Path) -> dict[str, Any]:
    """Build claimgate_bundle_v2 + PIRT worksheet + RO-Crate + .zenodo.json draft."""
    manifest_path = run_dir / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    integrity_ok, integrity_errors = verify_run_integrity(run_dir, manifest)

    seeds = [int(s) for s in manifest["seeds"]]
    csv_path = run_dir / "seed_summary.csv"
    tir_by_arm = _load_arm_series(csv_path, seeds, PRIMARY_OUTCOME)
    tbr_by_arm = _load_arm_series(csv_path, seeds, "tbr_lt_70_pct")

    cl = tir_by_arm["closed_loop_pd"]
    fb = tir_by_arm["fixed_basal"]
    sh = tir_by_arm["shuffled_glucose"]

    dz_fb, lo_fb, hi_fb, p_raw_fb, dmean_fb = _paired_contrast(cl, fb, "closed_loop_pd", "fixed_basal")
    dz_sh, lo_sh, hi_sh, p_raw_sh, dmean_sh = _paired_contrast(cl, sh, "closed_loop_pd", "shuffled_glucose")
    raw_ps = [p_raw_fb, p_raw_sh]
    adj_ps = list(holm_correction(raw_ps))

    sh_mean_tir = mean(sh)
    sh_mean_tbr = mean(tbr_by_arm["shuffled_glucose"])
    cl_mean_tbr = mean(tbr_by_arm["closed_loop_pd"])
    neg_effect_detected = bool(sh_mean_tir >= NEG_CTRL_MIN_TIR and sh_mean_tbr < NEG_CTRL_MAX_TBR)
    neg_passed = not neg_effect_detected

    decision_rule_passed = bool(
        adj_ps[0] < ALPHA
        and adj_ps[1] < ALPHA
        and lo_fb > 0.0
        and lo_sh > 0.0
        and dz_fb > 0.0
        and dz_sh > 0.0
        and cl_mean_tbr < NEG_CTRL_MAX_TBR
    )

    total_faults = int(manifest.get("total_fault_steps", 0))
    assay_invalid = (total_faults > 0) or (not bool(manifest.get("selftest", {}).get("pass", False)))

    artifacts = tuple(
        ClaimgateArtifact(path=name, sha256=digest)
        for name, digest in sorted(manifest["files"].items())
    ) + (ClaimgateArtifact(path="run_manifest.json", sha256=sha256_file(manifest_path)),)

    limitations = [
        "Bench-level HIL validation only; not a medical device, SaMD, SiMD, IVD, or clinical validation.",
        "Not FDA cleared, CE marked, IEC 62304 classified, or ASME V&V 40 certified.",
        "ESP32-S3 CAM (N16R8) has no internal DAC and no RC filter; loopback uses bare jumper GPIO21 -> GPIO1.",
        "GPIO35, GPIO36, and GPIO37 (Octal PSRAM) are untouched; Wi-Fi is disabled and analogRead() is not used.",
        "Shuffled glucose preserves marginal glucose distribution of closed_loop_pd while breaking temporal feedback.",
        "No Zenodo DOI is minted yet; ClaimGate honestly caps unarchived bundles below Grade 5.",
    ]
    if manifest.get("synthetic"):
        limitations.insert(
            0,
            "SYNTHETIC_SIM_SMOKE_ONLY: host loopback emulation run, NOT live ESP32-S3 silicon telemetry.",
        )

    hello = manifest.get("hello", {})
    extra: dict[str, Any] = {
        "study_id": STUDY_ID,
        "data_source": manifest["data_source"],
        "synthetic_sim_smoke": bool(manifest.get("synthetic")),
        "domain": "biomedical",
        "primary_outcome": PRIMARY_OUTCOME,
        "raw_p_values": raw_ps,
        "preregistered_family_size": PREREGISTERED_FAMILY_SIZE,
        "decision_rule_passed": decision_rule_passed,
        "falsification_rules_passed": neg_passed and not assay_invalid and integrity_ok,
        "assay_invalid": assay_invalid,
        "assay_failed": not integrity_ok,
        "integrity_errors": integrity_errors,
        "power_analysis": {
            "test": POWER_SPEC["test"],
            "alternative": POWER_SPEC["alternative"],
            "effect_size": POWER_SPEC["effect_size"],
            "alpha": POWER_SPEC["alpha"],
            "target_power": POWER_SPEC["target_power"],
        },
        "negative_controls": {
            "shuffled_glucose": {
                "criterion": "safe_closed_loop_control_not_reproduced",
                "mean_tir_pct": round(sh_mean_tir, 4),
                "mean_tbr_pct": round(sh_mean_tbr, 4),
                "effect_detected": neg_effect_detected,
                "passed": neg_passed,
                "status": "null" if neg_passed else "fail",
            }
        },
        "hardware": {
            "mcu_arch": hello.get("mcu_arch"),
            "firmware_sha256": hello.get("firmware_sha256"),
            "reset_reason": hello.get("reset_reason"),
            "pins": hello.get("pins"),
            "mac": hello.get("mac"),
            "total_fault_steps": total_faults,
        },
        "mean_deltas_pp": {
            "closed_loop_pd_minus_fixed_basal": round(dmean_fb, 4),
            "closed_loop_pd_minus_shuffled_glucose": round(dmean_sh, 4),
        },
        "mean_tbr_closed_loop_pct": round(cl_mean_tbr, 4),
        "model_influence": 3,
        "decision_consequence": 3,
        "model_risk": 3,
        "asme_vv40": "complement_only",
        "fda_2023": "declared_labels_only",
        "certification": "none",
    }

    bundle = ClaimgateBundle(
        schema="claimgate_bundle_v2",
        software=ClaimgateSoftware(
            name="codontrace-genesis+claimgate-esp32-s3-hil",
            version=PLATFORM_VERSION,
            commit=str(hello.get("firmware_sha256", "")),
        ),
        seeds=tuple(seeds),
        config_digest=str(manifest["config_digest"]),
        arms=(
            ClaimgateArm(name="closed_loop_pd", role="treatment", n=len(cl)),
            ClaimgateArm(name="fixed_basal", role="mechanism_ablation", n=len(fb)),
            ClaimgateArm(name="shuffled_glucose", role="negative_control", n=len(sh)),
        ),
        outcomes=(
            ClaimgateOutcome(
                metric=PRIMARY_OUTCOME,
                values_by_arm={
                    "closed_loop_pd": tuple(cl),
                    "fixed_basal": tuple(fb),
                    "shuffled_glucose": tuple(sh),
                },
            ),
            ClaimgateOutcome(
                metric="tbr_lt_70_pct",
                values_by_arm={
                    "closed_loop_pd": tuple(tbr_by_arm["closed_loop_pd"]),
                    "fixed_basal": tuple(tbr_by_arm["fixed_basal"]),
                    "shuffled_glucose": tuple(tbr_by_arm["shuffled_glucose"]),
                },
            ),
        ),
        comparisons=(
            ClaimgateComparison(
                a="closed_loop_pd",
                b="fixed_basal",
                effect_size=dz_fb,
                ci_low=lo_fb,
                ci_high=hi_fb,
                p=adj_ps[0],
                test="paired_sign_flip_bca",
                correction="holm",
            ),
            ClaimgateComparison(
                a="closed_loop_pd",
                b="shuffled_glucose",
                effect_size=dz_sh,
                ci_low=lo_sh,
                ci_high=hi_sh,
                p=adj_ps[1],
                test="paired_sign_flip_bca",
                correction="holm",
            ),
        ),
        replay=ClaimgateReplay(
            verified=integrity_ok and not assay_invalid,
            digests=(str(manifest["journal_chain_tip"]), str(manifest["files"]["telemetry.jsonl"])),
        ),
        artifacts=artifacts,
        limitations=tuple(limitations),
        preregistration_digest=str(manifest["preregistration_digest"]),
        doi=None,
        extra=extra,
    )

    phenomena_study = (
        {"name": "glucose_feedback_timing", "importance": "high", "arm": "closed_loop_pd"},
        {"name": "pwm_bare_wire_actuator_fidelity", "importance": "high", "knowledge": "partial"},
    )
    submodels_study = (
        {"name": "esp32s3_pd_controller", "role": "device", "use_experiment": True, "evidence_categories": [1, 3]},
        {"name": "bergman_virtual_patient", "role": "patient", "level": 2, "evidence_categories": [2, 6]},
    )

    prelim_report = audit_bundle(bundle)
    bio_study = audit_biomedical_study(
        {
            "question_of_interest": "Does closed-loop PD glucose feedback on ESP32-S3 improve TIR over fixed basal and shuffled glucose?",
            "context_of_use": "Bench-level bare-wire PWM HIL audit benchmark only; non-clinical.",
            "model_influence": 3,
            "decision_consequence": 3,
            "phenomena": phenomena_study,
            "submodels": submodels_study,
        },
        experiment=bundle,
    )
    executed_set = set(bio_study.executed)
    phenomena_worksheet = (
        {
            "name": "glucose_feedback_timing",
            "importance": "high",
            "knowledge": "adequate" if "glucose_feedback_timing" in executed_set else "partial",
            "measured": "glucose_feedback_timing" in executed_set,
        },
        {
            "name": "pwm_bare_wire_actuator_fidelity",
            "importance": "high",
            "knowledge": "partial",
            "measured": False,
        },
    )
    submodels_worksheet = (
        {
            "name": "esp32s3_pd_controller",
            "role": "device",
            "level": prelim_report.achieved_level,
            "evidence_categories": [1, 3],
        },
        {
            "name": "bergman_virtual_patient",
            "role": "patient",
            "level": 2,
            "evidence_categories": [2, 6],
        },
    )

    bundle = attach_credibility_worksheet(bundle, phenomena=phenomena_worksheet, submodels=submodels_worksheet)
    parsed = parse_claimgate_bundle(bundle)
    report = audit_bundle(parsed)

    bundle_path = run_dir / "claimgate_bundle.json"
    bundle_path.write_text(json.dumps(parsed.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")

    audit_path = run_dir / "claimgate_audit.json"
    audit_payload = {
        "data_source": manifest["data_source"],
        "report": report.to_dict(),
        "biomedical_study": bio_study.to_dict(),
    }
    audit_path.write_text(json.dumps(audit_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    rocrate_path = write_rocrate_metadata(
        run_dir,
        parsed,
        name=f"ClaimGate ESP32-S3 HIL ({manifest['run_id']})",
        description=f"Deterministic provenance crate ({manifest['data_source']}) for {STUDY_ID}.",
        run_id=str(manifest["run_id"]),
        report=report,
        extra_artifact_paths=(bundle_path, audit_path),
    )

    zenodo_path = run_dir / ".zenodo.json"
    zenodo_draft = {
        "title": "claimgate-esp32-s3-hil: Companion Bare-Wire PWM HIL Evidence Bundle (DRAFT)",
        "upload_type": "dataset",
        "description": (
            f"DRAFT metadata only ({manifest['data_source']}). No DOI has been minted yet. "
            "Companion benchmark for codontrace-genesis ClaimGate using an ESP32-S3 CAM (N16R8) "
            "bare-wire GPIO21->GPIO1 PWM loopback. Not a medical device or clinical study."
        ),
        "creators": [{"name": "Jamei, Parvaz"}],
        "license": "MIT",
        "keywords": ["claimgate", "esp32-s3", "hil", "reproducibility", "ro-crate", "non-clinical"],
        "related_identifiers": [
            {
                "relation": "isSupplementTo",
                "identifier": "https://github.com/Parvaz-Jamei/codontrace-genesis",
                "resource_type": "software",
            }
        ],
        "notes": f"Draft status; data_source={manifest['data_source']}; achieved_level={report.achieved_level}",
    }
    zenodo_path.write_text(json.dumps(zenodo_draft, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    checksum_files = [
        run_dir / "seed_summary.csv",
        run_dir / "telemetry.jsonl",
        run_dir / "trajectories.json",
        run_dir / "events.journal",
        manifest_path,
        bundle_path,
        audit_path,
        rocrate_path,
        zenodo_path,
    ]
    sha_lines = [f"{sha256_file(p)}  {p.name}" for p in sorted(checksum_files, key=lambda item: item.name) if p.is_file()]
    (run_dir / "SHA256SUMS").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    return {
        "bundle_path": str(bundle_path),
        "audit_path": str(audit_path),
        "rocrate_path": str(rocrate_path),
        "zenodo_path": str(zenodo_path),
        "achieved_level": report.achieved_level,
        "public_name": report.public_name,
        "missing_for_next": list(report.missing_for_next),
        "warnings": list(report.warnings),
        "risk_bar_met": bio_study.risk_bar.met if bio_study.risk_bar is not None else None,
        "ceiling_measured": bio_study.ceiling_measured,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build ClaimGate v2 bundle and RO-Crate metadata.")
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    summary = build_and_audit(args.run_dir)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
