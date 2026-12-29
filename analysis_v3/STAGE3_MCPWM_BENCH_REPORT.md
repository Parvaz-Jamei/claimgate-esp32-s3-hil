# Stage 3 Real-Silicon Bench Report: Dual-Channel 80 MHz `MCPWM` Guardian Upgrade

**Analysis status:** Stage 3 (seeds `20100`-`20502`) and Stage 3b (seeds `21100`-`21502`) are **exploratory, post-hoc bench upgrades**. Neither was preregistered in `STUDY_PLAN_v2.md` or `STUDY_PLAN_v2_addendum.md`, and Stage 3b was run after inspecting the Stage 3 v1 results. They are not preregistered confirmatory analyses.  

**Author:** `parvaz-jamie`  
**Scope disclaimer:** Engineering methodology research only — **NOT** clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## 1. Purpose and Hardware Identity

Stage 3 replaces the frozen Stage 2 software `CHANGE`-ISR edge capture (`hil_dual_b2_v1`, `ec11abac...`) on Board 2 with dual-channel ESP32-S3 **`MCPWM_UNIT_0` hardware capture** (`80 MHz APB_CLK`, `12.5 ns/tick`, `CAP0` rising + `CAP1` falling on the same physical `GPIO1`) and **hardware-edge-anchored RC timing**, with **zero rewiring** and **zero modification** to frozen Board 1 or archived Stage 1/2 artifacts.

| Role | Port / MAC | Firmware Schema | Firmware SHA-256 | Notes |
|---|---|---|---|---|
| Board 1 (DUT, frozen) | `COM6` / `fc:01:2c:d2:08:44` | `hil_dual_b1_v1` | `87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b` | Unchanged from Stage 2 |
| Board 2 Stage 2 (frozen) | `COM14` / `fc:01:2c:d2:2d:98` | `hil_dual_b2_v1` | `ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911` | Software `CHANGE`-ISR |
| Board 2 Stage 3 v1 | `COM14` / `fc:01:2c:d2:2d:98` | `hil_dual_b2_mcpwm_v1` | `8897b04c4e8c0abe0a42bffad489bac3b47786fe8292d1ba59f009bb2f3b50b0` | Raw JSON: `stage3_mcpwm_silicon.json` (`1,013,127 B`, `SHA-256 = 3d840cab074f303058b4824776ea60053406eaa46dfaf8cd76f86fe4bdf6532b`) |
| Board 2 Stage 3b v2 | `COM14` / `fc:01:2c:d2:2d:98` | `hil_dual_b2_mcpwm_v2` | `5c8488bcae5990fa7035dacab8b1e95c76e558705db5f64a8e453263287b6616` | Raw JSON: `stage3b_mcpwm_silicon.json` (`1,025,753 B`, `SHA-256 = e783848a80aebcc4fda87acc70e7959a6bf89214043533169a9456144914f73f`) |

**Summary JSON:** `analysis_v3/stage3_mcpwm_summary.json` (`28,551 B`, `SHA-256 = d5c31b236474924bfcb393032a81c2f4cb8738829e79165c78c3ab07253da395`).  
**Passive bench setup:** `R1 = 10.0 kOhm`, `R_prot = 991 Ohm`, `C1 = 946.7 nF` (`105J100` film, nominal `R1*C1 = 9.467 ms`, `Z_in_SE = Z_CM || Z_DIFF = 4.286 MOhm` loaded `tau_eff = 9.445 ms`), `ADS1115 @ 0x48` (`SDA = GPIO14`, `SCL = GPIO47`, `400 kHz`, `±4.096 V`, `860 SPS`, `0xC3E3`).  
**Session health (Stage 3b):** `SELFTEST = 0.00108 V`, `i2c_recoveries = 0`, `format_errors = 0`, `overflows = 0`, `cap_overflow = 0` on all `504` steps, `CRC-16` bad-frame rejection `3/3` on Board 1 and `3/3` on Board 2 (`crc_errors_end = 3`), `latch_persistence = 3/3` (cleared cleanly on `RESET`), elapsed `104.68 s`.

