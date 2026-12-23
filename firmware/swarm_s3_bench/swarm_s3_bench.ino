// SPDX-License-Identifier: MIT
// Standalone on-silicon bench harness for CodonTraceSwarm 0.12.11 on ESP32-S3 CAM (N16R8).
//
// Compile with arduino-cli referencing the unmodified sibling library:
//   arduino-cli compile --fqbn esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,CDCOnBoot=default ^
//     --library E:\Isi\repos\CodonTraceSwarm firmware\swarm_s3_bench
//
// Hardware honesty notes:
// - Targets ESP32-S3 CAM (N16R8, QFN56 rev v0.2, 16 MB flash, 8 MB OPI PSRAM, CH343 on COM14).
// - Does NOT touch GPIO35, GPIO36, or GPIO37 (wired to Octal PSRAM).
// - Does NOT enable or use Wi-Fi or MQTT radios.
// - CodonTraceSwarm 0.12.11 Device::begin() requires SessionConfig.wifi = true and Device::hello()
//   emits literal "wifi":true; this bench sets wifi=true solely to satisfy the codec precondition
//   and explicitly reports "wifi_flag_required_by_lib":true,"wifi_radio_enabled":false.
// - This harness verifies on-silicon compilation, depth-64 JSON rejection, zero-heap encoding,
//   Millis32 wraparound/rollback detection, MonitoredClock latching, and SampleScheduler drop
//   accounting. It does NOT claim live sensor calibration or Wi-Fi/MQTT transport validation.

#include <Arduino.h>
#include <CodonTraceSwarm.h>
#include <cts/Clock.h>
#include <cts/Command.h>
#include <cts/Millis32.h>
#include <cts/SampleScheduler.h>
#include <esp_system.h>
#include <cstring>
#include <cstdio>

