# Contributing to `claimgate-esp32-s3-hil`

Thank you for helping keep this reproducibility repository rigorous, verifiable, and honest about its boundaries.

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## 1. Immutable / Locked Artifacts (Do Not Modify)

The following files and directories represent locked prospective protocols, archived real-silicon evidence, or released provenance snapshots. **Never edit, reformat, or overwrite them in place:**

- `STUDY_PLAN.md` (`66b76932...247a`)
- `STUDY_PLAN_v2.md` (`541457f1...58e3`)
- `STUDY_PLAN_v2_addendum.md` (`d0cd1c27...d15f`)
- `data/raw/**`, `data/raw_v2/**`, `data/raw_v3/**`
- Frozen firmware sources linked to published binary SHA-256 digests (`firmware/esp32s3_hil/`, `firmware/esp32s3_hil_v2/`, `firmware/esp32s3_hil_v2_dual_board1/`, `firmware/esp32s3_hil_v2_dual_board2/`, and the `hil_dual_b2_mcpwm_v2` snapshot in `firmware/esp32s3_hil_v3_dual_board2_mcpwm/`)
- Published summaries in `analysis/`, `analysis_v2/`, `analysis_v3/` (add new dated files or versioned errata instead of silently rewriting history)

If an audit finds an error or discrepancy in a locked protocol or analysis, record it in a dated erratum document (following [STUDY_PLAN_v2_errata.md](STUDY_PLAN_v2_errata.md)) and increment the analysis schema version.

## 2. Modularity & Repository Boundaries

This study repository consumes core libraries as single sources of truth:

- Generic CRC-16 line framing belongs in [`codontrace-genesis`](https://github.com/Parvaz-Jamei/codontrace-genesis) (`codontrace.swarm.transport.line_frame`, **`AGPL-3.0-or-later`**).
- Generic zero-failure bounds, CUSUM, and autocorrelation helpers belong in `codontrace-genesis` (`codontrace.claimgate.zero_failure`).
- Reusable embedded C++11 headers (`LineFrame.h`, `LoopbackGuard.h`, `Ads1115.h`, `Ads1115Wire.h`, `I2cBusRecovery.h`) belong in [`CodonTraceSwarm`](https://github.com/Parvaz-Jamei/CodonTraceSwarm) (**`MIT`**).
- `claimgate-esp32-s3-hil` (**`MIT`**) owns only study-specific physics models, HIL firmware wiring, campaign runners, immutable data provenance, and analysis scripts.

Never duplicate or fork generic library routines inside `src/hil_study/` when they belong upstream, and keep the dependency direction strictly `study -> libraries`.

## 3. Coding, Line Endings & Commit Hygiene

- **Pure LF (`\n`) line endings** across all tracked text, code, Markdown, JSON, and firmware files (no CRLF).
- **100% English** for code, comments, documentation, and commit messages.
- **Conventional Commits** style (`feat(...)`, `fix(...)`, `docs(...)`, `chore(...)`, `data(...)`, `refactor(...)`) with concise imperative subjects and atomic diffs.
- **No fabricated values:** every metric, count, SHA-256 digest, firmware version, and DOI must be computed or read verbatim from files on disk or verified external registries.
- **Explicit labeling:** synthetic runs belong only in `data/sim_smoke/` (`SYNTHETIC_SIM_SMOKE_ONLY`) and must never be mixed with `BENCH_EXECUTED` hardware telemetry.
- **Commit/PR review:** do not commit binary build artifacts (`firmware/**/build*/`), local `.venv/`, caches, or unapproved raw logs; note `data/raw/` and `release_v6/` are gitignored.

## 4. Required Pre-PR Checks

Run all checks from the **repository root** with `CODONTRACE_SRC` pointing to the pinned `codontrace-genesis/src` checkout (`66fe4585e96467639553e1819cceb35d64dedbdf`):

```powershell
# 1. Ruff lint (mirrors .github/workflows/ci.yml)
ruff check --no-cache `
  src/hil_study/dual_board_v2.py `
  src/hil_study/fault_free_frontier.py `
  scripts/analyze_stage2_dual_board.py `
  scripts/run_stage2_dual_board_campaign.py `
  scripts/run_stage3_mcpwm_campaign.py `
  scripts/run_stage3b_mcpwm_campaign.py `
  scripts/analyze_stage3_mcpwm.py `
  scripts/build_release_v7_manifest.py `
  scripts/verify_release_manifest.py `
  tests/test_dual_board_v2.py `
  tests/test_release_docs_consistency.py

# 2. Offline unit, interop & release-consistency tests
pytest -q tests/test_dual_board_v2.py tests/test_protocol_v2.py tests/test_lineframe_interop.py tests/test_fault_free_frontier.py tests/test_release_docs_consistency.py

# 3. Verify v7 release metadata, RO-Crate 1.1, SHA256SUMS, and pin consistency
python scripts/verify_release_manifest.py

# 4. Verify Stage 2 immutable raw SHA-256 digests
python -c "import hashlib, json, pathlib; s2=json.loads(pathlib.Path('analysis_v2/stage2_dual_board_summary.json').read_text(encoding='utf-8')); d=pathlib.Path('data/raw_v2/dual_board_pwm_rc_ads1115'); assert all(hashlib.sha256((d/r['file']).read_bytes()).hexdigest()==r['sha256'] for r in s2['source_file_manifest']); print('OK:', len(s2['source_file_manifest']))"
```

Include exact command outputs in your pull request description, note whether any hardware tests were run or remain `NOT_RUN`, and preserve the non-regulatory disclaimer on any new bench report or user-facing documentation.

## 5. Contact

Questions, bug reports, or replication results: **Parvaz Jamei** (`parvaz.nic@gmail.com`, ORCID [`0009-0002-9980-270X`](https://orcid.org/0009-0002-9980-270X)).
