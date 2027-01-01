"""LEGACY v6 ARCHIVE HELPER — DO NOT re-run against published immutable 10.5281/zenodo.25585554.
Stage the v6 Zenodo release inventory, RO-Crate 1.1 metadata, and SHA256SUMS.

Never uploads, never modifies data/raw/, and excludes manuscript/, submission_v6/,
and data/sim_smoke/. Writes lightweight metadata manifests only (no raw log copies).
"""

from __future__ import annotations

import argparse
import json
import mimetypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hil_study.protocol import REPO_ROOT, sha256_file

TOP_LEVEL_FILES = (
    "README.md",
    "STUDY_PLAN.md",
    "VERSIONS.md",
    "CITATION.cff",
    "LICENSE",
    "pyproject.toml",
)

PRIMARY_RAW_DIRS = ("joint_eq_30", "midday_fault_eq_30")
ARCHIVED_RAW_DIRS = ("joint_30", "midday_fault_30", "live_01", "midday_fault_01")
AUX_RAW_DIRS = (
    "joint_selftest_01",
    "joint_wdt_01",
    "joint_fault_stuck_low",
    "joint_fault_stuck_high",
    "joint_fault_freq_glitch",
    "selftest_01",
    "wdt_01",
    "hw_fault_stuck_low",
    "hw_fault_stuck_high",
    "hw_fault_freq_glitch",
)
RAW_SINGLE_FILES = ("power_check.json", "swarm_bench_01211.json")

CODONTRACE_GENESIS_COMMIT = "f81e6cf3"
CODONTRACE_SWARM_TAG = "0.13.0"
CODONTRACE_SWARM_FW_COMMIT = "b1cd7dd"
CODONTRACE_SWARM_HEAD = "ac9190e7"


def _verify_sha256sums(run_dir: Path) -> tuple[bool, list[str]]:
    sums_path = run_dir / "SHA256SUMS"
    if not sums_path.is_file():
        return True, []
    errors: list[str] = []
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw:
            continue
        parts = raw.split(None, 1)
        if len(parts) != 2:
            errors.append(f"malformed:{run_dir.name}:{raw}")
            continue
        expected, name = parts[0], parts[1].strip()
        target = run_dir / name
        if not target.is_file():
            errors.append(f"missing:{run_dir.name}/{name}")
        elif sha256_file(target) != expected:
            errors.append(f"mismatch:{run_dir.name}/{name}")
    return (len(errors) == 0), errors


