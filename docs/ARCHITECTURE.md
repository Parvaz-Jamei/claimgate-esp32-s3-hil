# System Architecture & Licensing Boundary

This document describes the three-repository software architecture, hardware isolation boundary, no fault-mode-leakage contract, and multi-repository license split governing `claimgate-esp32-s3-hil`.

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## 1. Three-Repository Dependency Architecture

Dependency edges flow strictly **one way** (`study -> libraries`). Neither upstream library imports or references `claimgate-esp32-s3-hil`.

```mermaid
flowchart TB
    subgraph STUDY["claimgate-esp32-s3-hil (MIT)"]
        PY["src/hil_study/ + scripts/"]
        FW1["firmware/esp32s3_hil_v2_dual_board1/ (DUT)"]
        FW2["firmware/esp32s3_hil_v2_dual_board2/ & v3_mcpwm/ (Guardian)"]
        DATA["data/raw_v2/, data/raw_v3/, analysis_v2/, analysis_v3/"]
    end

    subgraph GENESIS["codontrace-genesis (AGPL-3.0-or-later)"]
        LF["codontrace.swarm.transport.line_frame"]
        ZF["codontrace.claimgate.zero_failure"]
        CG["ClaimGate Auditor, HashChainedJournal, RO-Crate 1.1"]
    end

    subgraph SWARM["CodonTraceSwarm (MIT)"]
        H1["cts/LineFrame.h & cts/LoopbackGuard.h (0.13.0 / 0.14.0)"]
        H2["cts/sensors/Ads1115.h, Ads1115Wire.h & cts/I2cBusRecovery.h (0.14.0)"]
    end

    PY -->|"CODONTRACE_SRC / optional extra @ 66fe4585"| LF
    PY -->|"shim delegation"| ZF
    PY -->|"bundle_from_hil_study"| CG
    FW1 -->|"C++11 headers @ b1cd7dd (0.13.0)"| H1
    FW2 -->|"C++11 headers @ 50f2d86 (0.14.0)"| H1
    FW2 -->|"C++11 headers @ 50f2d86 (0.14.0)"| H2
    PY -->|"writes immutable logs"| DATA
```

Note on `cts/I2cBusRecovery.h`: Stage 2 `firmware/esp32s3_hil_v2_dual_board2/esp32s3_hil_v2_dual_board2.ino` includes `<cts/I2cBusRecovery.h>` directly, whereas Stage 3/3b `firmware/esp32s3_hil_v3_dual_board2_mcpwm/esp32s3_hil_v3_dual_board2_mcpwm.ino` defines `i2c_bus_clear_um10204()` locally and does **not** include `cts/I2cBusRecovery.h`.

### Runtime Hardware Topology (Stages 2, 3, and 3b)

```text
+-----------------------------------+       USB-UART (CH343, 115200 8N1)       +-----------------------------------+
|  Host Orchestrator (Python >=3.11)| <======================================> |  Host Orchestrator (Python >=3.11)|
|  issues STEP(duty, mode) to B1    |                                          |  issues MEASURE*(expected_x100|-1)|
+-----------------+-----------------+                                          +-----------------+-----------------+
                  |                                                                              |
                  v                                                                              v
+-----------------------------------+                                          +-----------------------------------+
| Board 1 -- DUT (hil_dual_b1_v1)   |        GPIO21 --- R_prot (991 Ohm) ----->| GPIO1 (MCPWM CAP0+CAP1 / ISR)     |
| ESP32-S3 N16R8 (3V3 = 3.284 V)    |                  |                       |                                   |
| Swarm 0.13.0 @ b1cd7dd            |                  +-- R1 (10.0 kOhm) --+  | Board 2 -- Guardian               |
| Zero awareness of Board 2         |                                       |  | ESP32-S3 N16R8 (3V3 = 3.310 V)    |
+-----------------+-----------------+                                  C1 946.7| Swarm 0.14.0 @ 50f2d86            |
                  |                                                    nF to   | SDA=14, SCL=47 (or 13 cam-safe)   |
                  |                                                    GND  +--|-> ADS1115 @ 0x48 (VDD = B2 3V3)   |
                  +-------------------- Shared GND ONLY -----------------------+  ZERO access to fault_mode oracle |
                          (3V3 rails strictly ISOLATED!)                       +-----------------------------------+
```

## 2. Exact Licensing Boundary

| Repository | License | Evidence on Disk | Key Scope / Obligation |
|---|---|---|---|
| `claimgate-esp32-s3-hil` | **`MIT`** | `LICENSE`, `CITATION.cff`, `pyproject.toml` | Permissive reuse of study code, firmware sketches, analysis scripts, and documentation with copyright/license notice preserved. |
| `CodonTraceSwarm` | **`MIT`** | `LICENSE`, `README.md` (`library.properties` omits a `license=` field) | Permissive reuse of C++11 embedded headers (`cts/LineFrame.h`, `cts/LoopbackGuard.h`, `cts/sensors/Ads1115.h`, `cts/sensors/Ads1115Wire.h`, `cts/I2cBusRecovery.h`). |
| `codontrace-genesis` | **`AGPL-3.0-or-later`** | `LICENSE`, `CITATION.cff`, `README.md` | Strong copyleft (`GNU AGPL v3 or later`). Standalone use of `claimgate-esp32-s3-hil` firmware remains `MIT`, whereas distributing a combined work incorporating `codontrace-genesis` triggers `AGPL-3.0-or-later` obligations; under **AGPL-3.0 §13**, remote network source-disclosure obligations apply specifically if you *modify* the Program (or operate a modified/combined work) and users interact with it remotely over a network. |

