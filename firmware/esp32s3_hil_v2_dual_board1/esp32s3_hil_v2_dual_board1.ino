// SPDX-License-Identifier: MIT
// Author: parvaz-jamie
// Dual-Board ESP32-S3 HIL v2 — Board 1 (Main Controller / Actuator DUT).
//
// Engineering inspiration only — NOT clinical validation, FDA/CE clearance,
// IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.
//
// Design references:
// - Bequette, B. W. (2014). Fault Detection and Safety in Closed-Loop Artificial
//   Pancreas Systems. J. Diabetes Sci. Technol. 8(6):1204-1214.
//   DOI: 10.1177/1932296814543661, PMID: 25304728.
// - Kovatchev, B. P. et al. (2009). In Silico Preclinical Trials: A Proof of
//   Concept in Closed-Loop Control of Type 1 Diabetes. J. Diabetes Sci. Technol.
//   3(1):44-55. DOI: 10.1177/193229680900300106, PMID: 19444330.
// - Espressif ESP32-S3 Series Datasheet: GPIO33-37 reserved for Octal SPI PSRAM.
//
// Hardware contract (ESP32-S3 CAM N16R8, 16 MB QIO flash, 8 MB OPI PSRAM):
// - Independent USB power rail; ONLY GND is shared with Board 2 (Guardian).
// - Drives LEDC PWM (1 kHz, 10-bit 0..1023, 0-3.3 V) on HIL_PWM_OUT_PIN (GPIO21).
// - Does NOT read GPIO1, does NOT instantiate Wire/ADS1115, and runs NO safety
//   monitor locally (true physical and MCU separation from Board 2 Guardian).
// - Zero Wi-Fi, zero heap allocation in loop(), static buffers only.
//
// Integrates CodonTraceSwarm 0.13.0 (b1cd7dd):
// - cts/LineFrame.h: optional CRC-16/CCITT-FALSE serial framing (<payload>*<XXXX>\n).

#include <Arduino.h>
#include <CodonTraceSwarm.h>
#include <cts/LineFrame.h>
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

#ifndef HIL_PWM_OUT_PIN
#define HIL_PWM_OUT_PIN 21
#endif

// Forbidden pin compile-time guards (Octal PSRAM, SPI flash, UART0, USB D-/D+, Board 2 capture).
#if (HIL_PWM_OUT_PIN >= 33) && (HIL_PWM_OUT_PIN <= 37)
#error "HIL_PWM_OUT_PIN must NEVER use GPIO33-37 (reserved for Octal SPI PSRAM on ESP32-S3R8)."
#endif
#if (HIL_PWM_OUT_PIN >= 26) && (HIL_PWM_OUT_PIN <= 32)
#error "HIL_PWM_OUT_PIN must NEVER use GPIO26-32 (SPI flash/PSRAM bus)."
#endif
#if (HIL_PWM_OUT_PIN == 43) || (HIL_PWM_OUT_PIN == 44) || \
    (HIL_PWM_OUT_PIN == 19) || (HIL_PWM_OUT_PIN == 20)
#error "HIL_PWM_OUT_PIN must NEVER collide with UART0 (43/44) or native USB (19/20)."
#endif
#if (HIL_PWM_OUT_PIN == 1)
#error "HIL_PWM_OUT_PIN must not collide with Board 2 capture pin GPIO1."
#endif
#if (HIL_PWM_OUT_PIN < 0) || (HIL_PWM_OUT_PIN > 48)
#error "HIL_PWM_OUT_PIN out of valid ESP32-S3 GPIO range [0, 48]."
#endif

