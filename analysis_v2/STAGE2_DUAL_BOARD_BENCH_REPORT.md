# Stage 2 Dual-Board ESP32-S3 HIL v2 (`pwm_rc_ads1115`) Bench Report

**Date:** 2026-12-28
**Status Tag:** `BENCH_EXECUTED` (44 immutable raw files, 2,770 real-silicon `STEP` records)
**Summary JSON:** [`analysis_v2/stage2_dual_board_summary.json`](stage2_dual_board_summary.json) (`146,060` bytes, SHA-256 `a78088fa7bb4693a05124ccf31f897a24a746cad9a0ee576222a31bb680f5cdb`)
**Schema:** `stage2_dual_board_pwm_rc_ads1115_analysis_v3`
**Associated Errata:** [`../STUDY_PLAN_v2_errata.md`](../STUDY_PLAN_v2_errata.md) (locked prospective protocol files `STUDY_PLAN_v2.md` and `STUDY_PLAN_v2_addendum.md` remain unmodified)

> **Scope Disclaimer:** Engineering methodology research only. This report is **not** clinical validation, FDA/CE/MDR clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 regulatory certification.

---

## 1. Hardware Identity, Role Swap, and Pre-Assembly Metrology

Both physical boards are `ESP32-S3-CAM N16R8` modules (OV2640 camera removed), flashed with `--flash_mode dio` over CH343 USB-UART sockets. Relative to Stage 1 (`single_board_pwm`, Rounds 1-3), the two physical boards **swapped roles**:

| Role | Port | MAC | Firmware SHA-256 | `CodonTraceSwarm` | Supply (DMM, pre-assembly) | Key Pins / Config |
|---|---|---|---|---|---|---|
| **Board 1 (DUT)** | `COM6` | `fc:01:2c:d2:08:44` | `87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b` | `0.13.0` (`b1cd7dd`, tagged) | `3V3 = 3.284 V`, `5V = 4.970 V` | `GPIO21` PWM (`1 kHz`, 10-bit) |
| **Board 2 (Guardian)** | `COM14` | `fc:01:2c:d2:2d:98` | `ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911` | `0.14.0` (`50f2d86`, annotated tag) | `3V3 = 3.310 V`, `5V = 5.030 V` | `GPIO1` capture (`R_prot`), `SDA=14`, `SCL=47`, `ADS1115 @ 0x48` (`8x`, `0xC3E3`, `860 SPS`) |

Measured passive network (shared `GND`, isolated `3V3` rails; `ADS1115` powered from Board 2 `3V3`, `ADDR`/`A1-A3` tied to `GND`):

- `R1 = 10.0 kOhm` (5% tolerance; 3.5-digit DMM had no finer decimal digit on the 20 kOhm range)
- `R_prot = 991 Ohm` (5% tolerance)
- `C1 = 946.7 nF` (`0.9467 uF`, film capacitor `105J100`)
- Derived nominal RC constants: `tau = R1 * C1 = 9.467 ms`, `5 * tau = 47.335 ms`, `f_c = 16.8115 Hz`

**Follow-up DMM check (`2026-12-28`, PWM inactive):** `GND_B1 - GND_B2 = 1.0 mV`, `V_3V3_B1 = 3.291 V` (`+7 mV` vs pre-assembly `3.284 V`), `V_3V3_B2 = 3.310 V`. Loaded `GPIO21` and `A0` voltages during active `d = 1023` PWM remain **`NOT_MEASURED`**.

---

## 2. Campaign Inventory and Integrity Checks

- **Total source files:** `44` (`43` per-session JSONL logs + `d2_metrology_cliff_and_diagnostics.json`).
- **Total real-silicon `STEP` records:** `2,770` (`1,720` JSONL + `1,050` diagnostics, excluding 6 CRC-16 bad-frame probes in Block K2).
- **Transport and sensor integrity:** `total_crc_errors_b1 = 0`, `total_crc_errors_b2 = 0`, `total_jsonl_analog_not_ok = 0`, `overrange = 0` across all 43 JSONL sessions (`n = 40` steps/session, `complete = True`, `error = None`).
- **Measured `ADS1115` 8-sample readout overhead (`1,720` JSONL steps):** `meas_duration_us - settle_us - window_us` had min `12,247 us`, median `12,852.0 us`, mean `12,867.8 us`, max `14,454 us` (`~1.61 ms/sample` vs nominal `1/860 = 1.163 ms`, reflecting `OS` polling at `200 us` + I2C transaction overhead).
- **Latency summary parity:** recomputed `b1_latency_us` and `b2_meas_duration_us` summaries matched every JSONL footer to `<= 1e-12 us`.
  - Board 1 `latency_us` (`n = 1,720`): min `12`, median `21.0`, p95 `26.0`, p99 `30.0`, max `36.0 us`.
  - Board 2 `meas_duration_us` (`50 ms`, `n = 1,320`): mean `72,873.21`, median `72,857.0`, min `72,258`, max `74,459 us`.
  - Board 2 `meas_duration_us` (`100 ms`, `n = 400`): mean `122,877.45`, median `122,870.5`, min `122,253`, max `124,361 us`.
