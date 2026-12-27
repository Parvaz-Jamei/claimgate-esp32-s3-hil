// SPDX-License-Identifier: MIT
// Author: parvaz-jamie
// Dual-Board ESP32-S3 HIL v2 — Board 2 (Independent Guardian / Verifier).
//
// Engineering inspiration only — NOT clinical validation, FDA/CE clearance,
// IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.
//
// Design references:
// - Bequette, B. W. (2014). Fault Detection and Safety in Closed-Loop Artificial
//   Pancreas Systems. J. Diabetes Sci. Technol. 8(6):1204-1214.
//   DOI: 10.1177/1932296814543661, PMID: 25304728.
// - Texas Instruments ADS1115 Datasheet (SBAS444):
//   https://www.ti.com/lit/ds/symlink/ads1115.pdf
//   (ADDR->GND=0x48, f_MOD~250 kHz, Z_CM~6 Mohm typ at +/-4.096 V PGA,
//    860 SPS max, abs max analog input GND-0.3 V to VDD+0.3 V = 3.6 V @ 3.3 V).
// - Espressif ESP32-S3 Series Datasheet: internal weak pull-down ~45 kohm,
//   VIH = 0.75 * VDD (2.475 V @ 3.3 V), GPIO33-37 reserved for Octal SPI PSRAM.
//
// Hardware contract (ESP32-S3 CAM N16R8, 16 MB QIO flash, 8 MB OPI PSRAM):
// - Independent USB power rail; ONLY GND shared with Board 1 (Controller DUT).
// - ADS1115 VDD powered strictly from Board 2 3.3V (NEVER 5V).
// - Drives NO PWM (GPIO21 untouched).
// - Monitors BOTH physical paths simultaneously:
//     1. Digital edge capture on GPIO1 (INPUT_PULLDOWN, via R_prot=1 kohm) to
//        catch 2 kHz mode=3 frequency glitches removed by the RC low-pass filter.
//     2. ADS1115 16-bit I2C ADC (0x48, 0xC3E3 = AIN0-GND +/-4.096 V single-shot
//        860 SPS, 8-sample average ~9.30 ms) reading V_FILT after R1=10k (1%) +
//        C1=1 uF (tau=10 ms, f_c=15.92 Hz, 5*tau=50 ms, ripple ~82.48 mVpp).
// - ZERO oracle leakage: MEASURE NEVER receives fault_mode!
// - Zero Wi-Fi, zero heap allocation in loop(), static buffers only.
//
// Integrates CodonTraceSwarm 0.13.0 (b1cd7dd):
// - cts/LoopbackGuard.h: session-wide safety latch + per-step frequency guard.
// - cts/LineFrame.h: optional CRC-16/CCITT-FALSE serial framing (<payload>*<XXXX>\n).

#include <Arduino.h>
#include <CodonTraceSwarm.h>
#include <Wire.h>
#include <cts/LineFrame.h>
#include <cts/LoopbackGuard.h>
#include <driver/gpio.h>
#include <esp_system.h>
#include <esp_task_wdt.h>
#include <esp_timer.h>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#if ESP_ARDUINO_VERSION_MAJOR >= 3
#include <esp_app_desc.h>
#include <esp_mac.h>
#else
#include <esp_ota_ops.h>
#endif

#ifndef HIL_CAPTURE_IN_PIN
#define HIL_CAPTURE_IN_PIN 1
#endif
#ifndef HIL_I2C_SDA_PIN
#define HIL_I2C_SDA_PIN 14
#endif
#ifndef HIL_I2C_SCL_PIN
#define HIL_I2C_SCL_PIN 47
#endif
#ifndef HIL_ADS1115_ADDR
#define HIL_ADS1115_ADDR 0x48
#endif
#ifndef HIL_ADS1115_SAMPLES
#define HIL_ADS1115_SAMPLES 8
#endif

// Camera pin warning on default ESP32-S3-CAM N16R8 / ESP32S3_EYE pinout.
#if (HIL_I2C_SCL_PIN == 47) || (HIL_I2C_SDA_PIN == 47)
#pragma message("WARNING: GPIO47 is often wired to OV2640 camera DVP D1 on ESP32-S3-CAM N16R8 / ESP32S3_EYE boards; override with -DHIL_I2C_SCL_PIN=13 if a camera module is mounted.")
#endif

// Forbidden pin & config compile-time guards.
#if ((HIL_I2C_SDA_PIN >= 33) && (HIL_I2C_SDA_PIN <= 37)) || \
    ((HIL_I2C_SCL_PIN >= 33) && (HIL_I2C_SCL_PIN <= 37)) || \
    ((HIL_CAPTURE_IN_PIN >= 33) && (HIL_CAPTURE_IN_PIN <= 37))
#error "Guardian pins must NEVER use GPIO33-37 (reserved for Octal SPI PSRAM on ESP32-S3R8)."
#endif
#if (HIL_I2C_SDA_PIN < 0) || (HIL_I2C_SDA_PIN > 48) || \
    (HIL_I2C_SCL_PIN < 0) || (HIL_I2C_SCL_PIN > 48) || \
    (HIL_CAPTURE_IN_PIN < 0) || (HIL_CAPTURE_IN_PIN > 48)
#error "Guardian pins out of valid ESP32-S3 GPIO range [0, 48]."
#endif
#if ((HIL_I2C_SDA_PIN >= 26) && (HIL_I2C_SDA_PIN <= 32)) || \
    ((HIL_I2C_SCL_PIN >= 26) && (HIL_I2C_SCL_PIN <= 32)) || \
    ((HIL_CAPTURE_IN_PIN >= 26) && (HIL_CAPTURE_IN_PIN <= 32))
#error "Guardian pins must NEVER use GPIO26-32 (SPI flash/PSRAM bus)."
#endif
#if (HIL_I2C_SDA_PIN == 43) || (HIL_I2C_SDA_PIN == 44) || \
    (HIL_I2C_SCL_PIN == 43) || (HIL_I2C_SCL_PIN == 44) || \
    (HIL_CAPTURE_IN_PIN == 43) || (HIL_CAPTURE_IN_PIN == 44) || \
    (HIL_I2C_SDA_PIN == 19) || (HIL_I2C_SDA_PIN == 20) || \
    (HIL_I2C_SCL_PIN == 19) || (HIL_I2C_SCL_PIN == 20) || \
    (HIL_CAPTURE_IN_PIN == 19) || (HIL_CAPTURE_IN_PIN == 20)
#error "Guardian pins must NEVER collide with UART0 (43/44) or native USB (19/20)."
#endif
#if (HIL_I2C_SDA_PIN == HIL_I2C_SCL_PIN) || \
    (HIL_I2C_SDA_PIN == HIL_CAPTURE_IN_PIN) || (HIL_I2C_SCL_PIN == HIL_CAPTURE_IN_PIN) || \
    (HIL_I2C_SDA_PIN == 21) || (HIL_I2C_SCL_PIN == 21) || (HIL_CAPTURE_IN_PIN == 21)
