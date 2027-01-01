"""LEGACY v6-ONLY CLI — Post-DOI updater promoting joint_eq_30 from Grade 4 to Grade 5.

Targets ``release_v6/`` and ``E:\\Isi\\submission_v6`` only; for ``v7 (0.2.0)`` follow
``release_v7/ZENODO_RELEASE_CHECKLIST.md`` instead (do NOT expect this CLI to patch
``release_v7/ZENODO_V7_METADATA.json``, ``.zenodo.json``, or repo-root ``ro-crate-metadata.json``).
Its ``_patch_rocrate()`` helper is flat-graph safe for RO-Crate 1.1 ``@graph`` inputs.

Validates DOI syntax, re-runs codontrace.claimgate.audit_bundle and audit_biomedical_study
on a copy of joint_eq_30/claimgate_bundle.json (never modifying data/raw/), confirms
achieved_level == 5 (publication_grade) while clinical PCLC Risk-3 risk_bar.met remains
False, and updates repository/submission artifacts (or a temp directory under --dry-run).
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from hil_study._platform import ensure_codontrace_importable
from hil_study.protocol import REPO_ROOT

ensure_codontrace_importable()

from codontrace.claimgate import audit_bundle, parse_claimgate_bundle
from codontrace.claimgate.adapters.biomedical import audit_biomedical_study

DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
DEFAULT_GITHUB_URL = "https://github.com/Parvaz-Jamei/claimgate-esp32-s3-hil"
DEFAULT_SUBMISSION_DIR = Path(r"E:\Isi\submission_v6")
SUBMISSION_PATCH_TARGETS = (
    "Highlights_CMPB_v6.txt",
    "Cover_Letter_CMPB_v6.md",
    "Cover_Letter_CMPB_v6.html",
    "ClaimGate_ESP32S3_HIL_CMPB_Manuscript_v6.html",
    "ClaimGate_ESP32S3_HIL_CMPB_Supplement_v6.html",
    "manuscript_cmpb_v6.tex",
)


def validate_doi(doi: str) -> str:
    cleaned = doi.strip()
    if not DOI_RE.match(cleaned):
        raise ValueError(f"Invalid DOI format '{doi}'; expected ^10.\\d{{4,9}}/\\S+$")
    return cleaned


def _find_chrome() -> str | None:
    for candidate in ("google-chrome", "chrome", "chromium", "msedge"):
        found = shutil.which(candidate)
        if found:
            return found
    win_paths = (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    )
    for p in win_paths:
        if p.is_file():
            return str(p)
    return None


def _patch_text(text: str, doi: str, github_url: str, new_digest: str) -> tuple[str, int]:
    doi_url = f"https://doi.org/{doi}"
    replacements = (
        ("[DOI_PENDING]", doi_url),
        ("DOI_PENDING", doi),
        ("Zenodo DOI pending.", f"Zenodo DOI: {doi_url}."),
        ("DOI pending deposit", f"DOI {doi_url}"),
        ("public GitHub &amp; Zenodo DOI staged for upload", f"archived at {github_url} ({doi_url})"),
        (r"public GitHub \& Zenodo DOI staged for upload", rf"archived at \url{{{github_url}}} ({doi_url})"),
        ("staged locally pending public deposit and DOI minting", f"archived at {github_url} ({doi_url})"),
        ("awaiting public deposit and DOI minting", f"archived at {github_url} ({doi_url})"),
        ("DOI pending upload", f"DOI {doi_url}"),
        ("4 / 5 (pending DOI)", f"5 ({doi_url})"),
        ("4 / 5 (audit rung only)", "5 (audit rung only)"),
        (
            "Grade 4 (within-study replication; Grade 5 requires a persistent DOI)",
            f"Grade 5 (publication-grade archive, {doi_url})",
        ),
        (
            "Grade&nbsp;4 (within-study replication; Grade&nbsp;5 requires a persistent DOI)",
            f"Grade&nbsp;5 (publication-grade archive, {doi_url})",
        ),
        (
            "Grade~4 (within-study replication; Grade~5 requires a persistent DOI)",
            f"Grade~5 (publication-grade archive, {doi_url})",
        ),
        (
            "ClaimGate awards Grade 4 while keeping clinical Risk-3 unmet (open PIRT gap).",
            "ClaimGate awards Grade 5 while keeping clinical Risk-3 unmet (open PIRT gap).",
        ),
        (
            "ClaimGate awards <b>Grade&nbsp;4</b> (within-study replication; Grade&nbsp;5 awaits persistent Zenodo DOI deposit, staged locally with <code>RO-Crate 1.1</code> and <code>SHA256SUMS</code>)",
            f"ClaimGate awards <b>Grade&nbsp;5</b> (archived at <code>{doi_url}</code> with <code>RO-Crate 1.1</code> and <code>SHA256SUMS</code>)",
        ),
        (
            "ClaimGate awards **Grade 4** (within-study replication; Grade 5 awaits persistent Zenodo DOI deposit, staged locally with `RO-Crate 1.1` and `SHA256SUMS`)",
            f"ClaimGate awards **Grade 5** (archived at `{doi_url}` with `RO-Crate 1.1` and `SHA256SUMS`)",
        ),
        (
            "advance ClaimGate from Grade&nbsp;4 to Grade&nbsp;5",
            f"archive ClaimGate at Grade&nbsp;5 ({doi_url})",
        ),
        (
            "advance ClaimGate from Grade~4 to Grade~5",
            f"archive ClaimGate at Grade~5 ({doi_url})",
        ),
        (
            'ClaimGate accordingly reports Grade&nbsp;4 (<code>missing_for_next = ["archived_artifact_or_doi"]</code>).',
            f"ClaimGate accordingly reports Grade&nbsp;5 (<code>missing_for_next = []</code>; {doi_url}).",
        ),
        (
            r'ClaimGate accordingly reports Grade~4 (\texttt{missing\_for\_next = ["archived\_artifact\_or\_doi"]}).',
            rf"ClaimGate accordingly reports Grade~5 (\texttt{{missing\_for\_next = []}}; {doi_url}).",
        ),
        (
            "4 / <code>archived_artifact_or_doi</code>",
            "5 / <code>none</code>",
        ),
        (
            r"4 / \texttt{archived\_artifact\_or\_doi}",
            r"5 / \texttt{none}",
        ),
        ("Grade 4 (replicated_effect)", "Grade 5 (publication_grade)"),
        ("Grade 4 (`replicated_effect`)", "Grade 5 (`publication_grade`)"),
        (
            "27adec160955f4e2e2e44240108f60e048fb954bcecd3e292c2e2f2428646f8e",
            new_digest,
        ),
        (
            "https://github.com/Parvaz-Jamei/claimgate-esp32-s3-hil",
            github_url,
        ),
    )
    out = text
    hits = 0
    for old, new in replacements:
        if old == new:
            continue
        cnt = out.count(old)
        if cnt:
            out = out.replace(old, new)
            hits += cnt
    return out, hits


def _patch_citation_cff(text: str, doi: str, github_url: str) -> str:
    out = text.replace("Zenodo DOI pending.", f"Archived at https://doi.org/{doi}.")
    out = re.sub(r'repository-code:\s*"[^"]*"', f'repository-code: "{github_url}"', out)
    if re.search(r"(?m)^doi:", out):
        out = re.sub(r"(?m)^doi:.*$", f'doi: "{doi}"', out)
    else:
        out = out.replace("license: MIT\n", f'license: MIT\ndoi: "{doi}"\n', 1)
    return out


def _patch_rocrate(data: dict[str, Any], doi: str, github_url: str, new_digest: str) -> dict[str, Any]:
    patched = copy.deepcopy(data)
    doi_url = f"https://doi.org/{doi}"
    graph = patched.get("@graph", [])
    by_id: dict[str, dict[str, Any]] = {
        item["@id"]: item
        for item in graph
        if isinstance(item, dict) and isinstance(item.get("@id"), str)
    }
    new_flat_nodes: list[dict[str, Any]] = []
    for node in graph:
        if not isinstance(node, dict) or node.get("@id") != "./":
            continue
        node["identifier"] = doi_url
        node["codeRepository"] = github_url
        props = node.setdefault("additionalProperty", [])
        updated_names: set[str] = set()
        for prop in props:
            if not isinstance(prop, dict):
                continue
            target = (
                by_id.get(prop["@id"])
                if len(prop) == 1 and isinstance(prop.get("@id"), str)
                else prop
            )
            if not isinstance(target, dict):
                continue
            name = target.get("name")
            if name == "achieved_claim_level":
                target["value"] = 5
                updated_names.add(name)
            elif name == "doi_status":
                target["value"] = "MINTED"
                updated_names.add(name)
            elif name == "clinical_pclc_risk3_met":
                target["value"] = False
                updated_names.add(name)
            elif name == "doi":
                target["value"] = doi
                updated_names.add(name)
            elif name == "claim_audit_report_digest_grade5":
                target["value"] = new_digest
                updated_names.add(name)
        for name, val in (
            ("doi", doi),
            ("claim_audit_report_digest_grade5", new_digest),
        ):
            if name not in updated_names:
                prop_id = f"#prop-root-{name.replace('_', '-')}"
                existing = by_id.get(prop_id)
                if existing is not None and existing.get("name") == name:
                    existing["value"] = val
                else:
                    if existing is not None:
                        suffix = 2
                        while f"{prop_id}-{suffix}" in by_id:
                            suffix += 1
                        prop_id = f"{prop_id}-{suffix}"
                    flat_node: dict[str, Any] = {
                        "@id": prop_id,
                        "@type": "PropertyValue",
                        "name": name,
                        "value": val,
                    }
                    by_id[prop_id] = flat_node
                    new_flat_nodes.append(flat_node)
                ref_obj = {"@id": prop_id}
                if ref_obj not in props:
                    props.append(ref_obj)
    graph.extend(new_flat_nodes)
    return patched


def apply_doi(
    *,
    doi: str,
    github_url: str = DEFAULT_GITHUB_URL,
    repo_root: Path = REPO_ROOT,
    bundle_path: Path = Path("data/raw/joint_eq_30/claimgate_bundle.json"),
    submission_dir: Path | None = DEFAULT_SUBMISSION_DIR,
    out_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Attach a real Zenodo DOI, re-audit joint_eq_30, and patch target metadata files."""
    clean_doi = validate_doi(doi)
    clean_gh = github_url.strip().rstrip("/")
    abs_bundle = bundle_path if bundle_path.is_absolute() else (repo_root / bundle_path)
    base_bundle = json.loads(abs_bundle.read_text(encoding="utf-8"))

    before_rep = audit_bundle(base_bundle)
    if before_rep.achieved_level != 4:
        raise RuntimeError(f"Expected baseline joint_eq_30 Grade 4, got Grade {before_rep.achieved_level}")

    doi_bundle = copy.deepcopy(base_bundle)
    doi_bundle["doi"] = clean_doi
    doi_bundle.setdefault("extra", {})["github_url"] = clean_gh
    lims = [
        line
        for line in doi_bundle.get("limitations", [])
        if "No Zenodo DOI minted yet" not in line
    ]
    lims.append(f"Archived with Zenodo DOI https://doi.org/{clean_doi} ({clean_gh}).")
    doi_bundle["limitations"] = lims

    after_rep = audit_bundle(doi_bundle)
    parsed_after = parse_claimgate_bundle(doi_bundle)
    bio_after = audit_biomedical_study(
        {
            "question_of_interest": (
                "Does closed-loop PD glucose feedback on ESP32-S3 improve TIR over fixed basal "
                "(uncomp. ref.) and shuffled glucose under exact I_b equilibrium?"
            ),
            "context_of_use": "Bench-level bare-wire PWM HIL audit benchmark only; non-clinical.",
            "model_influence": 3,
            "decision_consequence": 3,
            "phenomena": (
                {"name": "glucose_feedback_timing", "importance": "high", "arm": "closed_loop_pd"},
                {"name": "pwm_bare_wire_actuator_fidelity", "importance": "high", "knowledge": "partial"},
            ),
            "submodels": (
                {"name": "esp32s3_pd_controller", "role": "device", "use_experiment": True, "evidence_categories": [1, 3]},
                {"name": "bergman_virtual_patient", "role": "patient", "level": 2, "evidence_categories": [2, 6]},
            ),
        },
        experiment=parsed_after,
    )

    if after_rep.achieved_level != 5 or after_rep.public_name != "publication_grade":
        raise RuntimeError(
            f"DOI audit did not promote to Grade 5 publication_grade: "
            f"got {after_rep.achieved_level} ({after_rep.public_name}), missing={after_rep.missing_for_next}"
        )
    if bio_after.risk_bar.met is not False:
        raise RuntimeError("Unexpected clinical PCLC Risk-3 risk_bar.met == True; bare-wire gap must stay open!")

    temp_ctx = None
    if dry_run and out_dir is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="claimgate_doi_dryrun_")
        dest_root = Path(temp_ctx.name)
    elif out_dir is not None:
        dest_root = out_dir if out_dir.is_absolute() else (repo_root / out_dir)
        dest_root.mkdir(parents=True, exist_ok=True)
    else:
        dest_root = repo_root

    files_updated: list[str] = []
    pdf_rerendered: list[str] = []

    try:
        audit_out_dir = dest_root if dry_run else (repo_root / "release_v6")
        audit_out_dir.mkdir(parents=True, exist_ok=True)
        bundle_out = audit_out_dir / "claimgate_bundle_doi.json"
        audit_out = audit_out_dir / "claimgate_audit_grade5.json"
        bundle_out.write_text(json.dumps(parsed_after.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        audit_out.write_text(
            json.dumps(
                {
                    "doi": clean_doi,
                    "github_url": clean_gh,
                    "before_report": before_rep.to_dict(),
                    "after_report": after_rep.to_dict(),
                    "biomedical_study": bio_after.to_dict(),
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        files_updated.extend([str(bundle_out), str(audit_out)])

        # Repo metadata files: README.md, CITATION.cff, release_v6/ro-crate-metadata.json
        readme_src = repo_root / "README.md"
        if readme_src.is_file():
            patched_readme, _ = _patch_text(readme_src.read_text(encoding="utf-8"), clean_doi, clean_gh, after_rep.digest)
            readme_dst = (dest_root / "README.md") if dry_run else readme_src
            readme_dst.write_text(patched_readme, encoding="utf-8")
            files_updated.append(str(readme_dst))

        cff_src = repo_root / "CITATION.cff"
        if cff_src.is_file():
            patched_cff = _patch_citation_cff(cff_src.read_text(encoding="utf-8"), clean_doi, clean_gh)
            cff_dst = (dest_root / "CITATION.cff") if dry_run else cff_src
            cff_dst.write_text(patched_cff, encoding="utf-8")
            files_updated.append(str(cff_dst))

        crate_src = repo_root / "release_v6" / "ro-crate-metadata.json"
        if crate_src.is_file():
            crate_data = json.loads(crate_src.read_text(encoding="utf-8"))
            patched_crate = _patch_rocrate(crate_data, clean_doi, clean_gh, after_rep.digest)
            crate_dst = (dest_root / "ro-crate-metadata.json") if dry_run else crate_src
            crate_dst.write_text(json.dumps(patched_crate, indent=2) + "\n", encoding="utf-8")
            files_updated.append(str(crate_dst))

        # Optional submission_v6/ patch
        sub_status = "not_found"
        if submission_dir is not None and submission_dir.is_dir():
            sub_status = "patched"
            sub_dst_root = (dest_root / "submission_v6") if dry_run else submission_dir
            sub_dst_root.mkdir(parents=True, exist_ok=True)
            targets: list[Path] = []
            for pat in ("*.html", "*.tex"):
                targets.extend(sorted(submission_dir.glob(pat)))
            for name in SUBMISSION_PATCH_TARGETS:
                p = submission_dir / name
                if p.is_file():
                    targets.append(p)
            chrome = _find_chrome() if not dry_run else None
            for src in sorted(set(targets)):
                patched_txt, hits = _patch_text(src.read_text(encoding="utf-8"), clean_doi, clean_gh, after_rep.digest)
                if hits == 0 and not dry_run:
                    continue
                dst = sub_dst_root / src.name
                dst.write_text(patched_txt, encoding="utf-8")
                files_updated.append(str(dst))
                if not dry_run and chrome and src.suffix.lower() == ".html":
                    pdf_out = dst.with_suffix(".pdf")
                    proc = subprocess.run(
                        [chrome, "--headless", "--disable-gpu", f"--print-to-pdf={pdf_out}", dst.as_uri()],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if proc.returncode == 0 and pdf_out.is_file():
                        pdf_rerendered.append(str(pdf_out))

        return {
            "dry_run": dry_run,
            "doi": clean_doi,
            "doi_url": f"https://doi.org/{clean_doi}",
            "github_url": clean_gh,
            "output_root": str(dest_root),
            "submission_dir_status": sub_status,
            "before_audit": {
                "achieved_level": before_rep.achieved_level,
                "public_name": before_rep.public_name,
                "missing_for_next": list(before_rep.missing_for_next),
                "verdict_digest": before_rep.digest,
            },
            "after_audit": {
                "achieved_level": after_rep.achieved_level,
                "public_name": after_rep.public_name,
                "missing_for_next": list(after_rep.missing_for_next),
                "verdict_digest": after_rep.digest,
                "warnings": list(after_rep.warnings),
            },
            "biomedical_risk_bar": {
                "model_risk": bio_after.risk_bar.model_risk,
                "required_level": bio_after.risk_bar.required_level,
                "achieved_level": bio_after.risk_bar.achieved_level,
                "met": bio_after.risk_bar.met,
                "blocking_gaps": list(bio_after.risk_bar.blocking_gaps),
            },
            "files_updated": files_updated,
            "pdf_rerendered": pdf_rerendered,
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply minted Zenodo DOI to promote joint_eq_30 to Grade 5.")
    parser.add_argument("--doi", required=True, help="Zenodo DOI, e.g. 10.5281/zenodo.1234567")
    parser.add_argument("--github-url", default=DEFAULT_GITHUB_URL)
    parser.add_argument("--bundle-path", type=Path, default=Path("data/raw/joint_eq_30/claimgate_bundle.json"))
    parser.add_argument("--submission-dir", type=Path, default=DEFAULT_SUBMISSION_DIR)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    result = apply_doi(
        doi=args.doi,
        github_url=args.github_url,
        bundle_path=args.bundle_path,
        submission_dir=args.submission_dir,
        out_dir=args.out_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