namespace {

static cts::Device g_device;
static cts::CommandDecoder g_decoder;
static cts::SampleScheduler g_scheduler(g_device);

static char g_tx[cts::TxBytes];
static char g_deep[384];
static char g_out[768];
static char g_cmd_buf[16];
static size_t g_cmd_len = 0;
static bool g_ran_once = false;

class BenchTimeSource final : public cts::TimeSource {
public:
  cts::TimeObservation obs;
  cts::TimeObservation observe() noexcept override { return obs; }
};

static BenchTimeSource g_time_src;

static bool build_depth64_json(char *buf, size_t cap, size_t *out_len) {
  // Construct {"schema":"genesis_swarm_command_v1","a":[[...64 deep...]]}
  static const char kPrefix[] = "{\"a\":";
  const size_t prefix_len = sizeof(kPrefix) - 1;
  const size_t needed = prefix_len + 64 + 1 + 64 + 1;
  if (needed >= cap) {
    return false;
  }
  size_t pos = 0;
  std::memcpy(buf + pos, kPrefix, prefix_len);
  pos += prefix_len;
  for (int i = 0; i < 64; ++i) {
    buf[pos++] = '[';
  }
  buf[pos++] = '0';
  for (int i = 0; i < 64; ++i) {
    buf[pos++] = ']';
  }
  buf[pos++] = '}';
  buf[pos] = '\0';
  *out_len = pos;
  return true;
}

static bool init_device_once(bool *hello_ok, bool *invalid_is_null, int32_t *heap_delta, uint32_t *encode_us) {
  static bool initialized = false;
  static bool cached_hello_ok = false;
  static bool cached_invalid_null = false;

  if (!initialized) {
    cts::ChannelSpec spec;
    spec.name = "pwm_duty";
    spec.quantity = "duty_cycle";
    spec.unit = "pct";
    spec.descriptor.type = cts::ValueType::Scalar;
    spec.descriptor.model = cts::MeasurementModel::Direct;
    spec.descriptor.featureId = "pwm_capture_duty";
    spec.descriptor.configId = "s3_bench_v1";
    spec.descriptor.sourceUnit = "pct";
    spec.descriptor.hasRange = true;
    spec.descriptor.minimum = 0.0;
    spec.descriptor.maximum = 100.0;
    spec.descriptor.hasRate = true;
    spec.descriptor.minimumHz = 0.1;
    spec.descriptor.maximumHz = 10.0;

    if (g_device.define(spec) != cts::Error::Ok) {
      *hello_ok = false;
      *invalid_is_null = false;
      *heap_delta = 0;
      *encode_us = 0;
      return false;
    }
    if (g_device.allow("pwm_duty", cts::Operation::Sample) != cts::Error::Ok ||
        g_device.allow("pwm_duty", cts::Operation::SetRate) != cts::Error::Ok) {
      *hello_ok = false;
      *invalid_is_null = false;
      *heap_delta = 0;
      *encode_us = 0;
      return false;
    }
    cts::SessionConfig cfg;
    cfg.swarmId = "hil_bench";
    cfg.nodeId = "esp32s3_n16r8";
    cfg.bootId = "boot_01";
    cfg.processingVersion = "cts-bench-01211";
    cfg.wifi = true;  // Required precondition in CodonTraceSwarm 0.12.11; radio stays OFF.
    if (g_device.begin(cfg) != cts::Error::Ok) {
      *hello_ok = false;
      *invalid_is_null = false;
      *heap_delta = 0;
      *encode_us = 0;
      return false;
    }
    cached_hello_ok = (g_device.hello(g_tx, sizeof(g_tx)) == cts::Error::Ok);

    cts::Sample bad = cts::Sample::invalid("open_wire", 1800000000001ULL);
    if (g_device.reading("pwm_duty", bad, g_tx, sizeof(g_tx)) == cts::Error::Ok) {
      cached_invalid_null =
          (std::strstr(g_tx, "\"valid\":false") != nullptr) &&
          (std::strstr(g_tx, "\"value\":null") != nullptr);
    }
    g_scheduler.add("pwm_duty", 2.0, 1000000ULL);
    initialized = true;
  }

  *hello_ok = cached_hello_ok;
  *invalid_is_null = cached_invalid_null;

  const uint32_t heap_before = ESP.getFreeHeap();
  const int64_t t0 = esp_timer_get_time();
  bool all_ok = true;
  for (uint32_t i = 0; i < 1000; ++i) {
    cts::Sample s = cts::Sample::scalar(50.0, 1800000001000ULL + i);
    if (g_device.reading("pwm_duty", s, g_tx, sizeof(g_tx)) != cts::Error::Ok) {
      all_ok = false;
      break;
    }
  }
  const int64_t t1 = esp_timer_get_time();
  const uint32_t heap_after = ESP.getFreeHeap();
  *heap_delta = static_cast<int32_t>(heap_after) - static_cast<int32_t>(heap_before);
  *encode_us = static_cast<uint32_t>(t1 - t0);
  return all_ok;
}

static bool test_depth64_rejection(const char **err_name_out) {
  size_t deep_len = 0;
  if (!build_depth64_json(g_deep, sizeof(g_deep), &deep_len)) {
    *err_name_out = "bench_buf";
    return false;
  }
  cts::CommandContext ctx;
  ctx.swarmId = "hil_bench";
  ctx.nodeId = "esp32s3_n16r8";
  ctx.bootId = "boot_01";
  ctx.nowMs = 1800000001000ULL;
  cts::Command cmd;
  cts::CommandError err = g_decoder.decode(g_deep, deep_len, ctx, cmd);
  *err_name_out = cts::commandErrorName(err);
  return err == cts::CommandError::Capacity;
}

static bool test_valid_command_decode(const char **err_name_out) {
  static const char kValid[] =
      "{\"schema\":\"genesis_swarm_command_v1\",\"swarm_id\":\"hil_bench\","
      "\"node_id\":\"esp32s3_n16r8\",\"boot_id\":\"boot_01\","
      "\"command_id\":\"cmd_01\",\"operation\":\"set_rate\","
      "\"params\":{\"channel\":\"pwm_duty\",\"hz\":2.0},"
      "\"created_ms\":1800000000500,\"expires_ms\":1800000010000,\"status\":\"pending\"}";
  cts::CommandContext ctx;
  ctx.swarmId = "hil_bench";
  ctx.nodeId = "esp32s3_n16r8";
  ctx.bootId = "boot_01";
  ctx.nowMs = 1800000001000ULL;
  cts::Command cmd;
  cts::CommandError err = g_decoder.decode(kValid, sizeof(kValid) - 1, ctx, cmd);
  *err_name_out = cts::commandErrorName(err);
  return (err == cts::CommandError::Ok) && (cmd.operation == cts::Operation::SetRate);
}

static bool test_millis32_rollover_and_fault(uint64_t *wrapped_elapsed) {
  cts::Millis32 m;
  bool ok = m.update(0xFFFFFFF0u);
  ok = ok && m.update(0x00000010u);
  *wrapped_elapsed = m.elapsedMs();
  const bool wrap_ok = ok && (*wrapped_elapsed == 32ULL) && m.ready();
  // Backward jump (>= 2^31 delta) must latch fault.
  const bool jump_rejected = !m.update(0x00000005u) && m.faulted();
  return wrap_ok && jump_rejected;
}

static bool test_monitored_clock_rollback() {
  cts::ClockLimits limits;
  limits.maxSyncAgeMs = 60000;
  limits.maxUncertaintyMs = 100;
  limits.maxStepMs = 50;
  limits.requireKnownUncertainty = true;
  cts::MonitoredClock clk(g_time_src, limits);

  g_time_src.obs.utcMs = 1800000000000ULL;
  g_time_src.obs.monotonicMs = 1000ULL;
  g_time_src.obs.syncAgeMs = 50ULL;
  g_time_src.obs.uncertaintyMs = 10ULL;
  g_time_src.obs.synchronized = true;
  g_time_src.obs.ageKnown = true;
  g_time_src.obs.uncertaintyKnown = true;
  cts::ClockReading r1 = clk.read();
  if (!r1.synchronized) {
    return false;
  }
  // Roll monotonic clock backwards: must latch MonotonicRollback fault.
  g_time_src.obs.utcMs = 1800000000100ULL;
  g_time_src.obs.monotonicMs = 900ULL;
  g_time_src.obs.syncAgeMs = 50ULL;
  g_time_src.obs.uncertaintyMs = 10ULL;
  g_time_src.obs.synchronized = true;
  g_time_src.obs.ageKnown = true;
  g_time_src.obs.uncertaintyKnown = true;
  cts::ClockReading r2 = clk.read();
  const cts::ClockHealth &h = clk.health();
  return (!r2.synchronized) && h.latched && (h.state == cts::ClockState::MonotonicRollback);
}

static bool test_scheduler_drops(uint64_t *missed_out) {
  // Poll far past 2 Hz period (0.5 s) -> single emit with missed slots counted.
  cts::SchedulePoll p = g_scheduler.poll(3500000ULL);
  *missed_out = p.missed;
  return (p.code == cts::SchedulerCode::Ok) && p.due && (p.missed >= 4ULL);
}

static void run_bench() {
  bool hello_ok = false;
  bool invalid_null = false;
  int32_t heap_delta = 0;
  uint32_t encode_us = 0;
  const bool encode_ok = init_device_once(&hello_ok, &invalid_null, &heap_delta, &encode_us);

  const char *depth_err = "none";
  const bool depth64_ok = test_depth64_rejection(&depth_err);

  const char *valid_err = "none";
  const bool valid_cmd_ok = test_valid_command_decode(&valid_err);

  uint64_t wrapped_elapsed = 0;
  const bool millis_ok = test_millis32_rollover_and_fault(&wrapped_elapsed);

  const bool clock_ok = test_monitored_clock_rollback();

  uint64_t missed = 0;
  const bool sched_ok = test_scheduler_drops(&missed);

  const bool all_pass = hello_ok && invalid_null && encode_ok && (heap_delta == 0) &&
                        depth64_ok && valid_cmd_ok && millis_ok && clock_ok && sched_ok;

  const int n = std::snprintf(
      g_out, sizeof(g_out),
      "{\"schema\":\"cts_s3_bench_v1\",\"pass\":%s,\"chip_rev\":%u,\"cpu_mhz\":%u,"
      "\"flash_bytes\":%u,\"psram_bytes\":%u,\"hello_ok\":%s,\"invalid_is_null\":%s,"
      "\"encode_1000_ok\":%s,\"encode_1000_us\":%u,\"heap_delta_bytes\":%ld,"
      "\"depth64_rejected\":%s,\"depth64_err\":\"%s\",\"valid_cmd_ok\":%s,"
      "\"valid_cmd_err\":\"%s\",\"millis32_ok\":%s,\"millis32_elapsed\":%llu,"
      "\"clock_rollback_latched\":%s,\"scheduler_drop_ok\":%s,\"scheduler_missed\":%llu,"
      "\"wifi_flag_required_by_lib\":true,\"wifi_radio_enabled\":false}",
      all_pass ? "true" : "false",
      static_cast<unsigned>(ESP.getChipRevision()),
      static_cast<unsigned>(ESP.getCpuFreqMHz()),
      static_cast<unsigned>(ESP.getFlashChipSize()),
      static_cast<unsigned>(ESP.getPsramSize()),
      hello_ok ? "true" : "false",
      invalid_null ? "true" : "false",
      encode_ok ? "true" : "false",
      static_cast<unsigned>(encode_us),
      static_cast<long>(heap_delta),
      depth64_ok ? "true" : "false",
      depth_err,
      valid_cmd_ok ? "true" : "false",
      valid_err,
      millis_ok ? "true" : "false",
      static_cast<unsigned long long>(wrapped_elapsed),
      clock_ok ? "true" : "false",
      sched_ok ? "true" : "false",
      static_cast<unsigned long long>(missed));
  if (n > 0 && static_cast<size_t>(n) < sizeof(g_out)) {
    Serial.println(g_out);
  } else {
    Serial.println("{\"schema\":\"cts_s3_bench_v1\",\"pass\":false,\"err\":\"tx_overflow\"}");
  }
}

}  // namespace

void setup() {
  Serial.begin(115200);
  delay(250);
  run_bench();
  g_ran_once = true;
}

void loop() {
  while (Serial.available() > 0) {
    const int raw = Serial.read();
    if (raw == '\r') {
      continue;
    }
    if (raw == '\n') {
      g_cmd_buf[g_cmd_len] = '\0';
      if (std::strcmp(g_cmd_buf, "RUN") == 0) {
        run_bench();
      } else if (g_cmd_len > 0) {
        Serial.println("{\"ok\":false,\"err\":\"unknown_cmd\",\"supported\":[\"RUN\"]}");
      }
      g_cmd_len = 0;
    } else if (g_cmd_len < sizeof(g_cmd_buf) - 1) {
      g_cmd_buf[g_cmd_len++] = static_cast<char>(raw);
    }
  }
  (void)g_ran_once;
  delay(10);
}
