# Zenodo v7 (`0.2.0`) Release Checklist

> **Scope Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

- **Repository:** `https://github.com/Parvaz-Jamei/claimgate-esp32-s3-hil`
- **Target release version:** `0.2.0` (`v7`, dated `2026-12-31`)
- **Source HEAD prior to release metadata commit:** `4095f9c6d616fbace1f9a30fbf8a0d3e98c6a5bd`
- **Author:** Parvaz Jamei (`Independent Researcher, Mashhad, Iran`, `parvaz.nic@gmail.com`, ORCID `0009-0002-9980-270X`)
- **Concept DOI (all versions):** `10.5281/zenodo.25585553` (resolves to `v6` until `v7` is published)
- **Prior archived version:** `v6` (`0.1.0`, InvenioRDM resource type `Dataset`) at `10.5281/zenodo.25585554`
- **Target `v7` resource type:** `Software` (intentional `Dataset` -> `Software` transition; see below)
- **New `v7` DOI status:** `PENDING_MINTING` (do not write a placeholder DOI string into metadata files)
- **RO-Crate 1.1 descriptor location:** `ro-crate-metadata.json` at repository/ZIP root (NOT under `release_v7/`)
- **Manifest coverage (current staging run):** `190` files (`10,538,686` bytes)

> **CRITICAL WARNING — DO NOT enable the native GitHub-Zenodo webhook toggle:** `v6` (`10.5281/zenodo.25585554`, Concept DOI `10.5281/zenodo.25585553`) was uploaded manually. Enabling the native GitHub-Zenodo sync creates a **disconnected duplicate Concept DOI**. Always publish `v7` via **New version** directly on `10.5281/zenodo.25585554`, saving as a **Draft** (with **Reserve DOI**) until `main` is merged, `v0.2.0` is tagged, and the manuscript/figures are finalized.

## Pre-Release Verification (Local, Offline)

1. Confirm `pyproject.toml` `project.version` is `0.2.0` and matches `.zenodo.json`, `CITATION.cff`, `release_v7/ZENODO_V7_METADATA.json`, and root `ro-crate-metadata.json`.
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
   - `STUDY_PLAN.md`: `66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a`
   - `STUDY_PLAN_v2.md`: `541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3`
   - `STUDY_PLAN_v2_addendum.md`: `d0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f`
   - Confirm Stage 3 v1 and Stage 3b v2 are labeled **exploratory, post-hoc (outside locally locked protocols)** in every metadata file.
5. Confirm pinned upstream commits agree across `pyproject.toml`, `.github/workflows/ci.yml`, `firmware/**/platformio.ini`, `.zenodo.json`, `CITATION.cff`, `ro-crate-metadata.json`, and `release_v7/`:
   - `codontrace-genesis` (`AGPL-3.0-or-later`): pinned execution commit `66fe4585e96467639553e1819cceb35d64dedbdf` (Concept DOI `10.5281/zenodo.20336664`; `v0.3.0b37` `10.5281/zenodo.25818985`, tag `f72c9e9e7794328a9d7de752945efc405b9132c3`; historical `v0.3.0b36` `10.5281/zenodo.25490517`; earlier `v0.3.0b35` software archive DOI `10.5281/zenodo.25433064`)
   - `CodonTraceSwarm` `0.14.0` (`MIT`): `50f2d860f0e40da880b49d7bb7639e069d68b219`
   - `CodonTraceSwarm` `0.13.0` (`MIT`): `b1cd7dde492ac2a53a9c9bb42c33007b394e5551`
6. Check license separation statement: `claimgate-esp32-s3-hil` and `CodonTraceSwarm` are `MIT`; `codontrace-genesis` is `AGPL-3.0-or-later`.

## Packaging (Clean Filtered Release Archive)

1. Build `claimgate-esp32-s3-hil-v0.2.0.zip` strictly from `release_v7/SHA256SUMS` plus root `ro-crate-metadata.json` and `release_v7/` manifests. **Do NOT use bare `git archive`** — `.gitattributes` specifies `eol=lf` normalization only and defines no `export-ignore` rules, so `git archive` bundles tracked legacy/extra files including `analysis/` and `figures_*/` that belong strictly to `v6` (`10.5281/zenodo.25585554`).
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
   out = root / 'claimgate-esp32-s3-hil-v0.2.0.zip'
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