namespace {

constexpr const char *FW_SCHEMA_VERSION = "hil_dual_b1_v1";
constexpr const char *BOARD_ROLE = "controller_board1";
constexpr const char *SWARM_LIB_VERSION = "0.13.0";
constexpr const char *SWARM_LIB_COMMIT = "b1cd7dd";

constexpr int PIN_PWM_OUT = HIL_PWM_OUT_PIN;
constexpr uint32_t PWM_FREQ_HZ = 1000u;
constexpr uint32_t PWM_FREQ_GLITCH_HZ = 2000u;
constexpr uint8_t PWM_RES_BITS = 10u;
constexpr uint32_t PWM_MAX_DUTY = (1u << PWM_RES_BITS) - 1u;  // 1023
constexpr int PWM_LEDC_CH_B1 = 0;

// Horizon cap: 7 days at 5-min control cadence (0..2015 inclusive).
constexpr long MAX_STEP_INDEX = 2015L;

// Default PD+IOB controller parameters (cand_F; matches hil_study.hovorka.PDIOBController).
constexpr double DEFAULT_G_TARGET_MG_DL = 110.0;
constexpr double DEFAULT_U_BASAL_MU_MIN = 8.0;
constexpr double DEFAULT_KP_GAIN = 0.40;
constexpr double DEFAULT_KD_GAIN = 4.00;
constexpr double DEFAULT_K_IOB = 0.030;
constexpr double DEFAULT_IOB_TAU_MIN = 55.0;
constexpr double DEFAULT_HYPO_CUTOFF_MG_DL = 95.0;
constexpr double DT_STEP_MIN = 5.0;
constexpr double U_MAX_MU_MIN = 120.0;

// Controller parameters (persist across RESET; restored by CTRL RESET).
double g_target_mg_dl = DEFAULT_G_TARGET_MG_DL;
double g_u_basal_mu_min = DEFAULT_U_BASAL_MU_MIN;
double g_kp = DEFAULT_KP_GAIN;
double g_kd = DEFAULT_KD_GAIN;
double g_k_iob = DEFAULT_K_IOB;
double g_iob_tau_min = DEFAULT_IOB_TAU_MIN;
double g_hypo_cutoff_mg_dl = DEFAULT_HYPO_CUTOFF_MG_DL;

// Observer state (blind to actuator faults until host optionally invokes SYNC_DELIVERED).
bool g_has_prev_g = false;
double g_prev_g = 0.0;
double g_s1_hat_mu = 0.0;
double g_s2_hat_mu = 0.0;

// Single-step rollback snapshot for audited Guardian SYNC_DELIVERED feedback.
bool g_has_pending_sync = false;
long g_pending_step_index = -1L;
double g_s1_before_step = 0.0;
double g_s2_before_step = 0.0;
double g_last_u_cmd = 0.0;
double g_last_u_assumed = 0.0;

// Track active hardware PWM frequency to avoid unnecessary LEDC timer resets.
uint32_t g_pwm_freq_hz = PWM_FREQ_HZ;
uint32_t g_pwm_duty = 0u;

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

void pwm_init_hw() {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(PIN_PWM_OUT, PWM_FREQ_HZ, PWM_RES_BITS);
  ledcWrite(PIN_PWM_OUT, 0);
#else
  ledcSetup(PWM_LEDC_CH_B1, PWM_FREQ_HZ, PWM_RES_BITS);
  ledcAttachPin(PIN_PWM_OUT, PWM_LEDC_CH_B1);
  ledcWrite(PWM_LEDC_CH_B1, 0);
#endif
  g_pwm_freq_hz = PWM_FREQ_HZ;
  g_pwm_duty = 0u;
}

void pwm_set_freq_hw(uint32_t freq_hz) {
  if (g_pwm_freq_hz == freq_hz) {
    return;
  }
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcChangeFrequency(PIN_PWM_OUT, freq_hz, PWM_RES_BITS);
#else
  ledcSetup(PWM_LEDC_CH_B1, freq_hz, PWM_RES_BITS);
#endif
  g_pwm_freq_hz = freq_hz;
}

void pwm_write_duty_hw(uint32_t duty) {
  const uint32_t clamped = duty > PWM_MAX_DUTY ? PWM_MAX_DUTY : duty;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(PIN_PWM_OUT, clamped);
#else
  ledcWrite(PWM_LEDC_CH_B1, clamped);
#endif
  g_pwm_duty = clamped;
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
    if (iso_u_mu_min < 0.0) {
      u_cmd = 0.0;
    } else if (iso_u_mu_min > U_MAX_MU_MIN) {
      u_cmd = U_MAX_MU_MIN;
    } else {
      u_cmd = iso_u_mu_min;
    }
  } else {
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
      return false;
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
      "{\"ok\":true,\"cmd\":\"HELLO\",\"fw_schema\":\"%s\",\"role\":\"%s\","
      "\"mcu_arch\":\"esp32s3\",\"chip_rev\":%u,\"cpu_mhz\":%u,"
      "\"flash_bytes\":%u,\"psram_bytes\":%u,\"firmware_sha256\":\"%s\","
      "\"reset_reason\":\"%s\",\"pwm_pin\":%d,\"pwm_hz\":%u,\"pwm_bits\":%u,"
      "\"active_pwm_hz\":%u,\"active_duty\":%u,\"mac\":\"%s\","
      "\"swarm_lib_version\":\"%s\",\"swarm_lib_commit\":\"%s\","
      "\"frame_mode\":\"%s\",\"crc_errors\":%llu,\"format_errors\":%llu,"
      "\"overflows\":%llu,\"max_step\":%ld,\"has_pending_sync\":%s,"
      "\"last_u_cmd\":%.4f,\"last_u_assumed\":%.4f,"
      "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
      "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f}}",
      FW_SCHEMA_VERSION,
      BOARD_ROLE,
      static_cast<unsigned>(ESP.getChipRevision()),
      static_cast<unsigned>(ESP.getCpuFreqMHz()),
      static_cast<unsigned>(ESP.getFlashChipSize()),
      static_cast<unsigned>(ESP.getPsramSize()),
      sha,
      reset_reason_str(esp_reset_reason()),
      PIN_PWM_OUT,
      static_cast<unsigned>(PWM_FREQ_HZ),
      static_cast<unsigned>(PWM_RES_BITS),
      static_cast<unsigned>(g_pwm_freq_hz),
      static_cast<unsigned>(g_pwm_duty),
      mac,
      SWARM_LIB_VERSION,
      SWARM_LIB_COMMIT,
      g_crc16_mode ? "crc16" : "raw",
      static_cast<unsigned long long>(g_frame_dec.crcErrors()),
      static_cast<unsigned long long>(g_frame_dec.formatErrors()),
      static_cast<unsigned long long>(g_frame_dec.overflows()),
      MAX_STEP_INDEX,
      g_has_pending_sync ? "true" : "false",
      g_last_u_cmd,
      g_last_u_assumed,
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
  // Preserve active CTRL parameters across RESET so host CTRL -> RESET -> STEP
  // ordering never silently wipes per-patient u_basal_mu_min.
  g_has_prev_g = false;
  g_prev_g = 0.0;
  g_s1_hat_mu = 0.0;
  g_s2_hat_mu = 0.0;
  g_has_pending_sync = false;
  g_pending_step_index = -1L;
  g_s1_before_step = 0.0;
  g_s2_before_step = 0.0;
  g_last_u_cmd = 0.0;
  g_last_u_assumed = 0.0;
  pwm_set_freq_hw(PWM_FREQ_HZ);
  pwm_write_duty_hw(0u);
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"RESET\",\"pwm_freq_hz\":%u,\"duty_drive\":0,"
      "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
      "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f}}",
      static_cast<unsigned>(g_pwm_freq_hz),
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
    emit_json("{\"ok\":false,\"cmd\":\"RESET\",\"err\":\"tx_overflow\"}");
  }
}

