# DOI Lineage, Provenance & Archival Contract

This document records every persistent identifier (DOI), immutable mirror commit, locked protocol digest, and verification command for `claimgate-esp32-s3-hil`.

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## 1. Persistent Identifier (DOI) & Tag Lineage

| Artifact | Version / Tag | Persistent Identifier / Commit | Status | Scope |
|---|---|---|---|---|
| `claimgate-esp32-s3-hil` (Concept) | All versions | [`10.5281/zenodo.25585553`](https://doi.org/10.5281/zenodo.25585553) | Active Concept DOI | Resolves to latest published version (currently `v6` `Dataset` until `v7` `Software` publishes) |
| `claimgate-esp32-s3-hil` (`v6`) | `0.1.0` (`2026-12-24`, `Dataset`) | [`10.5281/zenodo.25585554`](https://doi.org/10.5281/zenodo.25585554) | Published (`v6` `Dataset`) | Bare-wire `GPIO21 -> GPIO1` campaign (`113,184` total steps incl. pilot; `43,200` primary equilibrium-consistent cohort; `data/raw/` archived on Zenodo) |
| `claimgate-esp32-s3-hil` (`v7`) | `0.2.0` (`Software`, prep) | Pending manual Zenodo **`New version`** deposit under `10.5281/zenodo.25585553` | Not yet minted | Adds HIL v2 Stage 1 (`2,348` steps), Stage 2 dual-board (`2,770` steps), Stage 3/3b `MCPWM` (**exploratory, post-hoc, outside locally locked protocols**; `504` steps + `6` bad-CRC checks in Stage 3b), errata, CI, and updated docs |
| `codontrace-genesis` | `v0.3.0b37` (pinned execution commit `66fe4585`) | Concept: [`10.5281/zenodo.20336664`](https://doi.org/10.5281/zenodo.20336664); `v0.3.0b37`: [`10.5281/zenodo.25818985`](https://doi.org/10.5281/zenodo.25818985) (`f72c9e9e`, PR `#171`); `v0.3.0b36`: [`10.5281/zenodo.25490517`](https://doi.org/10.5281/zenodo.25490517); earlier `v0.3.0b35`: [`10.5281/zenodo.25433064`](https://doi.org/10.5281/zenodo.25433064); pinned execution commit `66fe4585e96467639553e1819cceb35d64dedbdf` | Published software archives (`AGPL-3.0-or-later`, PyPI `32` releases) | ClaimGate auditor, `HashChainedJournal`, `line_frame`, `zero_failure`, RO-Crate exporter |
| `CodonTraceSwarm` | `0.14.0` / `0.13.0` | Git tag `0.14.0` (`50f2d860f0e40da880b49d7bb7639e069d68b219`); tag `0.13.0` (`b1cd7dde492ac2a53a9c9bb42c33007b394e5551`) | Annotated git tags (`MIT`) | Board 2 (`0.14.0`) and Board 1 / Stage 1 (`0.13.0`) embedded C++11 headers |
| Author ORCID | -- | [`0009-0002-9980-270X`](https://orcid.org/0009-0002-9980-270X) | Active | Parvaz Jamei ([`Parvaz-Jamei`](https://github.com/Parvaz-Jamei), `parvaz.nic@gmail.com`) |

Note on `analysis/zenodo_package_inventory_v6.json`: this staged inventory JSON (`138` files, `dry_run_only: true`, `doi_status: "DOI_PENDING"`) captures the pre-mint dry-run state produced by `src/hil_study/package_zenodo_v6.py` before `10.5281/zenodo.25585554` was minted. Do not overwrite it; `src/hil_study/apply_zenodo_doi.py` handles post-mint metadata updates for future releases.

## 2. RO-Crate `1.1` Packaging

`src/hil_study/package_zenodo_v6.py` stages a lightweight RO-Crate `1.1` metadata package (`ro-crate-metadata.json`) and `SHA256SUMS` under the gitignored `release_v6/` directory without copying or mutating raw hardware logs. It explicitly excludes:

- `data/sim_smoke/` (synthetic smoke data)
- `firmware/**/build*/` (local build intermediates)
- `manuscript/`, `submission_v6/`, `release_v6/`, and `*.lock`

Reproduce the dry-run `v6` inventory check (when `data/raw/` is restored from Zenodo `10.5281/zenodo.25585554`):

```powershell
python -m hil_study.package_zenodo_v6
```

For `v7 (0.2.0)`, `scripts/build_release_v7_manifest.py` (defaulting to include root docs and `docs/`) deterministically emits **repository-root `ro-crate-metadata.json`** (RO-Crate `1.1` root descriptor placement, with `schema.org/sha256` context mapping) alongside `release_v7/` (`SHA256SUMS`, `ZENODO_V7_METADATA.json`, and `ZENODO_RELEASE_CHECKLIST.md`). Publish `v7` via Zenodo's **manual `New version` workflow** under Concept DOI `10.5281/zenodo.25585553` (changing resource type from `v6` **`Dataset`** to `v7` **`Software`**) -- **do NOT enable the native GitHub-Zenodo webhook**, which would mint a separate record and disconnect the Concept DOI lineage. `CITATION.cff` (`1.2.0`) keeps the prior `v6` DOI (`10.5281/zenodo.25585554`) under `references[]` until `v7` minting, and `.zenodo.json` uses SPDX `"license": "mit"`. `scripts/verify_release_manifest.py` validates `.zenodo.json`, `CITATION.cff`, repo-root RO-Crate `1.1` `@id` closure, locked protocol digests, firmware/commit pins, pure LF endings, and non-regulatory disclaimers:

```powershell
python scripts/build_release_v7_manifest.py
python scripts/verify_release_manifest.py
```

## 3. `research-notebook` Immutable Provenance Mirrors

Two immutable mirror commits in the sibling `research-notebook` archive preserve full bench snapshots alongside `SHA256SUMS.txt` manifests:

| Mirror Commit | Date | Files | Snapshot Folder Name (under `papers/01_.../`) | Contents |
|---|---|---:|---|---|
| `d1fdf1f` (`d1fdf1f19ba5a0158b8b2c086f3f755c42719700`) | `2026-12-28` | `52` | `HIL_v2_DualBoard_Silicon_2026-12-28/` | All `44` Stage 2 raw files, `SHA256SUMS.txt`, `STUDY_PLAN_v2_errata.md`, Stage 2 report/summary JSON, and Stage 2 scripts |
| `ff5a21a` (`ff5a21a440c5e2e44322f67c0d9bca0ef60d65c6`) | `2026-12-29` | `22` | `HIL_v3_DualBoard_MCPWM_Silicon_2026-12-28/` | Both Stage 3/3b raw JSONs, `SHA256SUMS.txt`, Stage 3/3b firmware, Stage 2 v3 audit updates, `pyproject.toml`, `.github/workflows/ci.yml`, `dual_board_v2.py`, `fault_free_frontier.py`, and `test_dual_board_v2.py` |

## 4. Locked Protocol & Raw Dataset SHA-256 Verification

Run these exact offline commands from the repository root to confirm byte-for-byte integrity:

```powershell
# Locked prospective protocol specs (raw SHA-256 == LF SHA-256; 0 CRLF bytes)
python -c "
import hashlib, pathlib
expected = {
    'STUDY_PLAN.md': '66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a',
    'STUDY_PLAN_v2.md': '541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3',
    'STUDY_PLAN_v2_addendum.md': 'd0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f',
    'STUDY_PLAN_v2_errata.md': '29a538ec410d552ba872ef2406c4ad56f09002571997d7a8226fdaaa30e77882',
    'analysis_v2/single_board_pwm_r3_summary.json': 'e9127598efc307b0cb494a88cc9c3cdff08e35a6f93e08e13eaa29432601d774',
    'analysis_v2/stage2_dual_board_summary.json': 'a78088fa7bb4693a05124ccf31f897a24a746cad9a0ee576222a31bb680f5cdb',
    'analysis_v3/stage3_mcpwm_summary.json': 'd5c31b236474924bfcb393032a81c2f4cb8738829e79165c78c3ab07253da395',
    'data/raw_v3/dual_board_mcpwm_ads1115/stage3_mcpwm_silicon.json': '3d840cab074f303058b4824776ea60053406eaa46dfaf8cd76f86fe4bdf6532b',
    'data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json': 'e783848a80aebcc4fda87acc70e7959a6bf89214043533169a9456144914f73f',
}
for rel, exp in expected.items():
    data = pathlib.Path(rel).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    assert got == exp, f'{rel}: {got} != {exp}'
    assert b'\r\n' not in data, f'{rel}: contains CRLF'
print(f'Verified {len(expected)}/{len(expected)} locked/summary/raw SHA-256 digests (pure LF).')
"

# Verify all 44 immutable Stage 2 raw files against analysis_v2/stage2_dual_board_summary.json
python -c "
import hashlib, json, pathlib
s2 = json.loads(pathlib.Path('analysis_v2/stage2_dual_board_summary.json').read_text(encoding='utf-8'))
root = pathlib.Path('data/raw_v2/dual_board_pwm_rc_ads1115')
for row in s2['source_file_manifest']:
    got = hashlib.sha256((root / row['file']).read_bytes()).hexdigest()
    assert got == row['sha256'], f\"{row['file']}: {got} != {row['sha256']}\"
print(f\"Verified {len(s2['source_file_manifest'])}/44 Stage 2 raw files.\")
"
```

## 5. How `ClaimGate JSON + SHA-256` Bounds Claims

The machine-readable ClaimGate JSON bundle paired with SHA-256 digests acts as a deterministic provenance gate for **human peer reviewers** and **downstream automated scientific review pipelines**:

- **Verifiable inputs, not prose assertions:** Every reported fault-detection count, zero-failure upper bound, and metrology statistic maps back to hashed raw JSON/JSONL records, pinned firmware binaries, and a locked prospective protocol digest.
- **Explicit separation of evidence classes:** `BENCH_EXECUTED` hardware measurements cannot be silently merged with `SIM_PHYSICS_MODEL_NOT_BENCH` analytical models or `SYNTHETIC_SIM_SMOKE_ONLY` tests.
- **Mandatory boundary disclosure:** Bundle outputs embed aggregation-unit limits (`n = 1` physical board pair gives `95.0000%` Clopper-Pearson upper bound vs Stage 2 `non_blind` all-step dependent `0/1,200 = 0.2493%` [`381.0x`; `900` faulted + `300` clean `mode=0`, faulted-only `0/900 = 0.3323%` / `285.9x`] and Stage 1 pooled all-step dependent `0/1,600 = 0.1871%` [`507.9x`; `1,200` faulted + `400` clean `mode=0`, faulted-only `0/1,200 = 0.2493%` / `381.0x`]), blind-zone outcomes, exploratory vs. confirmatory tags (per Erratum 1, and for Stage 3/3b `MCPWM`), and blocked regulatory predicates.
- **No language-model benchmark claimed:** `claimgate-esp32-s3-hil` validates deterministic embedded/statistical provenance and does **not** evaluate or claim benchmark performance on language models or autonomous reasoning systems.
