# claimgate-esp32-s3-hil

Reproducibility code, Arduino firmware, and verification scripts for a non-clinical ESP32-S3 bare-wire PWM hardware-in-the-loop (HIL) benchmark targeting [`codontrace-genesis`](https://github.com/Parvaz-Jamei/codontrace-genesis) and [`CodonTraceSwarm`](https://github.com/Parvaz-Jamei/CodonTraceSwarm).

- **Author / Contact:** Parvaz Jamei (`parvaz.nic@gmail.com`)
- **Zenodo DOI:** `[DOI_PENDING]`
- **License:** `MIT` (see [LICENSE](LICENSE))
- **Scope:** Non-clinical bench-level software/HIL benchmark only. Not a medical device, SaMD, SiMD, IVD, or clinical study.

## Hardware Setup

| Property | Value |
|---|---|
| MCU board | `ESP32-S3 CAM (N16R8)`, `QFN56 rev v0.2` (`ESP.getChipRevision() == 0` under Arduino core `2.0.17`) |
| Memory | 16 MB Flash / 8 MB OPI PSRAM |
| USB-UART | CH343 on `COM14` (`115200 8N1`) |
| Analog hardware | **No internal DAC; no RC filter; no `analogRead()`** |
| Wiring | Single bare jumper wire **`GPIO21 -> GPIO1`** (`INPUT_PULLDOWN`, `IRAM_ATTR` edge capture) |
| Reserved pins | `GPIO35`, `GPIO36`, `GPIO37` untouched (Octal PSRAM) |
| Radio | Wi-Fi disabled and not required |

## Datasets

Raw hardware logs under `data/raw/` are gitignored and bundled separately in the Zenodo archive (see `src/hil_study/package_zenodo.py`). Synthetic smoke tests write only to `data/sim_smoke/` and are labeled `SYNTHETIC_SIM_SMOKE_ONLY`.

- **Primary dataset:** `data/raw/joint_30/` — 30 paired seeds x 3 arms x 288 steps (`25,920` steps), `CodonTraceSwarm 0.13.0` (`b1cd7dd`) `cts::LineFrame` CRC-16/CCITT-FALSE + `cts::LoopbackGuard` (`850..1150 Hz`).
- **Overhead comparison baseline:** `data/raw/live_01/` — identical protocol with raw unframed JSONL (CRC-off).
- **Auxiliary checks:** `joint_selftest_01/`, `joint_wdt_01/`, `joint_fault_stuck_low/`, `joint_fault_stuck_high/`, `joint_fault_freq_glitch/`, `selftest_01/`, `wdt_01/`, `hw_fault_*`, `power_check.json`, `swarm_bench_01211.json`.
- **Recomputed summary:** [analysis/live01_vs_joint30_summary.md](analysis/live01_vs_joint30_summary.md) and [analysis/live01_vs_joint30_summary.json](analysis/live01_vs_joint30_summary.json).

## Installation

Python `>=3.11` with local sibling checkouts of `codontrace-genesis` and `CodonTraceSwarm` (override Genesis path with `CODONTRACE_SRC`):

```powershell
pip install -e ".[dev,serial]"
```

Version pins and commit hashes are listed in [VERSIONS.md](VERSIONS.md).

## CLI Commands

### Synthetic smoke run (no hardware)

```powershell
python -m hil_study.run_power_check --output data/sim_smoke/power_check.json
python -m hil_study.runner --mode sim --crc16 --output-dir data/sim_smoke/run_01
python -m hil_study.build_bundle --run-dir data/sim_smoke/run_01
python -m hil_study.fault_suite --bundle data/sim_smoke/run_01/claimgate_bundle.json --output data/sim_smoke/fault_suite_report.json
python -m hil_study.heldout_faults --run-dir data/sim_smoke/run_01 --output data/sim_smoke/heldout_faults_report.json
python -m hil_study.make_figures --run-dir data/sim_smoke/run_01 --fault-report data/sim_smoke/fault_suite_report.json --heldout-report data/sim_smoke/heldout_faults_report.json --out-dir figures
```

### Live ESP32-S3 (`COM14`)

```powershell
arduino-cli --config-file E:\Isi\tools\arduino-cli\arduino-cli.yaml compile `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,FlashMode=qio,PartitionScheme=default_8MB,CDCOnBoot=default `
  --library E:\Isi\repos\CodonTraceSwarm `
  --output-dir firmware\esp32s3_hil\build_v2 `
  firmware\esp32s3_hil

arduino-cli --config-file E:\Isi\tools\arduino-cli\arduino-cli.yaml upload -p COM14 `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,FlashMode=qio,PartitionScheme=default_8MB,CDCOnBoot=default `
  --input-dir firmware\esp32s3_hil\build_v2

python -m hil_study.runner --mode serial --port COM14 --crc16 --selftest-only --output-dir data/raw/joint_selftest_01
python -m hil_study.runner --mode serial --port COM14 --crc16 --output-dir data/raw/joint_30
python -m hil_study.build_bundle --run-dir data/raw/joint_30
```

### Analysis, Zenodo dry-run inventory, and tests

```powershell
python -m hil_study.compare_runs --live-dir data/raw/live_01 --joint-dir data/raw/joint_30 --out-dir analysis
python -m hil_study.package_zenodo --output analysis/zenodo_package_inventory.json
pytest -v tests
```

## Layout

```text
claimgate-esp32-s3-hil/
├── README.md
├── VERSIONS.md
├── STUDY_PLAN.md                 # Locked pre-hardware protocol (SHA-256 preserved)
├── pyproject.toml
├── LICENSE
├── firmware/
│   ├── esp32s3_hil/              # PD loop + PWM capture + LoopbackGuard + LineFrame
│   └── swarm_s3_bench/           # CodonTraceSwarm codec/clock/scheduler bench sketch
├── src/hil_study/
│   ├── _platform.py              # Locates codontrace-genesis checkout
│   ├── protocol.py               # Locked constants and SHA-256 helpers
│   ├── bergman.py                # 3-state ODE, RK4 solver, host PD reference
│   ├── line_frame.py             # CRC-16/CCITT-FALSE codec matching cts/LineFrame.h
│   ├── journal.py                # HashChainedJournal subclass
│   ├── runner.py                 # sim / serial CLI (--crc16, --fault-mode, --wdt-test)
│   ├── run_power_check.py        # A-priori paired t-test power check
│   ├── build_bundle.py           # claimgate_bundle_v2 + RO-Crate + .zenodo.json draft
│   ├── fault_suite.py            # 16 baseline fault injections
│   ├── heldout_faults.py         # 5 locked held-out fault injections
│   ├── make_figures.py           # 300 DPI Matplotlib outputs
│   ├── compare_runs.py           # live_01 vs joint_30 digest/metric/timing summary
│   └── package_zenodo.py         # Dry-run Zenodo archive inventory and SHA-256 check
├── analysis/                     # Generated JSON/MD comparison and archive inventory
├── tests/                        # Unit, interop, and raw-integrity tests
├── data/raw/                     # Live hardware logs (gitignored; archived via Zenodo)
└── figures/, figures_joint_30/   # Rendered PNG figures (gitignored)
```