- **Seed hygiene:** JSONL session seeds (`10101..10203`) are strictly unique and disjoint from Stage 1 seeds. Inside `d2_metrology_cliff_and_diagnostics.json`, `35` seeds in `[10301, 10703]` are intentionally reused across paired settle/mode conditions (documented under `integrity.intra_diag_seed_reuse`).
- **Unrun / unarchived items:** `d2_swap01` spare RC component swap is **`NOT_RUN`**. All 43 JSONL sessions used automated 120 ms RTS hardware resets rather than manual cold-USB unplug/replug cycles. An auxiliary stdout-only timing/RC probe referenced in Section 6 was ephemeral and is **not** archived as a raw file.

---

## 3. Core Fault Detection, Observability, and Zero-Failure Bounds (Blocks A, B, C)

Interior `d = 102` (~`9.961%` duty) sweeps compare the hardened dual-channel guardian (`step_fault_flag != 0`) against an `ADS1115`-only duty check (`|duty_pct_analog - d_1024| > 5.0 pp`) on silent `mode = 3` glitches (`d = 8`, `3.906 us` pulse). Both step-level exact McNemar (with Haldane-Anscombe `+0.5` corrected `OR = (b + 0.5) / (c + 0.5)`) and cluster-aware **session-level** exact binomial / mid-p McNemar (Fagerland, Lydersen & Laake, 2013, *BMC Med. Res. Methodol.* 13:91, `DOI: 10.1186/1471-2288-13-91`) are reported:

| Block | Sessions x Steps | TP / FP / FN / TN | Recall | Step-level McNemar (`mode=3`, `[a,b,c,d]`, exact `p`, HA-`OR`) | Session-level McNemar (`b/c`, exact `p` / mid-`p`) | Clean `mode=0` `ana_res` mean (min..max, pp) | Clean `max |delta|` (pp) |
|---|---:|---|---:|---|---|---|---:|
| **A: `blind_50ms`** | `10 x 40 = 400` | `100 / 0 / 200 / 100` | `0.3333` | `[0, 100, 0, 0]`, `1.5777e-30`, `201.0` | `10/0`, `0.001953` / `0.000977` | `-0.0935` (`-0.1015..-0.0844`) | `0.1392` |
| **B: `nonblind_50ms`** | `20 x 40 = 800` | `600 / 0 / 0 / 200` | `1.0000` | `[0, 200, 0, 0]`, `1.2446e-60`, `401.0` | `20/0`, `1.9073e-06` / `9.5367e-07` | `-0.0925` (`-0.1025..-0.0844`) | `0.1406` |
| **C: `nonblind_100ms`** | `10 x 40 = 400` | `300 / 0 / 0 / 100` | `1.0000` | `[0, 100, 0, 0]`, `1.5777e-30`, `201.0` | `10/0`, `0.001953` / `0.000977` | `-0.0920` (`-0.1068..-0.0768`) | `0.1459` |
| **Pooled `nonblind`** | `30 x 40 = 1,200` | `900 / 0 / 0 / 300` | `1.0000` | `[0, 300, 0, 0]`, `9.8182e-91`, `601.0` | `30/0`, `1.8626e-09` / `9.3132e-10` | `-0.0923` (`-0.1068..-0.0768`) | `0.1459` |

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
| Passing-Bablok slope (95% CI, `n=39`) | `0.987596` (`0.987399..0.987685`) | `0.987653` (`0.987479..0.987769`) |
| Passing-Bablok intercept (95% CI, `n=39`, `pp`) | `+0.03430` (`+0.02946..+0.03563`) | `+0.03047` (`+0.02311..+0.03389`) |
| Passing-Bablok ties `(0,0)` / vertical total / `-1` | `1 / 23 / 0` (`+inf:12, -inf:11`) | `2 / 23 / 0` (`+inf:16, -inf:7`) |
| Passing-Bablok CUSUM linearity `H` (`< 1.36` pass) | `1.2978` (pass) | `1.1355` (pass) |
| Passing-Bablok `n=13` level means (slope / int CI, `H`) | `0.987514` (`0.987211..0.987727`), `+0.03498` (`+0.02501..+0.03967`), `H=0.8660` | `0.987643` (`0.987446..0.987892`), `+0.03174` (`+0.01837..+0.03583`), `H=0.8660` |
| Deming `lambda = var_a_rep / var_d_rep` (from Block G) | `0.021398` | `0.051632` |
| Deming `n=39` (`df=37`) slope (JK SE, 95% CI) | `0.987521` (`SE=0.000097`, `0.987326..0.987717`) | `0.987656` (`SE=0.000048`, `0.987559..0.987754`) |
| Deming `n=39` (`df=37`) intercept (JK SE, 95% CI, `pp`) | `+0.03513` (`SE=0.00587`, `+0.02323..+0.04703`) | `+0.03024` (`SE=0.00323`, `+0.02371..+0.03678`) |
| Deming `n=13` (`df=11`) slope / int JK SE (95% CI) | `SE_b=0.000100` (`0.987301..0.987742`), `SE_a=0.00651` (`+0.02079..+0.04946`) | `SE_b=0.000056` (`0.987532..0.987780`), `SE_a=0.00377` (`+0.02194..+0.03854`) |

