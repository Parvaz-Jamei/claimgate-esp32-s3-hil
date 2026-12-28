// SPDX-License-Identifier: MIT
// Author: parvaz-jamie
// Dual-Board ESP32-S3 HIL v3 — Board 2 (MCPWM Dual-Channel Hardware Capture Guardian).
//
// Engineering inspiration only — NOT clinical validation, FDA/CE clearance,
// IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.
//
// Key upgrades over frozen Stage 2 dual_board2 (hil_dual_b2_v1, SHA ec11abac...):
// 1. Dual-channel MCPWM_UNIT_0 hardware capture (80 MHz APB = 12.5 ns/tick, 32-bit wrap 53.687 s):
//    GPIO1 routes simultaneously via ESP32-S3 GPIO Matrix to:
//      - MCPWM_CAP_0 (PWM0_CAP0_IN_IDX=166, MCPWM_POS_EDGE, prescale=1)
//      - MCPWM_CAP_1 (PWM0_CAP1_IN_IDX=167, MCPWM_NEG_EDGE, prescale=1)
//    Independent 32-bit hardware-latched registers eliminate the ~2.44-2.93 us
//    software CHANGE-ISR blind zone, rising/falling polarity asymmetry, and dc=1 blind FP.
// 2. MEASURE_ON_CHANGE <seq> <expected_x100_or_-1> <arm_timeout_ms>:
//    Anchors t_0 directly on the first physical GPIO1 transition (edge/period/duty change
//    or PWM->DC silence), eliminating ~29 ms host USB-serial pre-settling masking.
// 3. I2C bus recovery hardening: SCL driven LOW before SDA LOW (NXP UM10204 sec 3.1.16),
//    Wire.setTimeOut() called after Wire.begin(), configurable HIL_I2C_CLOCK_HZ,
//    i2c_recoveries counter, and defensive BadFormat '\n' reset.
// 4. ZERO rewiring vs Stage 2 (GPIO1, SDA=14, SCL=47|13, ADS1115 @ 0x48, 0xC3E3, 8x).
// 5. ZERO oracle leakage: MEASURE and MEASURE_ON_CHANGE never accept fault_mode!

#include <Arduino.h>
#include <CodonTraceSwarm.h>
#include <Wire.h>
#include <cts/LineFrame.h>
#include <cts/LoopbackGuard.h>
#include <cts/sensors/Ads1115.h>
#include <cts/sensors/Ads1115Wire.h>
#include <driver/gpio.h>
#include <driver/mcpwm.h>
#include <esp_rom_gpio.h>
#include <esp_system.h>
#include <esp_task_wdt.h>
#include <esp_timer.h>
#include <soc/gpio_sig_map.h>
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
#ifndef HIL_I2C_CLOCK_HZ
#define HIL_I2C_CLOCK_HZ 400000u
#endif
#ifndef HIL_ADS1115_ADDR
#define HIL_ADS1115_ADDR 0x48
#endif
#ifndef HIL_ADS1115_SAMPLES
#define HIL_ADS1115_SAMPLES 8
#endif

#if (HIL_I2C_SCL_PIN == 47) || (HIL_I2C_SDA_PIN == 47)
#pragma message("WARNING: GPIO47 is often wired to OV2640 camera DVP D1 on ESP32-S3-CAM N16R8; override with -DHIL_I2C_SCL_PIN=13 if a camera module is mounted.")
#endif

#if ((HIL_I2C_SDA_PIN >= 33) && (HIL_I2C_SDA_PIN <= 37)) || \
    ((HIL_I2C_SCL_PIN >= 33) && (HIL_I2C_SCL_PIN <= 37)) || \
    ((HIL_CAPTURE_IN_PIN >= 33) && (HIL_CAPTURE_IN_PIN <= 37))
#error "Guardian pins must NEVER use GPIO33-37 (Octal SPI PSRAM)."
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
#error "Guardian SDA, SCL, and capture pins must be distinct and must not touch GPIO21."
#endif
#if (HIL_ADS1115_SAMPLES < 1) || (HIL_ADS1115_SAMPLES > 32)
#error "HIL_ADS1115_SAMPLES must be in [1, 32]."
#endif
#if (HIL_ADS1115_ADDR < 0x48) || (HIL_ADS1115_ADDR > 0x4B)
#error "HIL_ADS1115_ADDR must be one of 0x48..0x4B."
#endif

