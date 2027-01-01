# Pinned Platform Versions, Artifacts & Verification Scope

This companion study repository (`claimgate-esp32-s3-hil`) tracks exact software pins, firmware image SHA-256 digests, locked prospective protocol hashes, immutable dataset roles, and explicit `NOT_RUN` boundaries from `v6 (0.1.0)` through `v7 (0.2.0 prep)`.

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## `v6 (0.1.0)` to `v7 (0.2.0 prep)` Version Matrix

| Component | `v6 (0.1.0)` Baseline (`2026-12-24` Zenodo `pub_date`) | `v7 (0.2.0 prep)` Current | License | Note |
|---|---|---|---|---|
| `claimgate-esp32-s3-hil` | `0.1.0` (`v6` baseline) | `0.2.0` (`pyproject.toml`, `CITATION.cff`, `.zenodo.json`, `ro-crate-metadata.json`, `release_v7/`; `feat/consume-extracted-libs`, untagged; `4095f9c` prior to release metadata commit) | `MIT` | Version aligned across all metadata files; git tag cut & live Zenodo `Software` DOI minting pending |
| Zenodo DOI | `10.5281/zenodo.25585554` (`v6` `Dataset`; Concept DOI `10.5281/zenodo.25585553`) | Pending manual `New version` `Software` deposit under Concept DOI `10.5281/zenodo.25585553` | -- | `analysis/zenodo_package_inventory_v6.json` predates minting (`DOI_PENDING`); Concept DOI resolves to `v6` `Dataset` until `v7` publishes |
| `codontrace-genesis` | `v0.3.0b36+` (`f81e6cf3` / `db149df0` era) | `66fe4585e96467639553e1819cceb35d64dedbdf` (included in `v0.3.0b37`, `f72c9e9e`) | `AGPL-3.0-or-later` | Concept DOI `10.5281/zenodo.20336664`; `v0.3.0b37` `10.5281/zenodo.25818985` (`f72c9e9e`, PR `#171`, PyPI `32` releases; `ahead_by=15/behind_by=0` vs pinned `66fe4585`, zero changes to `zero_failure`/`line_frame`/`auditor`/`cusum`); historical `v0.3.0b36` `10.5281/zenodo.25490517`; earlier `v0.3.0b35` software archive `10.5281/zenodo.25433064` |
| `CodonTraceSwarm` | `0.13.0` (`b1cd7dd`) | Board 1: `0.13.0` (`b1cd7dd`); Board 2: `0.14.0` (`50f2d86`, annotated tag) | `MIT` | `50f2d860f0e40da880b49d7bb7639e069d68b219` |
| Arduino ESP32 core | `esp32:esp32 2.0.17` | `esp32:esp32 2.0.17` | Upstream | `#if ESP_ARDUINO_VERSION_MAJOR >= 3` compile guards exist; `v3.x` runtime `NOT_RUN` |
| GitHub Actions CI | Not present in `v6` | SHA-pinned `.github/workflows/ci.yml` (`actions/checkout@11d5960a...`, `setup-python@a26af69b...`) | -- | Python `3.12`, offline Ruff + 5 pytest modules + `verify_release_manifest.py` |

## Firmware Binary & Source SHA-256 Registry

| Stage / Role | Sketch Directory | Firmware Schema | Firmware / ELF SHA-256 (`HELLO.firmware_sha256`) | Source `.ino` SHA-256 | Hardware MAC |
|---|---|---|---|---|---|
| HIL v2 Single-Board (`R1-R3`) | `firmware/esp32s3_hil_v2/` | `hil_fw_v2` (commit `bf1cdf4`) | `cf0c14740ec2b1cdaf3314b0cbca37f79c016e85c19267ac517d6263de4512de` (ELF) | -- | `fc:01:2c:d2:2d:98` |
| Stage 2/3/3b Board 1 (DUT, frozen) | `firmware/esp32s3_hil_v2_dual_board1/` | `hil_dual_b1_v1` | `87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b` | `9fdb764a40e0f712bef60610c9c245ac1da4936abfe4ac1eca9d9fdda8d0e9f8` | `fc:01:2c:d2:08:44` |
| Stage 2 Board 2 (Guardian, frozen) | `firmware/esp32s3_hil_v2_dual_board2/` | `hil_dual_b2_v1` (`CHANGE`-ISR) | `ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911` | `4584104f38b5c3a9b246c1c86dc492f1cc068de6682beb15bb323df8c1d4d3d8` | `fc:01:2c:d2:2d:98` |
| Stage 3 v1 Board 2 (`MCPWM`, exploratory, post-hoc, outside locally locked protocols) | `firmware/esp32s3_hil_v3_dual_board2_mcpwm/` | `hil_dual_b2_mcpwm_v1` | `8897b04c4e8c0abe0a42bffad489bac3b47786fe8292d1ba59f009bb2f3b50b0` | (superseded by v2 source) | `fc:01:2c:d2:2d:98` |
| Stage 3b v2 Board 2 (`MCPWM`, exploratory, post-hoc, outside locally locked protocols) | `firmware/esp32s3_hil_v3_dual_board2_mcpwm/` | `hil_dual_b2_mcpwm_v2` | `5c8488bcae5990fa7035dacab8b1e95c76e558705db5f64a8e453263287b6616` | `8a5686c9178a952e2930918569c616b3242e527cb23f1424c39e36d539839933` | `fc:01:2c:d2:2d:98` |

