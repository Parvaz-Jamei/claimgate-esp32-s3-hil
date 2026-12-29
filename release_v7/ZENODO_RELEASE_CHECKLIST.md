# Zenodo v7 (`0.2.0`) Release Checklist

> **Scope Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

- **Repository:** `https://github.com/Parvaz-Jamei/claimgate-esp32-s3-hil`
- **Target release version:** `0.2.0` (`v7`, dated `2026-12-29`)
- **Source HEAD prior to release metadata commit:** `4095f9c6d616fbace1f9a30fbf8a0d3e98c6a5bd`
- **Author:** Parvaz Jamei (`parvaz.nic@gmail.com`, ORCID `0009-0002-9980-270X`)
- **Prior archived version:** `v6` (`0.1.0`) at `10.5281/zenodo.25585554`
- **New `v7` DOI status:** `PENDING_MINTING` (do not write a placeholder DOI string into metadata files)
- **Manifest coverage (current staging run):** `184` files (`10,449,998` bytes)

## Pre-Release Verification (Local, Offline)

1. Confirm `pyproject.toml` `project.version` is `0.2.0` (already bumped from `0.1.0`) and matches `.zenodo.json`, `CITATION.cff`, `release_v7/ZENODO_V7_METADATA.json`, and `release_v7/ro-crate-metadata.json`.
2. Confirm repository documentation updates (`README.md`, `VERSIONS.md`, `REPRODUCING.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `docs/`) are finalized before generating the final release manifest.
3. Rebuild manifests with `--include-root-docs` and execute the fail-closed verifier and unit test suite:
   ```bash
   python scripts/build_release_v7_manifest.py --include-root-docs
   python scripts/verify_release_manifest.py
   ruff check --no-cache scripts/build_release_v7_manifest.py scripts/verify_release_manifest.py tests/test_release_docs_consistency.py
   pytest -q tests/test_release_docs_consistency.py
   ```
   *(Full CI in `.github/workflows/ci.yml` runs `ruff` across all 11 paths and `pytest` across all 5 suites.)*
4. Confirm locked prospective protocol digests are unchanged:
   - `STUDY_PLAN.md`: `66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a`
   - `STUDY_PLAN_v2.md`: `541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3`
   - `STUDY_PLAN_v2_addendum.md`: `d0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f`
5. Confirm pinned upstream commits agree across `pyproject.toml`, `.github/workflows/ci.yml`, `firmware/**/platformio.ini`, `.zenodo.json`, `CITATION.cff`, and `release_v7/`:
   - `codontrace-genesis` (`AGPL-3.0-or-later`): `66fe4585e96467639553e1819cceb35d64dedbdf` (earlier JOSS review archive DOI: `10.5281/zenodo.25433064`)
   - `CodonTraceSwarm` `0.14.0` (`MIT`): `50f2d860f0e40da880b49d7bb7639e069d68b219`
   - `CodonTraceSwarm` `0.13.0` (`MIT`): `b1cd7dde492ac2a53a9c9bb42c33007b394e5551`
6. Check license separation statement: `claimgate-esp32-s3-hil` and `CodonTraceSwarm` are `MIT`; `codontrace-genesis` is `AGPL-3.0-or-later`.

## Packaging (Clean Release Archive)

1. Export a clean working archive (e.g., via `git archive` or filtered zip builder) named `claimgate-esp32-s3-hil-v0.2.0.zip`.
2. Explicitly exclude: `.git/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `firmware/**/build*/`, `*.pyc`, `*.pyo`, `*.lock`, `.journal*`, `data/sim_smoke/`, `manuscript/`, local environment files, tokens, or credentials.
3. Include: `.zenodo.json`, `CITATION.cff`, `LICENSE`, `pyproject.toml`, root docs, `docs/`, `STUDY_PLAN*.md`, `src/`, `tests/`, `scripts/`, `firmware/`, `analysis_v2/`, `analysis_v3/`, `data/raw_v2/`, `data/raw_v3/`, and `release_v7/`.
4. Compute and record the zip archive's SHA-256 locally before upload, and verify extracted contents against `release_v7/SHA256SUMS`:
   ```bash
   sha256sum -c release_v7/SHA256SUMS
   ```

## Zenodo "New Version" Upload & Minting

1. Open the existing `v6` (`0.1.0`) record for `10.5281/zenodo.25585554` on Zenodo and choose **New version** (do **not** create an unrelated concept record).
2. Confirm GitHub-Zenodo integration ingests `.zenodo.json` (or upload the clean zip archive together with `release_v7/SHA256SUMS` and `release_v7/ro-crate-metadata.json` manually using `release_v7/ZENODO_V7_METADATA.json` as the InvenioRDM field reference).
3. Verify rendered Zenodo draft fields before clicking **Publish**:
   - Title matches `.zenodo.json`
   - Version is `0.2.0`
   - Publication date is `2026-12-29`
   - Resource type is `Software`
   - License is `mit` (`MIT`; note `codontrace-genesis` is `AGPL-3.0-or-later` in Notes)
   - Creator is `Jamei, Parvaz` with ORCID `0009-0002-9980-270X`
   - Relation `isNewVersionOf` points to `10.5281/zenodo.25585554` (`scheme: "doi"`)
   - Description and Notes display the full non-regulatory disclaimer
4. Publish only after final human review of the draft preview. Record the minted `<NEW_V7_DOI>` and concept DOI returned by Zenodo.

## Post-Mint Metadata Updates

1. Update `CITATION.cff` with the minted `<NEW_V7_DOI>` as the release DOI while keeping `10.5281/zenodo.25585554` strictly under `references[]` as the superseded `v6` (`0.1.0`) snapshot (never under top-level `identifiers`).
2. Update `README.md`, `VERSIONS.md`, and the release metadata constants inside `scripts/build_release_v7_manifest.py` (do **not** hand-edit generated `release_v7/ZENODO_V7_METADATA.json` or `release_v7/ro-crate-metadata.json` right before regenerating, or regeneration will overwrite them) to record `doi_status: "MINTED"`, `<NEW_V7_DOI>`, the concept DOI, and root `./` `identifier: "https://doi.org/<NEW_V7_DOI>"` while preserving `isBasedOn` -> `10.5281/zenodo.25585554`.
3. Update `scripts/verify_release_manifest.py` (and `tests/test_release_docs_consistency.py`) to expect the minted DOI and `doi_status: "MINTED"`.
4. Re-run `python scripts/build_release_v7_manifest.py --include-root-docs`, then run `python scripts/verify_release_manifest.py` and the full CI `ruff`/`pytest` commands.
5. Note: never overwrite archived `data/raw_v2/`, `data/raw_v3/`, `release_v6/`, or locked `STUDY_PLAN*.md` files.

## Final Independent Verification

1. Resolve `https://doi.org/<NEW_V7_DOI>` and verify landing page title, version, creator ORCID, license, and downloadable files.
2. Download the published zip from Zenodo into a clean directory, verify `release_v7/SHA256SUMS` matches 100%, and re-run `python scripts/verify_release_manifest.py`.
3. Verify `10.5281/zenodo.25585554` still resolves unchanged to `v6` (`0.1.0`).
