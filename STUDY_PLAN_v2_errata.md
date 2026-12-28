# `STUDY_PLAN_v2.md` & `STUDY_PLAN_v2_addendum.md` — Dated Errata (`2026-12-28`)

Both locked prospective protocol documents (`STUDY_PLAN_v2.md`, LF SHA-256 `541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3`, and `STUDY_PLAN_v2_addendum.md`, LF SHA-256 `d0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f`) are preserved verbatim and unmodified. This dated erratum records discrepancies and clarifications discovered during the independent Stage 2 audit (`2026-12-28`).

1. **Erratum 1 — Missing numeric `TOST` equivalence margin in `STUDY_PLAN_v2.md`:**
   `STUDY_PLAN_v2_addendum.md` (line 13) stated that `TOST` margins were locked in `STUDY_PLAN_v2.md`. Inspection confirms `STUDY_PLAN_v2.md` contains no numeric `TOST` equivalence margin (`±delta`). Consequently, all `one_sample_tost` results reported for Stage 2 (`±1.0`, `±2.0`, `±5.0 pp`) are explicitly classified as **exploratory post-hoc analyses**, not confirmatory pre-specified equivalence tests (consistent with FDA CDRH equivalence guidance).

2. **Erratum 2 — Deming regression error-variance ratio `lambda` convention (`STUDY_PLAN_v2_addendum.md:95`):**
   For regression of `y = analog` on `x = digital`, the standard Deming variance ratio is **`lambda = var(eps_y) / var(eps_x) = var(eps_analog) / var(eps_digital)`** estimated from clean stationary Type A repeatability (`Block G`, falling back to `lambda = 1.0` when `var(eps_digital) == 0`), not the inverted ratio `var(eps_digital) / var(eps_analog)`.

3. **Erratum 3 — Stage 2 bench timing, ISR blind zone, and library tag notes:**
   - **Host-masked RC settle time (`settle_5ms`):** Because `host_b1` USB-serial turnaround on Windows `CH343` measured `~27–31 ms`, the nominal `cfg_settle_us = 5000` (`5 ms`) wait experienced total pre-read settling `t_eff ≈ 49–50 ms` before `ADS1115` sampling (`tau_RC = 9.596 ms` measured directly vs `9.467 ms` from `R1 * C1`). Any future `< 2*tau` transient stress test must anchor `t_0` directly on Board 2's `GPIO1` transition edge rather than host command timing.
   - **Blind-mode `dc=1` (`0.977 us` pulse @ `1 kHz`) `CHANGE`-ISR false positive:** In `dual_board2.ino`, `dc1_m0` dropped falling edges (`edges = 10, periods = 0, d_ana = 0.13%, flag = 4`, `3/3` in `blind` probe). Do **not** suppress `periods == 0` using the `0.30 V` (`9.14%` duty) `BLIND_MIDSCALE_MARGIN_V`, which would mask high-frequency bursts up to `9%` duty. Treat sub-`3 us` pulse aliasing as a documented software `CHANGE`-ISR limitation; hardware `MCPWM`/`RMT` capture is deferred to future work.
   - **`CodonTraceSwarm 0.14.0` commit pinning:** Board 2 runs `CodonTraceSwarm` commit `50f2d860f0e40da880b49d7bb7639e069d68b219` (branch `feat/ads1115-i2c-period-guard`; local git tag `0.14.0` has not yet been created; `0.13.0` is tagged at `b1cd7dd`).
   - **Scope disclaimer:** Engineering methodology research only — not clinical validation or regulatory certification (FDA, CE/MDR, IEC 62304, IEC 60601-1-10, ASME V&V 40).