## 2. Three-Way Comparison: Stage 2 `CHANGE`-ISR vs Stage 3 v1 vs Stage 3b v2

Two real findings surfaced in Stage 3 v1 raw JSON and were resolved in Stage 3b v2:

1. **ESP-IDF `CAP0`-before-`CAP1` ISR dispatch inversion on sub-`2 us` LOW notches:** In Stage 3 v1, `m0_d1022_1p953us_notch` (`10/20` reps) and `m3_d1022_0p977us_notch` (`14/20` reps) captured every edge and exact `low_min_ticks` (`156` / `78`), yet recorded `high_min_ticks = 0` (`duty_pct_digital = 100.0%`) because `CAP0` (rising) ran before `CAP1` (falling) inside the shared ISR. Stage 3b v2 replaces stateful edge pairing with per-channel timestamp buffers (`MAX_CAP_PER_CH = 128`) merged chronologically using wraparound-safe signed 32-bit modular arithmetic (`tick_after`), eliminating **100%** of inversions (`hmin0 = 0/20` on all `12/12` cases).
2. **Host serialization before `MEASURE_ON_CHANGE`:** In Stage 3 v1, waiting for Board 1's `~30 ms` `STEP` JSON reply before issuing `MEASURE_ON_CHANGE` left `2/5/10/20 ms` delays clipped at `dur ≈ 52-62 ms` despite `edge_anchored = 5/5`. Stage 3b v2 adds `MEASURE_RC_ON_CHANGE <seq> <settle_us> <adc_samples> <timeout_ms>` (reading `ADS1115` first with on-chip `adc_t_start_us` / `adc_t_end_us` relative to hardware edge `t_0`) paired with non-blocking `STEP` transmission.

### Aliasing Cliff (`n = 20` Repeats Each)

| Case | Stage 2 `CHANGE`-ISR | Stage 3 v1 (`8897b04c`) | Stage 3b v2 (`5c8488bc`) | Min Pulse/Notch (`12.5 ns/tick`) |
|---|---:|---:|---:|---:|
| `m0_d1013_10p742us_notch` | `0/20` (`98.928%`) | `0/20` (`hmin0=0`, `98.925%`) | `0/20` (`hmin0=0`, `98.925%`) | `lmin = 860 ticks` (`10.750 us`) |
| `m0_d1021_2p930us_notch` | `0/20` (`100.0%` missed!) | `0/20` (`hmin0=0`, `99.707%`) | `0/20` (`hmin0=0`, `99.707%`) | `lmin = 234 ticks` (`2.925 us`) |
| `m0_d1022_1p953us_notch` | not run | `0/20` (`hmin0=10`, `99.902%`) | **`0/20` (`hmin0=0`, `99.805%`)** | `lmin = 156 ticks` (`1.950 us`) |
| `m0_dc1_0p977us_blind` | FP `3/3` in probe | `0/20` (`hmin0=0`, `0.097%`) | **`0/20` (`hmin0=0`, `0.097%`)** | `hmin = 77 ticks` (`0.963 us`) |
| `m0_dc1_0p977us_nonblind` | not run | `0/20` (`hmin0=0`, `0.097%`) | **`0/20` (`hmin0=0`, `0.097%`)** | `hmin = 77 ticks` (`0.963 us`) |
| `m3_d1_0p488us` | blind | `20/20` (`hmin0=0`, `0.094%`) | **`20/20` (`hmin0=0`, `0.094%`)** | `hmin = 37 ticks` (`0.463 us`) |
| `m3_d5_2p441us` | **`0/20` (missed!)** | `20/20` (`hmin0=0`, `0.484%`) | **`20/20` (`hmin0=0`, `0.484%`)** | `hmin = 193 ticks` (`2.413 us`) |
| `m3_d6_2p930us` | `20/20` (`0.0%` duty) | `20/20` (`hmin0=0`, `0.584%`) | **`20/20` (`hmin0=0`, `0.584%`)** | `hmin = 233 ticks` (`2.913 us`) |
| `m3_d7_3p418us` | `20/20` (`0.0%` duty) | `20/20` (`hmin0=0`, `0.679%`) | **`20/20` (`hmin0=0`, `0.679%`)** | `hmin = 271 ticks` (`3.388 us`) |
| `m3_d8_3p906us` | `20/20` (`0.813%`) | `20/20` (`hmin0=0`, `0.779%`) | **`20/20` (`hmin0=0`, `0.779%`)** | `hmin = 311 ticks` (`3.888 us`) |
| `m3_d1018_2p930us_notch` | **`0/20` (missed!)** | `20/20` (`hmin0=0`, `99.414%`) | **`20/20` (`hmin0=0`, `99.414%`)** | `lmin = 234 ticks` (`2.925 us`) |
| `m3_d1022_0p977us_notch` | blind | `20/20` (`hmin0=14`, `99.941%`) | **`20/20` (`hmin0=0`, `99.804%`)** | `lmin = 78 ticks` (`0.975 us`) |