void handle_off() {
  g_has_pending_sync = false;
  pwm_set_freq_hw(PWM_FREQ_HZ);
  pwm_write_duty_hw(0u);
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"OFF\",\"pwm_freq_hz\":%u,\"duty_drive\":0}",
      static_cast<unsigned>(g_pwm_freq_hz));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"OFF\",\"err\":\"tx_overflow\"}");
  }
}

void handle_ctrl(char *args) {
  // CTRL RESET
  // CTRL <kp> <kd> <k_iob> <iob_tau_min> <hypo_cutoff_mg_dl> <u_basal_mu_min>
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
    g_has_pending_sync = false;
    g_pending_step_index = -1L;
    const int n = std::snprintf(
        g_resp, sizeof(g_resp),
        "{\"ok\":true,\"cmd\":\"CTRL\",\"action\":\"reset\","
        "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
        "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f}}",
        g_kp, g_kd, g_k_iob, g_iob_tau_min, g_hypo_cutoff_mg_dl, g_u_basal_mu_min, g_target_mg_dl);
    if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
      emit_json(g_resp);
    } else {
      emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"tx_overflow\"}");
    }
    return;
  }

  double kp = 0.0, kd = 0.0, k_iob = 0.0, tau = 0.0, hypo = 0.0, u_b = 0.0;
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
    emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"trailing_args\"}");
    return;
  }
  g_kp = kp;
  g_kd = kd;
  g_k_iob = k_iob;
  g_iob_tau_min = tau;
  g_hypo_cutoff_mg_dl = hypo;
  g_u_basal_mu_min = u_b;
  g_has_pending_sync = false;
  g_pending_step_index = -1L;
  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"CTRL\","
      "\"ctrl\":{\"kp\":%.6f,\"kd\":%.6f,\"k_iob\":%.6f,\"iob_tau_min\":%.4f,"
      "\"hypo_cutoff_mg_dl\":%.4f,\"u_basal_mu_min\":%.4f,\"g_target_mg_dl\":%.4f}}",
      g_kp, g_kd, g_k_iob, g_iob_tau_min, g_hypo_cutoff_mg_dl, g_u_basal_mu_min, g_target_mg_dl);
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"CTRL\",\"err\":\"tx_overflow\"}");
  }
}

