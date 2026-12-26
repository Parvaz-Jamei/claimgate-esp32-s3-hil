# Study Plan v2 (Prospective Companion Protocol — Revision R1 / v7 Prep)

**Study ID:** `claimgate-esp32-s3-hil-v2`  
**Status:** Prospective protocol draft prepared before Phase 2 evaluation cohort execution  
**Target Platform:** `codontrace-genesis` (`claimgate_bundle_v2`, `bundle_from_hil_study`) and `CodonTraceSwarm` (`0.13.0` / `b1cd7dd`)  
**Prior Archived Baseline (Untouched):** `v6` (`STUDY_PLAN.md`, firmware SHA-256 `854e464d`, Zenodo DOI `10.5281/zenodo.25585554`). This protocol will receive a separate future Zenodo DOI upon execution and archival.

> **Scope & Safety Disclaimer:** Bench-level software/hardware-in-the-loop (HIL) validation study of deterministic evidence auditing (ClaimGate). It is **not** a medical device, SaMD, SiMD, IVD, clinical validation, FDA clearance, CE mark, IEC 62304 classification, or ASME V&V 40 certification.

---

## 1. Version Separation & Integrity Rule

1. All `v6` files (`STUDY_PLAN.md`, `src/hil_study/bergman.py`, `src/hil_study/build_bundle.py`, `src/hil_study/protocol.py`, `src/hil_study/v5_unified_eq.py`, `firmware/esp32s3_hil/`, `data/raw/*`, `analysis/*`, and Zenodo `10.5281/zenodo.25585554`) remain strictly immutable.
2. Calibration seeds (`9001..9010`) are strictly disjoint from both legacy `v6` seeds (`1001..1030`) and the fresh evaluation cohort (`2001..2040`).
3. **LF-normalized SHA-256 locking note:** Compute `preregistration_digest` over LF-normalized UTF-8 bytes (`content.replace("\r\n", "\n").encode("utf-8")`) of this file after final review and prior to running any evaluation seed in `2001..2040`.

---

## 2. Primary Physiological Plant: Hovorka et al. (2004) Nonlinear T1D Model

Implemented in `src/hil_study/hovorka.py` with strict SI/molar internal units and explicit unit-conversion helpers (`mg_dl_to_mmol_l`, `mmol_l_to_mg_dl`, `carbs_g_to_mmol`, `u_per_h_to_mu_per_min`, `mu_per_min_to_u_per_h`), `MG_DL_PER_MMOL_L = 18.0182`, and `MW_GLUCOSE_G_PER_MOL = 180.1559 g/mol`.

- **Subcutaneous insulin absorption (`S1, S2` [mU], plasma `I` [mU/L]):**
  `dS1/dt = u - S1/tau_I`, `dS2/dt = (S1 - S2)/tau_I`, `dI/dt = S2/(tau_I * V_I) - ke * I`, with nominal `tau_I = 55 min`, `V_I = 0.12 * BW`, `ke = 0.138 min^-1`.
- **Three remote insulin actions (`x1, x2` [min^-1], `x3` [dimensionless]):**
  `dx_i/dt = -ka_i * x_i + kb_i * I`, where `kb_i = ka_i * S_I*` (`ka1=0.006, ka2=0.06, ka3=0.03 min^-1`; nominal `S_IT=51.2e-4 L/(mU*min)`, `S_ID=8.2e-4 L/(mU*min)`, `S_IE=520e-4 L/mU`).
- **Two-compartment gut carbohydrate absorption (`D1, D2` [mmol]):**
  Meals inject `A_G * carbs_g_to_mmol(carbs_g)` (`A_G = 0.8`) into `D1` at exact meal-time substep boundaries; `dD1/dt = -D1/tau_G`, `dD2/dt = (D1 - D2)/tau_G`, `U_G = D2/tau_G` (nominal `tau_G = 40 min`).
