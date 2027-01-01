"""Tests for v7 (0.2.0) Zenodo, CFF 1.2.0, RO-Crate 1.1, and SHA256SUMS consistency."""

from __future__ import annotations

import builtins
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_release_v7_manifest as builder
import verify_release_manifest as verifier


def _stage_minimal_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    copy_files = (
        ".zenodo.json",
        "CITATION.cff",
        "LICENSE",
        "pyproject.toml",
        ".github/workflows/ci.yml",
        "STUDY_PLAN.md",
        "STUDY_PLAN_v2.md",
        "STUDY_PLAN_v2_addendum.md",
        "STUDY_PLAN_v2_errata.md",
        "README.md",
        "VERSIONS.md",
        "REPRODUCING.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "docs/ARCHITECTURE.md",
        "docs/DOI_AND_PROVENANCE.md",
        "docs/HARDWARE_SETUP.md",
        "src/hil_study/build_bundle.py",
        "src/hil_study/build_bundle_v2.py",
        "scripts/build_release_v7_manifest.py",
        "firmware/esp32s3_hil_v2/platformio.ini",
        "firmware/esp32s3_hil_v2_dual_board1/platformio.ini",
        "firmware/esp32s3_hil_v2_dual_board2/platformio.ini",
        "firmware/esp32s3_hil_v3_dual_board2_mcpwm/platformio.ini",
        "analysis_v2/stage2_dual_board_summary.json",
        "analysis_v3/stage3_mcpwm_summary.json",
        "data/raw_v3/dual_board_mcpwm_ads1115/stage3_mcpwm_silicon.json",
        "data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json",
    )
    for rel in copy_files:
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, dst)

    (root / "data/raw_v2/single_board_pwm").mkdir(parents=True, exist_ok=True)
    builder.generate_release_v7_bundle(
        repo_root=root,
        out_dir=root / "release_v7",
        rocrate_path=root / "ro-crate-metadata.json",
        include_root_docs=True,
    )
    return root


def test_live_repo_release_manifest_passes() -> None:
    result = verifier.verify_release_manifest(REPO_ROOT)
    assert result["ok"] is True, result["errors"]
    assert result["sha256sums_entries"] > 100


def test_rocrate_is_at_repo_root_only() -> None:
    assert (REPO_ROOT / "ro-crate-metadata.json").is_file()
    assert not (REPO_ROOT / "release_v7/ro-crate-metadata.json").exists()


def test_build_scripts_included_in_sha256sums_and_rocrate() -> None:
    sha_lines = (REPO_ROOT / "release_v7/SHA256SUMS").read_text(encoding="utf-8").splitlines()
    sha_paths = {line.split("  ", 1)[1] for line in sha_lines}
    crate = json.loads((REPO_ROOT / "ro-crate-metadata.json").read_text(encoding="utf-8"))
    crate_files = {
        node["@id"]
        for node in crate["@graph"]
        if node.get("@type") == "File"
        or (isinstance(node.get("@type"), list) and "File" in node["@type"])
    }
    for required in (
        "src/hil_study/build_bundle.py",
        "src/hil_study/build_bundle_v2.py",
        "scripts/build_release_v7_manifest.py",
    ):
        assert required in sha_paths, required
        assert required in crate_files, required
    assert "ro-crate-metadata.json" not in sha_paths
    assert sha_paths == crate_files


