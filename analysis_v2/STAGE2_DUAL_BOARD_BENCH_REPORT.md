# Stage 2 Dual-Board ESP32-S3 HIL v2 (`pwm_rc_ads1115`) Bench Report

**Date:** 2026-12-28
**Status Tag:** `BENCH_EXECUTED` (44 immutable raw files, 2,770 real-silicon `STEP` records)
**Summary JSON:** [`analysis_v2/stage2_dual_board_summary.json`](stage2_dual_board_summary.json) (`134,410` bytes, SHA-256 `f5ba698965a165bdb03d3118c46e416aa1b802cf4ecab911cff51d7dd10ee009`)
**Schema:** `stage2_dual_board_pwm_rc_ads1115_analysis_v2`
**Associated Errata:** [`../STUDY_PLAN_v2_errata.md`](../STUDY_PLAN_v2_errata.md) (locked prospective protocol files `STUDY_PLAN_v2.md` and `STUDY_PLAN_v2_addendum.md` remain unmodified)

> **Scope Disclaimer:** Engineering methodology research only. This report is **not** clinical validation, FDA/CE/MDR clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 regulatory certification.

---

## 1. Hardware Identity, Role Swap, and Pre-Assembly Metrology

Both physical boards are `ESP32-S3-CAM N16R8` modules (OV2640 camera removed), flashed with `--flash_mode dio` over CH343 USB-UART sockets. Relative to Stage 1 (`single_board_pwm`, Rounds 1-3), the two physical boards **swapped roles**:

| Role | Port | MAC | Firmware SHA-256 | `CodonTraceSwarm` | Supply (DMM) | Key Pins / Config |
|---|---|---|---|---|---|---|
| **Board 1 (DUT)** | `COM6` | `fc:01:2c:d2:08:44` | `87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b` | `0.13.0` (`b1cd7dd`, tagged) | `3V3 = 3.284 V`, `5V = 4.970 V` | `GPIO21` PWM (`1 kHz`, 10-bit) |
| **Board 2 (Guardian)** | `COM14` | `fc:01:2c:d2:2d:98` | `ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911` | `0.14.0` (`50f2d86`, untagged branch tip) | `3V3 = 3.310 V`, `5V = 5.030 V` | `GPIO1` capture (`R_prot`), `SDA=14`, `SCL=47`, `ADS1115 @ 0x48` (`8x`, `0xC3E3`, `860 SPS`) |

Measured passive network (shared `GND`, isolated `3V3` rails; `ADS1115` powered from Board 2 `3V3`, `ADDR`/`A1-A3` tied to `GND`):

- `R1 = 10.0 kOhm` (5% tolerance; 3.5-digit DMM had no finer decimal digit on the 20 kOhm range)
- `R_prot = 991 Ohm` (5% tolerance)
- `C1 = 946.7 nF` (`0.9467 uF`, film capacitor `105J100`)
- Derived nominal RC constants: `tau = R1 * C1 = 9.467 ms`, `5 * tau = 47.335 ms`, `f_c = 16.8115 Hz`

---

## 2. Campaign Inventory and Integrity Checks

- **Total source files:** `44` (`43` per-session JSONL logs + `d2_metrology_cliff_and_diagnostics.json`).
- **Total real-silicon `STEP` records:** `2,770` (`1,720` JSONL + `1,050` diagnostics, excluding 6 CRC-16 bad-frame probes in Block K2).
- **Transport and sensor integrity:** `total_crc_errors_b1 = 0`, `total_crc_errors_b2 = 0`, `total_jsonl_analog_not_ok = 0`, `overrange = 0` across all 43 JSONL sessions (`n = 40` steps/session, `complete = True`, `error = None`).
- **Latency summary parity:** recomputed `b1_latency_us` and `b2_meas_duration_us` summaries matched every JSONL footer to `<= 1e-12 us`.
  - Board 1 `latency_us` (`n = 1,720`): min `12`, median `21.0`, p95 `26.0`, p99 `30.0`, max `36.0 us`.
  - Board 2 `meas_duration_us` (`50 ms`, `n = 1,320`): mean `72,873.21`, median `72,857.0`, min `72,258`, max `74,459 us`.
  - Board 2 `meas_duration_us` (`100 ms`, `n = 400`): mean `122,877.45`, median `122,870.5`, min `122,253`, max `124,361 us`.
