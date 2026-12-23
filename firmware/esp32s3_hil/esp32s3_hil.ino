// SPDX-License-Identifier: MIT
// Deterministic ESP32-S3 bare-wire PWM loopback HIL firmware for claimgate-esp32-s3-hil.
//
// Hardware contract (ESP32-S3 CAM N16R8, QFN56 rev v0.2, 16 MB flash, 8 MB OPI PSRAM):
// - NO internal DAC on ESP32-S3.
// - NO RC filter; bare jumper wire connects GPIO21 (LEDC PWM out) -> GPIO1 (edge capture in).
// - NEVER uses GPIO35, GPIO36, or GPIO37 (wired to Octal PSRAM).
// - ZERO Wi-Fi usage, ZERO analogRead() for PWM loopback, ZERO heap allocation in loop().
//
// Arduino-ESP32 core v3.x compatible (ledcAttach / ledcWrite / ledcChangeFrequency), with
// compile-time fallback to core v2.x LEDC channel APIs.
//
// Integrates CodonTraceSwarm 0.13.0 (b1cd7dd):
// - cts/LoopbackGuard.h: latch-on-fault pulse-window guard configured from firmware parameters.
// - cts/LineFrame.h: optional CRC-16/CCITT-FALSE serial framing (<payload>*<XXXX>\n).
//
// Serial protocol: UART0 115200 8N1, LF-terminated lines (CR ignored in raw mode).
// Default boot mode is raw JSONL for backward compatibility; "FRAME CRC16" switches
// both directions to CRC-16/CCITT-FALSE framed lines.
//   HELLO
//   SELFTEST
//   RESET
//   FRAME CRC16 | FRAME RAW
//   STEP <seed> <step> <G_x100> <arm> <mode>
//   WDT_TEST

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

