# Prospective Pre-Hardware-Execution Addendum to Study Plan v2 (`STUDY_PLAN_v2_addendum.md`)

**Addendum ID:** `claimgate-esp32-s3-hil-v2-addendum-01`  
**Date Locked:** `2026-12-27`  
**Status:** **Prospectively locked before any physical `single_board_pwm` v2 or `dual_board` hardware run (`NOT_RUN` for both rigs).**  
**Purpose:** Lock the **Verification of Fault-Free Claims** framework — unifying zero-numerator rate bounds, equivalence bounds, detectability curves, physical metrology floors, and independent dual-MCU checking — **before** attaching physical ESP32-S3 hardware or inspecting any bench outcome.

**Primary Question:** *When a verifier reports zero faults, how small a fault could have slipped past it, and what is the rigorous upper bound on undetected fault rate?*

| Verification Pillar | Core Question Answered | Method / Metric | Placement |
|---|---|---|---|
| **1. Zero-Numerator Rate Bound (`0/N`)** | How high could the true undetected fault rate still be after `0` misses? | Exact one-sided Clopper-Pearson (`-expm1(log(α)/N)`, Clopper & Pearson, 1934) with `Rule of Three` caveat (`Hanley & Lippman-Hand, 1983`), anytime-valid Beta-binomial mixture martingale (Howard et al., 2021), Wilks (`1941`) tolerance content, `N_eff` heuristic (`Bayley & Hammersley, 1946`; Kish `DEFF`), and Marriott-Pope (`1954`) `ρ_1` bias check | Summary in **Main Text**; full `N_eff`, sequential, & cluster tables in **Supplement** |
| **2. Equivalence (`TOST`)** | Are nominal clean residuals practically equivalent within pre-locked margins? | Two One-Sided Tests (`TOST`) locked in parent `STUDY_PLAN_v2.md` (unchanged Family A/B endpoints) | Parent protocol (**Main Text** summary) |
| **3. Detectability Frontier (`MDF` / `POD(δ)`)** | How small a fault magnitude `δ` slips past the verifier? | Directional signal-response `POD(δ)` curve with optional `[0, 100]` actuator clamping, plug-in `MDF_90` (`a_90` point estimate, NOT confidence-bounded `a_90/95`; engineering inspiration from `MIL-HDBK-1823A`, 2009; Berens, 1989), and asymmetric steady-state blind bands | Summary in **Main Text**; full `POD(δ)` sweep in **Supplement** |
| **4. Physical Noise & Bias Floor (`U_GUM`)** | What measurement uncertainty & systematic rail mismatch mask small faults? | GUM budget (`JCGM 100:2008`, `k = 2.0`) + non-ratiometric `ADS1115` `V_3V3_B1` / `vref_mv` mismatch & clamping model | Summary (`u_c`, `U`, `Vref` rule) in **Main Text**; full table in **Supplement** |
| **5. Dual-MCU Guardian, `McNemar` & `CUSUM`** | Does independent dual-channel sensing catch RC-masked and drifting faults? | Physically split `Board 2` Guardian, exact two-sided `McNemar` (`1947`, `α = 0.05`), and two-sided tabular `CUSUM` (`Page, 1954`) with AR(1) `ARL_0` check (`Johnson & Bagshaw, 1974`) | `McNemar` summary & provenance in **Main Text**; `CUSUM`, `Passing-Bablok/Deming`, & `STPA` in **Supplement** |

> **Scope & Safety Disclaimer:** Engineering inspiration only — this addendum and its companion bench studies are **not** clinical validation, medical device certification, SaMD/SiMD/IVD evaluation, FDA clearance, CE mark, IEC 62304 / IEC 60601-1-10 compliance, or ASME V&V 40 certification.

---

## 1. Immutable Parent Locks & Zero-Dilution Principle

All parent protocols, firmware commits, archived baselines, and engine versions listed below remain **strictly unmodified**:

| Artifact / Repository | Locked Reference | LF SHA-256 / Commit | Status |
|---|---|---|---|
| `STUDY_PLAN_v2.md` | `claimgate-esp32-s3-hil/STUDY_PLAN_v2.md` (`15,206` LF bytes) | `541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3` | Untouched (verified directly) |
| Single-board / combined firmware v2 | `firmware/esp32s3_hil_v2/esp32s3_hil_v2.ino` | Commit `bf1cdf4` | Untouched (`NOT_RUN` on bench) |
| Split dual-board firmware pair | `firmware/esp32s3_hil_v2_dual_board1/esp32s3_hil_v2_dual_board1.ino` (`33fb660`, untouched) + `firmware/esp32s3_hil_v2_dual_board2/esp32s3_hil_v2_dual_board2.ino` (updated post-`33fb660` w/ exact `1e6/1150, 1e6/850` period bounds & rising-to-rising cycle span `observe_capture_window`) | `board1` @ `33fb660`; `board2` hardened head | Ready to flash (`NOT_RUN` on bench) |
| Archived `v6` baseline | `STUDY_PLAN.md` (`firmware/esp32s3_hil/` `854e464d`), Zenodo `10.5281/zenodo.25585554` | `STUDY_PLAN.md` LF SHA-256 `66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a` | Strictly immutable |
| ClaimGate auditing engine | `codontrace-genesis` | Commit `110def23` (locked parent reference) | Strictly immutable |

**Zero-dilution rule:** None of the analyses locked in this addendum alters, replaces, or re-weights the primary **Family A** (confirmatory efficacy, `m_A = 3`, Holm) or **Family B** (safety fault contrasts, `m_B = n_scenarios * 3`, Holm) endpoints in `STUDY_PLAN_v2.md`. Placement across the main manuscript and supplement strictly protects the core *ClaimGate* auditability thesis:

| Analysis / Protocol Item | Role | Placement | Alters Primary Family A/B? |
|---|---|---|---|
| GUM measurement uncertainty budget (JCGM 100:2008) | Metrology characterization | Summary (`u_c`, `U`, dominant terms) in **Main Text**; full budget table in **Supplement** | No |
| Passing-Bablok (1983) & Deming regression | Method-agreement extension | **Supplement** | No |
| Exact two-sided McNemar test (1947) | Paired channel detection test (`mode=3`) | Summary (`p`, `b, c`, OR) in **Main Text**; full per-session `2×2` tables in **Supplement** | No |
| STPA hazard-to-test traceability (Leveson, 2011) | Systems-safety traceability | **Supplement** | No |
| Two-sided tabular CUSUM (Page, 1954) | Secondary drift comparator | **Supplement** | No |
| Multi-replicate & component-swap protocol (`R = 3`) | Hardware reproducibility | Summary & provenance table in **Main Text**; per-session JSONL summaries in **Supplement** | No |
| Zero-numerator bounds (`0/N`, `N_eff`, cluster Clopper-Pearson) & `MDF`/`POD(δ)` | Fault-free claim verification | Summary (`0/3 ≤ 63.2%`, `MDF_90`, blind bands) in **Main Text**; full tables in **Supplement** | No |

---

## 2. Prospectively Specified Secondary, Metrology & Safety Analyses

### 2.1 GUM Measurement Uncertainty Budget (JCGM 100:2008)

Uncertainty in reconstructed actuator duty cycle (`duty_measured_pct`, `%` / percentage points `pp`) from the `pwm_rc_ads1115` measurement chain follows the GUM law of propagation of uncertainty (JCGM 100:2008):

- **Measurement model:** `Y = f(X_1, ..., X_n)` relating measured ADS1115 voltage, reference rail `Vref`, RC filter network (`R1`, `C1`, `R_prot`), ADS1115 common-mode input impedance (`Z_CM`), gain/offset calibration residuals, and step repeatability to `duty_measured_pct`.
- **Combined standard uncertainty:** `u_c = sqrt(u_A^2 + sum_i(u_{B,i}^2))`, where each `u_{B,i} = |c_i| * u(X_i)` is the sensitivity-propagated standard uncertainty (in `pp` units) and sensitivity coefficients `c_i = dY/dX_i` are evaluated analytically or via central finite difference at the nominal operating point (`50%` duty and rail extremes).
- **Coverage factor:** Expanded uncertainty **`U = k * u_c`** with **`k = 2.0`** (approximate `95%` coverage interval).
- **Type A evaluation:** Repeatability standard deviation `s_A` across clean steady steps within each replicate session (report both single-step repeatability `s_A` for step-level uncertainty and `s_A / sqrt(n)` when stating uncertainty of a session mean).
- **Type B evaluations (locked distribution assumptions — rectangular half-width `a / sqrt(3)` unless noted):**

| Input Quantity | Nominal Value / Spec | Assumed Bounds (`±a`) | Distribution / Divisor | Standard Uncertainty Formula | Notes |
|---|---|---|---|---|---|
| `R1` (RC series resistor) | `10 kΩ` metal film | `±1%` (or multimeter accuracy if measured) | Rectangular (`sqrt(3)`) | `a / sqrt(3)` | Actual value recorded pre-session |
| `C1` (RC shunt capacitor) | `1 µF` | `±10%` ceramic / `±5%` film (or LCR accuracy if measured) | Rectangular (`sqrt(3)`) | `a / sqrt(3)` | Record dielectric type honestly |
| `R_prot` (GPIO1 protection resistor) | `1 kΩ` | `±5%` (or multimeter accuracy if measured) | Rectangular (`sqrt(3)`) | `a / sqrt(3)` | Affects digital loading/edge margin |
| `ADS1115` LSB quantization | `0.125 mV/LSB` (`±4.096 V` PGA) | `±0.5 LSB` (`±0.0625 mV`) | Rectangular (`sqrt(3)`) | `0.125 mV / sqrt(12)` | Equivalent to `0.0625 mV / sqrt(3)` |
| `Vref` (`V_3V3_B1` drives `V_filt`; `V_3V3_B2` powers `ADS1115 VDD`) | `3.3 V` ESP32-S3 LDO rail | `±1.5%` LDO spec (or meter accuracy if measured) | Rectangular (`sqrt(3)`) | `a / sqrt(3)` | Measure both rails per session; pass **`V_3V3_B1`** (NEVER `V_3V3_B2`) to `--vref-mv` |
| `Z_CM` (ADS1115 input impedance) | `6 MΩ` typ. | `±20%` typ. | Rectangular (`sqrt(3)`) | `a / sqrt(3)` | Drives divider loading error |
| Gain / offset error | `ADS1115` internal ref bundled into gain error (`±0.01%` typ, `±0.15%` max @ `25 °C`, `SBAS444`) | Manufacturer spec / 2-point bench fit | Rectangular (`sqrt(3)`) or Type A fit SE | Explicitly tabulated | **Not** ratiometric to `VDD`; over-temperature drift can exceed `25 °C` max |

> **Non-Ratiometric `ADS1115` `Vref` Rule (TI `SBAS444`):** The `ADS1115` uses an **internal voltage reference** bundled into its gain error (`±0.01%` typ, `±0.15%` max at `25 °C`; `125 µV/LSB` on `±4.096 V` FSR) and is **NOT ratiometric to `VDD`**. Board 2's `V_3V3_B2` does **not** scale `ADS1115` codes and does **not** cancel Board 1's `V_3V3_B1`. Only `V_3V3_B1` shifts `V_filt`; therefore `--vref-mv` **must** be supplied with the multimeter-measured **`V_3V3_B1`** (NEVER `V_3V3_B2`).