#error "Guardian SDA, SCL, and capture pins must be distinct and must not touch GPIO21 (Board 1 PWM)."
#endif
#if (HIL_ADS1115_SAMPLES < 1) || (HIL_ADS1115_SAMPLES > 64)
#error "HIL_ADS1115_SAMPLES must be in [1, 64]."
#endif
#if (HIL_ADS1115_ADDR < 0x48) || (HIL_ADS1115_ADDR > 0x4B)
#error "HIL_ADS1115_ADDR must be one of 0x48, 0x49, 0x4A, 0x4B (TI SBAS444)."
#endif

namespace {

constexpr const char *FW_SCHEMA_VERSION = "hil_dual_b2_v1";
constexpr const char *BOARD_ROLE = "guardian_board2";
constexpr const char *SWARM_LIB_VERSION = "0.13.0";
constexpr const char *SWARM_LIB_COMMIT = "b1cd7dd";

constexpr int PIN_CAPTURE_IN = HIL_CAPTURE_IN_PIN;
constexpr uint32_t PWM_MAX_DUTY = 1023u;
constexpr uint32_t RAIL_MARGIN = 5u;
constexpr double U_MAX_MU_MIN = 120.0;

constexpr uint32_t CAPTURE_WINDOW_US = 10000u;  // 10 periods at 1 kHz
constexpr uint32_t NEAR_RAIL_VOTES = 17u;
constexpr uint32_t NEAR_RAIL_SAMPLE_SPACING_US = 577u;  // coprime to 1000 us (1 kHz)
constexpr uint32_t GUARD_MIN_FREQ_HZ = 850u;
constexpr uint32_t GUARD_MAX_FREQ_HZ = 1150u;
// Exact continuous period bounds: 1e6/1150 = 869.5652 us, 1e6/850 = 1176.4706 us.
constexpr double PERIOD_MIN_US = 1000000.0 / 1150.0;
constexpr double PERIOD_MAX_US = 1000000.0 / 850.0;

// TI ADS1115 (SBAS444) constants: 0xC3E3 = OS=1, AIN0-GND, +/-4.096 V PGA, single-shot, 860 SPS.
constexpr uint8_t ADS1115_REG_CONVERSION = 0x00u;
constexpr uint8_t ADS1115_REG_CONFIG = 0x01u;
constexpr uint16_t ADS1115_CFG_AIN0_4096_860SPS = 0xC3E3u;
constexpr double ADS1115_LSB_V = 0.000125;  // 0.125 mV/LSB
constexpr uint32_t ADS1115_CONV_TIMEOUT_US = 5000u;  // >4x nominal 1.163 ms conversion
constexpr uint32_t I2C_CLOCK_HZ = 400000u;
constexpr uint16_t I2C_TIMEOUT_MS = 50u;
constexpr uint32_t I2C_RECOVER_HALF_PERIOD_US = 5u;  // ~100 kHz standard-mode bus-clear clock
constexpr uint8_t I2C_RECOVER_MAX_PULSES = 9u;       // NXP UM10204 sec 3.1.16
constexpr uint32_t I2C_RECOVER_COOLDOWN_US = 500000u;  // rate-limit runtime recovery
// TI ADS1115 SBAS444 abs max input rating @ VDD=3.3 V: VDD + 0.3 V = 3.60 V.
constexpr double ADS1115_ABS_MAX_V = 3.60;
constexpr double ADS1115_ABS_MIN_V = -0.05;
// Blind-mode mid-scale voltage window detecting open/disconnected digital capture wire.
constexpr double BLIND_MIDSCALE_MARGIN_V = 0.30;

// Configurable Guardian parameters (persist across RESET; restored by CFG RESET).
constexpr uint32_t DEFAULT_ANALOG_SETTLE_US = 50000u;  // 5 * 10 ms RC filter default
constexpr uint32_t MIN_ANALOG_SETTLE_US = 2000u;
constexpr uint32_t MAX_ANALOG_SETTLE_US = 500000u;
constexpr double DEFAULT_DUTY_TOL_PCT = 5.0;
constexpr double DEFAULT_CH_DISAGREE_PCT = 5.0;
constexpr long DEFAULT_VREF_MV = 3300L;
constexpr long MIN_VREF_MV = 3000L;
constexpr long MAX_VREF_MV = 3600L;  // Matches TI ADS1115 VDD+0.3 V safety ceiling @ 3.3 V

// Independent physical fault bitmask (zero oracle fault_mode bits).
constexpr uint32_t FAULT_NO_EDGES = 0x01u;
constexpr uint32_t FAULT_DUTY_MISMATCH = 0x02u;
constexpr uint32_t FAULT_FREQ_DRIFT = 0x04u;
constexpr uint32_t FAULT_CHANNEL_DISAGREE = 0x08u;
constexpr uint32_t FAULT_RAIL_MISMATCH = 0x10u;
constexpr uint32_t FAULT_ANALOG_NOT_READY = 0x20u;
constexpr uint32_t FAULT_ANALOG_OVERRANGE = 0x40u;

// Edge-capture ISR state (IRAM-safe fixed-width types).
portMUX_TYPE g_cap_mux = portMUX_INITIALIZER_UNLOCKED;
volatile bool g_cap_active = false;
volatile bool g_seen_rise = false;
volatile bool g_high_open = false;
volatile int64_t g_last_rise_us = 0;
volatile uint32_t g_edge_count = 0;
volatile uint32_t g_high_count = 0;
volatile uint32_t g_period_count = 0;
volatile uint64_t g_high_sum_us = 0;
volatile uint64_t g_period_sum_us = 0;
volatile uint32_t g_min_period_us = UINT32_MAX;
volatile uint32_t g_max_period_us = 0u;
int64_t g_last_i2c_recover_us = -static_cast<int64_t>(I2C_RECOVER_COOLDOWN_US);

// Active Guardian configuration & safety latch.
uint32_t g_analog_settle_us = DEFAULT_ANALOG_SETTLE_US;
double g_duty_tol_pct = DEFAULT_DUTY_TOL_PCT;
double g_ch_disagree_pct = DEFAULT_CH_DISAGREE_PCT;
long g_vref_mv = DEFAULT_VREF_MV;
bool g_session_fault_latched = false;

cts::LoopbackConfig make_loopback_cfg() {
  cts::LoopbackConfig cfg;
  cfg.minFreqHz = GUARD_MIN_FREQ_HZ;
  cfg.maxFreqHz = GUARD_MAX_FREQ_HZ;
  cfg.stuckTimeoutUs = CAPTURE_WINDOW_US;
  cfg.settleUs = 2000u;
  cfg.maxDriftCount = 0u;
  cfg.expectedTransitions = 2u;
  return cfg;
}

cts::LoopbackGuard g_session_guard(make_loopback_cfg());

// Static zero-heap UART buffers and CodonTraceSwarm LineFrame decoder.
constexpr size_t LINE_BUF_CAP = 256u;
constexpr size_t RESP_BUF_CAP = 1280u;
constexpr size_t FRAMED_BUF_CAP = RESP_BUF_CAP + 16u;
char g_line[LINE_BUF_CAP];
size_t g_line_len = 0u;
bool g_line_overflow = false;
char g_resp[RESP_BUF_CAP];
char g_framed[FRAMED_BUF_CAP];
bool g_crc16_mode = false;
bool g_reported_frame_err = false;
cts::LineFrameDecoder<LINE_BUF_CAP> g_frame_dec;

void IRAM_ATTR on_capture_edge() {
  portENTER_CRITICAL_ISR(&g_cap_mux);
  if (!g_cap_active) {
    portEXIT_CRITICAL_ISR(&g_cap_mux);
    return;
  }
  const int64_t now_us = esp_timer_get_time();
  const int level = gpio_get_level(static_cast<gpio_num_t>(PIN_CAPTURE_IN));
  ++g_edge_count;
  if (level == 1) {
    if (g_seen_rise && now_us > g_last_rise_us) {
      const uint64_t dt64 = static_cast<uint64_t>(now_us - g_last_rise_us);
      const uint32_t dt = (dt64 > static_cast<uint64_t>(UINT32_MAX))
                              ? UINT32_MAX
                              : static_cast<uint32_t>(dt64);
      g_period_sum_us += dt64;
      ++g_period_count;
      if (dt < g_min_period_us) {
        g_min_period_us = dt;
      }
      if (dt > g_max_period_us) {
        g_max_period_us = dt;
      }
    }
    g_last_rise_us = now_us;
    g_seen_rise = true;
    g_high_open = true;
  } else {
    if (g_high_open && now_us >= g_last_rise_us) {
      g_high_sum_us += static_cast<uint64_t>(now_us - g_last_rise_us);
      ++g_high_count;
      g_high_open = false;
    }
  }
  portEXIT_CRITICAL_ISR(&g_cap_mux);
}

void delay_us_split(uint32_t total_us) {
  const uint32_t ms = total_us / 1000u;
  const uint32_t sub_us = total_us % 1000u;
  if (ms > 0u) {
    delay(ms);
  }
  if (sub_us > 0u) {
    delayMicroseconds(sub_us);
  }
}

struct AnalogReadStatus {
  bool ready;
  int32_t raw_code;
  double voltage_v;
  const char *status;
};

const char *ads1115_write_reg_u16(uint8_t reg, uint16_t val) {
  Wire.beginTransmission(static_cast<uint8_t>(HIL_ADS1115_ADDR));
  Wire.write(reg);
  Wire.write(static_cast<uint8_t>((val >> 8) & 0xFFu));
  Wire.write(static_cast<uint8_t>(val & 0xFFu));
  const uint8_t rc = Wire.endTransmission(true);
  if (rc == 0u) {
    return nullptr;
  }
  return (rc == 5u) ? "i2c_timeout" : "i2c_nack";
}

const char *ads1115_read_reg_u16(uint8_t reg, uint16_t *out_val) {
  Wire.beginTransmission(static_cast<uint8_t>(HIL_ADS1115_ADDR));
  Wire.write(reg);
  const uint8_t rc = Wire.endTransmission(true);
  if (rc != 0u) {
    return (rc == 5u) ? "i2c_timeout" : "i2c_nack";
  }
  const size_t got = Wire.requestFrom(static_cast<uint8_t>(HIL_ADS1115_ADDR),
                                      static_cast<size_t>(2u),
                                      true);
  if (got != 2u || Wire.available() < 2) {
    while (Wire.available() > 0) {
      (void)Wire.read();
    }
    return "i2c_short_read";
  }
  const uint8_t hi = static_cast<uint8_t>(Wire.read());
  const uint8_t lo = static_cast<uint8_t>(Wire.read());
  *out_val = static_cast<uint16_t>((static_cast<uint16_t>(hi) << 8) | static_cast<uint16_t>(lo));
  return nullptr;
}

void i2c_bus_recover(bool force_stop_if_released) {
  // NXP UM10204 sec 3.1.16 bus clear: open-drain up to 9 SCL pulses + STOP,
  // touching strictly HIL_I2C_SDA_PIN and HIL_I2C_SCL_PIN (never GPIO33-37).
  pinMode(HIL_I2C_SDA_PIN, INPUT_PULLUP);
  pinMode(HIL_I2C_SCL_PIN, INPUT_PULLUP);
  delayMicroseconds(I2C_RECOVER_HALF_PERIOD_US);

  if (digitalRead(HIL_I2C_SCL_PIN) == LOW) {
    // SCL held LOW externally; leave both pins released without contention.
    return;
  }

  const bool sda_stuck = (digitalRead(HIL_I2C_SDA_PIN) == LOW);
  if (sda_stuck) {
    for (uint8_t i = 0u; i < I2C_RECOVER_MAX_PULSES; ++i) {
      // Open-drain emulation: drive LOW only, never push-pull HIGH.
      digitalWrite(HIL_I2C_SCL_PIN, LOW);
      pinMode(HIL_I2C_SCL_PIN, OUTPUT);
      delayMicroseconds(I2C_RECOVER_HALF_PERIOD_US);
      pinMode(HIL_I2C_SCL_PIN, INPUT_PULLUP);
      delayMicroseconds(I2C_RECOVER_HALF_PERIOD_US);
      if (digitalRead(HIL_I2C_SDA_PIN) == HIGH) {
        break;
      }
    }
  }

  if (sda_stuck || force_stop_if_released) {
    // Manual I2C STOP: SDA LOW -> SCL HIGH -> SDA HIGH.
    digitalWrite(HIL_I2C_SDA_PIN, LOW);
    pinMode(HIL_I2C_SDA_PIN, OUTPUT);
    delayMicroseconds(I2C_RECOVER_HALF_PERIOD_US);
    pinMode(HIL_I2C_SCL_PIN, INPUT_PULLUP);
    delayMicroseconds(I2C_RECOVER_HALF_PERIOD_US);
    pinMode(HIL_I2C_SDA_PIN, INPUT_PULLUP);
    delayMicroseconds(I2C_RECOVER_HALF_PERIOD_US);
  }
}

void i2c_try_recover_after_error() {
  const int64_t now_us = esp_timer_get_time();
  if (now_us - g_last_i2c_recover_us < static_cast<int64_t>(I2C_RECOVER_COOLDOWN_US)) {
    return;
  }
  g_last_i2c_recover_us = now_us;
  Wire.end();
  i2c_bus_recover(true);
  Wire.setTimeOut(I2C_TIMEOUT_MS);
  Wire.begin(HIL_I2C_SDA_PIN, HIL_I2C_SCL_PIN, I2C_CLOCK_HZ);
}

AnalogReadStatus analog_adc_read_ads1115() {
  AnalogReadStatus st = {false, 0, 0.0, "i2c_nack"};
  int64_t code_sum = 0;
  bool read_ok = true;
  for (int i = 0; i < HIL_ADS1115_SAMPLES; ++i) {
    const char *err = ads1115_write_reg_u16(ADS1115_REG_CONFIG, ADS1115_CFG_AIN0_4096_860SPS);
    if (err != nullptr) {
      st.status = err;
      read_ok = false;
      break;
    }
    const int64_t t_start = esp_timer_get_time();
    bool conv_done = false;
    while (static_cast<uint64_t>(esp_timer_get_time() - t_start) < ADS1115_CONV_TIMEOUT_US) {
      delayMicroseconds(200);
      uint16_t cfg = 0u;
      err = ads1115_read_reg_u16(ADS1115_REG_CONFIG, &cfg);
      if (err != nullptr) {
        st.status = err;
        read_ok = false;
        break;
      }
      if ((cfg & 0x8000u) != 0u) {
        conv_done = true;
        break;
      }
    }
    if (!read_ok) {
      break;
    }
    if (!conv_done) {
      st.status = "i2c_timeout";
      read_ok = false;
      break;
    }
    uint16_t raw_u16 = 0u;
    err = ads1115_read_reg_u16(ADS1115_REG_CONVERSION, &raw_u16);
    if (err != nullptr) {
      st.status = err;
      read_ok = false;
      break;
    }
    code_sum += static_cast<int64_t>(static_cast<int16_t>(raw_u16));
  }
  if (!read_ok) {
    i2c_try_recover_after_error();
    return st;
  }
  const double avg_code = static_cast<double>(code_sum) / static_cast<double>(HIL_ADS1115_SAMPLES);
  st.ready = true;
  st.raw_code = static_cast<int32_t>(std::lround(avg_code));
  st.voltage_v = avg_code * ADS1115_LSB_V;
  st.status = "ok";
  return st;
}

struct CaptureResult {
  uint32_t edges;
  uint32_t periods;
  uint64_t period_sum_us;
  uint32_t period_min_us;
  uint32_t period_max_us;
  uint64_t window_us;
  uint64_t end_us;
  double period_us;
  double freq_hz;
  double duty_pct;
  int level_vote;
};

CaptureResult capture_pwm_window() {
  portENTER_CRITICAL(&g_cap_mux);
  g_seen_rise = false;
  g_high_open = false;
  g_last_rise_us = 0;
  g_edge_count = 0u;
  g_high_count = 0u;
  g_period_count = 0u;
  g_high_sum_us = 0ULL;
  g_period_sum_us = 0ULL;
  g_min_period_us = UINT32_MAX;
  g_max_period_us = 0u;
  g_cap_active = true;
  portEXIT_CRITICAL(&g_cap_mux);

  const int64_t t_start = esp_timer_get_time();
  uint32_t vote_ones = 0u;
  uint32_t vote_total = 0u;
  int64_t next_vote_us = t_start;
  while (static_cast<uint64_t>(esp_timer_get_time() - t_start) < CAPTURE_WINDOW_US) {
    const int64_t now_us = esp_timer_get_time();
    if (vote_total < NEAR_RAIL_VOTES && now_us >= next_vote_us) {
      if (gpio_get_level(static_cast<gpio_num_t>(PIN_CAPTURE_IN)) != 0) {
        ++vote_ones;
      }
      ++vote_total;
      next_vote_us += static_cast<int64_t>(NEAR_RAIL_SAMPLE_SPACING_US);
    }
    // 10 us polling preserves all 17/17 distinct coprime 577 us phases mod 1000 us.
    delayMicroseconds(10);
  }
  const int64_t t_end = esp_timer_get_time();

  portENTER_CRITICAL(&g_cap_mux);
  g_cap_active = false;
  const uint32_t edges = g_edge_count;
  const uint32_t high_count = g_high_count;
  const uint32_t period_count = g_period_count;
  const uint64_t high_sum_us = g_high_sum_us;
  const uint64_t period_sum_us = g_period_sum_us;
  const uint32_t period_min_raw = g_min_period_us;
  const uint32_t period_max_raw = g_max_period_us;
  portEXIT_CRITICAL(&g_cap_mux);

  if (vote_total == 0u) {
    vote_ones = gpio_get_level(static_cast<gpio_num_t>(PIN_CAPTURE_IN)) ? 1u : 0u;
    vote_total = 1u;
  }
  // Strict '>' fails safe to 0 (LOW / insulin-off) on any hypothetical even tie.
  const int level_vote = (vote_ones * 2u > vote_total) ? 1 : 0;
  const uint64_t window_us = t_end >= t_start ? static_cast<uint64_t>(t_end - t_start) : 0ULL;
  const uint32_t period_min_us = (period_count >= 1u) ? period_min_raw : 0u;
  const uint32_t period_max_us = (period_count >= 1u) ? period_max_raw : 0u;
  CaptureResult out = {edges,
                       period_count,
                       period_sum_us,
                       period_min_us,
                       period_max_us,
                       window_us,
                       static_cast<uint64_t>(t_end),
                       0.0,
                       0.0,
                       0.0,
                       level_vote};
  if (period_count >= 1u && period_sum_us > 0ULL) {
    const double avg_period = static_cast<double>(period_sum_us) / static_cast<double>(period_count);
    out.period_us = avg_period;
    out.freq_hz = (avg_period > 0.0) ? (1000000.0 / avg_period) : 0.0;
    if (high_count >= 2u) {
      const double avg_high = static_cast<double>(high_sum_us) / static_cast<double>(high_count);
      double pct = (avg_high / avg_period) * 100.0;
      if (pct < 0.0) {
        pct = 0.0;
      } else if (pct > 100.0) {
        pct = 100.0;
      }
      out.duty_pct = pct;
    } else {
      out.duty_pct = level_vote ? 100.0 : 0.0;
    }
  } else {
    out.period_us = 0.0;
    out.freq_hz = 0.0;
    out.duty_pct = level_vote ? 100.0 : 0.0;
  }
  return out;
}

bool cycle_periods_in_bounds(const CaptureResult &cap) {
  if (cap.periods == 0u) {
    return true;
  }
  if (cap.period_min_us == 0u || cap.period_max_us == 0u ||
      cap.period_min_us > cap.period_max_us) {
    return false;
  }
  // Exact integer cross-multiply matching PERIOD_MIN_US (1e6/1150) and PERIOD_MAX_US (1e6/850).
  const uint64_t min_prod =
      static_cast<uint64_t>(cap.period_min_us) * static_cast<uint64_t>(GUARD_MAX_FREQ_HZ);
  const uint64_t max_prod =
      static_cast<uint64_t>(cap.period_max_us) * static_cast<uint64_t>(GUARD_MIN_FREQ_HZ);
  return min_prod >= 1000000ULL && max_prod <= 1000000ULL;
}

bool observe_capture_window(cts::LoopbackGuard &guard, const CaptureResult &cap) {
  // Reciprocal complete-cycle span (t_rise[last] - t_rise[first] == period_sum_us)
  // removes asynchronous window_us overshoot, phase-truncation error, and
  // asymmetric duty-cycle bias across 0.5%-99.5% PWM. With expectedTransitions=2,
  // observePulseWindow(2 * periods, period_sum_us, end_us) enforces the exact
  // 128-bit integer inequality:
  //   minFreqHz <= (periods * 1e6) / period_sum_us <= maxFreqHz.
  // Pair with per-cycle min/max bounds so partial-window glitches and single EMI
  // bounces cannot hide behind reciprocal averaging.
  bool window_ok = false;
  if (cap.periods >= 1u && cap.period_sum_us > 0ULL) {
    window_ok = guard.observePulseWindow(
        2ULL * static_cast<uint64_t>(cap.periods), cap.period_sum_us, cap.end_us);
  } else {
    window_ok = guard.observePulseWindow(cap.edges, cap.window_us, cap.end_us);
  }
  return window_ok && cycle_periods_in_bounds(cap);
}

const char *reset_reason_str(esp_reset_reason_t r) {
  switch (r) {
    case ESP_RST_POWERON:
      return "POWERON";
    case ESP_RST_SW:
      return "SW";
    case ESP_RST_PANIC:
      return "PANIC";
    case ESP_RST_INT_WDT:
      return "INT_WDT";
    case ESP_RST_TASK_WDT:
      return "TASK_WDT";
    case ESP_RST_WDT:
      return "WDT";
    case ESP_RST_DEEPSLEEP:
      return "DEEPSLEEP";
    case ESP_RST_BROWNOUT:
      return "BROWNOUT";
    case ESP_RST_SDIO:
      return "SDIO";
#ifdef ESP_RST_USB
    case ESP_RST_USB:
      return "USB";
#endif
#ifdef ESP_RST_JTAG
    case ESP_RST_JTAG:
      return "JTAG";
#endif
    default:
      return "UNKNOWN";
  }
}

void format_firmware_sha256(char out_hex[65]) {
  static const char kHex[] = "0123456789abcdef";
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  const esp_app_desc_t *desc = esp_app_get_description();
#else
  const esp_app_desc_t *desc = esp_ota_get_app_description();
#endif
  for (size_t i = 0; i < 32; ++i) {
    const uint8_t b = desc->app_elf_sha256[i];
    out_hex[2 * i] = kHex[(b >> 4) & 0x0Fu];
    out_hex[2 * i + 1] = kHex[b & 0x0Fu];
  }
  out_hex[64] = '\0';
}

void format_mac(char out_mac[18]) {
  uint8_t mac[6] = {0};
  esp_efuse_mac_get_default(mac);
  std::snprintf(out_mac, 18, "%02x:%02x:%02x:%02x:%02x:%02x",
                mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}

void emit_json(const char *msg) {
  if (g_crc16_mode) {
    if (cts::formatLineFrame(msg, std::strlen(msg), g_framed, sizeof(g_framed))) {
      Serial.print(g_framed);
      return;
    }
    static const char kFallback[] = "{\"ok\":false,\"err\":\"frame_encode\"}";
    if (cts::formatLineFrame(kFallback, sizeof(kFallback) - 1, g_framed, sizeof(g_framed))) {
      Serial.print(g_framed);
    } else {
      Serial.println(kFallback);
    }
    return;
  }
  Serial.println(msg);
}

void emit_frame_error(const char *err_name) {
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":false,\"err\":\"%s\",\"crc_errors\":%llu,\"format_errors\":%llu,\"overflows\":%llu}",
      err_name,
      static_cast<unsigned long long>(g_frame_dec.crcErrors()),
      static_cast<unsigned long long>(g_frame_dec.formatErrors()),
      static_cast<unsigned long long>(g_frame_dec.overflows()));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"err\":\"frame_err\"}");
  }
}