Note on hardware role swap: `fc:01:2c:d2:2d:98` executed Stage 1 (`single_board_pwm`, R1-R3) and swapped to serve as Board 2 Guardian for Stages 2/3/3b; `fc:01:2c:d2:08:44` serves as Board 1 DUT in Stages 2/3/3b.

## Locked Prospective Protocol SHA-256 Digests

All three locked protocol documents use pure LF (`\n`, zero CRLF bytes) and remain verbatim and unmodified:

| File | Bytes | SHA-256 (raw == LF) | Status |
|---|---:|---|---|
| `STUDY_PLAN.md` | `12,029` | `66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a` | Frozen (`v6` pre-hardware spec) |
| `STUDY_PLAN_v2.md` | `15,206` | `541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3` | Frozen (`v2` prospective spec) |
| `STUDY_PLAN_v2_addendum.md` | `38,383` | `d0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f` | Frozen (`v2` addendum) |
| `STUDY_PLAN_v2_errata.md` | `5,448` | `29a538ec410d552ba872ef2406c4ad56f09002571997d7a8226fdaaa30e77882` | Dated errata (`2026-12-28`, non-mutating) |

## Dataset Roles, File Counts & Byte / Step Totals

| Location | Role | Files | Bytes | Steps | Status |
|---|---|---:|---:|---:|---|
| `data/raw/joint_eq_30/` + `midday_fault_eq_30/` | `v6` primary equilibrium-consistent cohort | Zenodo | Zenodo | `43,200` | Archived at `10.5281/zenodo.25585554` (gitignored locally) |
| `data/raw/joint_30/` + `midday_fault_30/` + `live_01/` + `midday_fault_01/` | `v6` frozen-`I_b`, unframed baseline & pilot | Zenodo | Zenodo | `69,984` | Archived (`113,184` total `v6` steps; `86,400` CRC-16 framed, `0` errors) |
| `data/raw_v2/single_board_pwm/` | HIL v2 Stage 1 Round 1 | `13` | `646,999` | `992` | `BENCH_EXECUTED`, immutable |
| `data/raw_v2/single_board_pwm_r2/` | HIL v2 Stage 1 Round 2 | `11` | `348,219` | `556` | `BENCH_EXECUTED`, immutable |
| `data/raw_v2/single_board_pwm_r3/` | HIL v2 Stage 1 Round 3 (post-extraction) | `20` | `467,411` | `800` | `BENCH_EXECUTED`, immutable (`2,348` pooled R1-R3 steps) |
| `data/raw_v2/dual_board_pwm_rc_ads1115/` | Stage 2 dual-board `CHANGE`-ISR (`pwm_rc_ads1115`) | `44` | `4,448,076` | `2,770` | `BENCH_EXECUTED`, immutable (`0` CRC errors; excl. `6` bad-CRC probes) |
| `data/raw_v3/dual_board_mcpwm_ads1115/stage3_mcpwm_silicon.json` | Stage 3 v1 `MCPWM` (`8897b04c`; exploratory, post-hoc, outside locally locked protocols) | `1` | `1,013,127` | -- | `BENCH_EXECUTED`, immutable (`SHA-256 3d840cab...6532b`) |
| `data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json` | Stage 3b v2 `MCPWM` (`5c8488bc`; exploratory, post-hoc, outside locally locked protocols) | `1` | `1,025,753` | `504` | `BENCH_EXECUTED`, immutable (`SHA-256 e783848a...14f73f`; + `6` bad-CRC checks) |

