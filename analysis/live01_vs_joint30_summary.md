# Live Hardware Run Comparison: `live_01` vs `joint_30`

All numbers below are computed directly from raw `data/raw/live_01/` and `data/raw/joint_30/` files by `hil_study.compare_runs`.

## 1. Digest Separation (`verdict_digest` vs Bundle / Crate / Journal)

`verdict_digest` (`ClaimAuditReport.digest`) hashes only `{schema_version, achieved_level, public_name, missing_for_next, warnings}`. Two distinct runs that earn the same ClaimGate grade and warnings therefore share `verdict_digest` while keeping **distinct** `bundle_digest`, `bundle_sha256`, `rocrate_digest`, `journal_chain_tip`, and `firmware_sha256`.

| Identifier | `live_01` (unframed baseline) | `joint_30` (primary, CRC-16 + LoopbackGuard) | Equal? |
|---|---|---|---|
| `verdict_digest` | `27adec160955f4e2e2e44240108f60e048fb954bcecd3e292c2e2f2428646f8e` | `27adec160955f4e2e2e44240108f60e048fb954bcecd3e292c2e2f2428646f8e` | yes |
| `bundle_digest` | `7c736fb27b783845532579cf302aff77072fe5d03ccd529713dc41c0efb80819` | `b21b213ac000b2d462ff5a34ccb6f1cebee217f1159a9268926e566a6bd00b4c` | no |
| `bundle_sha256` | `0faa7b4be02031c3f5c083b1851ae4ff0482885a669601712d4689bdab14bc91` | `f09ef3cacd7d26e9d267272fe908ea66626e2773303b4b47a3c5bbd80090840f` | no |
| `config_digest` | `e9dc19afc2616658f68ba9d96884feec9f0477c47432a79d559dbac6ea5c955c` | `e9dc19afc2616658f68ba9d96884feec9f0477c47432a79d559dbac6ea5c955c` | yes |
| `preregistration_digest` | `66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a` | `66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a` | yes |
| `rocrate_digest` | `88782b9a3877294233eda034d6deba5480a50604cc9fc4d376eda6ce5eb44a9a` | `e0905d47cc86c2e51766c12715014be171e053744a2ae1b0395d850768bede2b` | no |
| `rocrate_sha256` | `970119944141b7e2398c5101eda6329e982ec4d77367a285cad0241c19842441` | `df2b67191c25b4cacbfd83b4c8920de76458a90511cabddfeb0cba424f25d407` | no |
| `journal_chain_tip` | `4ac9237a6f4985d201672f8227df01eab85735f910e6a4ef3591c09cc1dcba4b` | `0e7cb03a66acae6c8f5be7ea1fea0507f98725577bbcfd14cafb3b2500c8aae3` | no |
| `firmware_sha256` | `e7cdd9ce245744b0aeb3f336f8b8078454e3cda8148dbb4e530af36760d70f5c` | `854e464dfb24c0b92f5a5a48b0cc7f3183a087571e0d28ea720668cad4661c12` | no |

## 2. Primary Glycemic, Safety, and Insulin Metrics (`n = 30` Paired Seeds)

| Run | Arm | TIR 70-180 (%) | TBR <70 (%) (max) | TAR >180 (%) | Mean u_eff (mU/min) | Total u_eff (U/24h) | Duty MAE (%) |
|---|---|---|---|---|---|---|---|
| `joint_30` | `closed_loop_pd` | 84.17 +/- 2.62 | 0.00 +/- 0.00 (0.00) | 15.83 +/- 2.62 | 26.59 +/- 2.53 | 38.29 +/- 3.65 | 0.0367 |
| `joint_30` | `fixed_basal` | 23.85 +/- 10.66 | 0.00 +/- 0.00 (0.00) | 76.15 +/- 10.66 | 15.00 +/- 0.01 | 21.60 +/- 0.02 | 0.0161 |
| `joint_30` | `shuffled_glucose` | 60.61 +/- 8.29 | 9.03 +/- 8.14 (20.83) | 30.36 +/- 4.23 | 28.46 +/- 2.45 | 40.98 +/- 3.53 | 0.0384 |
| `live_01` | `closed_loop_pd` | 84.18 +/- 2.61 | 0.00 +/- 0.00 (0.00) | 15.82 +/- 2.61 | 26.59 +/- 2.53 | 38.29 +/- 3.65 | 0.0351 |
| `live_01` | `fixed_basal` | 23.87 +/- 10.67 | 0.00 +/- 0.00 (0.00) | 76.13 +/- 10.67 | 15.00 +/- 0.01 | 21.60 +/- 0.01 | 0.0174 |
| `live_01` | `shuffled_glucose` | 60.66 +/- 8.36 | 9.02 +/- 8.13 (20.83) | 30.32 +/- 4.18 | 28.46 +/- 2.47 | 40.98 +/- 3.56 | 0.0352 |

## 3. MCU Timing, Wall-Clock HIL Step Time, and Framing Overhead

| Metric | `live_01` (raw JSONL) | `joint_30` (CRC-16 + LoopbackGuard) |
|---|---|---|
| `t_mcu` median / mean (us) | 9.00 / 7.35 | 14.00 / 12.21 |
| `t_mcu` p95 / p99 / max (us) | 10.00 / 12.00 / 19.00 | 16.00 / 18.00 / 26.00 |
| Max per-seed mean `t_mcu` (us) | 7.40 (seed 1003) | 12.36 (seed 1003) |
| Max per-seed-arm mean `t_mcu` (us) | 9.70 (seed=1003,arm=closed_loop_pd) | 14.86 (seed=1007,arm=shuffled_glucose) |
| Total wall-clock elapsed (s, mtime delta*) | 909.234 | 1162.199 |
| Mean `t_hil_step` (ms/step, mtime delta*) | 35.078 | 44.838 |
| `telemetry.jsonl` size (bytes) | 6,924,422 | 8,895,863 |
| Device / host CRC errors | n/a / 0 | 0 / 0 |
| Total fault steps | 0 | 0 |
| Fault suite / held-out | 16/16 / 5/5 | 16/16 / 5/5 |

*Wall-clock `t_hil_step` is derived strictly from `events.journal.lock` to `run_manifest.json` file mtime delta divided by `25,920` steps.

### CRC-16 + LoopbackGuard Overhead Delta (`joint_30` vs `live_01`)
- Estimated `t_hil_step` delta: `+9.760 ms/step` (`+27.82%`)
- `telemetry.jsonl` byte delta: `+1,971,441 bytes`