- **Two-compartment glucose subsystem (`Q1, Q2` [mmol], `G = Q1/V_G` [mmol/L]):**
  `V_G = 0.16 * BW`, `F01 = 0.0097 * BW`, `EGP0 = 0.0161 * BW`, `k12 = 0.066 min^-1`, renal clearance `F_R = 0.003 * (G - 9.0) * V_G` for `G >= 9.0 mmol/L`, `EGP = EGP0 * max(0, 1 - x3)`.
- **Integrator & numerical bounds:** Explicit RK4 with `25` substeps per `5-min` control step (`dt = 0.2 min`); exact meal-boundary substep splitting; positivity floors `S1, S2, I, x1, x2, x3, D1, D2, Q2 >= 0` and `G >= 1.0 mmol/L` (`18.02 mg/dL`).
- **Exact fasting equilibrium solver (`solve_basal_equilibrium`):** Bisection on the strictly monotone steady-state residual solves `(u_b, state)` to `tol = 1e-14`. Verified across all calibration seeds `9001..9010`: **24-h zero-meal max |dG| < 1e-6 mg/dL**.
- **Structural ablation plant (`src/hil_study/bergman_sc.py`):** Extended Bergman minimal model with two-compartment subcutaneous insulin `(S1, S2)` (`tau_I = 55 min`), verified zero-meal 24-h max drift `0.000e+00 mg/dL` across `9001..9010`.

---

## 3. Decoupled CGM Sensor Error Model (`src/hil_study/cgm_model.py`)

Controllers observe `G_cgm` (or zero-order-held last valid value during dropouts), while **all clinical metrics (`TIR`, `TBR<70`, `TBR<54`, `TAR>180`, `%CV`) are computed strictly on true plasma glucose `G_true`**.

- **Interstitial lag:** First-order plasma-to-interstitial lag `tau_ig_min` in `[5.0, 15.0]` min; primary calibration value `10.0 min`, sensitivity grid `(5.0, 10.0, 15.0)` min.
- **Correlated noise & drift:** Stationary AR(1) noise (`ar1_phi = 0.7`, `noise_sigma_mg_dl = 6.0 mg/dL`) plus calibration offset and linear drift (Breton & Kovatchev, 2008, *J. Diabetes Sci. Technol.* 2(5):853-862; Facchinetti et al., 2014, *IEEE Trans. Biomed. Eng.* 61(3):620-629).
- **Dropouts:** Missing readings emit explicit `None` with controller zero-order-hold fallback.
- **PISA compression lows:** Rapid downward attenuation and exponential recovery modeled per Baysal et al. (2014, *J. Diabetes Sci. Technol.* 8(6):1091-1096, PMID `25316716`, DOI `10.1177/1932296814553267`).

---

## 4. Subcutaneous-Aware Controller (`pd_iob_control`) & Calibration on `9001..9010`

`PDIOBController` runs in **observer mode** using only delivered insulin history `u_delivered` (zero access to hidden `(S1, S2, I, x1, x2, x3)` states), tracking two-compartment excess insulin above programmed patient basal `u_basal_mu_min` with fixed nominal `iob_tau_min = 55.0 min`.

Control law (mirrored in `firmware/esp32s3_hil_v2/esp32s3_hil_v2.ino`):
- `u_raw = u_basal + kp * (G - G_target) + kd * (dG/dt) - k_iob * IOB_mU`
- Hypo suspend: `u_cmd = 0.0` if `G < hypo_cutoff_mg_dl`; clamped to `[0.0, 120.0] mU/min`.

### Calibration Results (Seeds `9001..9010` Only; CGM `tau_ig=10 min, phi=0.7, sigma=6 mg/dL`)