**Physics Mismatch & Clamping Budget (`SIM_PHYSICS_MODEL_NOT_BENCH`, `R1 = 10 kΩ ±1%`, `C1 = 1 µF ±10%`, `Z_CM = 6 MΩ ±20%`, `tol = 5.0 pp`; exact square-wave PWM ripple = `0.00 pp` at `D = 0%` or `100%`):**

| Scenario | Settling / Filter Corner | Exact Duty / Bias (no gain) | Linearized Conservative Bound (`g = 0.15%`, `0.5 LSB`) | Operational Impact |
|---|---|---|---|---|
| `V_B1 = 3.23 V`, `vref = 3300 mV`, `D = 100%` | `50 ms` (`τ_nom = 10.00 ms` / `τ_max = 11.11 ms` `R1·C1`, exact Thevenin `11.087 ms` @ `Z_CM = 4.8 MΩ`) | `2.94 pp` / **`3.41 pp`** (wc `R1/Z_CM`) | **`3.10 pp`** nom / **`3.57 pp`** `τ_max` (coarser `duty_frac`: `3.11 / 3.59 pp`) | Clears `5.0 pp` band (`0.00 pp` ripple) |
| `V_B1 = 3.23 V`, `vref = 3300 mV`, `D = 100%` | `60 ms` effective settle (`τ_nom` / `τ_max`) | `2.53 pp` / `2.77 pp` (wc `R1/Z_CM`) | **`2.68–2.92 pp`** (coarser `duty_frac`: `2.69–2.93 pp`) | Extra `10 ms` margin reduces transient residual |
| Opposite-rail trap: `V_B1 = 3.23 V`, `vref = 3370 mV`, `D = 100%` | Steady state (`t → ∞`) / `50 ms`, `τ_max = 11.11 ms` | **`4.31 pp`** SS / **`5.42 pp`** `50 ms τ_max` | **`5.57 pp`** envelope (`5.63 pp` coarser `duty_frac`; `5.56 pp` exact mult. w/ `-0.15%`, `-0.5 LSB`) | **Exceeds `5.0 pp` band → false alarm** if `V_3V3_B2` is mis-supplied |
| `V_B1 = 3.37 V`, `vref = 3300 mV`, `D = 100%` | Steady state (`t → ∞`) | Raw `101.95%` → clamped **`100.00%`** (`0.00 pp`) | Clamped at rail | Hidden `+1.95 pp` headroom masked by `[0, 100]` clamp |
| `V_B1 = 3.37 V`, `vref = 3300 mV`, `D = 95%` | Steady state (`t → ∞`) | `96.85%` (`+1.85 pp` bias; `cmd - meas = -1.85 pp`) | Interior ripple `15.98 mVpp` | Shifts fault margin asymmetrically |

**Asymmetric Steady-State `MDF` Blind Zones (`tol = 5.0 pp`, unclamped linear band `[-5 - bias_ss, +5 - bias_ss]`):** `V_B1 = 3.23 V, vref = 3300, D = 100%` → **`[-2.72, +7.28] pp`** (note positive excursions above `100%` are physically clamped by the actuator rail); `V_B1 = 3.23 V, vref = 3300, D = 50%` → **`[-3.86, +6.14] pp`**; `V_B1 = 3.37 V, vref = 3300, D = 95%` → **`[-6.85, +3.15] pp`**. Note `bias_ss_pp = ((v_ss / vref_cfg_v) - duty_frac) * 100` intentionally excludes `gain_err_frac` and `offset_err_v`.

**Digital Pulse-Window Period Metrology Note (`board2`):** `PERIOD_MIN_US = 1000000.0 / 1150.0` (`869.565 µs`) and `PERIOD_MAX_US = 1000000.0 / 850.0` (`1176.471 µs`) enforce the exact reciprocals of `[850, 1150] Hz`. To eliminate fixed-gate `window_us` overshoot and phase-truncation bias (as well as asymmetric PWM duty bias from all-edge spans), `observe_capture_window()` passes complete rising-to-rising cycle counts and accumulated timestamps `(2 * cap.periods, cap.period_sum_us, cap.end_us)` into `cts::LoopbackGuard::observePulseWindow`, falling back to `(cap.edges, cap.window_us, cap.end_us)` only when `cap.periods == 0 || cap.period_sum_us == 0`. Hardened `board2` tracks per-cycle `period_min_us` and `period_max_us` bounds across each capture window and emits both fields in JSON telemetry to catch partial-window `mode=3` excursions and EMI contact bounce that a window average alone can mask. Inside the `10,000 µs` capture window, integer-microsecond `esp_timer_get_time()` timestamps average across `cap.periods` complete cycles (`~9` full periods at `1 kHz`); only the irreducible `±1 µs` boundary tick quantization remains (note: the frozen `bf1cdf4` combined/single-board firmware retains the earlier `870.0 / 1176.5 µs` rounding and `(cap.edges, cap.window_us, cap.end_us)` call).

### 2.2 Method Agreement Extensions (Passing-Bablok & Deming)

Complementing Bland-Altman limits of agreement (Bland & Altman, 1986) and Lin's Concordance Correlation Coefficient (Lin, 1989) across `0..100%` commanded duty:

1. **Passing-Bablok regression (Passing & Bablok, 1983):**
   - Non-parametric, outlier-robust median pairwise slope estimator with `95%` confidence intervals for both slope (`beta_1`) and intercept (`beta_0`).
   - Agreement checks: verify whether `1.0` falls within the slope `95%` CI (absence of proportional bias) and `0.0` falls within the intercept `95%` CI (absence of constant bias).
   - Explicitly report linearity/CUSUM-of-residuals check and discrete-duty tie handling because PWM duty steps can create tied X-values.