Practical boundary & caveat: `pyproject.toml` declares `codontrace` as an optional dependency (`[project.optional-dependencies].codontrace`), keeping the `claimgate-esp32-s3-hil` source files themselves `MIT`-licensed. However, `src/hil_study/line_frame.py` and `src/hil_study/fault_free_frontier.py` import `codontrace.*` in-process at import time via `require_codontrace_module(...)` -- optional-dependency packaging in `pyproject.toml` does **not** by itself avoid copyleft obligations when both codebases are combined, distributed, or executed together in one process. *Technical summary only, not legal advice.*

## 3. Fail-Closed Platform Loading (`_platform.py`)

`src/hil_study/_platform.py` guards against stale or split-brain imports:

1. Honors `CODONTRACE_SRC` strictly when set (raises `ImportError` if missing).
2. Checks whether `sys.path` or an installed wheel/editable package provides both required modules (`codontrace.swarm.transport.line_frame` and `codontrace.claimgate.zero_failure`).
3. Verifies that the top-level `codontrace` package root matches every imported submodule root (`_ensure_same_codontrace_root`) to prevent mixing an older global install with a newer checkout.

Thin shims keep study-local code minimal:

- `src/hil_study/line_frame.py` re-exports `crc16_ccitt_false`, `format_line_frame`, and `parse_line_frame` from `codontrace.swarm.transport.line_frame` (rejects empty payloads fail-closed).
- `src/hil_study/fault_free_frontier.py` delegates statistical primitives (`cusum_two_sided`, zero-failure bounds, autocorrelation) to `codontrace.claimgate.zero_failure`, retaining only HIL-specific RC/ADS1115/PWM physics models tagged `SIM_PHYSICS_MODEL_NOT_BENCH`.

## 4. No Fault-Mode Leak Guarantee on Board 2

Board 2 acts as a **physically separate observer (same `ESP32-S3` architecture)** isolated at the board, power-rail, and protocol layers. Because both boards share the `ESP32-S3-CAM N16R8` silicon family, **common-mode silicon defects are not excluded**; heterogeneous guardian MCUs (`RP2040`/`STM32`) remain future work (`NOT_RUN`):

- **No fault-mode channel:** Neither `MEASURE` nor `MEASURE_RC_ON_CHANGE` accepts `fault_mode`. Board 2 never receives information about whether Board 1 injected `mode=0` (clean), `mode=1` (stuck low/drop), `mode=2` (stuck high/surge), or `mode=3` (2 kHz frequency glitch).
- **Blind vs. non-blind modes:** Passing `expected_x100 = -1` runs Board 2 strictly blind (waveform frequency, pulse/notch duration, and integrity checks only). Passing commanded `expected_x100 >= 0` tests non-blind expected-vs-delivered duty verification while still hiding `fault_mode`.
- **No shared drive or clock:** Board 2 configures `GPIO1` strictly read-only (`INPUT` / `MCPWM` capture; `PIN_CAPTURE_IN != 21` enforced at compile time). Only `GND` is shared; `3V3` rails remain isolated.
- **Sticky session latching:** Any detected anomaly latches `session_fault_latched = true` across subsequent clean steps until an explicit host `RESET` is issued.

## 5. `ClaimGate` Evidence & SHA-256 Contract

Every campaign artifact emitted by `build_bundle.py` / `build_bundle_v2.py` binds:

1. **Frozen protocol digest** (`STUDY_PLAN*.md` SHA-256) and **firmware image digest** (`firmware_sha256` reported by `HELLO`).
2. **Immutable raw log digests** (per-file SHA-256 in `source_file_manifest` / `SHA256SUMS` and `CRC-16/CCITT-FALSE` framing counters).
3. **Explicit status tagging** separating `BENCH_EXECUTED` silicon records from `SIM_PHYSICS_MODEL_NOT_BENCH` or `SYNTHETIC_SIM_SMOKE_ONLY` artifacts.
4. **Honest claim ceiling:** Claims remain bounded by measured unit replication (`n = 1` physical board pair gives `95.0000%` Clopper-Pearson upper bound regardless of step count -- `381.0x` looser than Stage 2 `non_blind` all-step dependent `0/1,200 = 0.2493%` [`900` faulted + `300` clean `mode=0`; faulted-only `0/900 = 0.3323%`, `285.9x`], and `507.9x` looser than Stage 1 pooled all-step dependent `0/1,600 = 0.1871%` [`1,200` faulted + `400` clean `mode=0`; faulted-only `0/1,200 = 0.2493%`, `381.0x`]) and disclosed blind zones; regulatory flags (`fda_cleared`, `ce_marked`, `iec_62304_certified`, `asme_vv40_passed`) remain blocked.
