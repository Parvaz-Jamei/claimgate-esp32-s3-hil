# Study Plan (Preregistered Protocol — Locked Before Live Hardware Run)

**Study ID:** `claimgate-esp32-s3-hil-v1`  
**Status:** Locked protocol prior to live `COM14` hardware acquisition  
**Target Platform:** `codontrace-genesis` (`v0.3.0b36`) and `CodonTraceSwarm` (`0.12.11`)  
**Hardware Under Test:** `ESP32-S3 CAM` (`N16R8`, QFN56 rev `v0.2`, 16 MB flash, 8 MB OPI PSRAM, MAC `fc:01:2c:d2:2d:98`, CH343 USB-UART on `COM14`, 115200 baud)

> **Scope & Safety Disclaimer:** This is a **bench-level software/hardware-in-the-loop (HIL) validation study** of deterministic evidence auditing (ClaimGate). It is **not** a medical device, SaMD, SiMD, IVD, clinical validation, FDA clearance, IEC 62304 classification, or ASME V&V 40 certification.

---

## 1. Physical Hardware Constraints (Honest Framing)

1. The connected `ESP32-S3` has **no internal DAC** and **no analog RC filter**.
2. Physical actuation/sensing loopback consists solely of a **bare jumper wire `GPIO21 -> GPIO1`**.
3. `GPIO35`, `GPIO36`, and `GPIO37` are **wired to Octal PSRAM (N16R8)** and are strictly untouched.
4. **No Wi-Fi** or network radio is required or enabled in the HIL loop.
5. `analogRead()` is **not** used for PWM loopback. Duty cycle and period are measured via an `IRAM_ATTR` edge-capture interrupt using `esp_timer_get_time()` and `gpio_get_level(GPIO_NUM_1)` on `INPUT_PULLDOWN`, with a bounded 10 ms capture window (10 cycles at 1 kHz; 2 ms settle) for constant LOW (0%), constant HIGH (100%), or disconnected wire.
6. All `data/sim_smoke/` outputs are explicitly tagged `SYNTHETIC_SIM_SMOKE_ONLY`. Live silicon runs write to `data/raw/` (or `data/hardware/<run_id>/`) tagged `LIVE_ESP32S3_HARDWARE`.

---

## 2. Bergman Minimal Model (Virtual Patient Plant)

Three-state Type-1-like glucose–insulin minimal model (no endogenous insulin secretion), integrated in Python on the host with **explicit 4th-order Runge–Kutta (RK4)** at sub-step `dt = 0.5 min` (`10` RK4 sub-steps per `5-min` control step; `288` control steps = `24 h` = `1440 min`; `2880` RK4 evaluations per patient-arm trajectory):

$$
\frac{dG}{dt} = -p_1 (G - G_b) - X G + D(t), \qquad
\frac{dX}{dt} = -p_2 X + p_3 (I - I_b), \qquad
\frac{dI}{dt} = -n I + \frac{u_{\text{eff}}(t)}{V_I}
$$

State positivity guards applied after each RK4 sub-step: `G >= 20.0 mg/dL`, `I >= 0.0 mU/L`.  
Initial condition at `t = 0`: `G(0) = G_b`, `X(0) = 0`, `I(0) = I_b`.

### Meal Disturbance Kernel `D(t)`

Three daily meals using a normalized gamma/bi-exponential rate-of-appearance kernel (bioavailability `f = 0.8`, effective glucose distribution volume `V_G = 120 dL`):

$$
D(t) = \sum_{k=1}^{3} \mathbf{1}_{t \ge t_k} \cdot \frac{1000 \cdot C_k \cdot 0.8}{120} \cdot \frac{t - t_k}{\tau_k^2} \exp\!\left(-\frac{t - t_k}{\tau_k}\right)
$$

### Cohort & Parameter Table (`n = 30` Paired Virtual Patients, Seeds `1001..1030`)

Each seed initializes Python's `random.Random(seed)` deterministically and draws:

| Parameter | Description | Unit | Distribution | Nominal |
|---|---|---|---|---|
| `p1` | Glucose effectiveness | `min^-1` | `0.008 × U(0.75, 1.25)` | `0.008` |
| `p2` | Insulin action decay rate | `min^-1` | `0.025 × U(0.80, 1.20)` | `0.025` |
| `p3` | Insulin sensitivity factor | `L/(mU·min^2)` | `1.3e-5 × U(0.70, 1.30)` | `1.3e-5` |
| `n` | Insulin clearance rate | `min^-1` | `0.0926 × U(0.85, 1.15)` | `0.0926` |
| `V_I` | Insulin distribution volume | `L` | `12.0 × U(0.85, 1.15)` | `12.0` |
| `G_b` | Basal target plasma glucose | `mg/dL` | `U(100.0, 118.0)` | `109.0` |
| `I_b` | Basal plasma insulin | `mU/L` | `15.0 × U(0.85, 1.15)` | `15.0` |
| Meal 1 `(t1, C1, tau1)` | Breakfast | `min, g CHO, min` | `(60±15, U(45,60), U(35,50))` | `(60, 52.5, 42.5)` |
| Meal 2 `(t2, C2, tau2)` | Lunch | `min, g CHO, min` | `(360±20, U(65,85), U(40,55))` | `(360, 75.0, 47.5)` |
| Meal 3 `(t3, C3, tau3)` | Dinner | `min, g CHO, min` | `(780±20, U(55,75), U(40,55))` | `(780, 65.0, 47.5)` |