| Candidate | `kp` | `kd` | `k_iob` (`min^-1`) | Hypo Cutoff | CL TIR (%) | CL TBR<70 (%) | CL TBR<54 (%) | FB TIR (%) | SH TIR / TBR<70 (%) | ISO TIR (%) | `d_z` (FB, SH, ISO) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `naive_bergman_pd` | 0.45 | 1.80 | 0.000 | 80.0 | 39.41 | 41.56 | 35.14 | 7.71 | 22.85 / 75.03 | 50.90 | (9.04, 2.15, -1.88) |
| `cand_A` | 0.25 | 2.00 | 0.015 | 85.0 | 64.20 | 3.72 | 0.17 | 7.71 | 48.40 / 48.58 | 41.74 | (8.72, 1.05, 4.37) |
| `cand_B` | 0.25 | 2.00 | 0.020 | 85.0 | 65.69 | 0.28 | 0.00 | 7.71 | 54.86 / 37.57 | 40.03 | (19.74, 0.76, 5.78) |
| `cand_C` | 0.30 | 2.50 | 0.020 | 85.0 | 65.56 | 2.81 | 0.00 | 7.71 | 44.65 / 53.02 | 41.11 | (9.94, 1.33, 4.71) |
| `cand_D` | 0.20 | 1.80 | 0.012 | 85.0 | 63.68 | 2.81 | 0.00 | 7.71 | 51.53 / 43.26 | 41.28 | (9.65, 0.92, 4.68) |
| `cand_E` | 0.35 | 3.00 | 0.025 | 90.0 | 66.67 | 2.19 | 0.00 | 7.71 | 41.18 / 56.77 | 40.38 | (11.91, 1.92, 5.50) |
| **`cand_F` (LOCKED)** | **0.40** | **4.00** | **0.030** | **95.0** | **68.09** | **0.97** | **0.00** | **7.71** | **36.08 / 62.40** | **39.72** | **(15.94, 2.58, 6.44)** |
| `cand_G` | 0.35 | 4.50 | 0.040 | 95.0 | 63.54 | 0.00 | 0.00 | 7.71 | 45.97 / 51.81 | 35.69 | (18.40, 1.23, 7.24) |
| `cand_H` | 0.50 | 5.00 | 0.050 | 95.0 | 66.39 | 0.00 | 0.00 | 7.71 | 42.01 / 56.04 | 36.74 | (19.36, 1.98, 7.57) |

**Locked controller configuration:** `cand_F` (`kp = 0.40`, `kd = 4.00`, `k_iob = 0.030 min^-1`, `iob_tau_min = 55.0 min`, `hypo_cutoff_mg_dl = 95.0 mg/dL`, `g_target_mg_dl = 110.0 mg/dL`, `u_max_mu_min = 120.0 mU/min`). Without the IOB guard, `naive_bergman_pd` exhibits severe insulin stacking (`TBR<54 = 35.14%`) and underperforms constant `iso_dose` (`d_z = -1.88`). `cand_F` achieves the highest calibrated TIR (`68.09%`) with `TBR<70 = 0.97%` and `TBR<54 = 0.00%`, while `shuffled_glucose` fails the safe-control negative-control criterion (`TIR = 36.08%`, `TBR<70 = 62.40%`).

---

## 5. A-Priori Power Analysis & Chosen Evaluation Cohort (`2001..2040`, `n = 40`)

Computed via `codontrace.claimgate.power` (exact noncentral-`t`, two-sided paired design). Because Family A applies Holm step-down across `m_A = 3` contrasts, step 1 uses conservative threshold `alpha_step1 = 0.05 / 3 = 0.0167`.

| Target Paired `d_z` | Power (`n=30`, `alpha=0.05`) | Power (`n=30`, `alpha=0.05/3`) | MDE (`n=30`, `alpha=0.05/3`) | Power (`n=40`, `alpha=0.05/3`) | MDE (`n=40`, `alpha=0.05/3`) | Min `n` for 80% Power (`alpha=0.05/3`) |
|---:|---:|---:|---:|---:|---:|---:|
| 0.50 | 0.7540 | 0.5828 | 0.622 | 0.7426 | 0.531 | 45 |
| **0.55** | **0.8293** | **0.6804** | **0.622** | **0.8303** | **0.531** | **38** |
| 0.60 | 0.8880 | 0.7668 | 0.622 | 0.8961 | 0.531 | 32 |
| 0.70 | 0.9594 | 0.8939 | 0.622 | 0.9691 | 0.531 | 25 |

