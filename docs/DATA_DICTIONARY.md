# Data Dictionary — `claimgate-esp32-s3-hil` v7 (`0.2.0`)

> **Scope Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

This document defines the file schemas, variable names, data types, physical units, allowed ranges/enums, and missing/sentinel encodings for all `BENCH_EXECUTED` raw datasets (`data/raw_v2/`, `data/raw_v3/`) and derived summaries (`analysis_v2/`, `analysis_v3/`).

---

## 1. Dataset Inventory & Provenance Notes

| Stage / Directory | Files | Format | Hardware / Firmware | Protocol Status |
|---|---:|---|---|---|
| **Stage 1 R1** `data/raw_v2/single_board_pwm/` | `13` | `11` JSONL + `2` JSON (`s1_diagnostics_latch_sweep_probe_crc.json`, `s1_expanded_stationary_cliff_repeats.json`) | Single `ESP32-S3-CAM N16R8` (`fc:01:2c:d2:2d:98`), `CHANGE`-ISR | Locked `STUDY_PLAN.md` / `STUDY_PLAN_v2.md` |
| **Stage 1 R2** `data/raw_v2/single_board_pwm_r2/` | `11` | `10` JSONL + `1` metastability/multiduty JSON | Same board, disjoint seed block | Locked `STUDY_PLAN_v2.md` |
| **Stage 1 R3** `data/raw_v2/single_board_pwm_r3/` | `20` | `20` JSONL (40 steps each) | Same board, RTS-reset repeats | Locked `STUDY_PLAN_v2.md` |
| **Stage 2** `data/raw_v2/dual_board_pwm_rc_ads1115/` | `44` | `43` JSONL + `d2_metrology_cliff_and_diagnostics.json` | Dual-board (`B1 fc:01:2c:d2:08:44` → `RC+ADS1115 @ 0x48` + `R_prot=991 Ω` → `B2 fc:01:2c:d2:2d:98`), `CHANGE`-ISR | Locked `STUDY_PLAN_v2.md` + `STUDY_PLAN_v2_addendum.md` |
| **Stage 3 v1** `data/raw_v3/dual_board_mcpwm_ads1115/stage3_mcpwm_silicon.json` | `1` | JSON (`1,013,127 B`) | Same dual-board wiring, `hil_dual_b2_mcpwm_v1` (80 MHz MCPWM) | **Exploratory, post-hoc** (outside locked protocols) |
| **Stage 3b v2** `data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json` | `1` | JSON (`1,025,753 B`) | Same dual-board wiring, `hil_dual_b2_mcpwm_v2` (per-channel chronological merge) | **Exploratory, post-hoc** (outside locked protocols) |

### Key Hardware, Firmware & Errata Notes
- **`R_prot` documentation note (Stage 1 R1–R3):** The default header comment in `firmware/esp32s3_hil_v2/esp32s3_hil_v2.ino:10` describes the bare-wire default mode (`HIL_V2_TRANSPORT_SINGLE_PWM`). Archived Stage 1 `v6` (`10.5281/zenodo.25585554`) used a bare jumper; HIL v2 `R1–R3` inserted a nominal `1 kΩ` series protection resistor (`R_prot`, DMM unmeasured). Stage 2/3/3b measured `R_prot = 991 Ω` (`5%` spec).
- **Compiled v6 firmware SHA-256 lineage:** `854e464d…1c12` (`joint`/`midday` captures) and `e7cdd9ce…0f5c` (`live_01` capture) are genuine compiled `v6` firmware binary SHA-256 digests recorded in `v6` logs; the `.ino` source hash is `b1d6b236…1b30e7`.
- **Erratum 3 (`m0_d1021_1p953us`):** Stage 2 dual-board Block I (`aliasing_cliff_20rep`) key in `data/raw_v2/dual_board_pwm_rc_ads1115/d2_metrology_cliff_and_diagnostics.json`. The immutable raw key reflects `(1023 - 1021)/1024 × 1000 µs`, whereas under `/1024` LEDC timing the true notch width is `(1024 - 1021)/1024 × 1000 µs = 2.930 µs` (`actual_pulse_or_notch_width_us = 2.9296875`, per `STUDY_PLAN_v2_errata.md:13`).