Both non-parametric Passing-Bablok (1983, vertical ties total `23` — order-invariant, though `+inf`/`-inf` split flips under row reversal; intercept CI via `median(y - b_U*x)` and `median(y - b_L*x)`) and Linnet (1993) repeatability-weighted Deming regression (`df = n - 2`) agree within `0.00008` in slope (`~0.98765`, i.e., `-1.235%` relative to `3.284 V`). Reporting `n = 13` level means alongside `n = 39` removes within-level replicate clustering (`1.54-1.80x` wider PB slope CI; `+11-17%` larger Deming JK SE).

**Solved `d = 1023` promotion & concave `d*(1-d)` bow:** In `arduino-esp32 2.0.17` (`esp32-hal-ledc.c:90-94`), `ledcWrite(ch, 1023)` silently promotes `duty == 1023 -> 1024` (continuous `100.000%` HIGH), while `d = 0..1022` output `d/1024`. Fitting `0..980` (`100 ms`) predicts `d = 1023` with error `+3.3716 mV` at `1023/1024` vs **`+0.2043 mV`** at `1024/1024`. Using `_d1024` (`1023 -> 1.0`), the `100 ms` 13-mean OLS residuals are **`+0.227 mV @ d=0`, `-0.463 mV @ d=384`, `-0.390 mV @ d=512`, `+0.307 mV @ d=980`, `+0.150 mV @ d=1023`** (`max_abs = 0.500 mV` across 39 points). Adding a quadratic `b2 * d * (1 - d)` term on `0..980` yields **`b2 = -2.9376 mV` (`-0.7344 mV` sag at midscale, `RMSE = 0.0657 mV` ≈ `0.52 LSB`)** at `100 ms` (`-0.7942 mV` sag, `RMSE = 0.1047 mV` at `50 ms`), reproduced out-of-sample in Block G after linear calibration (`low_10pct = +0.102 mV`, `mid_50pct = -0.435 mV`, `high_90pct = +0.274 mV` at `100 ms`). *(Cross-run update: subsequent Stage 3/3b sweeps on the same hardware measured `b2 = -0.893 ± 0.623 mV` and `+0.000 ± 0.477 mV`, so a static output-driver resistance mismatch is not supported across runs; see `analysis_v3/STAGE3_MCPWM_BENCH_REPORT.md` §4.)*