void restore_default_cfg() {
  g_analog_settle_us = DEFAULT_ANALOG_SETTLE_US;
  g_duty_tol_pct = DEFAULT_DUTY_TOL_PCT;
  g_ch_disagree_pct = DEFAULT_CH_DISAGREE_PCT;
  g_vref_mv = DEFAULT_VREF_MV;
}

bool parse_int_token(char **cursor, long *out_val, long min_v, long max_v) {
  while (**cursor == ' ' || **cursor == '\t') {
    ++(*cursor);
  }
  if (**cursor == '\0' || **cursor == '+') {
    return false;
  }
  errno = 0;
  char *end = nullptr;
  const long val = std::strtol(*cursor, &end, 10);
  if (errno != 0 || end == *cursor || (*end != ' ' && *end != '\t' && *end != '\0')) {
    return false;
  }
  if (val < min_v || val > max_v) {
    return false;
  }
  *out_val = val;
  *cursor = end;
  return true;
}

bool parse_double_token(char **cursor, double *out_val, double min_v, double max_v, bool strict_min) {
  while (**cursor == ' ' || **cursor == '\t') {
    ++(*cursor);
  }
  const char *tok = *cursor;
  if (*tok == '\0' || *tok == '+') {
    return false;
  }
  if (!((tok[0] >= '0' && tok[0] <= '9') || tok[0] == '-' || tok[0] == '.')) {
    return false;
  }
  for (const char *s = tok; *s != '\0' && *s != ' ' && *s != '\t'; ++s) {
    if (*s == 'x' || *s == 'X') {
      return false;
    }
  }
  errno = 0;
  char *end = nullptr;
  const double val = std::strtod(tok, &end);
  if (errno != 0 || end == tok || (*end != ' ' && *end != '\t' && *end != '\0')) {
    return false;
  }
  const bool min_ok = strict_min ? (val > min_v) : (val >= min_v);
  if (!std::isfinite(val) || !min_ok || val > max_v) {
    return false;
  }
  *out_val = val;
  *cursor = end;
  return true;
}

