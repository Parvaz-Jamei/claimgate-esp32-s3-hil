// SPDX-License-Identifier: MIT
// Deterministic ESP32-S3 HIL firmware v2 sketch for claimgate-esp32-s3-hil Phase 2 prep.
//
// Leaves firmware/esp32s3_hil/ (854e464d) completely untouched.
//
// Hardware contract (ESP32-S3 CAM N16R8, QFN56 rev v0.2, 16 MB flash, 8 MB OPI PSRAM):
// - NEVER touches GPIO35, GPIO36, or GPIO37 (wired to Octal PSRAM).
// - ZERO Wi-Fi usage, ZERO analogRead() for PWM loopback, ZERO heap allocation in loop().
// - Selectable transport modes via compile-time flags:
//     HIL_V2_TRANSPORT_SINGLE_PWM (default): bare jumper GPIO21 -> GPIO1 edge capture.
//     HIL_V2_TRANSPORT_PWM_RC_ADS1115: PWM -> RC LPF -> ADS1115 ADC (real I2C Wire
//       driver, 0xC3E3 single-shot AIN0-GND +/-4.096 V 860 SPS, 8-sample average,
//       fail-closed) PLUS parallel digital edge capture on GPIO1 so 2 kHz mode=3
//       frequency glitches stay detectable.
//       PINOUT WARNING: default I2C pins are HIL_I2C_SDA_PIN=14, HIL_I2C_SCL_PIN=47
//       (override via -DHIL_I2C_SDA_PIN=... / -DHIL_I2C_SCL_PIN=...). On standard
//       ESP32-S3 CAM (N16R8) / ESP32S3_EYE boards, GPIO47 is often wired to camera
//       DVP data line D1 (and SPICLK_P on 1.8 V octal variants); override e.g.
//       -DHIL_I2C_SCL_PIN=13 when an OV2640 camera module is mounted.
//     HIL_V2_TRANSPORT_MCP4725_ADS1115: I2C 12-bit MCP4725 DAC -> ADS1115 ADC
//       (MCP4725 write remains NOT_RUN fail-closed stub until DAC hardware attached).
//
// Integrates CodonTraceSwarm 0.13.0 (b1cd7dd):
// - cts/LoopbackGuard.h: session-wide safety latch (persists until RESET) + per-step guard.
// - cts/LineFrame.h: optional CRC-16/CCITT-FALSE serial framing (<payload>*<XXXX>\n).
//
// Key v2 telemetry & safety upgrades over v1:
// - Separate telemetry fields on every STEP:
//     step_fault_flag       (reset every step for clean P/R/F1/TTD/FAR accounting)
//     session_fault_latched (session-wide safety latch persisting until RESET)
//     guard_fault           (per-step guard fault label)
//     guard_mode            ("rail_exact" | "rail_majority" | "interior_pulse")
// - Exact rail verification (duty_cmd == 0 or 1023) checks 17-sample majority vote
//   (cap.level_vote) against target rail so healthy hypo-suspend 0% never triggers
//   false positives.
// - Near-rail bands (1..4, 1019..1022) use 17-sample majority voting (577 us spacing,
//   10 us polling loop for 17/17 distinct phases mod 1000 us).
// - Restores SELFTEST, WDT_TEST, full HELLO provenance, LineFrame InvalidChar handling,
//   and frame error counters; adds CTRL RESET and persistent CTRL across RESET.
// - Separate ANALOG_SETTLE_US (default 50 ms for PWM_RC_ADS1115 = 5 * 10 ms) from
//   digital CAPTURE_SETTLE_US (2 ms), with fail-closed FAULT_ANALOG_NOT_READY latching.
// - Horizon cap raised from 287 to 2015 steps (7 days at 5-min control cadence).
// - Built-in PD+IOB controller matching host hil_study.hovorka.PDIOBController.

#include <Arduino.h>
#include <CodonTraceSwarm.h>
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

// Compile-time transport selector (default: single-board bare-wire PWM reference).
#ifndef HIL_V2_TRANSPORT_SINGLE_PWM
#ifndef HIL_V2_TRANSPORT_PWM_RC_ADS1115
#ifndef HIL_V2_TRANSPORT_MCP4725_ADS1115
#define HIL_V2_TRANSPORT_SINGLE_PWM 1
#endif
#endif
#endif

#if defined(HIL_V2_TRANSPORT_PWM_RC_ADS1115) || defined(HIL_V2_TRANSPORT_MCP4725_ADS1115)
#include <Wire.h>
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
#if (HIL_I2C_SDA_PIN == 35) || (HIL_I2C_SDA_PIN == 36) || (HIL_I2C_SDA_PIN == 37) || \
    (HIL_I2C_SCL_PIN == 35) || (HIL_I2C_SCL_PIN == 36) || (HIL_I2C_SCL_PIN == 37)
#error "HIL I2C pins must NEVER use GPIO35, GPIO36, or GPIO37 (wired to Octal PSRAM)."
#endif
#if (HIL_I2C_SDA_PIN == HIL_I2C_SCL_PIN) || \
    (HIL_I2C_SDA_PIN == 21) || (HIL_I2C_SDA_PIN == 1) || \
    (HIL_I2C_SCL_PIN == 21) || (HIL_I2C_SCL_PIN == 1)
#error "HIL I2C pins must be distinct and must not collide with GPIO21 (PWM) or GPIO1 (capture)."
#endif
#if (HIL_ADS1115_SAMPLES < 1) || (HIL_ADS1115_SAMPLES > 64)
#error "HIL_ADS1115_SAMPLES must be in [1, 64]."
#endif
#endif