def test_include_root_docs_covers_all_eight_w2_docs(tmp_path: Path) -> None:
    out_dir = tmp_path / "release_v7_full"
    builder.generate_release_v7_bundle(
        repo_root=REPO_ROOT,
        out_dir=out_dir,
        rocrate_path=out_dir / "ro-crate-metadata.json",
        include_root_docs=True,
    )
    sha_paths = {
        line.split("  ", 1)[1]
        for line in (out_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    }
    for rel in verifier.W2_DOC_PATHS:
        assert rel in sha_paths, f"Missing W2 doc in SHA256SUMS: {rel}"


def test_builder_is_byte_deterministic(tmp_path: Path) -> None:
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    builder.generate_release_v7_bundle(
        repo_root=REPO_ROOT,
        out_dir=out1,
        rocrate_path=out1 / "ro-crate-metadata.json",
    )
    builder.generate_release_v7_bundle(
        repo_root=REPO_ROOT,
        out_dir=out2,
        rocrate_path=out2 / "ro-crate-metadata.json",
    )
    for name in (
        "SHA256SUMS",
        "ro-crate-metadata.json",
        "ZENODO_V7_METADATA.json",
        "ZENODO_RELEASE_CHECKLIST.md",
    ):
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()


def test_rejects_invalid_release_date(tmp_path: Path) -> None:
    for bad_date in ("2026/12/29", "2026-02-30", "not-a-date"):
        with pytest.raises(ValueError, match="release-date|range|Invalid"):
            builder.generate_release_v7_bundle(
                repo_root=REPO_ROOT,
                out_dir=tmp_path / "out_bad_date",
                rocrate_path=tmp_path / "out_bad_date/ro-crate-metadata.json",
                release_date=bad_date,
            )


def test_rejects_uppercase_mit_isnewversionof_and_invalid_relation_in_zenodo(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    zen_path = root / ".zenodo.json"
    data = json.loads(zen_path.read_text(encoding="utf-8"))
    data["license"] = "MIT"
    data["related_identifiers"][0]["relation"] = "notARealRelation"
    data["related_identifiers"].append({
        "scheme": "doi",
        "identifier": verifier.PRIOR_V6_DOI,
        "relation": "isNewVersionOf",
        "resource_type": "dataset",
    })
    data["creators"][0]["affiliation"] = ""
    builder.write_lf_text(zen_path, json.dumps(data, indent=2) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("zenodo_license:MIT" in err for err in result["errors"])
    assert any("zenodo_invalid_relation:0:notARealRelation" in err for err in result["errors"])
    assert any("zenodo_must_not_contain_isNewVersionOf" in err for err in result["errors"])
    assert any("zenodo_creator_orcid_or_affiliation_mismatch" in err for err in result["errors"])


def test_rejects_stale_rocrate_in_release_v7(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    shutil.copy2(root / "ro-crate-metadata.json", root / "release_v7/ro-crate-metadata.json")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("rocrate_stale_copy_in_release_v7" in err for err in result["errors"])


def test_rejects_v6_typed_as_software(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)

    cff_path = root / "CITATION.cff"
    cff_text = cff_path.read_text(encoding="utf-8").replace("  - type: data\n", "  - type: software\n", 1)
    builder.write_lf_text(cff_path, cff_text)

    zen_v7_path = root / "release_v7/ZENODO_V7_METADATA.json"
    zen_v7 = json.loads(zen_v7_path.read_text(encoding="utf-8"))
    zen_v7["invenio_rdm_metadata"]["metadata"]["related_identifiers"][0]["resource_type"]["id"] = "software"
    builder.write_lf_text(zen_v7_path, json.dumps(zen_v7, indent=2) + "\n")

    crate_path = root / "ro-crate-metadata.json"
    crate = json.loads(crate_path.read_text(encoding="utf-8"))
    for node in crate["@graph"]:
        if node.get("@id") == f"https://doi.org/{verifier.PRIOR_V6_DOI}":
            node["@type"] = "SoftwareSourceCode"
            break
    builder.write_lf_text(crate_path, json.dumps(crate, indent=2) + "\n")

    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("cff_missing_v6_reference" in err for err in result["errors"])
    assert any("zenodo_v7_rdm_missing_isnewversionof_dataset" in err for err in result["errors"])
    assert any("rocrate_prior_v6_must_be_contextual_creative_work" in err for err in result["errors"])


def test_rejects_dropped_w2_doc_from_sha256sums(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    sha_path = root / "release_v7/SHA256SUMS"
    lines = [
        line for line in sha_path.read_text(encoding="utf-8").splitlines()
        if not line.endswith("  docs/ARCHITECTURE.md")
    ]
    builder.write_lf_text(sha_path, "\n".join(lines) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("sha256sums_missing_required:docs/ARCHITECTURE.md" in err for err in result["errors"])


def test_rejects_pyproject_version_mismatch(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    py_path = root / "pyproject.toml"
    py_text = py_path.read_text(encoding="utf-8").replace('version = "0.2.0"', 'version = "0.1.0"')
    builder.write_lf_text(py_path, py_text)
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("pyproject_version_mismatch:" in err for err in result["errors"])


def test_rejects_tampered_checksum(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    sha_path = root / "release_v7/SHA256SUMS"
    lines = sha_path.read_text(encoding="utf-8").splitlines()
    for idx, line in enumerate(lines):
        if line.endswith("  LICENSE"):
            lines[idx] = "0" * 64 + "  LICENSE"
            break
    builder.write_lf_text(sha_path, "\n".join(lines) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("sha256sums_mismatch:LICENSE" in err for err in result["errors"])


def test_rejects_path_traversal_in_sha256sums_and_rocrate(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    sha_path = root / "release_v7/SHA256SUMS"
    crate_path = root / "ro-crate-metadata.json"
    bad_paths = ("../secret.txt", "/etc/passwd", r"C:\Windows\win.ini")

    lines = sha_path.read_text(encoding="utf-8").splitlines()
    for bad in bad_paths:
        lines.append("a" * 64 + f"  {bad}")
    builder.write_lf_text(sha_path, "\n".join(lines) + "\n")

    crate = json.loads(crate_path.read_text(encoding="utf-8"))
    for bad in bad_paths:
        crate["@graph"].append({
            "@id": bad,
            "@type": "File",
            "name": "bad",
            "contentSize": "0",
            "encodingFormat": "text/plain",
            "sha256": "a" * 64,
        })
    builder.write_lf_text(crate_path, json.dumps(crate, indent=2) + "\n")

    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    for bad in bad_paths:
        assert any(f"sha256sums_bad_path:{bad}:" in err for err in result["errors"])
        assert any(f"rocrate_unsafe_file_id:{bad}:" in err for err in result["errors"])


def test_rejects_symlink_escape(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    outside = tmp_path / "outside_secret.py"
    outside.write_text("print('outside')\n", encoding="utf-8")
    link = root / "src/hil_study/evil_link.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("OS does not grant symlink creation privilege in this environment")

    with pytest.raises(ValueError, match="symlink"):
        builder.collect_manifest_files(root)

    sha_path = root / "release_v7/SHA256SUMS"
    lines = sha_path.read_text(encoding="utf-8").splitlines()
    lines.append("a" * 64 + "  src/hil_study/evil_link.py")
    builder.write_lf_text(sha_path, "\n".join(sorted(lines)) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("symlink_not_allowed" in err for err in result["errors"])


def test_rejects_bad_sha_pin_mismatch(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    ci_path = root / ".github/workflows/ci.yml"
    bad_ci = ci_path.read_text(encoding="utf-8").replace(
        verifier.EXPECTED_GENESIS_COMMIT,
        "1" * 40,
    )
    builder.write_lf_text(ci_path, bad_ci)
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("pin_mismatch:genesis:" in err for err in result["errors"])


def test_rejects_crlf_line_endings(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    zen_path = root / ".zenodo.json"
    zen_path.write_bytes(zen_path.read_bytes().replace(b"\n", b"\r\n"))
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("line_endings:.zenodo.json:contains_cr" in err for err in result["errors"])


def test_rejects_dangling_rocrate_id(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    crate_path = root / "ro-crate-metadata.json"
    crate = json.loads(crate_path.read_text(encoding="utf-8"))
    for node in crate["@graph"]:
        if node["@id"] == "./":
            node["mentions"].append({"@id": "#missing-phantom-entity"})
            break
    builder.write_lf_text(crate_path, json.dumps(crate, indent=2) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("rocrate_dangling_ref:#missing-phantom-entity" in err for err in result["errors"])


def test_rejects_fabricated_v7_doi(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    zen_path = root / ".zenodo.json"
    data = json.loads(zen_path.read_text(encoding="utf-8"))
    data["notes"] += " Draft archive DOI 10.5281/zenodo.99999999."
    builder.write_lf_text(zen_path, json.dumps(data, indent=2) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("unexpected_doi:.zenodo.json:10.5281/zenodo.99999999" in err for err in result["errors"])


def test_rejects_premature_top_level_cff_doi_and_v6_identifier(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    cff_path = root / "CITATION.cff"
    text = cff_path.read_text(encoding="utf-8")
    text = text.replace(
        "identifiers:\n",
        f'doi: "{verifier.PRIOR_V6_DOI}"\nidentifiers:\n  - type: doi\n    value: "{verifier.PRIOR_V6_DOI}"\n',
        1,
    )
    builder.write_lf_text(cff_path, text)
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("cff_top_level_doi_premature:" in err for err in result["errors"])
    assert any("cff_v6_or_concept_doi_must_not_be_in_top_level_identifiers" in err for err in result["errors"])


def test_rejects_missing_pyyaml_cleanly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "yaml":
            raise ImportError("blocked for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match="PyYAML is required"):
        verifier.verify_release_manifest(root)


def test_rejects_prohibited_term_and_missing_disclaimer(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    zen_path = root / ".zenodo.json"
    data = json.loads(zen_path.read_text(encoding="utf-8"))
    data["description"] = "Minimal text without disclaimer."
    synthetic_token = "Co-" + "authored" + "-by: example"
    data["notes"] += f" {synthetic_token}"
    builder.write_lf_text(zen_path, json.dumps(data, indent=2) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("banned_term:.zenodo.json:" in err for err in result["errors"])
    assert any("disclaimer_missing:.zenodo.json:description:" in err for err in result["errors"])


def test_rejects_ntfs_case_self_ref_and_trailing_dot_or_space(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    sha_path = root / "release_v7/SHA256SUMS"
    lines = sha_path.read_text(encoding="utf-8").splitlines()
    lines.extend([
        "a" * 64 + "  RO-CRATE-METADATA.JSON",
        "a" * 64 + "  RELEASE_V7/SHA256SUMS",
        "a" * 64 + "  src/hil_study/trailing.",
        "a" * 64 + "  src/hil_study/trailing ",
    ])
    builder.write_lf_text(sha_path, "\n".join(lines) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("sha256sums_self_reference:RO-CRATE-METADATA.JSON" in err for err in result["errors"])
    assert any("sha256sums_self_reference:RELEASE_V7/SHA256SUMS" in err for err in result["errors"])
    assert any("sha256sums_bad_path:src/hil_study/trailing.:traversal_or_empty_segment" in err for err in result["errors"])
    assert any("sha256sums_bad_path:src/hil_study/trailing :traversal_or_empty_segment" in err for err in result["errors"])


def test_rejects_premature_root_identifier_invalid_date_and_missing_exploratory(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    crate_path = root / "ro-crate-metadata.json"
    crate = json.loads(crate_path.read_text(encoding="utf-8"))
    for node in crate["@graph"]:
        if node.get("@id") == "./":
            node["identifier"] = f"https://doi.org/{verifier.CONCEPT_DOI}"
            node["datePublished"] = "2026-02-30"
            node["hasPart"] = [p for p in node["hasPart"] if p.get("@id") != "LICENSE"]
        elif node.get("@id") == "#action-stage3-dual-board-mcpwm-v1":
            node["description"] = "MCPWM capture campaign without status label."
    builder.write_lf_text(crate_path, json.dumps(crate, indent=2) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("rocrate_root_identifier_premature:" in err for err in result["errors"])
    assert any("rocrate_root_date_published_invalid:2026-02-30" in err for err in result["errors"])
    assert any("rocrate_file_unreachable_from_root:LICENSE" in err for err in result["errors"])
    assert any("rocrate_action_missing_exploratory_label:#action-stage3-dual-board-mcpwm-v1:exploratory" in err for err in result["errors"])
    assert any("rocrate_action_missing_exploratory_label:#action-stage3-dual-board-mcpwm-v1:post-hoc" in err for err in result["errors"])
    assert any("rocrate_action_missing_exploratory_label:#action-stage3-dual-board-mcpwm-v1:outside locally locked protocols" in err for err in result["errors"])


def test_rejects_missing_affiliation_and_faulted_only_bound_in_zenodo_v7(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    zen_v7_path = root / "release_v7/ZENODO_V7_METADATA.json"
    data = json.loads(zen_v7_path.read_text(encoding="utf-8"))
    md = data["invenio_rdm_metadata"]["metadata"]
    md["creators"][0]["affiliations"] = []
    md["description"] = md["description"].replace("0.3323%", "0.2500%")
    builder.write_lf_text(zen_v7_path, json.dumps(data, indent=2) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("zenodo_v7_rdm_affiliation_mismatch" in err for err in result["errors"])
    assert any("thesis_token_missing:ZENODO_V7_METADATA.json:description:missing='0.3323%'" in err for err in result["errors"])


def test_rejects_invalid_cff_reference_type_dataset(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    cff_path = root / "CITATION.cff"
    cff_text = cff_path.read_text(encoding="utf-8").replace("  - type: data\n", "  - type: dataset\n", 1)
    builder.write_lf_text(cff_path, cff_text)
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("cff_invalid_reference_type:dataset" in err for err in result["errors"])
    assert any("cff_missing_v6_reference" in err for err in result["errors"])


def test_editable_install_egg_info_excluded_from_manifest_and_verifier() -> None:
    egg_pkg = Path("src/claimgate_esp32_s3_hil.egg-info/PKG-INFO")
    egg_sources = Path("src/claimgate_esp32_s3_hil.egg-info/SOURCES.txt")
    assert builder._is_excluded(egg_pkg)
    assert builder._is_excluded(egg_sources)
    assert verifier._is_excluded(egg_pkg)
    assert verifier._is_excluded(egg_sources)
    assert not verifier._is_excluded(Path("src/hil_study/protocol.py"))


def test_dev_and_os_artifacts_excluded_from_manifest_and_verifier() -> None:
    excluded_samples = (
        Path("src/claimgate_esp32_s3_hil-0.2.0.dist-info/METADATA"),
        Path("firmware/esp32s3_hil_v2_dual_board1/.pio/build/esp32s3/firmware.bin"),
        Path(".venv/Lib/site-packages/demo.py"),
        Path("venv/bin/activate"),
        Path(".tox/py312/log.txt"),
        Path(".nox/lint/log.txt"),
        Path("scripts/.ipynb_checkpoints/demo-checkpoint.py"),
        Path(".DS_Store"),
        Path("data/raw_v2/Thumbs.db"),
        Path("docs/desktop.ini"),
        Path("src/hil_study/protocol.py.swp"),
        Path("src/hil_study/protocol.py.orig"),
        Path("src/hil_study/protocol.py.rej"),
        Path("src/hil_study/protocol.py.bak"),
    )
    for sample in excluded_samples:
        assert builder._is_excluded(sample), f"builder missed {sample}"
        assert verifier._is_excluded(sample), f"verifier missed {sample}"
    assert not builder._is_excluded(Path("src/hil_study/protocol.py"))
    assert not verifier._is_excluded(Path("firmware/esp32s3_hil_v2_dual_board1/platformio.ini"))


def test_rejects_nested_inline_rocrate_entity(tmp_path: Path) -> None:
    root = _stage_minimal_repo(tmp_path)
    crate_path = root / "ro-crate-metadata.json"
    crate = json.loads(crate_path.read_text(encoding="utf-8"))
    for node in crate["@graph"]:
        if node.get("@id") == "./":
            node["affiliation"] = {"@type": "Organization", "name": "Inline Org"}
            node["additionalProperty"].append(
                {"@type": "PropertyValue", "name": "inline_prop", "value": "bad"}
            )
            break
    builder.write_lf_text(crate_path, json.dumps(crate, indent=2) + "\n")
    result = verifier.verify_release_manifest(root)
    assert not result["ok"]
    assert any("rocrate_nested_entity_forbidden:./.affiliation" in err for err in result["errors"])
    assert any("rocrate_nested_entity_forbidden:./.additionalProperty[" in err for err in result["errors"])


def test_collect_manifest_files_excludes_egg_info_and_dist_info(tmp_path: Path) -> None:
    root = tmp_path / "mini"
    keep_files = (
        "LICENSE",
        "src/hil_study/mod.py",
        "firmware/demo/platformio.ini",
    )
    drop_files = (
        "src/foo.egg-info/PKG-INFO",
        "src/foo.dist-info/METADATA",
        "src/hil_study/notes.bak",
        "firmware/demo/.pio/build.bin",
        "src/.DS_Store",
        "src/Thumbs.db",
    )
    for rel in (*keep_files, *drop_files):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n", encoding="utf-8")
    collected = {entry["path"] for entry in builder.collect_manifest_files(root)}
    for rel in keep_files:
        assert rel in collected, f"Missing legitimate file {rel}"
    for rel in drop_files:
        assert rel not in collected, f"Artifact leaked into manifest: {rel}"