**Physical threshold skew note:** Positive narrow pulses (`m3_d1/d5/d6/d7/d8`) measure `1.38-2.44 ticks` (`17.2-30.5 ns`) shorter than ideal `/1024` widths, whereas negative notches (`m0_d1013/d1021/d1022`, `m3_d1018/d1022`) span `-0.375` to `+0.625 ticks` (`-4.7` to `+7.8 ns`), consistent with `R_prot = 991 Ohm` driving ESP32-S3 input pin capacitance and asymmetric CMOS thresholds.

### Adversarial Observability Probe (`S3B-J2`, `n = 120`)

- `non_blind`: `TP = 27`, `FP = 0`, `FN = 12`, `TN = 21` (`dc1_m0 FP = 0/3`; only mathematically indistinguishable rail-saturated cases `dc0_m1`, `dc0_m3`, `dc1023_m2`, `dc1023_m3` missed).
- `blind`: `TP = 15`, `FP = 0`, `FN = 24`, `TN = 21` (`dc1_m0 FP = 0/3`, down from `3/3` in Stage 2).

## 3. Unclipped Hardware-Edge-Anchored RC Step Response (`S3B-D`, `n = 90`, `1`-Shot `ADS1115`)

All `45/45` rising and `45/45` falling transitions were hardware-edge-anchored (`edge_anchored = true`; single-shot `ADS1115` read span `1.820-1.853 ms` rise, `1.809-1.853 ms` fall, incl. I2C overhead). Values below are taken verbatim from `analysis_v3/stage3_mcpwm_summary.json`:

| Nominal `settle_us` | Rise `t_mid` (ms) | Rise Mean (V) | Rise SD (mV) | Fall `t_mid` (ms) | Fall Mean (V) | Fall SD (mV) | Implied Rise `V_inf` @ Fall `tau` (V) |
|---:|---:|---:|---:|---:|---:|---:|---:|
| `0` | `0.956` | `0.28162` | `11.30` | `1.807` | `2.71072` | `26.54` | `3.2329` |
| `2000` | `2.953` | `0.84480` | `75.03` | `3.007` | `2.39135` | `30.39` | `3.2594` |
| `5000` | `5.845` | `1.47825` | `50.97` | `5.953` | `1.75637` | `42.67` | `3.2644` |
| `10000` | `11.048` | `2.22878` | `36.86` | `10.910` | `1.04533` | `29.23` | `3.2647` |
| `15000` | `15.934` | `2.64392` | `17.41` | `15.835` | `0.62425` | `5.92` | `3.2648` |
| `20000` | `20.719` | `2.88775` | `7.11` | `20.760` | `0.37300` | `6.76` | `3.2636` |
| `30000` | `30.752` | `3.12015` | `2.85` | `30.806` | `0.13107` | `1.57` | `3.2510` |
| `50000` | `50.856` | `3.23002` | `0.56` | `50.714` | `0.01713` | `0.25` | `3.2459` |
| `100000` | `100.509` | `3.24552` | `0.13` | `100.570` | `0.00080` | `0.07` | `3.2456` |