- **Seed hygiene:** JSONL session seeds (`10101..10203`) are strictly unique and disjoint from Stage 1 seeds. Inside `d2_metrology_cliff_and_diagnostics.json`, `35` seeds in `[10301, 10703]` are intentionally reused across paired settle/mode conditions (documented under `integrity.intra_diag_seed_reuse`).
- **Unrun item:** `d2_swap01` spare RC component swap is **`NOT_RUN`**. All 43 JSONL sessions used automated 120 ms RTS hardware resets rather than manual cold-USB unplug/replug cycles.

---

## 3. Core Fault Detection, Observability, and Zero-Failure Bounds (Blocks A, B, C)

Interior `d = 102` (~`9.961%` duty) sweeps compare the hardened dual-channel guardian (`step_fault_flag != 0`) against an `ADS1115`-only duty check (`|duty_pct_analog - d_1024| > 5.0 pp`) on silent `mode = 3` glitches (`d = 8`, `3.906 us` pulse):

| Block | Sessions x Steps | TP / FP / FN / TN | Recall | Exact McNemar (`mode=3`, dual vs `ADS1115`-only) | Clean `mode=0` `ana_res` mean (min..max, pp) | Clean `max |delta|` (pp) |
|---|---:|---|---:|---|---|---:|
| **A: `blind_50ms`** | `10 x 40 = 400` | `100 / 0 / 200 / 100` | `0.3333` | `[0, 100, 0, 0]`, `p = 1.5777e-30`, `OR = 201.0` | `-0.0935` (`-0.1015..-0.0844`) | `0.1392` |
| **B: `nonblind_50ms`** | `20 x 40 = 800` | `600 / 0 / 0 / 200` | `1.0000` | `[0, 200, 0, 0]`, `p = 1.2446e-60`, `OR = 401.0` | `-0.0925` (`-0.1025..-0.0844`) | `0.1406` |
| **C: `nonblind_100ms`** | `10 x 40 = 400` | `300 / 0 / 0 / 100` | `1.0000` | `[0, 100, 0, 0]`, `p = 1.5777e-30`, `OR = 201.0` | `-0.0920` (`-0.1068..-0.0768`) | `0.1459` |
| **Pooled `nonblind`** | `30 x 40 = 1,200` | `900 / 0 / 0 / 300` | `1.0000` | `[0, 300, 0, 0]`, `p = 9.8182e-91`, `OR = 601.0` | `-0.0923` (`-0.1068..-0.0768`) | `0.1459` |

In `blind_50ms`, `m1` and `m2` produce clean PWM waveforms whose commanded-vs-delivered mismatch is unobservable without an expected duty reference (`m1_f0_none = 100`, `m2_f0_none = 100`), while `m3` is caught `100/100` via frequency drift (`m3_f4_freq_drift = 100`). In pooled `nonblind`, every cell maps deterministically (`m0_f0_none = 300`, `m1_f7_freq_drift = 300`, `m2_f7_freq_drift = 300`, `m3_f4_freq_drift = 300`).

Hierarchy-aware zero-failure bounds (pooled `nonblind`, `0` observed failures, one-sided `alpha = 0.05`):

| Aggregation Unit | `n` | Clopper-Pearson 95% Upper | Rule of Three (`3/n`) | Anytime-Valid Upper | Wilks 95% Content |
|---|---:|---:|---:|---:|---:|
| All `nonblind` steps (dependent) | `1,200` | `0.2493%` | `0.2500%` | `0.8370%` | `0.9975` |
| Faulted `nonblind` steps | `900` | `0.3323%` | `0.3333%` | `1.0829%` | `0.9967` |
| Clean `nonblind` steps | `300` | `0.9936%` | `1.0000%` | `2.8593%` | `0.9901` |
| Automated RTS sessions | `30` | `9.5034%` | `10.0000%` | `19.2913%` | `0.9050` |
| **Physical board pairs** | **`1`** | **`95.0000%`** | `300.0000%` | `97.5000%` | `0.0500` |

Treating `1,200` serial steps as independent yields a **`381x`** tighter upper bound than the physical `n = 1` board-pair level (`0.2493%` vs `95.0000%`). Homogeneous `ESP32-S3` architecture means common-mode silicon defects are not excluded; a heterogeneous guardian (`RP2040`/`STM32`) remains future work.

---

## 4. Linearity, Analog Gain Deficit, and `vref_mv` Sensitivity (Blocks H & E)

### Block H — 13-Point `arm = 3` Linearity Sweep (`n = 39` points per settle)