def _encoding_format(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".jsonl":
        return "application/x-ndjson"
    if ext == ".md":
        return "text/markdown"
    if ext == ".cff":
        return "text/yaml"
    if ext in (".ino", ".py", ".toml", ".ini"):
        return "text/plain"
    if ext == ".journal":
        return "application/x-ndjson"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _build_rocrate_v6(
    entries: list[dict[str, Any]],
    *,
    prereg_digest: str,
) -> dict[str, Any]:
    has_part = [{"@id": e["path"]} for e in entries]
    file_nodes = [
        {
            "@id": e["path"],
            "@type": ["File", "prov:Entity"],
            "name": Path(e["path"]).name,
            "contentSize": e["bytes"],
            "encodingFormat": e["encoding_format"],
            "sha256": e["sha256"],
        }
        for e in entries
    ]
    root_dataset = {
        "@id": "./",
        "@type": ["Dataset", "prov:Entity"],
        "name": "claimgate-esp32-s3-hil v6 release bundle",
        "description": (
            "Non-clinical ESP32-S3 bare-wire PWM (GPIO21->GPIO1; no DAC/RC/Wi-Fi) HIL benchmark. "
            "Primary cohort: joint_eq_30 (25,920) + midday_fault_eq_30 (17,280) = 43,200 CRC-16 steps. "
            "Archived frozen-I_b runs: joint_30 (25,920) + midday_fault_30 (17,280). "
            "Unframed baseline: live_01 (25,920). Legacy pilot: midday_fault_01 (864)."
        ),
        "identifier": "[DOI_PENDING]",
        "license": "https://opensource.org/licenses/MIT",
        "datePublished": datetime.now(UTC).strftime("%Y-%m-%d"),
        "author": {
            "@type": "Person",
            "name": "Parvaz Jamei",
            "email": "parvaz.nic@gmail.com",
        },
        "codeRepository": "https://github.com/Parvaz-Jamei/claimgate-esp32-s3-hil",
        "additionalProperty": [
            {"@type": "PropertyValue", "name": "primary_dataset", "value": "joint_eq_30"},
            {"@type": "PropertyValue", "name": "codontrace_genesis_commit", "value": CODONTRACE_GENESIS_COMMIT},
            {"@type": "PropertyValue", "name": "codontrace_swarm_tag", "value": CODONTRACE_SWARM_TAG},
            {"@type": "PropertyValue", "name": "codontrace_swarm_fw_commit", "value": CODONTRACE_SWARM_FW_COMMIT},
            {"@type": "PropertyValue", "name": "codontrace_swarm_head", "value": CODONTRACE_SWARM_HEAD},
            {"@type": "PropertyValue", "name": "preregistration_digest", "value": prereg_digest},
            {"@type": "PropertyValue", "name": "achieved_claim_level", "value": 4},
            {"@type": "PropertyValue", "name": "clinical_pclc_risk3_met", "value": False},
            {"@type": "PropertyValue", "name": "doi_status", "value": "DOI_PENDING"},
            {"@type": "PropertyValue", "name": "campaign_steps_5runs", "value": 112320},
            {"@type": "PropertyValue", "name": "crc16_zero_error_steps_5runs", "value": 86400},
            {"@type": "PropertyValue", "name": "primary_eq_cohort_steps", "value": 43200},
            {"@type": "PropertyValue", "name": "legacy_pilot_midday_fault_01_steps", "value": 864},
            {"@type": "PropertyValue", "name": "campaign_steps_with_legacy_pilot", "value": 113184},
            {
                "@type": "PropertyValue",
                "name": "platform_license_note",
                "value": "Study repository is MIT; codontrace-genesis dependency is AGPL-3.0-or-later.",
            },
        ],
        "hasPart": has_part,
    }
    return {
        "@context": [
            "https://w3id.org/ro/crate/1.1/context",
            {"prov": "http://www.w3.org/ns/prov#"},
        ],
        "@graph": [
            {
                "@id": "ro-crate-metadata.json",
                "@type": "CreativeWork",
                "about": {"@id": "./"},
                "conformsTo": {"@id": "https://w3id.org/ro/crate/1.1"},
            },
            root_dataset,
            *file_nodes,
        ],
    }


def stage_release_v6(
    repo_root: Path = REPO_ROOT,
    *,
    inventory_out: Path = Path("analysis/zenodo_package_inventory_v6.json"),
    stage_dir: Path = Path("release_v6"),
    include_joint_01: bool = False,
) -> dict[str, Any]:
    """Build v6 inventory, RO-Crate 1.1 JSON-LD, and SHA256SUMS without copying raw logs."""
    paths: list[Path] = []
    missing_expected: list[str] = []

    for name in TOP_LEVEL_FILES:
        p = repo_root / name
        if p.is_file():
            paths.append(p)
        else:
            missing_expected.append(name)

    for folder, patterns in (
        ("firmware", ("*.ino", "platformio.ini")),
        ("src", ("*.py",)),
        ("tests", ("*.py",)),
        ("analysis", ("*.json", "*.md")),
        ("figures_v6", ("*.png",)),
    ):
        base = repo_root / folder
        if not base.is_dir():
            missing_expected.append(folder)
            continue
        for pat in patterns:
            for item in sorted(base.rglob(pat)):
                if any(part.startswith("build") or part == "__pycache__" for part in item.parts):
                    continue
                if item.name == "zenodo_package_inventory_v6.json":
                    continue
                paths.append(item)

    raw_base = repo_root / "data" / "raw"
    run_names = list(PRIMARY_RAW_DIRS) + list(ARCHIVED_RAW_DIRS) + list(AUX_RAW_DIRS)
    if include_joint_01:
        run_names.append("joint_01")

    checksum_errors: list[str] = []
    synthetic_errors: list[str] = []

    for name in run_names:
        rdir = raw_base / name
        if not rdir.is_dir():
            missing_expected.append(f"data/raw/{name}")
            continue
        ok, errs = _verify_sha256sums(rdir)
        if not ok:
            checksum_errors.extend(errs)
        manifest_path = rdir / "run_manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("data_source") != "LIVE_ESP32S3_HARDWARE" or manifest.get("synthetic") is not False:
                synthetic_errors.append(f"non_live_manifest:data/raw/{name}")
        for item in sorted(rdir.iterdir()):
            if item.is_file() and not item.name.endswith(".lock"):
                paths.append(item)

    for fname in RAW_SINGLE_FILES:
        p = raw_base / fname
        if p.is_file():
            paths.append(p)
        else:
            missing_expected.append(f"data/raw/{fname}")

    unique_paths = sorted(set(paths), key=lambda p: p.relative_to(repo_root).as_posix())
    entries = [
        {
            "path": p.relative_to(repo_root).as_posix(),
            "bytes": p.stat().st_size,
            "sha256": sha256_file(p),
            "encoding_format": _encoding_format(p),
        }
        for p in unique_paths
    ]
    total_bytes = sum(e["bytes"] for e in entries)

    excluded = ["manuscript/", "submission_v6/", "data/sim_smoke/", "release_v6/", "firmware/**/build*/", "*.lock"]
    if not include_joint_01:
        excluded.append("data/raw/joint_01/ (early 5-seed smoke run; use --include-joint-01 to add)")

    prereg_digest = sha256_file(repo_root / "STUDY_PLAN.md") if (repo_root / "STUDY_PLAN.md").is_file() else ""
    all_ok = (not missing_expected) and (not checksum_errors) and (not synthetic_errors)

    inv_path = inventory_out if inventory_out.is_absolute() else (repo_root / inventory_out)
    st_dir = stage_dir if stage_dir.is_absolute() else (repo_root / stage_dir)
    st_dir.mkdir(parents=True, exist_ok=True)
    inv_path.parent.mkdir(parents=True, exist_ok=True)

    rocrate = _build_rocrate_v6(entries, prereg_digest=prereg_digest)
    rocrate_path = st_dir / "ro-crate-metadata.json"
    rocrate_path.write_text(json.dumps(rocrate, indent=2) + "\n", encoding="utf-8")

    sums_path = st_dir / "SHA256SUMS"
    sums_path.write_text(
        "\n".join(f"{e['sha256']}  {e['path']}" for e in entries) + "\n",
        encoding="utf-8",
    )

    inventory = {
        "schema": "claimgate_hil_zenodo_dryrun_inventory_v6",
        "dry_run_only": True,
        "uploaded": False,
        "doi_status": "DOI_PENDING",
        "primary_raw_dirs": list(PRIMARY_RAW_DIRS),
        "archived_raw_dirs": list(ARCHIVED_RAW_DIRS),
        "aux_raw_dirs": list(AUX_RAW_DIRS),
        "excluded": excluded,
        "step_counts": {
            "primary_eq_cohort_steps": 43200,
            "archived_frozen_ib_cohort_steps": 43200,
            "unframed_baseline_live_01_steps": 25920,
            "five_main_runs_total": 112320,
            "crc16_zero_error_five_main_runs": 86400,
            "legacy_pilot_midday_fault_01_steps": 864,
            "total_including_legacy_pilot": 113184,
        },
        "pins": {
            "codontrace_genesis_commit": CODONTRACE_GENESIS_COMMIT,
            "codontrace_swarm_tag": CODONTRACE_SWARM_TAG,
            "codontrace_swarm_fw_commit": CODONTRACE_SWARM_FW_COMMIT,
            "codontrace_swarm_head": CODONTRACE_SWARM_HEAD,
        },
        "staged_metadata_files": {
            "ro_crate_metadata": rocrate_path.relative_to(repo_root).as_posix(),
            "ro_crate_sha256": sha256_file(rocrate_path),
            "sha256sums": sums_path.relative_to(repo_root).as_posix(),
            "sha256sums_sha256": sha256_file(sums_path),
        },
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "total_mib": round(total_bytes / (1024 * 1024), 3),
        "missing_expected": missing_expected,
        "checksum_errors": checksum_errors,
        "synthetic_errors": synthetic_errors,
        "all_verified": all_ok,
        "files": [{k: e[k] for k in ("path", "bytes", "sha256")} for e in entries],
    }
    inv_path.write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return inventory


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage v6 Zenodo inventory, RO-Crate 1.1, and SHA256SUMS.")
    parser.add_argument("--inventory-out", type=Path, default=Path("analysis/zenodo_package_inventory_v6.json"))
    parser.add_argument("--stage-dir", type=Path, default=Path("release_v6"))
    parser.add_argument("--include-joint-01", action="store_true")
    args = parser.parse_args()

    inv = stage_release_v6(
        inventory_out=args.inventory_out,
        stage_dir=args.stage_dir,
        include_joint_01=args.include_joint_01,
    )
    print(json.dumps({k: v for k, v in inv.items() if k != "files"}, indent=2, sort_keys=True))
    return 0 if inv["all_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
