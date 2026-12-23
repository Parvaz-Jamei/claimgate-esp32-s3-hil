# Tier 1 + Tier 2.4 Scientific Analysis Summary

All values are computed directly from `data/raw/{joint_30,live_01,midday_fault_01}/` and deterministic pure-Python SIL references by `hil_study.advanced_analyses`.

## 1.1 International Consensus Glycemic Metrics (`g_next_mg_dl`, `n = 288` post-step bins, `t = 0` excluded)

References: Battelino et al. 2019 (*Diabetes Care*, `10.2337/dci19-0028`); Battelino et al. 2023 (*Lancet Diabetes Endocrinol.*, `10.1016/S2213-8587(22)00319-9`).
> **24-h GMI warning:** Descriptive transform only (`3.31 + 0.02392 * mean_g`); consensus guidelines require >=10-14 days of CGM data. Do NOT interpret as clinical HbA1c.

| Run | Arm | TIR 70-180 (%) | TiTR 70-140 (%) | TBR <70 (%) | TBR <54 (%) | TAR >180 (%) | TAR >250 (%) | Mean G (mg/dL) | %CV | TDI u_eff / u_cmd (U/24h) | 24h GMI* (%) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `joint_30` | `closed_loop_pd` | 84.17+/-2.62 | 72.75+/-3.92 | 0.00+/-0.00 | 0.00+/-0.00 | 15.83+/-2.62 | 0.35+/-0.67 | 135.8+/-5.6 | 26.43+/-1.89 | 38.29 / 38.33 | 6.56 |
| `joint_30` | `fixed_basal` | 23.85+/-10.66 | 10.73+/-7.47 | 0.00+/-0.00 | 0.00+/-0.00 | 76.15+/-10.66 | 51.57+/-14.19 | 256.5+/-33.3 | 32.97+/-1.97 | 21.60 / 21.60 | 9.45 |
| `joint_30` | `shuffled_glucose` | 60.61+/-8.29 | 45.90+/-7.91 | 9.03+/-8.14 | 0.81+/-2.31 | 30.36+/-4.23 | 5.19+/-3.67 | 143.0+/-8.1 | 42.67+/-3.75 | 40.98 / 41.03 | 6.73 |
| `live_01` | `closed_loop_pd` | 84.18+/-2.61 | 72.75+/-3.92 | 0.00+/-0.00 | 0.00+/-0.00 | 15.82+/-2.61 | 0.35+/-0.67 | 135.8+/-5.6 | 26.44+/-1.89 | 38.29 / 38.33 | 6.56 |
| `live_01` | `fixed_basal` | 23.87+/-10.67 | 10.74+/-7.46 | 0.00+/-0.00 | 0.00+/-0.00 | 76.13+/-10.67 | 51.56+/-14.19 | 256.5+/-33.4 | 32.97+/-1.97 | 21.60 / 21.60 | 9.45 |
| `live_01` | `shuffled_glucose` | 60.66+/-8.36 | 45.86+/-7.90 | 9.02+/-8.13 | 0.80+/-2.27 | 30.32+/-4.18 | 5.17+/-3.67 | 143.0+/-8.0 | 42.67+/-3.75 | 40.98 / 41.02 | 6.73 |

## 1.2 Software-to-Hardware Implementation Verification (ASME V&V 40:2018)

Scope: code/calculation implementation verification (NOT clinical validation). `SIL_unquant` bypasses `quantize_g_x100()` and `duty_from_u()`.

| Arm | Comparison | mean ΔTIR (pp) | RMSE(G) (mg/dL) | max|ΔG| (mg/dL) | MAE(u_eff) (mU/min) |
|---|---|---|---|---|---|
| `closed_loop_pd` | `sil_quant_vs_sil_unquant` | +0.0000 | 0.0176 | 0.0563 (max 0.0966) | 0.0305 |
| `closed_loop_pd` | `joint30_hil_vs_sil_quant` | -0.0463 | 0.0706 | 0.1484 (max 0.3107) | 0.0485 |
| `closed_loop_pd` | `joint30_hil_vs_sil_unquant` | -0.0463 | 0.0691 | 0.1338 (max 0.2361) | 0.0406 |
| `fixed_basal` | `sil_quant_vs_sil_unquant` | +0.0810 | 0.2494 | 0.3364 (max 0.6627) | 0.0147 |
| `fixed_basal` | `joint30_hil_vs_sil_quant` | -0.0926 | 0.3151 | 0.4331 (max 1.0058) | 0.0194 |
| `fixed_basal` | `joint30_hil_vs_sil_unquant` | -0.0116 | 0.0774 | 0.1150 (max 0.9030) | 0.0064 |
| `shuffled_glucose` | `sil_quant_vs_sil_unquant` | +0.0000 | 0.0241 | 0.0623 (max 0.1022) | 0.0271 |
| `shuffled_glucose` | `joint30_hil_vs_sil_quant` | -0.0116 | 0.1719 | 0.3243 (max 0.8640) | 0.0554 |
| `shuffled_glucose` | `joint30_hil_vs_sil_unquant` | -0.0116 | 0.1667 | 0.3113 (max 0.8150) | 0.0490 |

