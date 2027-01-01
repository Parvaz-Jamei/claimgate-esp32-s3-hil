"""Build deterministic v7 (0.2.0) release manifests for claimgate-esp32-s3-hil.

Generates pure-LF release metadata artifacts:
  - ro-crate-metadata.json (at repository/ZIP root, per RO-Crate 1.1)
  - release_v7/SHA256SUMS
  - release_v7/ZENODO_V7_METADATA.json (InvenioRDM-ready deposit metadata envelope)
  - release_v7/ZENODO_RELEASE_CHECKLIST.md

Uses Python standard library only. Never modifies source, firmware, locked
protocol documents, or raw datasets.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import mimetypes
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = REPO_ROOT / "release_v7"

RELEASE_VERSION = "0.2.0"
RELEASE_DATE = "2026-12-31"
REPO_NAME = "claimgate-esp32-s3-hil"
RELEASE_TITLE = (
    "claimgate-esp32-s3-hil v7: Non-clinical ESP32-S3 hardware-in-the-loop "
    "evidence auditing of zero-failure claims (ClaimGate + CodonTraceSwarm)"
)
REPO_URL = "https://github.com/Parvaz-Jamei/claimgate-esp32-s3-hil"
BASE_HEAD_COMMIT = "4095f9c6d616fbace1f9a30fbf8a0d3e98c6a5bd"

CONCEPT_DOI = "10.5281/zenodo.25585553"
PRIOR_V6_DOI = "10.5281/zenodo.25585554"
CODONTRACE_GENESIS_CONCEPT_DOI = "10.5281/zenodo.20336664"
CODONTRACE_GENESIS_V030B37_DOI = "10.5281/zenodo.25818985"
CODONTRACE_GENESIS_V030B37_COMMIT = "f72c9e9e7794328a9d7de752945efc405b9132c3"
CODONTRACE_GENESIS_V030B36_DOI = "10.5281/zenodo.25490517"
CODONTRACE_GENESIS_DOI = "10.5281/zenodo.25433064"
CODONTRACE_GENESIS_COMMIT = "66fe4585e96467639553e1819cceb35d64dedbdf"
CODONTRACE_SWARM_014_COMMIT = "50f2d860f0e40da880b49d7bb7639e069d68b219"
CODONTRACE_SWARM_013_COMMIT = "b1cd7dde492ac2a53a9c9bb42c33007b394e5551"

AUTHOR_NAME = "Parvaz Jamei"
AUTHOR_FAMILY = "Jamei"
AUTHOR_GIVEN = "Parvaz"
AUTHOR_EMAIL = "parvaz.nic@gmail.com"
AUTHOR_AFFILIATION = "Independent Researcher, Mashhad, Iran"
AUTHOR_ORCID = "0009-0002-9980-270X"
AUTHOR_ORCID_URL = f"https://orcid.org/{AUTHOR_ORCID}"

RELEASE_KEYWORDS: tuple[str, ...] = (
    "claimgate",
    "esp32-s3",
    "hardware-in-the-loop",
    "dual-board",
    "mcpwm",
    "ads1115",
    "fault-injection",
    "reproducibility",
    "ro-crate",
    "non-clinical",
    "evidence-auditing",
    "zero-failure-claims",
    "aggregation-unit",
    "clopper-pearson",
)

CORE_THESIS_SUMMARY = (
    "Companion software and immutable evidence package (release v7 / version 0.2.0) "
    "for quantitative verification of fault-free (zero-failure) claims in medical "
    "hardware-in-the-loop (HIL) testing using ClaimGate, CodonTraceSwarm, and a "
    "SHA-256 machine-auditable evidence contract, motivated by a companion "
    "retrospective audit of reporting gaps in closed-loop validation literature. "
    "One-sided 95% Clopper-Pearson upper bounds (0 observed failures; 25% of sweep "
    "steps are clean mode=0 controls) depend sharply on the aggregation unit: "
    "Stage 1 pooled dependent steps 0/1,600 = 0.1871% (507.9x tighter than the "
    "physical board-pair level) include 400 clean mode=0 steps, with faulted-only "
    "0/1,200 = 0.2493% (381.0x); Stage 2 non_blind dependent steps 0/1,200 = "
    "0.2493% (381.0x) include 300 clean mode=0 steps, with faulted-only 0/900 = "
    "0.3323% (285.9x); the independent physical board-pair level (n = 1, 0/1) "
    "remains 95.0000% (1.0x). All runs use a single same-architecture board pair "
    "(ESP32-S3-CAM N16R8; common-mode silicon defects not excluded). "
    "Stage 1 single-board PWM verification (44 raw files, 2,348 STEP records) and "
    "Stage 2 dual-board RC + ADS1115 verification with software CHANGE-ISR capture "
    "(44 raw files, 2,770 STEP records) execute under locked prospective protocols "
    "(STUDY_PLAN.md, STUDY_PLAN_v2.md, STUDY_PLAN_v2_addendum.md, unmodified). "
    "Stage 3 v1 dual-channel 80 MHz MCPWM capture (100.52 s raw JSON) and Stage 3b v2 "
    "chronological per-channel MCPWM capture with unclipped hardware-edge-anchored RC "
    "timing (104.68 s raw JSON, 504 steps plus 6 CRC-16 bad-frame probes) are "
    "exploratory, post-hoc (outside locally locked protocols STUDY_PLAN_v2.md and "
    "STUDY_PLAN_v2_addendum.md). All raw logs are immutable BENCH_EXECUTED outputs "
    "with zero Wi-Fi transport."
)

NON_REGULATORY_DISCLAIMER = (
    "Engineering methodology research only -- NOT clinical validation, "
    "FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification."
)

ROCRATE_CONTEXT: list[str | dict[str, str]] = [
    "https://w3id.org/ro/crate/1.1/context",
    {"sha256": "https://schema.org/sha256"},
]

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

LOCKED_PROTOCOL_SHA256: dict[str, str] = {
    "STUDY_PLAN.md": "66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a",
    "STUDY_PLAN_v2.md": "541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3",
    "STUDY_PLAN_v2_addendum.md": "d0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f",
}

FIRMWARE_BIN_SHA256: dict[str, dict[str, str]] = {
    "board1_dut_v1": {
        "schema": "hil_dual_b1_v1",
        "sha256": "87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b",
        "source": "firmware/esp32s3_hil_v2_dual_board1/esp32s3_hil_v2_dual_board1.ino",
        "swarm_commit": CODONTRACE_SWARM_013_COMMIT,
        "mac": "fc:01:2c:d2:08:44",
    },
    "board2_guardian_stage2_v1": {
        "schema": "hil_dual_b2_v1",
        "sha256": "ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911",
        "source": "firmware/esp32s3_hil_v2_dual_board2/esp32s3_hil_v2_dual_board2.ino",
        "swarm_commit": CODONTRACE_SWARM_014_COMMIT,
        "mac": "fc:01:2c:d2:2d:98",
    },
    "board2_guardian_stage3_mcpwm_v1": {
        "schema": "hil_dual_b2_mcpwm_v1",
        "sha256": "8897b04c4e8c0abe0a42bffad489bac3b47786fe8292d1ba59f009bb2f3b50b0",
        "source": "firmware/esp32s3_hil_v3_dual_board2_mcpwm/esp32s3_hil_v3_dual_board2_mcpwm.ino",
        "swarm_commit": CODONTRACE_SWARM_014_COMMIT,
        "mac": "fc:01:2c:d2:2d:98",
    },
    "board2_guardian_stage3b_mcpwm_v2": {
        "schema": "hil_dual_b2_mcpwm_v2",
        "sha256": "5c8488bcae5990fa7035dacab8b1e95c76e558705db5f64a8e453263287b6616",
        "source": "firmware/esp32s3_hil_v3_dual_board2_mcpwm/esp32s3_hil_v3_dual_board2_mcpwm.ino",
        "swarm_commit": CODONTRACE_SWARM_014_COMMIT,
        "mac": "fc:01:2c:d2:2d:98",
    },
}

ALLOWLIST_ROOT_FILES: tuple[str, ...] = (
    ".github/workflows/ci.yml",
    ".zenodo.json",
    "CITATION.cff",
    "LICENSE",
    "REUSE.toml",
    "STUDY_PLAN.md",
    "STUDY_PLAN_v2.md",
    "STUDY_PLAN_v2_addendum.md",
    "STUDY_PLAN_v2_errata.md",
    "constraints.txt",
    "pyproject.toml",
)

ALLOWLIST_DIRS: tuple[str, ...] = (
    "LICENSES",
    "src",
    "tests",
    "scripts",
    "firmware",
    "analysis_v2",
    "analysis_v3",
    "data/raw_v2",
    "data/raw_v3",
)

OPTIONAL_ROOT_DOCS: tuple[str, ...] = (
    "README.md",
    "VERSIONS.md",
    "REPRODUCING.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
)

EXCLUDED_DIR_NAMES = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".git",
    ".venv",
    "venv",
    ".tox",
    ".nox",
    ".ipynb_checkpoints",
    ".pio",
    "build",
    "dist",
    "release_v6",
    "release_v7",
})

EXCLUDED_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})

EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo", ".lock", ".swp", ".orig", ".rej", ".bak"})


def validate_release_date(release_date: str) -> str:
    if not ISO_DATE_RE.match(release_date):
        raise ValueError(f"Invalid --release-date format '{release_date}'; expected YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(release_date)
    except ValueError as exc:
        raise ValueError(f"Invalid --release-date calendar date '{release_date}': {exc}") from exc
    return release_date


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_lf_text(path: Path, text: str) -> None:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(normalized)


def encoding_format(path: Path) -> str:
    ext = path.suffix.lower()
    mapping = {
        ".jsonl": "application/x-ndjson",
        ".journal": "application/x-ndjson",
        ".json": "application/json",
        ".md": "text/markdown",
        ".cff": "text/yaml",
        ".yml": "text/yaml",
        ".yaml": "text/yaml",
        ".py": "text/x-python",
        ".ino": "text/x-c++src",
        ".h": "text/x-c++hdr",
        ".toml": "application/toml",
        ".ini": "text/plain",
        ".csv": "text/csv",
        ".txt": "text/plain",
    }
    if ext in mapping:
        return mapping[ext]
    if path.name == "LICENSE":
        return "text/plain"
    if path.name == ".zenodo.json":
        return "application/json"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _is_excluded(rel_path: Path) -> bool:
    for parent_part in rel_path.parts[:-1]:
        if (
            parent_part in EXCLUDED_DIR_NAMES
            or parent_part.startswith(("build", ".journal"))
            or parent_part.endswith((".egg-info", ".dist-info"))
        ):
            return True
    name = rel_path.name
    if name in EXCLUDED_FILE_NAMES or name.startswith(".journal"):
        return True
    return rel_path.suffix.lower() in EXCLUDED_SUFFIXES


def _ensure_safe_candidate(
    repo_root: Path,
    resolved_root: Path,
    candidate: Path,
    rel_label: str,
) -> None:
    if candidate.is_symlink():
        raise ValueError(f"Refusing symlink in release manifest: {rel_label}")
    rel = candidate.relative_to(repo_root)
    current = repo_root
    for part in rel.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing symlinked parent directory in release manifest: {rel_label}")
    if not candidate.resolve().is_relative_to(resolved_root):
        raise ValueError(f"Refusing path escaping repository root: {rel_label}")


def collect_manifest_files(
    repo_root: Path,
    *,
    include_root_docs: bool = True,
) -> list[dict[str, Any]]:
    resolved_root = repo_root.resolve()
    seen: set[str] = set()
    rel_paths: list[str] = []

    root_candidates = list(ALLOWLIST_ROOT_FILES)
    if include_root_docs:
        root_candidates.extend(OPTIONAL_ROOT_DOCS)

    for rel_str in root_candidates:
        target = repo_root / rel_str
        if not target.exists() and not target.is_symlink():
            continue
        _ensure_safe_candidate(repo_root, resolved_root, target, rel_str)
        if target.is_file() and rel_str not in seen:
            seen.add(rel_str)
            rel_paths.append(rel_str)

    dir_candidates = list(ALLOWLIST_DIRS)
    if include_root_docs and (repo_root / "docs").is_dir():
        dir_candidates.append("docs")

    for dir_str in dir_candidates:
        base = repo_root / dir_str
        if base.is_symlink():
            raise ValueError(f"Refusing symlinked manifest directory: {dir_str}")
        if not base.is_dir():
            continue
        for candidate in base.rglob("*"):
            rel = candidate.relative_to(repo_root)
            if _is_excluded(rel):
                continue
            posix = rel.as_posix()
            if candidate.is_symlink():
                raise ValueError(f"Refusing symlink in release manifest: {posix}")
            if not candidate.is_file():
                continue
            _ensure_safe_candidate(repo_root, resolved_root, candidate, posix)
            if posix not in seen:
                seen.add(posix)
                rel_paths.append(posix)

    entries: list[dict[str, Any]] = []
    for posix in sorted(rel_paths):
        full = repo_root / posix
        entries.append({
            "path": posix,
            "bytes": full.stat().st_size,
            "sha256": sha256_file(full),
            "encoding_format": encoding_format(full),
        })
    return entries


def build_sha256sums_text(entries: list[dict[str, Any]]) -> str:
    return "".join(f"{e['sha256']}  {e['path']}\n" for e in entries)


def _dir_members(entries: list[dict[str, Any]], prefix: str) -> list[dict[str, str]]:
    norm = prefix.rstrip("/") + "/"
    return [{"@id": e["path"]} for e in entries if e["path"].startswith(norm)]


def _id_refs_if_present(entry_ids: set[str], paths: list[str]) -> list[dict[str, str]]:
    return [{"@id": p} for p in paths if p in entry_ids]


def build_rocrate_metadata(
    entries: list[dict[str, Any]],
    *,
    release_date: str = RELEASE_DATE,
) -> dict[str, Any]:
    validate_release_date(release_date)
    entry_ids = {e["path"] for e in entries}

    mit_license_id = "https://opensource.org/licenses/MIT"
    agpl_license_id = "https://www.gnu.org/licenses/agpl-3.0.html"
    crate_spec_id = "https://w3id.org/ro/crate/1.1"
    author_id = AUTHOR_ORCID_URL
    repo_entity_id = f"{REPO_URL}#v{RELEASE_VERSION}"
    genesis_id = f"https://github.com/Parvaz-Jamei/codontrace-genesis/tree/{CODONTRACE_GENESIS_COMMIT}"
    genesis_b37_id = f"https://doi.org/{CODONTRACE_GENESIS_V030B37_DOI}"
    genesis_b36_id = f"https://doi.org/{CODONTRACE_GENESIS_V030B36_DOI}"
    swarm_014_id = f"https://github.com/Parvaz-Jamei/CodonTraceSwarm/tree/{CODONTRACE_SWARM_014_COMMIT}"
    swarm_013_id = f"https://github.com/Parvaz-Jamei/CodonTraceSwarm/tree/{CODONTRACE_SWARM_013_COMMIT}"
    prior_v6_id = f"https://doi.org/{PRIOR_V6_DOI}"
    genesis_archive_id = f"https://doi.org/{CODONTRACE_GENESIS_DOI}"

    fw_b1_id = "#firmware-board1-hil-dual-b1-v1"
    fw_b2_s2_id = "#firmware-board2-hil-dual-b2-v1"
    fw_b2_s3_id = "#firmware-board2-hil-dual-b2-mcpwm-v1"
    fw_b2_s3b_id = "#firmware-board2-hil-dual-b2-mcpwm-v2"

    raw_v2_ds_id = "data/raw_v2/"
    raw_v3_ds_id = "data/raw_v3/"
    s1_ds_id = "data/raw_v2/single_board_pwm/"
    s1_r2_ds_id = "data/raw_v2/single_board_pwm_r2/"
    s1_r3_ds_id = "data/raw_v2/single_board_pwm_r3/"
    s2_ds_id = "data/raw_v2/dual_board_pwm_rc_ads1115/"
    s3_ds_id = "data/raw_v3/dual_board_mcpwm_ads1115/"

    action_s1_id = "#action-stage1-single-board-pwm"
    action_s2_id = "#action-stage2-dual-board-change-isr"
    action_s3_id = "#action-stage3-dual-board-mcpwm-v1"
    action_s3b_id = "#action-stage3b-dual-board-mcpwm-v2"

    keywords = list(RELEASE_KEYWORDS)

    graph: list[dict[str, Any]] = [
        {
            "@id": "ro-crate-metadata.json",
            "@type": "CreativeWork",
            "about": {"@id": "./"},
            "conformsTo": {"@id": crate_spec_id},
        },
        {
            "@id": "./",
            "@type": "Dataset",
            "name": f"{REPO_NAME} v7 ({RELEASE_VERSION}) release metadata crate",
            "description": (
                f"{NON_REGULATORY_DISCLAIMER} {CORE_THESIS_SUMMARY} "
                f"Version {RELEASE_VERSION} Zenodo DOI is pending minting; "
                f"Concept DOI {CONCEPT_DOI} currently resolves to prior v6 (0.1.0) "
                f"dataset archive {PRIOR_V6_DOI}."
            ),
            "version": RELEASE_VERSION,
            "datePublished": release_date,
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "keywords": keywords,
            "isBasedOn": {"@id": prior_v6_id},
            "mentions": [
                {"@id": repo_entity_id},
                {"@id": genesis_id},
                {"@id": genesis_b37_id},
                {"@id": genesis_b36_id},
                {"@id": genesis_archive_id},
                {"@id": swarm_014_id},
                {"@id": swarm_013_id},
                {"@id": action_s1_id},
                {"@id": action_s2_id},
                {"@id": action_s3_id},
                {"@id": action_s3b_id},
            ],
            "hasPart": [
                {"@id": raw_v2_ds_id},
                {"@id": raw_v3_ds_id},
                *[{"@id": e["path"]} for e in entries],
            ],
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "doi_status", "value": "PENDING_MINTING"},
                {"@type": "PropertyValue", "name": "concept_doi_existing", "value": CONCEPT_DOI},
                {"@type": "PropertyValue", "name": "prior_version_doi", "value": PRIOR_V6_DOI},
                {"@type": "PropertyValue", "name": "prior_version_resource_type", "value": "Dataset"},
                {"@type": "PropertyValue", "name": "stage3_protocol_status", "value": "exploratory, post-hoc (outside locally locked protocols)"},
                {"@type": "PropertyValue", "name": "base_head_commit", "value": BASE_HEAD_COMMIT},
                {"@type": "PropertyValue", "name": "codontrace_genesis_commit", "value": CODONTRACE_GENESIS_COMMIT},
                {"@type": "PropertyValue", "name": "codontrace_genesis_license", "value": "AGPL-3.0-or-later"},
                {"@type": "PropertyValue", "name": "codontrace_genesis_concept_doi", "value": CODONTRACE_GENESIS_CONCEPT_DOI},
                {"@type": "PropertyValue", "name": "codontrace_genesis_v030b37_doi", "value": CODONTRACE_GENESIS_V030B37_DOI},
                {"@type": "PropertyValue", "name": "codontrace_genesis_v030b37_commit", "value": CODONTRACE_GENESIS_V030B37_COMMIT},
                {"@type": "PropertyValue", "name": "codontrace_genesis_v030b36_doi", "value": CODONTRACE_GENESIS_V030B36_DOI},
                {"@type": "PropertyValue", "name": "codontrace_genesis_earlier_archive_doi", "value": CODONTRACE_GENESIS_DOI},
                {"@type": "PropertyValue", "name": "codontrace_swarm_014_commit", "value": CODONTRACE_SWARM_014_COMMIT},
                {"@type": "PropertyValue", "name": "codontrace_swarm_013_commit", "value": CODONTRACE_SWARM_013_COMMIT},
                {"@type": "PropertyValue", "name": "study_plan_v1_sha256", "value": LOCKED_PROTOCOL_SHA256["STUDY_PLAN.md"]},
                {"@type": "PropertyValue", "name": "study_plan_v2_sha256", "value": LOCKED_PROTOCOL_SHA256["STUDY_PLAN_v2.md"]},
                {"@type": "PropertyValue", "name": "study_plan_v2_addendum_sha256", "value": LOCKED_PROTOCOL_SHA256["STUDY_PLAN_v2_addendum.md"]},
                {"@type": "PropertyValue", "name": "scope_disclaimer", "value": NON_REGULATORY_DISCLAIMER},
                {"@type": "PropertyValue", "name": "regulatory_status", "value": "NOT_CLINICAL_NOT_CERTIFIED"},
                {"@type": "PropertyValue", "name": "license_separation_note", "value": "Study repository and CodonTraceSwarm are MIT; codontrace-genesis dependency is AGPL-3.0-or-later."},
            ],
        },
        {
            "@id": crate_spec_id,
            "@type": "CreativeWork",
            "name": "RO-Crate Metadata Specification 1.1",
            "url": crate_spec_id,
        },
        {
            "@id": mit_license_id,
            "@type": "CreativeWork",
            "name": "MIT License",
            "identifier": "MIT",
            "url": mit_license_id,
        },
        {
            "@id": agpl_license_id,
            "@type": "CreativeWork",
            "name": "GNU Affero General Public License v3.0 or later",
            "identifier": "AGPL-3.0-or-later",
            "url": agpl_license_id,
        },
        {
            "@id": author_id,
            "@type": "Person",
            "name": AUTHOR_NAME,
            "givenName": AUTHOR_GIVEN,
            "familyName": AUTHOR_FAMILY,
            "email": AUTHOR_EMAIL,
            "affiliation": {"@type": "Organization", "name": AUTHOR_AFFILIATION},
            "identifier": AUTHOR_ORCID_URL,
        },
        {
            "@id": prior_v6_id,
            "@type": "CreativeWork",
            "name": f"{REPO_NAME} v6 (0.1.0)",
            "version": "0.1.0",
            "identifier": prior_v6_id,
            "url": prior_v6_id,
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "description": f"Prior archived v6 (0.1.0) Zenodo dataset snapshot (Concept DOI {CONCEPT_DOI}; Zenodo resource type: Dataset). Referenced via isBasedOn as a contextual predecessor rather than contained in hasPart (per RO-Crate 1.1).",
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "zenodo_resource_type", "value": "Dataset"},
            ],
        },
        {
            "@id": repo_entity_id,
            "@type": "SoftwareSourceCode",
            "name": REPO_NAME,
            "version": RELEASE_VERSION,
            "codeRepository": REPO_URL,
            "programmingLanguage": ["Python", "C++"],
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "description": f"Companion ESP32-S3 HIL benchmark repository at Source HEAD {BASE_HEAD_COMMIT} prior to release metadata commit.",
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "base_head_commit", "value": BASE_HEAD_COMMIT},
                {"@type": "PropertyValue", "name": "doi_status", "value": "PENDING_MINTING"},
            ],
        },
        {
            "@id": genesis_id,
            "@type": "SoftwareSourceCode",
            "name": "codontrace-genesis (pinned execution commit)",
            "version": CODONTRACE_GENESIS_COMMIT,
            "codeRepository": "https://github.com/Parvaz-Jamei/codontrace-genesis",
            "url": genesis_id,
            "programmingLanguage": "Python",
            "license": {"@id": agpl_license_id},
            "author": {"@id": author_id},
            "description": f"Pinned analysis and ClaimGate execution commit {CODONTRACE_GENESIS_COMMIT} (ancestor of release v0.3.0b37, tag {CODONTRACE_GENESIS_V030B37_COMMIT}, DOI {CODONTRACE_GENESIS_V030B37_DOI}, ahead_by=15/behind_by=0 with zero changes to zero_failure/line_frame/auditor/cusum).",
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "git_commit", "value": CODONTRACE_GENESIS_COMMIT},
                {"@type": "PropertyValue", "name": "included_in_release", "value": "0.3.0b37"},
                {"@type": "PropertyValue", "name": "spdx_license", "value": "AGPL-3.0-or-later"},
            ],
        },
        {
            "@id": genesis_b37_id,
            "@type": "SoftwareSourceCode",
            "name": "codontrace-genesis v0.3.0b37 software release",
            "version": "0.3.0b37",
            "identifier": genesis_b37_id,
            "url": genesis_b37_id,
            "codeRepository": "https://github.com/Parvaz-Jamei/codontrace-genesis",
            "programmingLanguage": "Python",
            "license": {"@id": agpl_license_id},
            "author": {"@id": author_id},
            "description": f"Archived v0.3.0b37 software release (tag {CODONTRACE_GENESIS_V030B37_COMMIT}, PR #171, Concept DOI {CODONTRACE_GENESIS_CONCEPT_DOI}; contains pinned execution commit {CODONTRACE_GENESIS_COMMIT} as an ancestor).",
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "git_commit", "value": CODONTRACE_GENESIS_V030B37_COMMIT},
                {"@type": "PropertyValue", "name": "spdx_license", "value": "AGPL-3.0-or-later"},
            ],
        },
        {
            "@id": genesis_b36_id,
            "@type": "SoftwareSourceCode",
            "name": "codontrace-genesis v0.3.0b36 software release (historical)",
            "version": "0.3.0b36",
            "identifier": genesis_b36_id,
            "url": genesis_b36_id,
            "codeRepository": "https://github.com/Parvaz-Jamei/codontrace-genesis",
            "programmingLanguage": "Python",
            "license": {"@id": agpl_license_id},
            "author": {"@id": author_id},
            "description": f"Historical v0.3.0b36 software release (Concept DOI {CODONTRACE_GENESIS_CONCEPT_DOI}; superseded by v0.3.0b37 {CODONTRACE_GENESIS_V030B37_DOI}).",
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "spdx_license", "value": "AGPL-3.0-or-later"},
            ],
        },
        {
            "@id": genesis_archive_id,
            "@type": "SoftwareSourceCode",
            "name": "codontrace-genesis v0.3.0b35 software archive",
            "identifier": genesis_archive_id,
            "url": genesis_archive_id,
            "codeRepository": "https://github.com/Parvaz-Jamei/codontrace-genesis",
            "license": {"@id": agpl_license_id},
            "author": {"@id": author_id},
            "description": f"Earlier v0.3.0b35 software archive DOI (Concept DOI {CODONTRACE_GENESIS_CONCEPT_DOI}; historical v0.3.0b36 is {CODONTRACE_GENESIS_V030B36_DOI}; v0.3.0b37 is {CODONTRACE_GENESIS_V030B37_DOI}); study CI pins execution commit {CODONTRACE_GENESIS_COMMIT} (now included in v0.3.0b37, tag {CODONTRACE_GENESIS_V030B37_COMMIT}).",
        },
        {
            "@id": swarm_014_id,
            "@type": "SoftwareSourceCode",
            "name": "CodonTraceSwarm 0.14.0",
            "version": "0.14.0",
            "codeRepository": "https://github.com/Parvaz-Jamei/CodonTraceSwarm",
            "url": swarm_014_id,
            "programmingLanguage": "C++",
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "description": "Guardian Board 2 firmware dependency (Stage 2, Stage 3 v1, Stage 3b v2).",
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "git_commit", "value": CODONTRACE_SWARM_014_COMMIT},
            ],
        },
        {
            "@id": swarm_013_id,
            "@type": "SoftwareSourceCode",
            "name": "CodonTraceSwarm 0.13.0",
            "version": "0.13.0",
            "codeRepository": "https://github.com/Parvaz-Jamei/CodonTraceSwarm",
            "url": swarm_013_id,
            "programmingLanguage": "C++",
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "description": "Controller Board 1 (frozen) and Stage 1 single-board firmware dependency.",
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "git_commit", "value": CODONTRACE_SWARM_013_COMMIT},
            ],
        },
        {
            "@id": fw_b1_id,
            "@type": "SoftwareApplication",
            "name": "Board 1 frozen DUT firmware binary (hil_dual_b1_v1)",
            "version": "hil_dual_b1_v1",
            "applicationCategory": "EmbeddedFirmware",
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "sha256": FIRMWARE_BIN_SHA256["board1_dut_v1"]["sha256"],
            "isBasedOn": {"@id": swarm_013_id},
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "source_path", "value": FIRMWARE_BIN_SHA256["board1_dut_v1"]["source"]},
                {"@type": "PropertyValue", "name": "board_mac", "value": FIRMWARE_BIN_SHA256["board1_dut_v1"]["mac"]},
                {"@type": "PropertyValue", "name": "firmware_binary_sha256", "value": FIRMWARE_BIN_SHA256["board1_dut_v1"]["sha256"]},
            ],
        },
        {
            "@id": fw_b2_s2_id,
            "@type": "SoftwareApplication",
            "name": "Board 2 Stage 2 Guardian firmware binary (hil_dual_b2_v1, CHANGE-ISR)",
            "version": "hil_dual_b2_v1",
            "applicationCategory": "EmbeddedFirmware",
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "sha256": FIRMWARE_BIN_SHA256["board2_guardian_stage2_v1"]["sha256"],
            "isBasedOn": {"@id": swarm_014_id},
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "source_path", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage2_v1"]["source"]},
                {"@type": "PropertyValue", "name": "board_mac", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage2_v1"]["mac"]},
                {"@type": "PropertyValue", "name": "firmware_binary_sha256", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage2_v1"]["sha256"]},
            ],
        },
        {
            "@id": fw_b2_s3_id,
            "@type": "SoftwareApplication",
            "name": "Board 2 Stage 3 v1 Guardian firmware binary (hil_dual_b2_mcpwm_v1)",
            "version": "hil_dual_b2_mcpwm_v1",
            "applicationCategory": "EmbeddedFirmware",
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "sha256": FIRMWARE_BIN_SHA256["board2_guardian_stage3_mcpwm_v1"]["sha256"],
            "isBasedOn": {"@id": swarm_014_id},
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "source_path", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage3_mcpwm_v1"]["source"]},
                {"@type": "PropertyValue", "name": "board_mac", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage3_mcpwm_v1"]["mac"]},
                {"@type": "PropertyValue", "name": "firmware_binary_sha256", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage3_mcpwm_v1"]["sha256"]},
            ],
        },
        {
            "@id": fw_b2_s3b_id,
            "@type": "SoftwareApplication",
            "name": "Board 2 Stage 3b v2 Guardian firmware binary (hil_dual_b2_mcpwm_v2)",
            "version": "hil_dual_b2_mcpwm_v2",
            "applicationCategory": "EmbeddedFirmware",
            "license": {"@id": mit_license_id},
            "author": {"@id": author_id},
            "sha256": FIRMWARE_BIN_SHA256["board2_guardian_stage3b_mcpwm_v2"]["sha256"],
            "isBasedOn": {"@id": swarm_014_id},
            "additionalProperty": [
                {"@type": "PropertyValue", "name": "source_path", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage3b_mcpwm_v2"]["source"]},
                {"@type": "PropertyValue", "name": "board_mac", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage3b_mcpwm_v2"]["mac"]},
                {"@type": "PropertyValue", "name": "firmware_binary_sha256", "value": FIRMWARE_BIN_SHA256["board2_guardian_stage3b_mcpwm_v2"]["sha256"]},
            ],
        },
        {
            "@id": raw_v2_ds_id,
            "@type": "Dataset",
            "name": "Raw v2 HIL datasets (Stage 1 single-board R1-R3 and Stage 2 dual-board)",
            "description": "Immutable BENCH_EXECUTED JSONL and JSON captures for Stage 1 (44 files, 2,348 STEP records) and Stage 2 (44 files, 2,770 STEP records).",
            "hasPart": [
                {"@id": s1_ds_id},
                {"@id": s1_r2_ds_id},
                {"@id": s1_r3_ds_id},
                {"@id": s2_ds_id},
            ],
        },
        {
            "@id": s1_ds_id,
            "@type": "Dataset",
            "name": "Stage 1 Round 1 single_board_pwm",
            "description": "13 immutable raw files (992 STEP records) on ESP32-S3 MAC fc:01:2c:d2:2d:98.",
            "hasPart": _dir_members(entries, s1_ds_id),
        },
        {
            "@id": s1_r2_ds_id,
            "@type": "Dataset",
            "name": "Stage 1 Round 2 single_board_pwm_r2",
            "description": "11 immutable raw files (556 STEP records) on ESP32-S3 MAC fc:01:2c:d2:2d:98.",
            "hasPart": _dir_members(entries, s1_r2_ds_id),
        },
        {
            "@id": s1_r3_ds_id,
            "@type": "Dataset",
            "name": "Stage 1 Round 3 single_board_pwm_r3",
            "description": "20 immutable post-extraction RTS sessions (800 STEP records) on ESP32-S3 MAC fc:01:2c:d2:2d:98.",
            "hasPart": _dir_members(entries, s1_r3_ds_id),
        },
        {
            "@id": s2_ds_id,
            "@type": "Dataset",
            "name": "Stage 2 dual_board_pwm_rc_ads1115",
            "description": "44 immutable raw files (2,770 STEP records) across DUT fc:01:2c:d2:08:44 and Guardian fc:01:2c:d2:2d:98.",
            "hasPart": _dir_members(entries, s2_ds_id),
        },
        {
            "@id": raw_v3_ds_id,
            "@type": "Dataset",
            "name": "Raw v3 HIL datasets (Stage 3 v1 and Stage 3b v2 MCPWM)",
            "description": "Immutable BENCH_EXECUTED JSON captures for dual-channel 80 MHz MCPWM capture upgrades.",
            "hasPart": [{"@id": s3_ds_id}],
        },
        {
            "@id": s3_ds_id,
            "@type": "Dataset",
            "name": "Stage 3 / 3b dual_board_mcpwm_ads1115",
            "description": "stage3_mcpwm_silicon.json (v1, 100.52 s) and stage3b_mcpwm_silicon.json (v2, 104.68 s, 504 steps + 6 CRC-16 probes).",
            "hasPart": _dir_members(entries, s3_ds_id),
        },
        {
            "@id": action_s1_id,
            "@type": "CreateAction",
            "name": "Stage 1: Single-board PWM loopback verification (Rounds 1-3)",
            "description": "44 raw files (2,348 STEP records; 40 pooled interior d=102 sessions on 1 ESP32-S3 board) analyzed with codontrace-genesis.",
            "agent": {"@id": author_id},
            "instrument": [
                {"@id": swarm_013_id},
                {"@id": genesis_id},
                *_id_refs_if_present(entry_ids, [
                    "scripts/analyze_single_board_v2.py",
                    "scripts/analyze_single_board_v2_r2.py",
                    "scripts/analyze_single_board_v2_r3.py",
                ]),
            ],
            "object": [
                *_id_refs_if_present(entry_ids, ["STUDY_PLAN_v2.md", "STUDY_PLAN_v2_addendum.md"]),
                {"@id": s1_ds_id},
                {"@id": s1_r2_ds_id},
                {"@id": s1_r3_ds_id},
            ],
            "result": _id_refs_if_present(entry_ids, [
                "analysis_v2/single_board_pwm_summary.json",
                "analysis_v2/single_board_pwm_r2_summary.json",
                "analysis_v2/single_board_pwm_r3_summary.json",
                "analysis_v2/SINGLE_BOARD_V2_BENCH_REPORT.md",
                "analysis_v2/SINGLE_BOARD_V2_R2_BENCH_REPORT.md",
                "analysis_v2/SINGLE_BOARD_V2_R3_BENCH_REPORT.md",
            ]),
        },
        {
            "@id": action_s2_id,
            "@type": "CreateAction",
            "name": "Stage 2: Dual-board RC + ADS1115 with software CHANGE-ISR capture",
            "description": "44 raw files (2,770 STEP records, 43 JSONL sessions + diagnostics JSON) across frozen Board 1 DUT and Board 2 Guardian.",
            "agent": {"@id": author_id},
            "instrument": [
                {"@id": fw_b1_id},
                {"@id": fw_b2_s2_id},
                {"@id": swarm_013_id},
                {"@id": swarm_014_id},
                {"@id": genesis_id},
                *_id_refs_if_present(entry_ids, [
                    "scripts/run_stage2_dual_board_campaign.py",
                    "scripts/analyze_stage2_dual_board.py",
                ]),
            ],
            "object": [
                *_id_refs_if_present(entry_ids, [
                    "STUDY_PLAN_v2.md",
                    "STUDY_PLAN_v2_addendum.md",
                    "STUDY_PLAN_v2_errata.md",
                ]),
                {"@id": s2_ds_id},
            ],
            "result": _id_refs_if_present(entry_ids, [
                "analysis_v2/stage2_dual_board_summary.json",
                "analysis_v2/STAGE2_DUAL_BOARD_BENCH_REPORT.md",
            ]),
        },
        {
            "@id": action_s3_id,
            "@type": "CreateAction",
            "name": "Stage 3 v1 (exploratory): Dual-channel 80 MHz MCPWM hardware capture upgrade",
            "description": "Exploratory, post-hoc (outside locally locked protocols STUDY_PLAN_v2.md and STUDY_PLAN_v2_addendum.md): initial MCPWM capture campaign (100.52 s raw JSON) documenting CAP0-before-CAP1 ISR dispatch inversion and host serialization clipping.",
            "agent": {"@id": author_id},
            "instrument": [
                {"@id": fw_b1_id},
                {"@id": fw_b2_s3_id},
                {"@id": swarm_014_id},
                *_id_refs_if_present(entry_ids, [
                    "scripts/run_stage3_mcpwm_campaign.py",
                    "scripts/analyze_stage3_mcpwm.py",
                ]),
            ],
            "object": [
                {"@id": s2_ds_id},
            ],
            "result": _id_refs_if_present(entry_ids, [
                "data/raw_v3/dual_board_mcpwm_ads1115/stage3_mcpwm_silicon.json",
                "analysis_v3/stage3_mcpwm_summary.json",
                "analysis_v3/STAGE3_MCPWM_BENCH_REPORT.md",
            ]),
        },
        {
            "@id": action_s3b_id,
            "@type": "CreateAction",
            "name": "Stage 3b v2 (exploratory): Chronological MCPWM capture and unclipped RC step response",
            "description": "Exploratory, post-hoc (outside locally locked protocols STUDY_PLAN_v2.md and STUDY_PLAN_v2_addendum.md): per-channel timestamp-merged MCPWM capture with MEASURE_RC_ON_CHANGE (104.68 s raw JSON, 504 steps + 6 CRC-16 bad-frame probes).",
            "agent": {"@id": author_id},
            "instrument": [
                {"@id": fw_b1_id},
                {"@id": fw_b2_s3b_id},
                {"@id": swarm_014_id},
                *_id_refs_if_present(entry_ids, [
                    "scripts/run_stage3b_mcpwm_campaign.py",
                    "scripts/analyze_stage3_mcpwm.py",
                ]),
            ],
            "object": [
                {"@id": s2_ds_id},
            ],
            "result": _id_refs_if_present(entry_ids, [
                "data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json",
                "analysis_v3/stage3_mcpwm_summary.json",
                "analysis_v3/STAGE3_MCPWM_BENCH_REPORT.md",
            ]),
        },
    ]

    for entry in entries:
        node_type: str | list[str]
        if entry["path"].endswith((".py", ".ino", ".h")):
            node_type = ["File", "SoftwareSourceCode"]
        else:
            node_type = "File"
        graph.append({
            "@id": entry["path"],
            "@type": node_type,
            "name": Path(entry["path"]).name,
            "contentSize": str(entry["bytes"]),
            "encodingFormat": entry["encoding_format"],
            "sha256": entry["sha256"],
        })

    # Flatten all inline Organization / PropertyValue objects into top-level @graph nodes
    # so the crate strictly satisfies RO-Crate 1.1 flat-@graph rules (e.g., ro-crate-1.1_3.3).
    extra_nodes: list[dict[str, Any]] = []
    seen_extra_ids: set[str] = set()
    org_id = "#org-independent-researcher-mashhad"

    def _slug(val: str) -> str:
        out = "".join(ch.lower() if ch.isalnum() else "-" for ch in val)
        return "-".join(part for part in out.split("-") if part) or "node"

    for node in graph:
        node_id = str(node.get("@id", "node"))
        node_slug = "root" if node_id == "./" else _slug(node_id.rsplit("/", 1)[-1].lstrip("#"))
        aff = node.get("affiliation")
        if isinstance(aff, dict) and aff.get("@type") == "Organization" and "@id" not in aff:
            if org_id not in seen_extra_ids:
                extra_nodes.append({
                    "@id": org_id,
                    "@type": "Organization",
                    "name": aff["name"],
                })
                seen_extra_ids.add(org_id)
            node["affiliation"] = {"@id": org_id}
        ap = node.get("additionalProperty")
        if isinstance(ap, list):
            flat_refs: list[dict[str, str]] = []
            for idx, pv in enumerate(ap):
                if isinstance(pv, dict) and pv.get("@type") == "PropertyValue" and "@id" not in pv:
                    pv_id = f"#prop-{node_slug}-{_slug(str(pv.get('name', idx)))}"
                    if pv_id in seen_extra_ids:
                        pv_id = f"{pv_id}-{idx}"
                    extra_nodes.append({
                        "@id": pv_id,
                        "@type": "PropertyValue",
                        "name": pv["name"],
                        "value": pv["value"],
                    })
                    seen_extra_ids.add(pv_id)
                    flat_refs.append({"@id": pv_id})
                elif isinstance(pv, dict) and "@id" in pv:
                    flat_refs.append({"@id": pv["@id"]})
            node["additionalProperty"] = flat_refs

    graph.extend(extra_nodes)

    return {
        "@context": ROCRATE_CONTEXT,
        "@graph": graph,
    }


def build_zenodo_v7_metadata(
    entries: list[dict[str, Any]],
    *,
    release_date: str = RELEASE_DATE,
) -> dict[str, Any]:
    validate_release_date(release_date)
    total_bytes = sum(e["bytes"] for e in entries)
    escaped_disclaimer = html.escape(NON_REGULATORY_DISCLAIMER, quote=False)
    description_html = (
        f"<p><strong>Scope Disclaimer:</strong> {escaped_disclaimer}</p>"
        "<p>Companion software and immutable evidence package (release v7 / version 0.2.0) "
        "for the quantitative verification of fault-free (zero-failure) claims in medical "
        "hardware-in-the-loop (HIL) testing using ClaimGate, CodonTraceSwarm, and a SHA-256 "
        "machine-auditable evidence contract, motivated by a companion retrospective audit "
        "of reporting gaps in closed-loop validation literature. It supersedes the archived "
        f"v6 (0.1.0) dataset baseline ({PRIOR_V6_DOI}; Concept DOI {CONCEPT_DOI}).</p>"
        "<p><strong>Aggregation-unit sensitivity and clean vs. faulted denominators "
        "(one-sided 95% Clopper-Pearson upper bounds, 0 observed failures):</strong> 25% of "
        "sweep steps are clean mode=0 controls. Stage 1 pooled dependent steps 0/1,600 = "
        "0.1871% (507.9x tighter than the physical board-pair level) include 400 clean "
        "mode=0 steps; faulted-only Stage 1 steps are 0/1,200 = 0.2493% (381.0x). Stage 2 "
        "non_blind dependent steps 0/1,200 = 0.2493% (381.0x) include 300 clean mode=0 "
        "steps; faulted-only Stage 2 non_blind steps are 0/900 = 0.3323% (285.9x). The "
        "independent physical board-pair level (n = 1, 0/1) remains 95.0000% (1.0x). All "
        "runs use a single same-architecture board pair (ESP32-S3-CAM N16R8; common-mode "
        "silicon defects not excluded).</p>"
        "<p><strong>Study scope and preregistration status:</strong> Stage 1 single-board PWM "
        "verification (44 raw files, 2,348 STEP records) and Stage 2 dual-board RC + ADS1115 "
        "verification with software CHANGE-ISR capture (44 raw files, 2,770 STEP records) "
        "execute under locked prospective protocols (STUDY_PLAN.md, STUDY_PLAN_v2.md, "
        "STUDY_PLAN_v2_addendum.md, unmodified). Stage 3 v1 dual-channel 80 MHz MCPWM capture "
        "(100.52 s raw JSON) and Stage 3b v2 chronological per-channel MCPWM capture with "
        "unclipped hardware-edge-anchored RC timing (104.68 s raw JSON, 504 steps plus 6 "
        "CRC-16 bad-frame probes) are <strong>exploratory, post-hoc</strong> "
        "(outside locally locked protocols STUDY_PLAN_v2.md and STUDY_PLAN_v2_addendum.md). "
        "All raw logs are immutable BENCH_EXECUTED outputs with zero Wi-Fi transport.</p>"
    )
    notes_text = (
        f"{NON_REGULATORY_DISCLAIMER} "
        f"Version {RELEASE_VERSION} (v7) Zenodo DOI is pending minting. "
        f"Concept DOI {CONCEPT_DOI} represents all versions and resolves to v6 "
        f"(0.1.0, dataset DOI {PRIOR_V6_DOI}) until v7 is published via Zenodo New version "
        "(intentional v6 Dataset -> v7 Software transition; isNewVersionOf is intentionally "
        "omitted from .zenodo.json to avoid New version validation errors). "
        "Stage 3 v1 and Stage 3b v2 are exploratory, post-hoc (outside locally locked protocols). "
        "Single same-architecture board pair (ESP32-S3-CAM N16R8; common-mode silicon defects "
        "not excluded). "
        "Licensing separation: claimgate-esp32-s3-hil and CodonTraceSwarm are MIT; "
        f"codontrace-genesis (pinned execution commit {CODONTRACE_GENESIS_COMMIT}; Concept DOI "
        f"{CODONTRACE_GENESIS_CONCEPT_DOI}; v0.3.0b37 DOI {CODONTRACE_GENESIS_V030B37_DOI} "
        f"(tag {CODONTRACE_GENESIS_V030B37_COMMIT}); historical v0.3.0b36 DOI {CODONTRACE_GENESIS_V030B36_DOI}; "
        f"earlier v0.3.0b35 software archive DOI {CODONTRACE_GENESIS_DOI}) is AGPL-3.0-or-later. "
        f"Source HEAD prior to release metadata commit: {BASE_HEAD_COMMIT}. "
        f"Pinned CodonTraceSwarm commits: 0.14.0 ({CODONTRACE_SWARM_014_COMMIT}) and "
        f"0.13.0 ({CODONTRACE_SWARM_013_COMMIT}). "
        "Locked protocol SHA-256 digests: "
        f"STUDY_PLAN.md={LOCKED_PROTOCOL_SHA256['STUDY_PLAN.md']}, "
        f"STUDY_PLAN_v2.md={LOCKED_PROTOCOL_SHA256['STUDY_PLAN_v2.md']}, "
        f"STUDY_PLAN_v2_addendum.md={LOCKED_PROTOCOL_SHA256['STUDY_PLAN_v2_addendum.md']}. "
        f"Contact: {AUTHOR_NAME} <{AUTHOR_EMAIL}>."
    )
    return {
        "schema_profile": "zenodo-inveniordm-v7-staging",
        "doi_status": "PENDING_MINTING",
        "version": RELEASE_VERSION,
        "concept_doi_existing": CONCEPT_DOI,
        "new_version_of": PRIOR_V6_DOI,
        "prior_version_resource_type": "dataset",
        "legacy_zenodo_json_ref": ".zenodo.json",
        "base_head_commit": BASE_HEAD_COMMIT,
        "scope_disclaimer": NON_REGULATORY_DISCLAIMER,
        "manifest_summary": {
            "file_count": len(entries),
            "total_bytes": total_bytes,
            "sha256sums_path": "release_v7/SHA256SUMS",
            "rocrate_path": "ro-crate-metadata.json",
        },
        "pinned_dependencies": {
            "codontrace_genesis": {
                "repository": "https://github.com/Parvaz-Jamei/codontrace-genesis",
                "commit": CODONTRACE_GENESIS_COMMIT,
                "release_commit": CODONTRACE_GENESIS_V030B37_COMMIT,
                "version": "0.3.0b37",
                "license": "AGPL-3.0-or-later",
                "concept_doi": CODONTRACE_GENESIS_CONCEPT_DOI,
                "v030b37_doi": CODONTRACE_GENESIS_V030B37_DOI,
                "v030b36_doi": CODONTRACE_GENESIS_V030B36_DOI,
                "earlier_archive_doi": CODONTRACE_GENESIS_DOI,
            },
            "codontrace_swarm_014": {
                "repository": "https://github.com/Parvaz-Jamei/CodonTraceSwarm",
                "commit": CODONTRACE_SWARM_014_COMMIT,
                "version": "0.14.0",
                "license": "MIT",
            },
            "codontrace_swarm_013": {
                "repository": "https://github.com/Parvaz-Jamei/CodonTraceSwarm",
                "commit": CODONTRACE_SWARM_013_COMMIT,
                "version": "0.13.0",
                "license": "MIT",
            },
        },
        "locked_protocol_sha256": LOCKED_PROTOCOL_SHA256,
        "firmware_binary_sha256": {
            key: val["sha256"] for key, val in FIRMWARE_BIN_SHA256.items()
        },
        "invenio_rdm_metadata": {
            "access": {
                "record": "public",
                "files": "public",
            },
            "files": {
                "enabled": True,
            },
            "metadata": {
                "resource_type": {"id": "software"},
                "title": RELEASE_TITLE,
                "publication_date": release_date,
                "version": RELEASE_VERSION,
                "creators": [
                    {
                        "person_or_org": {
                            "type": "personal",
                            "given_name": AUTHOR_GIVEN,
                            "family_name": AUTHOR_FAMILY,
                            "name": f"{AUTHOR_FAMILY}, {AUTHOR_GIVEN}",
                            "identifiers": [
                                {"scheme": "orcid", "identifier": AUTHOR_ORCID}
                            ],
                        },
                        "affiliations": [
                            {"name": AUTHOR_AFFILIATION}
                        ],
                    }
                ],
                "description": description_html,
                "rights": [{"id": "mit"}],
                "subjects": [
                    {"subject": kw}
                    for kw in RELEASE_KEYWORDS
                ],
                "related_identifiers": [
                    {
                        "identifier": PRIOR_V6_DOI,
                        "scheme": "doi",
                        "relation_type": {"id": "isnewversionof"},
                        "resource_type": {"id": "dataset"},
                    },
                    {
                        "identifier": CODONTRACE_GENESIS_V030B37_DOI,
                        "scheme": "doi",
                        "relation_type": {"id": "references"},
                        "resource_type": {"id": "software"},
                    },
                    {
                        "identifier": CODONTRACE_GENESIS_V030B36_DOI,
                        "scheme": "doi",
                        "relation_type": {"id": "references"},
                        "resource_type": {"id": "software"},
                    },
                    {
                        "identifier": CODONTRACE_GENESIS_DOI,
                        "scheme": "doi",
                        "relation_type": {"id": "references"},
                        "resource_type": {"id": "software"},
                    },
                    {
                        "identifier": f"https://github.com/Parvaz-Jamei/codontrace-genesis/tree/{CODONTRACE_GENESIS_COMMIT}",
                        "scheme": "url",
                        "relation_type": {"id": "requires"},
                        "resource_type": {"id": "software"},
                    },
                    {
                        "identifier": f"https://github.com/Parvaz-Jamei/CodonTraceSwarm/tree/{CODONTRACE_SWARM_014_COMMIT}",
                        "scheme": "url",
                        "relation_type": {"id": "requires"},
                        "resource_type": {"id": "software"},
                    },
                    {
                        "identifier": f"https://github.com/Parvaz-Jamei/CodonTraceSwarm/tree/{CODONTRACE_SWARM_013_COMMIT}",
                        "scheme": "url",
                        "relation_type": {"id": "requires"},
                        "resource_type": {"id": "software"},
                    },
                ],
                "additional_descriptions": [
                    {
                        "description": notes_text,
                        "type": {"id": "notes"},
                    }
                ],
            },
        },
    }


def build_release_checklist(
    entries: list[dict[str, Any]],
    *,
    release_date: str = RELEASE_DATE,
) -> str:
    validate_release_date(release_date)
    total_bytes = sum(e["bytes"] for e in entries)
    return f"""# Zenodo v7 (`{RELEASE_VERSION}`) Release Checklist