Derived analysis summaries:

- `analysis_v2/stage2_dual_board_summary.json`: `146,060 B`, SHA-256 `a78088fa7bb4693a05124ccf31f897a24a746cad9a0ee576222a31bb680f5cdb` (`stage2_dual_board_pwm_rc_ads1115_analysis_v3`).
- `analysis_v3/stage3_mcpwm_summary.json`: `28,551 B`, SHA-256 `d5c31b236474924bfcb393032a81c2f4cb8738829e79165c78c3ab07253da395` (`stage3_mcpwm_analysis_v1`).
- `analysis_v2/single_board_pwm_r3_summary.json`: `68,462 B`, SHA-256 `e9127598efc307b0cb494a88cc9c3cdff08e35a6f93e08e13eaa29432601d774` (`single_board_pwm_r3_pooled_analysis_v1`).

## ESP32-S3 Chip Revision Reporting Note

- `esptool` reports the silicon as **`ESP32-S3 (QFN56) revision v0.2`** (`N16R8`, `16 MB` flash, `8 MB` OPI PSRAM, CH343 USB-UART).
- Under Arduino core `esp32:esp32 2.0.17`, `ESP.getChipRevision()` truncates the minor revision and returns **`0`** (`HELLO.chip_rev == 0`). Both values are recorded verbatim without alteration.

## Generality Stress & Heap Probe Note (`v6` Auxiliary)

- `analysis/generality_s3_stress_result.json` records `pass: false` solely because `misc.heap_delta` is `-1672` bytes; `lineframe.roundtrips_ok` is `10000/10000` with `heap_delta: 0`, `errors_injected == errors_rejected == 1000`, all three `gpio_sweep` domains pass, `millis32_wrap_ok: true`, and `clock_rollback_latch: true`.
- `analysis/generality_heap_probe.json` isolates that `-1672 B` drop to a one-time lazy ESP32 `newlib _reent/_Balloc` allocation on the first extreme-exponent `std::strtod` input (`first_1e400_alone: -1672`, `second_1e400_alone: 0`, `no_extreme_exp: 0`, `pass2: 0`).

## Verification Status: Executed (`RUN`) vs Explicitly `NOT_RUN`

### Now `RUN` (previously `NOT_RUN` in `v6`)

- External passive RC low-pass filter (`R1 = 10.0 kOhm`, `C1 = 946.7 nF`) + `ADS1115` 16-bit I2C ADC readout (`pwm_rc_ads1115`).
- Dual-board physical separation (DUT Board 1 + Guardian Board 2, shared `GND` only, isolated `3V3` rails).
- Dual-channel `80 MHz` (`12.5 ns/tick`) `MCPWM_UNIT_0` hardware capture with chronological `CAP0`/`CAP1` merging and hardware-edge-anchored `MEASURE_RC_ON_CHANGE` timing (**exploratory, post-hoc, outside locally locked protocols**).
- Published `v6` (`0.1.0`) Zenodo `Dataset` deposit (`10.5281/zenodo.25585554`, Concept DOI `10.5281/zenodo.25585553`).

### Explicitly `NOT_RUN` / Open Boundaries

- Heterogeneous guardian MCU architectures (`RP2040`, `STM32`, or cross-vendor silicon); both current boards remain homogeneous `ESP32-S3-CAM N16R8` (`n = 1` board pair, `95.0000%` Clopper-Pearson upper bound at pair level).
- External DAC output (`MCP4725` or equivalent; ESP32-S3 has no internal DAC).
- Active loaded DMM measurement of `GPIO21` and `A0` under `d = 1023` PWM and oscilloscope capture of the `~+17 mV / 20 ms` `S3B-D` rise transient.
- Spare RC component swap (`d2_swap01`) and manual cold-USB unplug/replug session cycling (automated `120 ms` RTS resets used).
- Arduino-ESP32 core `v3.x` compile, flash, and on-silicon runtime verification (`2.0.17` only).
- Physical sensors, infusion pumps, wet-lab experiments, or clinical glucose-insulin trials.
- Wi-Fi, TLS, or MQTT broker transport (radio remained off in all campaigns).
- Regulatory clearance or certification (`fda_cleared`, `ce_marked`, `iec_62304_certified`, `asme_vv40_passed`).
- Live `v7` (`0.2.0`) Zenodo version upload and DOI minting (pending release cut).