**Honest decomposition of the `-39.43 mV` (`-1.201%` vs `3.284 V`) / `-46.43 mV` (`-1.411%` vs `3.291 V`) deficit and `+1.177 mV` `d=0` offset:** Nominal datasheet losses explain `~14-16 mV` (`~0.4-0.5%`): single-ended `ADS1115` input impedance `Z_in_SE ≈ Z_CM || Z_DIFF = 6 MOhm || 15 MOhm ≈ 4.286 MOhm` (`R1 / (R1 + Z_in_SE) = 0.2328%`, `~7.64 mV` at `3.284 V`; TI `SBAS444`), `ADS1115` gain error `<= 0.15%` (`~4.93 mV` max @ `25 C`), and `GPIO21` `R_OH` droop (`~1.4-3.6 mV`, dominated by `GPIO1` `R_prot + R_PD ≈ 46 kOhm` drawing `71.4 uA`, not `R1 + Z_in_SE` drawing `0.764 uA -> 0.038 mV`). Against inactive follow-up `V_3V3_B1 = 3.291 V`, the `-46.43 mV` deficit virtually equals the generic 3.5-digit DMM `±(0.8% + 2 digits)` tolerance (`±46.33 mV` on the `20 V` range). Meanwhile, `GND_B1 - GND_B2 = 1.0 mV` (if `+ = B1, - = B2`) nearly accounts for the `d = 0 = +1.177 mV` offset, leaving `+0.177 mV` (`+1.42 LSB`), **inside** TI `SBAS444`'s `±3 LSB = ±0.375 mV` maximum offset spec (`±1 LSB = ±0.125 mV` typical). Loaded `GPIO21`/`A0` voltages at active `d = 1023` remain unmeasured.

### Block E — Non-Ratiometric `vref_mv` Ablation (`d = 1023`)

Because `ADS1115` uses an internal bandgap reference while Board 1 PWM swings between `GND` and `V_3V3_B1`, changing `vref_mv` shifts analog duty bias linearly with zero false alarms (`fp = 0`):

- At `100 ms`, `d = 1023` (`V_mean = 3.24472 V`): `-1.1961 pp` (`3284 mV`), `-1.6773 pp` (`3300 mV`), `-1.9736 pp` (`3310 mV`); shift `3284 -> 3310 mV` is **`-0.7774 pp`** (`-0.7754 pp` at `50 ms`), matching analytical `3.2447 * (1/3.310 - 1/3.284) * 100 =` **`-0.7761 pp`**.

---

## 5. Stationary Baselines, `GUM`, `CUSUM`, `MDF_90`, and Clean Ramps (Blocks G & F)

### Block G — Stationary `3 x 60` Baselines (`360` total steps, `0` hardware FPs)

| Settle | Duty | `ana_res` mean (pp) | Raw `s_A` (pp) | Cal `s_A` (pp) | `U(k=2)` single (pp) | Formal `nu_eff` | Plug-in `MDF_90` (`-` / `+`, pp) | Exploratory `TOST` (`±1, ±2, ±5 pp`) | Cal `rho_1` / `det` (`ar1`) | Cal `CUSUM` (u / `0.25 pp`) |
|---|---|---:|---:|---:|---:|---:|---|---|---|---:|
| `50 ms` | `10%` | `-0.0899` | `0.00136` | `0.00138` | `0.5904` | `1.31e+11` | `-5.25` / `+5.50` | `T / T / T` | `-0.062 / -0.166` (`T`) | `28 / 0` |
| `50 ms` | `50%` | `-0.6033` | `0.00844` | `0.00854` | `1.7341` | `6.57e+09` | `-4.75` / `+6.00` | `T / T / T` | `0.001 / -0.040` (`F`) | `12 / 0` |
| `50 ms` | `90%` | `-1.0827` | `0.00267` | `0.00271` | `1.5797` | `4.49e+11` | `-4.25` / `+6.50` | `F / T / T` | `0.030 / 0.029` (`F`) | `0 / 0` |
| `100 ms` | `10%` | `-0.0910` | `0.00171` | `0.00173` | `0.5724` | `4.63e+10` | `-5.25` / `+5.50` | `T / T / T` | `0.242 / 0.239` (`T`) | `13 / 0` |
| `100 ms` | `50%` | `-0.6013` | `0.01321` | `0.01337` | `1.7282` | `1.08e+09` | `-4.75` / `+6.00` | `T / T / T` | `0.058 / 0.040` (`F`) | `6 / 0` |
| `100 ms` | `90%` | `-1.0729` | `0.00271` | `0.00275` | `1.5730` | `4.17e+11` | `-4.25` / `+6.50` | `F / T / T` | `0.437 / 0.318` (`T`) | `25 / 0` |