namespace {

constexpr const char *FW_SCHEMA_VERSION = "hil_fw_v2";
constexpr const char *SWARM_LIB_VERSION = "0.13.0";
constexpr const char *SWARM_LIB_COMMIT = "b1cd7dd";

// Pin contract: GPIO21 (LEDC PWM out) -> GPIO1 (parallel edge capture in).
// GPIO35, GPIO36, and GPIO37 are wired to Octal PSRAM and remain strictly untouched.
constexpr int PIN_PWM_OUT = 21;
constexpr int PIN_CAPTURE_IN = 1;
constexpr uint32_t PWM_FREQ_HZ = 1000;
constexpr uint32_t PWM_FREQ_GLITCH_HZ = 2000;
constexpr uint8_t PWM_RES_BITS = 10;
constexpr uint32_t PWM_MAX_DUTY = (1u << PWM_RES_BITS) - 1u;  // 1023
constexpr uint32_t RAIL_MARGIN = 5u;
constexpr int PWM_LEDC_CH_V2 = 0;

// Horizon cap: 7 days at 5-min control cadence (0..2015 inclusive).
constexpr long MAX_STEP_INDEX = 2015L;

constexpr uint32_t CAPTURE_SETTLE_US = 2000;
constexpr uint32_t CAPTURE_WINDOW_US = 10000;  // 10 periods at 1 kHz
constexpr uint32_t NEAR_RAIL_VOTES = 17u;
constexpr uint32_t NEAR_RAIL_SAMPLE_SPACING_US = 577u;  // coprime to 1000 us (1 kHz)

constexpr uint32_t GUARD_MIN_FREQ_HZ = 850u;
constexpr uint32_t GUARD_MAX_FREQ_HZ = 1150u;
// Continuous period bounds aligned with GUARD_MAX_FREQ_HZ / GUARD_MIN_FREQ_HZ
// (1e6 / 1150 = 869.565 us, 1e6 / 850 = 1176.471 us).
constexpr double PERIOD_MIN_US = 870.0;
constexpr double PERIOD_MAX_US = 1176.5;

// Analog settle duration (separate from digital CAPTURE_SETTLE_US = 2000 us).
constexpr uint32_t MIN_ANALOG_SETTLE_US = 2000u;
constexpr uint32_t MAX_ANALOG_SETTLE_US = 500000u;
#ifndef HIL_V2_ANALOG_SETTLE_US
#if defined(HIL_V2_TRANSPORT_PWM_RC_ADS1115)
constexpr uint32_t DEFAULT_ANALOG_SETTLE_US = 50000u;  // 5 * 10 ms RC filter default
#elif defined(HIL_V2_TRANSPORT_MCP4725_ADS1115)
constexpr uint32_t DEFAULT_ANALOG_SETTLE_US = 5000u;
#else
constexpr uint32_t DEFAULT_ANALOG_SETTLE_US = 0u;
#endif
#else
constexpr uint32_t DEFAULT_ANALOG_SETTLE_US = static_cast<uint32_t>(HIL_V2_ANALOG_SETTLE_US);
#endif

// Default PD+IOB controller parameters (cand_F; configurable via CTRL, reset via CTRL RESET).
constexpr double DEFAULT_G_TARGET_MG_DL = 110.0;
constexpr double DEFAULT_U_BASAL_MU_MIN = 8.0;
constexpr double DEFAULT_KP_GAIN = 0.40;
constexpr double DEFAULT_KD_GAIN = 4.00;
constexpr double DEFAULT_K_IOB = 0.030;
constexpr double DEFAULT_IOB_TAU_MIN = 55.0;
constexpr double DEFAULT_HYPO_CUTOFF_MG_DL = 95.0;
constexpr double DT_STEP_MIN = 5.0;
constexpr double U_MAX_MU_MIN = 120.0;

// Step fault bitmask constants (physical loopback/guard measurements only; no oracle mode bit).
constexpr uint32_t FAULT_NO_EDGES = 0x01u;
constexpr uint32_t FAULT_DUTY_MISMATCH = 0x02u;
constexpr uint32_t FAULT_FREQ_DRIFT = 0x04u;
constexpr uint32_t FAULT_RAIL_MISMATCH = 0x10u;
constexpr uint32_t FAULT_ANALOG_NOT_READY = 0x20u;

#if defined(HIL_V2_TRANSPORT_PWM_RC_ADS1115)
constexpr const char *TRANSPORT_MODE_STR = "pwm_rc_ads1115";
constexpr bool ANALOG_PATH_ENABLED = true;
constexpr bool EDGE_CAPTURE_ACTIVE = true;
#elif defined(HIL_V2_TRANSPORT_MCP4725_ADS1115)
constexpr const char *TRANSPORT_MODE_STR = "mcp4725_dac_ads1115";
constexpr bool ANALOG_PATH_ENABLED = true;
constexpr bool EDGE_CAPTURE_ACTIVE = true;
#else
constexpr const char *TRANSPORT_MODE_STR = "single_board_pwm";
constexpr bool ANALOG_PATH_ENABLED = false;
constexpr bool EDGE_CAPTURE_ACTIVE = true;
#endif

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

// Controller parameters (persist across RESET; restored by CTRL RESET) and observer IOB state.
double g_target_mg_dl = DEFAULT_G_TARGET_MG_DL;
double g_u_basal_mu_min = DEFAULT_U_BASAL_MU_MIN;
double g_kp = DEFAULT_KP_GAIN;
double g_kd = DEFAULT_KD_GAIN;
double g_k_iob = DEFAULT_K_IOB;
double g_iob_tau_min = DEFAULT_IOB_TAU_MIN;
double g_hypo_cutoff_mg_dl = DEFAULT_HYPO_CUTOFF_MG_DL;
uint32_t g_analog_settle_us = DEFAULT_ANALOG_SETTLE_US;

bool g_has_prev_g = false;
double g_prev_g = 0.0;
double g_s1_hat_mu = 0.0;
double g_s2_hat_mu = 0.0;

// Session-wide safety latch (persists across steps until RESET).
bool g_session_fault_latched = false;

cts::LoopbackConfig make_loopback_cfg() {
  cts::LoopbackConfig cfg;
  cfg.minFreqHz = GUARD_MIN_FREQ_HZ;
  cfg.maxFreqHz = GUARD_MAX_FREQ_HZ;
  cfg.stuckTimeoutUs = CAPTURE_WINDOW_US;
  cfg.settleUs = CAPTURE_SETTLE_US;
  cfg.maxDriftCount = 0u;
  cfg.expectedTransitions = 2u;
  return cfg;
}

cts::LoopbackGuard g_session_guard(make_loopback_cfg());

// Static zero-heap UART line buffers and CodonTraceSwarm LineFrame decoder.
constexpr size_t LINE_BUF_CAP = 256;
constexpr size_t RESP_BUF_CAP = 1280;
constexpr size_t FRAMED_BUF_CAP = RESP_BUF_CAP + 16;
char g_line[LINE_BUF_CAP];
size_t g_line_len = 0;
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
      g_period_sum_us += static_cast<uint64_t>(now_us - g_last_rise_us);
      ++g_period_count;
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

void pwm_init_hw() {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(PIN_PWM_OUT, PWM_FREQ_HZ, PWM_RES_BITS);
  ledcWrite(PIN_PWM_OUT, 0);
#else
  ledcSetup(PWM_LEDC_CH_V2, PWM_FREQ_HZ, PWM_RES_BITS);
  ledcAttachPin(PIN_PWM_OUT, PWM_LEDC_CH_V2);
  ledcWrite(PWM_LEDC_CH_V2, 0);
#endif
}

void pwm_set_freq_hw(uint32_t freq_hz) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcChangeFrequency(PIN_PWM_OUT, freq_hz, PWM_RES_BITS);
#else
  ledcSetup(PWM_LEDC_CH_V2, freq_hz, PWM_RES_BITS);
#endif
}