namespace {

constexpr const char *FW_SCHEMA_VERSION = "hil_dual_b2_mcpwm_v2";
constexpr const char *BOARD_ROLE = "guardian_board2";
constexpr const char *SWARM_LIB_VERSION = "0.14.0";
constexpr const char *SWARM_LIB_COMMIT = "50f2d86";

constexpr int PIN_CAPTURE_IN = HIL_CAPTURE_IN_PIN;
constexpr uint32_t MCPWM_TICKS_PER_US = 80u;  // 80 MHz APB_CLK -> 12.5 ns/tick
constexpr uint32_t PWM_MAX_DUTY = 1023u;
constexpr uint32_t RAIL_MARGIN = 5u;
constexpr double U_MAX_MU_MIN = 120.0;

constexpr uint32_t CAPTURE_WINDOW_US = 10000u;  // 10 periods at 1 kHz
constexpr uint32_t NEAR_RAIL_VOTES = 17u;
constexpr uint32_t NEAR_RAIL_SAMPLE_SPACING_US = 577u;  // coprime to 1000 us
constexpr uint32_t GUARD_MIN_FREQ_HZ = 850u;
constexpr uint32_t GUARD_MAX_FREQ_HZ = 1150u;

constexpr uint16_t ADS1115_CFG_AIN0_4096_860SPS = cts::ads1115BuildSingleShotConfig(
    cts::Ads1115Mux::Ain0Gnd, cts::Ads1115Pga::Fs4096, cts::Ads1115DataRate::Dr860);
static_assert(ADS1115_CFG_AIN0_4096_860SPS == 0xC3E3u, "Unexpected ADS1115 config word");
constexpr uint32_t ADS1115_CONV_TIMEOUT_US = 5000u;
constexpr uint32_t I2C_CLOCK_HZ = static_cast<uint32_t>(HIL_I2C_CLOCK_HZ);
constexpr uint16_t I2C_TIMEOUT_MS = 50u;
constexpr uint32_t I2C_RECOVER_HALF_PERIOD_US = 5u;
constexpr uint32_t I2C_RECOVER_COOLDOWN_US = 500000u;
constexpr double ADS1115_ABS_MAX_V = 3.60;
constexpr double ADS1115_ABS_MIN_V = -0.05;
constexpr double BLIND_MIDSCALE_MARGIN_V = 0.30;

constexpr uint32_t DEFAULT_ANALOG_SETTLE_US = 50000u;
constexpr uint32_t MIN_ANALOG_SETTLE_US = 500u;  // Allow edge-anchored 0.5-2 ms RC transient probes
constexpr uint32_t MAX_ANALOG_SETTLE_US = 500000u;
constexpr double DEFAULT_DUTY_TOL_PCT = 5.0;
constexpr double DEFAULT_CH_DISAGREE_PCT = 5.0;
constexpr long DEFAULT_VREF_MV = 3300L;
constexpr long MIN_VREF_MV = 3000L;
constexpr long MAX_VREF_MV = 3600L;

constexpr uint32_t FAULT_NO_EDGES = 0x01u;
constexpr uint32_t FAULT_DUTY_MISMATCH = 0x02u;
constexpr uint32_t FAULT_FREQ_DRIFT = 0x04u;
constexpr uint32_t FAULT_CHANNEL_DISAGREE = 0x08u;
constexpr uint32_t FAULT_RAIL_MISMATCH = 0x10u;
constexpr uint32_t FAULT_ANALOG_NOT_READY = 0x20u;
constexpr uint32_t FAULT_ANALOG_OVERRANGE = 0x40u;

// Dual-channel MCPWM hardware capture state (80 MHz = 12.5 ns/tick, wraparound-safe).
// Per-channel timestamp buffers decouple pulse/notch reconstruction from ESP-IDF's
// shared CAP0-before-CAP1 ISR dispatch order (eliminates sub-2 us notch inversion).
constexpr size_t MAX_CAP_PER_CH = 128u;
portMUX_TYPE g_cap_mux = portMUX_INITIALIZER_UNLOCKED;
volatile bool g_cap_active = false;
volatile bool g_has_rise = false;
volatile bool g_has_fall = false;
volatile bool g_cap_overflow = false;
volatile uint32_t g_last_rise_tick = 0u;
volatile uint32_t g_rise_ticks[MAX_CAP_PER_CH];
volatile uint32_t g_fall_ticks[MAX_CAP_PER_CH];
volatile uint32_t g_rise_buf_len = 0u;
volatile uint32_t g_fall_buf_len = 0u;
volatile uint32_t g_edge_count = 0u;
volatile uint32_t g_rise_count = 0u;
volatile uint32_t g_fall_count = 0u;
volatile uint32_t g_period_count = 0u;
volatile uint32_t g_high_count = 0u;
volatile uint64_t g_period_sum_ticks = 0ULL;
volatile uint64_t g_high_sum_ticks = 0ULL;
volatile uint32_t g_period_min_ticks = UINT32_MAX;
volatile uint32_t g_period_max_ticks = 0u;
volatile uint32_t g_first_edge_tick = 0u;
volatile int64_t g_first_edge_us = 0;

// Change-watcher state (used by MEASURE_ON_CHANGE to anchor t_0 on GPIO1 transitions).
volatile bool g_watch_active = false;
volatile bool g_watch_triggered = false;
volatile int64_t g_watch_trigger_us = 0;
volatile int64_t g_watch_last_edge_us = 0;
volatile uint32_t g_watch_base_period_ticks = 0u;
volatile uint32_t g_watch_base_high_ticks = 0u;
volatile bool g_watch_base_has_pwm = false;
volatile uint32_t g_watch_rise_prev = 0u;
volatile bool g_watch_has_rise = false;
volatile uint32_t g_watch_fall_prev = 0u;
volatile bool g_watch_has_fall = false;

int64_t g_last_i2c_recover_us = -static_cast<int64_t>(I2C_RECOVER_COOLDOWN_US);
uint32_t g_i2c_recoveries = 0u;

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

constexpr size_t LINE_BUF_CAP = 256u;
constexpr size_t RESP_BUF_CAP = 1536u;
constexpr size_t FRAMED_BUF_CAP = RESP_BUF_CAP + 16u;
char g_line[LINE_BUF_CAP];
size_t g_line_len = 0u;
bool g_line_overflow = false;
char g_resp[RESP_BUF_CAP];
char g_framed[FRAMED_BUF_CAP];
bool g_crc16_mode = false;
bool g_reported_frame_err = false;
cts::LineFrameDecoder<LINE_BUF_CAP> g_frame_dec;

// Signed modular difference helper: true iff tick_b occurred strictly after tick_a
// within half the 32-bit timer span (< 26.84 s at 80 MHz).
inline bool IRAM_ATTR tick_after(uint32_t tick_b, uint32_t tick_a) {
  return static_cast<int32_t>(tick_b - tick_a) > 0;
}

bool IRAM_ATTR on_mcpwm_cap_isr(
    mcpwm_unit_t /*unit*/,
    mcpwm_capture_channel_id_t cap_ch,
    const cap_event_data_t *edata,
    void * /*user_data*/) {
  if (edata == nullptr) {
    return false;
  }
  const uint32_t tick = edata->cap_value;
  const bool is_rise = (cap_ch == MCPWM_SELECT_CAP0);
  const int64_t now_us = esp_timer_get_time();

  portENTER_CRITICAL_ISR(&g_cap_mux);
  if (g_watch_active && !g_watch_triggered) {
    g_watch_last_edge_us = now_us;
    if (!g_watch_base_has_pwm) {
      // DC -> PWM transition: anchor immediately on the first hardware edge.
      g_watch_triggered = true;
      g_watch_trigger_us = now_us;
    } else if (is_rise) {
      if (g_watch_has_rise) {
        const uint32_t p_ticks = tick - g_watch_rise_prev;
        const int32_t dp = static_cast<int32_t>(p_ticks) -
                           static_cast<int32_t>(g_watch_base_period_ticks);
        // Trigger on >50 us (4000 ticks) period shift.
        if (dp > 4000 || dp < -4000) {
          g_watch_triggered = true;
          g_watch_trigger_us = now_us;
        }
      }
      g_watch_rise_prev = tick;
      g_watch_has_rise = true;
    } else {
      if (g_watch_has_rise && tick_after(tick, g_watch_rise_prev)) {
        const uint32_t h_ticks = tick - g_watch_rise_prev;
        const int32_t dh = static_cast<int32_t>(h_ticks) -
                           static_cast<int32_t>(g_watch_base_high_ticks);
        // Trigger on >5 us (400 ticks) high-width shift (>0.5% at 1 kHz).
        if (dh > 400 || dh < -400) {
          g_watch_triggered = true;
          g_watch_trigger_us = now_us;
        }
      }
      g_watch_fall_prev = tick;
      g_watch_has_fall = true;
    }
  }

  if (!g_cap_active) {
    portEXIT_CRITICAL_ISR(&g_cap_mux);
    return false;
  }

  if (g_edge_count == 0u) {
    g_first_edge_tick = tick;
    g_first_edge_us = now_us;
  }
  ++g_edge_count;

  if (is_rise) {
    ++g_rise_count;
    if (g_rise_buf_len < MAX_CAP_PER_CH) {
      g_rise_ticks[g_rise_buf_len++] = tick;
    } else {
      g_cap_overflow = true;
    }
    if (g_has_rise && tick_after(tick, g_last_rise_tick)) {
      const uint32_t p_ticks = tick - g_last_rise_tick;
      g_period_sum_ticks += static_cast<uint64_t>(p_ticks);
      ++g_period_count;
      if (p_ticks < g_period_min_ticks) {
        g_period_min_ticks = p_ticks;
      }
      if (p_ticks > g_period_max_ticks) {
        g_period_max_ticks = p_ticks;
      }
    }
    g_last_rise_tick = tick;
    g_has_rise = true;
  } else {
    ++g_fall_count;
    if (g_fall_buf_len < MAX_CAP_PER_CH) {
      g_fall_ticks[g_fall_buf_len++] = tick;
    } else {
      g_cap_overflow = true;
    }
    // Keep ARM_WATCH baseline high-width summary available when baseline PWM runs.
    if (g_has_rise && tick_after(tick, g_last_rise_tick)) {
      const uint32_t h_ticks = tick - g_last_rise_tick;
      g_high_sum_ticks += static_cast<uint64_t>(h_ticks);
      ++g_high_count;
    }
    g_has_fall = true;
  }
  portEXIT_CRITICAL_ISR(&g_cap_mux);
  return false;
}

void init_mcpwm_capture() {
  pinMode(PIN_CAPTURE_IN, INPUT_PULLDOWN);
  // Route single physical GPIO1 to BOTH CAP0 (POS) and CAP1 (NEG) via ESP32-S3 GPIO Matrix.
  esp_rom_gpio_pad_select_gpio(static_cast<uint32_t>(PIN_CAPTURE_IN));
  gpio_set_direction(static_cast<gpio_num_t>(PIN_CAPTURE_IN), GPIO_MODE_INPUT);
  gpio_pulldown_en(static_cast<gpio_num_t>(PIN_CAPTURE_IN));
  gpio_pullup_dis(static_cast<gpio_num_t>(PIN_CAPTURE_IN));
  gpio_matrix_in(static_cast<uint32_t>(PIN_CAPTURE_IN), PWM0_CAP0_IN_IDX, false);
  gpio_matrix_in(static_cast<uint32_t>(PIN_CAPTURE_IN), PWM0_CAP1_IN_IDX, false);

  mcpwm_capture_config_t cap0_cfg = {};
  cap0_cfg.cap_edge = MCPWM_POS_EDGE;
  cap0_cfg.cap_prescale = 1u;  // 80 MHz / 1 = 12.5 ns/tick
  cap0_cfg.capture_cb = on_mcpwm_cap_isr;
  cap0_cfg.user_data = nullptr;
  mcpwm_capture_enable_channel(MCPWM_UNIT_0, MCPWM_SELECT_CAP0, &cap0_cfg);

  mcpwm_capture_config_t cap1_cfg = {};
  cap1_cfg.cap_edge = MCPWM_NEG_EDGE;
  cap1_cfg.cap_prescale = 1u;
  cap1_cfg.capture_cb = on_mcpwm_cap_isr;
  cap1_cfg.user_data = nullptr;
  mcpwm_capture_enable_channel(MCPWM_UNIT_0, MCPWM_SELECT_CAP1, &cap1_cfg);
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

// Strict NXP UM10204 sec 3.1.16 9-clock bus clear with SCL LOW before SDA LOW STOP.
void i2c_bus_clear_um10204(int sda_pin, int scl_pin, uint32_t half_period_us) {
  const gpio_num_t sda = static_cast<gpio_num_t>(sda_pin);
  const gpio_num_t scl = static_cast<gpio_num_t>(scl_pin);
  gpio_set_level(sda, 1);
  gpio_set_level(scl, 1);
  gpio_set_direction(sda, GPIO_MODE_INPUT_OUTPUT_OD);
  gpio_set_direction(scl, GPIO_MODE_INPUT_OUTPUT_OD);
  gpio_pullup_en(sda);
  gpio_pullup_en(scl);
  delayMicroseconds(half_period_us);
  for (int i = 0; i < 9; ++i) {
    if (gpio_get_level(sda) != 0) {
      break;
    }
    gpio_set_level(scl, 0);
    delayMicroseconds(half_period_us);
    gpio_set_level(scl, 1);
    delayMicroseconds(half_period_us);
  }
  // Strict STOP generation: pull SCL LOW first so driving SDA LOW never emits START.
  gpio_set_level(scl, 0);
  delayMicroseconds(half_period_us);
  gpio_set_level(sda, 0);
  delayMicroseconds(half_period_us);
  gpio_set_level(scl, 1);
  delayMicroseconds(half_period_us);
  gpio_set_level(sda, 1);
  delayMicroseconds(half_period_us);
  gpio_set_direction(sda, GPIO_MODE_INPUT);
  gpio_set_direction(scl, GPIO_MODE_INPUT);
}

void i2c_try_recover_after_error() {
  const int64_t now_us = esp_timer_get_time();
  if (now_us - g_last_i2c_recover_us < static_cast<int64_t>(I2C_RECOVER_COOLDOWN_US)) {
    return;
  }
  g_last_i2c_recover_us = now_us;
  ++g_i2c_recoveries;
  Wire.end();
  i2c_bus_clear_um10204(HIL_I2C_SDA_PIN, HIL_I2C_SCL_PIN, I2C_RECOVER_HALF_PERIOD_US);
  Wire.begin(HIL_I2C_SDA_PIN, HIL_I2C_SCL_PIN, I2C_CLOCK_HZ);
  Wire.setTimeOut(I2C_TIMEOUT_MS);
}

struct AnalogReadStatus {
  bool ready;
  int32_t raw_code;
  double voltage_v;
  const char *status;
};

const char *ads1115_status_to_wire(cts::Ads1115Status status) {
  switch (status) {
    case cts::Ads1115Status::Ok:
      return "ok";
    case cts::Ads1115Status::Nack:
      return "i2c_nack";
    case cts::Ads1115Status::Timeout:
      return "i2c_timeout";
    case cts::Ads1115Status::ShortRead:
      return "i2c_short_read";
    default:
      return cts::ads1115StatusName(status);
  }
}

AnalogReadStatus analog_adc_read_ads1115_n(uint8_t samples) {
  cts::Ads1115Config cfg;
  cfg.address = static_cast<uint8_t>(HIL_ADS1115_ADDR);
  cfg.mux = cts::Ads1115Mux::Ain0Gnd;
  cfg.pga = cts::Ads1115Pga::Fs4096;
  cfg.dataRate = cts::Ads1115DataRate::Dr860;
  cfg.timeoutUs = ADS1115_CONV_TIMEOUT_US;
  cfg.pollIntervalUs = 100u;

  cts::Ads1115Reading reading;
  const cts::Ads1115Status status = cts::ads1115WireReadAveraged(
      Wire, cfg, samples, reading);
  AnalogReadStatus st = {false, 0, 0.0, ads1115_status_to_wire(status)};
  if (status != cts::Ads1115Status::Ok) {
    i2c_try_recover_after_error();
    return st;
  }
  st.ready = true;
  st.raw_code = static_cast<int32_t>(reading.raw);
  st.voltage_v = reading.millivolts / 1000.0;
  st.status = "ok";
  return st;
}

AnalogReadStatus analog_adc_read_ads1115() {
  return analog_adc_read_ads1115_n(static_cast<uint8_t>(HIL_ADS1115_SAMPLES));
}

struct CaptureResult {
  uint32_t edges;
  uint32_t rises;
  uint32_t falls;
  uint32_t periods;
  uint64_t period_sum_ticks;
  uint64_t period_sum_us;
  uint32_t period_min_ticks;
  uint32_t period_max_ticks;
  uint32_t period_min_us;
  uint32_t period_max_us;
  uint32_t high_min_ticks;
  uint32_t high_max_ticks;
  uint32_t low_min_ticks;
  uint64_t high_sum_ticks;
  uint32_t high_count;
  uint64_t window_us;
  uint64_t end_us;
  double period_us;
  double freq_hz;
  double duty_pct;
  int level_vote;
  bool cap_overflow;
};

CaptureResult capture_pwm_window() {
  static uint32_t r_buf[MAX_CAP_PER_CH];
  static uint32_t f_buf[MAX_CAP_PER_CH];

  portENTER_CRITICAL(&g_cap_mux);
  g_has_rise = false;
  g_has_fall = false;
  g_cap_overflow = false;
  g_last_rise_tick = 0u;
  g_rise_buf_len = 0u;
  g_fall_buf_len = 0u;
  g_edge_count = 0u;
  g_rise_count = 0u;
  g_fall_count = 0u;
  g_period_count = 0u;
  g_high_count = 0u;
  g_period_sum_ticks = 0ULL;
  g_high_sum_ticks = 0ULL;
  g_period_min_ticks = UINT32_MAX;
  g_period_max_ticks = 0u;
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
    delayMicroseconds(10);
  }
  const int64_t t_end = esp_timer_get_time();

  portENTER_CRITICAL(&g_cap_mux);
  g_cap_active = false;
  const uint32_t edges = g_edge_count;
  const uint32_t rises = g_rise_count;
  const uint32_t falls = g_fall_count;
  const uint32_t n_r = g_rise_buf_len;
  const uint32_t n_f = g_fall_buf_len;
  const bool cap_overflow = g_cap_overflow;
  uint32_t period_count = g_period_count;
  uint64_t period_sum_ticks = g_period_sum_ticks;
  uint32_t period_min_raw = g_period_min_ticks;
  uint32_t period_max_raw = g_period_max_ticks;
  for (uint32_t i = 0u; i < n_r; ++i) {
    r_buf[i] = g_rise_ticks[i];
  }
  for (uint32_t j = 0u; j < n_f; ++j) {
    f_buf[j] = g_fall_ticks[j];
  }
  portEXIT_CRITICAL(&g_cap_mux);

  // Chronological two-pointer merge of hardware-latched rising (CAP0) and falling (CAP1)
  // timestamps. Immune to CAP0-before-CAP1 ISR dispatch order on sub-2 us notches/pulses.
  uint32_t high_min_raw = UINT32_MAX;
  uint32_t high_max_raw = 0u;
  uint32_t low_min_raw = UINT32_MAX;
  uint64_t high_sum_ticks = 0ULL;
  uint32_t high_count = 0u;
  uint32_t low_count = 0u;

  if (!cap_overflow && (n_r > 0u || n_f > 0u)) {
    period_count = 0u;
    period_sum_ticks = 0ULL;
    period_min_raw = UINT32_MAX;
    period_max_raw = 0u;

    bool have_prev_rise = false;
    uint32_t prev_rise_tick = 0u;
    bool have_prev = false;
    bool prev_is_rise = false;
    uint32_t prev_tick = 0u;
    uint32_t ir = 0u;
    uint32_t jf = 0u;

    while (ir < n_r || jf < n_f) {
      bool take_rise = false;
      if (ir < n_r && jf < n_f) {
        take_rise = tick_after(f_buf[jf], r_buf[ir]);
      } else {
        take_rise = (ir < n_r);
      }
      const uint32_t tick = take_rise ? r_buf[ir++] : f_buf[jf++];
      if (take_rise) {
        if (have_prev_rise && tick_after(tick, prev_rise_tick)) {
          const uint32_t p_ticks = tick - prev_rise_tick;
          period_sum_ticks += static_cast<uint64_t>(p_ticks);
          ++period_count;
          if (p_ticks < period_min_raw) {
            period_min_raw = p_ticks;
          }
          if (p_ticks > period_max_raw) {
            period_max_raw = p_ticks;
          }
        }
        if (have_prev && !prev_is_rise && tick_after(tick, prev_tick)) {
          const uint32_t l_ticks = tick - prev_tick;
          if (l_ticks < low_min_raw) {
            low_min_raw = l_ticks;
          }
          ++low_count;
        }
        prev_rise_tick = tick;
        have_prev_rise = true;
      } else {
        if (have_prev && prev_is_rise && tick_after(tick, prev_tick)) {
          const uint32_t h_ticks = tick - prev_tick;
          high_sum_ticks += static_cast<uint64_t>(h_ticks);
          ++high_count;
          if (h_ticks < high_min_raw) {
            high_min_raw = h_ticks;
          }
          if (h_ticks > high_max_raw) {
            high_max_raw = h_ticks;
          }
        }
      }
      have_prev = true;
      prev_is_rise = take_rise;
      prev_tick = tick;
    }
  }

  if (vote_total == 0u) {
    vote_ones = gpio_get_level(static_cast<gpio_num_t>(PIN_CAPTURE_IN)) ? 1u : 0u;
    vote_total = 1u;
  }
  const int level_vote = (vote_ones * 2u > vote_total) ? 1 : 0;
  const uint64_t window_us = t_end >= t_start ? static_cast<uint64_t>(t_end - t_start) : 0ULL;
  const uint32_t p_min_t = (period_count >= 1u) ? period_min_raw : 0u;
  const uint32_t p_max_t = (period_count >= 1u) ? period_max_raw : 0u;
  const uint32_t h_min_t = (high_count >= 1u) ? high_min_raw : 0u;
  const uint32_t h_max_t = (high_count >= 1u) ? high_max_raw : 0u;
  const uint32_t l_min_t = (low_count >= 1u) ? low_min_raw : 0u;
  const uint64_t p_sum_us = period_sum_ticks / MCPWM_TICKS_PER_US;
  const uint32_t p_min_us = p_min_t / MCPWM_TICKS_PER_US;
  const uint32_t p_max_us = (p_max_t + MCPWM_TICKS_PER_US - 1u) / MCPWM_TICKS_PER_US;

  CaptureResult out = {edges, rises, falls, period_count, period_sum_ticks, p_sum_us,
                       p_min_t, p_max_t, p_min_us, p_max_us, h_min_t, h_max_t, l_min_t,
                       high_sum_ticks, high_count, window_us, static_cast<uint64_t>(t_end),
                       0.0, 0.0, 0.0, level_vote, cap_overflow};
  if (period_count >= 1u && period_sum_ticks > 0ULL) {
    const double avg_period_ticks =
        static_cast<double>(period_sum_ticks) / static_cast<double>(period_count);
    out.period_us = avg_period_ticks / static_cast<double>(MCPWM_TICKS_PER_US);
    out.freq_hz = (out.period_us > 0.0) ? (1000000.0 / out.period_us) : 0.0;
    if (high_count >= 1u) {
      const double avg_high_ticks =
          static_cast<double>(high_sum_ticks) / static_cast<double>(high_count);
      double pct = (avg_high_ticks / avg_period_ticks) * 100.0;
      out.duty_pct = pct < 0.0 ? 0.0 : (pct > 100.0 ? 100.0 : pct);
    } else {
      out.duty_pct = level_vote ? 100.0 : 0.0;
    }
  } else {
    out.duty_pct = level_vote ? 100.0 : 0.0;
  }
  return out;
}

bool observe_capture_window(cts::LoopbackGuard &guard, const CaptureResult &cap) {
  bool window_ok = false;
  if (cap.periods >= 1u && cap.period_sum_us > 0ULL) {
    window_ok = guard.observePulseWindow(
        2ULL * static_cast<uint64_t>(cap.periods), cap.period_sum_us, cap.end_us);
  } else {
    window_ok = guard.observePulseWindow(cap.edges, cap.window_us, cap.end_us);
  }
  const bool cycles_ok = guard.observeCyclePeriods(
      cap.periods, cap.period_sum_us, cap.period_min_us, cap.period_max_us, cap.end_us);
  return window_ok && cycles_ok;
}

const char *reset_reason_str(esp_reset_reason_t r) {
  switch (r) {
    case ESP_RST_POWERON: return "POWERON";
    case ESP_RST_SW: return "SW";
    case ESP_RST_PANIC: return "PANIC";
    case ESP_RST_INT_WDT: return "INT_WDT";
    case ESP_RST_TASK_WDT: return "TASK_WDT";
    case ESP_RST_WDT: return "WDT";
    case ESP_RST_DEEPSLEEP: return "DEEPSLEEP";
    case ESP_RST_BROWNOUT: return "BROWNOUT";
    case ESP_RST_SDIO: return "SDIO";
#ifdef ESP_RST_USB
    case ESP_RST_USB: return "USB";
#endif
#ifdef ESP_RST_JTAG
    case ESP_RST_JTAG: return "JTAG";
#endif
    default: return "UNKNOWN";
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
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) ? g_resp : "{\"ok\":false,\"err\":\"frame_err\"}");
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
  if (*tok == '\0' || *tok == '+' ||
      !((tok[0] >= '0' && tok[0] <= '9') || tok[0] == '-' || tok[0] == '.')) {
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

void run_measure_core(
    const char *cmd_name,
    long seq,
    long expected_x100,
    bool edge_anchored_req,
    bool edge_anchored_hit,
    uint32_t wait_for_edge_us,
    int64_t t0_us) {
  const bool blind = (expected_x100 < 0L);
  const double expected_pct = blind ? -1.0 : (static_cast<double>(expected_x100) / 100.0);
  const double vref_v = static_cast<double>(g_vref_mv) / 1000.0;

  // Wait exact analog_settle_us relative to t0_us (hardware edge if edge_anchored_hit).
  const int64_t target_us = t0_us + static_cast<int64_t>(g_analog_settle_us);
  const int64_t rem_us = target_us - esp_timer_get_time();
  if (rem_us > 0) {
    delay_us_split(static_cast<uint32_t>(rem_us));
  }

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
    duty_pct_analog = raw_duty_a < 0.0 ? 0.0 : (raw_duty_a > 100.0 ? 100.0 : raw_duty_a);
    cross_delta_pct = std::fabs(duty_pct_analog - cap.duty_pct);
    if (cross_delta_pct > g_ch_disagree_pct) {
      step_fault_flag |= FAULT_CHANNEL_DISAGREE;
    }
  }

  cts::LoopbackGuard cycle_guard(make_loopback_cfg());
  const bool cycles_ok = cycle_guard.observeCyclePeriods(
      cap.periods, cap.period_sum_us, cap.period_min_us, cap.period_max_us, cap.end_us);

  if (blind) {
    if (cap.edges == 0u) {
      if (analog_st.ready &&
          analog_st.voltage_v >= BLIND_MIDSCALE_MARGIN_V &&
          analog_st.voltage_v <= (vref_v - BLIND_MIDSCALE_MARGIN_V)) {
        step_fault_flag |= FAULT_NO_EDGES;
      }
    } else {
      if (!cycles_ok) {
        step_fault_flag |= FAULT_FREQ_DRIFT;
      } else if (cap.edges < 6u && analog_st.ready &&
                 analog_st.voltage_v >= BLIND_MIDSCALE_MARGIN_V &&
                 analog_st.voltage_v <= (vref_v - BLIND_MIDSCALE_MARGIN_V)) {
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
      if (cap.edges >= 2u && !cycles_ok) {
        step_fault_flag |= FAULT_FREQ_DRIFT;
      }
    } else if (near_low || near_high) {
      guard_mode = "rail_majority";
      const int expected_lvl = near_high ? 1 : 0;
      if (cap.level_vote != expected_lvl) {
        step_fault_flag |= FAULT_RAIL_MISMATCH;
      }
      if (!cycles_ok) {
        step_fault_flag |= FAULT_FREQ_DRIFT;
      }
    } else {
      guard_mode = "interior_pulse";
      const bool obs_ok = observe_capture_window(step_guard, cap);
      (void)observe_capture_window(g_session_guard, cap);
      if (cap.edges == 0u) {
        step_fault_flag |= FAULT_NO_EDGES;
      }
      if (!cycles_ok || !obs_ok || step_guard.fault() == cts::LoopbackFault::FreqDrift) {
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
  if (step_guard.health().periodOutOfBounds ||
      (step_guard.fault() == cts::LoopbackFault::None &&
       (step_fault_flag & FAULT_FREQ_DRIFT) != 0u &&
       cycle_guard.health().periodOutOfBounds)) {
    guard_fault_str = "period_oob";
  } else if (step_guard.fault() == cts::LoopbackFault::None &&
             (step_fault_flag & FAULT_FREQ_DRIFT) != 0u) {
    guard_fault_str = "freq_drift";
  }

  const double u_meas_digital = (cap.duty_pct / 100.0) * U_MAX_MU_MIN;
  const double u_meas_analog = analog_st.ready ? ((duty_pct_analog / 100.0) * U_MAX_MU_MIN) : 0.0;

  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"%s\",\"role\":\"%s\",\"capture_engine\":\"mcpwm_dual_80mhz\","
      "\"seq\":%ld,\"blind\":%s,"
      "\"edges\":%u,\"rises\":%u,\"falls\":%u,\"window_us\":%llu,"
      "\"periods\":%u,\"period_sum_ticks\":%llu,\"period_sum_us\":%llu,"
      "\"period_min_ticks\":%u,\"period_max_ticks\":%u,"
      "\"period_min_us\":%u,\"period_max_us\":%u,"
      "\"high_min_ticks\":%u,\"high_max_ticks\":%u,\"low_min_ticks\":%u,"
      "\"period_us\":%.3f,\"freq_hz\":%.3f,\"duty_pct_digital\":%.4f,\"level_vote\":%d,"
      "\"analog_status\":\"%s\",\"adc_raw\":%ld,\"voltage_v\":%.5f,"
      "\"duty_pct_analog\":%.4f,\"u_meas_digital_mu_min\":%.4f,"
      "\"u_meas_analog_mu_min\":%.4f,\"cross_channel_delta_pct\":%.4f,"
      "\"step_fault_flag\":%u,\"session_fault_latched\":%s,"
      "\"guard_fault\":\"%s\",\"guard_mode\":\"%s\","
      "\"settle_us\":%u,\"meas_duration_us\":%u,"
      "\"edge_anchored\":%s,\"wait_for_edge_us\":%u,\"cap_overflow\":%s,"
      "\"i2c_recoveries\":%u,\"crc_errors\":%llu}",
      cmd_name,
      BOARD_ROLE,
      seq,
      blind ? "true" : "false",
      static_cast<unsigned>(cap.edges),
      static_cast<unsigned>(cap.rises),
      static_cast<unsigned>(cap.falls),
      static_cast<unsigned long long>(cap.window_us),
      static_cast<unsigned>(cap.periods),
      static_cast<unsigned long long>(cap.period_sum_ticks),
      static_cast<unsigned long long>(cap.period_sum_us),
      static_cast<unsigned>(cap.period_min_ticks),
      static_cast<unsigned>(cap.period_max_ticks),
      static_cast<unsigned>(cap.period_min_us),
      static_cast<unsigned>(cap.period_max_us),
      static_cast<unsigned>(cap.high_min_ticks),
      static_cast<unsigned>(cap.high_max_ticks),
      static_cast<unsigned>(cap.low_min_ticks),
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
      edge_anchored_req ? (edge_anchored_hit ? "true" : "false") : "false",
      static_cast<unsigned>(wait_for_edge_us),
      cap.cap_overflow ? "true" : "false",
      static_cast<unsigned>(g_i2c_recoveries),
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"MEASURE\",\"err\":\"tx_overflow\"}");
}

void handle_hello() {
  char sha[65];
  char mac[18];
  format_firmware_sha256(sha);
  format_mac(mac);
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"HELLO\",\"fw_schema\":\"%s\",\"role\":\"%s\","
      "\"capture_engine\":\"mcpwm_dual_80mhz\",\"mcpwm_ticks_per_us\":%u,"
      "\"mcu_arch\":\"esp32s3\",\"chip_rev\":%u,\"cpu_mhz\":%u,"
      "\"flash_bytes\":%u,\"psram_bytes\":%u,\"firmware_sha256\":\"%s\","
      "\"reset_reason\":\"%s\",\"mac\":\"%s\","
      "\"capture_pin\":%d,\"i2c_sda_pin\":%d,\"i2c_scl_pin\":%d,\"i2c_clock_hz\":%u,"
      "\"ads1115_addr\":\"0x%02X\",\"ads1115_samples\":%d,"
      "\"ads1115_cfg_hex\":\"0x%04X\",\"guard_min_hz\":%u,\"guard_max_hz\":%u,"
      "\"near_rail_votes\":%u,\"near_rail_spacing_us\":%u,"
      "\"swarm_lib_version\":\"%s\",\"swarm_lib_commit\":\"%s\","
      "\"i2c_recoveries\":%u,\"frame_mode\":\"%s\",\"crc_errors\":%llu,"
      "\"format_errors\":%llu,\"overflows\":%llu,\"session_fault_latched\":%s,"
      "\"cfg\":{\"analog_settle_us\":%u,\"duty_tol_pct\":%.4f,"
      "\"ch_disagree_pct\":%.4f,\"vref_mv\":%ld}}",
      FW_SCHEMA_VERSION,
      BOARD_ROLE,
      static_cast<unsigned>(MCPWM_TICKS_PER_US),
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
      static_cast<unsigned>(I2C_CLOCK_HZ),
      static_cast<unsigned>(HIL_ADS1115_ADDR),
      HIL_ADS1115_SAMPLES,
      static_cast<unsigned>(ADS1115_CFG_AIN0_4096_860SPS),
      static_cast<unsigned>(GUARD_MIN_FREQ_HZ),
      static_cast<unsigned>(GUARD_MAX_FREQ_HZ),
      static_cast<unsigned>(NEAR_RAIL_VOTES),
      static_cast<unsigned>(NEAR_RAIL_SAMPLE_SPACING_US),
      SWARM_LIB_VERSION,
      SWARM_LIB_COMMIT,
      static_cast<unsigned>(g_i2c_recoveries),
      g_crc16_mode ? "crc16" : "raw",
      static_cast<unsigned long long>(g_frame_dec.crcErrors()),
      static_cast<unsigned long long>(g_frame_dec.formatErrors()),
      static_cast<unsigned long long>(g_frame_dec.overflows()),
      g_session_fault_latched ? "true" : "false",
      static_cast<unsigned>(g_analog_settle_us),
      g_duty_tol_pct,
      g_ch_disagree_pct,
      g_vref_mv);
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"HELLO\",\"err\":\"tx_overflow\"}");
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
      "{\"ok\":true,\"cmd\":\"SELFTEST\",\"role\":\"%s\",\"capture_engine\":\"mcpwm_dual_80mhz\","
      "\"capture_pin\":%d,\"i2c_sda_pin\":%d,\"i2c_scl_pin\":%d,"
      "\"ads1115_addr\":\"0x%02X\",\"analog_status\":\"%s\","
      "\"adc_raw\":%ld,\"ads1115_voltage_v\":%.5f,\"overrange\":%s,"
      "\"gpio1_level_vote\":%d,\"gpio1_edges\":%u,\"i2c_recoveries\":%u,\"pass\":%s}",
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
      static_cast<unsigned>(g_i2c_recoveries),
      pass ? "true" : "false");
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"SELFTEST\",\"err\":\"tx_overflow\"}");
}

