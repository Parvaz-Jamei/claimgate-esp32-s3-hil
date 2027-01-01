"""Fail-closed validator for v7 (0.2.0) Zenodo, CFF 1.2.0, RO-Crate 1.1, and SHA256SUMS.

Checks:
  1. Pure LF line endings across release metadata, scripts, and tests.
  2. Absence of prohibited attribution/automation phrases.
  3. Presence of explicit non-regulatory disclaimer tokens.
  4. Valid .zenodo.json legacy schema fields (lowercase license "mit", schemes,
     controlled relation vocabulary, affiliation, ORCID, pinned commits, no
     isNewVersionOf in .zenodo.json).
  5. Valid CITATION.cff 1.2.0 schema fields (strict PyYAML parse required),
     pending DOI discipline, Concept DOI 10.5281/zenodo.25585553, superseded
     v6 dataset DOI under references[] only (type: data per CFF 1.2.0).
  6. Valid release_v7/ZENODO_V7_METADATA.json InvenioRDM metadata envelope.
  7. No fabricated DOIs across metadata, manifest builder, and repo docs.
  8. Valid repo-root ro-crate-metadata.json (RO-Crate 1.1 JSON-LD with
     schema.org/sha256 context, no stale copy under release_v7/), zero
     dangling @id references, SoftwareApplication firmware nodes, Dataset v6
     predecessor, exploratory Stage 3/3b labels, and safe on-disk parity.
  9. 100% SHA256SUMS integrity, path-traversal/symlink rejection, complete
     directory and root-doc coverage, exact parity with RO-Crate File nodes,
     no ro-crate-metadata.json self-hash, and locked protocol digests.
 10. Version parity across pyproject.toml and all release metadata, pinned
     commit SHA consistency across pyproject.toml, CI workflow, and PlatformIO
     configs, plus firmware SHA-256 parity.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import re
import tomllib
from pathlib import Path, PureWindowsPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

CONCEPT_DOI = "10.5281/zenodo.25585553"
PRIOR_V6_DOI = "10.5281/zenodo.25585554"
CODONTRACE_GENESIS_CONCEPT_DOI = "10.5281/zenodo.20336664"
CODONTRACE_GENESIS_V030B37_DOI = "10.5281/zenodo.25818985"
CODONTRACE_GENESIS_V030B36_DOI = "10.5281/zenodo.25490517"
CODONTRACE_GENESIS_DOI = "10.5281/zenodo.25433064"
ARCHIVE_SELF_DOIS = frozenset({CONCEPT_DOI, PRIOR_V6_DOI})
EXTERNAL_REFERENCE_DOIS = frozenset({
    CODONTRACE_GENESIS_CONCEPT_DOI,
    CODONTRACE_GENESIS_V030B37_DOI,
    CODONTRACE_GENESIS_V030B36_DOI,
    CODONTRACE_GENESIS_DOI,
})
ALLOWED_DOIS = ARCHIVE_SELF_DOIS | EXTERNAL_REFERENCE_DOIS

EXPECTED_TITLE = (
    "claimgate-esp32-s3-hil v7: Non-clinical ESP32-S3 hardware-in-the-loop "
    "evidence auditing of zero-failure claims (ClaimGate + CodonTraceSwarm)"
)
EXPECTED_VERSION = "0.2.0"
EXPECTED_AFFILIATION = "Independent Researcher, Mashhad, Iran"
EXPECTED_ORCID = "0009-0002-9980-270X"
EXPECTED_ORCID_URL = f"https://orcid.org/{EXPECTED_ORCID}"
EXPECTED_EMAIL = "parvaz.nic@gmail.com"
EXPECTED_GENESIS_COMMIT = "66fe4585e96467639553e1819cceb35d64dedbdf"
EXPECTED_SWARM_014_COMMIT = "50f2d860f0e40da880b49d7bb7639e069d68b219"
EXPECTED_SWARM_013_COMMIT = "b1cd7dde492ac2a53a9c9bb42c33007b394e5551"

REQUIRED_NEW_KEYWORDS = (
    "evidence-auditing",
    "zero-failure-claims",
    "aggregation-unit",
    "clopper-pearson",
)

REQUIRED_THESIS_TOKENS = (
    "0.1871%",
    "507.9",
    "0.2493%",
    "381.0",
    "0/900",
    "0.3323%",
    "285.9",
    "95.0000%",
    "clean mode=0",
    "exploratory",
    "post-hoc",
    "outside locally locked protocols",
)

EXPECTED_ROCRATE_CONTEXT: list[str | dict[str, str]] = [
    "https://w3id.org/ro/crate/1.1/context",
    {"sha256": "https://schema.org/sha256"},
]

ZENODO_RELATION_VOCAB = frozenset({
    "isCitedBy",
    "cites",
    "isSupplementTo",
    "isSupplementedBy",
    "isContinuedBy",
    "continues",
    "isDescribedBy",
    "describes",
    "hasMetadata",
    "isMetadataFor",
    "isNewVersionOf",
    "isPreviousVersionOf",
    "isPartOf",
    "hasPart",
    "isReferencedBy",
    "references",
    "isDocumentedBy",
    "documents",
    "isCompiledBy",
    "compiles",
    "isVariantFormOf",
    "isOriginalFormOf",
    "isIdenticalTo",
    "isAlternateIdentifier",
    "isReviewedBy",
    "reviews",
    "isDerivedFrom",
    "isSourceOf",
    "requires",
    "isRequiredBy",
    "isObsoletedBy",
    "obsoletes",
})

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

W2_DOC_PATHS: tuple[str, ...] = (
    "README.md",
    "VERSIONS.md",
    "REPRODUCING.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "docs/ARCHITECTURE.md",
    "docs/DATA_DICTIONARY.md",
    "docs/DOI_AND_PROVENANCE.md",
    "docs/HARDWARE_SETUP.md",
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

# Official CFF 1.2.0 definitions.reference.properties.type enum (note: "data", not "dataset").
CFF_120_REFERENCE_TYPES = frozenset({
    "art", "article", "audiovisual", "bill", "blog", "book", "catalogue",
    "conference-paper", "conference", "data", "database", "dictionary",
    "edited-work", "encyclopedia", "film-broadcast", "generic",
    "government-document", "grant", "hearing", "historical-work",
    "legal-case", "legal-rule", "magazine-article", "manual", "map",
    "multimedia", "music", "newspaper-article", "pamphlet", "patent",
    "personal-communication", "proceedings", "report", "serial", "slides",
    "software-code", "software-container", "software-executable",
    "software-virtual-machine", "software", "sound-recording", "standard",
    "statute", "thesis", "unpublished", "video", "website",
})

LOCKED_PROTOCOL_SHA256: dict[str, str] = {
    "STUDY_PLAN.md": "66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a",
    "STUDY_PLAN_v2.md": "541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3",
    "STUDY_PLAN_v2_addendum.md": "d0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f",
}

EXPECTED_FW_SHA256_PREFIXES = (
    "87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b",
    "ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911",
    "8897b04c4e8c0abe0a42bffad489bac3b47786fe8292d1ba59f009bb2f3b50b0",
    "5c8488bcae5990fa7035dacab8b1e95c76e558705db5f64a8e453263287b6616",
)

REQUIRED_DISCLAIMER_TOKENS = (
    "engineering methodology research only",
    "not clinical validation",
    "fda/ce",
    "iec 62304",
    "60601-1-10",
    "asme v&v 40",
)

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'`<>()\[\],;]+")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Constructed dynamically to avoid self-matching prohibited-term scans.
_BANNED_PARTS: tuple[tuple[str, ...], ...] = (
    ("co-", "authored", "-by"),
    ("chat", "gpt"),
    ("open", "ai"),
    ("clau", "de"),
    ("anthr", "opic"),
    ("gem", "ini"),
    ("copi", "lot"),
    ("cur", "sor"),
    ("llm-", "generated"),
    ("ai-", "generated"),
    ("generated by ", "ai"),
    ("auto-generated ", "by"),
)
BANNED_REGEX = re.compile(
    "|".join(re.escape("".join(parts)) for parts in _BANNED_PARTS),
    re.IGNORECASE,
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def _validate_safe_rel_path(
    rel_str: str,
    repo_root: Path,
    resolved_root: Path,
) -> tuple[Path | None, str | None]:
    if not rel_str or "\x00" in rel_str:
        return None, "empty_or_null"
    if "\\" in rel_str or "://" in rel_str or rel_str.startswith("/"):
        return None, "absolute_or_bad_separator"
    if PureWindowsPath(rel_str).drive or ":" in rel_str:
        return None, "windows_drive_prefix"
    segments = rel_str.split("/")
    if any(seg in ("", ".", "..") or seg.endswith((".", " ")) for seg in segments):
        return None, "traversal_or_empty_segment"

    current = repo_root
    for seg in segments:
        current = current / seg
        if current.is_symlink():
            return None, "symlink_not_allowed"

    if not current.resolve().is_relative_to(resolved_root):
        return None, "escapes_repo_root"
    return current, None


def _check_lf_only(path: Path, label: str, errors: list[str]) -> None:
    raw = path.read_bytes()
    if b"\r" in raw:
        errors.append(f"line_endings:{label}:contains_cr")


def _check_no_banned_terms(text: str, label: str, errors: list[str]) -> None:
    match = BANNED_REGEX.search(text)
    if match:
        errors.append(f"banned_term:{label}:matched={match.group(0)!r}")


def _check_disclaimer(text: str, label: str, errors: list[str]) -> None:
    lowered = html.unescape(text).lower()
    for token in REQUIRED_DISCLAIMER_TOKENS:
        if token not in lowered:
            errors.append(f"disclaimer_missing:{label}:missing={token!r}")


def _check_thesis_tokens(text: str, label: str, errors: list[str]) -> None:
    lowered = html.unescape(text).lower()
    for token in REQUIRED_THESIS_TOKENS:
        if token not in lowered:
            errors.append(f"thesis_token_missing:{label}:missing={token!r}")


def _check_required_keywords(keywords: Any, label: str, errors: list[str]) -> None:
    if not isinstance(keywords, list):
        errors.append(f"keywords_not_list:{label}")
        return
    present = {str(k) for k in keywords}
    for req in REQUIRED_NEW_KEYWORDS:
        if req not in present:
            errors.append(f"keyword_missing:{label}:{req}")


def _check_no_fabricated_dois(text: str, label: str, errors: list[str]) -> None:
    for raw in DOI_RE.findall(text):
        cleaned = raw.rstrip(".,;:)]}>`")
        if cleaned not in ALLOWED_DOIS:
            errors.append(f"unexpected_doi:{label}:{cleaned}")


def _collect_id_refs(obj: Any, refs: list[str]) -> None:
    if isinstance(obj, dict):
        if list(obj.keys()) == ["@id"] and isinstance(obj["@id"], str):
            refs.append(obj["@id"])
            return
        for val in obj.values():
            _collect_id_refs(val, refs)
    elif isinstance(obj, list):
        for item in obj:
            _collect_id_refs(item, refs)


def _load_cff(path: Path, errors: list[str]) -> dict[str, Any] | None:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError("PyYAML is required for strict CFF 1.2.0 validation") from exc

    text = path.read_text(encoding="utf-8")
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:  # pragma: no cover - defensive
        errors.append(f"cff_yaml_parse:{exc}")
        return None
    if not isinstance(loaded, dict):
        errors.append("cff_yaml_root:not_a_mapping")
        return None
    return loaded


def _verify_zenodo_json(path: Path, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        errors.append("missing:.zenodo.json")
        return None
    _check_lf_only(path, ".zenodo.json", errors)
    text = path.read_text(encoding="utf-8")
    _check_no_banned_terms(text, ".zenodo.json", errors)
    _check_no_fabricated_dois(text, ".zenodo.json", errors)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f"json_invalid:.zenodo.json:{exc}")
        return None

    required = (
        "title",
        "upload_type",
        "description",
        "creators",
        "access_right",
        "license",
        "keywords",
        "related_identifiers",
        "version",
        "notes",
        "publication_date",
    )
    for key in required:
        if key not in data or not data[key]:
            errors.append(f"zenodo_missing_field:{key}")

    if data.get("title") != EXPECTED_TITLE:
        errors.append(f"zenodo_title_mismatch:{data.get('title')}")
    if data.get("upload_type") != "software":
        errors.append(f"zenodo_upload_type:{data.get('upload_type')}")
    if data.get("access_right") != "open":
        errors.append(f"zenodo_access_right:{data.get('access_right')}")
    if data.get("license") != "mit":
        errors.append(f"zenodo_license:{data.get('license')}")
    if data.get("version") != EXPECTED_VERSION:
        errors.append(f"zenodo_version:{data.get('version')}")
    pub_date = str(data.get("publication_date", ""))
    if not ISO_DATE_RE.match(pub_date):
        errors.append(f"zenodo_publication_date:{pub_date}")

    creators = data.get("creators", [])
    if not isinstance(creators, list) or not any(
        isinstance(c, dict)
        and c.get("name") == "Jamei, Parvaz"
        and c.get("affiliation") == EXPECTED_AFFILIATION
        and c.get("orcid") == EXPECTED_ORCID
        for c in creators
    ):
        errors.append("zenodo_creator_orcid_or_affiliation_mismatch")

    _check_required_keywords(data.get("keywords"), ".zenodo.json", errors)

    rel_ids = data.get("related_identifiers", [])
    if not isinstance(rel_ids, list):
        errors.append("zenodo_related_identifiers_not_list")
        rel_ids = []
    for idx, rel in enumerate(rel_ids):
        if not isinstance(rel, dict):
            errors.append(f"zenodo_related_identifier_not_object:{idx}")
            continue
        relation = rel.get("relation")
        if relation not in ZENODO_RELATION_VOCAB:
            errors.append(f"zenodo_invalid_relation:{idx}:{relation}")
        if relation == "isNewVersionOf":
            errors.append("zenodo_must_not_contain_isNewVersionOf")
        scheme = rel.get("scheme")
        ident = str(rel.get("identifier", ""))
        if scheme not in ("doi", "url"):
            errors.append(f"zenodo_missing_or_invalid_scheme:{idx}:{scheme}")
        elif (
            (scheme == "doi" and not ident.startswith("10."))
            or (scheme == "url" and not ident.startswith(("http://", "https://")))
        ):
            errors.append(f"zenodo_scheme_mismatch:{idx}:{ident}")

    if not any(
        r.get("identifier") == CODONTRACE_GENESIS_DOI
        and r.get("scheme") == "doi"
        and r.get("relation") == "references"
        for r in rel_ids
        if isinstance(r, dict)
    ):
        errors.append("zenodo_missing_genesis_archive_reference")
    if CONCEPT_DOI not in str(data.get("notes", "")):
        errors.append("zenodo_missing_concept_doi_in_notes")
    for expected_commit in (
        EXPECTED_GENESIS_COMMIT,
        EXPECTED_SWARM_014_COMMIT,
        EXPECTED_SWARM_013_COMMIT,
    ):
        if expected_commit not in text:
            errors.append(f"zenodo_missing_commit:{expected_commit}")

    _check_disclaimer(str(data.get("description", "")), ".zenodo.json:description", errors)
    _check_disclaimer(str(data.get("notes", "")), ".zenodo.json:notes", errors)
    _check_thesis_tokens(str(data.get("description", "")), ".zenodo.json:description", errors)
    return data


def _verify_citation_cff(path: Path, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        errors.append("missing:CITATION.cff")
        return None
    _check_lf_only(path, "CITATION.cff", errors)
    text = path.read_text(encoding="utf-8")
    _check_no_banned_terms(text, "CITATION.cff", errors)
    _check_no_fabricated_dois(text, "CITATION.cff", errors)

    cff = _load_cff(path, errors)
    if cff is None:
        return None

    if cff.get("title") != EXPECTED_TITLE:
        errors.append(f"cff_title_mismatch:{cff.get('title')}")
    if str(cff.get("cff-version")) != "1.2.0":
        errors.append(f"cff_version:{cff.get('cff-version')}")
    if cff.get("type") != "software":
        errors.append(f"cff_type:{cff.get('type')}")
    if str(cff.get("version")) != EXPECTED_VERSION:
        errors.append(f"cff_software_version:{cff.get('version')}")
    if cff.get("license") != "MIT":
        errors.append(f"cff_license:{cff.get('license')}")
    if not ISO_DATE_RE.match(str(cff.get("date-released", ""))):
        errors.append(f"cff_date_released:{cff.get('date-released')}")
    if cff.get("doi"):
        errors.append(f"cff_top_level_doi_premature:{cff['doi']}")
    if CONCEPT_DOI not in str(cff.get("message", "")):
        errors.append("cff_missing_concept_doi_in_message")
    if CONCEPT_DOI not in str(cff.get("abstract", "")):
        errors.append("cff_missing_concept_doi_in_abstract")

    _check_disclaimer(str(cff.get("abstract", "")), "CITATION.cff:abstract", errors)
    _check_thesis_tokens(str(cff.get("abstract", "")), "CITATION.cff:abstract", errors)
    _check_required_keywords(cff.get("keywords"), "CITATION.cff", errors)

    authors = cff.get("authors")
    if not isinstance(authors, list) or not any(
        isinstance(a, dict)
        and a.get("family-names") == "Jamei"
        and a.get("given-names") == "Parvaz"
        and a.get("email") == EXPECTED_EMAIL
        and a.get("affiliation") == EXPECTED_AFFILIATION
        and a.get("orcid") == EXPECTED_ORCID_URL
        for a in authors
    ):
        errors.append("cff_author_orcid_email_or_affiliation_mismatch")

    identifiers = cff.get("identifiers")
    if isinstance(identifiers, list) and any(
        isinstance(i, dict)
        and i.get("type") == "doi"
        and i.get("value") in (PRIOR_V6_DOI, CONCEPT_DOI)
        for i in identifiers
    ):
        errors.append("cff_v6_or_concept_doi_must_not_be_in_top_level_identifiers")

    references = cff.get("references")
    if not isinstance(references, list):
        errors.append("cff_references_missing")
        references = []
    for ref in references:
        if isinstance(ref, dict):
            ref_type = ref.get("type")
            if ref_type not in CFF_120_REFERENCE_TYPES:
                errors.append(f"cff_invalid_reference_type:{ref_type}")
    has_v6_ref = any(
        isinstance(r, dict)
        and r.get("type") == "data"
        and r.get("doi") == PRIOR_V6_DOI
        and str(r.get("version")) == "0.1.0"
        and r.get("license") == "MIT"
        and "v6" in str(r.get("title", "")).lower()
        for r in references
    )
    has_genesis = any(
        isinstance(r, dict)
        and r.get("title") == "CodonTrace Genesis"
        and r.get("license") == "AGPL-3.0-or-later"
        and r.get("commit") == EXPECTED_GENESIS_COMMIT
        for r in references
    )
    has_swarm_014 = any(
        isinstance(r, dict)
        and r.get("title") == "CodonTraceSwarm"
        and str(r.get("version")) == "0.14.0"
        and r.get("license") == "MIT"
        and r.get("commit") == EXPECTED_SWARM_014_COMMIT
        for r in references
    )
    has_swarm_013 = any(
        isinstance(r, dict)
        and r.get("title") == "CodonTraceSwarm"
        and str(r.get("version")) == "0.13.0"
        and r.get("license") == "MIT"
        and r.get("commit") == EXPECTED_SWARM_013_COMMIT
        for r in references
    )
    if not has_v6_ref:
        errors.append("cff_missing_v6_reference")
    if not has_genesis:
        errors.append("cff_missing_genesis_reference_or_agpl_license")
    if not has_swarm_014:
        errors.append("cff_missing_swarm_014_reference")
    if not has_swarm_013:
        errors.append("cff_missing_swarm_013_reference")
    return cff


def _verify_zenodo_v7_envelope(path: Path, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        errors.append("missing:release_v7/ZENODO_V7_METADATA.json")
        return None
    _check_lf_only(path, "release_v7/ZENODO_V7_METADATA.json", errors)
    text = path.read_text(encoding="utf-8")
    _check_no_banned_terms(text, "release_v7/ZENODO_V7_METADATA.json", errors)
    _check_no_fabricated_dois(text, "release_v7/ZENODO_V7_METADATA.json", errors)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f"json_invalid:ZENODO_V7_METADATA.json:{exc}")
        return None

    if data.get("doi_status") != "PENDING_MINTING":
        errors.append(f"zenodo_v7_doi_status:{data.get('doi_status')}")
    if data.get("concept_doi_existing") != CONCEPT_DOI:
        errors.append(f"zenodo_v7_concept_doi:{data.get('concept_doi_existing')}")
    if data.get("new_version_of") != PRIOR_V6_DOI:
        errors.append(f"zenodo_v7_new_version_of:{data.get('new_version_of')}")
    if data.get("prior_version_resource_type") != "dataset":
        errors.append(f"zenodo_v7_prior_resource_type:{data.get('prior_version_resource_type')}")
    if data.get("version") != EXPECTED_VERSION:
        errors.append(f"zenodo_v7_version:{data.get('version')}")
    if data.get("manifest_summary", {}).get("rocrate_path") != "ro-crate-metadata.json":
        errors.append("zenodo_v7_rocrate_path_must_be_root")
    _check_disclaimer(str(data.get("scope_disclaimer", "")), "ZENODO_V7_METADATA.json", errors)

    rdm = data.get("invenio_rdm_metadata", {}).get("metadata", {})
    if rdm.get("title") != EXPECTED_TITLE:
        errors.append(f"zenodo_v7_rdm_title_mismatch:{rdm.get('title')}")
    _check_disclaimer(str(rdm.get("description", "")), "ZENODO_V7_METADATA.json:description", errors)
    _check_thesis_tokens(str(rdm.get("description", "")), "ZENODO_V7_METADATA.json:description", errors)
    if rdm.get("resource_type", {}).get("id") != "software":
        errors.append("zenodo_v7_rdm_resource_type_invalid")
    creators = rdm.get("creators", [])
    if not isinstance(creators, list) or not any(
        isinstance(c, dict)
        and c.get("affiliations") == [{"name": EXPECTED_AFFILIATION}]
        for c in creators
    ):
        errors.append("zenodo_v7_rdm_affiliation_mismatch")
    subjects = rdm.get("subjects", [])
    _check_required_keywords(
        [s.get("subject") for s in subjects if isinstance(s, dict)]
        if isinstance(subjects, list)
        else None,
        "ZENODO_V7_METADATA.json",
        errors,
    )
    rights = rdm.get("rights", [])
    if not isinstance(rights, list) or not any(
        isinstance(r, dict) and r.get("id") == "mit" for r in rights
    ):
        errors.append("zenodo_v7_rdm_rights_missing_mit")
    rel_ids = rdm.get("related_identifiers", [])
    if not isinstance(rel_ids, list) or not any(
        isinstance(r, dict)
        and r.get("identifier") == PRIOR_V6_DOI
        and r.get("scheme") == "doi"
        and r.get("relation_type", {}).get("id") == "isnewversionof"
        and r.get("resource_type", {}).get("id") == "dataset"
        for r in rel_ids
    ):
        errors.append("zenodo_v7_rdm_missing_isnewversionof_dataset")
    for fw_sha in EXPECTED_FW_SHA256_PREFIXES:
        if fw_sha not in text:
            errors.append(f"zenodo_v7_missing_fw_sha:{fw_sha}")
    return data


def _verify_rocrate(
    repo_root: Path,
    resolved_root: Path,
    path: Path,
    errors: list[str],
) -> tuple[dict[str, Any] | None, set[str]]:
    file_ids: set[str] = set()
    if (repo_root / "release_v7" / "ro-crate-metadata.json").exists():
        errors.append("rocrate_stale_copy_in_release_v7")
    if not path.is_file():
        errors.append("missing:ro-crate-metadata.json")
        return None, file_ids
    _check_lf_only(path, "ro-crate-metadata.json", errors)
    text = path.read_text(encoding="utf-8")
    _check_no_banned_terms(text, "ro-crate-metadata.json", errors)
    _check_no_fabricated_dois(text, "ro-crate-metadata.json", errors)
    try:
        crate = json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f"json_invalid:ro-crate-metadata.json:{exc}")
        return None, file_ids

    if crate.get("@context") != EXPECTED_ROCRATE_CONTEXT:
        errors.append(f"rocrate_context:{crate.get('@context')}")

    graph = crate.get("@graph")
    if not isinstance(graph, list) or not graph:
        errors.append("rocrate_graph_missing_or_empty")
        return crate, file_ids

    by_id: dict[str, dict[str, Any]] = {}
    for idx, node in enumerate(graph):
        if not isinstance(node, dict):
            errors.append(f"rocrate_node_not_object:{idx}")
            continue
        node_id = node.get("@id")
        node_type = node.get("@type")
        if not isinstance(node_id, str) or not node_id:
            errors.append(f"rocrate_missing_id:{idx}")
            continue
        if not node_type:
            errors.append(f"rocrate_missing_type:{node_id}")
        if node_id in by_id:
            errors.append(f"rocrate_duplicate_id:{node_id}")
            continue
        by_id[node_id] = node

    descriptor = by_id.get("ro-crate-metadata.json")
    if descriptor is None:
        errors.append("rocrate_missing_descriptor")
    else:
        if descriptor.get("@type") != "CreativeWork":
            errors.append(f"rocrate_descriptor_type:{descriptor.get('@type')}")
        if descriptor.get("about") != {"@id": "./"}:
            errors.append("rocrate_descriptor_about_mismatch")
        if descriptor.get("conformsTo") != {"@id": "https://w3id.org/ro/crate/1.1"}:
            errors.append("rocrate_descriptor_conformsTo_mismatch")

    root = by_id.get("./")
    if root is None:
        errors.append("rocrate_missing_root_dataset")
    else:
        root_types = root.get("@type")
        has_dataset = root_types == "Dataset" or (
            isinstance(root_types, list) and "Dataset" in root_types
        )
        if not has_dataset:
            errors.append("rocrate_root_not_dataset")
        if root.get("identifier") is not None:
            errors.append(f"rocrate_root_identifier_premature:{root.get('identifier')}")
        if root.get("version") != EXPECTED_VERSION:
            errors.append(f"rocrate_root_version:{root.get('version')}")
        pub_date = str(root.get("datePublished", ""))
        if not ISO_DATE_RE.match(pub_date):
            errors.append(f"rocrate_root_date_published_invalid:{pub_date}")
        else:
            try:
                datetime.date.fromisoformat(pub_date)
            except ValueError:
                errors.append(f"rocrate_root_date_published_invalid:{pub_date}")
        if root.get("license") != {"@id": "https://opensource.org/licenses/MIT"}:
            errors.append(f"rocrate_root_license_mismatch:{root.get('license')}")
        if root.get("author") != {"@id": EXPECTED_ORCID_URL}:
            errors.append(f"rocrate_root_author_mismatch:{root.get('author')}")
        if root.get("isBasedOn") != {"@id": f"https://doi.org/{PRIOR_V6_DOI}"}:
            errors.append(f"rocrate_root_isbasedon_mismatch:{root.get('isBasedOn')}")
        _check_disclaimer(str(root.get("description", "")), "ro-crate-metadata.json:root", errors)
        _check_thesis_tokens(str(root.get("description", "")), "ro-crate-metadata.json:root", errors)
        _check_required_keywords(root.get("keywords"), "ro-crate-metadata.json:root", errors)
        props = {}
        for p in root.get("additionalProperty", []):
            if isinstance(p, dict):
                resolved = by_id.get(p["@id"], p) if "@id" in p and len(p) == 1 else p
                if isinstance(resolved, dict) and "name" in resolved:
                    props[resolved.get("name")] = resolved.get("value")
        if props.get("concept_doi_existing") != CONCEPT_DOI:
            errors.append(f"rocrate_missing_concept_doi:{props.get('concept_doi_existing')}")

    # Enforce RO-Crate 1.1 flat-@graph rule (no inline nested @type entities).
    for node in graph:
        if not isinstance(node, dict):
            continue
        for key, val in node.items():
            if isinstance(val, dict) and "@type" in val:
                errors.append(f"rocrate_nested_entity_forbidden:{node.get('@id')}.{key}")
            elif isinstance(val, list):
                for idx, item in enumerate(val):
                    if isinstance(item, dict) and "@type" in item:
                        errors.append(f"rocrate_nested_entity_forbidden:{node.get('@id')}.{key}[{idx}]")

    refs: list[str] = []
    _collect_id_refs(graph, refs)
    for ref in refs:
        if ref not in by_id:
            errors.append(f"rocrate_dangling_ref:{ref}")

    def _has_type(node: dict[str, Any], target: str) -> bool:
        ntype = node.get("@type")
        return ntype == target or (isinstance(ntype, list) and target in ntype)

    if not any(_has_type(n, "CreateAction") for n in by_id.values()):
        errors.append("rocrate_missing_CreateAction")

    def _affiliation_matches(node: dict[str, Any]) -> bool:
        aff = node.get("affiliation")
        if isinstance(aff, dict) and "@id" in aff and len(aff) == 1:
            aff = by_id.get(aff["@id"])
        return (
            isinstance(aff, dict)
            and _has_type(aff, "Organization")
            and aff.get("name") == EXPECTED_AFFILIATION
        )

    if not any(
        _has_type(n, "Person")
        and n.get("identifier") == EXPECTED_ORCID_URL
        and _affiliation_matches(n)
        for n in by_id.values()
    ):
        errors.append("rocrate_missing_person_orcid_or_affiliation")
    prior_node = by_id.get(f"https://doi.org/{PRIOR_V6_DOI}")
    if prior_node is None or not _has_type(prior_node, "CreativeWork"):
        errors.append("rocrate_prior_v6_must_be_contextual_creative_work")
    else:
        prior_res_type_ok = False
        for ref in prior_node.get("additionalProperty", []):
            if isinstance(ref, dict) and "@id" in ref:
                pv = by_id.get(ref["@id"])
                if isinstance(pv, dict) and pv.get("name") == "zenodo_resource_type" and pv.get("value") == "Dataset":
                    prior_res_type_ok = True
                    break
        if not prior_res_type_ok:
            errors.append("rocrate_prior_v6_missing_dataset_resource_type")
    for required_ds in ("data/raw_v2/", "data/raw_v3/"):
        if required_ds not in by_id or not _has_type(by_id[required_ds], "Dataset"):
            errors.append(f"rocrate_missing_dataset:{required_ds}")

    for fw_id in (
        "#firmware-board1-hil-dual-b1-v1",
        "#firmware-board2-hil-dual-b2-v1",
        "#firmware-board2-hil-dual-b2-mcpwm-v1",
        "#firmware-board2-hil-dual-b2-mcpwm-v2",
    ):
        fw_node = by_id.get(fw_id)
        if fw_node is None or not _has_type(fw_node, "SoftwareApplication"):
            errors.append(f"rocrate_firmware_not_software_application:{fw_id}")

    for action_id, expected_output in (
        (
            "#action-stage3-dual-board-mcpwm-v1",
            "data/raw_v3/dual_board_mcpwm_ads1115/stage3_mcpwm_silicon.json",
        ),
        (
            "#action-stage3b-dual-board-mcpwm-v2",
            "data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json",
        ),
    ):
        action_node = by_id.get(action_id)
        if action_node is None:
            errors.append(f"rocrate_missing_action:{action_id}")
        else:
            desc = str(action_node.get("description", "")).lower()
            for tok in ("exploratory", "post-hoc", "outside locally locked protocols"):
                if tok not in desc:
                    errors.append(f"rocrate_action_missing_exploratory_label:{action_id}:{tok}")
            obj_ids = {o.get("@id") for o in action_node.get("object", []) if isinstance(o, dict)}
            res_ids = {r.get("@id") for r in action_node.get("result", []) if isinstance(r, dict)}
            if expected_output in obj_ids or expected_output not in res_ids:
                errors.append(f"rocrate_action_output_misplaced:{action_id}:{expected_output}")

    for required_commit in (
        EXPECTED_GENESIS_COMMIT,
        EXPECTED_SWARM_014_COMMIT,
        EXPECTED_SWARM_013_COMMIT,
    ):
        if required_commit not in text:
            errors.append(f"rocrate_missing_commit:{required_commit}")

    for node_id, node in by_id.items():
        if not _has_type(node, "File"):
            continue
        file_ids.add(node_id)
        if node_id.startswith("#"):
            errors.append(f"rocrate_invalid_file_id:{node_id}")
            continue
        target, path_err = _validate_safe_rel_path(node_id, repo_root, resolved_root)
        if path_err is not None or target is None:
            errors.append(f"rocrate_unsafe_file_id:{node_id}:{path_err}")
            continue
        if not target.is_file():
            errors.append(f"rocrate_file_missing:{node_id}")
            continue
        digest = node.get("sha256", "")
        if not isinstance(digest, str) or not HEX64_RE.match(digest):
            errors.append(f"rocrate_file_bad_sha256_format:{node_id}")
        elif _sha256_file(target) != digest:
            errors.append(f"rocrate_file_sha256_mismatch:{node_id}")
        if not node.get("encodingFormat"):
            errors.append(f"rocrate_file_missing_encodingFormat:{node_id}")
        expected_size = str(target.stat().st_size)
        if str(node.get("contentSize")) != expected_size:
            errors.append(f"rocrate_file_size_mismatch:{node_id}")

    if root is not None:
        reachable: set[str] = set()
        queue = [
            ref.get("@id")
            for ref in root.get("hasPart", [])
            if isinstance(ref, dict) and isinstance(ref.get("@id"), str)
        ]
        while queue:
            cur_id = queue.pop()
            if cur_id in reachable:
                continue
            reachable.add(cur_id)
            cur_node = by_id.get(cur_id)
            if cur_node is not None and _has_type(cur_node, "Dataset"):
                for child in cur_node.get("hasPart", []):
                    if isinstance(child, dict) and isinstance(child.get("@id"), str):
                        queue.append(child["@id"])
        for file_id in sorted(file_ids):
            if file_id not in reachable:
                errors.append(f"rocrate_file_unreachable_from_root:{file_id}")

    return crate, file_ids


def _verify_sha256sums(
    repo_root: Path,
    resolved_root: Path,
    path: Path,
    errors: list[str],
) -> tuple[set[str], int]:
    seen: set[str] = set()
    total_bytes = 0
    if not path.is_file():
        errors.append("missing:release_v7/SHA256SUMS")
        return seen, total_bytes
    _check_lf_only(path, "release_v7/SHA256SUMS", errors)
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    rel_list: list[str] = []

    for idx, line in enumerate(raw_lines, start=1):
        if not line:
            errors.append(f"sha256sums_blank_line:{idx}")
            continue
        parts = line.split("  ")
        if len(parts) != 2:
            errors.append(f"sha256sums_malformed:{idx}")
            continue
        expected_hex, rel_str = parts
        if not HEX64_RE.match(expected_hex):
            errors.append(f"sha256sums_bad_hex:{idx}")
            continue
        target, path_err = _validate_safe_rel_path(rel_str, repo_root, resolved_root)
        if path_err is not None or target is None:
            errors.append(f"sha256sums_bad_path:{rel_str}:{path_err}")
            continue
        rel_lower = rel_str.lower()
        if rel_lower.startswith("release_v7/") or rel_lower == "ro-crate-metadata.json":
            errors.append(f"sha256sums_self_reference:{rel_str}")
            continue
        if rel_str in seen:
            errors.append(f"sha256sums_duplicate:{rel_str}")
            continue
        seen.add(rel_str)
        rel_list.append(rel_str)
        if not target.is_file():
            errors.append(f"sha256sums_missing_file:{rel_str}")
        else:
            total_bytes += target.stat().st_size
            if _sha256_file(target) != expected_hex:
                errors.append(f"sha256sums_mismatch:{rel_str}")

    if rel_list != sorted(rel_list):
        errors.append("sha256sums_not_sorted")

    must_cover = (
        ".zenodo.json",
        "CITATION.cff",
        "LICENSE",
        "REUSE.toml",
        "constraints.txt",
        "pyproject.toml",
        "scripts/reproduce_offline.py",
        ".github/workflows/ci.yml",
        "STUDY_PLAN.md",
        "STUDY_PLAN_v2.md",
        "STUDY_PLAN_v2_addendum.md",
        "data/raw_v3/dual_board_mcpwm_ads1115/stage3_mcpwm_silicon.json",
        "data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json",
        *W2_DOC_PATHS,
    )
    for req in must_cover:
        if req not in seen:
            errors.append(f"sha256sums_missing_required:{req}")

    # Enforce complete coverage of all allowlisted directories (including build*.py).
    for dir_str in ALLOWLIST_DIRS:
        base = repo_root / dir_str
        if not base.is_dir():
            continue
        for candidate in sorted(base.rglob("*")):
            if not candidate.is_file() or candidate.is_symlink():
                continue
            rel = candidate.relative_to(repo_root)
            if _is_excluded(rel):
                continue
            posix = rel.as_posix()
            if posix not in seen:
                errors.append(f"sha256sums_missing_dir_file:{posix}")

    for build_py in (
        "src/hil_study/build_bundle.py",
        "src/hil_study/build_bundle_v2.py",
        "scripts/build_release_v7_manifest.py",
    ):
        if (repo_root / build_py).is_file() and build_py not in seen:
            errors.append(f"sha256sums_missing_build_script:{build_py}")

    return seen, total_bytes


def _verify_locked_protocols(repo_root: Path, errors: list[str]) -> None:
    for rel_str, expected_hex in LOCKED_PROTOCOL_SHA256.items():
        target = repo_root / rel_str
        if not target.is_file():
            errors.append(f"locked_protocol_missing:{rel_str}")
            continue
        actual = _sha256_file(target)
        if actual != expected_hex:
            errors.append(f"locked_protocol_modified:{rel_str}:expected={expected_hex}:actual={actual}")


def _verify_pyproject_version(repo_root: Path, errors: list[str]) -> None:
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.is_file():
        errors.append("missing:pyproject.toml")
        return
    try:
        parsed = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        errors.append(f"toml_invalid:pyproject.toml:{exc}")
        return
    version = str(parsed.get("project", {}).get("version", ""))
    if version != EXPECTED_VERSION:
        errors.append(f"pyproject_version_mismatch:expected={EXPECTED_VERSION}:actual={version}")


def _verify_pin_consistency(repo_root: Path, errors: list[str]) -> None:
    pyproject = repo_root / "pyproject.toml"
    ci_yml = repo_root / ".github/workflows/ci.yml"
    pio_s1 = repo_root / "firmware/esp32s3_hil_v2/platformio.ini"
    pio_b1 = repo_root / "firmware/esp32s3_hil_v2_dual_board1/platformio.ini"
    pio_b2 = repo_root / "firmware/esp32s3_hil_v2_dual_board2/platformio.ini"
    pio_b2_s3 = repo_root / "firmware/esp32s3_hil_v3_dual_board2_mcpwm/platformio.ini"

    py_text = pyproject.read_text(encoding="utf-8") if pyproject.is_file() else ""
    ci_text = ci_yml.read_text(encoding="utf-8") if ci_yml.is_file() else ""

    py_match = re.search(r"codontrace-genesis\.git@([0-9a-f]{40})", py_text)
    ci_match = re.search(
        r"Parvaz-Jamei/codontrace-genesis\s*\n\s*ref:\s*([0-9a-f]{40})",
        ci_text,
    )
    if not py_match:
        errors.append("pin_missing:pyproject_genesis_commit")
    if not ci_match:
        errors.append("pin_missing:ci_genesis_commit")
    if py_match and ci_match:
        if py_match.group(1) != ci_match.group(1):
            errors.append(
                f"pin_mismatch:genesis:pyproject={py_match.group(1)}:ci={ci_match.group(1)}"
            )
        elif py_match.group(1) != EXPECTED_GENESIS_COMMIT:
            errors.append(f"pin_unexpected:genesis:{py_match.group(1)}")

    def _extract_swarm_sha(cfg_path: Path, label: str, *, allow_short7: bool = False) -> str | None:
        if not cfg_path.is_file():
            errors.append(f"pin_file_missing:{label}")
            return None
        pattern = r"CodonTraceSwarm\.git#([0-9a-f]{7,40})\b" if allow_short7 else r"CodonTraceSwarm\.git#([0-9a-f]{40})\b"
        match = re.search(pattern, cfg_path.read_text(encoding="utf-8"))
        if not match:
            errors.append(f"pin_missing:{label}")
            return None
        return match.group(1)

    s_s1 = _extract_swarm_sha(pio_s1, "stage1_v2_swarm", allow_short7=True)
    s_b1 = _extract_swarm_sha(pio_b1, "board1_swarm")
    s_b2 = _extract_swarm_sha(pio_b2, "board2_stage2_swarm")
    s_b2_s3 = _extract_swarm_sha(pio_b2_s3, "board2_stage3_swarm")
    if s_s1 and s_s1 not in (EXPECTED_SWARM_013_COMMIT, EXPECTED_SWARM_013_COMMIT[:7]):
        errors.append(f"pin_unexpected:stage1_v2_swarm:{s_s1}")
    if s_b1 and s_b1 != EXPECTED_SWARM_013_COMMIT:
        errors.append(f"pin_unexpected:board1_swarm:{s_b1}")
    if s_b2 and s_b2_s3 and s_b2 != s_b2_s3:
        errors.append(f"pin_mismatch:board2_swarm:stage2={s_b2}:stage3={s_b2_s3}")
    if s_b2_s3 and s_b2_s3 != EXPECTED_SWARM_014_COMMIT:
        errors.append(f"pin_unexpected:board2_stage3_swarm:{s_b2_s3}")

    s3_summary = repo_root / "analysis_v3/stage3_mcpwm_summary.json"
    if s3_summary.is_file():
        s3 = json.loads(s3_summary.read_text(encoding="utf-8"))
        inputs = s3.get("inputs", {})
        for key, expected in (
            ("board1_frozen_fw_sha256", EXPECTED_FW_SHA256_PREFIXES[0]),
            ("stage3_v1_b2_fw_sha256", EXPECTED_FW_SHA256_PREFIXES[2]),
            ("stage3b_v2_b2_fw_sha256", EXPECTED_FW_SHA256_PREFIXES[3]),
        ):
            if inputs.get(key) != expected:
                errors.append(f"fw_sha_mismatch:stage3_summary:{key}:{inputs.get(key)}")

    s2_summary = repo_root / "analysis_v2/stage2_dual_board_summary.json"
    if s2_summary.is_file():
        s2 = json.loads(s2_summary.read_text(encoding="utf-8"))
        hw = s2.get("hardware_identity", {})
        if hw.get("board1_dut", {}).get("firmware_sha256") != EXPECTED_FW_SHA256_PREFIXES[0]:
            errors.append("fw_sha_mismatch:stage2_summary:board1_dut")
        if hw.get("board2_guardian", {}).get("firmware_sha256") != EXPECTED_FW_SHA256_PREFIXES[1]:
            errors.append("fw_sha_mismatch:stage2_summary:board2_guardian")


def verify_release_manifest(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    errors: list[str] = []
    resolved_root = repo_root.resolve()
    release_dir = repo_root / "release_v7"

    _verify_pyproject_version(repo_root, errors)
    _verify_zenodo_json(repo_root / ".zenodo.json", errors)
    _verify_citation_cff(repo_root / "CITATION.cff", errors)
    zenodo_v7_data = _verify_zenodo_v7_envelope(release_dir / "ZENODO_V7_METADATA.json", errors)
    _, rocrate_file_ids = _verify_rocrate(
        repo_root,
        resolved_root,
        repo_root / "ro-crate-metadata.json",
        errors,
    )

    checklist = release_dir / "ZENODO_RELEASE_CHECKLIST.md"
    if not checklist.is_file():
        errors.append("missing:release_v7/ZENODO_RELEASE_CHECKLIST.md")
    else:
        _check_lf_only(checklist, "release_v7/ZENODO_RELEASE_CHECKLIST.md", errors)
        ch_text = checklist.read_text(encoding="utf-8")
        _check_no_banned_terms(ch_text, "release_v7/ZENODO_RELEASE_CHECKLIST.md", errors)
        _check_no_fabricated_dois(ch_text, "release_v7/ZENODO_RELEASE_CHECKLIST.md", errors)
        _check_disclaimer(ch_text, "release_v7/ZENODO_RELEASE_CHECKLIST.md", errors)

    for script_rel in (
        "scripts/build_release_v7_manifest.py",
        "scripts/verify_release_manifest.py",
        "tests/test_release_docs_consistency.py",
    ):
        target = repo_root / script_rel
        if target.is_file():
            text = target.read_text(encoding="utf-8")
            _check_lf_only(target, script_rel, errors)
            _check_no_banned_terms(text, script_rel, errors)
            if script_rel == "scripts/build_release_v7_manifest.py":
                _check_no_fabricated_dois(text, script_rel, errors)

    for doc_rel in W2_DOC_PATHS:
        doc_path = repo_root / doc_rel
        if doc_path.is_file():
            _check_lf_only(doc_path, doc_rel, errors)
            doc_text = doc_path.read_text(encoding="utf-8")
            _check_no_banned_terms(doc_text, doc_rel, errors)
            _check_no_fabricated_dois(doc_text, doc_rel, errors)

    sha_entries, sha_total_bytes = _verify_sha256sums(
        repo_root,
        resolved_root,
        release_dir / "SHA256SUMS",
        errors,
    )
    if isinstance(zenodo_v7_data, dict):
        ms = zenodo_v7_data.get("manifest_summary", {})
        if isinstance(ms, dict):
            if ms.get("file_count") != len(sha_entries):
                errors.append(
                    f"zenodo_v7_manifest_file_count_mismatch:meta={ms.get('file_count')}:actual={len(sha_entries)}"
                )
            if ms.get("total_bytes") != sha_total_bytes:
                errors.append(
                    f"zenodo_v7_manifest_total_bytes_mismatch:meta={ms.get('total_bytes')}:actual={sha_total_bytes}"
                )
    if sha_entries and rocrate_file_ids:
        only_in_sha = sorted(sha_entries - rocrate_file_ids)
        only_in_crate = sorted(rocrate_file_ids - sha_entries)
        for item in only_in_sha:
            errors.append(f"parity_missing_in_rocrate:{item}")
        for item in only_in_crate:
            errors.append(f"parity_missing_in_sha256sums:{item}")

    _verify_locked_protocols(repo_root, errors)
    _verify_pin_consistency(repo_root, errors)

    return {
        "ok": len(errors) == 0,
        "sha256sums_entries": len(sha_entries),
        "error_count": len(errors),
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail-closed validator for claimgate-esp32-s3-hil v7 release metadata."
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)

    result = verify_release_manifest(args.repo_root.resolve())
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