void pwm_write_duty_hw(uint32_t duty) {
  const uint32_t clamped = duty > PWM_MAX_DUTY ? PWM_MAX_DUTY : duty;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(PIN_PWM_OUT, clamped);
#else
  ledcWrite(PWM_LEDC_CH_V2, clamped);
#endif
}

// Fail-closed I2C peripheral hooks (ADS1115 real driver; MCP4725 write remains NOT_RUN stub).
struct AnalogReadStatus {
  bool ready;
  int32_t raw_code;
  double voltage_v;
  const char *status;
};

#if defined(HIL_V2_TRANSPORT_PWM_RC_ADS1115) || defined(HIL_V2_TRANSPORT_MCP4725_ADS1115)
// TI ADS1115 datasheet (SBAS444) register map & config word:
// - Address: HIL_ADS1115_ADDR (default 0x48, ADDR tied to GND)
// - Pointer 0x00 = Conversion register (16-bit big-endian signed two's complement)
// - Pointer 0x01 = Config register
// - Config 0xC3E3 = 0b1100_0011_1110_0011:
//     OS=1 (bit 15: start single conversion; reads 1 when complete)
//     MUX=100 (bits 14:12: single-ended AIN0 vs GND)
//     PGA=001 (bits 11:9: +/-4.096 V FSR, 0.125 mV/LSB)
//     MODE=1 (bit 8: single-shot mode)
//     DR=111 (bits 7:5: 860 SPS, ~1.163 ms nominal conversion)
//     COMP_MODE=0, COMP_POL=0, COMP_LAT=0, COMP_QUE=11 (comparator disabled)
// - 8 samples @ 860 SPS ≈ 9.30 ms (spans ~9.3 cycles of 1 kHz PWM for ripple rejection).
constexpr uint8_t ADS1115_REG_CONVERSION = 0x00u;
constexpr uint8_t ADS1115_REG_CONFIG = 0x01u;
constexpr uint16_t ADS1115_CFG_AIN0_4096_860SPS = 0xC3E3u;
constexpr double ADS1115_LSB_V = 0.000125;
constexpr uint32_t ADS1115_CONV_TIMEOUT_US = 5000u;  // >4x nominal 1.163 ms conversion
constexpr uint32_t I2C_CLOCK_HZ = 400000u;
constexpr uint16_t I2C_TIMEOUT_MS = 50u;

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
                                      static_cast<uint8_t>(2u),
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
#endif

bool analog_dac_write_u(double u_mu_min) {
  (void)u_mu_min;
#if defined(HIL_V2_TRANSPORT_MCP4725_ADS1115)
  // NOT_RUN stub: MCP4725 12-bit DAC write intentionally deferred until bench wiring.
  return false;
#else
  return true;
#endif
}