1. **Do NOT use the GitHub-Zenodo webhook.** Open the existing `v6` (`0.1.0`) record for `10.5281/zenodo.25585554` (Concept DOI `10.5281/zenodo.25585553`) on Zenodo and click **New version**.
2. Upload `claimgate-esp32-s3-hil-v0.2.0.zip` alongside `release_v7/SHA256SUMS` and root `ro-crate-metadata.json`, using `release_v7/ZENODO_V7_METADATA.json` as the InvenioRDM field reference (note: `.zenodo.json` intentionally omits `isNewVersionOf` to avoid Zenodo `400` validation errors on **New version**).
3. **Intentional resource-type transition (`Dataset` -> `Software`):** `v6` (`10.5281/zenodo.25585554`) was archived as InvenioRDM resource type `Dataset` (raw bare-wire capture bundle). `v7` (`0.2.0`) packages the full ClaimGate verification harness, firmware, tests, and immutable evidence contract, so its resource type is intentionally set to `Software` while referencing `v6` as `dataset`.
4. Save as a **Draft** and click **Reserve DOI** first. Verify all rendered draft fields before clicking **Publish** (do NOT publish until `feat/consume-extracted-libs` is merged to `main`, `v0.2.0` is tagged, and the manuscript/figures are finalized):
   - Title matches `.zenodo.json` (`claimgate-esp32-s3-hil v7: Non-clinical ESP32-S3 hardware-in-the-loop evidence auditing of zero-failure claims (ClaimGate + CodonTraceSwarm)`)
   - Version is `0.2.0`
   - Publication date is `2026-12-31`
   - Resource type is `Software`
   - License is `mit` (`MIT`; note `codontrace-genesis` is `AGPL-3.0-or-later` in Notes)
   - Creator is `Jamei, Parvaz` with affiliation `Independent Researcher, Mashhad, Iran` and ORCID `0009-0002-9980-270X`
   - Linked under existing Concept DOI `10.5281/zenodo.25585553` (same version stream as `10.5281/zenodo.25585554`)
   - Description and Notes display the full non-regulatory disclaimer, clean vs. faulted CP95 aggregation-unit bounds (`0/1,600`, `0/1,200`, `0/900`, `0/1`), and exploratory/post-hoc (outside locally locked protocols) label for Stage 3 v1 / 3b v2
5. Publish only after final human review of the draft preview. Record the minted `<NEW_V7_DOI>` and confirm Concept DOI remains `10.5281/zenodo.25585553`.

## Post-Mint Metadata Updates

1. Update `CITATION.cff` with the minted `<NEW_V7_DOI>` as the release DOI and place **both** Concept DOI `10.5281/zenodo.25585553` and minted `<NEW_V7_DOI>` in top-level `identifiers[]`, while keeping `10.5281/zenodo.25585554` strictly under `references[]` with `type: data` (per CFF 1.2.0 `definitions.reference.properties.type`) as the superseded `v6` (`0.1.0`) dataset archive (never under top-level `identifiers[]`).
2. Update `README.md`, `VERSIONS.md`, and the release metadata constants inside `scripts/build_release_v7_manifest.py` (do **not** hand-edit generated `release_v7/ZENODO_V7_METADATA.json` or root `ro-crate-metadata.json` right before regenerating, or regeneration will overwrite them) to record `doi_status: "MINTED"`, `<NEW_V7_DOI>`, Concept DOI `10.5281/zenodo.25585553`, and root `./` `identifier: "https://doi.org/<NEW_V7_DOI>"` while preserving `isBasedOn` -> `10.5281/zenodo.25585554`.
3. Update `scripts/verify_release_manifest.py` (and `tests/test_release_docs_consistency.py`) to expect the minted DOI and `doi_status: "MINTED"`.
4. Re-run `python scripts/build_release_v7_manifest.py`, then run `python scripts/verify_release_manifest.py` and the full CI `ruff`/`pytest` commands.
5. Note: never overwrite archived `data/raw_v2/`, `data/raw_v3/`, `release_v6/`, or locked `STUDY_PLAN*.md` files.

## Final Independent Verification

1. Resolve `https://doi.org/<NEW_V7_DOI>` and `https://doi.org/10.5281/zenodo.25585553`; verify landing page title, version, creator affiliation/ORCID, license, and downloadable files.
2. Download the published zip from Zenodo into a clean directory, verify `ro-crate-metadata.json` sits at ZIP root, verify `release_v7/SHA256SUMS` matches 100%, and re-run `python scripts/verify_release_manifest.py`.
3. Verify `10.5281/zenodo.25585554` still resolves unchanged to `v6` (`0.1.0`).