| Metric | `settle_50ms` | `settle_100ms` |
|---|---:|---:|
| Digital interior RMSE vs `/1024` (`pp`) | `0.01820` | `0.01105` |
| Digital interior RMSE vs `/1023` (`pp`) | `0.05337` | `0.05435` |
| Analog all-point RMSE / bias vs `/1024` (`pp`) | `0.67431` / `-0.50695` | `0.67286` / `-0.50559` |
| Lin's CCC (analog vs `/1024`) | `0.999822` | `0.999823` |
| OLS `V` vs `duty/1024` slope (`V`), intercept (`mV`), `R^2` | `3.243413`, `+0.928`, `0.999999935` | `3.243468`, `+0.950`, `0.999999955` |
| OLS `V` residual RMSE / max abs (`mV`) | `0.298` / `0.659` | `0.247` / `0.500` |
| Endpoints `d = 0` (`mV`) / `d = 1023` (`V`) | `1.153` / `3.24447` | `1.177` / `3.24457` |
| Passing-Bablok slope (95% CI), intercept (`pp`) | `0.987596` (`0.987399..0.987685`), `+0.0343` | `0.987653` (`0.987479..0.987769`), `+0.0305` |
| Passing-Bablok ties `(0,0)` / `+inf` / `-inf` / `-1` | `1 / 12 / 11 / 0` | `2 / 16 / 7 / 0` |
| Passing-Bablok CUSUM linearity `H` (`< 1.36` pass) | `1.2978` (pass) | `1.1355` (pass) |
| Deming `lambda = var_a_rep / var_d_rep` (from Block G) | `0.021398` | `0.051632` |
| Deming slope, intercept (`pp`) | `0.987521`, `+0.0351` | `0.987656`, `+0.0302` |

Both non-parametric Passing-Bablok (handling vertical ties as `+/-inf` per Passing & Bablok, 1983) and Type A repeatability-weighted Deming regression agree within `0.00008` in slope (`~0.98765`, i.e., `-1.235%` relative to `3.284 V`).

**Honest decomposition of the `-39.4 mV` (`-1.20%`) endpoint / `-1.235%` slope deficit:** Nominal datasheet losses explain only `~10-16 mV` (`~0.3-0.5%`): `R1 / Z_CM (6 MOhm) = 0.166%`, `ADS1115` gain error `<= 0.15%` (`TI SBAS444`), and `GPIO21` `R_OH` droop (`~1.5-3.6 mV`). The remaining **`~23-29 mV` (`~0.7-0.9%`)** is **not** explained by nominal datasheet specs alone and may reflect unloaded-vs-loaded `V_3V3_B1`, DMM accuracy (`+/-0.8% + 2 digits = +/-46.27 mV` on the 20 V range), unmeasured `R1` digits / shunt leakage (`~823 kOhm` equivalent), or module-specific `ADS1115` gain/offset (`d = 0` reads `+1.18 mV`, exceeding the `+/-0.375 mV` typical datasheet offset spec). A 5-second loaded DMM check (`V_3V3_B1`, `GPIO21`, `V_FILT` with `ADS1115` connected vs unplugged, and `GND_B1-GND_B2` drop at `d = 1023`) can partition this residual without re-running the campaign.

### Block E — Non-Ratiometric `vref_mv` Ablation (`d = 1023`)

Because `ADS1115` uses an internal bandgap reference while Board 1 PWM swings between `GND` and `V_3V3_B1`, changing `vref_mv` in Board 2 config shifts analog duty bias linearly with zero false alarms (`fp = 0`):

- At `100 ms`, `d = 1023`: `-1.1961 pp` (`3284 mV`), `-1.6773 pp` (`3300 mV`), `-1.9736 pp` (`3310 mV`); shift `3284 -> 3310 mV` is **`-0.7774 pp`** (`-0.7754 pp` at `50 ms`), matching analytical `3.2447 * (1/3.310 - 1/3.284) * 100 = -0.7757 pp`.

---

## 5. Stationary Baselines, `GUM`, `CUSUM`, `MDF_90`, and Clean Ramps (Blocks G & F)

### Block G — Stationary `3 x 60` Baselines (`360` total steps, `0` hardware FPs)