AnalogReadStatus analog_adc_read_ads1115() {
  AnalogReadStatus st = {false, 0, 0.0, "disabled"};
#if defined(HIL_V2_TRANSPORT_PWM_RC_ADS1115) || defined(HIL_V2_TRANSPORT_MCP4725_ADS1115)
  int64_t code_sum = 0;
  for (int i = 0; i < HIL_ADS1115_SAMPLES; ++i) {
    const char *err = ads1115_write_reg_u16(ADS1115_REG_CONFIG, ADS1115_CFG_AIN0_4096_860SPS);
    if (err != nullptr) {
      st.status = err;
      return st;
    }
    const int64_t t_start = esp_timer_get_time();
    bool conv_done = false;
    while (static_cast<uint64_t>(esp_timer_get_time() - t_start) < ADS1115_CONV_TIMEOUT_US) {
      // 200 us delay clears ~25 us startup OS transition before first poll.
      delayMicroseconds(200);
      uint16_t cfg = 0u;
      err = ads1115_read_reg_u16(ADS1115_REG_CONFIG, &cfg);
      if (err != nullptr) {
        st.status = err;
        return st;
      }
      if ((cfg & 0x8000u) != 0u) {
        conv_done = true;
        break;
      }
    }
    if (!conv_done) {
      st.status = "i2c_timeout";
      return st;
    }
    uint16_t raw_u16 = 0u;
    err = ads1115_read_reg_u16(ADS1115_REG_CONVERSION, &raw_u16);
    if (err != nullptr) {
      st.status = err;
      return st;
    }
    code_sum += static_cast<int64_t>(static_cast<int16_t>(raw_u16));
  }
  const double avg_code = static_cast<double>(code_sum) / static_cast<double>(HIL_ADS1115_SAMPLES);
  st.ready = true;
  st.raw_code = static_cast<int32_t>(std::lround(avg_code));
  st.voltage_v = avg_code * ADS1115_LSB_V;
  st.status = "ok";
#endif
  return st;
}

struct CaptureResult {
  uint32_t edges;
  uint32_t periods;
  uint64_t window_us;
  uint64_t end_us;
  double period_us;
  double duty_pct;
  int level_vote;
};