void handle_hello() {
  char sha[65];
  char mac[18];
  format_firmware_sha256(sha);
  format_mac(mac);
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"HELLO\",\"fw_schema\":\"%s\",\"role\":\"%s\","
      "\"mcu_arch\":\"esp32s3\",\"chip_rev\":%u,\"cpu_mhz\":%u,"
      "\"flash_bytes\":%u,\"psram_bytes\":%u,\"firmware_sha256\":\"%s\","
      "\"reset_reason\":\"%s\",\"mac\":\"%s\","
      "\"capture_pin\":%d,\"i2c_sda_pin\":%d,\"i2c_scl_pin\":%d,"
      "\"ads1115_addr\":\"0x%02X\",\"ads1115_samples\":%d,"
      "\"ads1115_cfg_hex\":\"0x%04X\",\"guard_min_hz\":%u,\"guard_max_hz\":%u,"
      "\"near_rail_votes\":%u,\"near_rail_spacing_us\":%u,"
      "\"swarm_lib_version\":\"%s\",\"swarm_lib_commit\":\"%s\","
      "\"frame_mode\":\"%s\",\"crc_errors\":%llu,\"format_errors\":%llu,"
      "\"overflows\":%llu,\"session_fault_latched\":%s,"
      "\"cfg\":{\"analog_settle_us\":%u,\"duty_tol_pct\":%.4f,"
      "\"ch_disagree_pct\":%.4f,\"vref_mv\":%ld}}",
      FW_SCHEMA_VERSION,
      BOARD_ROLE,
      static_cast<unsigned>(ESP.getChipRevision()),
      static_cast<unsigned>(ESP.getCpuFreqMHz()),
      static_cast<unsigned>(ESP.getFlashChipSize()),
      static_cast<unsigned>(ESP.getPsramSize()),
      sha,
      reset_reason_str(esp_reset_reason()),
      mac,
      PIN_CAPTURE_IN,
      HIL_I2C_SDA_PIN,
      HIL_I2C_SCL_PIN,
      static_cast<unsigned>(HIL_ADS1115_ADDR),
      HIL_ADS1115_SAMPLES,
      static_cast<unsigned>(ADS1115_CFG_AIN0_4096_860SPS),
      static_cast<unsigned>(GUARD_MIN_FREQ_HZ),
      static_cast<unsigned>(GUARD_MAX_FREQ_HZ),
      static_cast<unsigned>(NEAR_RAIL_VOTES),
      static_cast<unsigned>(NEAR_RAIL_SAMPLE_SPACING_US),
      SWARM_LIB_VERSION,
      SWARM_LIB_COMMIT,
      g_crc16_mode ? "crc16" : "raw",
      static_cast<unsigned long long>(g_frame_dec.crcErrors()),
      static_cast<unsigned long long>(g_frame_dec.formatErrors()),
      static_cast<unsigned long long>(g_frame_dec.overflows()),
      g_session_fault_latched ? "true" : "false",
      static_cast<unsigned>(g_analog_settle_us),
      g_duty_tol_pct,
      g_ch_disagree_pct,
      g_vref_mv);
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"HELLO\",\"err\":\"tx_overflow\"}");
  }
}

