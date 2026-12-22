# claimgate-esp32-s3-hil

Standalone companion hardware-in-the-loop (HIL) validation study referencing the general-purpose [`codontrace-genesis`](https://github.com/Parvaz-Jamei/codontrace-genesis) (`v0.3.0b36`) and [`CodonTraceSwarm`](https://github.com/Parvaz-Jamei/CodonTraceSwarm) (`0.12.11`) platforms.

All domain-specific physics (Bergman minimal model ODE), dosing law (bounded PD controller), fault-injection suites, plotting code, and study artifacts live **here**, keeping the core platform repositories domain-agnostic.

## Honest Hardware Framing

| Item | Specification |
|---|---|
| Board | **ESP32-S3 CAM (N16R8, QFN56 rev v0.2)** |
| Flash / PSRAM | 16 MB Flash / **8 MB OPI PSRAM** |
| MAC | `fc:01:2c:d2:2d:98` |
| USB-UART bridge | CH343 on `COM14` (`115200 8N1`) |
| Internal DAC | **None** |
| RC analog filter | **None** |
| Loopback wiring | **Bare jumper wire `GPIO21 -> GPIO1`** (`INPUT_PULLDOWN`, `IRAM_ATTR` edge capture + `esp_timer_get_time()`) |
| Reserved pins (UNTOUCHED) | **`GPIO35`, `GPIO36`, `GPIO37`** (Octal PSRAM) |
| Wi-Fi | **Not required, not enabled** |
| `analogRead()` for PWM | **Not used** |

> **Data Integrity Separation:** `data/raw/` is intentionally **empty** (`.gitkeep` only) until live hardware acquisition runs on `COM14`. All local automated tests and smoke checks write strictly to `data/sim_smoke/` and label every JSON/CSV/figure artifact `SYNTHETIC_SIM_SMOKE_ONLY`. No experimental result is fabricated.

## Repository Structure

```text
claimgate-esp32-s3-hil/
├── README.md
├── STUDY_PLAN.md                         # Preregistered-style protocol locked pre-hardware
├── pyproject.toml
├── LICENSE
├── firmware/
│   ├── esp32s3_hil/esp32s3_hil.ino       # Core v3.x/v2.x PD controller + PWM loopback + fault hooks
│   └── swarm_s3_bench/swarm_s3_bench.ino # CodonTraceSwarm 0.12.11 on-silicon bench harness
├── src/hil_study/
│   ├── _platform.py                      # Resolves local codontrace-genesis v0.3.0b36 checkout
│   ├── protocol.py                       # Locked constants & STUDY_PLAN.md SHA-256 digest
│   ├── bergman.py                        # Bergman 3-state ODE, RK4 solver, 30 seeds, host PD ref
│   ├── journal.py                        # HashChainedJournal subclass (Genesis journal store)
│   ├── runner.py                         # CLI: --mode sim | --mode serial --port COM14
│   ├── run_power_check.py                # A-priori power analysis (codontrace.claimgate.power)
│   ├── build_bundle.py                   # claimgate_bundle_v2 + PIRT/risk bar + RO-Crate + .zenodo.json
│   ├── fault_suite.py                    # 16-case baseline fault-injection suite
│   ├── heldout_faults.py                 # Locked unseen held-out fault family (5 cases)
│   └── make_figures.py                   # 300 DPI publication Matplotlib figures (Fig 3 & Fig 4)
├── tests/                                # Pytest verification suite (sim-smoke only)
├── data/
│   ├── raw/                              # Empty (.gitkeep) until live COM14 run
│   └── sim_smoke/                        # Untracked synthetic smoke outputs
└── figures/                              # Untracked generated PNGs
```

## Quickstart (No Hardware Required — Synthetic Sim Smoke)

Make sure `E:\Isi\repos\codontrace-genesis\src` is available (auto-detected by `_platform.py`, or override with `CODONTRACE_SRC`):

```powershell
# 1. A-priori power check (before running experiments)
python -m hil_study.run_power_check --output data/sim_smoke/power_check.json

# 2. Full 30-seed synthetic loopback smoke run
python -m hil_study.runner --mode sim --output-dir data/sim_smoke/run_01

# 3. Build ClaimGate v2 bundle, audit, PIRT worksheet, RO-Crate, SHA256SUMS, .zenodo.json
python -m hil_study.build_bundle --run-dir data/sim_smoke/run_01

# 4. Run 16-case baseline fault suite + 5-case locked held-out fault family
python -m hil_study.fault_suite --bundle data/sim_smoke/run_01/claimgate_bundle.json --output data/sim_smoke/fault_suite_report.json
python -m hil_study.heldout_faults --run-dir data/sim_smoke/run_01 --output data/sim_smoke/heldout_faults_report.json

# 5. Render 300 DPI publication figures (explicitly watermarked as sim-smoke)
python -m hil_study.make_figures --run-dir data/sim_smoke/run_01 --fault-report data/sim_smoke/fault_suite_report.json --heldout-report data/sim_smoke/heldout_faults_report.json --out-dir figures

# 6. Run tests
pytest
```

## Live ESP32-S3 Compile, Flash & Run Commands (`COM14`)

Install `pyserial` (`pip install ".[serial]"`) and ensure `arduino-cli` has the `esp32:esp32` v3.x core installed. Connect a **bare jumper wire between `GPIO21` and `GPIO1`**, leaving `GPIO35`, `GPIO36`, and `GPIO37` open.

### 1. Main HIL Firmware (`esp32s3_hil.ino`)

```powershell
arduino-cli compile `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,CDCOnBoot=default `
  firmware/esp32s3_hil

arduino-cli upload -p COM14 `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,CDCOnBoot=default `
  firmware/esp32s3_hil

# Verify HELLO + GPIO21->GPIO1 PWM SELFTEST first
python -m hil_study.runner --mode serial --port COM14 --selftest-only --output-dir data/raw/selftest_01

# Full 30-seed x 3-arm x 288-step live hardware run
python -m hil_study.runner --mode serial --port COM14 --output-dir data/raw/live_01

# Controlled hardware task-watchdog reset verification (optional, triggers reboot)
python -m hil_study.runner --mode serial --port COM14 --wdt-test --output-dir data/raw/wdt_01
```

### 2. CodonTraceSwarm Bench Harness (`swarm_s3_bench.ino`)

Compiles directly against the unmodified sibling `CodonTraceSwarm` (`0.12.11`) checkout to test on-silicon compilation, depth-64 JSON rejection (`CommandError::Capacity`), zero-heap encoding (`heap_delta_bytes == 0`), `Millis32` wraparound/rollback, `MonitoredClock` latching, and `SampleScheduler` drop accounting:

```powershell
arduino-cli compile `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,CDCOnBoot=default `
  --library E:\Isi\repos\CodonTraceSwarm `
  firmware/swarm_s3_bench

arduino-cli upload -p COM14 `
  --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,CDCOnBoot=default `
  firmware/swarm_s3_bench
```

*Honest note on `CodonTraceSwarm` `0.12.11`:* `cts::Device::begin()` requires `SessionConfig.wifi = true` and `Device::hello()` hardcodes `"wifi":true` in its wire JSON. The bench sketch sets `wifi = true` solely to satisfy the codec precondition while keeping the Wi-Fi radio **off**, and reports `"wifi_flag_required_by_lib": true, "wifi_radio_enabled": false`.

## Scientific Boundaries

- This study evaluates **ClaimGate evidence-auditing mechanics** and **ESP32-S3 deterministic loopback integrity**, not clinical insulin dosing safety or therapeutic efficacy.
- A passing ClaimGate grade is a **claim ceiling** for the declared digital/HIL bundle, never regulatory clearance (`fda_cleared`, `ce_marked`, `iec_62304_certified`, and `asme_vv40_passed` remain blocked).
