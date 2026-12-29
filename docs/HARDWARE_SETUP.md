# Hardware Setup, Wiring Tables & Electrical Safety

This document records the exact physical wiring, multimeter metrology, pin constraints, and electrical safety rules verified across Stages 1, 2, 3, and 3b.

> **Non-Regulatory Disclaimer:** Engineering methodology research only -- NOT clinical validation, FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.

## 1. Mandatory Electrical Safety Rules

Violating these rules risks permanently destroying the `ADS1115`, corrupting ESP32-S3 flash/PSRAM, or causing ground/rail contention between USB hosts:

1. **`ADS1115 VDD = 3.3 V` ONLY (from Board 2 `3V3`) -- NEVER `5 V`:** Per Texas Instruments `ADS1115` datasheet **`SBAS444`**, the absolute maximum rating on analog inputs `AIN0..AIN3` is **`GND - 0.3 V` to `VDD + 0.3 V`**. At `VDD = 3.3 V`, analog inputs must never exceed `3.6 V`; driving `AIN0` from a `5 V` source or powering `ADS1115` at `5 V` while interfacing I2C pull-ups to a `3.3 V` ESP32-S3 violates absolute maximum ratings and risks forward-biasing internal ESD clamp diodes or damaging GPIO pads.
2. **NEVER join `3V3` (or `5V`) rails between Board 1 and Board 2:** Connect **common `GND` ONLY**. Each board is powered independently via its own USB-UART (`CH343`) supply so dual-board failure isolation is preserved without regulator back-feeding.
3. **NEVER use `GPIO26-32` or `GPIO33-37` on ESP32-S3 `N16R8` (Octal Flash / Octal PSRAM):** Per the Espressif ESP32-S3 technical documentation, `GPIO26-32` connect internally to the SPI0/SPI1 flash/PSRAM bus, and `GPIO33-37` (Octal flash/PSRAM bus; `GPIO35-37` wired internally on `N16R8` Quad-flash/Octal-PSRAM) are reserved (`SPIIO4-SPIIO7`, `SPIDQS`). Some dev boards break these pins out physically on headers, but attaching external wires causes boot failure or memory corruption. Board 2 firmware enforces this with compile-time `#error` checks.
4. **NEVER collide with UART0 (`GPIO43/44`) or native USB (`GPIO19/20`), and NEVER drive `GPIO21` from Board 2:** Board 2 must remain strictly read-only on `GPIO1` and I2C.
5. **OV2640 camera pin conflict (`GPIO47` vs `GPIO13`):** On `ESP32-S3-CAM N16R8` modules, `GPIO47` is commonly wired to OV2640 camera `DVP D1`. Verified Stages 2, 3, and 3b **removed the OV2640 camera module** and used `SCL = GPIO47`. If you keep a camera module attached, compile Board 2 with **`-DHIL_I2C_SCL_PIN=13`** (camera-safe variant).

## 2. Verified Wiring Tables

### Stage 1 (`v6` bare-wire & HIL v2 `single_board_pwm`, Rounds 1-3)

Single `ESP32-S3-CAM N16R8` board (`fc:01:2c:d2:2d:98`, Wi-Fi disabled, no `ADS1115`, no RC filter):

| From | To | Series Element | Notes |
|---|---|---|---|
| `GPIO21` (LEDC PWM out, `1 kHz` / `2 kHz` glitch, 10-bit) | `GPIO1` (`INPUT_PULLDOWN`, `CHANGE`-ISR) | `v6`: bare jumper; `HIL v2 R1-R3`: `R_prot` (`1 kOhm` nominal; DMM pending for Stage 1) | `analog_path_enabled = false`, `analog_status = "disabled"` |

### Stage 2 (`pwm_rc_ads1115`) and Stage 3 / 3b (`MCPWM 80 MHz`)

**Zero rewiring is required between Stage 2 and Stage 3 / 3b** -- only Board 2's firmware changes (`hil_dual_b2_v1` -> `hil_dual_b2_mcpwm_v2`). Both boards are `ESP32-S3-CAM N16R8` (OV2640 removed). Relative to Stage 1, the two physical boards swapped roles:

| Signal / Net | Board 1 (DUT, `fc:01:2c:d2:08:44`) | Passive / External Component | Board 2 (Guardian, `fc:01:2c:d2:2d:98`) / `ADS1115` | Notes |
|---|---|---|---|---|
| Common ground | `GND` | Direct jumper | `GND` (Board 2) & `ADS1115 GND` | **Shared `GND` only** |
| Power isolation | `3V3` (unconnected to B2) | -- | `ADS1115 VDD` <- **Board 2 `3V3`** | **Never tie B1 `3V3` to B2 `3V3` or `5V`** |
| Digital capture path | `GPIO21` (LEDC PWM out) | `R_prot = 991 Ohm` (series) | Board 2 `GPIO1` (Stage 2: `CHANGE`-ISR; Stage 3/3b: `MCPWM CAP0+CAP1`) | Read-only capture input |
| Analog RC filter path | `GPIO21` (LEDC PWM out) | `R1 = 10.0 kOhm` (series) to node `A0`; `C1 = 946.7 nF` (`105J100` film) from `A0` to `GND` | `ADS1115 AIN0` (`A0`) | Nominal `tau = R1*C1 = 9.467 ms`, `f_c = 16.8115 Hz` |
| `ADS1115` address & unused inputs | -- | Tied to `GND` | `ADDR -> GND` (`0x48`), `A1`, `A2`, `A3 -> GND` | Single-ended `AIN0-GND`, cfg `0xC3E3` (`±4.096 V`, `860 SPS`) |
| I2C `SDA` | -- | Breakout pull-up (`3.3 V`) | Board 2 `GPIO14` <-> `ADS1115 SDA` | `400 kHz` I2C clock |
| I2C `SCL` | -- | Breakout pull-up (`3.3 V`) | Board 2 **`GPIO47`** (OV2640 removed) or **`GPIO13`** (camera-safe) <-> `ADS1115 SCL` | Stage 2/3/3b verified on `GPIO47` |