void handle_selftest() {
  const AnalogReadStatus analog_st = analog_adc_read_ads1115();
  const CaptureResult cap = capture_pwm_window();
  const bool overrange = analog_st.ready &&
                         (analog_st.voltage_v > ADS1115_ABS_MAX_V ||
                          analog_st.voltage_v < ADS1115_ABS_MIN_V);
  const bool pass = analog_st.ready && !overrange;
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"SELFTEST\",\"role\":\"%s\","
      "\"capture_pin\":%d,\"i2c_sda_pin\":%d,\"i2c_scl_pin\":%d,"
      "\"ads1115_addr\":\"0x%02X\",\"analog_status\":\"%s\","
      "\"adc_raw\":%ld,\"ads1115_voltage_v\":%.5f,\"overrange\":%s,"
      "\"gpio1_level_vote\":%d,\"gpio1_edges\":%u,\"pass\":%s}",
      BOARD_ROLE,
      PIN_CAPTURE_IN,
      HIL_I2C_SDA_PIN,
      HIL_I2C_SCL_PIN,
      static_cast<unsigned>(HIL_ADS1115_ADDR),
      analog_st.status,
      static_cast<long>(analog_st.raw_code),
      analog_st.voltage_v,
      overrange ? "true" : "false",
      cap.level_vote,
      static_cast<unsigned>(cap.edges),
      pass ? "true" : "false");
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"SELFTEST\",\"err\":\"tx_overflow\"}");
  }
}