2. **Deming regression (errors-in-variables):**
   - Variance ratio **`lambda = var(eps_digital) / var(eps_analog)`**, estimated strictly from Type A repeatability variances on clean steady steps.
   - **Explicit zero-variance fallback:** If `var(eps_digital) == 0` (quantized noise-free digital reference), report orthogonal regression (`lambda = 1.0`) and flag the fallback explicitly rather than dividing by zero or forcing `lambda = 0` without label.

*Placement:* **Supplement.**

### 2.3 Exact Paired Channel Comparison (Exact McNemar Test, 1947)

To test whether parallel digital edge capture (`GPIO1`) plus analog voltage (`ADS1115`) significantly improves fault detection relative to single-channel sensing (`ADS1115`-only, and analogously compared to `single_board_pwm` where paired steps exist), specifically powering the **`mode=3` (`2 kHz`) RC-attenuation test**:

- **Test:** Two-sided exact binomial McNemar test (McNemar, 1947) at **`alpha = 0.05`** on the discordant counts `(b, c)` of the paired `2×2` detection contingency table (`a`: both detect, `b`: dual-channel only detects, `c`: single-channel only detects, `d`: neither detects).
- **Reported outputs:** Exact two-sided `p`, full `(a, b, c, d)` and discordant `(b, c)` counts, and paired odds ratio `OR = b / c`.
- **Zero-cell handling:** Apply the **Haldane-Anscombe `+0.5` continuity correction** (Haldane, 1956; Anscombe, 1956) **only** when `b == 0` or `c == 0`, reporting the corrected OR as explicitly labeled while keeping the exact binomial `p` uncorrected.
- **Clustering transparency:** Because sequential steps within one bench session may be serially correlated, report per-session step-level exact McNemar results **and** a replicate-level consistency summary across `R_dual = 3` sessions.

*Placement:* Summary in **Main Text**; full `2×2` per-session tables in **Supplement**.

### 2.4 STPA Hazard-to-Test Traceability (Leveson, 2011)

Applying Systems-Theoretic Process Analysis (STPA; Leveson, 2011) as an engineering traceability framework (**not** regulatory compliance), the table below links unsafe control actions / hardware failure modes to physical detection channels, guard bits, fail-closed actions, and live test protocols:

| ID | Unsafe Control Action / Failure Mode | Hazardous Consequence (Engineering Analog) | Detecting Physical Channel / Guard | Fail-Closed Action | Live Test Command / Mode |
|---|---|---|---|---|---|
| `UCA-1` | Over-delivery / `stuck_high` (`100%` duty) | Sustained excess actuator output (hypoglycemia analog) | `GPIO1` rail majority vote + `ADS1115` voltage vs expected band | Assert `step_fault_flag` & latch `session_fault_latched`; safe `OFF` | `mode=2` with **`--non-blind`** and **interior `duty_cmd` (`5..1018`)** (blind mode `blind=-1` cannot detect clean `100%` stuck rails; `--non-blind` misses `duty_cmd` in `1019..1022` due to `rail_majority`) |
| `UCA-2` | Under-delivery / `stuck_low` (`0%` duty) | Loss of actuator delivery (hyperglycemia analog) | `GPIO1` rail majority vote + `ADS1115` near-`0 V` reading | Assert `step_fault_flag` & latch `session_fault_latched`; alert host | `mode=1` with **`--non-blind`** and **interior `duty_cmd` (`5..1018`)** (blind mode `blind=-1` cannot detect clean `0%` stuck rails; `--non-blind` misses `duty_cmd` in `1..4` due to `rail_majority`) |
| `UCA-3` | RC-masked `2 kHz` frequency glitch | Out-of-spec carrier masked by RC low-pass filter (`-41.98 dB` @ `2 kHz` in `RC` model) | Parallel `GPIO1` edge/period capture (`[1e6/1150, 1e6/850] us` exact reciprocal check + rising-to-rising `observe_capture_window`; `1..5` edge blind guard) | Flag digital mismatch despite nominal `ADS1115` average; latch fault | `mode=3` (blind & non-blind sweeps) |
| `UCA-4` | `I2C` loss / sensor freeze (`ADS1115` disconnect or NACK) | Stale or missing analog feedback silently reused | `Wire`/ADS1115 read status (`analog_status != "ok"`) + `FAULT_ANALOG_NOT_READY` latch | Host fails closed unless `allow_digital_fallback=True`; logs `feedback_degraded` | Physical `SDA`/`SCL` pull-test or `SELFTEST` gate (no silent pass) |
| `UCA-5` | Analog overrange (`> 3.60 V`) | Out-of-range voltage risking `ESP32-S3` / `ADS1115` damage | Pre-power multimeter check + `ADS1115` voltage upper-bound check | Abort / refuse energization pre-run; latch analog fault if observed live | Pre-session DMM check (`V_3V3_B1`, `V_3V3_B2`, `R1`, `R_prot`) + bound check |
| `UCA-6` | Single-MCU common-mode failure | Shared clock, brownout, firmware bug, or hang masks fault | Physically separate `Board 1` (DUT) and `Board 2` (Guardian) on independent USB rails (common `GND` only) + WDT | Independent Guardian verification + `WDT_TEST` reboot recovery | Dual-board split rig (`board1 @ 33fb660 + hardened board2`) + `WDT_TEST` & `SELFTEST` |

*Placement:* **Supplement.**

### 2.5 Prospective Secondary Drift Comparator (Two-Sided Tabular CUSUM, Page 1954)

