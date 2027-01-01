# Changelog

All notable changes to `claimgate-esp32-s3-hil` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) (`1.1.0`), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## [Unreleased]

Target release **`0.2.0` (`v7`, Zenodo DOI pending)** consolidating HIL v2 (`single_board_pwm` R1-R3), Stage 2 (`dual_board_pwm_rc_ads1115`), Stage 3/3b (`dual_board_mcpwm_ads1115`), library extraction, audit fixes, SHA-pinned CI, release metadata, and developer documentation.

### Added
- Developer and reproducibility documentation suite (`REPRODUCING.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `docs/ARCHITECTURE.md`, `docs/DATA_DICTIONARY.md`, `docs/DOI_AND_PROVENANCE.md`, `docs/HARDWARE_SETUP.md`), `constraints.txt` dependency pins, `REUSE.toml` SPDX licensing map, and `scripts/reproduce_offline.py` one-command verifier aligned with `v7 (0.2.0 prep)`.
- Release metadata and manifest validator for `v7 (0.2.0)` (`.zenodo.json`, updated `CITATION.cff` `1.2.0`, repository-root `ro-crate-metadata.json` per RO-Crate `1.1`, `release_v7/`, `scripts/build_release_v7_manifest.py` defaulting to include root docs and `docs/`, `scripts/verify_release_manifest.py`, `tests/test_release_docs_consistency.py`), linked to Concept DOI `10.5281/zenodo.25585553` (`v6` `Dataset` `10.5281/zenodo.25585554` -> planned `v7` `Software`).
- Stage 1 HIL v2 single-board campaign (`data/raw_v2/single_board_pwm{,_r2,_r3}/`: `44` immutable files, `2,348` steps across Rounds 1-3) and analyzers (`scripts/analyze_single_board_v2{,_r2,_r3}.py`), exposing the `/1024` LEDC wrap modulus and the `2.44-3.42 us` software `CHANGE`-ISR aliasing cliff.
- Stage 2 dual-board `pwm_rc_ads1115` firmware (`firmware/esp32s3_hil_v2_dual_board1/`, `firmware/esp32s3_hil_v2_dual_board2/`), campaign runner (`scripts/run_stage2_dual_board_campaign.py`), analyzer (`scripts/analyze_stage2_dual_board.py`), immutable dataset (`44` files, `2,770` real-silicon `STEP` records), and report (`analysis_v2/STAGE2_DUAL_BOARD_BENCH_REPORT.md`).
- Stage 3 v1 and Stage 3b v2 (**exploratory, post-hoc, outside locally locked protocols**) dual-channel `80 MHz` (`12.5 ns/tick`) `MCPWM_UNIT_0` Guardian firmware (`firmware/esp32s3_hil_v3_dual_board2_mcpwm/`), runners (`scripts/run_stage3_mcpwm_campaign.py`, `scripts/run_stage3b_mcpwm_campaign.py`), analyzer (`scripts/analyze_stage3_mcpwm.py`), immutable datasets (`stage3_mcpwm_silicon.json`, `stage3b_mcpwm_silicon.json`; `504` steps + `6` CRC-16 checks in Stage 3b), and report (`analysis_v3/STAGE3_MCPWM_BENCH_REPORT.md`).
- Hardware-edge-anchored `MEASURE_RC_ON_CHANGE` command in Stage 3b v2, recording on-chip `adc_t_start_us` and `adc_t_end_us` timestamps and surfacing the `M2` step-rail rise transient finding (`dV = +17.301 mV`, `t_cut = 20.133 ms`, `dBIC = -114.64`, awaiting oscilloscope capture).
- Direct empirical verification of the `arduino-esp32 2.0.17` `d=1023 -> 1024` LEDC promotion (`+6.347 mV` in Stage 3 v1; `+6.383 mV = 2.016 ticks` in Stage 3b v2) and cross-run falsification of a static `d*(1-d)` bow (`b2` dropping from `-2.938 mV` in Stage 2 to `-0.893 mV` in Stage 3 v1 to `+0.000 mV` in Stage 3b v2).
- Locked prospective protocol docs (`STUDY_PLAN_v2.md`, `STUDY_PLAN_v2_addendum.md`) and dated audit errata (`STUDY_PLAN_v2_errata.md`, `2026-12-28`).
- `research-notebook` immutable provenance mirrors at `d1fdf1f` (Stage 2) and `ff5a21a` (Stage 3/3b).
- SHA-pinned GitHub Actions workflow (`.github/workflows/ci.yml`) running `ruff`, offline `pytest` (including `test_release_docs_consistency.py`), and `verify_release_manifest.py` on Python `3.12` (unused `pandas` removed from CI install specification).
- Tagged `CodonTraceSwarm 0.14.0` (`50f2d860f0e40da880b49d7bb7639e069d68b219`) with `cts/sensors/Ads1115.h`, `cts/sensors/Ads1115Wire.h`, `cts/I2cBusRecovery.h` (used in Stage 2 `dual_board2`; Stage 3/3b implements `i2c_bus_clear_um10204()` locally), and `LoopbackGuard` cycle-period extensions.

### Changed
- Aligned `pyproject.toml` to `version = "0.2.0"` with updated description and `dev = ["pytest>=8.0", "ruff>=0.6", "pyyaml>=6.0"]` (matching `CITATION.cff`, `.zenodo.json`, `ro-crate-metadata.json`, and `release_v7/`).
- Updated `README.md` and `VERSIONS.md` to cover all three real-silicon layers (Stage 1, Stage 2 `pwm_rc_ads1115`, Stage 3/3b `MCPWM 80 MHz`), multi-repo licensing (`MIT` vs `AGPL-3.0-or-later`), locked protocol SHA-256 digests, and current `RUN` vs `NOT_RUN` scope.
- Extracted host CRC-16 line framing (`src/hil_study/line_frame.py`) and zero-failure statistical bounds (`src/hil_study/fault_free_frontier.py`) into `codontrace-genesis` (`a2461dc2` -> `66fe4585e96467639553e1819cceb35d64dedbdf`), wired via fail-closed `src/hil_study/_platform.py`.
- Updated `fault_free_frontier.cusum_two_sided` to forward `reset_on_unmask=False` (default, preserving pre-mask buildup across masks) and optional `freeze_while_masked=False` from `codontrace.claimgate.zero_failure`.
- Updated Stage 2 analysis schema to `stage2_dual_board_pwm_rc_ads1115_analysis_v3`: single-ended `ADS1115` input impedance `Z_in_SE = Z_CM || Z_DIFF = 4.286 MOhm`, empirical `ADC_MID_MS = 6.4385 ms`, session-level exact/mid-p McNemar, Passing-Bablok 95% intercept CI, Linnet Deming jackknife SE/CI, formal Welch-Satterthwaite `nu_eff` with `JCGM 100:2008 Annex G.6.5` caveat, `JCGM 101` 200k-draw Monte Carlo check, and `actual_pulse_or_notch_width_us` erratum field.
- Updated `src/hil_study/dual_board_v2.py` simulator `ADS1115` 8-sample readout timing to measured `12.877 ms` (`1.6096 ms/sample`).
- Reclassified Stage 2 `one_sample_tost` margins (`±1.0`, `±2.0`, `±5.0 pp`) as exploratory post-hoc analyses per `STUDY_PLAN_v2_errata.md` Erratum 1.

### Fixed
- Eliminated Stage 3 v1 `CAP0`-before-`CAP1` ISR dispatch inversion on sub-`2 us` LOW notches in Stage 3b v2 by replacing stateful edge pairing with per-channel timestamp buffers (`MAX_CAP_PER_CH = 128`) merged chronologically via wraparound-safe signed 32-bit modular arithmetic (`hmin0 = 0/20` on all `12/12` cliff cases; `dc1_m0` blind FP reduced from `3/3` in Stage 2 to `0/3`).
- Eliminated gappy missing-pair denominator attenuation in `_contiguous_rho1` and changed zero-contiguous-pair `rho_1` from `0.0` to `math.nan` in `codontrace-genesis` (`66fe4585`).
- Fixed cumulative `crc_errors` aggregation (`max`, not `+=`) in `scripts/run_stage2_dual_board_campaign.py` and added fail-fast `args.out.exists()` guard before serial handshake in `src/hil_study/dual_board_v2.py`.
- Corrected `vref_mv` analytical shift arithmetic (`-0.7761 pp`), `±0.375 mV` max offset datasheet wording, and Block J2 `excl4` recall reporting in Stage 2 documentation.

### Security
- Added compile-time `#error` pin guards in Board 2 firmware rejecting reserved Octal PSRAM/SPI pins (`GPIO26-32`, `GPIO33-37`), UART0 (`GPIO43/44`), native USB (`GPIO19/20`), and Board 1's PWM pin (`GPIO21`).
- Enforced strict no fault-mode-leakage separation on Board 2 (`MEASURE` and `MEASURE_RC_ON_CHANGE` never accept `fault_mode`).
- Pinned GitHub Actions workflow dependencies to full commit SHAs with least-privilege `permissions: contents: read`.
- Enforced `open("xb")` fail-closed exclusive creation on Stage 3 / 3b raw data outputs to prevent accidental overwriting of immutable silicon records.

## [0.1.0] - 2026-12-24

Initial published `v6` benchmark release archived on Zenodo at [`10.5281/zenodo.25585554`](https://doi.org/10.5281/zenodo.25585554).

### Added
- Frozen pre-hardware protocol (`STUDY_PLAN.md`, SHA-256 `66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a`).
- Single-board bare-wire PWM firmware (`firmware/esp32s3_hil/`, `GPIO21 -> GPIO1`, `CodonTraceSwarm 0.13.0`) and `swarm_s3_bench` sketch.
- Host simulation/serial runner, Bergman and Hovorka ODE models, `HashChainedJournal`, `CRC-16/CCITT-FALSE` `LineFrame` codec, 16-fault baseline suite (`fault_suite.py`), 5-fault held-out suite (`heldout_faults.py`), ClaimGate bundle builder, RO-Crate `1.1` packager (`package_zenodo_v6.py`), and post-DOI updater (`apply_zenodo_doi.py`).
- Five main `v6` real-silicon datasets (`112,320` steps; `43,200` primary equilibrium-consistent cohort; `86,400` CRC-16 framed steps with `0` CRC errors) plus legacy pilot `midday_fault_01` (`864` steps; `113,184` total), archived on Zenodo with `MIT` license and `CITATION.cff`.
- Verified `figures_v6/` (`fig0..fig4`) and `analysis/` summaries, including `generality_s3_stress_result.json` and `generality_heap_probe.json` isolating the `-1672 B` lazy `newlib _reent/_Balloc` allocation on extreme-exponent `std::strtod`.

---

*Release compare links: GitHub compare URLs will be added here once the `v0.1.0` and `v0.2.0` git tags are created and pushed.*