void handle_reset() {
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
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"RESET\",\"err\":\"tx_overflow\"}");
}

void handle_cfg(char *args) {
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
    emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                  ? g_resp
                  : "{\"ok\":false,\"cmd\":\"CFG\",\"err\":\"tx_overflow\"}");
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
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"CFG\",\"err\":\"tx_overflow\"}");
}

void handle_measure(char *args) {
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
  const int64_t t0_us = esp_timer_get_time();
  run_measure_core("MEASURE", seq, expected_x100, false, false, 0u, t0_us);
}

void handle_arm_watch(char *args) {
  // ARM_WATCH <timeout_ms>
  // Snapshots baseline GPIO1 PWM/DC state (if any), then arms the hardware edge watcher
  // so host can subsequently trigger Board 1 STEP while Board 2 timestamps t_0 on-chip.
  long timeout_ms = 0L;
  char *p = args;
  if (!parse_int_token(&p, &timeout_ms, 20L, 2000L)) {
    emit_json("{\"ok\":false,\"cmd\":\"ARM_WATCH\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"ARM_WATCH\",\"err\":\"trailing_args\"}");
    return;
  }
  // Quick baseline snapshot (2 ms) to distinguish DC vs active PWM.
  const int64_t b_start = esp_timer_get_time();
  portENTER_CRITICAL(&g_cap_mux);
  g_has_rise = false;
  g_has_fall = false;
  g_cap_overflow = false;
  g_last_rise_tick = 0u;
  g_rise_buf_len = 0u;
  g_fall_buf_len = 0u;
  g_edge_count = 0u;
  g_period_count = 0u;
  g_high_count = 0u;
  g_period_sum_ticks = 0ULL;
  g_high_sum_ticks = 0ULL;
  g_cap_active = true;
  portEXIT_CRITICAL(&g_cap_mux);
  delay_us_split(3000u);
  portENTER_CRITICAL(&g_cap_mux);
  g_cap_active = false;
  const bool base_has_pwm = (g_period_count >= 1u && g_high_count >= 1u);
  const uint32_t base_p = base_has_pwm
                              ? static_cast<uint32_t>(g_period_sum_ticks / g_period_count)
                              : 0u;
  const uint32_t base_h = base_has_pwm
                              ? static_cast<uint32_t>(g_high_sum_ticks / g_high_count)
                              : 0u;
  g_watch_base_has_pwm = base_has_pwm;
  g_watch_base_period_ticks = base_p;
  g_watch_base_high_ticks = base_h;
  g_watch_has_rise = false;
  g_watch_has_fall = false;
  g_watch_triggered = false;
  g_watch_trigger_us = 0;
  g_watch_last_edge_us = esp_timer_get_time();
  g_watch_active = true;
  portEXIT_CRITICAL(&g_cap_mux);
  (void)b_start;
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"ARM_WATCH\",\"base_has_pwm\":%s,"
      "\"base_period_ticks\":%u,\"base_high_ticks\":%u,\"timeout_ms\":%ld}",
      base_has_pwm ? "true" : "false",
      static_cast<unsigned>(base_p),
      static_cast<unsigned>(base_h),
      timeout_ms);
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"ARM_WATCH\",\"err\":\"tx_overflow\"}");
}