To benchmark cumulative drift sensitivity against the locked `5 pp` instantaneous threshold **without altering any primary endpoint or ClaimGate bundle**, a two-sided tabular CUSUM (Page, 1954; Montgomery, 2019/2020) is prospectively locked as a **secondary comparator**, targeting `gradual_drift_0.25pp` (and reported across all locked drift slopes `0.25, 0.50, 1.00, 2.00 pp/step`):

- **Tracked residual:** `r_t = duty_measured_pct - duty_cmd_pct`.
- **Standardization:** `z_t = r_t / sigma_0`, where `sigma_0` is estimated **strictly from an independent clean `mode=0` baseline run** (never from fault windows — zero outcome peeking), clamped below by a documented floor **`sigma_0_floor = 0.25 pp`** to avoid divide-by-zero on quantized zero-noise PWM.
- **Two-sided recursion (initialized `S_0^+ = S_0^- = 0`):**
  - `S_t^+ = max(0, S_{t-1}^+ + z_t - k)`
  - `S_t^- = max(0, S_{t-1}^- - z_t - k)`
  - Alarm triggered when `max(S_t^+, S_t^-) > h`.
- **Locked primary parameter pair:** **`k = 0.5`** (optimal shift detection for `delta = 1.0 * sigma_0`) and **`h = 5.0`** (standard in-control `ARL_0 ≈ 465–500` steps under i.i.d. `N(0, 1)`).
- **Mandatory Statistical Validity Safeguard 1 — Serial Correlation & `CUSUM` `ARL_0` (Johnson & Bagshaw, 1974):** Even modest positive autocorrelation materially alters in-control `ARL_0` relative to the i.i.d. `N(0, 1)` benchmark (`Johnson & Bagshaw, 1974`, *Technometrics* 16(1):103–112, DOI `10.1080/00401706.1974.10489155`). Because CGM `AR(1)` noise, `IOB` dynamics, and RC settling residuals may be serially correlated, every report **must** pair nominal i.i.d. `ARL_0` (`465–500` for `k=0.5, h=5.0`; `168` for `k=0.5, h=4.0`) with empirical lag-1 autocorrelation **`rho_1`** (computed on the clean series, plus OLS-detrended **`rho_1_detrended`** to separate deterministic linear drift from genuine `AR(1)` correlation) and observed clean-step **`FAR`**. Whenever **`|rho_1_detrended| >= 0.10`**, run a pre-whitened residual sensitivity check and label raw vs pre-whitened `FAR` transparently; when a clean slice exhibits strong linear drift (`R^2 >= 0.5` with span `>= 0.5 * sigma_0_effective`), flag `linear_trend_warning` rather than attributing the drift to `AR(1)` noise.
- **Single pre-specified sensitivity grid point:** **`(k = 0.5, h = 4.0)`** (i.i.d. `N(0, 1)` reference `ARL_0 ≈ 168` steps) in the **Supplement**. **No post-hoc parameter sweeps are permitted.**
- **Reset and episode rule:** Aligned directly with `cusum_two_sided(..., reset_on_alarm=True, clean_mask=...)`, `S_t^+` and `S_t^-` are logged prior to reset and zeroed immediately after each threshold crossing so in-control `FAR` matches the theoretical `ARL_0` renewal process (`episode_far_per_1000` and `episode_far_per_24h`, with `288` 5-min steps per `24 h`). When evaluating continuous unreset alarm trajectories (`reset_on_alarm=False`), report both `episode_far_per_1000` (distinct alarm-episode onsets) and `step_exceedance_per_1000` (total steps exceeding `h`), restricting both denominators strictly to clean steps when `clean_mask` is supplied.

*Placement:* **Supplement.**

### 2.6 Zero-Numerator Upper Bounds (`0/N`), `N_eff`, & Detectability Frontier (`MDF`/`POD`)

**Mandatory Statistical Validity Safeguard 2 — Autocorrelated `0/N` / Clopper-Pearson / Rule of Three:** Applying exact Clopper-Pearson (`-expm1(log(alpha)/N)`; Clopper & Pearson, 1934) or the `Rule of Three` (`3/N`; Hanley & Lippman-Hand, 1983) to naive sequential step counts `N` violates i.i.d. Bernoulli independence because of RC settling carry-over, `IOB` state recursion, and `AR(1)` CGM noise. Every zero-fault report **must** disclose:

1. **Both** effective sample size heuristics — stationary `AR(1)` Bayley-Hammersley mean-variance heuristic **`N_eff = N * (1 - rho_1) / (1 + rho_1)`** (clamped to `[1, N]`, rejecting `|rho_1| >= 1`; Bayley & Hammersley, 1946; NOT an exact binary `0/N` tail bound, and paired with **Marriott-Pope / Kendall short-series bias-corrected `r1_mp = (n * r_1 + 1) / (n - 3)`** for small `n` because sample `r_1` is biased downward) and **Kish exchangeable-cluster adjustment** **`N_eff = (K * m) / (1 + (m - 1) * ICC)`** where clustered steps share session-level correlation (`DEFF = 1 + (m - 1) * ICC`; Kish, 1965).
2. **Cluster-level exact Clopper-Pearson bounds** across independent power-cycled sessions (`R_single = 3`, `R_dual = 3`), never substituting pooled step counts as independent trials.