CaptureResult capture_pwm_window() {
  delayMicroseconds(CAPTURE_SETTLE_US);
  portENTER_CRITICAL(&g_cap_mux);
  g_seen_rise = false;
  g_high_open = false;
  g_last_rise_us = 0;
  g_edge_count = 0;
  g_high_count = 0;
  g_period_count = 0;
  g_high_sum_us = 0;
  g_period_sum_us = 0;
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
  portEXIT_CRITICAL(&g_cap_mux);

  if (vote_total == 0u) {
    vote_ones = gpio_get_level(static_cast<gpio_num_t>(PIN_CAPTURE_IN)) ? 1u : 0u;
    vote_total = 1u;
  }
  // Strict '>' fails safe to 0 (LOW / insulin-off) on any hypothetical even tie.
  const int level_vote = (vote_ones * 2u > vote_total) ? 1 : 0;
  const uint64_t window_us = t_end >= t_start ? static_cast<uint64_t>(t_end - t_start) : 0ULL;
  CaptureResult out = {edges, period_count, window_us, static_cast<uint64_t>(t_end), 0.0, 0.0, level_vote};
  if (period_count >= 2 && high_count >= 2 && period_sum_us > 0) {
    const double avg_period = static_cast<double>(period_sum_us) / static_cast<double>(period_count);
    const double avg_high = static_cast<double>(high_sum_us) / static_cast<double>(high_count);
    double pct = (avg_high / avg_period) * 100.0;
    if (pct < 0.0) {
      pct = 0.0;
    } else if (pct > 100.0) {
      pct = 100.0;
    }
    out.period_us = avg_period;
    out.duty_pct = pct;
  } else {
    out.period_us = 0.0;
    out.duty_pct = level_vote ? 100.0 : 0.0;
  }
  return out;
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

void restore_default_ctrl() {
  g_target_mg_dl = DEFAULT_G_TARGET_MG_DL;
  g_u_basal_mu_min = DEFAULT_U_BASAL_MU_MIN;
  g_kp = DEFAULT_KP_GAIN;
  g_kd = DEFAULT_KD_GAIN;
  g_k_iob = DEFAULT_K_IOB;
  g_iob_tau_min = DEFAULT_IOB_TAU_MIN;
  g_hypo_cutoff_mg_dl = DEFAULT_HYPO_CUTOFF_MG_DL;
  g_analog_settle_us = DEFAULT_ANALOG_SETTLE_US;
}

void update_iob_delivered(double u_delivered_mu_min) {
  const double excess = (u_delivered_mu_min > g_u_basal_mu_min)
                            ? (u_delivered_mu_min - g_u_basal_mu_min)
                            : 0.0;
  const double tau = g_iob_tau_min;
  const double e = std::exp(-DT_STEP_MIN / tau);
  const double s1_prev = g_s1_hat_mu;
  const double s2_prev = g_s2_hat_mu;
  const double s1_ss = excess * tau;
  const double s1_next = s1_ss + (s1_prev - s1_ss) * e;
  const double s2_next = s1_ss + (s2_prev - s1_ss + (s1_prev - s1_ss) * (DT_STEP_MIN / tau)) * e;
  g_s1_hat_mu = s1_next > 0.0 ? s1_next : 0.0;
  g_s2_hat_mu = s2_next > 0.0 ? s2_next : 0.0;
}

double compute_u_cmd(double g_mg_dl, long arm, double iso_u_mu_min, double *out_iob_mu) {
  const double iob_mu = g_s1_hat_mu + g_s2_hat_mu;
  *out_iob_mu = iob_mu;
  double u_cmd = g_u_basal_mu_min;
  if (arm == 0) {
    u_cmd = g_u_basal_mu_min;
  } else if (arm == 3) {
    // Hardware iso_dose replay arm (replaces SIL-only iso_dose on physical rig).
    if (iso_u_mu_min < 0.0) {
      u_cmd = 0.0;
    } else if (iso_u_mu_min > U_MAX_MU_MIN) {
      u_cmd = U_MAX_MU_MIN;
    } else {
      u_cmd = iso_u_mu_min;
    }
  } else {
    // arm == 1 (closed_loop_pd_iob) and arm == 2 (shuffled_glucose): identical PD+IOB law.
    const double err = g_mg_dl - g_target_mg_dl;
    const double dg_dt = g_has_prev_g ? ((g_mg_dl - g_prev_g) / DT_STEP_MIN) : 0.0;
    const double u_raw = g_u_basal_mu_min + g_kp * err + g_kd * dg_dt - g_k_iob * iob_mu;
    if (g_mg_dl < g_hypo_cutoff_mg_dl) {
      u_cmd = 0.0;
    } else if (u_raw < 0.0) {
      u_cmd = 0.0;
    } else if (u_raw > U_MAX_MU_MIN) {
      u_cmd = U_MAX_MU_MIN;
    } else {
      u_cmd = u_raw;
    }
  }
  g_prev_g = g_mg_dl;
  g_has_prev_g = true;
  return u_cmd;
}

bool parse_int_token(char **cursor, long *out_val, long min_v, long max_v) {
  while (**cursor == ' ' || **cursor == '\t') {
    ++(*cursor);
  }
  if (**cursor == '\0') {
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

bool parse_double_token(char **cursor, double *out_val, double min_v, double max_v) {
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
      return false;  // Reject C99 hex floating-point literals (e.g., 0x1p2).
    }
  }
  errno = 0;
  char *end = nullptr;
  const double val = std::strtod(tok, &end);
  if (errno != 0 || end == tok || (*end != ' ' && *end != '\t' && *end != '\0')) {
    return false;
  }
  if (!std::isfinite(val) || val < min_v || val > max_v) {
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
      "{\"ok\":true,\"cmd\":\"HELLO\",\"fw_schema\":\"%s\",\"mcu_arch\":\"esp32s3\","
      "\"chip_rev\":%u,\"cpu_mhz\":%u,\"flash_bytes\":%u,\"psram_bytes\":%u,"
      "\"firmware_sha256\":\"%s\",\"reset_reason\":\"%s\","
      "\"pins\":{\"pwm_out\":%d,\"capture_in\":%d},\"pwm_hz\":%u,\"pwm_bits\":%u,"
      "\"mac\":\"%s\",\"swarm_lib_version\":\"%s\",\"swarm_lib_commit\":\"%s\","
      "\"frame_mode\":\"%s\",\"crc_errors\":%llu,"
      "\"guard_min_hz\":%u,\"guard_max_hz\":%u,"
      "\"transport_mode\":\"%s\",\"edge_capture_enabled\":%s,\"analog_path_enabled\":%s,"
      "\"analog_settle_us\":%u,\"max_step\":%ld,\"session_fault_latched\":%s,"
      "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
      "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f}}",
      FW_SCHEMA_VERSION,
      static_cast<unsigned>(ESP.getChipRevision()),
      static_cast<unsigned>(ESP.getCpuFreqMHz()),
      static_cast<unsigned>(ESP.getFlashChipSize()),
      static_cast<unsigned>(ESP.getPsramSize()),
      sha,
      reset_reason_str(esp_reset_reason()),
      PIN_PWM_OUT,
      PIN_CAPTURE_IN,
      static_cast<unsigned>(PWM_FREQ_HZ),
      static_cast<unsigned>(PWM_RES_BITS),
      mac,
      SWARM_LIB_VERSION,
      SWARM_LIB_COMMIT,
      g_crc16_mode ? "crc16" : "raw",
      static_cast<unsigned long long>(g_frame_dec.crcErrors()),
      static_cast<unsigned>(GUARD_MIN_FREQ_HZ),
      static_cast<unsigned>(GUARD_MAX_FREQ_HZ),
      TRANSPORT_MODE_STR,
      EDGE_CAPTURE_ACTIVE ? "true" : "false",
      ANALOG_PATH_ENABLED ? "true" : "false",
      static_cast<unsigned>(g_analog_settle_us),
      MAX_STEP_INDEX,
      g_session_fault_latched ? "true" : "false",
      g_kp,
      g_kd,
      g_k_iob,
      g_iob_tau_min,
      g_hypo_cutoff_mg_dl,
      g_u_basal_mu_min,
      g_target_mg_dl);
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"HELLO\",\"err\":\"tx_overflow\"}");
  }
}

void handle_reset() {
  // Preserve active CTRL parameters and g_analog_settle_us across RESET so host
  // CTRL -> RESET -> STEP ordering never silently wipes patient u_basal_mu_min.
  g_has_prev_g = false;
  g_prev_g = 0.0;
  g_s1_hat_mu = 0.0;
  g_s2_hat_mu = 0.0;
  g_session_fault_latched = false;
  g_session_guard = cts::LoopbackGuard(make_loopback_cfg());
  pwm_set_freq_hw(PWM_FREQ_HZ);
  pwm_write_duty_hw(0);
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"RESET\",\"session_fault_latched\":false,"
      "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
      "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f},"
      "\"analog_settle_us\":%u}",
      g_kp,
      g_kd,
      g_k_iob,
      g_iob_tau_min,
      g_hypo_cutoff_mg_dl,
      g_u_basal_mu_min,
      g_target_mg_dl,
      static_cast<unsigned>(g_analog_settle_us));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"RESET\",\"err\":\"tx_overflow\"}");
  }
}

