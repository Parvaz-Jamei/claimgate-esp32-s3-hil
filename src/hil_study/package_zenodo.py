"""Dry-run Zenodo archive inventory and SHA-256 verifier (never uploads or edits data/raw/)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from hil_study.protocol import REPO_ROOT, sha256_file

TOP_LEVEL_FILES = ("README.md", "STUDY_PLAN.md", "VERSIONS.md", "CITATION.cff", "LICENSE", "pyproject.toml")
RAW_RUN_DIRS = (
    "joint_30",
    "live_01",
    "midday_fault_01",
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


def _verify_sha256sums(run_dir: Path) -> tuple[bool, list[str]]:
    sums_path = run_dir / "SHA256SUMS"
    if not sums_path.is_file():
        return True, []
    errors: list[str] = []
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, name = line.split("  ", 1)
        target = run_dir / name
        if not target.is_file():
            errors.append(f"missing:{run_dir.name}/{name}")
        elif sha256_file(target) != expected:
            errors.append(f"mismatch:{run_dir.name}/{name}")
    return (len(errors) == 0), errors


def build_inventory(repo_root: Path = REPO_ROOT, *, include_joint_01: bool = False) -> dict[str, Any]:
    """Build a verified dry-run file inventory and SHA-256 list for Zenodo archiving."""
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
        ("figures_joint_30", ("*.png",)),
        ("figures_tier1", ("*.png",)),
        ("figures", ("*.png",)),
    ):
        base = repo_root / folder
        if not base.is_dir():
            continue
        for pat in patterns:
            for item in sorted(base.rglob(pat)):
                if any(part.startswith("build") or part == "__pycache__" for part in item.parts):
                    continue
                if item.name == "zenodo_package_inventory.json":
                    continue
                paths.append(item)

    raw_base = repo_root / "data" / "raw"
    run_names = list(RAW_RUN_DIRS) + (["joint_01"] if include_joint_01 else [])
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
        }
        for p in unique_paths
    ]
    total_bytes = sum(e["bytes"] for e in entries)

    return {
        "schema": "claimgate_hil_zenodo_dryrun_inventory_v1",
        "dry_run_only": True,
        "uploaded": False,
        "doi_status": "DOI_PENDING",
        "note": "data/raw/* is gitignored; bundle these verified files into the Zenodo archive tarball alongside the tagged git release.",
        "file_count": len(entries),
        "total_bytes": total_bytes,
        "total_mib": round(total_bytes / (1024 * 1024), 3),
        "missing_expected": missing_expected,
        "checksum_errors": checksum_errors,
        "synthetic_errors": synthetic_errors,
        "all_verified": (not missing_expected) and (not checksum_errors) and (not synthetic_errors),
        "files": entries,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Dry-run Zenodo archive inventory & SHA-256 verification.")
    parser.add_argument("--output", type=Path, default=Path("analysis/zenodo_package_inventory.json"))
    parser.add_argument("--include-joint-01", action="store_true")
    args = parser.parse_args()

    inv = build_inventory(include_joint_01=args.include_joint_01)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(inv, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = {k: v for k, v in inv.items() if k != "files"}
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if inv["all_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