| Observed Misses / Independent Trials (`0/N`) | Exact One-Sided `95%` Clopper-Pearson Upper Bound (`-expm1(log(0.05)/N)`) | `Rule of Three` (`3/N`, i.i.d. large-`N` approx.) | Interpretation Note |
|---|---|---|---|
| **`0 / 3`** | **`63.16%`** (`0.63160`) | `100.0%` (saturates/breaks down) | Current `R_single = 3` / `R_dual = 3` session count — **only** bounds session-level failure rate at `≤ 63.2%`, motivating larger prospective session counts for deployment claims |
| `0 / 10` | `25.89%` (`0.25887`) | `30.00%` | Single-mode step count within one session (still correlated!) |
| `0 / 30` | `9.50%` (`0.09503`) | `10.00%` | Common `30`-seed simulation cohort |
| `0 / 40` | `7.22%` (`0.07216`) | `7.50%` | Pooled `4`-mode sweep if i.i.d. (upper bound optimistic if correlated) |
| `0 / 59` | `4.95%` (`0.04951`) | `5.08%` | Minimum i.i.d. `N` for `< 5%` one-sided `95%` upper bound |
| `0 / 60` | `4.87%` (`0.04870`) | `5.00%` | `Rule of Three` hits `5.0%` |
| `0 / 100` | `2.95%` (`0.02951`) | `3.00%` | Minimum-order target for `≤ 3%` independent fault-escape rate |

**Anytime-Valid & Distribution-Free Companion Diagnostics (`SIM_PHYSICS_MODEL_NOT_BENCH`):**
- **Anytime-valid Beta-binomial mixture martingale (`anytime_valid_zero_failure_upper`):** Under `X_1, ..., X_n ~ i.i.d. Bernoulli(p)` with `Beta(a, b)` mixing prior, Ville's maximal inequality (Howard, Ramdas, McAuliffe, & Sekhon, 2021) gives the exact closed-form confidence sequence upper bound under `X = 0`: `u_n = -expm1((log(alpha) + log(B(a, n + b) / B(a, b))) / n)`, reducing to `1 - (alpha / (n + 1))^(1 / n)` for `Beta(1, 1)`. Valid uniformly across optional stopping times (strictly wider than fixed-`N` Clopper-Pearson; e.g., `0.76792` at `n = 3`, `0.11323` at `n = 59`, `0.07328` at `n = 100` for `alpha = 0.05`).
- **Wilks distribution-free tolerance content (`wilks_zero_violation_content`):** For `n` i.i.d. continuous residuals with zero violations above the sample maximum, `p = (1 - confidence)^(1 / n)` (Wilks, 1941; e.g., `0.95049` content at `n = 59`, `95%` confidence), identically matching `1 - exact_zero_numerator_upper(n, alpha = 1 - confidence)`.

**Detectability Frontier (`MDF` / `POD(δ)`):** Complementing `0/N` rate bounds, analytical and simulation sweeps compute directional `POD(δ)`, `far_at_zero = POD(0.0)` (suppressing MDF reporting with `high_far_warning` whenever `far_at_zero >= target_pod`), `mdf_90_pos_pp` / `mdf_90_neg_pp` (smallest positive and largest negative evaluated `δ` reaching `POD(δ) >= 0.90`, with optional `[0, 100]` actuator clamping via `duty_cmd_pct` and `clamp_duty_bounds`) via `src/hil_study/fault_free_frontier.py`, strictly tagged **`SIM_PHYSICS_MODEL_NOT_BENCH`**. **Important:** `MDF_90` is the **plug-in `a_90`** point estimate from the modeled `POD(δ)` curve, **NOT** the lower/upper confidence-bounded `a_90/95` limit from `MIL-HDBK-1823A` (2009) and Berens (1989).

*Placement:* Summary (`0/3 ≤ 63.2%`, `MDF_90`, blind bands) in **Main Text**; full `N_eff`, sequential martingale, Wilks, cluster, and `POD(δ)` tables in **Supplement**.

### 2.7 Concise Prior-Art Positioning (Engineering Inspiration Only)

The fault-free verification framing draws engineering inspiration from three prior streams — **none** constitutes clinical validation or regulatory certification:

- **Zhou, Kouzel, Ren, & Alemzadeh (2022)** (*IEEE/ACM CHASE 2022*, `arXiv:2208.06479`, DOI `10.1145/3551455.3559151`): open-source closed-loop artificial pancreas testbed with adverse-event fault injection (motivates structured fault-mode sweeps and explicit observability accounting).
- **Zuliani, Platzer, & Clarke (2013)** (*Formal Methods in System Design*, 43(2):338–367, DOI `10.1007/s10703-013-0195-3`): statistical model checking framing (motivates formal error bounds alongside finite empirical sampling).
- **Parvinian et al. (2019)** (*Frontiers in Physiology*, DOI `10.3389/fphys.2019.00220`): physiological closed-loop modeling and verification context (engineering inspiration only; not regulatory clearance).

---

## 3. Physical Replicate & Component-Swap Protocol (Mitigating `n = 1` Hardware Risk)

All physical bench runs remain **`NOT_RUN`** until executed on attached hardware. Every session record must be written as real JSONL containing distinct board MAC addresses and `bench_executed = true`, and **never** mixed with `SIM_PHYSICS_MODEL_NOT_BENCH` outputs.

### Step 1 — Single-Board v2 Baseline (`single_board_pwm`, commit `bf1cdf4`, `COM14`)
- **Replicates:** **`R_single = 3`** independent power-cycled sessions (`s1_rep01`, `s1_rep02`, `s1_rep03`), separated by physical USB disconnect/reconnect and distinct timestamps.
- **Per-session runs:**
  - `N_steps = 40` cycling `mode = 0, 1, 2, 3` (`10` steps per mode) with `--reset-between-modes` for clean per-mode latching verification.
  - `1` dedicated non-reset latch-persistence check: `mode=2 -> mode=0` (`4` steps without intermediate `RESET`), verifying `step_fault_flag` clears on healthy steps while `session_fault_latched` persists until `RESET`.