> **Scope Disclaimer:** {NON_REGULATORY_DISCLAIMER}

- **Repository:** `{REPO_URL}`
- **Target release version:** `{RELEASE_VERSION}` (`v7`, dated `{release_date}`)
- **Source HEAD prior to release metadata commit:** `{BASE_HEAD_COMMIT}`
- **Author:** {AUTHOR_NAME} (`{AUTHOR_AFFILIATION}`, `{AUTHOR_EMAIL}`, ORCID `{AUTHOR_ORCID}`)
- **Concept DOI (all versions):** `{CONCEPT_DOI}` (resolves to `v6` until `v7` is published)
- **Prior archived version:** `v6` (`0.1.0`, InvenioRDM resource type `Dataset`) at `{PRIOR_V6_DOI}`
- **Target `v7` resource type:** `Software` (intentional `Dataset` -> `Software` transition; see below)
- **New `v7` DOI status:** `PENDING_MINTING` (do not write a placeholder DOI string into metadata files)
- **RO-Crate 1.1 descriptor location:** `ro-crate-metadata.json` at repository/ZIP root (NOT under `release_v7/`)
- **Manifest coverage (current staging run):** `{len(entries)}` files (`{total_bytes:,}` bytes)

> **CRITICAL WARNING — DO NOT enable the native GitHub-Zenodo webhook toggle:** `v6` (`{PRIOR_V6_DOI}`, Concept DOI `{CONCEPT_DOI}`) was uploaded manually. Enabling the native GitHub-Zenodo sync creates a **disconnected duplicate Concept DOI**. Always publish `v7` via **New version** directly on `{PRIOR_V6_DOI}`, saving as a **Draft** (with **Reserve DOI**) until `main` is merged, `v{RELEASE_VERSION}` is tagged, and the manuscript/figures are finalized.