- *(SDs at `0-20 ms` reflect FreeRTOS `1 ms` `delay()` tick jitter — waking up to `~489 us` early — all captured directly by on-chip `adc_t_mid_us`!)*
- **3-parameter nonlinear exponential fit (`45` raw points each; `%` relative to `~3.246 V` signal span, not `4.096 V` PGA full-scale):**
  - **Rise (`M0`):** `tau = 9.4112 ± 0.0084 ms` (**`-0.358%`** vs `tau_eff = 9.445 ms`), `v_inf = 3.246338 V`, `v0 = -0.037800 V`, `RMSE = 2.3526 mV` (`0.072%` of span, `BIC = -533.28`).
  - **Fall:** `tau = 9.5446 ± 0.0016 ms` (**`+1.055%`** vs `tau_eff = 9.445 ms`), `v0 = 3.275812 V`, `v_inf = 0.000938 V`, `RMSE = 0.4040 mV` (`0.012%` of span).
- **Fixed-endpoint `(t_shift, tau)` fit** (accounts for asymmetric I2C config write vs poll inside the `1.81-1.85 ms` single-shot read):
  - **Rise:** `t_shift = 0.1122 ms`, `tau = 9.4045 ± 0.0062 ms`, `RMSE = 2.3910 mV`.
  - **Fall:** `t_shift = 0.0885 ms`, `tau = 9.5458 ± 0.0012 ms`, `RMSE = 0.4100 mV`.
- **Diagnostic finding on rise trajectory (`M2` step-rail transient model):** Inverting the rising curve with fall's exact `(t_shift, tau)` shows an elevated implied `V_inf ≈ 3.2644-3.2648 V` across `5-20 ms`, decaying through `3.2510 V` at `30 ms` back to `3.2456 V` at `100 ms`. A piecewise first-order RC model with an in-step drive overshoot `dV = +17.301 mV` (`+0.53%` of span) lasting `t_cut = 20.133 ms` reduces rise `RMSE` from `2.3526` to **`0.6309 mV`** (`ΔBIC = -114.64`, `t_shift = 0.0982 ms`, `tau = 9.5253 ms` matching `tau_fall = 9.5458 ms` within `0.21%`). Note also that `S3B-D`'s `100 ms` plateau (`3.24552 V`) exceeds `S3B-H`'s `d = 1023` mean (`3.24448 V`) by `+1.04 mV`. Direct oscilloscope probing on `GPIO21` and `3V3_B1` is required to isolate the physical source (absent on fall where `GPIO21 = 0 V`).

## 4. Direct Proof of `d = 1023 -> 1024` LEDC Promotion & Cross-Run Bow Falsification

Direct measurement of `d = 1022` vs `d = 1023` (`3` reps each at `100 ms` settle):

- **Stage 3 v1:** `d = 1022 = 3.238070 V`, `d = 1023 = 3.244417 V`, **`jump = +6.3467 mV` (`2.0039` ticks of `3.167 mV`)**.
- **Stage 3b v2:** `d = 1022 = 3.238097 V`, `d = 1023 = 3.244480 V`, **`jump = +6.3833 mV` (`2.0156` ticks of `3.167 mV`)**; error vs `1024/1024` = **`+0.2368 mV`** vs `+3.4038 mV` against `1023/1024`.

This directly confirms `arduino-esp32 2.0.17` `esp32-hal-ledc.c:90-94` (`duty == 1023` promoted to `1024`, continuous `100%` HIGH).

**Cross-run falsification of a static `d*(1-d)` bow (`d <= 1022`):**