*Aggregate `CUSUM` alarms across all `360` stationary steps:*
- Digital (`1024`): unfloored **`1/360`**, floored (`0.25 pp`) **`0/360`**.
- Analog raw (`1024`): unfloored **`360/360`**, floored (`0.25 pp`) **`100/360`**.
- Analog **Block H-calibrated** (`1024`, out-of-sample): floored (`0.25 pp`) **`0/360`**, **unfloored `84/360`**. Even after linear gain/offset removal, sub-millivolt residual bow/drift (`~0.1-0.4 mV`) exceeds repeatability `s_A = 0.0014-0.0134 pp`, demonstrating why physics-floored `sigma_0` is required to avoid spurious alarms. Note that `sigma_0 = s_A` here is estimated from each monitored series itself (self-calibrated diagnostic); prospective monitoring requires an independent baseline.

*GUM budget notes (`JCGM 100:2008`, `k = 2`) & `JCGM 101` Monte Carlo (200k draws):* uses rectangular DMM half-width `0.008 * 3.284 + 0.020 = 0.04627 V`, `ADS1115` gain `±0.15%`, offset `±0.375 mV` max + `1/8 LSB` average quantization in quadrature, `R1 ±5%` and `Z_in_SE ≈ 4.286 MOhm ±20%` loading in quadrature (per `JCGM 100:2008 §3.2.4`, nominal divider drop `-0.2328%` = `-0.0232 / -0.1164 / -0.2094 pp` at `10/50/90%` is flagged as unsubtracted systematic bias), exact periodic square-wave RC ripple (`1/(2*sqrt(3))`), residual transient at `t_eff = settle + 10.0 + 6.4385 ms` (`ADC_SPAN_MS = 12.877 ms`, matched to `100 ms` JSONL mean vs `12.868 ms` pooled `1,720`-step mean) with `tau_wc = 1.05 * 9.467 ms`, and 10-bit quantization. **Clause G.6.5 caveat:** rectangular Type B terms dominate (`u_vref_dmm` = **`86.5%` @ `100 ms` / `85.8%` @ `50 ms`** of variance at `90%` duty; **`u_ripple` dominates at `10%` (`85.4-90.9%`) and `50%` (`76.9-77.4%`)**). Formal Welch-Satterthwaite `nu_eff > 10^9` therefore over-covers: deterministic 200k-draw **`JCGM 101` Monte Carlo 95% half-widths** are `7.6-12.3%` tighter (`100 ms`: `±0.5009 / ±1.5994 / ±1.4067 pp` vs `GUM k=2 ±0.5724 / ±1.7282 / ±1.5730 pp`, empirical `GUM` coverage **`97.54-99.08%`**; `50 ms`: `±0.5274 / ±1.6004 / ±1.4174 pp` vs `±0.5904 / ±1.7341 / ±1.5797 pp`). `MDF_90` values are **plug-in** estimates (`sigma = max(s_A, 0.25 pp)`), not confidence-bounded `a_90/95` (`MIL-HDBK-1823A`). Per Erratum 1, `TOST` tests are **exploratory post-hoc** because `STUDY_PLAN_v2.md` did not lock a numeric equivalence margin. Also note `digital_rho1` is strongly negative at `10%/90%` (`-0.743 / -0.841` at `100 ms`) due to `1 us` timer beating (benign under `0.25 pp` floor).

### Block F — `clean_40` Non-Reset PD+IOB Ramps (`3 x 40 = 120` steps, `settle_50ms`, `0` FPs)

| Run | Feedback | Raw `rho_1` / `N_eff` (`MP`) | Cal `rho_1` / `N_eff` (`MP`) | Raw `s_A` / Cal `s_A` (pp) | Raw `CUSUM` (u/f) | Cal `CUSUM` (u/f) | Final `IOB` (`uU`) |
|---|---|---|---:|---|---:|---:|---:|
| `d2_clean40_nosync` | `None` | `0.756` / `5.57` (`3.39`) | `0.220` / `25.57` (`23.25`) | `0.0081` / `0.0024` | `40 / 0` | `15 / 0` | `102.38` |
| `d2_clean40_sync_analog` | `analog` | `0.769` / `5.23` (`3.05`) | `0.260` / `23.47` (`21.13`) | `0.0085` / `0.0024` | `40 / 0` | `8 / 0` | `101.20` |
| `d2_clean40_sync_digital` | `digital` | `0.670` / `7.90` (`5.68`) | `-0.083` / `40.00` (`40.00`) | `0.0085` / `0.0027` | `40 / 0` | `4 / 0` | `102.05` |