---

## 2. Stage 1 Single-Board JSONL Schema (`data/raw_v2/single_board_pwm{,_r2,_r3}/*.jsonl`)

Each line is a JSON object discriminated by `record_type` (`"provenance"`, `"step"`, or `"summary"`).

### `record_type == "provenance"`
| Variable | Definition | Type | Unit | Range / Enum | Missing / Sentinel |
|---|---|---|---|---|---|
| `bench_executed` | True when emitted by physical ESP32-S3 hardware | `bool` | unitless | `true` | None |
| `status_tag` | Data provenance tag | `str` | unitless | `"BENCH_EXECUTED"` | None |
| `transport_mode` | Electrical loopback mode | `str` | unitless | `"single_board_pwm"` | None |
| `framing` | Serial CRC-16 framing mode | `str` | unitless | `"crc16"` (all Stage 1–3b raw records) | None |
| `modes` | Fault modes exercised in file | `list[int]` | unitless | subset of `[0, 1, 2, 3]` | None |
| `reset_between_modes` | Whether board reset between fault modes | `bool` | unitless | `true` / `false` | None |
| `selftest_pass` | Boot self-test verdict | `bool` | unitless | `true` / `false` | None |
| `selftest_max_err_pct` | Max duty error observed during boot self-test | `float` | `%` (duty) | `>= 0.0` | None |
| `provenance.mcu_arch` | MCU architecture identifier | `str` | unitless | `"esp32s3"` | None |
| `provenance.board_id` | Chip MAC address | `str` | unitless | colon-hex MAC | None |
| `provenance.flash_bytes` / `psram_bytes` | On-module flash / usable PSRAM size (`ESP.getPsramSize()`) | `int` | bytes | `flash_bytes = 16777216`; `psram_bytes`: `8386263` (Stage 1 & 2, 44 files), `8386279` (Stage 3 B1/B2 & Stage 3b B1), `0` (Stage 3b B2 `hello`/`hello_end`) | `0` = not reported / unavailable |
| `provenance.firmware_sha256` | SHA-256 of compiled firmware image | `str` | unitless | 64-char hex | None |
| `provenance.cpu_mhz` | CPU clock frequency | `int` / `float` | MHz | `240` or `240.0` | None |

