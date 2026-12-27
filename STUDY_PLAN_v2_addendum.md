# Prospective Pre-Hardware-Execution Addendum to Study Plan v2 (`STUDY_PLAN_v2_addendum.md`)

**Addendum ID:** `claimgate-esp32-s3-hil-v2-addendum-01`  
**Date Locked:** `2026-12-27`  
**Status:** **Prospectively locked before any physical `single_board_pwm` v2 or `dual_board` hardware run (`NOT_RUN` for both rigs).**  
**Purpose:** Lock secondary metrology, method-agreement, safety-traceability, drift-comparator, physical-replicate, and publication-consolidation specifications **before** attaching physical ESP32-S3 hardware or inspecting any bench outcome.

> **Scope & Safety Disclaimer:** Engineering inspiration only — this addendum and its companion bench studies are **not** clinical validation, medical device certification, SaMD/SiMD/IVD evaluation, FDA clearance, CE mark, IEC 62304 / IEC 60601-1-10 compliance, or ASME V&V 40 certification.

---

## 1. Immutable Parent Locks & Zero-Dilution Principle

All parent protocols, firmware commits, archived baselines, and engine versions listed below remain **strictly unmodified**:

| Artifact / Repository | Locked Reference | LF SHA-256 / Commit | Status |
|---|---|---|---|
| `STUDY_PLAN_v2.md` | `claimgate-esp32-s3-hil/STUDY_PLAN_v2.md` (`15,206` LF bytes) | `541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3` | Untouched (verified directly) |
| Single-board / combined firmware v2 | `firmware/esp32s3_hil_v2/esp32s3_hil_v2.ino` | Commit `bf1cdf4` | Untouched (`NOT_RUN` on bench) |
| Split dual-board firmware pair | `firmware/esp32s3_hil_v2_dual_board1/esp32s3_hil_v2_dual_board1.ino` + `firmware/esp32s3_hil_v2_dual_board2/esp32s3_hil_v2_dual_board2.ino` | Commit `33fb660` | Untouched (`NOT_RUN` on bench) |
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
| `Vref` (`V_3V3_B1` / `V_3V3_B2`) | `3.3 V` ESP32-S3 LDO rail | `±1.5%` LDO spec (or meter accuracy if measured) | Rectangular (`sqrt(3)`) | `a / sqrt(3)` | Measure both rails per session |
| `Z_CM` (ADS1115 input impedance) | `6 MΩ` typ. | `±20%` typ. | Rectangular (`sqrt(3)`) | `a / sqrt(3)` | Drives divider loading error |
| Gain / offset error | Datasheet or bench 2-point fit | Manufacturer spec / fit residual | Rectangular (`sqrt(3)`) or Type A fit SE | Explicitly tabulated | No unstated omission |

*Correlated terms (e.g., shared `Vref` drift vs ratiometric cancellation) are flagged explicitly rather than silently assumed independent.*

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
| `UCA-1` | Over-delivery / `stuck_high` (`100%` duty) | Sustained excess actuator output (hypoglycemia analog) | `GPIO1` rail majority vote + `ADS1115` voltage vs expected band | Assert `step_fault_flag` & latch `session_fault_latched`; safe `OFF` | `mode=2` in `single_board_pwm` & `dual_board` sweeps |
| `UCA-2` | Under-delivery / `stuck_low` (`0%` duty) | Loss of actuator delivery (hyperglycemia analog) | `GPIO1` rail majority vote + `ADS1115` near-`0 V` reading | Assert `step_fault_flag` & latch `session_fault_latched`; alert host | `mode=1` in `single_board_pwm` & `dual_board` sweeps |
| `UCA-3` | RC-masked `2 kHz` frequency glitch | Out-of-spec carrier masked by RC low-pass filter (`-41.98 dB` @ `2 kHz` in `RC` model) | Parallel `GPIO1` edge/period capture (`[870.0, 1176.5] us` interior check; `1..5` edge blind guard) | Flag digital mismatch despite nominal `ADS1115` average; latch fault | `mode=3` (blind & non-blind sweeps) |
| `UCA-4` | `I2C` loss / sensor freeze (`ADS1115` disconnect or NACK) | Stale or missing analog feedback silently reused | `Wire`/ADS1115 read status (`analog_status != "ok"`) + `FAULT_ANALOG_NOT_READY` latch | Host fails closed unless `allow_digital_fallback=True`; logs `feedback_degraded` | Physical `SDA`/`SCL` pull-test or `SELFTEST` gate (no silent pass) |
| `UCA-5` | Analog overrange (`> 3.60 V`) | Out-of-range voltage risking `ESP32-S3` / `ADS1115` damage | Pre-power multimeter check + `ADS1115` voltage upper-bound check | Abort / refuse energization pre-run; latch analog fault if observed live | Pre-session DMM check (`V_3V3_B1`, `V_3V3_B2`, `R1`, `R_prot`) + bound check |
| `UCA-6` | Single-MCU common-mode failure | Shared clock, brownout, firmware bug, or hang masks fault | Physically separate `Board 1` (DUT) and `Board 2` (Guardian) on independent USB rails (common `GND` only) + WDT | Independent Guardian verification + `WDT_TEST` reboot recovery | Dual-board split rig (`33fb660`) + `WDT_TEST` & `SELFTEST` |

*Placement:* **Supplement.**

### 2.5 Prospective Secondary Drift Comparator (Two-Sided Tabular CUSUM, Page 1954)