### Step 2 — Dual-Board Baseline (`dual_board1` @ `33fb660` + hardened `dual_board2`)
- **Electrical isolation & supply rule:** Separate USB power rails for Board 1 and Board 2, **common `GND` only**, and **`ADS1115 VDD` powered from Board 2 `3.3 V`** (no `3.3 V`-to-`3.3 V` rail tie between boards). Because `ADS1115` is **not** ratiometric to `VDD` (internal reference, `SBAS444`), always pass measured **`V_3V3_B1`** (NEVER `V_3V3_B2`) to **`--vref-mv`**.
- **Replicates:** **`R_dual = 3`** independent power-cycled sessions (`d2_rep01`, `d2_rep02`, `d2_rep03`) recording distinct hardware MACs for both boards.
- **Per-session runs:**
  1. **Blind smoke sweep:** `N = 40` steps, `mode = 0, 1, 2, 3` (`10` steps/mode), `--cfg-settle-us 50000`, `--vref-mv <measured V_3V3_B1>`, `blind_guardian = True`. (Note: blind mode cannot detect clean `0%`/`100%` stuck rails; evaluates `mode=3` / mid-scale anomalies without oracle leakage.)
  2. **Non-blind closed-loop sweep:** `N = 40` steps, `mode = 0, 1, 2, 3` (`10` steps/mode), `--non-blind`, `--cfg-settle-us 50000`, `--vref-mv <measured V_3V3_B1>`. For **`UCA-1`/`UCA-2`** verification (`mode=1/2`), require **interior `duty_cmd` (`5..1018`)** to avoid `rail_majority` masking (`1..4` and `1019..1022`).
  3. **Under-settled sensitivity check:** `N = 16` alternating steps, `mode = 0`, comparing `--cfg-settle-us 5000` vs `50000`.

### Step 3 — Component-Swap Replicate & Integrity Checks
- **Optional component-swap replicate (`d2_swap01`):** Swap in a spare `R1` / `C1` component pair if available; if only one component set is on hand, explicitly record `d2_swap01` as **`NOT_RUN`** (do not fabricate or omit).
- **Integrity & recovery records:** Capture at least one CRC-16 frame corruption / rejection test and clean idle recovery (`OFF` and `RESET` sequence) per rig.
- **Pre-session physical metrology log (required before each session):** Multimeter-measured actual **`R1`**, **`R_prot`**, **`C1`** (LCR meter if available; otherwise nominal datasheet tolerance flagged explicitly), **`V_3V3_B1`**, and **`V_3V3_B2`** as Type B inputs to Section 2.1.

> **Host CLI Alignment Note:** `--reset-between-modes` and `--timeout-s` (both runners; `dual_board_v2.py` validates finite `timeout_s > 0.0` and guards finite `--rc-tau-ms > 0.0`), `--cfg-settle-us`, `--non-blind`, `--vref-mv`, `--rc-tau-ms`, `period_min_us`/`period_max_us` cross-multiply validation (`dual_board_v2.py`), echoed-ID validation, `write_timeout`, per-step `flush()`, `record_type: "summary"` completion trailer, and `provenance.calibration.vref_v` alignment are implemented on `feat/hil-v2-protocol-prep`. Confirm live `--help` output before executing Step 1 / Step 2 on hardware.

---

## 4. Publication Consolidation & Anti-Salami Rule (`CMPB-D-26-11420`)

1. **Single flagship manuscript (Paper 1):** Combine the `single_board_pwm` v2 baseline, the split `dual_board` hardware rig, and the Tier 1 analyses prospectively locked in `STUDY_PLAN_v2.md` and this addendum into **one consolidated paper** — transparently replacing the incomplete `v6` draft (`CMPB-D-26-11420`) in the cover letter, with **no parallel or duplicate submission**.
2. **Reserved scope for distinct future Paper 2:** Only genuinely new hardware and algorithmic contributions are deferred to a separate future study:
   - `MCP4725` 12-bit true-analog DAC actuator path (`mcp4725_dac_ads1115`).
   - `ESP32-S3` hardware `MCPWM` / `RMT` edge capture replacing software polling.
   - Derivative-filtered `PD+IOB` control law (addressing the `kd = 4.00` AR(1) noise amplification noted in `STUDY_PLAN_v2.md` Section 9).
   - Correlated/log-normal virtual population distributions (Wilinska et al., 2010; cited in `STUDY_PLAN_v2.md` Section 9, PMID `20167177`, DOI `10.1177/193229681000400117`).
   - Real-time Kalman / GLR / CUSUM alarm-burden evaluation reported in false positives per day (`FP/day`).

---

## 5. Canonical LF SHA-256 Locking Rule

To maintain byte-identical checksums across Windows and Linux checkouts:

1. Store all `.md`, `.txt`, `.ino`, `.ini`, `.py`, `.html`, and `.gitattributes` files with **LF (`\n`)** line endings (enforced via `.gitattributes` with `text eol=lf`).
2. Compute every preregistration and artifact digest over LF-normalized UTF-8 bytes (`raw.replace(b"\r\n", b"\n")`), verifying parity via `sha256sum -c SHA256SUMS.txt`.
3. Parent lock check at authoring time (`2026-12-27`): `STUDY_PLAN_v2.md` has `has_crlf = False` (`15,206` bytes) and LF SHA-256 `541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3`.

---

## 6. Verified Primary References

Entries 1–10 were verified directly against primary publisher/standard/indexing metadata on `2026-12-27`; entries 11–24 were verified against publisher/indexing metadata on `2026-12-27` (with only verified fields recorded):