void handle_reset() {
  // Preserve active CFG parameters across RESET.
  g_session_fault_latched = false;
  g_session_guard = cts::LoopbackGuard(make_loopback_cfg());
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"RESET\",\"session_fault_latched\":false,"
      "\"cfg\":{\"analog_settle_us\":%u,\"duty_tol_pct\":%.4f,"
      "\"ch_disagree_pct\":%.4f,\"vref_mv\":%ld}}",
      static_cast<unsigned>(g_analog_settle_us),
      g_duty_tol_pct,
      g_ch_disagree_pct,
      g_vref_mv);
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"RESET\",\"err\":\"tx_overflow\"}");
  }
}

void handle_cfg(char *args) {
  // CFG RESET
  // CFG <analog_settle_us> <duty_tol_pct> <ch_disagree_pct> <vref_mv>
  char *p = args;
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (std::strncmp(p, "RESET", 5) == 0 && (p[5] == ' ' || p[5] == '\t' || p[5] == '\0')) {
    p += 5;
    while (*p == ' ' || *p == '\t') {
      ++p;
    }
    if (*p != '\0') {
      emit_json("{\"ok\":false,\"cmd\":\"CFG\",\"err\":\"trailing_args\"}");
      return;
    }
    restore_default_cfg();
    const int n = std::snprintf(
        g_resp, sizeof(g_resp),
        "{\"ok\":true,\"cmd\":\"CFG\",\"action\":\"reset\","
        "\"cfg\":{\"analog_settle_us\":%u,\"duty_tol_pct\":%.4f,"
        "\"ch_disagree_pct\":%.4f,\"vref_mv\":%ld}}",
        static_cast<unsigned>(g_analog_settle_us),
        g_duty_tol_pct,
        g_ch_disagree_pct,
        g_vref_mv);
    if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
      emit_json(g_resp);
    } else {
      emit_json("{\"ok\":false,\"cmd\":\"CFG\",\"err\":\"tx_overflow\"}");
    }
    return;
  }

  long settle_us = 0L;
  double duty_tol = 0.0;
  double ch_disagree = 0.0;
  long vref_mv = 0L;
  if (!parse_int_token(&p, &settle_us, static_cast<long>(MIN_ANALOG_SETTLE_US),
                       static_cast<long>(MAX_ANALOG_SETTLE_US)) ||
      !parse_double_token(&p, &duty_tol, 0.5, 50.0, true) ||
      !parse_double_token(&p, &ch_disagree, 0.5, 50.0, true) ||
      !parse_int_token(&p, &vref_mv, MIN_VREF_MV, MAX_VREF_MV)) {
    emit_json("{\"ok\":false,\"cmd\":\"CFG\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"CFG\",\"err\":\"trailing_args\"}");
    return;
  }
  g_analog_settle_us = static_cast<uint32_t>(settle_us);
  g_duty_tol_pct = duty_tol;
  g_ch_disagree_pct = ch_disagree;
  g_vref_mv = vref_mv;
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"CFG\","
      "\"cfg\":{\"analog_settle_us\":%u,\"duty_tol_pct\":%.4f,"
      "\"ch_disagree_pct\":%.4f,\"vref_mv\":%ld}}",
      static_cast<unsigned>(g_analog_settle_us),
      g_duty_tol_pct,
      g_ch_disagree_pct,
      g_vref_mv);
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"CFG\",\"err\":\"tx_overflow\"}");
  }
}