### `record_type == "step"`
| Variable | Definition | Type | Unit | Range / Enum | Missing / Sentinel |
|---|---|---|---|---|---|
| `seed`, `step`, `arm` | Trial seed, 0-based step index, study arm | `int` | unitless | `seed >= 0`, `step >= 0`, `arm = 1` | None |
| `mode` | Fault mode injected (`0`=clean, `1`=under-delivery/zero, `2`=over-delivery, `3`=2 kHz frequency drift) | `int` | unitless | `{0, 1, 2, 3}` | None |
| `u_cmd`, `u_drive`, `u_eff` | Commanded, driven, and effective insulin delivery rate | `float` | `mU/min` (nominal scale) | `>= 0.0` | None |
| `iob_mu` | Model insulin-on-board state | `float` | `mU` (nominal scale) | `>= 0.0` | None |
| `duty_cmd` | Commanded 10-bit LEDC PWM duty count | `int` | counts | `0..1023` | None |
| `duty_cap` | Measured digital capture duty | `float` | `%` (duty) | `0.0..100.0` | None |
| `edges` | Rising+falling edge count in capture window | `int` | edges | `>= 0` | None |
| `window_us` | Capture window duration | `int` | `µs` | `> 0` | None |
| `period_us` | Mean measured PWM period | `float` | `µs` | `>= 0.0` | `0.0` on DC rail |
| `latency_us` | Firmware step command-to-report latency | `int` | `µs` | `>= 0` | None |
| `step_fault_flag` | Per-step fault bitmask (reset every step): `0x01=NO_EDGES`, `0x02=DUTY_MISMATCH`, `0x04=FREQ_DRIFT`, `0x10=RAIL_MISMATCH`, `0x20=ANALOG_NOT_READY` | `int` | bitmask | `uint32` (observed in R1–R3 sweep: `{0, 4, 7}`; `mode=0→0`, `mode=1/2→7`, `mode=3→4`) | `0` = no fault |
| `session_fault_latched` | Persistent safety latch until `RESET` | `bool` | unitless | `true` / `false` | None |
| `guard_fault` | Per-step guard fault label | `str` | unitless | `"none"`, `"freq_drift"`, `"period_oob"` (sweep JSONLs: `"none"`, `"freq_drift"`; diagnostics/Stage 3/3b include `"period_oob"`) | `"none"` |
| `guard_mode` | Guard rule applied | `str` | unitless | `"interior_pulse"`, `"rail_exact"`, `"rail_majority"` (sweep JSONLs: `"interior_pulse"`) | None |
| `analog_status` | Analog ADC path state | `str` | unitless | `"disabled"` (Stage 1 has no ADC) | `"disabled"` |
| `adc_raw` / `voltage_v` | Unused Stage 1 ADC fields | `int` / `float` | counts / `V` | `0` / `0.0` | disabled sentinel |
| `crc_errors` | Cumulative CRC-16 frame errors on step | `int` | count | `>= 0` | None |

### `record_type == "summary"`
| Variable | Definition | Type | Unit | Range / Enum | Missing / Sentinel |
|---|---|---|---|---|---|
| `complete` | True when `steps_written == steps_requested` | `bool` | unitless | `true` / `false` | None |
| `steps_requested` / `steps_written` | Requested vs recorded step counts | `int` | steps | `>= 0` | None |
| `error` | Optional error string | `str` / `null` | unitless | string | `null` when clean |

### Companion Stage 1 JSON Files
- `data/raw_v2/single_board_pwm/s1_diagnostics_latch_sweep_probe_crc.json`: `latch_sequence_modes`, `latch_steps`, `post_latch_reset`, `duty_sweep_u_grid_mu_min`, `duty_sweep_steps`, `observability_probe`, `crc_bad_frame_sent`, `crc_bad_frame_response`, `wdt_test_response`, `wdt_boot_log_snippet`, `hello_after_wdt`.
- `data/raw_v2/single_board_pwm_r2/s1_r2_metastability_and_multiduty.json`: `disjoint_seed_block`, `metastability_results`, `multiduty_results`, `hardware_setup`, `hello`, `selftest`.

---

## 3. Stage 2 Dual-Board JSONL Schema (`data/raw_v2/dual_board_pwm_rc_ads1115/*.jsonl`)

43 JSONL files + 1 diagnostics JSON (`d2_metrology_cliff_and_diagnostics.json`).

### `record_type == "provenance"`
Key fields beyond Stage 1:
- `block` (`str`, enum: `"blind_50ms"`, `"clean_40_ramp"`, `"nonblind_50ms"`, `"nonblind_100ms"`).
- `blind_guardian` (`bool`): `true` when Board 2 receives **no** commanded duty/mode (independent blind monitoring).
- `guardian_cfg` (`dict`): `analog_settle_us` (`µs`, `50000` or `100000`), `duty_tol_pct` (`%`), `ch_disagree_pct` (`%`), `vref_mv` (`mV`, `3284` configured across Stage 2; Stage 3/3b `board2_hello.cfg` logs boot default `3300` before `board2_hello_end.cfg` logs `3284`).
- `dmm_metrology` (`dict`): bench DMM measurements (`r1_ohm=10000`, `r_prot_ohm=991`, `c1_nf=946.7`, `rc_tau_ms=9.467`, `rc_fc_hz=16.8115`, `board1_v_3v3_v=3.284`, `board2_v_3v3_v=3.310`, `ads1115_addr="0x48"`, `ads1115_cfg_hex="0xC3E3"`, `ads1115_samples=8`).