1. **JCGM 100:2008** (Joint Committee for Guides in Metrology / BIPM). *Evaluation of measurement data — Guide to the expression of uncertainty in measurement (GUM).* 2008 (re-issue of 1995 ISO Guide with minor corrections). DOI: `10.59161/JCGM100-2008E`.
2. **Passing, H., & Bablok, W. (1983).** A new biometrical procedure for testing the equality of measurements from two different analytical methods. Application of linear regression procedures for method comparison studies in clinical chemistry, Part I. *Journal of Clinical Chemistry and Clinical Biochemistry*, 21(11), 709–720. DOI: `10.1515/cclm.1983.21.11.709`.
3. **McNemar, Q. (1947).** Note on the sampling error of the difference between correlated proportions or percentages. *Psychometrika*, 12(2), 153–157. DOI: `10.1007/BF02295996`.
4. **Page, E. S. (1954).** Continuous inspection schemes. *Biometrika*, 41(1–2), 100–115. DOI: `10.1093/biomet/41.1-2.100`.
5. **Leveson, N. G. (2011).** *Engineering a Safer World: Systems Thinking Applied to Safety.* Cambridge, MA: The MIT Press. ISBN: `978-0-262-01662-9` (hardcover); `978-0-262-53369-0` (paperback).
6. **Montgomery, D. C. (2019/2020).** *Introduction to Statistical Quality Control* (8th ed.). Hoboken, NJ: John Wiley & Sons. ISBN: `978-1119399308` (hardcover).
7. **Bland, J. M., & Altman, D. G. (1986).** Statistical methods for assessing agreement between two methods of clinical measurement. *The Lancet*, 1(8476), 307–310. DOI: `10.1016/S0140-6736(86)90837-8`.
8. **Lin, L. I. (1989).** A concordance correlation coefficient to evaluate reproducibility. *Biometrics*, 45(1), 255–268. DOI: `10.2307/2532051`.
9. **Haldane, J. B. S. (1956).** The estimation and significance of the logarithm of a ratio of frequencies. *Annals of Human Genetics*, 20, 309–311.
10. **Anscombe, F. J. (1956).** On estimating binomial response relations. *Biometrika*, 43, 461–464.
11. **Johnson, R. A., & Bagshaw, M. (1974).** The effect of serial correlation on the performance of cusum tests. *Technometrics*, 16(1), 103–112. DOI: `10.1080/00401706.1974.10489155`.
12. **Clopper, C. J., & Pearson, E. S. (1934).** The use of confidence or fiducial limits illustrated in the case of the binomial. *Biometrika*, 26(4), 404–413. DOI: `10.1093/biomet/26.4.404`.
13. **Hanley, J. A., & Lippman-Hand, A. (1983).** If nothing goes wrong, is everything all right? Interpreting zero numerators. *JAMA*, 249(13), 1743–1745. DOI: `10.1001/jama.1983.03330370053031`.
14. **Bayley, G. V., & Hammersley, J. M. (1946).** The 'effective' number of independent observations in an autocorrelated time series. *Supplement to the Journal of the Royal Statistical Society*, 8(2), 184–197. DOI: `10.2307/2983560`.
15. **Kish, L. (1965).** *Survey Sampling.* New York: John Wiley & Sons. ISBN: `0-471-48900-X` (`978-0-471-48900-9`).
16. **Texas Instruments.** *ADS111x Ultra-Small, Low-Power, I2C-Compatible, 860-SPS, 16-Bit ADCs With Internal Reference, Oscillator, and Programmable Comparator* (`SBAS444`). `https://www.ti.com/lit/ds/symlink/ads1115.pdf`.
17. **U.S. Department of Defense (2009).** *MIL-HDBK-1823A: Nondestructive Evaluation System Reliability Assessment* (7 April 2009; Notice 2 issued 13 November 2018); & **Berens, A. P. (1989).** NDE Reliability Data Analysis. In *ASM Handbook* (formerly *Metals Handbook*), 9th ed., Vol. 17: *Nondestructive Evaluation and Quality Control*. Materials Park, OH: ASM International, pp. 689–701 (`POD`, `â vs a`, `a_90/95` signal-response framing; engineering inspiration only).
18. **Zhou, X., Kouzel, M., Ren, H., & Alemzadeh, H. (2022).** Design and validation of an open-source closed-loop testbed for artificial pancreas systems. *IEEE/ACM CHASE 2022*. `arXiv:2208.06479`. DOI: `10.1145/3551455.3559151`.
19. **Zuliani, P., Platzer, A., & Clarke, E. M. (2013).** Bayesian statistical model checking with application to Stateflow/Simulink verification. *Formal Methods in System Design*, 43(2), 338–367. DOI: `10.1007/s10703-013-0195-3`.
20. **Parvinian, B., Pathmanathan, P., Daluwatte, C., Yaghouby, F., Gray, R. A., Weininger, S., Morrison, T. M., & Scully, C. G. (2019).** Credibility evidence for computational patient models used in the development of physiological closed-loop controlled devices for critical care medicine. *Frontiers in Physiology*, 10, 220 (published March 26, 2019). DOI: `10.3389/fphys.2019.00220`.
21. **Marriott, F. H. C., & Pope, J. A. (1954).** Bias in the estimation of autocorrelations. *Biometrika*, 41(3–4), 390–402. DOI: `10.1093/biomet/41.3-4.390`.
22. **Kendall, M. G. (1954).** Note on bias in the estimation of autocorrelation. *Biometrika*, 41(3–4), 403–404.
23. **Wilks, S. S. (1941).** Determination of sample sizes for setting tolerance limits. *The Annals of Mathematical Statistics*, 12(1), 91–96. DOI: `10.1214/aoms/1177731788`.
24. **Howard, S. R., Ramdas, A., McAuliffe, J. D., & Sekhon, J. S. (2021).** Time-uniform, nonparametric, nonasymptotic confidence sequences. *The Annals of Statistics*, 49(2), 1055–1080. DOI: `10.1214/20-AOS1991`.