| Settle | Duty | `ana_res` mean (pp) | Raw `s_A` (pp) | Cal `s_A` (pp) | `U(k=2)` single (pp) | Plug-in `MDF_90` (`-` / `+`, pp) | Exploratory `TOST` (`+/-1, +/-2, +/-5 pp`) | Cal `CUSUM` (unfloored / `0.25 pp`) |
|---|---|---:|---:|---:|---:|---|---|---|
| `50 ms` | `10%` | `-0.0899` | `0.00136` | `0.00138` | `0.5908` | `-5.25` / `+5.50` | `T / T / T` | `28 / 0` |
| `50 ms` | `50%` | `-0.6033` | `0.00844` | `0.00854` | `1.7350` | `-4.75` / `+6.00` | `T / T / T` | `12 / 0` |
| `50 ms` | `90%` | `-1.0827` | `0.00267` | `0.00271` | `1.5794` | `-4.25` / `+6.50` | `F / T / T` | `0 / 0` |
| `100 ms` | `10%` | `-0.0910` | `0.00171` | `0.00173` | `0.5728` | `-5.25` / `+5.50` | `T / T / T` | `13 / 0` |
| `100 ms` | `50%` | `-0.6013` | `0.01321` | `0.01337` | `1.7290` | `-4.75` / `+6.00` | `T / T / T` | `6 / 0` |
| `100 ms` | `90%` | `-1.0729` | `0.00271` | `0.00275` | `1.5728` | `-4.25` / `+6.50` | `F / T / T` | `25 / 0` |

*Aggregate `CUSUM` alarms across all `360` stationary steps:*
- Digital (`1024`): unfloored **`1/360`**, floored (`0.25 pp`) **`0/360`**.
- Analog raw (`1024`): unfloored **`360/360`**, floored (`0.25 pp`) **`100/360`**.
- Analog **Block H-calibrated** (`1024`, out-of-sample): floored (`0.25 pp`) **`0/360`**, **unfloored `84/360`**. Even after removing linear gain/offset, sub-millivolt residual bow/drift (`~0.1-0.4 mV`) exceeds the ultra-small repeatability `s_A = 0.0014-0.0134 pp`, demonstrating why physics-floored `sigma_0` is required to prevent spurious alarms.

*GUM budget notes (`JCGM 100:2008`, `k = 2`):* uses rectangular DMM half-width `0.008 * 3.284 + 0.020 = 0.04627 V`, `ADS1115` gain `+/-0.15%`, offset `+/-0.375 mV` + `1/8 LSB` average quantization in quadrature, `R1 +/-5%` and `Z_CM +/-20%` loading in quadrature, exact periodic square-wave RC ripple (`1/(2*sqrt(3))`), residual transient at `t_eff = settle + 10.0 + 6.4 ms` with `tau_wc = 1.05 * 9.467 ms`, and 10-bit quantization. `MDF_90` values are **plug-in** estimates (`sigma = max(s_A, 0.25 pp)`), not confidence-bounded `a_90/95`. Per Erratum 1, `TOST` tests are **exploratory post-hoc** because `STUDY_PLAN_v2.md` did not lock a numeric equivalence margin.

### Block F — `clean_40` Non-Reset PD+IOB Ramps (`3 x 40 = 120` steps, `settle_50ms`, `0` FPs)

| Run | Feedback | Raw `rho_1` / `N_eff` | Cal `rho_1` / `N_eff` | Raw `s_A` / Cal `s_A` (pp) | Raw `CUSUM` (u/f) | Cal `CUSUM` (u/f) | Final `IOB` (`uU`) |
|---|---|---|---:|---|---:|---:|---:|
| `d2_clean40_nosync` | `None` | `0.756` / `5.57` | `0.220` / `25.57` | `0.0081` / `0.0024` | `40 / 0` | `15 / 0` | `102.38` |
| `d2_clean40_sync_analog` | `analog` | `0.769` / `5.23` | `0.260` / `23.47` | `0.0085` / `0.0024` | `40 / 0` | `8 / 0` | `101.20` |
| `d2_clean40_sync_digital` | `digital` | `0.670` / `7.90` | `-0.083` / `40.00` | `0.0085` / `0.0027` | `40 / 0` | `4 / 0` | `102.05` |

Out-of-sample `Block H` `50 ms` linear calibration cuts ramp `s_A` by `3.1-3.5x`, lowers `rho_1` from `0.67-0.77` to `-0.08..+0.26`, raises `N_eff` from `5.2-7.9` to `23.5-40.0`, and reduces unfloored `CUSUM` alarms from `40/40` to `4-15/40` (`0/40` floored in all cases).

---

## 6. RC Settle Stress (Block D) and Host-Masked Pre-Settling