void handle_step(char *args) {
  // STEP <seed> <step> <G_x100> <arm> <mode> [iso_u_x1000 (required iff arm==3)]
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

  // Snapshot pre-step observer compartments so SYNC_DELIVERED can substitute
  // Guardian's measured dose without floating-point drift.
  g_s1_before_step = g_s1_hat_mu;
  g_s2_before_step = g_s2_hat_mu;

  const int64_t t0_us = esp_timer_get_time();
  const double u_cmd = compute_u_cmd(g_mg_dl, arm, iso_u_mu_min, &iob_mu_before);
  const uint32_t duty_cmd = static_cast<uint32_t>(
      std::lround((u_cmd / U_MAX_MU_MIN) * static_cast<double>(PWM_MAX_DUTY)));
  const int64_t t1_us = esp_timer_get_time();
  const uint32_t latency_us = static_cast<uint32_t>(t1_us >= t0_us ? (t1_us - t0_us) : 0);

  double u_drive = u_cmd;
  uint32_t duty_drive = duty_cmd;
  uint32_t target_freq_hz = PWM_FREQ_HZ;
  if (mode == 1) {
    u_drive = 0.0;
    duty_drive = 0u;
  } else if (mode == 2) {
    u_drive = U_MAX_MU_MIN;
    duty_drive = PWM_MAX_DUTY;
  } else if (mode == 3) {
    target_freq_hz = PWM_FREQ_GLITCH_HZ;
  }

  // Keep output waveform live until next STEP, RESET, or OFF so Guardian Board 2
  // measures the exact physical signal (including 2 kHz glitch when mode==3).
  pwm_set_freq_hw(target_freq_hz);
  pwm_write_duty_hw(duty_drive);

  // Blind controller updates observer with u_cmd (what it believes it commanded).
  update_iob_delivered(u_cmd);
  const double iob_mu_after = g_s1_hat_mu + g_s2_hat_mu;
  g_has_pending_sync = true;
  g_pending_step_index = step;
  g_last_u_cmd = u_cmd;
  g_last_u_assumed = u_cmd;

  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"STEP\",\"role\":\"%s\",\"seed\":%ld,\"step\":%ld,"
      "\"arm\":%ld,\"mode\":%ld,\"u_cmd\":%.4f,\"u_drive\":%.4f,\"u_assumed\":%.4f,"
      "\"iob_mu_before\":%.4f,\"iob_mu_after\":%.4f,\"duty_cmd\":%u,\"duty_drive\":%u,"
      "\"pwm_freq_hz\":%u,\"latency_us\":%u,\"crc_errors\":%llu}",
      BOARD_ROLE,
      seed,
      step,
      arm,
      mode,
      u_cmd,
      u_drive,
      u_cmd,
      iob_mu_before,
      iob_mu_after,
      static_cast<unsigned>(duty_cmd),
      static_cast<unsigned>(duty_drive),
      static_cast<unsigned>(g_pwm_freq_hz),
      static_cast<unsigned>(latency_us),
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"STEP\",\"err\":\"tx_overflow\"}");
  }
}