void handle_measure(char *args) {
  // MEASURE <seq> <expected_duty_pct_x100_or_minus1>
  // ZERO oracle leakage: no fault_mode, arm, or glucose token accepted.
  long seq = 0L;
  long expected_x100 = -1L;
  char *p = args;
  if (!parse_int_token(&p, &seq, 0L, 2147483647L) ||
      !parse_int_token(&p, &expected_x100, -1L, 10000L)) {
    emit_json("{\"ok\":false,\"cmd\":\"MEASURE\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"MEASURE\",\"err\":\"trailing_args\"}");
    return;
  }

  const bool blind = (expected_x100 < 0L);
  const double expected_pct = blind ? -1.0 : (static_cast<double>(expected_x100) / 100.0);
  const double vref_v = static_cast<double>(g_vref_mv) / 1000.0;

  const int64_t t0_us = esp_timer_get_time();
  // Wait for RC filter settling (default 50 ms = 5*tau for R1=10k, C1=1uF).
  delay_us_split(g_analog_settle_us);

  // Measure both independent physical channels.
  const CaptureResult cap = capture_pwm_window();
  const AnalogReadStatus analog_st = analog_adc_read_ads1115();
  const int64_t t1_us = esp_timer_get_time();
  const uint32_t meas_duration_us = static_cast<uint32_t>(t1_us >= t0_us ? (t1_us - t0_us) : 0);

  double duty_pct_analog = 0.0;
  double cross_delta_pct = 0.0;
  uint32_t step_fault_flag = 0u;
  const char *guard_mode = blind ? "blind_dual_channel" : "interior_pulse";
  cts::LoopbackGuard step_guard(make_loopback_cfg());

  if (!analog_st.ready) {
    step_fault_flag |= FAULT_ANALOG_NOT_READY;
  } else {
    if (analog_st.voltage_v > ADS1115_ABS_MAX_V || analog_st.voltage_v < ADS1115_ABS_MIN_V) {
      step_fault_flag |= FAULT_ANALOG_OVERRANGE;
    }
    const double raw_duty_a = (analog_st.voltage_v / vref_v) * 100.0;
    if (raw_duty_a < 0.0) {
      duty_pct_analog = 0.0;
    } else if (raw_duty_a > 100.0) {
      duty_pct_analog = 100.0;
    } else {
      duty_pct_analog = raw_duty_a;
    }
    cross_delta_pct = std::fabs(duty_pct_analog - cap.duty_pct);
    if (cross_delta_pct > g_ch_disagree_pct) {
      step_fault_flag |= FAULT_CHANNEL_DISAGREE;
    }
  }

  const bool cycles_ok = cycle_periods_in_bounds(cap);

  if (blind) {
    if (cap.edges == 0u) {
      if (analog_st.ready &&
          analog_st.voltage_v >= BLIND_MIDSCALE_MARGIN_V &&
          analog_st.voltage_v <= (vref_v - BLIND_MIDSCALE_MARGIN_V)) {
        step_fault_flag |= FAULT_NO_EDGES;
      }
    } else {
      if ((cap.period_us > 0.0 && (cap.period_us < PERIOD_MIN_US || cap.period_us > PERIOD_MAX_US)) ||
          !cycles_ok) {
        step_fault_flag |= FAULT_FREQ_DRIFT;
      } else if (cap.edges < 6u && analog_st.ready &&
                 analog_st.voltage_v >= BLIND_MIDSCALE_MARGIN_V &&
                 analog_st.voltage_v <= (vref_v - BLIND_MIDSCALE_MARGIN_V)) {
        // 1-5 edges in 10 ms at mid-scale analog voltage cannot be healthy 1 kHz PWM (19-22 edges);
        // catches 50-250 Hz low-frequency drift without false alarms on near-rail sparse glitches.
        step_fault_flag |= FAULT_FREQ_DRIFT;
      }
      if (cap.edges >= 6u) {
        const bool obs_ok = observe_capture_window(step_guard, cap);
        (void)observe_capture_window(g_session_guard, cap);
        if (!obs_ok || step_guard.fault() == cts::LoopbackFault::FreqDrift) {
          step_fault_flag |= FAULT_FREQ_DRIFT;
        }
      }
    }
  } else {
    const uint32_t expected_duty_10b = static_cast<uint32_t>(
        std::lround((expected_pct / 100.0) * static_cast<double>(PWM_MAX_DUTY)));
    const bool exact_low = (expected_x100 == 0L);
    const bool exact_high = (expected_x100 == 10000L);
    const bool near_low = (!exact_low && expected_duty_10b < RAIL_MARGIN);
    const bool near_high = (!exact_high && expected_duty_10b > PWM_MAX_DUTY - RAIL_MARGIN);

    if (exact_low || exact_high) {
      guard_mode = "rail_exact";
      const int expected_lvl = exact_high ? 1 : 0;
      if (cap.level_vote != expected_lvl) {
        step_fault_flag |= FAULT_RAIL_MISMATCH;
      }
      if (cap.edges >= 2u &&
          ((cap.period_us > 0.0 && (cap.period_us < PERIOD_MIN_US || cap.period_us > PERIOD_MAX_US)) ||
           !cycles_ok)) {
        step_fault_flag |= FAULT_FREQ_DRIFT;
      }
    } else if (near_low || near_high) {
      guard_mode = "rail_majority";
      const int expected_lvl = near_high ? 1 : 0;
      if (cap.level_vote != expected_lvl) {
        step_fault_flag |= FAULT_RAIL_MISMATCH;
      }
      // Catch 2 kHz mode=3 frequency glitches on near-rail steps when >=1 period was captured.
      if ((cap.period_us > 0.0 && (cap.period_us < PERIOD_MIN_US || cap.period_us > PERIOD_MAX_US)) ||
          !cycles_ok) {
        step_fault_flag |= FAULT_FREQ_DRIFT;
      }
    } else {
      guard_mode = "interior_pulse";
      const bool obs_ok = observe_capture_window(step_guard, cap);
      (void)observe_capture_window(g_session_guard, cap);
      if (cap.edges == 0u) {
        step_fault_flag |= FAULT_NO_EDGES;
      }
      if ((cap.period_us > 0.0 && (cap.period_us < PERIOD_MIN_US || cap.period_us > PERIOD_MAX_US)) ||
          !cycles_ok || !obs_ok || step_guard.fault() == cts::LoopbackFault::FreqDrift) {
        step_fault_flag |= FAULT_FREQ_DRIFT;
      }
    }

    if (std::fabs(cap.duty_pct - expected_pct) > g_duty_tol_pct) {
      step_fault_flag |= FAULT_DUTY_MISMATCH;
    }
  }

  if (step_fault_flag != 0u || step_guard.latched() || g_session_guard.latched()) {
    g_session_fault_latched = true;
  }

  const char *guard_fault_str = cts::loopbackFaultName(step_guard.fault());
  if (step_guard.fault() == cts::LoopbackFault::None &&
      (step_fault_flag & FAULT_FREQ_DRIFT) != 0u) {
    guard_fault_str = cycles_ok ? "freq_drift" : "period_oob";
  }

  const double u_meas_digital = (cap.duty_pct / 100.0) * U_MAX_MU_MIN;
  const double u_meas_analog = analog_st.ready ? ((duty_pct_analog / 100.0) * U_MAX_MU_MIN) : 0.0;

  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"MEASURE\",\"role\":\"%s\",\"seq\":%ld,\"blind\":%s,"
      "\"edges\":%u,\"window_us\":%llu,\"periods\":%u,\"period_sum_us\":%llu,"
      "\"period_min_us\":%u,\"period_max_us\":%u,\"period_us\":%.2f,\"freq_hz\":%.2f,"
      "\"duty_pct_digital\":%.4f,\"level_vote\":%d,"
      "\"analog_status\":\"%s\",\"adc_raw\":%ld,\"voltage_v\":%.5f,"
      "\"duty_pct_analog\":%.4f,\"u_meas_digital_mu_min\":%.4f,"
      "\"u_meas_analog_mu_min\":%.4f,\"cross_channel_delta_pct\":%.4f,"
      "\"step_fault_flag\":%u,\"session_fault_latched\":%s,"
      "\"guard_fault\":\"%s\",\"guard_mode\":\"%s\","
      "\"settle_us\":%u,\"meas_duration_us\":%u,\"crc_errors\":%llu}",
      BOARD_ROLE,
      seq,
      blind ? "true" : "false",
      static_cast<unsigned>(cap.edges),
      static_cast<unsigned long long>(cap.window_us),
      static_cast<unsigned>(cap.periods),
      static_cast<unsigned long long>(cap.period_sum_us),
      static_cast<unsigned>(cap.period_min_us),
      static_cast<unsigned>(cap.period_max_us),
      cap.period_us,
      cap.freq_hz,
      cap.duty_pct,
      cap.level_vote,
      analog_st.status,
      static_cast<long>(analog_st.raw_code),
      analog_st.voltage_v,
      duty_pct_analog,
      u_meas_digital,
      u_meas_analog,
      cross_delta_pct,
      static_cast<unsigned>(step_fault_flag),
      g_session_fault_latched ? "true" : "false",
      guard_fault_str,
      guard_mode,
      static_cast<unsigned>(g_analog_settle_us),
      static_cast<unsigned>(meas_duration_us),
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"MEASURE\",\"err\":\"tx_overflow\"}");
  }
}