To benchmark cumulative drift sensitivity against the locked `5 pp` instantaneous threshold **without altering any primary endpoint or ClaimGate bundle**, a two-sided tabular CUSUM (Page, 1954; Montgomery, 2019/2020) is prospectively locked as a **secondary comparator**, targeting `gradual_drift_0.25pp` (and reported across all locked drift slopes `0.25, 0.50, 1.00, 2.00 pp/step`):

- **Tracked residual:** `r_t = duty_measured_pct - duty_cmd_pct`.
- **Standardization:** `z_t = r_t / sigma_0`, where `sigma_0` is estimated **strictly from an independent clean `mode=0` baseline run** (never from fault windows — zero outcome peeking), clamped below by a documented floor **`sigma_0_floor = 0.25 pp`** to avoid divide-by-zero on quantized zero-noise PWM.
- **Two-sided recursion (initialized `S_0^+ = S_0^- = 0`):**
  - `S_t^+ = max(0, S_{t-1}^+ + z_t - k)`
  - `S_t^- = max(0, S_{t-1}^- - z_t - k)`
  - Alarm triggered when `max(S_t^+, S_t^-) > h`.
- **Locked primary parameter pair:** **`k = 0.5`** (optimal shift detection for `delta = 1.0 * sigma_0`) and **`h = 5.0`** (standard in-control `ARL_0 ≈ 465–500` steps under i.i.d. `N(0, 1)`). Because CGM AR(1) noise and RC settling residuals may exhibit serial autocorrelation, empirical lag-1 autocorrelation and observed clean-step `FAR` are checked and reported honestly alongside the i.i.d. reference `ARL_0`.
- **Single pre-specified sensitivity grid point:** **`(k = 0.5, h = 4.0)`** (i.i.d. `N(0, 1)` reference `ARL_0 ≈ 168` steps) in the **Supplement**. **No post-hoc parameter sweeps are permitted.**
- **Reset and episode rule:** Alarm state clears **only** on explicit episode `RESET` (for episode-level TTD and Recall), while raw per-step `S_t^+` and `S_t^-` trajectories are logged continuously (for continuous step-level detection curve, `FAR` per `1,000` clean steps, and `FAR` per `24 h = 288` 5-min steps).

*Placement:* **Supplement.**

---

## 3. Physical Replicate & Component-Swap Protocol (Mitigating `n = 1` Hardware Risk)

All physical bench runs remain **`NOT_RUN`** until executed on attached hardware. Every session record must be written as real JSONL containing distinct board MAC addresses and `bench_executed = true`, and **never** mixed with `SIM_PHYSICS_MODEL_NOT_BENCH` outputs.

### Step 1 — Single-Board v2 Baseline (`single_board_pwm`, commit `bf1cdf4`, `COM14`)
- **Replicates:** **`R_single = 3`** independent power-cycled sessions (`s1_rep01`, `s1_rep02`, `s1_rep03`), separated by physical USB disconnect/reconnect and distinct timestamps.
- **Per-session runs:**
  - `N_steps = 40` cycling `mode = 0, 1, 2, 3` (`10` steps per mode) with `--reset-between-modes` for clean per-mode latching verification.
  - `1` dedicated non-reset latch-persistence check: `mode=2 -> mode=0` (`4` steps without intermediate `RESET`), verifying `step_fault_flag` clears on healthy steps while `session_fault_latched` persists until `RESET`.

### Step 2 — Dual-Board Baseline (`dual_board1` + `dual_board2`, commit `33fb660`)
- **Electrical isolation & supply rule:** Separate USB power rails for Board 1 and Board 2, **common `GND` only**, and **`ADS1115 VDD` powered from Board 2 `3.3 V`** (no `3.3 V`-to-`3.3 V` rail tie between boards).
- **Replicates:** **`R_dual = 3`** independent power-cycled sessions (`d2_rep01`, `d2_rep02`, `d2_rep03`) recording distinct hardware MACs for both boards.
- **Per-session runs:**
  1. **Blind smoke sweep:** `N = 40` steps, `mode = 0, 1, 2, 3` (`10` steps/mode), `--cfg-settle-us 50000`, `blind_guardian = True`.
  2. **Non-blind closed-loop sweep:** `N = 40` steps, `mode = 0, 1, 2, 3` (`10` steps/mode), `--non-blind`, `--cfg-settle-us 50000`.
  3. **Under-settled sensitivity check:** `N = 16` alternating steps, `mode = 0`, comparing `--cfg-settle-us 5000` vs `50000`.

### Step 3 — Component-Swap Replicate & Integrity Checks
- **Optional component-swap replicate (`d2_swap01`):** Swap in a spare `R1` / `C1` component pair if available; if only one component set is on hand, explicitly record `d2_swap01` as **`NOT_RUN`** (do not fabricate or omit).
- **Integrity & recovery records:** Capture at least one CRC-16 frame corruption / rejection test and clean idle recovery (`OFF` and `RESET` sequence) per rig.
- **Pre-session physical metrology log (required before each session):** Multimeter-measured actual **`R1`**, **`R_prot`**, **`C1`** (LCR meter if available; otherwise nominal datasheet tolerance flagged explicitly), **`V_3V3_B1`**, and **`V_3V3_B2`** as Type B inputs to Section 2.1.

> **Host CLI Alignment Note:** Prospective flags referenced above (`--reset-between-modes`, `--cfg-settle-us`, `--non-blind`) represent target CLI options aligned with the concurrent `dual_board_v2.py` host runner update; verify live `--help` output after merging before executing Step 1 / Step 2 on hardware.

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

All bibliographic entries below were verified directly against primary publisher/standard/indexing metadata on `2026-12-27`:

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