| Config (`48` steps/level) | `flag & 0x08` | `m0_after_m2` `ana` mean (pp) | `m2_after_m0` `ana` mean (pp) | `m0_after_m2` `|delta|` mean (pp) | `m2_after_m0` `|delta|` mean (pp) |
|---|---:|---:|---:|---:|---:|
| `settle_100ms` | `0` | `7.875` | `98.797` | `0.060` | `1.203` |
| `settle_50ms` | `0` | `7.881` | `98.788` | `0.047` | `1.212` |
| `settle_5ms` | `0` | `8.416` | `98.305` | `0.485` | `1.695` |

Relative to the `100 ms` steady-state span (`90.9218 pp`), `settle_5ms` retained only `0.5949%` residual (`m0_after_m2`, implied `t_eff = 48.51 ms` at `tau = 9.467 ms`) and `0.5413%` (`m2_after_m0`, implied `t_eff = 49.41 ms`). Because `5 ms + 10 ms capture + ~6.4 ms ADC midpoint = 21.4 ms`, the excess `~27-28 ms` reflects silent pre-settling during Windows `CH343` USB-serial turnaround before Board 2 began `delay_us_split(5000)`. (An auxiliary diagnostic probe outside the 44-file immutable dataset measured `host_b1 ≈ 29.55-31.25 ms` and a `2 ms` vs `5 ms` ratio yielding `tau_RC = 9.596 ms`, agreeing within `1.36%` with `R1 * C1 = 9.467 ms`.) Any future `< 2*tau` transient test must trigger `t_0` from Board 2's `GPIO1` edge rather than host command timing.

---

## 7. Hardened `dual_board2` (`Swarm 0.14.0`) Aliasing Cliff (Block I, `9 x 20 = 180` steps)

| Case (pulse width @ `1 kHz`) | Caught / 20 | `step_fault_flag` | `edges` | `periods` | `guard_fault` | Mean `d_ana` (%) |
|---|---:|---|---|---|---|---:|
| `m0_d1013` (`10.742 us` notch) | `0 / 20` | `{0: 20}` | `{20: 20}` | `{9: 20}` | `none: 20` | `97.7235` |
| `m0_d1021` (`1.953 us` notch) | `0 / 20` | `{0: 20}` | `{10: 20}` | `{0: 20}` | `none: 20` | `98.5002` |
| `m3_d5` (`2.441 us`) | `0 / 20` | `{0: 20}` | `{20: 20}` | `{0: 20}` | `none: 20` | `0.5146` |
| **`m3_d6` (`2.930 us`)** | **`20 / 20`** | `{4: 20}` | `{20: 20}` | `{19: 15, 18: 5}` | `freq_drift: 20` | `0.6126` |
| **`m3_d7` (`3.418 us`)** | **`20 / 20`** | `{4: 20}` | `{20: 16, 21: 4}` | `{19: 20}` | `freq_drift: 20` | `0.7066` |
| `m3_d8` (`3.906 us`) | `20 / 20` | `{4: 20}` | `{40: 19, 41: 1}` | `{19: 20}` | `freq_drift: 20` | `0.8055` |
| `m3_d1016` (`3.906 us` notch) | `20 / 20` | `{4: 20}` | `{40: 20}` | `{19: 20}` | `freq_drift: 20` | `98.0137` |
| `m3_d1017` (`3.418 us` notch) | `20 / 20` | `{10: 15, 14: 5}` | `{30: 12, 29: 8}` | `{9: 12, 8: 8}` | `none: 15, period_oob: 5` | `98.1065` |
| `m3_d1018` (`2.930 us` notch) | `0 / 20` | `{0: 20}` | `{20: 20}` | `{0: 20}` | `none: 20` | `98.2081` |

`m3_d6` (`2.930 us`) and `m3_d7` (`3.418 us`) improved from **`0/23`** on Board 1 (`Swarm 0.13.0`) to **`20/20`** on Board 2 (`Swarm 0.14.0`): the `CHANGE` ISR captured rising edges at `500 us` (`2000 Hz` -> `flag = 4`, `freq_drift`) while dropping falling edges (`periods = 18-19`). True remaining double-blind software-ISR zones are `m3_d5` (`2.441 us`, `0/20`) and high-duty notch `m3_d1018` (`2.930 us`, `0/20`, `d_ana = 98.21%`). Both healthy controls (`m0_d1013`, `m0_d1021`) showed `0/20` false positives.

---

## 8. Multi-Duty, Adversarial Probe, Latch, and CRC-16 Checks (Blocks J & K)

