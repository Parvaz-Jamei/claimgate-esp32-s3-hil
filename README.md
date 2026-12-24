# claimgate-esp32-s3-hil

Standalone reproducibility repository, Arduino firmware, fault-injection suites, and verification scripts for a non-clinical ESP32-S3 bare-wire PWM hardware-in-the-loop (HIL) benchmark targeting [`codontrace-genesis`](https://github.com/Parvaz-Jamei/codontrace-genesis) and [`CodonTraceSwarm`](https://github.com/Parvaz-Jamei/CodonTraceSwarm).

- **Author / Contact:** Parvaz Jamei (`parvaz.nic@gmail.com`)
- **Zenodo DOI:** `https://doi.org/10.5281/zenodo.25585554`
- **License:** `MIT` (see [LICENSE](LICENSE))
- **Scope:** Non-clinical bench-level HIL benchmark only. Not a medical device, SaMD, SiMD, IVD, or clinical study.

## Hardware Setup

| Property | Value |
|---|---|
| MCU board | `ESP32-S3 CAM (N16R8)`, `QFN56 rev v0.2` (`ESP.getChipRevision() == 0` under core `2.0.17`) |
| Memory | 16 MB Flash / 8 MB OPI PSRAM |
| USB-UART | CH343 on `COM14` (`115200 8N1`) |
| Analog path | **No internal DAC; no RC filter; no `analogRead()`** |
| Wiring | Single bare jumper wire **`GPIO21 -> GPIO1`** (`INPUT_PULLDOWN`, `IRAM_ATTR` edge capture) |
| Reserved pins | `GPIO35`, `GPIO36`, `GPIO37` untouched (Octal PSRAM) |
| Radio | Wi-Fi disabled and not required |

## Pinned Versions

| Component | Version / Tag | Commit | Note |
|---|---|---|---|
| `codontrace-genesis` | `v0.3.0b36+` (`main`) | `f81e6cf3` | ClaimGate auditor, `HashChainedJournal`, `ro-crate-metadata.json` exporter |
| `CodonTraceSwarm` | `0.13.0` (firmware pin) | `b1cd7dd` | Linked into `build_v2` firmware (`cts/LoopbackGuard.h`, `cts/LineFrame.h`); repo HEAD `ac9190e7` (docs/CI only) |
| Arduino ESP32 core | `esp32:esp32 2.0.17` | — | Local toolchain (`v3.x` compile/flash guards exist in source, runtime `NOT_RUN`) |
| Protocol lock | `STUDY_PLAN.md` | SHA-256 `66b76932...247a` | Frozen pre-hardware specification |

See [VERSIONS.md](VERSIONS.md) for full provenance and `NOT_RUN` scope.

## Live Hardware Datasets & Step Counts

Raw telemetry under `data/raw/` is gitignored and staged for Zenodo archiving via `src/hil_study/package_zenodo_v6.py`. Synthetic smoke runs write only to `data/sim_smoke/` (`SYNTHETIC_SIM_SMOKE_ONLY`).

| Dataset | Role | Framing / Guard | Steps | CRC Errors |
|---|---|---|---:|---:|
| `data/raw/joint_eq_30/` | **Primary cohort** (`I_b = u_basal / (n * V_I)`) | `LineFrame` CRC-16 + `LoopbackGuard` | `25,920` | `0` |
| `data/raw/midday_fault_eq_30/` | **Primary dynamic fault cohort** (exact `I_b`) | `LineFrame` CRC-16 + `LoopbackGuard` | `17,280` | `0` |
| `data/raw/joint_30/` | Archived frozen-`I_b` baseline | `LineFrame` CRC-16 + `LoopbackGuard` | `25,920` | `0` |
| `data/raw/midday_fault_30/` | Archived frozen-`I_b` dynamic fault run | `LineFrame` CRC-16 + `LoopbackGuard` | `17,280` | `0` |
| `data/raw/live_01/` | Unframed overhead comparison baseline | Raw JSONL (CRC-off) | `25,920` | n/a |
| `data/raw/midday_fault_01/` | Legacy 1-seed pilot (3 traces x 288) | `LineFrame` CRC-16 + `LoopbackGuard` | `864` | `0` |

Exact step-count totals:
- **Primary equilibrium-consistent cohort:** `43,200` steps (`joint_eq_30` + `midday_fault_eq_30`).
- **CRC-16 framed campaign steps (zero CRC errors):** `86,400` steps (`112,320 - 25,920`).
- **Five main campaign/cohort runs:** `112,320` steps (`live_01` + `joint_30` + `joint_eq_30` + `midday_fault_30` + `midday_fault_eq_30`).
- **Including legacy pilot `midday_fault_01` (`864`):** `113,184` steps.
- Separate auxiliary bench/fault artifacts (`joint_selftest_01/`, `joint_wdt_01/`, `joint_fault_*`, `selftest_01/`, `wdt_01/`, `hw_fault_*`, `power_check.json`, `swarm_bench_01211.json`) are excluded from the cohort counts above.

## Installation

Python `>=3.11` with local sibling checkouts of `codontrace-genesis` and `CodonTraceSwarm` (override Genesis location via `CODONTRACE_SRC`):

```powershell
pip install -e ".[dev,serial]"
```

## Quick Start

### Synthetic smoke check (no hardware)

```powershell
python -m hil_study.run_power_check --output data/sim_smoke/power_check.json
python -m hil_study.runner --mode sim --crc16 --output-dir data/sim_smoke/run_01
python -m hil_study.build_bundle --run-dir data/sim_smoke/run_01
python -m hil_study.fault_suite --bundle data/sim_smoke/run_01/claimgate_bundle.json --output data/sim_smoke/fault_suite_report.json
python -m hil_study.heldout_faults --run-dir data/sim_smoke/run_01 --output data/sim_smoke/heldout_faults_report.json
```

### Live ESP32-S3 (`COM14`, `build_v2`)

```powershell
arduino-cli --config-file E:\Isi\tools\arduino-cli\arduino-cli.yaml compile `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,FlashMode=qio,PartitionScheme=default_8MB,CDCOnBoot=default `
  --library E:\Isi\repos\CodonTraceSwarm `
  --output-dir firmware\esp32s3_hil\build_v2 `
  firmware\esp32s3_hil

arduino-cli --config-file E:\Isi\tools\arduino-cli\arduino-cli.yaml upload -p COM14 `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,FlashMode=qio,PartitionScheme=default_8MB,CDCOnBoot=default `
  --input-dir firmware\esp32s3_hil\build_v2

python -m hil_study.equilibrium_run --port COM14 --output-dir data/raw/joint_eq_30
python -m hil_study.v5_unified_eq --exp midday-eq-30 --port COM14 --midday-dir data/raw/midday_fault_eq_30
python -m hil_study.v5_unified_eq --exp analyze
```

### Release staging, post-DOI upgrade, and tests

```powershell
# Build v6 dry-run inventory + RO-Crate 1.1 metadata + SHA256SUMS (no upload)
python -m hil_study.package_zenodo_v6

# Verify Grade 4 -> Grade 5 promotion after Zenodo minting (dry-run only; writes to temp dir)
python -m hil_study.apply_zenodo_doi --doi 10.5281/zenodo.XXXXXXX --dry-run

# Apply minted DOI across repo metadata and submission_v6/ (live update after Zenodo publish)
python -m hil_study.apply_zenodo_doi --doi 10.5281/zenodo.XXXXXXX --submission-dir E:\Isi\submission_v6

# Unit, interop, and raw-integrity tests
pytest -v tests
```

## Layout

```text
claimgate-esp32-s3-hil/
├── README.md
├── VERSIONS.md
├── CITATION.cff
├── STUDY_PLAN.md                  # Frozen pre-hardware protocol
├── pyproject.toml
├── LICENSE                        # MIT
├── firmware/                      # esp32s3_hil/ and swarm_s3_bench/ sketches
├── src/hil_study/
│   ├── protocol.py, bergman.py    # Constants, RK4 ODE plant, host PD reference
│   ├── line_frame.py, journal.py  # CRC-16/CCITT-FALSE codec, HashChainedJournal
│   ├── runner.py, build_bundle.py # sim/serial runner, ClaimGate bundle & RO-Crate
│   ├── equilibrium_run.py         # Exact-equilibrium joint_eq_30 driver
│   ├── v5_unified_eq.py           # midday_fault_eq_30, audits, figures_v5 generator
│   ├── fault_suite.py             # 16 baseline fault injections
│   ├── heldout_faults.py          # 5 locked extra fault injections
│   ├── package_zenodo_v6.py       # Staged inventory + RO-Crate 1.1 + SHA256SUMS
│   └── apply_zenodo_doi.py        # Post-DOI Grade 4 -> Grade 5 updater
├── analysis/                      # Verified summary JSON/MD and package inventories
├── figures_v6/                    # Staged 300 DPI PNG figures (fig0..fig4)
├── tests/                         # Unit, LineFrame interop, and raw-integrity tests
├── data/raw/                      # Live hardware logs (gitignored; Zenodo archive)
├── data/sim_smoke/                # Synthetic smoke outputs (gitignored)
└── release_v6/                    # Staged RO-Crate 1.1 & SHA256SUMS (gitignored)
```