void handle_ctrl(char *args) {
  // CTRL RESET
  // CTRL <kp> <kd> <k_iob> <iob_tau_min> <hypo_cutoff_mg_dl> <u_basal_mu_min> [analog_settle_us]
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
      emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"trailing_args\"}");
      return;
    }
    restore_default_ctrl();
    const int n = std::snprintf(
        g_resp, sizeof(g_resp),
        "{\"ok\":true,\"cmd\":\"CTRL\",\"action\":\"reset\","
        "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
        "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f},"
        "\"analog_settle_us\":%u}",
        g_kp,
        g_kd,
        g_k_iob,
        g_iob_tau_min,
        g_hypo_cutoff_mg_dl,
        g_u_basal_mu_min,
        g_target_mg_dl,
        static_cast<unsigned>(g_analog_settle_us));
    if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
      emit_json(g_resp);
    } else {
      emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"tx_overflow\"}");
    }
    return;
  }

  double kp = 0.0, kd = 0.0, k_iob = 0.0, tau = 0.0, hypo = 0.0, u_b = 0.0;
  long settle_us = static_cast<long>(g_analog_settle_us);
  if (!parse_double_token(&p, &kp, 0.0, 5.0) ||
      !parse_double_token(&p, &kd, 0.0, 50.0) ||
      !parse_double_token(&p, &k_iob, 0.0, 1.0) ||
      !parse_double_token(&p, &tau, 10.0, 180.0) ||
      !parse_double_token(&p, &hypo, 50.0, 120.0) ||
      !parse_double_token(&p, &u_b, 0.0, U_MAX_MU_MIN)) {
    emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    const long min_settle = ANALOG_PATH_ENABLED ? static_cast<long>(MIN_ANALOG_SETTLE_US) : 0L;
    if (!parse_int_token(&p, &settle_us, min_settle, static_cast<long>(MAX_ANALOG_SETTLE_US)) ||
        (!ANALOG_PATH_ENABLED && settle_us > 0L &&
         settle_us < static_cast<long>(MIN_ANALOG_SETTLE_US))) {
      emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"bad_args\"}");
      return;
    }
    while (*p == ' ' || *p == '\t') {
      ++p;
    }
    if (*p != '\0') {
      emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"trailing_args\"}");
      return;
    }
  }
  g_kp = kp;
  g_kd = kd;
  g_k_iob = k_iob;
  g_iob_tau_min = tau;
  g_hypo_cutoff_mg_dl = hypo;
  g_u_basal_mu_min = u_b;
  g_analog_settle_us = static_cast<uint32_t>(settle_us);
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"CTRL\","
      "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
      "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f},"
      "\"analog_settle_us\":%u}",
      g_kp,
      g_kd,
      g_k_iob,
      g_iob_tau_min,
      g_hypo_cutoff_mg_dl,
      g_u_basal_mu_min,
      g_target_mg_dl,
      static_cast<unsigned>(g_analog_settle_us));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"tx_overflow\"}");
  }
}

void handle_selftest() {
  static const uint32_t kSweeps[5] = {0, 25, 50, 75, 100};
  const cts::LoopbackConfig guard_cfg = make_loopback_cfg();
  pwm_set_freq_hw(PWM_FREQ_HZ);

  size_t pos = 0;
  bool all_pass = true;
  int written = std::snprintf(g_resp, sizeof(g_resp), "{\"ok\":true,\"cmd\":\"SELFTEST\",\"points\":[");
  if (written < 0 || static_cast<size_t>(written) >= sizeof(g_resp)) {
    emit_json("{\"ok\":false,\"cmd\":\"SELFTEST\",\"err\":\"tx_overflow\"}");
    return;
  }
  pos = static_cast<size_t>(written);

  for (size_t i = 0; i < 5; ++i) {
    const double target_pct = static_cast<double>(kSweeps[i]);
    const uint32_t duty_hw = static_cast<uint32_t>(
        std::lround((target_pct / 100.0) * static_cast<double>(PWM_MAX_DUTY)));
    pwm_write_duty_hw(duty_hw);
    const CaptureResult cap = capture_pwm_window();
    const double cmd_pct = (static_cast<double>(duty_hw) / static_cast<double>(PWM_MAX_DUTY)) * 100.0;
    const double err_pct = std::fabs(cap.duty_pct - cmd_pct);

    const bool exact_low = (duty_hw == 0u);
    const bool exact_high = (duty_hw == PWM_MAX_DUTY);
    const bool near_low = (duty_hw > 0u && duty_hw < RAIL_MARGIN);
    const bool near_high = (duty_hw > PWM_MAX_DUTY - RAIL_MARGIN && duty_hw < PWM_MAX_DUTY);

    // Fresh LoopbackGuard per sweep point so one failing point does not mask subsequent points.
    cts::LoopbackGuard guard(guard_cfg);
    const char *guard_mode = "interior_pulse";
    bool rail_ok = true;
    bool edges_ok = true;
    bool freq_ok = true;

    if (exact_low || exact_high) {
      guard_mode = "rail_exact";
      const int expected_lvl = exact_high ? 1 : 0;
      rail_ok = (cap.level_vote == expected_lvl);
    } else if (near_low || near_high) {
      guard_mode = "rail_majority";
      const int expected_lvl = near_high ? 1 : 0;
      rail_ok = (cap.level_vote == expected_lvl);
    } else {
      guard_mode = "interior_pulse";
      guard.observePulseWindow(cap.edges, cap.window_us, cap.end_us);
      edges_ok = (cap.edges >= 6u);
      freq_ok = (cap.period_us >= PERIOD_MIN_US && cap.period_us <= PERIOD_MAX_US);
    }

    const bool pt_pass = !guard.latched() && rail_ok && edges_ok && freq_ok && (err_pct <= 2.5);
    if (!pt_pass) {
      all_pass = false;
    }

    written = std::snprintf(
        g_resp + pos, sizeof(g_resp) - pos,
        "%s{\"duty_cmd\":%.2f,\"duty_cap\":%.2f,\"edges\":%u,\"period_us\":%.1f,"
        "\"err_pct\":%.2f,\"guard_fault\":\"%s\",\"guard_mode\":\"%s\",\"pass\":%s}",
        i ? "," : "",
        cmd_pct,
        cap.duty_pct,
        static_cast<unsigned>(cap.edges),
        cap.period_us,
        err_pct,
        cts::loopbackFaultName(guard.fault()),
        guard_mode,
        pt_pass ? "true" : "false");
    if (written < 0 || static_cast<size_t>(written) >= sizeof(g_resp) - pos) {
      pwm_write_duty_hw(0);
      emit_json("{\"ok\":false,\"cmd\":\"SELFTEST\",\"err\":\"tx_overflow\"}");
      return;
    }
    pos += static_cast<size_t>(written);
  }

  pwm_write_duty_hw(0);
  written = std::snprintf(g_resp + pos, sizeof(g_resp) - pos, "],\"pass\":%s}", all_pass ? "true" : "false");
  if (written < 0 || static_cast<size_t>(written) >= sizeof(g_resp) - pos) {
    emit_json("{\"ok\":false,\"cmd\":\"SELFTEST\",\"err\":\"tx_overflow\"}");
    return;
  }
  emit_json(g_resp);
}