void handle_sync_delivered(char *args) {
  // SYNC_DELIVERED <u_delivered_x1000>
  // Replaces the most recent STEP's assumed u_cmd observer update with Guardian's
  // independently measured delivery dose.
  long u_x1000 = 0;
  char *p = args;
  if (!parse_int_token(&p, &u_x1000, 0, 120000)) {
    emit_json("{\"ok\":false,\"cmd\":\"SYNC_DELIVERED\",\"err\":\"bad_args\"}");
    return;
  }
  while (*p == ' ' || *p == '\t') {
    ++p;
  }
  if (*p != '\0') {
    emit_json("{\"ok\":false,\"cmd\":\"SYNC_DELIVERED\",\"err\":\"trailing_args\"}");
    return;
  }
  if (!g_has_pending_sync) {
    emit_json("{\"ok\":false,\"cmd\":\"SYNC_DELIVERED\",\"err\":\"no_pending_step\"}");
    return;
  }
  const double u_delivered = static_cast<double>(u_x1000) / 1000.0;
  const double iob_before_sync = g_s1_hat_mu + g_s2_hat_mu;
  g_s1_hat_mu = g_s1_before_step;
  g_s2_hat_mu = g_s2_before_step;
  update_iob_delivered(u_delivered);
  const double iob_after_sync = g_s1_hat_mu + g_s2_hat_mu;
  g_last_u_assumed = u_delivered;
  const long synced_step = g_pending_step_index;
  g_has_pending_sync = false;

  const int n = std::snprintf(
      g_resp, sizeof(g_resp),
      "{\"ok\":true,\"cmd\":\"SYNC_DELIVERED\",\"step\":%ld,\"u_delivered\":%.4f,"
      "\"iob_mu_before_sync\":%.4f,\"iob_mu_after_sync\":%.4f,\"crc_errors\":%llu}",
      synced_step,
      u_delivered,
      iob_before_sync,
      iob_after_sync,
      static_cast<unsigned long long>(g_frame_dec.crcErrors()));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_resp)) {
    emit_json(g_resp);
  } else {
    emit_json("{\"ok\":false,\"cmd\":\"SYNC_DELIVERED\",\"err\":\"tx_overflow\"}");
  }
}

void handle_wdt_test() {
  // Drive PWM safely to 0% before blocking for hardware task-watchdog reboot.
  pwm_set_freq_hw(PWM_FREQ_HZ);
  pwm_write_duty_hw(0u);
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
  } else if (std::strcmp(line, "RESET") == 0) {
    handle_reset();
  } else if (std::strcmp(line, "OFF") == 0) {
    handle_off();
  } else if (std::strcmp(line, "WDT_TEST") == 0) {
    handle_wdt_test();
  } else if (std::strncmp(line, "CTRL ", 5) == 0) {
    handle_ctrl(line + 5);
  } else if (std::strncmp(line, "FRAME ", 6) == 0) {
    handle_frame(line + 6);
  } else if (std::strncmp(line, "STEP ", 5) == 0) {
    handle_step(line + 5);
  } else if (std::strncmp(line, "SYNC_DELIVERED ", 15) == 0) {
    handle_sync_delivered(line + 15);
  } else if (line[0] != '\0') {
    emit_json("{\"ok\":false,\"err\":\"unknown_cmd\"}");
  }
}

}  // namespace

void setup() {
  Serial.begin(115200);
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
      g_line_len = 0u;
      g_line_overflow = false;
    } else if (g_line_len < LINE_BUF_CAP - 1u) {
      g_line[g_line_len++] = static_cast<char>(raw);
    } else {
      g_line_overflow = true;
    }
  }
}
