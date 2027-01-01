# Reproducing `claimgate-esp32-s3-hil`

This guide gives clean-machine steps for offline verification, regenerating summary JSONs, compiling and flashing ESP32-S3 firmware, and running the Stage 2 / Stage 3b live campaigns.

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## 1. Offline Python Setup (No Hardware Required)

Requirements: Python `>=3.11`, Git, and a local checkout of `codontrace-genesis` pinned to commit `66fe4585e96467639553e1819cceb35d64dedbdf`.

### Clone and install

```powershell
# Clone study repository and pinned codontrace-genesis dependency
git clone https://github.com/Parvaz-Jamei/claimgate-esp32-s3-hil.git
git clone https://github.com/Parvaz-Jamei/codontrace-genesis.git
git -C codontrace-genesis checkout 66fe4585e96467639553e1819cceb35d64dedbdf

cd claimgate-esp32-s3-hil
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev,serial]"
$env:CODONTRACE_SRC = (Resolve-Path ..\codontrace-genesis\src).Path
```

Note: `pyproject.toml` includes `pytest>=8.0`, `ruff>=0.6`, and `pyyaml>=6.0` in the `dev` extra, so no separate `ruff` or `pyyaml` install is needed (unused `pandas` is not required by repository code). Alternatively, install `codontrace-genesis` directly via the optional extra in `pyproject.toml`:

```powershell
pip install -e ".[dev,serial,codontrace]"
```

On POSIX shells (`bash`/`zsh`), replace `$env:CODONTRACE_SRC = ...` with `export CODONTRACE_SRC="$(cd ../codontrace-genesis/src && pwd)"` and activate `.venv/bin/activate`.

Note on `src/hil_study/_platform.py`: when `CODONTRACE_SRC` is set, it is honored strictly and fails closed if the directory is missing. It also enforces single-root loading so `codontrace` and extracted submodules (`codontrace.swarm.transport.line_frame`, `codontrace.claimgate.zero_failure`) cannot split-brain across two checkouts.

## 2. Offline Lint, Unit Tests & Manifest Verification

Always run `ruff` from the **repository root** so first-party import discovery matches CI (`.github/workflows/ci.yml`):

```powershell
# Static lint check matching GitHub Actions CI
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

# Core offline unit, interop & release-consistency suite (matches CI)
pytest -q tests/test_dual_board_v2.py tests/test_protocol_v2.py tests/test_lineframe_interop.py tests/test_fault_free_frontier.py tests/test_release_docs_consistency.py

# Full offline pytest suite (legacy v6 30-seed test is marked strict xfail below)
pytest -q tests
```

Note on the `@pytest.mark.xfail(strict=True)` legacy test `test_pipeline_and_faults.py::test_full_30seed_sim_smoke_bundle_faults_and_figures` (excluded from fast CI, `~139 s` profiled runtime): `execute_campaign` (`13.84 s`), `build_and_audit` (`23.40 s`, `level=4` / `replicated_effect`), `heldout_faults` (`16.07 s`, `5/5` pass), and `figures` (`7.22 s`) all pass. `fault_suite` (`78.83 s`, `14/16` pass) fails on two pre-existing legacy assertions -- `stat_subthreshold_seeds` and `stat_pseudoreplication`: both expected warnings fire (`underpowered_for_declared_effect` and `pseudoreplicated_rows_do_not_carry_the_interval`), but current `codontrace-genesis` returns the stricter `grade=1` while legacy `src/hil_study/fault_suite.py` asserts `grade==3`. `src/hil_study/fault_suite.py` is kept untouched to preserve `v6` parity; `strict=True` ensures pytest exits non-zero if behavior unexpectedly flips.

### Verify release manifest, immutable raw file checksums, and locked protocols