namespace {

constexpr const char *SWARM_LIB_VERSION = "0.13.0";
constexpr const char *SWARM_LIB_COMMIT = "b1cd7dd";

// Pin contract: bare jumper GPIO21 -> GPIO1. GPIO35/36/37 are Octal PSRAM and untouched.
constexpr int PIN_PWM_OUT = 21;
constexpr int PIN_CAPTURE_IN = 1;
constexpr uint32_t PWM_FREQ_HZ = 1000;
constexpr uint32_t PWM_FREQ_GLITCH_HZ = 2000;
constexpr uint8_t PWM_RES_BITS = 10;
constexpr uint32_t PWM_MAX_DUTY = (1u << PWM_RES_BITS) - 1u;  // 1023
constexpr int PWM_LEDC_CH_V2 = 0;

constexpr uint32_t CAPTURE_SETTLE_US = 2000;
constexpr uint32_t CAPTURE_WINDOW_US = 10000;  // 10 periods at 1 kHz; bounded timeout on 0%/100%

// LoopbackGuard band for a 10 ms window at 1 kHz (+/-1 edge phase + 200 us poll overshoot).
// Verified against baseline live_01 interior edge counts (19..22 edges); catches 0-edge
// open/stuck faults and 2000 Hz mode=3 frequency glitches (~40 edges) cleanly.
constexpr uint32_t GUARD_MIN_FREQ_HZ = 850u;
constexpr uint32_t GUARD_MAX_FREQ_HZ = 1150u;

// Locked PD controller constants (must match src/hil_study/protocol.py and STUDY_PLAN.md).
constexpr double G_TARGET_MG_DL = 110.0;
constexpr double U_BASAL_MU_MIN = 15.0;
constexpr double KP_GAIN = 0.45;
constexpr double KD_GAIN = 1.80;
constexpr double DT_STEP_MIN = 5.0;
constexpr double HYPO_CUTOFF_MG_DL = 80.0;
constexpr double U_MAX_MU_MIN = 120.0;

// Fault bitmask constants.
constexpr uint32_t FAULT_NO_EDGES = 0x01u;
constexpr uint32_t FAULT_DUTY_MISMATCH = 0x02u;
constexpr uint32_t FAULT_FREQ_DRIFT = 0x04u;
constexpr uint32_t FAULT_INJECTED_MODE = 0x08u;

// Edge-capture ISR state (IRAM-safe, fixed-size integers only).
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

// Controller state (reset per seed/arm via RESET).
bool g_has_prev_g = false;
double g_prev_g = 0.0;

// Static zero-heap UART line buffers and CodonTraceSwarm LineFrame decoder.
constexpr size_t LINE_BUF_CAP = 256;
constexpr size_t RESP_BUF_CAP = 896;
constexpr size_t FRAMED_BUF_CAP = RESP_BUF_CAP + 16;
char g_line[LINE_BUF_CAP];
size_t g_line_len = 0;
bool g_line_overflow = false;
char g_resp[RESP_BUF_CAP];
char g_framed[FRAMED_BUF_CAP];
bool g_crc16_mode = false;
bool g_reported_frame_err = false;
cts::LineFrameDecoder<LINE_BUF_CAP> g_frame_dec;

cts::LoopbackConfig make_loopback_cfg() {
  cts::LoopbackConfig cfg;
  cfg.minFreqHz = GUARD_MIN_FREQ_HZ;
  cfg.maxFreqHz = GUARD_MAX_FREQ_HZ;
  cfg.stuckTimeoutUs = CAPTURE_WINDOW_US;
  cfg.settleUs = CAPTURE_SETTLE_US;
  cfg.maxDriftCount = 0u;
  cfg.expectedTransitions = 2u;  // rising + falling edge per PWM period
  return cfg;
}

void IRAM_ATTR on_capture_edge() {
  if (!g_cap_active) {
    return;
  }
  const int64_t now_us = esp_timer_get_time();
  const int level = gpio_get_level(static_cast<gpio_num_t>(PIN_CAPTURE_IN));
  portENTER_CRITICAL_ISR(&g_cap_mux);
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

struct CaptureResult {
  uint32_t edges;
  uint32_t periods;
  uint64_t window_us;
  uint64_t end_us;
  double period_us;
  double duty_pct;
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
  while (static_cast<uint64_t>(esp_timer_get_time() - t_start) < CAPTURE_WINDOW_US) {
    delayMicroseconds(200);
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

  const uint64_t window_us = t_end >= t_start ? static_cast<uint64_t>(t_end - t_start) : 0ULL;
  CaptureResult out = {edges, period_count, window_us, static_cast<uint64_t>(t_end), 0.0, 0.0};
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
    // Bounded timeout for constant LOW (0%), constant HIGH (100%), or disconnected wire.
    const int level = gpio_get_level(static_cast<gpio_num_t>(PIN_CAPTURE_IN));
    out.period_us = 0.0;
    out.duty_pct = level ? 100.0 : 0.0;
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

void handle_hello() {
  char sha[65];
  char mac[18];
  format_firmware_sha256(sha);
  format_mac(mac);
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"HELLO\",\"mcu_arch\":\"esp32s3\",\"chip_rev\":%u,"
      "\"cpu_mhz\":%u,\"flash_bytes\":%u,\"psram_bytes\":%u,"
      "\"firmware_sha256\":\"%s\",\"reset_reason\":\"%s\","
      "\"pins\":{\"pwm_out\":%d,\"capture_in\":%d},"
      "\"pwm_hz\":%u,\"pwm_bits\":%u,\"mac\":\"%s\","
      "\"swarm_lib_version\":\"%s\",\"swarm_lib_commit\":\"%s\","
      "\"frame_mode\":\"%s\",\"crc_errors\":%llu,"
      "\"guard_min_hz\":%u,\"guard_max_hz\":%u}",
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
      static_cast<unsigned>(GUARD_MAX_FREQ_HZ));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"HELLO\",\"err\":\"tx_overflow\"}");
  }
}

void handle_reset() {
  g_has_prev_g = false;
  g_prev_g = 0.0;
  pwm_set_freq_hw(PWM_FREQ_HZ);
  pwm_write_duty_hw(0);
  emit_json("{\"ok\":true,\"cmd\":\"RESET\"}");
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
    const uint32_t duty_hw = static_cast<uint32_t>(std::lround((target_pct / 100.0) * static_cast<double>(PWM_MAX_DUTY)));
    pwm_write_duty_hw(duty_hw);
    const CaptureResult cap = capture_pwm_window();
    const double cmd_pct = (static_cast<double>(duty_hw) / static_cast<double>(PWM_MAX_DUTY)) * 100.0;
    const double err_pct = std::fabs(cap.duty_pct - cmd_pct);
    const bool interior = (duty_hw >= 5u && duty_hw <= PWM_MAX_DUTY - 5u);

    // Fresh LoopbackGuard per sweep point so one failing point does not mask subsequent points.
    cts::LoopbackGuard guard(guard_cfg);
    if (interior) {
      guard.observePulseWindow(cap.edges, cap.window_us, cap.end_us);
    }
    const bool edges_ok = !interior || (cap.edges >= 6u);
    const bool freq_ok = !interior || (cap.period_us >= 950.0 && cap.period_us <= 1050.0);
    const bool pt_pass = !guard.latched() && edges_ok && freq_ok && (err_pct <= 2.5);
    if (!pt_pass) {
      all_pass = false;
    }

    written = std::snprintf(
        g_resp + pos, sizeof(g_resp) - pos,
        "%s{\"duty_cmd\":%.2f,\"duty_cap\":%.2f,\"edges\":%u,\"period_us\":%.1f,"
        "\"err_pct\":%.2f,\"guard_fault\":\"%s\",\"pass\":%s}",
        i ? "," : "",
        cmd_pct,
        cap.duty_pct,
        static_cast<unsigned>(cap.edges),
        cap.period_us,
        err_pct,
        cts::loopbackFaultName(guard.fault()),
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

double compute_u_cmd(double g_mg_dl, long arm) {
  double u_cmd = U_BASAL_MU_MIN;
  if (arm == 0) {
    // fixed_basal: mechanism ablation (ignores glucose feedback).
    u_cmd = U_BASAL_MU_MIN;
  } else {
    // arm == 1 (closed_loop_pd) and arm == 2 (shuffled_input): identical PD law.
    const double err = g_mg_dl - G_TARGET_MG_DL;
    const double dg_dt = g_has_prev_g ? ((g_mg_dl - g_prev_g) / DT_STEP_MIN) : 0.0;
    const double u_raw = U_BASAL_MU_MIN + KP_GAIN * err + KD_GAIN * dg_dt;
    if (g_mg_dl < HYPO_CUTOFF_MG_DL) {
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

void handle_step(char *args) {
  long seed = 0, step = 0, g_x100 = 0, arm = 0, mode = 0;
  char *p = args;
  if (!parse_int_token(&p, &seed, 0, 2147483647L) ||
      !parse_int_token(&p, &step, 0, 287) ||
      !parse_int_token(&p, &g_x100, 0, 100000) ||
      !parse_int_token(&p, &arm, 0, 2) ||
      !parse_int_token(&p, &mode, 0, 3)) {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"trailing_args\"}");
    return;
  }

  const double g_mg_dl = static_cast<double>(g_x100) / 100.0;
  if (!std::isfinite(g_mg_dl)) {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"nonfinite_g\"}");
    return;
  }

  const int64_t t0_us = esp_timer_get_time();
  const double u_cmd = compute_u_cmd(g_mg_dl, arm);
  const uint32_t duty_cmd = static_cast<uint32_t>(std::lround((u_cmd / U_MAX_MU_MIN) * static_cast<double>(PWM_MAX_DUTY)));
  const int64_t t1_us = esp_timer_get_time();
  const uint32_t latency_us = static_cast<uint32_t>(t1_us >= t0_us ? (t1_us - t0_us) : 0);

  uint32_t duty_drive = duty_cmd;
  uint32_t fault_flag = 0u;
  if (mode == 1) {
    duty_drive = 0u;
    fault_flag |= FAULT_INJECTED_MODE;
  } else if (mode == 2) {
    duty_drive = PWM_MAX_DUTY;
    fault_flag |= FAULT_INJECTED_MODE;
  } else if (mode == 3) {
    pwm_set_freq_hw(PWM_FREQ_GLITCH_HZ);
    fault_flag |= FAULT_INJECTED_MODE;
  }

  pwm_write_duty_hw(duty_drive);
  const CaptureResult cap = capture_pwm_window();

  if (mode == 3) {
    pwm_set_freq_hw(PWM_FREQ_HZ);
  }

  const double duty_cmd_pct = (static_cast<double>(duty_cmd) / static_cast<double>(PWM_MAX_DUTY)) * 100.0;
  const bool interior = (duty_cmd >= 5u && duty_cmd <= PWM_MAX_DUTY - 5u);

  // Fresh LoopbackGuard per STEP so an injected fault never masks later clean steps.
  cts::LoopbackGuard guard(make_loopback_cfg());
  if (interior) {
    guard.observePulseWindow(cap.edges, cap.window_us, cap.end_us);
  }

  if (interior && cap.edges == 0u) {
    fault_flag |= FAULT_NO_EDGES;
  }
  if (std::fabs(cap.duty_pct - duty_cmd_pct) > 5.0) {
    fault_flag |= FAULT_DUTY_MISMATCH;
  }
  if (cap.period_us > 0.0 && (cap.period_us < 950.0 || cap.period_us > 1050.0)) {
    fault_flag |= FAULT_FREQ_DRIFT;
  }
  if (guard.fault() == cts::LoopbackFault::FreqDrift) {
    fault_flag |= FAULT_FREQ_DRIFT;
  }

  const double u_eff = (cap.duty_pct / 100.0) * U_MAX_MU_MIN;
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"STEP\",\"seed\":%ld,\"step\":%ld,\"arm\":%ld,\"mode\":%ld,"
      "\"u_cmd\":%.4f,\"duty_cmd\":%u,\"duty_cap\":%.4f,\"edges\":%u,\"window_us\":%llu,"
      "\"period_us\":%.2f,\"u_eff\":%.4f,\"latency_us\":%u,\"fault_flag\":%u,"
      "\"guard_fault\":\"%s\",\"guard_latched\":%s,\"crc_errors\":%llu}",
      seed,
      step,
      arm,
      mode,
      u_cmd,
      static_cast<unsigned>(duty_cmd),
      cap.duty_pct,
      static_cast<unsigned>(cap.edges),
      static_cast<unsigned long long>(cap.window_us),
      cap.period_us,
      u_eff,
      static_cast<unsigned>(latency_us),
      static_cast<unsigned>(fault_flag),
      cts::loopbackFaultName(guard.fault()),
      guard.latched() ? "true" : "false",
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"tx_overflow\"}");
  }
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

void handle_line(char *line) {
  if (std::strcmp(line, "HELLO") == 0) {
    handle_hello();
  } else if (std::strcmp(line, "SELFTEST") == 0) {
    handle_selftest();
  } else if (std::strcmp(line, "RESET") == 0) {
    handle_reset();
  } else if (std::strcmp(line, "WDT_TEST") == 0) {
    handle_wdt_test();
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