void handle_measure_on_change(char *args) {
  // MEASURE_ON_CHANGE <seq> <expected_x100_or_-1> <arm_timeout_ms>
  // Host arms ARM_WATCH first, sends Board 1 STEP, then calls MEASURE_ON_CHANGE.
  // Board 2 anchors t_0 directly on the hardware GPIO1 edge timestamp (g_watch_trigger_us)!
  long seq = 0L;
  long expected_x100 = -1L;
  long timeout_ms = 0L;
  char *p = args;
  if (!parse_int_token(&p, &seq, 0L, 2147483647L) ||
      !parse_int_token(&p, &expected_x100, -1L, 10000L) ||
      !parse_int_token(&p, &timeout_ms, 20L, 2000L)) {
    emit_json("{\"ok\":false,\"cmd\":\"MEASURE_ON_CHANGE\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"MEASURE_ON_CHANGE\",\"err\":\"trailing_args\"}");
    return;
  }

  const int64_t wait_start_us = esp_timer_get_time();
  const int64_t deadline_us = wait_start_us + static_cast<int64_t>(timeout_ms) * 1000LL;
  bool triggered = false;
  int64_t t0_us = wait_start_us;
  for (;;) {
    portENTER_CRITICAL(&g_cap_mux);
    const bool hit = g_watch_triggered;
    const int64_t trig_us = g_watch_trigger_us;
    const bool base_pwm = g_watch_base_has_pwm;
    const int64_t last_e = g_watch_last_edge_us;
    portEXIT_CRITICAL(&g_cap_mux);
    const int64_t now_us = esp_timer_get_time();
    if (hit) {
      triggered = true;
      t0_us = trig_us;
      break;
    }
    // PWM -> DC transition detection: >2.5 ms edge silence anchors t_0 at last_edge + 500 us.
    if (base_pwm && (now_us - last_e) >= 2500LL) {
      triggered = true;
      t0_us = last_e;
      break;
    }
    if (now_us >= deadline_us) {
      t0_us = now_us;
      break;
    }
    delayMicroseconds(20);
  }
  portENTER_CRITICAL(&g_cap_mux);
  g_watch_active = false;
  g_watch_triggered = false;
  portEXIT_CRITICAL(&g_cap_mux);

  const uint32_t wait_us =
      static_cast<uint32_t>(t0_us >= wait_start_us ? (t0_us - wait_start_us) : 0LL);
  run_measure_core("MEASURE_ON_CHANGE", seq, expected_x100, true, triggered, wait_us, t0_us);
}