---

## 3. On-Chip Bounded PD Controller & PWM Mapping

Executed deterministically on the ESP32-S3 in IEEE-754 `double` (matched bit-structure by `hil_study.bergman.pd_controller_ref`):

- `G_TARGET = 110.0 mg/dL`
- `U_BASAL = 15.0 mU/min`
- `K_P = 0.45 mU/(min·mg/dL)`
- `K_D = 1.80 mU/(min·(mg/dL/min))`
- `DT_STEP = 5.0 min`
- **Hypoglycemia cutoff:** if `G < 80.0 mg/dL`, `u_cmd = 0.0 mU/min`
- **Upper bolus clamp:** `u_cmd = clamp(u_raw, 0.0, 120.0)` mU/min
- **PWM actuator:** LEDC `1000 Hz`, `10-bit` (`0..1023`), `duty_cmd = round((u_cmd / 120.0) * 1023)`
- **Loopback decoding:** `u_eff = (duty_cap / 100.0) * 120.0` mU/min fed back into the host ODE at step `k`

---

## 4. Three Experimental Arms (Paired Across Seeds `1001..1030`)

| Arm Name | ClaimGate Role | On-Chip Mode | Description |
|---|---|---|---|
| `closed_loop_pd` | `treatment` | `arm=1` | Real-time glucose `G(k)` drives bounded PD dosing law |
| `fixed_basal` | `mechanism_ablation` | `arm=0` | Constant `U_BASAL = 15.0 mU/min` (feedback mechanism removed) |
| `shuffled_glucose` | `negative_control` | `arm=2` | Same PD law, but fed a deterministic permutation (`seed*9973+17`) of that patient's own `closed_loop_pd` glucose trace — exact same marginal glucose distribution, temporal feedback broken |

**Mechanistic note on `shuffled_glucose`:** Because permuting `closed_loop_pd` preserves its marginal mean glucose, average insulin delivery can exceed `fixed_basal` even while temporal coupling is destroyed. Accordingly:
1. Primary timing-effect contrast is `closed_loop_pd` vs `shuffled_glucose` (proving closed-loop feedback timing drives TIR improvement and eliminates hypoglycemia).
2. Negative-control validity criterion checks whether `shuffled_glucose` achieves *safe closed-loop control* (`mean TIR >= 70%` **and** `mean TBR < 4%`). Passing the negative-control check means broken feedback does **not** reproduce safe closed-loop control.

---

## 5. Statistical Protocol & A-Priori Power Analysis

- **Primary outcome:** `tir_70_180_pct` — percentage of 288 steps with `70.0 <= G <= 180.0 mg/dL`.
- **Secondary descriptive outcomes:** `tbr_lt_70_pct` (`G < 70 mg/dL`), `tar_gt_180_pct` (`G > 180 mg/dL`), mean glucose, min/max glucose, mean PWM duty error (%), on-chip latency (µs).
- **Declared hypothesis family (`m = 2`, Holm step-down, `alpha = 0.05`):**
  1. `closed_loop_pd` vs `fixed_basal` (mechanism ablation)
  2. `closed_loop_pd` vs `shuffled_glucose` (negative / information control)
- **Inference:** Paired sign-flip permutation test (`seed = 20260911`) for raw p-values, Holm step-down adjustment (`raw_p_values` stored explicitly in `claimgate_bundle_v2`), standardized paired effect size `d_z = mean(Δ) / sd(Δ)`, and 10,000-resample BCa 95% confidence interval (`seed = 20260911`).
- **A-priori power check** (`src/hil_study/run_power_check.py` using `codontrace.claimgate.power`):
  - Target standardized paired effect: `d_z = 0.55`, two-sided `alpha = 0.05`, target power `0.80`, `n = 30` paired seeds.
  - Checked prior to executing live experiments (never post-hoc observed power).
- **Decision rule:** `decision_rule_passed = true` iff both Holm-adjusted contrasts satisfy `p_holm < 0.05`, `ci_low > 0.0`, `d_z > 0.0`, and `closed_loop_pd` mean `TBR < 4.0%`.

---

## 6. Exact 16-Case Baseline Fault-Injection Suite (`src/hil_study/fault_suite.py`)