**Cohort decision:** Select **`n = 40` paired virtual patients (`2001..2040`)** rather than `n = 30` (`2001..2030`) so that at the conservative benchmark effect `d_z = 0.55`, power remains `>= 0.80` (`0.8303`) even at Holm step 1 (`alpha = 0.05 / 3`). Note that observed calibration `d_z` values on `9001..9010` (`>= 2.58`) substantially exceed `0.55`; this small-sample calibration estimate is never substituted into post-hoc power.

---

## 6. Statistical Families, Exact Inference & ClaimGate v2 Parity

- **Exact inference:** All paired p-values use `sign_flip_permutation_detail(deltas, seed=20261226, method="meet_in_the_middle")` (never MC-censored auto) with 10,000-resample BCa 95% CIs (`seed = 20261226`).
- **Family A (Confirmatory Efficacy, `m_A = 3`, Holm, `claimgate_bundle_v2` via `build_bundle_v2.py`):**
  Metric: true plasma glucose `tir_70_180_pct`. `physics_based = True`.
  1. `closed_loop_pd_iob` vs `fixed_basal` (mechanism ablation)
  2. `closed_loop_pd_iob` vs `shuffled_glucose` (temporal negative control)
  3. `closed_loop_pd_iob` vs `iso_dose` (hardware iso-dose replay control)
  Exact `raw_p_values` stored in bundle must match manuscript tables identically; `comp.p` equals Holm-adjusted `p_holm`.
- **Family B (Safety Fault Contrasts, `m_B = n_scenarios * 3`, Holm):**
  Compares every locked fault scenario against healthy `closed_loop_pd_iob` on `tbr_lt_54_pct`, `tbr_lt_70_pct`, and `tir_70_180_pct`. Reports **BOTH `exact_mitm_p_raw` AND `p_holm` side by side**. Includes explicit interpretation flag when `stuck_high` yields non-significant `TIR` alongside significant hypoglycemia elevation (`TBR<54` / `TBR<70`).
- **Secondary / Sensitivity Tables (within-table Holm):**
  - `bergman_sc` structural model ablation.
  - CGM interstitial lag sensitivity across `(5.0, 10.0, 15.0)` min.

---

## 7. Locked Fault Suite (`src/hil_study/subtle_faults.py`)

Evaluated with step-level and episode-level **Precision, Recall, F1**, **Time-to-Detection (TTD, median/IQR in steps and min)**, **False Alarm Rate (FAR per 24 h and per 1,000 clean steps)**, and **guard skip/coverage rate**:
- Baseline modes: `mode=1` stuck-low (0%), `mode=2` stuck-high (100%), `mode=3` 2 kHz frequency glitch.
- `gradual_drift`: slopes `0.25, 0.50, 1.00, 2.00` pp/step crossing the 5 pp threshold.
- `partial_offset`: actuator duty offsets `-10, -6, -3, +3, +6, +10` pp and CGM bias `-30, -15, +15, +30` mg/dL.
- `intermittent_dropout`: bursty `3-on / 3-off` drop/recovery windows.
- `near_rail_glitch`: structured sweep across `duty_cmd in {1, 2, 3, 4, 1019, 1020, 1021, 1022}` motivated by v6 `seed=1011, k=173`, defended by 17-sample majority voting (`577 us` spacing, coprime to 1 kHz).
- `pisa_compression`: CGM compression low citing Baysal et al. (2014, PMID `25316716`).

---

## 8. Phase 2 Dual-Board Hardware Plan (`src/hil_study/transport_interface.py` & `firmware/esp32s3_hil_v2/`)

