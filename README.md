# claimgate-esp32-s3-hil

Quantitative verification of fault-free (zero-failure) claims in medical hardware-in-the-loop (HIL) testing: standalone reproducibility repository, Arduino/PlatformIO firmware, fault-injection suites, statistical analyzers, and `SHA-256` machine-auditable evidence contract (`ClaimGate` + [`codontrace-genesis`](https://github.com/Parvaz-Jamei/codontrace-genesis) + [`CodonTraceSwarm`](https://github.com/Parvaz-Jamei/CodonTraceSwarm)). Motivated by a companion retrospective audit of reporting gaps in closed-loop validation literature (this repository tests deterministic embedded and statistical provenance contracts, not language-model benchmarks).

- **Author / Affiliation / Maintainer:** Parvaz Jamei — Independent Researcher, Mashhad, Iran ([`Parvaz-Jamei`](https://github.com/Parvaz-Jamei), `parvaz.nic@gmail.com`)
- **ORCID:** [`0009-0002-9980-270X`](https://orcid.org/0009-0002-9980-270X)
- **Zenodo Concept DOI (all versions):** [`https://doi.org/10.5281/zenodo.25585553`](https://doi.org/10.5281/zenodo.25585553) (currently resolves to `v6` Dataset until `v7` Software publishes)
- **Archived Release (`v6` / `0.1.0`, `Dataset`):** [`https://doi.org/10.5281/zenodo.25585554`](https://doi.org/10.5281/zenodo.25585554) (`v7` / `0.2.0` `Software` version DOI pending)
- **Repository License:** `MIT` (see [LICENSE](LICENSE)); see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the multi-repository licensing boundary (`codontrace-genesis` is `AGPL-3.0-or-later`; `CodonTraceSwarm` is `MIT`)

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## Three Real-Silicon Verification Layers

This repository progresses across three measured ESP32-S3-CAM (`N16R8`, `QFN56 rev v0.2`, `16 MB` flash, `8 MB` OPI PSRAM, Wi-Fi disabled) verification layers:

| Layer | Topology & Capture Engine | Immutable Dataset | Steps | Key Result |
|---|---|---|---:|---|
| **Stage 1 (`v6` archived + HIL v2 `single_board_pwm`)** | Single board, bare jumper `GPIO21 -> GPIO1` (`v6`) or `GPIO21 -> R_prot -> GPIO1` (`HIL v2 R1-R3`), software `CHANGE`-ISR | `v6` `data/raw/` (Zenodo `25585554`, gitignored); `data/raw_v2/single_board_pwm{,_r2,_r3}/` (`44` files) | `113,184` (`v6` incl. `864` pilot); `2,348` (`HIL v2 R1-R3`) | `0` CRC-16 errors (`86,400` framed `v6` steps); exposed `/1024` LEDC wrap and `2.44-3.42 us` software-ISR aliasing cliff |
| **Stage 2 (`pwm_rc_ads1115`, dual-board)** | Board 1 DUT (`COM6` example) `-> R1/C1` RC filter + `ADS1115 @ 0x48` (`8x`, `860 SPS`) + `R_prot ->` Board 2 Guardian (`COM14` example), software `CHANGE`-ISR | `data/raw_v2/dual_board_pwm_rc_ads1115/` (`44` files, `4,448,076 B`) | `2,770` (`1,720` JSONL + `1,050` diag; excl. `6` bad-CRC probes) | Pooled `nonblind` `30x40`: `TP=900, FP=0, FN=0, TN=300` (session exact McNemar `30/0`, `p=1.8626e-09`); `blind` `10x40`: `TP=100, FP=0, FN=200, TN=100`; `0` CRC errors |
| **Stage 3 / 3b (`MCPWM` dual-board — exploratory, post-hoc, outside locally locked protocols)** | Zero rewiring vs Stage 2; Board 2 upgraded to dual-channel `MCPWM_UNIT_0` (`80 MHz`, `12.5 ns/tick`, `CAP0` rising + `CAP1` falling, chronological merge) and edge-anchored `MEASURE_RC_ON_CHANGE` | `data/raw_v3/dual_board_mcpwm_ads1115/` (`2` files, `2,038,880 B`) | `504` (Stage 3b) + `6` bad-CRC checks | `hmin0 = 0/20` on all `12/12` cliff cases; `m3_d1` (`0.488 us`), `m3_d5` (`2.441 us`), `m3_d1018` (`2.930 us`), `m3_d1022` (`0.977 us`) caught `20/20`; `dc1_m0` blind FP `0/3`; `cap_overflow = 0`; `d=1022->1023` jump `+6.383 mV` (`2.016` ticks) |

Stage 3 v1 and Stage 3b v2 are **exploratory, post-hoc** (outside locally locked protocols `STUDY_PLAN_v2.md` and `STUDY_PLAN_v2_addendum.md`) hardware upgrades executed after inspecting Stage 2 residuals and aliasing limits; they do not replace the locked prospective cohorts (`STUDY_PLAN.md`, `STUDY_PLAN_v2.md`, `STUDY_PLAN_v2_addendum.md`).

### Aggregation-Unit `0/N` Bounds & Homogeneous-Silicon Limitation

Treating dependent steps as independent trials severely understates one-sided 95% Clopper-Pearson failure upper bounds. Because **25%** of interior sweep steps are clean `mode=0` steps (not fault injections), never interpret the pooled `0/1,600` or `0/1,200` denominators as fault-escape bounds without also reporting the faulted-only rows:

| Cohort / Aggregation Unit | Observed (`0/N`) | One-Sided 95% CP Upper | Optimism vs `n = 1` Unit |
|---|---:|---:|---:|
| Stage 1 pooled dependent interior steps (`1,200` faulted + `400` clean `mode=0`) | `0 / 1,600` | `0.1871%` | **`507.9x`** |
| Stage 1 pooled faulted-only steps (`mode=1/2/3`, dependent) | `0 / 1,200` | `0.2493%` | **`381.0x`** |
| Stage 2 pooled `non_blind` dependent steps (`900` faulted + `300` clean `mode=0`) | `0 / 1,200` | `0.2493%` | **`381.0x`** |
| Stage 2 pooled `non_blind` faulted-only steps (`mode=1/2/3`, dependent) | `0 / 900` | `0.3323%` | **`285.9x`** |
| Stage 1 automated RTS/post-flash sessions (`n = 1` board) | `0 / 40` | `7.2158%` | `13.2x` |
| Stage 2 automated RTS sessions (`n = 1` pair) | `0 / 30` | `9.5034%` | `10.0x` |
| **Independent physical board / board pair** | **`0 / 1`** | **`95.0000%`** | `1.0x` |

Both boards use the **same `ESP32-S3-CAM N16R8` architecture** (`n = 1` DUT, `n = 1` Guardian); common-mode silicon defects are **not** excluded, and heterogeneous guardian MCUs (`RP2040`/`STM32`) remain `NOT_RUN`.

Detailed reports: [STAGE2_DUAL_BOARD_BENCH_REPORT.md](analysis_v2/STAGE2_DUAL_BOARD_BENCH_REPORT.md), [STAGE3_MCPWM_BENCH_REPORT.md](analysis_v3/STAGE3_MCPWM_BENCH_REPORT.md), and [SINGLE_BOARD_V2_R3_BENCH_REPORT.md](analysis_v2/SINGLE_BOARD_V2_R3_BENCH_REPORT.md). Prospective locked protocols remain unmodified; see [STUDY_PLAN_v2_errata.md](STUDY_PLAN_v2_errata.md) for dated Stage 2/3 audit errata.

## Pinned Versions & Licensing

| Component | Version / Tag | Commit | License | Persistent Identifier |
|---|---|---|---|---|
| `claimgate-esp32-s3-hil` | `0.1.0` (`v6` baseline); `0.2.0` (`pyproject.toml`, `CITATION.cff`, `.zenodo.json`, `ro-crate-metadata.json`, `release_v7/`) | `feat/consume-extracted-libs` (untagged; `4095f9c` prior to release prep; see `VERSIONS.md`) | `MIT` | Concept: [`10.5281/zenodo.25585553`](https://doi.org/10.5281/zenodo.25585553); `v6` (`Dataset`): [`10.5281/zenodo.25585554`](https://doi.org/10.5281/zenodo.25585554); `v7` (`Software`): tag & DOI pending |
| `codontrace-genesis` | `v0.3.0b37` (pinned execution commit `66fe4585`) | `66fe4585e96467639553e1819cceb35d64dedbdf` | `AGPL-3.0-or-later` | Concept: [`10.5281/zenodo.20336664`](https://doi.org/10.5281/zenodo.20336664); `v0.3.0b37`: [`10.5281/zenodo.25818985`](https://doi.org/10.5281/zenodo.25818985) (`f72c9e9e`); `v0.3.0b36`: [`10.5281/zenodo.25490517`](https://doi.org/10.5281/zenodo.25490517); earlier `v0.3.0b35`: [`10.5281/zenodo.25433064`](https://doi.org/10.5281/zenodo.25433064) |
| `CodonTraceSwarm` | `0.14.0` (Board 2); `0.13.0` (Board 1 / Stage 1) | `50f2d86` (`0.14.0`); `b1cd7dd` (`0.13.0`) | `MIT` (`LICENSE`) | Git tags `0.14.0`, `0.13.0` |
| Arduino ESP32 core | `esp32:esp32 2.0.17` | -- | Upstream | Local build toolchain (`v3.x` runtime `NOT_RUN`) |

See [VERSIONS.md](VERSIONS.md) for firmware binary SHA-256 digests, locked protocol hashes, chip-revision notes, and explicit `NOT_RUN` boundaries.

## Quick Start (Offline, No Hardware Required)

Python `>=3.11` and a local checkout of `codontrace-genesis` at commit `66fe4585e96467639553e1819cceb35d64dedbdf` (or `pip install -e ".[dev,serial,codontrace]"`) are required.

```powershell
# 1. Install editable package with dev (pytest + ruff + pyyaml) and serial extras
pip install -e ".[dev,serial]"

# 2. Point to sibling codontrace-genesis checkout
$env:CODONTRACE_SRC = "<path-to-codontrace-genesis>\src"

# 3. Run CI lint check from repository root (mirrors .github/workflows/ci.yml)
ruff check --no-cache `
  src/hil_study/dual_board_v2.py `
  src/hil_study/fault_free_frontier.py `
  scripts/analyze_stage2_dual_board.py `
  scripts/run_stage2_dual_board_campaign.py `
  scripts/run_stage3_mcpwm_campaign.py `
  scripts/run_stage3b_mcpwm_campaign.py `
  scripts/analyze_stage3_mcpwm.py `
  scripts/build_release_v7_manifest.py `
  scripts/verify_release_manifest.py `
  tests/test_dual_board_v2.py `
  tests/test_release_docs_consistency.py

# 4. Run offline unit, interop, and release-consistency tests (no live hardware)
pytest -q tests/test_dual_board_v2.py tests/test_protocol_v2.py tests/test_lineframe_interop.py tests/test_fault_free_frontier.py tests/test_release_docs_consistency.py

# 5. Verify v7 (0.2.0) release metadata, repo-root RO-Crate 1.1, SHA256SUMS & locked protocols
python scripts/verify_release_manifest.py

# 6. Verify immutable Stage 2 raw file SHA-256 checksums
python -c "import hashlib, json, pathlib; s2=json.loads(pathlib.Path('analysis_v2/stage2_dual_board_summary.json').read_text(encoding='utf-8')); d=pathlib.Path('data/raw_v2/dual_board_pwm_rc_ads1115'); bad=[r['file'] for r in s2['source_file_manifest'] if hashlib.sha256((d/r['file']).read_bytes()).hexdigest()!=r['sha256']]; assert not bad, bad; print('Stage 2 OK:', len(s2['source_file_manifest']), 'files')"
```

For full clean-machine setup, `arduino-cli` / `esptool` flashing, regenerating analysis JSON summaries, and live campaign commands, see [REPRODUCING.md](REPRODUCING.md). For verified wiring, multimeter metrology, and electrical safety limits, see [docs/HARDWARE_SETUP.md](docs/HARDWARE_SETUP.md).

## Documentation Map

- [REPRODUCING.md](REPRODUCING.md) -- Offline tests, manifest checks, firmware build/flash, campaign runners, troubleshooting.
- [VERSIONS.md](VERSIONS.md) -- `v6 (0.1.0) -> v7 (0.2.0 prep)` pin matrix, firmware/protocol SHA-256s, `NOT_RUN` scope.
- [CHANGELOG.md](CHANGELOG.md) -- Release history in Keep a Changelog `1.1.0` format.
- [CONTRIBUTING.md](CONTRIBUTING.md) -- Locked artifacts policy, LF endings, lint/test gates, scope rules.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) -- Three-repo diagram, licensing boundary, no fault-mode-leakage contract.
- [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md) -- Schemas, units, ranges/enums, and sentinels for all raw and summary JSON/JSONL datasets.
- [docs/DOI_AND_PROVENANCE.md](docs/DOI_AND_PROVENANCE.md) -- DOI lineage, RO-Crate `1.1`, notebook mirrors, ClaimGate JSON + SHA-256 contract.
- [docs/HARDWARE_SETUP.md](docs/HARDWARE_SETUP.md) -- Wiring tables for Stages 1/2/3/3b, DMM readings, and ESP32-S3 / ADS1115 safety limits.

Run `python scripts/reproduce_offline.py` for one-command offline reproduction (all 5 analysis scripts, semantic JSON parity, `verify_release_manifest.py`, and the 5 core `pytest` suites; dependencies pinned in `constraints.txt`, per-file SPDX licenses in `REUSE.toml`).

## Repository Layout

```text
claimgate-esp32-s3-hil/
├── README.md
├── VERSIONS.md
├── REPRODUCING.md
├── CHANGELOG.md
├── CONTRIBUTING.md
├── .zenodo.json                   # Classic Zenodo deposit metadata for v7 (0.2.0, license: "mit")
├── CITATION.cff                   # CFF 1.2.0 metadata (v0.2.0; prior v6 DOI in references[])
├── LICENSE                        # MIT
├── pyproject.toml                 # Package metadata (version 0.2.0) & pinned codontrace extra
├── STUDY_PLAN.md                  # Locked v6 pre-hardware protocol
├── STUDY_PLAN_v2.md               # Locked v2 prospective protocol
├── STUDY_PLAN_v2_addendum.md      # Locked v2 statistical/hardware addendum
├── STUDY_PLAN_v2_errata.md        # Dated Stage 2/3 audit errata (2026-12-28)
├── .github/workflows/ci.yml       # SHA-pinned Ruff & offline pytest workflow
├── docs/
│   ├── ARCHITECTURE.md
│   ├── DOI_AND_PROVENANCE.md
│   └── HARDWARE_SETUP.md
├── firmware/
│   ├── esp32s3_hil/               # Stage 1 v6 bare-wire firmware
│   ├── esp32s3_hil_v2/            # HIL v2 single-board PWM firmware (bf1cdf4)
│   ├── esp32s3_hil_v2_dual_board1/ # Frozen Board 1 DUT (87f34060...)
│   ├── esp32s3_hil_v2_dual_board2/ # Frozen Stage 2 CHANGE-ISR Guardian (ec11abac...)
│   ├── esp32s3_hil_v3_dual_board2_mcpwm/ # Stage 3/3b 80 MHz MCPWM Guardian
│   └── swarm_s3_bench/            # Standalone CodonTraceSwarm bench sketch
├── src/hil_study/                 # Host transport, ODE plant, stats, bundle/Zenodo tools
│   ├── _platform.py               # Fail-closed codontrace-genesis loader
│   ├── line_frame.py              # Shim -> codontrace.swarm.transport.line_frame
│   ├── fault_free_frontier.py     # Shim + GUM/physics -> codontrace.claimgate.zero_failure
│   ├── dual_board_v2.py           # Dual-board protocol client, metrics, simulator
│   ├── single_board_v2.py         # Single-board v2 protocol client
│   ├── build_bundle.py, build_bundle_v2.py # ClaimGate & RO-Crate bundle builders
│   └── package_zenodo_v6.py, apply_zenodo_doi.py # Release staging & DOI updater
├── scripts/
│   ├── analyze_single_board_v2{,_r2,_r3}.py
│   ├── run_stage2_dual_board_campaign.py, analyze_stage2_dual_board.py
│   ├── run_stage3_mcpwm_campaign.py, run_stage3b_mcpwm_campaign.py, analyze_stage3_mcpwm.py
│   └── build_release_v7_manifest.py, verify_release_manifest.py
├── tests/                         # 12 pytest modules (offline unit, interop, release consistency)
├── analysis/                      # v6 summary JSON/MD & Zenodo inventory manifests
├── analysis_v2/                   # Single-board R1-R3 & Stage 2 reports + summaries
├── analysis_v3/                   # Stage 3/3b MCPWM report + summary JSON
├── figures_{joint_30,tier1,v3,v4,v5,v6}/ # Generated PNG figures
├── data/
│   ├── raw/                       # v6 raw logs (gitignored; archived at DOI 25585554)
│   ├── raw_v2/                    # HIL v2 single-board R1-R3 & Stage 2 dual-board logs
│   ├── raw_v3/                    # Stage 3 & Stage 3b MCPWM JSON logs
│   └── sim_smoke/                 # Synthetic smoke outputs (gitignored)
├── release_v6/                    # Local staged v6 RO-Crate 1.1 & SHA256SUMS (gitignored)
├── release_v7/                    # v7 (0.2.0) SHA256SUMS, Zenodo metadata & checklist
└── ro-crate-metadata.json         # Repository-root RO-Crate 1.1 descriptor (v7 / 0.2.0)
```