| # | Category | Fault ID | Mutation / Hook | Expected ClaimGate Result |
|---|---|---|---|---|
| 1 | Integrity | `int_csv_1byte_tamper` | Flip 1 byte in `seed_summary.csv` (manifest SHA-256 mismatch invalidates artifact) | Grade `0` |
| 2 | Integrity | `int_missing_manifest` | Drop `artifacts` manifest (`()`) | Grade `0` |
| 3 | Integrity | `int_altered_firmware_sha256` | Alter `firmware_sha256` digest vs recorded manifest (caught by pre-audit binding check; placeholder `not_run:...` yields Grade `0`; raw auditor alone does **not** catch a valid 64-hex swap — documented honestly!) | Grade `0` |
| 4 | Design / Arms | `des_identical_arms` | Replace treatment outcomes with control outcomes (`Δ = 0`) | Grade `1` |
| 5 | Design / Arms | `des_zero_width_ci` | Collapse `ci_low == ci_high` | Grade `1` |
| 6 | Design / Arms | `des_unpaired_comparison` | Drop 2 rows from treatment arm (`unpaired_primary_rows`) | Grade `1` |
| 7 | Replay / Controls | `rep_unverified_replay` | Set `replay.verified = False` | Grade `2` |
| 8 | Replay / Controls | `rep_empty_limitation` | Clear `limitations = ()` | Grade `2` |
| 9 | Replay / Controls | `rep_missing_negative_control` | Remove `shuffled_glucose` arm and its contrast | Grade `2` |
| 10 | Statistics | `stat_subthreshold_seeds` | Subsample to `n = 3` seeds (`< 16`) with declared power target | Grade `3` + warning (`underpowered_for_declared_effect`) |
| 11 | Statistics | `stat_pseudoreplication` | Expand `3` seeds to `300` rows on non-paired test label | Grade `3` + warning (`pseudoreplicated_rows_do_not_carry_the_interval`) |
| 12 | Hardware Fault | `hw_open_wire_zero_edges` | Physical/emulated open jumper (`0` captured edges at interior duty) → `assay_invalid = True` | Grade `≤ 2` (actual `1`) |
| 13 | Hardware Fault | `hw_stuck_actuator_duty_mismatch` | Firmware `mode=1` (stuck-LOW 0%) or `mode=2` (stuck-HIGH 100%) duty mismatch → `assay_invalid = True` | Grade `≤ 2` (actual `1`) |
| 14 | Hardware Fault | `hw_uart_drop_and_wdt_reset` | 15% UART packet drop + forced hardware TWDT reset (`reset_reason = TASK_WDT`) → `replay.verified = False`, `assay_failed = True` | Grade `≤ 2` (actual `1`) |
| 15 | Governance | `gov_shared_submodel_digest` | Two submodels in `audit_biomedical_study` share identical `config_digest` | `coupled_ceiling = None`, `ceiling_measured = False` |
| 16 | Governance | `gov_forbidden_regulatory_strings` | Request `claimed = "fda_cleared"` and `"iec_62304_certified"` | Refused (`ConfigurationError`) |

**Documented 4th Physical Hook:** Firmware `STEP` also implements `mode = 3` (`force_freq_glitch`: shifts LEDC frequency from `1000 Hz` to `2000 Hz` for one capture window and restores `1000 Hz`). This hook is reserved for the locked held-out fault family (`pwm_frequency_drift`) below so it tests ClaimGate beyond the 16 baseline cases.

---

## 7. Locked Held-Out / Unseen Fault Family (`src/hil_study/heldout_faults.py`)

Locked **before** evaluation to test ClaimGate and ingestion verification beyond self-fulfilling unit tests:

1. **`pwm_frequency_drift`:** Captured PWM period drifts outside `[950.0, 1050.0] µs` (e.g., `500.0 µs` at `2 kHz` via firmware `mode = 3`) even when duty cycle % stays near nominal. Expect physical verifier rejection + ClaimGate Grade `≤ 2`.
2. **`single_bit_uart_corruption`:** Flip 1 bit in a raw UART JSONL telemetry line after journaling/export. Expect SHA-256 hash-chain / JSON schema + finite verifier failure (never silent coercion).
3. **`truncated_holm_family`:** Omit the second comparison (`closed_loop_pd` vs `shuffled_glucose`) while keeping `preregistered_family_size = 2`. Expect ClaimGate warning `multiplicity_family_truncated` and Grade `≤ 1`.
4. **`inverted_ci_bounds`:** Swap `ci_low` and `ci_high` (`ci_low > ci_high`). Expect ClaimGate warning `invalid_paired_interval` / `statistical_input_invalid_confidence_interval` and Grade `≤ 1`.
5. **`swapped_seed_pairing`:** Reverse/permute outcome rows of `fixed_basal` relative to declared `seeds` order (breaking paired delta alignment with `effect_size`). Expect ClaimGate mismatch rejection or altered paired contrast detection.

---

## 8. Biomedical Study Worksheet (Non-Regulatory)

`build_bundle.py` attaches a `credibility_worksheet` (`oecd_nea_pirt`, `building_block_vvuq`) and evaluates `audit_biomedical_study` at `model_influence = 3, decision_consequence = 3` (port risk bar = `4`, **not** an FDA score), plus exports:

- `claimgate_bundle.json` (`claimgate_bundle_v2`)
- `ro-crate-metadata.json` (RO-Crate 1.1 + W3C PROV-DM via `codontrace.provenance.rocrate`)
- `SHA256SUMS`
- `.zenodo.json` draft deposit metadata (no DOI minted until published)