```powershell
# Rebuild repo-root ro-crate-metadata.json and release_v7/ deterministically (defaults to including root docs and docs/)
python scripts/build_release_v7_manifest.py

# Fail-closed validator for .zenodo.json, CITATION.cff, repo-root ro-crate-metadata.json (RO-Crate 1.1), release_v7/ SHA256SUMS, and pins
python scripts/verify_release_manifest.py

# Verify Stage 2 (44 immutable files) against analysis_v2/stage2_dual_board_summary.json
python -c "import hashlib, json, pathlib; s2=json.loads(pathlib.Path('analysis_v2/stage2_dual_board_summary.json').read_text(encoding='utf-8')); d=pathlib.Path('data/raw_v2/dual_board_pwm_rc_ads1115'); bad=[r['file'] for r in s2['source_file_manifest'] if hashlib.sha256((d/r['file']).read_bytes()).hexdigest()!=r['sha256']]; assert not bad, bad; print('Stage 2 manifest verified:', len(s2['source_file_manifest']), 'files')"

# Verify Stage 3/3b raw JSONs against analysis_v3/stage3_mcpwm_summary.json
python -c "import hashlib, json, pathlib; s3=json.loads(pathlib.Path('analysis_v3/stage3_mcpwm_summary.json').read_text(encoding='utf-8')); inp=s3['inputs']; checks=[(inp['stage3_v1_file'], inp['stage3_v1_sha256']), (inp['stage3b_v2_file'], inp['stage3b_v2_sha256']), (inp['stage2_summary_file'], inp['stage2_summary_sha256']), (inp['stage2_diag_file'], inp['stage2_diag_sha256'])]; bad=[(f, hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()) for f, exp in checks if hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()!=exp]; assert not bad, bad; print('Stage 3/3b input hashes verified:', len(checks))"

# Verify locked prospective protocols (pure LF, exact SHA-256)
python -c "import hashlib, pathlib; expected={'STUDY_PLAN.md':'66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a','STUDY_PLAN_v2.md':'541457f170a683785a87f5b119a727c266fe9186a5862a7ed70b1487055a58e3','STUDY_PLAN_v2_addendum.md':'d0cd1c27b7f6f6385eece1017dad405304e84ed9994b458bdfabe69efb3ed15f'}; [print(k, 'OK' if hashlib.sha256(pathlib.Path(k).read_bytes()).hexdigest()==v else 'MISMATCH') for k,v in expected.items()]"
```

### Synthetic smoke run (no hardware)

```powershell
python -m hil_study.run_power_check --output data/sim_smoke/power_check.json
python -m hil_study.runner --mode sim --crc16 --output-dir data/sim_smoke/run_01
python -m hil_study.build_bundle --run-dir data/sim_smoke/run_01
python -m hil_study.fault_suite --bundle data/sim_smoke/run_01/claimgate_bundle.json --output data/sim_smoke/fault_suite_report.json
python -m hil_study.heldout_faults --run-dir data/sim_smoke/run_01 --output data/sim_smoke/heldout_faults_report.json
```

All synthetic smoke outputs write exclusively under `data/sim_smoke/` (`SYNTHETIC_SIM_SMOKE_ONLY`) and are never mixed into real-silicon directories.

## 3. Regenerating Summary JSONs (Offline from Committed Raw Data)

The analysis scripts take no mandatory CLI flags and read directly from `data/raw_v2/` and `data/raw_v3/`. Back up existing summary JSONs if you want byte-for-byte diffs before regenerating:

```powershell
# Regenerate Stage 2 summary (analysis_v2/stage2_dual_board_summary.json)
python scripts/analyze_stage2_dual_board.py

# Regenerate Stage 3/3b summary (analysis_v3/stage3_mcpwm_summary.json)
python scripts/analyze_stage3_mcpwm.py

# Regenerate Stage 1 HIL v2 summaries (optional)
python scripts/analyze_single_board_v2.py
python scripts/analyze_single_board_v2_r2.py
python scripts/analyze_single_board_v2_r3.py
```

Note on fail-closed raw data protection: the **campaign runner** scripts (`run_stage2_dual_board_campaign.py`, `run_stage3_mcpwm_campaign.py`, `run_stage3b_mcpwm_campaign.py`) guard every raw output path with `exists()` checks and (for Stage 3 / 3b) `open("xb")` exclusive creation so existing immutable silicon datasets cannot be overwritten accidentally.

## 4. Firmware Compilation & Flashing (`arduino-cli` + `esptool`)

Before wiring, read [docs/HARDWARE_SETUP.md](docs/HARDWARE_SETUP.md) for mandatory electrical safety limits (`ADS1115 VDD = 3.3 V` only; `GPIO26-32` and `GPIO33-37` forbidden; never join Board 1 and Board 2 `3V3` rails).

Required tool versions matching verified silicon builds:

- `arduino-cli` with `esp32:esp32` core **`2.0.17`** (`v3.x` runtime is `NOT_RUN`).
- `CodonTraceSwarm` checked out at:
  - `b1cd7dde492ac2a53a9c9bb42c33007b394e5551` (tag `0.13.0`) for Board 1 (`dual_board1`) and Stage 1 (`esp32s3_hil_v2`).
  - `50f2d860f0e40da880b49d7bb7639e069d68b219` (tag `0.14.0`) for Board 2 (`dual_board2` and `v3_dual_board2_mcpwm`).
- Verified `arduino-cli` FQBN (CH343 USB-UART verified builds use `FlashMode=dio` and `PartitionScheme=app3M_fat9M_16MB`; note `firmware/*/platformio.ini` lists `qio` / `default_16MB.csv` for PlatformIO builds):

```text
esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,FlashMode=dio,PartitionScheme=app3M_fat9M_16MB,CDCOnBoot=default
```

### Compile Board 1 (DUT, frozen Stage 2/3/3b)

```powershell
$FQBN = "esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,FlashMode=dio,PartitionScheme=app3M_fat9M_16MB,CDCOnBoot=default"
$SWARM_013 = "<path-to-CodonTraceSwarm-0.13.0>"

arduino-cli compile --fqbn $FQBN `
  --library $SWARM_013 `
  --output-dir firmware\esp32s3_hil_v2_dual_board1\build `
  firmware\esp32s3_hil_v2_dual_board1
```

### Compile Board 2 (Stage 3b `MCPWM` Guardian, `SCL=47` or camera-safe `SCL=13`)

Verified Stage 2/3/3b runs removed the OV2640 camera module and used `SCL=47` (`SDA=14`). If a camera module is mounted, override with `-DHIL_I2C_SCL_PIN=13`.

```powershell
$SWARM_014 = "<path-to-CodonTraceSwarm-0.14.0>"

# Default (OV2640 removed, SCL=47)
arduino-cli compile --fqbn $FQBN `
  --library $SWARM_014 `
  --output-dir firmware\esp32s3_hil_v3_dual_board2_mcpwm\build `
  firmware\esp32s3_hil_v3_dual_board2_mcpwm

# Camera-safe variant (OV2640 mounted, SCL=13)
arduino-cli compile --fqbn $FQBN `
  --library $SWARM_014 `
  --build-property "compiler.cpp.extra_flags=-DHIL_I2C_SCL_PIN=13" `
  --output-dir firmware\esp32s3_hil_v3_dual_board2_mcpwm\build_cam_safe `
  firmware\esp32s3_hil_v3_dual_board2_mcpwm
```

### Flash and verify with `esptool` / `arduino-cli`

Discover your local serial ports first (e.g., `Get-PnpDevice -Class Ports` on Windows or `ls /dev/ttyACM* /dev/ttyUSB*` on Linux). Example ports `COM6` (Board 1) and `COM14` (Board 2) reflect the original bench host only.

```powershell
# Upload via arduino-cli
arduino-cli upload -p <BOARD1_PORT> --fqbn $FQBN --input-dir firmware\esp32s3_hil_v2_dual_board1\build
arduino-cli upload -p <BOARD2_PORT> --fqbn $FQBN --input-dir firmware\esp32s3_hil_v3_dual_board2_mcpwm\build

# Inspect silicon identity & revision via esptool (expect ESP32-S3 QFN56 rev v0.2)
python -m esptool --chip esp32s3 --port <BOARD2_PORT> chip_id
```

Equivalent direct `esptool` flash (using the artifacts emitted by `arduino-cli compile --output-dir ...`, with `--flash_mode dio --flash_freq 80m --flash_size 16MB`). Because `app3M_fat9M_16MB` places `otadata` at `0xe000` and `ota_0` at `0x10000`, include `boot_app0.bin` from your installed `esp32:esp32` core's `tools/partitions/` directory (`arduino-cli upload` flashes `boot_app0.bin` automatically):

```powershell
$BOOT_APP0 = "<esp32-core-dir>\tools\partitions\boot_app0.bin"

python -m esptool --chip esp32s3 --port <BOARD2_PORT> --baud 460800 `
  write_flash -z --flash_mode dio --flash_freq 80m --flash_size 16MB `
  0x0 firmware\esp32s3_hil_v3_dual_board2_mcpwm\build\esp32s3_hil_v3_dual_board2_mcpwm.ino.bootloader.bin `
  0x8000 firmware\esp32s3_hil_v3_dual_board2_mcpwm\build\esp32s3_hil_v3_dual_board2_mcpwm.ino.partitions.bin `
  0xe000 $BOOT_APP0 `
  0x10000 firmware\esp32s3_hil_v3_dual_board2_mcpwm\build\esp32s3_hil_v3_dual_board2_mcpwm.ino.bin