### Iso-Dose Open-Loop SIL Sensitivity (`SIL_ONLY_SENSITIVITY_NOT_HARDWARE`)
- TIR 70-180: `63.37 +/- 4.10%` | TiTR 70-140: `48.36%`
- TBR <70: `2.70 +/- 3.97% (max 11.11%)` | TBR <54: `0.00%`
- TAR >180: `33.94%` | TAR >250: `6.67%` | %CV: `40.48%` | TDI: `38.29 U/24h`

## 1.3 Post-Hoc Nested Prefix Sensitivity Curve (`joint_30`)

> Post-hoc nested prefix subsets from one completed `n=30` cohort; NOT independent experiments or optional stopping.

| n | Power (d_z=0.55) | Grade | Missing for next | CL-Fixed ΔTIR (CI width) | CL-Shuf ΔTIR (CI width) | CL-Shuf auto p_raw (method) | CL-Shuf exact MITM p_raw |
|---|---|---|---|---|---|---|---|
| 5 | 0.160 | 1 | `consistent_measured_difference` | 59.58 (11.74) | 16.81 (9.44) | 6.250e-02 (`exhaustive`) | 6.250e-02 |
| 8 | 0.270 | 3 | `adequate_power,seed_count_ge_16` | 57.90 (8.39) | 17.84 (7.20) | 7.812e-03 (`exhaustive`) | 7.812e-03 |
| 12 | 0.413 | 3 | `adequate_power,seed_count_ge_16` | 56.63 (9.09) | 18.95 (7.93) | 4.883e-04 (`exhaustive`) | 4.883e-04 |
| 15 | 0.509 | 3 | `adequate_power,seed_count_ge_16` | 58.43 (8.91) | 19.12 (7.18) | 6.104e-05 (`exhaustive`) | 6.104e-05 |
| 16 | 0.539 | 3 | `adequate_power` | 58.59 (8.31) | 19.92 (7.47) | 3.052e-05 (`exhaustive`) | 3.052e-05 |
| 20 | 0.646 | 3 | `adequate_power` | 60.10 (8.72) | 21.81 (7.92) | 1.907e-06 (`exhaustive`) | 1.907e-06 |
| 21 | 0.669 | 3 | `adequate_power` | 59.52 (8.44) | 22.02 (7.49) | 5.000e-05 (`monte_carlo`) | 9.537e-07 |
| 25 | 0.751 | 3 | `adequate_power` | 59.31 (7.71) | 23.19 (6.81) | 5.000e-05 (`monte_carlo`) | 5.960e-08 |
| 30 | 0.829 | 4 | `archived_artifact_or_doi` | 60.31 (6.71) | 23.55 (6.26) | 5.000e-05 (`monte_carlo`) | 1.863e-09 |

## 1.4 Mid-Day Dynamic Fault Summary (`midday_fault_01`, `seed=1001`, `k=144..167`)

| Trace | TIR (%) | TBR <70 (%) | TBR <54 (%) | TAR >180 (%) | TAR >250 (%) | %CV | Peak / Nadir (mg/dL) | Recovery k=191 | fault_steps | guard_latched | rail_skipped |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `healthy_baseline` | 88.19 | 0.00 | 0.00 | 11.81 | 0.00 | 21.86 | 221.2 / 111.4 | 117.4 | 0/24 | 0 | 0 |
| `midday_stuck_low` | 84.03 | 0.00 | 0.00 | 15.97 | 5.90 | 46.47 | 463.8 / 87.0 | 87.2 | 24/24 | 20 | 4 |
| `midday_stuck_high` | 83.33 | 8.68 | 0.00 | 7.99 | 0.00 | 25.91 | 221.2 / 57.2 | 123.1 | 24/24 | 7 | 17 |

LoopbackGuard::observePulseWindow() runs only for interior duty_cmd in [5, 1018]. When the healthy PD command saturates at a DC rail (0% hypo suspend or 100% max clamp), LoopbackGuard skips edge-rate evaluation, while firmware fault_flag = 10 (FAULT_INJECTED_MODE | FAULT_DUTY_MISMATCH) still catches all 24/24 fault-window steps.