### `record_type == "step"`
| Variable | Definition | Type | Unit | Range / Enum | Missing / Sentinel |
|---|---|---|---|---|---|
| `seed`, `step`, `arm` | Trial identifiers | `int` | unitless | `arm = 1` | None |
| `oracle_mode` | Ground-truth injected fault mode (never passed to Board 2 `MEASURE`) | `int` | unitless | `{0, 1, 2, 3}` | None |
| `blind_guardian` | Mirrors session blind flag | `bool` | unitless | `true` / `false` | None |
| `board1.u_cmd`, `u_drive`, `u_assumed` | Commanded, driven, and assumed insulin rates | `float` | `mU/min` (nominal scale) | `>= 0.0` | None |
| `board1.iob_mu_before`, `iob_mu_after` | Insulin-on-board state before/after step | `float` | `mU` (nominal scale) | `>= 0.0` | None |
| `board1.duty_cmd`, `duty_drive` | Commanded and driven 10-bit LEDC counts | `int` | counts | `0..1023` | None |
| `board1.pwm_freq_hz` | Board 1 PWM frequency | `int`/`float` | Hz | `1000` (clean), `2000` (mode 3) | None |
| `board1.latency_us` | Board 1 step execution latency | `int` | `µs` | `>= 0` | None |
| `board2.edges`, `window_us`, `periods` | Edge count, capture window, completed cycle count | `int` | count / `µs` / count | `>= 0` | None |
| `board2.period_sum_us`, `period_min_us`, `period_max_us`, `period_us` | Cycle-period statistics | `float` | `µs` | `>= 0.0` | `0.0` on DC rail |
| `board2.freq_hz` | Measured PWM frequency | `float` | Hz | `>= 0.0` | `0.0` on DC rail |
| `board2.duty_pct_digital` | Digital edge-capture duty cycle | `float` | `%` | `0.0..100.0` | None |
| `board2.level_vote` | 17-sample majority rail vote | `int` | logic | `{0, 1}` | None |
| `board2.analog_status` | ADS1115 read health | `str` | unitless | `"ok"` | None |
| `board2.adc_raw` | 8-sample averaged ADS1115 raw code (`±4.096 V` PGA, `125 µV/LSB`) | `int` / `float` | LSB | `0..32767` | None |
| `board2.voltage_v` | Measured filtered node `A0` voltage | `float` | `V` | `0.0..3.6` | None |
| `board2.duty_pct_analog` | Analog-derived duty (`voltage_v / vref`) | `float` | `%` | `0.0..105.0` | None |
| `board2.u_meas_digital_mu_min`, `u_meas_analog_mu_min` | Nominal-scale reconstructed delivery rates | `float` | `mU/min` (nominal scale) | `>= 0.0` | None |
| `board2.cross_channel_delta_pct` | Digital vs analog duty discrepancy | `float` | `%` (percentage points) | `>= 0.0` | None |
| `board2.step_fault_flag` | Per-step fault bitmask (reset every step): `0x01=NO_EDGES`, `0x02=DUTY_MISMATCH`, `0x04=FREQ_DRIFT`, `0x08=CHANNEL_DISAGREE`, `0x10=RAIL_MISMATCH`, `0x20=ANALOG_NOT_READY`, `0x40=ANALOG_OVERRANGE` | `int` | bitmask | `uint32` (observed in Stage 2 sweep: `{0, 4, 7}`; `mode=0→0`, `mode=1/2→0 or 7`, `mode=3→4`) | `0` = no fault |
| `board2.session_fault_latched` | Persistent latch until `RESET` | `bool` | unitless | `true` / `false` | None |
| `board2.guard_fault` | Fault reason label | `str` | unitless | `"none"`, `"freq_drift"`, `"period_oob"` (sweep JSONLs: `"none"`, `"freq_drift"`; diagnostics/Stage 3/3b include `"period_oob"`) | `"none"` |
| `board2.guard_mode` | Active monitor mode | `str` | unitless | `"blind_dual_channel"`, `"interior_pulse"`, `"rail_exact"`, `"rail_majority"` | None |
| `board2.settle_us` / `meas_duration_us` | RC settle wait and total measurement wall time | `int` | `µs` | `>= 0` | None |
| `board2.crc_errors` | Board 2 CRC-16 frame errors | `int` | count | `>= 0` | None |
| `sync_delivered`, `actual_feedback_source` | Optional closed-loop sync fields | `null` / `str` | unitless | open-loop = `null` | `null` |
| `feedback_degraded` | True if analog fallback degraded to digital | `bool` | unitless | `false` | None |