Serial ports on the original Windows bench host were `COM6` (Board 1) and `COM14` (Board 2) at `115200 8N1` (`CH343` USB-UART); always discover your own host port names locally.

## 3. Exact Multimeter (DMM) Measurements & Derived RC Constants

Values below are copied verbatim from `analysis_v2/stage2_dual_board_summary.json` (`hardware_identity.dmm_metrology` and `followup_dmm_check_2026_12_28`):

| Quantity | Measured Value | Condition / Note |
|---|---:|---|
| `R1` | `10.0 kOhm` | `5%` tolerance spec; 3.5-digit DMM had no finer decimal digit on the `20 kOhm` range |
| `R_prot` | `991 Ohm` | `5%` tolerance spec |
| `C1` | `946.7 nF` (`0.9467 uF`) | Film capacitor `105J100` |
| `V_3V3_B1` (pre-assembly) | `3.284 V` | Recorded `2026-12-28T21:01:56Z`; used as `VREF_B1_MV = 3284` |
| `V_5V_B1` (pre-assembly) | `4.970 V` | Recorded `2026-12-28T21:01:56Z` |
| `V_3V3_B2` (pre-assembly & follow-up) | `3.310 V` | Unchanged between pre-assembly and follow-up |
| `V_5V_B2` (pre-assembly) | `5.030 V` | Recorded `2026-12-28T21:01:56Z` |
| `V_3V3_B1` (follow-up, PWM inactive) | `3.291 V` | `+7 mV` vs pre-assembly `3.284 V` (`2026-12-28`) |
| `GND_B1 - GND_B2` (follow-up, PWM inactive) | `1.0 mV` | Polarity caveat `(if + = B1, - = B2)`: accounts for `+1.0 mV` of the `d=0` `+1.177 mV` offset, leaving `+0.177 mV` inside TI `SBAS444` `±0.375 mV` max offset |
| Active `GPIO21` & `A0` at `d = 1023` | `NOT_MEASURED` | Awaits active DMM and oscilloscope capture |

Derived passive network constants:

- Nominal unloaded time constant: `tau = R1 * C1 = 9.467 ms` (`5 * tau = 47.335 ms`, `f_c = 16.8115 Hz`).
- Loaded effective time constant (accounting for TI `SBAS444` single-ended `Z_in_SE = Z_CM || Z_DIFF = 6 MOhm || 15 MOhm ≈ 4.286 MOhm` typical at `±4.096 V` PGA): `tau_eff = 9.445 ms` (`0.2328%` divider drop, `~7.64 mV` at `3.284 V`).
- Typical `3.5`-digit DMM accuracy envelope on `20 V` range (`±(0.8% + 2 digits)`): `±46.33 mV` at `3.291 V`, comparable to (marginally exceeded by `0.10 mV` by) the `-46.43 mV` inactive-rail-referenced endpoint deficit (note: locked [STUDY_PLAN_v2_errata.md](../STUDY_PLAN_v2_errata.md) uses looser phrasing and remains untouched).

## 4. `MCPWM_UNIT_0` Pin Routing (Stage 3 / 3b, Zero Rewiring)

In `firmware/esp32s3_hil_v3_dual_board2_mcpwm/`, the ESP32-S3 GPIO Matrix routes the same physical `GPIO1` simultaneously to two independent hardware capture channels clocked from `80 MHz APB_CLK` (`12.5 ns/tick`, 32-bit wrap `53.687 s`):

- `MCPWM_CAP_0` (`PWM0_CAP0_IN_IDX = 166`, `MCPWM_POS_EDGE`, prescale `1`) -- rising edges.
- `MCPWM_CAP_1` (`PWM0_CAP1_IN_IDX = 167`, `MCPWM_NEG_EDGE`, prescale `1`) -- falling edges.

Stage 3b v2 (`hil_dual_b2_mcpwm_v2`) stores timestamps in per-channel buffers (`MAX_CAP_PER_CH = 128`) and merges them chronologically with wraparound-safe signed 32-bit modular arithmetic (`tick_after`), eliminating the Stage 3 v1 `CAP0`-before-`CAP1` ISR dispatch inversion on sub-`2 us` LOW notches.

## 5. References

- Espressif Systems, *ESP32-S3 Series Datasheet* (Octal SPI flash/PSRAM pin reservations: `GPIO26-32`, `GPIO33-37`).
- Texas Instruments, *ADS111x Ultra-Small, Low-Power, I2C-Compatible, 860-SPS, 16-Bit ADCs with Internal Reference, Oscillator, and Programmable Comparator*, datasheet **`SBAS444`** (`https://www.ti.com/lit/ds/symlink/ads1115.pdf`; absolute max input `GND - 0.3 V` to `VDD + 0.3 V`; `Z_CM = 6 MOhm`, `Z_DIFF = 15 MOhm` typical at `±4.096 V` PGA; offset `±1 LSB` typ / `±3 LSB = ±0.375 mV` max).
- NXP Semiconductors, *UM10204 I2C-bus specification and user manual*, Section `3.1.16` (9-clock bus clear, `SCL` low before `SDA` low).