Out-of-sample `Block H` `50 ms` linear calibration cuts ramp `s_A` by `3.1-3.5x`, lowers `rho_1` from `0.67-0.77` to `-0.08..+0.26`, raises `N_eff` from `5.2-7.9` to `23.5-40.0`, and reduces unfloored `CUSUM` alarms from `40/40` to `4-15/40` (`0/40` floored in all cases).

**Stage 1 (`single_board_pwm`) parity check against updated `zero_failure.py`:** Re-evaluating `s1_clean_baseline_40steps.jsonl` (`n = 40`, unmasked) reproduced archived `full_n40_r1023` values exactly (`rho_1 = 0.5907092308`, `diff = 7.77e-16`; `rho1_detrended = 0.5293995115`, `diff = 6.55e-15`; `N_eff = 10.2920`), confirming zero drift on complete unmasked series.

---

## 6. RC Settle Stress (Block D) and Host-Masked Pre-Settling

| Config (`48` steps/level) | `flag & 0x08` | `m0_after_m2` `ana` mean (pp) | `m2_after_m0` `ana` mean (pp) | `m0_after_m2` `|delta|` mean (pp) | `m2_after_m0` `|delta|` mean (pp) |
|---|---:|---:|---:|---:|---:|
| `settle_100ms` | `0` | `7.875` | `98.797` | `0.060` | `1.203` |
| `settle_50ms` | `0` | `7.881` | `98.788` | `0.047` | `1.212` |
| `settle_5ms` | `0` | `8.416` | `98.305` | `0.485` | `1.695` |

Relative to the `100 ms` steady-state span (`90.9218 pp`), `settle_5ms` retained only `0.5949%` residual (`m0_after_m2`, implied `t_eff = 48.51 ms` at `tau = 9.467 ms`) and `0.5413%` (`m2_after_m0`, implied `t_eff = 49.41 ms`). Because `5 ms + 10 ms capture + 6.44 ms ADC midpoint = 21.44 ms`, the excess `~27-28 ms` reflects silent pre-settling during Windows `CH343` USB-serial turnaround before Board 2 started `delay_us_split(5000)`. (An ephemeral stdout-only diagnostic probe outside the 44-file archive previously showed `host_b1 ≈ 29.55-31.25 ms` and a `2 ms` vs `5 ms` ratio yielding `tau_RC = 9.596 ms`, `+1.36%` vs `R1 * C1 = 9.467 ms`; raw probe output is not archived.) Any future `< 2*tau` transient test must trigger `t_0` from Board 2's `GPIO1` edge rather than host command timing.

---

## 7. Hardened `dual_board2` (`Swarm 0.14.0`) Aliasing Cliff (Block I, `9 x 20 = 180` steps)

| Case (true `/1024` pulse/notch width) | Caught / 20 | `step_fault_flag` | `edges` | `periods` | `guard_fault` | Mean `d_ana` (%) |
|---|---:|---|---|---|---|---:|
| `m0_d1013` (`10.742 us` notch @ `1 kHz`) | `0 / 20` | `{0: 20}` | `{20: 20}` | `{9: 20}` | `none: 20` | `97.7235` |
| `m0_d1021` (`2.930 us` notch @ `1 kHz`, raw key `1p953us`) | `0 / 20` | `{0: 20}` | `{10: 20}` | `{0: 20}` | `none: 20` | `98.5002` |
| `m3_d5` (`2.441 us` pulse @ `2 kHz`) | `0 / 20` | `{0: 20}` | `{20: 20}` | `{0: 20}` | `none: 20` | `0.5146` |
| **`m3_d6` (`2.930 us` pulse @ `2 kHz`)** | **`20 / 20`** | `{4: 20}` | `{20: 20}` | `{19: 15, 18: 5}` | `freq_drift: 20` | `0.6126` |
| **`m3_d7` (`3.418 us` pulse @ `2 kHz`)** | **`20 / 20`** | `{4: 20}` | `{20: 16, 21: 4}` | `{19: 20}` | `freq_drift: 20` | `0.7066` |
| `m3_d8` (`3.906 us` pulse @ `2 kHz`) | `20 / 20` | `{4: 20}` | `{40: 19, 41: 1}` | `{19: 20}` | `freq_drift: 20` | `0.8055` |
| `m3_d1016` (`3.906 us` notch @ `2 kHz`) | `20 / 20` | `{4: 20}` | `{40: 20}` | `{19: 20}` | `freq_drift: 20` | `98.0137` |
| `m3_d1017` (`3.418 us` notch @ `2 kHz`) | `20 / 20` | `{10: 15, 14: 5}` | `{30: 12, 29: 8}` | `{9: 12, 8: 8}` | `none: 15, period_oob: 5` | `98.1065` |
| `m3_d1018` (`2.930 us` notch @ `2 kHz`) | `0 / 20` | `{0: 20}` | `{20: 20}` | `{0: 20}` | `none: 20` | `98.2081` |