```

## 5. Running Live Dual-Board Campaigns

The campaign runners hard-code the original bench constants and differ in their naming and Board 2 firmware assertion:

- `scripts/run_stage2_dual_board_campaign.py`: `PORT_BOARD1`, `PORT_BOARD2`, `EXPECTED_B1_MAC`, `EXPECTED_B2_MAC`, `EXPECTED_B1_FW_SHA`, `EXPECTED_B2_FW_SHA`, and `VREF_B1_MV` (asserts both Board 1 and Board 2 `firmware_sha256`).
- `scripts/run_stage3_mcpwm_campaign.py` and `scripts/run_stage3b_mcpwm_campaign.py`: `PORT_B1`, `PORT_B2`, `EXPECTED_B1_MAC`, `EXPECTED_B2_MAC`, `EXPECTED_B1_FW` (no `_SHA` suffix), and `VREF_B1_MV`. Note that Stage 3 / 3b runners define **no** `EXPECTED_B2_FW` assertion: Board 2's `firmware_sha256` is recorded verbatim from `HELLO` rather than asserted against a hard-coded constant.

To run on a different host or board pair, copy the script to a new local script (do not overwrite archived scripts or raw output directories), update your measured DMM `VREF_B1_MV`, port names, expected MACs, and firmware SHAs, and direct output to a fresh directory:

```powershell
# Stage 2 dual-board CHANGE-ISR campaign (44 files, 2,770 steps; fails if target files exist)
python scripts/run_stage2_dual_board_campaign.py

# Stage 3b dual-board MCPWM v2 campaign (504 steps + 6 CRC-16 checks; exclusive open("xb"))
python scripts/run_stage3b_mcpwm_campaign.py
```

## 6. Troubleshooting Common Pitfalls

| Symptom | Root Cause | Fix |
|---|---|---|
| PowerShell syntax error on `&&` | Windows PowerShell `5.1` does not support `&&` chaining | Use `;` or separate lines (or PowerShell `7+`). |
| `ruff` flags local imports differently from CI | Running `ruff` from a subdirectory instead of repository root breaks first-party discovery | Always invoke `ruff check --no-cache ...` from the `claimgate-esp32-s3-hil` root. |
| Timeout or garbled banner right after opening serial port | `CH343` USB-UART resets or settles after `120 ms` RTS pulse | Wait **`2.0 s`** (`BOOT_WAIT_S = 2.0`) after pulsing RTS before sending `HELLO`. |
| Unexpected `+6.35 to +6.38 mV` jump between `d=1022` and `d=1023` (`+3.28 to +3.40 mV` above ideal `1023/1024`) | `arduino-esp32 2.0.17` (`esp32-hal-ledc.c:90-94`) silently promotes `duty == 1023` to `1024` (`100%` HIGH); measured jumps are `+6.3467 mV` (`2.0039` ticks, Stage 3 v1) and `+6.3833 mV` (`2.0156` ticks, Stage 3b v2) | Reference `d=0..1022` as `d/1024` and `d=1023` as `1.0` (`1024/1024`). See [STUDY_PLAN_v2_errata.md](STUDY_PLAN_v2_errata.md). |
| `ImportError: Split-brain codontrace import detected` | Multiple `codontrace` installs on `sys.path` | Set `CODONTRACE_SRC` explicitly to a single `codontrace-genesis/src` checkout at `66fe4585`+. |
| `ESP.getChipRevision()` returns `0` while `esptool` reports `v0.2` | Core `2.0.17` truncates minor silicon revision | Expected; record both `chip_rev: 0` and `esptool rev v0.2` verbatim. |
| I2C `ADS1115` fails when OV2640 camera is attached | `GPIO47` conflicts with camera DVP `D1` | Remove OV2640 or compile with `-DHIL_I2C_SCL_PIN=13`. |
| `FileExistsError` when running Stage 3 / 3b runner | Fail-closed `open("xb")` guard protects immutable raw JSON | Do not delete archived data; write replication runs to a new filename. |