| Dataset | `b0` (mV) | `b1` (V) | `b2` ± SE (mV) | Mid-scale `b2/4` (mV) | RMSE (mV) |
|---|---:|---:|---:|---:|---:|
| Stage 2 (`50 ms`, `12` lvls) | `1.220` | `3.243666` | `-3.177 ± 0.426` | `-0.794` | `0.105` |
| Stage 2 (`100 ms`, `12` lvls) | `1.222` | `3.243688` | `-2.938 ± 0.267` | `-0.734` | `0.066` |
| Stage 3 v1 (`100 ms`, `13` lvls) | `1.172` | `3.243250` | `-0.893 ± 0.623` | `-0.223` | `0.177` |
| Stage 3b v2 (`100 ms`, `13` lvls) | `1.234` | `3.243009` | `+0.000 ± 0.477` | `+0.000` | `0.136` |

Because the concave `b2` term dropped from `-2.938 mV` (Stage 2) to `-0.893 mV` (Stage 3 v1) to `+0.000 mV` (Stage 3b v2) across identical hardware, cross-run replication **does not support** a static `R_OH - R_OL ≈ +9.1 Ohm` driver-resistance hypothesis. The `±0.2-0.8 mV` (`±0.025%` of span) mid-scale variation is better attributed to transient/thermal/supply-rail or measurement-phase drift; direct active DMM/oscilloscope measurement remains required to isolate it further.

## 5. Limitations and Known Firmware v2 Follow-Ups

- Both boards remain homogeneous `ESP32-S3-CAM N16R8` silicon (`n = 1` DUT, `n = 1` Guardian); heterogeneous Guardian silicon (`RP2040`/`STM32`) and `MCP4725` DAC remain future work.
- Stage 3b executed targeted single-pair blocks (`504` steps + `6` CRC-16 frames) rather than re-running the full `2,770`-step Stage 2 cohort; Stage 2's archived `data/raw_v2/` dataset remains immutable and valid for all `n = 40`/`n = 30` session statistics.
- Active `GPIO21` and `A0` voltages at `d = 1023` remain unmeasured by DMM, and the `~+17 mV / 20 ms` `S3B-D` rise transient awaits oscilloscope capture.
- To preserve exact source-to-binary parity with the flashed `hil_dual_b2_mcpwm_v2` image (`5c8488bc...`), three non-triggering firmware follow-ups identified during code audit are deferred to a future `v3` image: (a) copying `g_high_sum_ticks`/`g_high_count` in the `cap_overflow` branch (`> 12.8 kHz`, never triggered in Stage 3b where `cap_overflow = 0`), (b) adding a sub-`1 ms` `esp_timer_get_time()` tail-spin to `delay_us_split()` to eliminate FreeRTOS 1-tick early wakeup (`adc_t_mid_us` already logs true elapsed time in `MEASURE_RC_ON_CHANGE`), and (c) checking stuck-LOW `SCL` / remaining-LOW `SDA` status in `i2c_bus_clear_um10204()` plus two minor comment cleanups (`last_edge` vs `+500 us`, `3 ms` vs `2 ms`).
- Source-comment note: in `firmware/esp32s3_hil_v3_dual_board2_mcpwm/esp32s3_hil_v3_dual_board2_mcpwm.ino` (line 347), the comment `80 MHz / 1 = 12.5 ns/tick` is imprecise: the MCPWM capture `cap_prescale` divides the input capture signal (edges), not `APB_CLK` (ESP-IDF MCPWM capture documentation: prescale is the prescaler of the input signal; `0`/`1` means bypass). With `cap_prescale = 1u` the prescaler is bypassed, so the capture timer still ticks at `80 MHz` (`12.5 ns/tick`) and no result changes. The source file is left unmodified because its SHA-256 (`8a5686c9...`) is recorded in the `research-notebook` Stage 3 archive `SHA256SUMS.txt`.