`m3_d6` (`2.930 us`) and `m3_d7` (`3.418 us`) improved from **`0/23`** on Board 1 (`Swarm 0.13.0`) to **`20/20`** on Board 2 (`Swarm 0.14.0`): the `CHANGE` ISR captured rising edges at `500 us` (`2000 Hz` -> `flag = 4`, `freq_drift`) while dropping falling edges (`periods = 18-19`). Silicon voltage confirms `m0_d1021` is a **`2.930 us` (`3.100`-tick)** low-going notch (`v_d1023 - v_d1021 = 9.819 mV`), NOT `1.953 us`. The apparent rising-vs-falling asymmetry between `m3_d6` (`20/20`) and `m3_d1018`/`m0_d1021` (`0/20`) stems from the software ISR itself (`dual_board2.ino:221-256`): `~1.5-2.5 us` interrupt latency samples the leading edge and drops the trailing edge, and `on_capture_edge()` only timestamps `level == 1` rising edges into `g_period_count` (so a leading rising edge counts `18-19` periods at `500 us`, while a leading falling edge leaves `periods = 0`, bypassing `observeCyclePeriods`; `m0_d1021` at `dc=1021 > 1018` enters `rail_majority`, skipping `observePulseWindow`, and `m3_d1017` aliases to `d_dig = 44.14-49.80%`, `pmax = 1500 us`). True remaining double-blind software-ISR zones are `m3_d5` (`2.441 us`, `0/20`) and high-duty notch `m3_d1018` (`2.930 us`, `0/20`, `d_ana = 98.21%`). Both healthy controls (`m0_d1013`, `m0_d1021`) showed `0/20` false positives. (See Stage 3b `hil_dual_b2_mcpwm_v2` in `analysis_v3/STAGE3_MCPWM_BENCH_REPORT.md` for the dual-channel `80 MHz` `MCPWM` hardware capture with chronological `CAP0`/`CAP1` merging that resolves both this blind zone and Stage 3 v1's sub-`2 us` notch ISR dispatch inversion.)

---

## 8. Multi-Duty, Adversarial Probe, Latch, and CRC-16 Checks (Blocks J & K)

- **Block J1 (`multiduty_3x4x3`, `36` steps):** `TP = 27, FP = 0, FN = 0, TN = 9` (`precision = 1.0, recall = 1.0, F1 = 1.0`).
- **Block J2 (`observability_probe_120`, `60` non-blind + `60` blind):**
  - Excluding `2` null-fault cases (`dc0_m1`, `dc1023_m2`; `33` remaining faulted steps): `non_blind = 18/33 (54.55%)`, `blind = 6/33 (18.18%)`.
  - Excluding all `4` physically DC-invariant rail cases (`dc0_m1`, `dc0_m3`, `dc1023_m2`, `dc1023_m3` — all measured `edges = 0`, flat `0%`/`100%`; `27` remaining faulted steps): `non_blind = 18/27 (66.67%)`, `blind = 6/27 (22.22%)`.
  - Raw unadjusted: `non_blind`: `TP=18, FP=0, FN=21, TN=21 (46.15%)`; `blind`: `TP=6, FP=3, FN=33, TN=18 (15.38%)`.
  - *Safety note on `dc1_m0` (`0.977 us` pulse @ `1 kHz`):* falling edges are dropped (`edges = 10, periods = 0, d_ana = 0.13%, flag = 4`, **`3/3` blind FPs**, `0/3` non-blind). Do **not** mask `periods == 0` with the `0.30 V` (`9.14%` duty @ `3.284 V`) `BLIND_MIDSCALE_MARGIN_V`, which would silence high-frequency bursts up to `~9%` duty.
- **Block K1 (latch persistence):** `3/3` sequences stayed latched across clean follow-on steps and cleared on `RESET`.
- **Block K2 (`CRC-16/CCITT-FALSE`):** `3/3` corrupted frames rejected (`bad_crc`) on Board 1 and `3/3` on Board 2.

---

## 9. Fixes Applied in Round 2 Audit (No Hardware Re-Run or Re-Flash Needed)

Two independent audits confirmed the immutable 2,770-step Stage 2 silicon dataset and frozen firmware binaries (`87f34060...` / `ec11abac...`) require **no hardware re-run or re-flash** (re-flashing `dual_board2` would orphan the archived binary provenance). Changes applied (pending commit/push approval):

1. **`CodonTraceSwarm`:** Created annotated git tag **`0.14.0`** on `50f2d860f0e40da880b49d7bb7639e069d68b219` (zero code change).
2. **`codontrace-genesis` (`zero_failure.py`, `test_claimgate_zero_failure.py`):** Changed `cusum_two_sided` default to `reset_on_unmask: bool = False` (preserving pre-mask buildup for persistent faults straddling masks), added optional `freeze_while_masked: bool = False` (skips masked updates while keeping pre-mask state), changed zero-contiguous-pair `rho_1` from `0.0` to `math.nan` (with `math.isfinite` guard on `ar1_warning`), eliminated gappy missing-pair denominator attenuation in `_contiguous_rho1` (`c1 / c0` when gappy; exact `sum/denom` when complete), clarified masked-step docstring semantics, and added tests for persistent straddling faults, `freeze_while_masked`, `NaN` zero-pair `rho_1`, gappy `rho_1 == 1.0`, and gappy true-index OLS detrending.
3. **`claimgate-esp32-s3-hil` (`fault_free_frontier.py`, `dual_board_v2.py`, `test_dual_board_v2.py`, `run_stage2_dual_board_campaign.py`, `.github/workflows/ci.yml`):** Forwarded `reset_on_unmask` and `freeze_while_masked` through `fault_free_frontier.cusum_two_sided`; unified `_SimBoard2Transport._simulate_ads1115` timing to measured `12.877 ms` (`1.6096 ms/sample`, midpoint `6.4385 ms`); added fail-fast `args.out.exists()` guard before handshake in `dual_board_v2.py:main()`; tightened `test_rc_under_settled_vs_5tau_bias` (`7.5 < rmse < 9.5`, `> 40x` `50 ms`, `0.94 < ccc < 0.99`); fixed cumulative `crc_errors` aggregation (`max`, not `+=`) in `run_stage2_dual_board_campaign.py`; added `.github/workflows/ci.yml`.
4. **`claimgate-esp32-s3-hil` (`scripts/analyze_stage2_dual_board.py`, `STUDY_PLAN_v2_errata.md`, this report):** Switched `_gum_budget` to `Z_in_SE = Z_CM || Z_DIFF = 4.286 MOhm` and `ADC_MID_MS = 6.4385 ms`, added formal `nu_eff` + `Annex G.6.5` caveat, renamed `u_ads_off_var_pp2`, added session-level exact/mid-p McNemar + Haldane-Anscombe `OR` label, Passing-Bablok 95% intercept CI, Deming jackknife SE/CI, Block I `actual_pulse_or_notch_width_us`, Block J2 `excl4` recall, follow-up DMM check metadata, fixed `-0.7761 pp` arithmetic & `±0.375 mV` max offset wording, and recorded Stage 1 parity (`diff <= 6.55e-15`).
5. **Deferred Stage 3 firmware / hardware items (do NOT patch into frozen Stage 2 binaries):** `dual_board2` defensive `BadFormat` `\n` reset, `i2c_recoveries` counter, `#ifndef HIL_I2C_CLOCK_HZ`, `Ads1115Wire` raw `rc`, `Wire.setTimeOut` after `Wire.begin`, `I2cBusRecovery` SCL-low-before-SDA-low, dual-channel `MCPWM` capture (`MCPWM_CAP_0/1` @ `80 MHz`) or `RMT_CHANNEL_4..7` RX capture for sub-`3 us` pulses, and a heterogeneous guardian (`RP2040`/`STM32`).