void handle_wdt_test() {
  // Controlled hardware task-watchdog reset test ONLY. On reboot, HELLO reports TASK_WDT.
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

void handle_step(char *args) {
  // STEP <seed> <step> <G_x100> <arm> <mode> [iso_u_x1000 (required when arm==3)]
  long seed = 0, step = 0, g_x100 = 0, arm = 0, mode = 0, iso_u_x1000 = 0;
  char *p = args;
  if (!parse_int_token(&p, &seed, 0, 2147483647L) ||
      !parse_int_token(&p, &step, 0, MAX_STEP_INDEX) ||
      !parse_int_token(&p, &g_x100, 0, 100000) ||
      !parse_int_token(&p, &arm, 0, 3) ||
      !parse_int_token(&p, &mode, 0, 3)) {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"bad_args\"}");
    return;
  }
  if (arm == 3) {
    if (!parse_int_token(&p, &iso_u_x1000, 0, 120000)) {
      emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"bad_args\"}");
      return;
    }
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"trailing_args\"}");
    return;
  }

  const double g_mg_dl = static_cast<double>(g_x100) / 100.0;
  const double iso_u_mu_min = static_cast<double>(iso_u_x1000) / 1000.0;
  double iob_mu_before = 0.0;

  const int64_t t0_us = esp_timer_get_time();
  const double u_cmd = compute_u_cmd(g_mg_dl, arm, iso_u_mu_min, &iob_mu_before);
  const uint32_t duty_cmd = static_cast<uint32_t>(std::lround((u_cmd / U_MAX_MU_MIN) * static_cast<double>(PWM_MAX_DUTY)));
  const int64_t t1_us = esp_timer_get_time();
  const uint32_t latency_us = static_cast<uint32_t>(t1_us >= t0_us ? (t1_us - t0_us) : 0);

  double u_drive = u_cmd;
  uint32_t duty_drive = duty_cmd;
  uint32_t step_fault_flag = 0u;
  if (mode == 1) {
    u_drive = 0.0;
    duty_drive = 0u;
  } else if (mode == 2) {
    u_drive = U_MAX_MU_MIN;
    duty_drive = PWM_MAX_DUTY;
  } else if (mode == 3) {
    pwm_set_freq_hw(PWM_FREQ_GLITCH_HZ);
  }

  if (!analog_dac_write_u(u_drive)) {
    step_fault_flag |= FAULT_ANALOG_NOT_READY;
  }
  pwm_write_duty_hw(duty_drive);
  const CaptureResult cap = capture_pwm_window();

  // Separate analog settle wait (>= 5 * rc_tau_ms for PWM_RC_ADS1115) without
  // blocking digital PWM capture timing on single_board_pwm.
  const uint64_t elapsed_after_drive_us = static_cast<uint64_t>(CAPTURE_SETTLE_US) + cap.window_us;
  if (ANALOG_PATH_ENABLED && static_cast<uint64_t>(g_analog_settle_us) > elapsed_after_drive_us) {
    const uint64_t rem_us = static_cast<uint64_t>(g_analog_settle_us) - elapsed_after_drive_us;
    const uint32_t rem_ms = static_cast<uint32_t>(rem_us / 1000ULL);
    const uint32_t rem_sub_us = static_cast<uint32_t>(rem_us % 1000ULL);
    if (rem_ms > 0u) {
      delay(rem_ms);
    }
    if (rem_sub_us > 0u) {
      delayMicroseconds(rem_sub_us);
    }
  }
  const AnalogReadStatus analog_st = analog_adc_read_ads1115();
  if (ANALOG_PATH_ENABLED && !analog_st.ready) {
    step_fault_flag |= FAULT_ANALOG_NOT_READY;
  }
  if (mode == 3) {
    pwm_set_freq_hw(PWM_FREQ_HZ);
    pwm_write_duty_hw(duty_drive);
  }

  const double duty_cmd_pct = (static_cast<double>(duty_cmd) / static_cast<double>(PWM_MAX_DUTY)) * 100.0;
  const bool exact_low = (duty_cmd == 0u);
  const bool exact_high = (duty_cmd == PWM_MAX_DUTY);
  const bool near_low = (duty_cmd > 0u && duty_cmd < RAIL_MARGIN);
  const bool near_high = (duty_cmd > PWM_MAX_DUTY - RAIL_MARGIN && duty_cmd < PWM_MAX_DUTY);

  const char *guard_mode = "interior_pulse";
  cts::LoopbackGuard step_guard(make_loopback_cfg());

  if (exact_low || exact_high) {
    guard_mode = "rail_exact";
    const int expected_lvl = exact_high ? 1 : 0;
    // 17-sample majority vote (cap.level_vote) guards exact rails against single-sample glitches.
    if (cap.level_vote != expected_lvl) {
      step_fault_flag |= FAULT_RAIL_MISMATCH;
      g_session_fault_latched = true;
    }
  } else if (near_low || near_high) {
    guard_mode = "rail_majority";
    const int expected_lvl = near_high ? 1 : 0;
    // Majority vote across 17 coprime-spaced (577 us) samples avoids single-instant notch and 1 kHz phase-lock errors.
    if (cap.level_vote != expected_lvl) {
      step_fault_flag |= FAULT_RAIL_MISMATCH;
      g_session_fault_latched = true;
    }
  } else {
    guard_mode = "interior_pulse";
    step_guard.observePulseWindow(cap.edges, cap.window_us, cap.end_us);
    g_session_guard.observePulseWindow(cap.edges, cap.window_us, cap.end_us);
    if (cap.edges == 0u) {
      step_fault_flag |= FAULT_NO_EDGES;
    }
    if (cap.period_us > 0.0 && (cap.period_us < PERIOD_MIN_US || cap.period_us > PERIOD_MAX_US)) {
      step_fault_flag |= FAULT_FREQ_DRIFT;
    }
    if (step_guard.fault() == cts::LoopbackFault::FreqDrift) {
      step_fault_flag |= FAULT_FREQ_DRIFT;
    }
    if (step_guard.latched() || g_session_guard.latched()) {
      g_session_fault_latched = true;
    }
  }

  if (std::fabs(cap.duty_pct - duty_cmd_pct) > 5.0) {
    step_fault_flag |= FAULT_DUTY_MISMATCH;
    g_session_fault_latched = true;
  }
  if ((step_fault_flag & (FAULT_NO_EDGES | FAULT_FREQ_DRIFT | FAULT_ANALOG_NOT_READY)) != 0u) {
    g_session_fault_latched = true;
  }

  const double u_eff = (cap.duty_pct / 100.0) * U_MAX_MU_MIN;
  update_iob_delivered(u_eff);

  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"STEP\",\"seed\":%ld,\"step\":%ld,\"arm\":%ld,\"mode\":%ld,"
      "\"u_cmd\":%.4f,\"u_drive\":%.4f,\"iob_mu\":%.4f,\"duty_cmd\":%u,\"duty_cap\":%.4f,"
      "\"edges\":%u,\"window_us\":%llu,\"period_us\":%.2f,\"u_eff\":%.4f,"
      "\"latency_us\":%u,\"step_fault_flag\":%u,\"session_fault_latched\":%s,"
      "\"guard_fault\":\"%s\",\"guard_mode\":\"%s\",\"transport_mode\":\"%s\","
      "\"analog_status\":\"%s\",\"adc_raw\":%ld,\"voltage_v\":%.4f,\"crc_errors\":%llu}",
      seed,
      step,
      arm,
      mode,
      u_cmd,
      u_drive,
      iob_mu_before,
      static_cast<unsigned>(duty_cmd),
      cap.duty_pct,
      static_cast<unsigned>(cap.edges),
      static_cast<unsigned long long>(cap.window_us),
      cap.period_us,
      u_eff,
      static_cast<unsigned>(latency_us),
      static_cast<unsigned>(step_fault_flag),
      g_session_fault_latched ? "true" : "false",
      cts::loopbackFaultName(step_guard.fault()),
      guard_mode,
      TRANSPORT_MODE_STR,
      analog_st.status,
      static_cast<long>(analog_st.raw_code),
      analog_st.voltage_v,
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"tx_overflow\"}");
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
  } else if (std::strncmp(line, "CTRL ", 5) == 0) {
    handle_ctrl(line + 5);
  } else if (std::strncmp(line, "FRAME ", 6) == 0) {
    handle_frame(line + 6);
  } else if (std::strncmp(line, "STEP ", 5) == 0) {
    handle_step(line + 5);
  } else if (line[0] != '\0') {
    emit_json("{\"ok\":false,\"err\":\"unknown_cmd\"}");
  }
}

}  // namespace

void setup() {
  Serial.begin(115200);
  pinMode(PIN_CAPTURE_IN, INPUT_PULLDOWN);
  attachInterrupt(digitalPinToInterrupt(PIN_CAPTURE_IN), on_capture_edge, CHANGE);
  pwm_init_hw();
#if defined(HIL_V2_TRANSPORT_PWM_RC_ADS1115) || defined(HIL_V2_TRANSPORT_MCP4725_ADS1115)
  Wire.setTimeOut(I2C_TIMEOUT_MS);
  Wire.begin(HIL_I2C_SDA_PIN, HIL_I2C_SCL_PIN, I2C_CLOCK_HZ);
#endif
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
        } else if (raw == '\n') {
          g_reported_frame_err = false;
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
      g_line_len = 0;
      g_line_overflow = false;
    } else if (g_line_len < LINE_BUF_CAP - 1) {
      g_line[g_line_len++] = static_cast<char>(raw);
    } else {
      g_line_overflow = true;
    }
  }
}