### `record_type == "summary"`
`complete` (`bool`), `steps_requested`/`steps_written` (`int`), `crc_errors_b1_sum`/`crc_errors_b2_sum` (`int`), `b1_latency_us_summary` & `b2_meas_duration_us_summary` (`count`, `min_us`, `median_us`, `p95_us`, `p99_us`, `max_us`, `mean_us`), `error` (`null` or `str`).

### `d2_metrology_cliff_and_diagnostics.json`
Top-level keys: `aliasing_cliff_20rep`, `bench_executed`, `crc16_bad_frame_checks`, `dmm_metrology`, `framing`, `latch_persistence_3x4`, `linearity_sweep_13pt`, `multiduty_interior_36`, `observability_probe_120`, `provenance`, `reset_method`, `rts_reset_pulsed`, `schema_version`, `selftest_b2`, `settle_transient_stress`, `stationary_baselines`, `status_tag`, `timestamp_utc`, `transport_mode`, `vref_ablation`.

---

## 4. Stage 3 / 3b MCPWM JSON Schema (`data/raw_v3/dual_board_mcpwm_ads1115/`)

Both `stage3_mcpwm_silicon.json` (prefix `s3_`) and `stage3b_mcpwm_silicon.json` (prefix `s3b_`) are exploratory, post-hoc captures sharing:
- Provenance: `bench_executed` (`true`), `status_tag` (`"BENCH_EXECUTED"`), `timestamp_utc` (ISO-8601 UTC), `elapsed_s` (`s`), `framing`, `schema_version`, `board1_hello`, `board2_hello`, `board2_hello_end`, `board2_selftest`.
- Capture blocks: `*_d_edge_anchored_rc` (Stage 3) / `*_d_edge_anchored_rc_unclipped` (Stage 3b), `*_h_linearity_14pt_100ms` (14-point linearity sweep, 100 ms settle), `*_i_aliasing_cliff_20rep` (20-replicate pulse-width aliasing cliff), `*_j2_observability_probe_120` (120-trial observability probe), `*_k1_latch_3x4` (3×4 latch matrix), `*_k2_crc16_checks` (CRC-16 bad-frame injection checks).

---

## 5. Derived Analysis Summaries (`analysis_v2/`, `analysis_v3/`)

Generated deterministically from raw logs by `scripts/analyze_*.py` (verified via `scripts/reproduce_offline.py`):
- `analysis_v2/single_board_pwm_summary.json` (Stage 1 R1)
- `analysis_v2/single_board_pwm_r2_summary.json` (Stage 1 R2 + pooled R1+R2)
- `analysis_v2/single_board_pwm_r3_summary.json` (Stage 1 R3 + pooled R1+R2+R3)
- `analysis_v2/stage2_dual_board_summary.json` (Stage 2 Blocks A–K, `nonblind_pooled_30x40`, `zero_failure_bounds_nonblind`)
- `analysis_v3/stage3_mcpwm_summary.json` (Stage 2 vs Stage 3 v1 vs Stage 3b v2 comparison, `cross_run_bow_d_le_1022`)