- **Block J1 (`multiduty_3x4x3`, `36` steps):** `TP = 27, FP = 0, FN = 0, TN = 9` (`precision = 1.0, recall = 1.0, F1 = 1.0`).
- **Block J2 (`observability_probe_120`, `60` non-blind + `60` blind):** Excluding physically indistinguishable null-fault cases (`dc0_m1` and `dc1023_m2`, leaving `33` distinguishable faulted steps per mode):
  - `non_blind`: `TP = 18, FP = 0, FN = 21, TN = 21` (`distinguishable_recall = 18/33 = 0.5455`, raw recall `18/39 = 0.4615`, `dc1_m0` FP `0/3`).
  - `blind`: `TP = 6, FP = 3, FN = 33, TN = 18` (`distinguishable_recall = 6/33 = 0.1818`, raw recall `6/39 = 0.1538`, **`dc1_m0` FP `3/3`**).
  - *Safety note on `dc1_m0` (`0.977 us` pulse @ `1 kHz`):* falling edges are dropped (`edges = 10, periods = 0, d_ana = 0.13%, flag = 4`). Do **not** mask `periods == 0` with the `0.30 V` (`9.14%` duty) `BLIND_MIDSCALE_MARGIN_V`, which would silence high-frequency bursts up to `~9%` duty.
- **Block K1 (latch persistence):** `3/3` sequences stayed latched across clean follow-on steps and cleared on `RESET`.
- **Block K2 (`CRC-16/CCITT-FALSE`):** `3/3` corrupted frames rejected (`bad_crc`) on Board 1 and `3/3` on Board 2.

---

## 9. Software Fixes Applied (No Hardware Re-Run Required)

Audit verified that the immutable 2,770-step raw silicon dataset needs **no hardware re-run**. Fixes applied to code/analysis/docs:

1. **`codontrace-genesis` (`zero_failure.py`):** Added `reset_on_unmask: bool = True` to `cusum_two_sided` (prevents sub-threshold masked buildup from causing clean-step false alarms), contiguous `(i-1, i)` clean-pair `rho_1` with true-index OLS detrending, aligned docstring span wording, small-`n` variance-inflation warning on `lag1_autocorr_marriott_pope`, and regression test `test_cusum_resets_on_unmask_and_avoids_gap_bridged_rho1`.
2. **`claimgate-esp32-s3-hil` (`dual_board_v2.py`, `test_dual_board_v2.py`):** Corrected `_SimBoard2Transport._simulate_ads1115` to add the `10 ms` capture window offset, exact piecewise exponential RC steady-state ripple, and `12,877 us` ADS1115 readout duration; pinned `_SimBoard1Transport` back to `0.13.0/b1cd7dd` and `_SimBoard2Transport` to `0.14.0/50f2d86`; updated `test_rc_under_settled_vs_5tau_bias` to reflect real `~2.0 * tau` effective settling (`RMSE > 8.0 pp` and `> 20x` the `50 ms` run, `CCC < 0.98`).
3. **`claimgate-esp32-s3-hil` (`scripts/analyze_stage2_dual_board.py`, `STUDY_PLAN_v2_errata.md`):** Fixed Deming `lambda = var_a_rep / var_d_rep` from Block G repeatability, fixed Passing-Bablok vertical ties (`+/-inf`), 95% CI, and CUSUM linearity test, fixed `_gum_budget` DMM half-width (`0.04627 V`), exact ripple, quadrature `R1`/`Z_CM`, and `t_eff = settle + 10 + 6.4 ms`, added out-of-sample Block H-calibrated `CUSUM` (reporting both floored `0/360` and unfloored `84/360`) and `clean_40` `rho_1`/`N_eff`, added Block I `periods`/`guard_fault`, Block J2 `distinguishable_recall`, `intra_diag_seed_reuse`, and Block D implied `t_eff`.
4. **Deferred P2/P3 polish (firmware and `CodonTraceSwarm 0.14.0` intentionally kept frozen to match the 2,770-step binary hashes):** `BadFormat` newline recovery, `i2c_recoveries` counter, configurable `HIL_I2C_CLOCK_HZ`, raw `Ads1115Wire` return code exposure, optional `dual_board_v2.py` CLI metadata flags (`--arm`, `--reset-method`, `--dmm-*`, `timestamp_utc`, `latency_us_summary`), local git tag `0.14.0` on `CodonTraceSwarm @ 50f2d86`, hardware `MCPWM`/`RMT` capture for sub-`3 us` pulses, and a heterogeneous guardian (`RP2040`/`STM32`).