void handle_measure_rc_on_change(char *args) {
  // MEASURE_RC_ON_CHANGE <seq> <settle_us> <adc_samples_1_to_16> <timeout_ms>
  // Hardware-edge-anchored RC step-response probe: reads ADS1115 FIRST right after
  // t_0 + settle_us (no 10 ms capture_pwm_window() ahead of ADC!) and logs exact
  // on-chip adc_t_start_us / adc_t_end_us / adc_t_mid_us relative to GPIO1 edge t_0.
  long seq = 0L;
  long settle_us = 0L;
  long adc_samples = 1L;
  long timeout_ms = 0L;
  char *p = args;
  if (!parse_int_token(&p, &seq, 0L, 2147483647L) ||
      !parse_int_token(&p, &settle_us, 0L, static_cast<long>(MAX_ANALOG_SETTLE_US)) ||
      !parse_int_token(&p, &adc_samples, 1L, 16L) ||
      !parse_int_token(&p, &timeout_ms, 20L, 2000L)) {
    emit_json("{\"ok\":false,\"cmd\":\"MEASURE_RC_ON_CHANGE\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"MEASURE_RC_ON_CHANGE\",\"err\":\"trailing_args\"}");
    return;
  }

  const int64_t wait_start_us = esp_timer_get_time();
  const int64_t deadline_us = wait_start_us + static_cast<int64_t>(timeout_ms) * 1000LL;
  bool triggered = false;
  int64_t t0_us = wait_start_us;
  for (;;) {
    portENTER_CRITICAL(&g_cap_mux);
    const bool hit = g_watch_triggered;
    const int64_t trig_us = g_watch_trigger_us;
    const bool base_pwm = g_watch_base_has_pwm;
    const int64_t last_e = g_watch_last_edge_us;
    portEXIT_CRITICAL(&g_cap_mux);
    const int64_t now_us = esp_timer_get_time();
    if (hit) {
      triggered = true;
      t0_us = trig_us;
      break;
    }
    if (base_pwm && (now_us - last_e) >= 2500LL) {
      triggered = true;
      t0_us = last_e;
      break;
    }
    if (now_us >= deadline_us) {
      t0_us = now_us;
      break;
    }
    delayMicroseconds(20);
  }
  portENTER_CRITICAL(&g_cap_mux);
  g_watch_active = false;
  g_watch_triggered = false;
  portEXIT_CRITICAL(&g_cap_mux);

  const uint32_t wait_us =
      static_cast<uint32_t>(t0_us >= wait_start_us ? (t0_us - wait_start_us) : 0LL);
  const int64_t target_us = t0_us + static_cast<int64_t>(settle_us);
  const int64_t rem_us = target_us - esp_timer_get_time();
  if (rem_us > 0) {
    delay_us_split(static_cast<uint32_t>(rem_us));
  }

  const int64_t adc_t_start_rel = esp_timer_get_time() - t0_us;
  const AnalogReadStatus analog_st = analog_adc_read_ads1115_n(static_cast<uint8_t>(adc_samples));
  const int64_t adc_t_end_rel = esp_timer_get_time() - t0_us;
  const int64_t adc_t_mid_rel = (adc_t_start_rel + adc_t_end_rel) / 2LL;

  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"MEASURE_RC_ON_CHANGE\",\"role\":\"%s\","
      "\"capture_engine\":\"mcpwm_dual_80mhz\",\"seq\":%ld,"
      "\"edge_anchored\":%s,\"wait_for_edge_us\":%u,\"settle_us\":%ld,"
      "\"adc_samples\":%ld,\"adc_t_start_us\":%lld,\"adc_t_end_us\":%lld,"
      "\"adc_t_mid_us\":%lld,\"analog_status\":\"%s\",\"adc_raw\":%ld,"
      "\"voltage_v\":%.5f,\"i2c_recoveries\":%u,\"crc_errors\":%llu}",
      BOARD_ROLE,
      seq,
      triggered ? "true" : "false",
      static_cast<unsigned>(wait_us),
      settle_us,
      adc_samples,
      static_cast<long long>(adc_t_start_rel),
      static_cast<long long>(adc_t_end_rel),
      static_cast<long long>(adc_t_mid_rel),
      analog_st.status,
      static_cast<long>(analog_st.raw_code),
      analog_st.voltage_v,
      static_cast<unsigned>(g_i2c_recoveries),
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"MEASURE_RC_ON_CHANGE\",\"err\":\"tx_overflow\"}");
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
  emit_json((n > 0 && static_cast<size_t>(n) < sizeof(g_resp))
                ? g_resp
                : "{\"ok\":false,\"cmd\":\"FRAME\",\"err\":\"tx_overflow\"}");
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
  } else if (std::strncmp(line, "ARM_WATCH ", 10) == 0) {
    handle_arm_watch(line + 10);
  } else if (std::strncmp(line, "MEASURE_ON_CHANGE ", 18) == 0) {
    handle_measure_on_change(line + 18);
  } else if (std::strncmp(line, "MEASURE_RC_ON_CHANGE ", 21) == 0) {
    handle_measure_rc_on_change(line + 21);
  } else if (line[0] != '\0') {
    emit_json("{\"ok\":false,\"err\":\"unknown_cmd\"}");
  }
}

}  // namespace

void setup() {
  Serial.begin(115200);
  init_mcpwm_capture();
  i2c_bus_clear_um10204(HIL_I2C_SDA_PIN, HIL_I2C_SCL_PIN, I2C_RECOVER_HALF_PERIOD_US);
  Wire.begin(HIL_I2C_SDA_PIN, HIL_I2C_SCL_PIN, I2C_CLOCK_HZ);
  Wire.setTimeOut(I2C_TIMEOUT_MS);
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
      g_line_len = 0u;
      g_line_overflow = false;
    } else if (g_line_len < LINE_BUF_CAP - 1u) {
      g_line[g_line_len++] = static_cast<char>(raw);
    } else {
      g_line_overflow = true;
    }
  }
}