No synthetic data is ever substituted for Phase 2 bench runs (`status="NOT_RUN"` fail-closed until boards are attached).
- **`single_board_pwm`:** Legacy bare-wire reference (`GPIO21 -> GPIO1`).
- **`pwm_rc_ads1115`:** Board 1 PWM -> RC low-pass filter -> ADS1115 ADC **plus mandatory parallel digital edge capture on `GPIO1`** so Board 2 stays sensitive to `mode=3` 2 kHz frequency glitches attenuated by the RC filter.
- **`mcp4725_dac_ads1115`:** Board 1 I2C 12-bit MCP4725 DAC -> ADS1115 ADC true-analog path.
- **Hardware `iso_dose` arm (`arm=3`):** Replays recorded per-step dose schedules physically through the actuator path instead of SIL-only replay.
- **Firmware v2 telemetry:** Separate `step_fault_flag` (physical loopback/guard bits only; reset every step) and `session_fault_latched` (persists until `RESET`; now also latches `FAULT_ANALOG_NOT_READY`), `u_drive` and `crc_errors` on every `STEP`, `LoopbackGuard` kept at `850..1150 Hz` (`870.0..1176.5 us` interior period check, accommodating healthy 1 kHz edge-quantization counts `19..22`), `delayMicroseconds(10)` polling (17/17 distinct coprime `577 us` phases mod `1000 us`), 17-sample `cap.level_vote` on both exact rails (zero false alarms on healthy hypo-suspend `0%`) and near-rail bands, separate `ANALOG_SETTLE_US` (default `50 ms` for `pwm_rc_ads1115` = `5 * 10 ms`, `5 ms` for `mcp4725_dac_ads1115`, `0` for `single_board_pwm`; optional 7th `CTRL` arg), `CTRL` persistence across `RESET` plus explicit `CTRL RESET`, restored `SELFTEST`/`WDT_TEST`/full `HELLO` provenance/`InvalidChar` framing error handling, and horizon extended to `step <= 2015` (7 days).
- **Multi-replicate provenance:** Records Board 1 & Board 2 MAC addresses, firmware SHA-256 digests, RC `tau_ms`, ADS1115 calibration slope/intercept, and MCP4725 `Vref`.

---

## 9. Methodological Limitations & Planned Sensitivity Notes

- **Holm power interpretation:** Step-1 powering at `alpha = 0.05 / 3` (`power = 0.8303` at `n = 40, d_z = 0.55`) guarantees marginal/disjunctive step-1 power under Holm (1979); conjunctive power (rejecting all three Family A contrasts simultaneously when all three sit at `d_z = 0.55`) depends on cross-contrast correlation induced by the shared `closed_loop_pd_iob` arm. Noncentral-`t` approximates the exact sign-flip permutation test over 288-bin quantized TIR (`0.347 pp` increments; exact floor `2 / 2^40 ≈ 1.82e-12`).
- **PD derivative noise amplification:** With unfiltered `G_cgm` under AR(1) noise (`phi = 0.7`, `sigma = 6.0 mg/dL`) and `cand_F` `kd = 4.00`, `SD(kd * dg/dt) = 3.72 mU/min` (`1.55x` the proportional term `2.40 mU/min`), and dropout recovery produces a single-step `(g_k - g_held) / 5 min` spike. Derivative filtering is deferred to future controller revisions so locked `cand_F` gains remain unchanged.
- **Calibration selection note:** `cand_F` was selected empirically on `9001..9010` before evaluating `2001..2040` with unannounced meals (`150–220 g/day`, zero meal boluses); no separate formal multi-objective weight formula was preregistered prior to the calibration table, and `24-h` traces are shorter than the 14-day clinical CGM consensus window.
- **Population distribution sensitivity:** Virtual patients in `hovorka.py` use independent uniform spreads around Hovorka (2004) population means (no diurnal insulin-sensitivity variation or counter-regulation). Future sensitivity cohorts may adopt log-normal/correlated parameter distributions per Wilinska et al. (2010, *J. Diabetes Sci. Technol.* 4(1):132-144, PMID `20167177`, DOI `10.1177/193229681000400117`).
- **Subtle-fault boundary behavior:** `gradual_drift_0.25pp` reaches `6.0 pp` at step 24 of `[144, 168)`, crossing the `5.0 pp` detection threshold at elapsed step `20` (ceiling step-recall `4/24 = 16.7%`, positive drift slopes only). `intermittent_dropout_bursts` (`3-on / 3-off`) is scored per contiguous dropout burst (4 episodes per scenario window) rather than as one merged scenario episode.