## Pre-Release Verification (Local, Offline)

1. Confirm `pyproject.toml` `project.version` is `{RELEASE_VERSION}` and matches `.zenodo.json`, `CITATION.cff`, `release_v7/ZENODO_V7_METADATA.json`, and root `ro-crate-metadata.json`.
2. Confirm repository documentation updates (`README.md`, `VERSIONS.md`, `REPRODUCING.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `docs/`) are finalized before generating the final release manifest.
3. Rebuild manifests (root docs are included by default; pass `--no-include-root-docs` only for partial dev checks) and execute the fail-closed verifier and unit test suite:
   ```bash
   python scripts/build_release_v7_manifest.py
   python scripts/verify_release_manifest.py
   ruff check --no-cache scripts/build_release_v7_manifest.py scripts/verify_release_manifest.py tests/test_release_docs_consistency.py
   pytest -q tests/test_release_docs_consistency.py
   ```
   *(Full CI in `.github/workflows/ci.yml` installs `-e ".[dev]" -c constraints.txt` plus `roc-validator` and runs `ruff`, 5 core `pytest` suites, `verify_release_manifest.py`, and `rocrate-validator validate -p ro-crate-1.1 --no-paging .`.)*
4. Confirm locked prospective protocol digests are unchanged:
   - `STUDY_PLAN.md`: `{LOCKED_PROTOCOL_SHA256['STUDY_PLAN.md']}`
   - `STUDY_PLAN_v2.md`: `{LOCKED_PROTOCOL_SHA256['STUDY_PLAN_v2.md']}`
   - `STUDY_PLAN_v2_addendum.md`: `{LOCKED_PROTOCOL_SHA256['STUDY_PLAN_v2_addendum.md']}`
   - Confirm Stage 3 v1 and Stage 3b v2 are labeled **exploratory, post-hoc (outside locally locked protocols)** in every metadata file.
5. Confirm pinned upstream commits agree across `pyproject.toml`, `.github/workflows/ci.yml`, `firmware/**/platformio.ini`, `.zenodo.json`, `CITATION.cff`, `ro-crate-metadata.json`, and `release_v7/`:
   - `codontrace-genesis` (`AGPL-3.0-or-later`): pinned execution commit `{CODONTRACE_GENESIS_COMMIT}` (Concept DOI `{CODONTRACE_GENESIS_CONCEPT_DOI}`; `v0.3.0b37` `{CODONTRACE_GENESIS_V030B37_DOI}`, tag `{CODONTRACE_GENESIS_V030B37_COMMIT}`; historical `v0.3.0b36` `{CODONTRACE_GENESIS_V030B36_DOI}`; earlier `v0.3.0b35` software archive DOI `{CODONTRACE_GENESIS_DOI}`)
   - `CodonTraceSwarm` `0.14.0` (`MIT`): `{CODONTRACE_SWARM_014_COMMIT}`
   - `CodonTraceSwarm` `0.13.0` (`MIT`): `{CODONTRACE_SWARM_013_COMMIT}`
6. Check license separation statement: `claimgate-esp32-s3-hil` and `CodonTraceSwarm` are `MIT`; `codontrace-genesis` is `AGPL-3.0-or-later`.

## Packaging (Clean Filtered Release Archive)

1. Build `{REPO_NAME}-v{RELEASE_VERSION}.zip` strictly from `release_v7/SHA256SUMS` plus root `ro-crate-metadata.json` and `release_v7/` manifests. **Do NOT use bare `git archive`** — `.gitattributes` specifies `eol=lf` normalization only and defines no `export-ignore` rules, so `git archive` bundles tracked legacy/extra files including `analysis/` and `figures_*/` that belong strictly to `v6` (`{PRIOR_V6_DOI}`).
   ```bash
   python -c "
   import hashlib, pathlib, zipfile
   root = pathlib.Path('.').resolve()
   sha_lines = (root / 'release_v7/SHA256SUMS').read_text(encoding='utf-8').splitlines()
   files = [line.split('  ', 1)[1] for line in sha_lines]
   files += [
       'ro-crate-metadata.json',
       'release_v7/SHA256SUMS',
       'release_v7/ZENODO_V7_METADATA.json',
       'release_v7/ZENODO_RELEASE_CHECKLIST.md',
   ]
   out = root / '{REPO_NAME}-v{RELEASE_VERSION}.zip'
   with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
       for rel in sorted(set(files)):
           src = root / rel
           info = zipfile.ZipInfo(rel, date_time=(2026, 12, 31, 0, 0, 0))
           info.compress_type = zipfile.ZIP_DEFLATED
           info.external_attr = 0o644 << 16
           zf.writestr(info, src.read_bytes())
   print(hashlib.sha256(out.read_bytes()).hexdigest(), out.stat().st_size, out.name)
   "
   ```
2. This strictly excludes `.git/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `firmware/**/build*/`, `*.pyc`, `*.pyo`, `*.lock`, `.journal*`, `data/sim_smoke/`, `manuscript/`, `.gitignore`, `.gitkeep`, legacy `analysis/`, legacy `figures_*/`, local environment files, tokens, and credentials.
3. Verify `ro-crate-metadata.json` sits at ZIP root (required by RO-Crate 1.1 so `./` and relative `@id`s resolve cleanly) and confirm extracted contents match `release_v7/SHA256SUMS`:
   ```bash
   sha256sum -c release_v7/SHA256SUMS
   ```

## Zenodo "New Version" Upload & Minting

1. **Do NOT use the GitHub-Zenodo webhook.** Open the existing `v6` (`0.1.0`) record for `{PRIOR_V6_DOI}` (Concept DOI `{CONCEPT_DOI}`) on Zenodo and click **New version**.
2. Upload `{REPO_NAME}-v{RELEASE_VERSION}.zip` alongside `release_v7/SHA256SUMS` and root `ro-crate-metadata.json`, using `release_v7/ZENODO_V7_METADATA.json` as the InvenioRDM field reference (note: `.zenodo.json` intentionally omits `isNewVersionOf` to avoid Zenodo `400` validation errors on **New version**).
3. **Intentional resource-type transition (`Dataset` -> `Software`):** `v6` (`{PRIOR_V6_DOI}`) was archived as InvenioRDM resource type `Dataset` (raw bare-wire capture bundle). `v7` (`{RELEASE_VERSION}`) packages the full ClaimGate verification harness, firmware, tests, and immutable evidence contract, so its resource type is intentionally set to `Software` while referencing `v6` as `dataset`.
4. Save as a **Draft** and click **Reserve DOI** first. Verify all rendered draft fields before clicking **Publish** (do NOT publish until `feat/consume-extracted-libs` is merged to `main`, `v{RELEASE_VERSION}` is tagged, and the manuscript/figures are finalized):
   - Title matches `.zenodo.json` (`{RELEASE_TITLE}`)
   - Version is `{RELEASE_VERSION}`
   - Publication date is `{release_date}`
   - Resource type is `Software`
   - License is `mit` (`MIT`; note `codontrace-genesis` is `AGPL-3.0-or-later` in Notes)
   - Creator is `Jamei, Parvaz` with affiliation `{AUTHOR_AFFILIATION}` and ORCID `{AUTHOR_ORCID}`
   - Linked under existing Concept DOI `{CONCEPT_DOI}` (same version stream as `{PRIOR_V6_DOI}`)
   - Description and Notes display the full non-regulatory disclaimer, clean vs. faulted CP95 aggregation-unit bounds (`0/1,600`, `0/1,200`, `0/900`, `0/1`), and exploratory/post-hoc (outside locally locked protocols) label for Stage 3 v1 / 3b v2
5. Publish only after final human review of the draft preview. Record the minted `<NEW_V7_DOI>` and confirm Concept DOI remains `{CONCEPT_DOI}`.

## Post-Mint Metadata Updates

1. Update `CITATION.cff` with the minted `<NEW_V7_DOI>` as the release DOI and place **both** Concept DOI `{CONCEPT_DOI}` and minted `<NEW_V7_DOI>` in top-level `identifiers[]`, while keeping `{PRIOR_V6_DOI}` strictly under `references[]` with `type: data` (per CFF 1.2.0 `definitions.reference.properties.type`) as the superseded `v6` (`0.1.0`) dataset archive (never under top-level `identifiers[]`).
2. Update `README.md`, `VERSIONS.md`, and the release metadata constants inside `scripts/build_release_v7_manifest.py` (do **not** hand-edit generated `release_v7/ZENODO_V7_METADATA.json` or root `ro-crate-metadata.json` right before regenerating, or regeneration will overwrite them) to record `doi_status: "MINTED"`, `<NEW_V7_DOI>`, Concept DOI `{CONCEPT_DOI}`, and root `./` `identifier: "https://doi.org/<NEW_V7_DOI>"` while preserving `isBasedOn` -> `{PRIOR_V6_DOI}`.
3. Update `scripts/verify_release_manifest.py` (and `tests/test_release_docs_consistency.py`) to expect the minted DOI and `doi_status: "MINTED"`.
4. Re-run `python scripts/build_release_v7_manifest.py`, then run `python scripts/verify_release_manifest.py` and the full CI `ruff`/`pytest` commands.
5. Note: never overwrite archived `data/raw_v2/`, `data/raw_v3/`, `release_v6/`, or locked `STUDY_PLAN*.md` files.

## Final Independent Verification

1. Resolve `https://doi.org/<NEW_V7_DOI>` and `https://doi.org/{CONCEPT_DOI}`; verify landing page title, version, creator affiliation/ORCID, license, and downloadable files.
2. Download the published zip from Zenodo into a clean directory, verify `ro-crate-metadata.json` sits at ZIP root, verify `release_v7/SHA256SUMS` matches 100%, and re-run `python scripts/verify_release_manifest.py`.
3. Verify `{PRIOR_V6_DOI}` still resolves unchanged to `v6` (`0.1.0`).
"""


def _rel_or_abs_posix(path: Path, repo_root: Path) -> str:
    resolved = path.resolve()
    root_resolved = repo_root.resolve()
    if resolved.is_relative_to(root_resolved):
        return resolved.relative_to(root_resolved).as_posix()
    return path.name


def generate_release_v7_bundle(
    *,
    repo_root: Path = REPO_ROOT,
    out_dir: Path = DEFAULT_OUT_DIR,
    rocrate_path: Path | None = None,
    include_root_docs: bool = True,
    release_date: str = RELEASE_DATE,
) -> dict[str, Any]:
    validated_date = validate_release_date(release_date)
    entries = collect_manifest_files(repo_root, include_root_docs=include_root_docs)
    out_dir.mkdir(parents=True, exist_ok=True)
    target_rocrate = rocrate_path if rocrate_path is not None else (repo_root / "ro-crate-metadata.json")
    target_rocrate.parent.mkdir(parents=True, exist_ok=True)

    sha_path = out_dir / "SHA256SUMS"
    zenodo_path = out_dir / "ZENODO_V7_METADATA.json"
    checklist_path = out_dir / "ZENODO_RELEASE_CHECKLIST.md"

    write_lf_text(sha_path, build_sha256sums_text(entries))
    write_lf_text(
        target_rocrate,
        json.dumps(build_rocrate_metadata(entries, release_date=validated_date), indent=2) + "\n",
    )
    write_lf_text(
        zenodo_path,
        json.dumps(build_zenodo_v7_metadata(entries, release_date=validated_date), indent=2) + "\n",
    )
    write_lf_text(
        checklist_path,
        build_release_checklist(entries, release_date=validated_date),
    )

    return {
        "out_dir": str(out_dir),
        "rocrate_path": str(target_rocrate),
        "file_count": len(entries),
        "total_bytes": sum(e["bytes"] for e in entries),
        "outputs": [
            _rel_or_abs_posix(sha_path, repo_root),
            _rel_or_abs_posix(zenodo_path, repo_root),
            _rel_or_abs_posix(checklist_path, repo_root),
            _rel_or_abs_posix(target_rocrate, repo_root),
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build deterministic v7 (0.2.0) Zenodo, RO-Crate 1.1, and SHA256SUMS manifests."
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--rocrate-out", type=Path, default=None)
    parser.add_argument(
        "--include-root-docs",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Include W2 root markdown docs and docs/ (default: enabled).",
    )
    parser.add_argument("--release-date", default=RELEASE_DATE)
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    out_dir = args.out_dir.resolve()
    rocrate_path = args.rocrate_out.resolve() if args.rocrate_out is not None else (repo_root / "ro-crate-metadata.json")
    summary = generate_release_v7_bundle(
        repo_root=repo_root,
        out_dir=out_dir,
        rocrate_path=rocrate_path,
        include_root_docs=args.include_root_docs,
        release_date=args.release_date,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