void handle_wdt_test() {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  esp_task_wdt_config_t cfg = {
      .timeout_ms = 3000,
      .idle_core_mask = (1u << portNUM_PROCESSORS) - 1u,
      .trigger_panic = true,
  };
  esp_task_wdt_reconfigure(&cfg);
#else
  esp_task_wdt_init(3, true);
#endif
  if (esp_task_wdt_status(nullptr) != ESP_OK) {
    esp_task_wdt_add(nullptr);
  }
  emit_json("{\"ok\":true,\"cmd\":\"WDT_TEST\",\"note\":\"blocking_for_hw_twdt\"}");
  Serial.flush();
  for (;;) {
    __asm__ __volatile__("nop");
  }
}

void handle_frame(const char *mode_arg) {
  if (std::strcmp(mode_arg, "CRC16") == 0) {
    g_crc16_mode = true;
    g_frame_dec.reset();
    g_reported_frame_err = false;
  } else if (std::strcmp(mode_arg, "RAW") == 0) {
    g_crc16_mode = false;
    g_frame_dec.reset();
    g_reported_frame_err = false;
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"FRAME\",\"err\":\"bad_mode\"}");
    return;
  }
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"FRAME\",\"mode\":\"%s\",\"crc_errors\":%llu}",
      g_crc16_mode ? "crc16" : "raw",
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"FRAME\",\"err\":\"tx_overflow\"}");
  }
}

void handle_line(char *line) {
  if (std::strcmp(line, "HELLO") == 0) {
    handle_hello();
  } else if (std::strcmp(line, "SELFTEST") == 0) {
    handle_selftest();
  } else if (std::strcmp(line, "RESET") == 0) {
    handle_reset();
  } else if (std::strcmp(line, "WDT_TEST") == 0) {
    handle_wdt_test();
  } else if (std::strncmp(line, "CFG ", 4) == 0) {
    handle_cfg(line + 4);
  } else if (std::strncmp(line, "FRAME ", 6) == 0) {
    handle_frame(line + 6);
  } else if (std::strncmp(line, "MEASURE ", 8) == 0) {
    handle_measure(line + 8);
  } else if (line[0] != '\0') {
    emit_json("{\"ok\":false,\"err\":\"unknown_cmd\"}");
  }
}

}  // namespace

void setup() {
  Serial.begin(115200);
  pinMode(PIN_CAPTURE_IN, INPUT_PULLDOWN);
  attachInterrupt(digitalPinToInterrupt(PIN_CAPTURE_IN), on_capture_edge, CHANGE);
  i2c_bus_recover(false);
  Wire.setTimeOut(I2C_TIMEOUT_MS);
  Wire.begin(HIL_I2C_SDA_PIN, HIL_I2C_SCL_PIN, I2C_CLOCK_HZ);
  delay(100);
}

void loop() {
  while (Serial.available() > 0) {
    const int raw = Serial.read();
    if (g_crc16_mode) {
      const char *payload = nullptr;
      size_t plen = 0;
      const cts::LineFrameCode code =
          g_frame_dec.feed(static_cast<uint8_t>(raw), payload, plen);
      if (code == cts::LineFrameCode::Ok) {
        g_reported_frame_err = false;
        if (plen < LINE_BUF_CAP) {
          std::memcpy(g_line, payload, plen);
          g_line[plen] = '\0';
          handle_line(g_line);
        } else {
          emit_frame_error("line_overflow");
        }
      } else if (code == cts::LineFrameCode::BadCrc) {
        g_reported_frame_err = false;
        emit_frame_error("bad_crc");
      } else if (code == cts::LineFrameCode::BadFormat) {
        if (!g_reported_frame_err) {
          emit_frame_error("bad_frame");
          if (raw != '\n') {
            g_reported_frame_err = true;
          }
        }
      } else if (code == cts::LineFrameCode::Overflow) {
        if (!g_reported_frame_err) {
          emit_frame_error("line_overflow");
          g_reported_frame_err = true;
        }
      } else if (code == cts::LineFrameCode::InvalidChar) {
        if (!g_reported_frame_err) {
          emit_frame_error("invalid_char");
          g_reported_frame_err = true;
        }
      } else if (raw == '\n') {
        g_reported_frame_err = false;
      }
      continue;
    }

    if (raw == '\r') {
      continue;
    }
    if (raw == '\n') {
      if (g_line_overflow) {
        emit_json("{\"ok\":false,\"err\":\"line_overflow\"}");
      } else {
        g_line[g_line_len] = '\0';
        handle_line(g_line);
      }
      g_line_len = 0u;
      g_line_overflow = false;
    } else if (g_line_len < LINE_BUF_CAP - 1u) {
      g_line[g_line_len++] = static_cast<char>(raw);
    } else {
      g_line_overflow = true;
    }
  }
}
