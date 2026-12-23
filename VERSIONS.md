# Pinned Platform Versions & Verification Scope

This companion study repo (`claimgate-esp32-s3-hil`) consumes both core platform repositories as unmodified single sources of truth.

## Software & Firmware Pins

| Component | Version / Branch | Commit | Role |
|---|---|---|---|
| `CodonTraceSwarm` | `0.13.0` (tag `0.13.0`) | `b1cd7dd` | Firmware headers `cts/LoopbackGuard.h` and `cts/LineFrame.h` linked into `joint_30` (`main` @ `5e88947`, docs/pin sync only; firmware headers unchanged from `0.13.0`) |
| `codontrace-genesis` | `v0.3.0b36+` (`main`, merged) | `db149df0` | ClaimGate auditor, `HashChainedJournal`, `McuProvenance` (`codontrace.swarm.devices.esp32`), `bundle_from_hil_study`, `ro-crate-metadata.json` exporter, Zenodo multi-file draft helper (`HEAD main @ 2f385b5f`; one test-only commit ahead of `db149df0`) |
| Arduino ESP32 core (local) | `esp32:esp32 2.0.17` | — | Compiler toolchain used for `live_01` and `joint_30` (`arduino-cli`; `#if ESP_ARDUINO_VERSION_MAJOR >= 3` guards remain in source for core v3.x) |
| Zenodo DOI | `[DOI_PENDING]` | — | Not yet deposited or minted; ClaimGate remains honestly capped at Grade 4 (`replicated_effect`) |

## Silicon Revision Reporting Note

- `esptool` identifies the board as `ESP32-S3 (QFN56) revision v0.2` (`N16R8`, 16 MB Flash, 8 MB OPI PSRAM, MAC `fc:01:2c:d2:2d:98`, CH343 on `COM14`).
- Under Arduino core `esp32:esp32 2.0.17`, `ESP.getChipRevision()` returns `0` (`run_manifest.json["hello"]["chip_rev"] == 0`). Both values are recorded without alteration.

## Dataset Roles

| Directory | Role | Framing / Guard | Status |
|---|---|---|---|
| `data/raw/joint_30/` | **Primary dataset** | `CodonTraceSwarm 0.13.0` `cts::LineFrame` CRC-16 + `cts::LoopbackGuard` (`850..1150 Hz`) | Verified (25,920 steps, 0 faults, 0 CRC errors) |
| `data/raw/live_01/` | **Overhead comparison baseline** | Unframed raw JSONL (CRC-off) | Verified (25,920 steps, 0 faults) |
| `data/raw/joint_selftest_01/`, `joint_wdt_01/`, `joint_fault_*` | Joint silicon verification | CRC-16 + `LoopbackGuard` | Preserved frozen |
| `data/raw/selftest_01/`, `wdt_01/`, `hw_fault_*`, `swarm_bench_01211.json` | Baseline silicon verification | Raw JSONL / `0.12.11` bench | Preserved frozen |

`STUDY_PLAN.md` remains frozen at `preregistration_digest = 66b769321127cf8753b3049a5d385a706dff79017a885651948045fe9202247a`.

### Generality Stress & Heap Probe Note

- `analysis/generality_s3_stress_result.json` records `pass: false` solely because `misc.heap_delta` is `-1672` bytes; `lineframe.roundtrips_ok` is `10000/10000` with `heap_delta: 0`, `errors_injected == errors_rejected == 1000`, all three `gpio_sweep` domains pass, `millis32_wrap_ok: true`, and `clock_rollback_latch: true`.
- `analysis/generality_heap_probe.json` isolates that `-1672 B` drop to a one-time lazy ESP32 `newlib _reent/_Balloc` allocation on the first extreme-exponent `std::strtod` input (`first_1e400_alone: -1672`, `second_1e400_alone: 0`, `no_extreme_exp: 0`, `pass1: -1672`, `pass2: 0`, `pass2_cmd_ok: 100`, `pass2_cmd_rejected: 100`).

## Explicitly `NOT_RUN` Scope

- Arduino-ESP32 core `v3.x` compile/flash/on-silicon verification (only `2.0.17` is installed locally).
- Analog DAC output, RC filtering, or `analogRead()` PWM measurement (ESP32-S3 has no internal DAC; bare jumper `GPIO21 -> GPIO1` only).
- Physical sensors, infusion pumps, wet-lab or clinical glucose–insulin data.
- Multi-board replication (single `ESP32-S3 CAM N16R8` unit tested).
- Wi-Fi, TLS, or MQTT broker transport (`CodonTraceSwarm` `Device::begin()` requires `wifi = true` in the `0.12.11` bench harness, but Wi-Fi radio stayed off).
- Regulatory clearance or certification (`fda_cleared`, `ce_marked`, `iec_62304_certified`, `asme_vv40_passed` are blocked).
- Live Zenodo upload and DOI minting (`package_zenodo.py` is dry-run only).
