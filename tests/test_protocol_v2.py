"""Unit tests for host-side ESP32-S3 HIL v2 protocol client and parser.

Post-run analysis note:
Before admitting a Phase 2 HIL cohort into ClaimGate (``claimgate_bundle_v2``),
host scripts validate firmware identity (``HELLO`` -> ``McuProvenance``), 5-point
loopback sweep (``SELFTEST``), CRC-16 framing (``FRAME CRC16``), strict command
sequencing (``RESET -> CTRL -> STEP``), and hardware ``iso_dose`` schedule replay
(``arm == 3`` with integer ``iso_u_x1000``). Every transport error and fault flag
fails closed without coercing missing or malformed telemetry fields.
"""

from __future__ import annotations

import pytest

from hil_study.protocol_v2 import (
    ALPHA_V2,
    DEFAULT_CTRL_PARAMS_V2,
    EVAL_SEEDS_V2,
    FAMILY_A_SIZE_V2,
    POWER_SPEC_V2,
    FirmwareErrorResponse,
    HilV2Client,
    MockFirmwareV2Transport,
    ProtocolError,
    ProtocolOrderError,
    mcu_provenance_from_hello,
    parse_v2_error,
)


def test_constants_match_study_plan_v2() -> None:
    assert len(EVAL_SEEDS_V2) == 40
    assert (EVAL_SEEDS_V2[0], EVAL_SEEDS_V2[-1]) == (2001, 2040)
    assert POWER_SPEC_V2["effect_size"] == 0.55
    assert POWER_SPEC_V2["alpha"] == pytest.approx(ALPHA_V2 / FAMILY_A_SIZE_V2)
    assert POWER_SPEC_V2["target_power"] == 0.80
    assert POWER_SPEC_V2["test"] == "paired"
    assert POWER_SPEC_V2["alternative"] == "two-sided"


def test_protocol_v2_full_roundtrip_crc16_and_provenance() -> None:
    mock = MockFirmwareV2Transport(transport_mode="pwm_rc_ads1115", firmware_sha256="b" * 64)
    client = HilV2Client(mock, crc16=True)
    assert client.crc16_enabled is True

    hello = client.hello()
    assert hello["fw_schema"] == "hil_fw_v2"
    assert hello["transport_mode"] == "pwm_rc_ads1115"
    prov = mcu_provenance_from_hello(
        hello,
        board_id="esp32s3-cam-n16r8-b1",
        capture_metric_name="pwm_selftest_max_abs_err_pct",
        capture_error=0.05,
        median_latency_us=14.0,
        p99_latency_us=22.0,
        loopback_mode=True,
    )
    assert prov.mcu_arch == "esp32s3"
    assert prov.flash_bytes == 16 * 1024 * 1024
    assert prov.psram_bytes == 8 * 1024 * 1024
    assert prov.firmware_sha256 == "b" * 64
    assert prov.cpu_mhz == 240.0
    assert prov.transport_mode == "pwm_rc_ads1115"

    st = client.selftest()
    assert st["pass"] is True
    assert len(st["points"]) == 5

    wdt = client.wdt_test()
    assert wdt["ok"] is True
    assert wdt["cmd"] == "WDT_TEST"
    assert client.crc16_enabled is False
    assert client.reset_done is False
    assert client.ctrl_configured is False
    assert client.last_analog_settle_us is None
    client.set_frame_mode("CRC16")
    assert client.crc16_enabled is True

    rst = client.reset()
    assert rst["session_fault_latched"] is False
    assert client.reset_done is True
    assert client.ctrl_configured is False

    cfg = client.set_ctrl(
        kp=0.40,
        kd=4.00,
        k_iob=0.030,
        iob_tau_min=55.0,
        hypo_cutoff_mg_dl=95.0,
        u_basal_mu_min=6.25,
        analog_settle_us=25_000,
    )
    assert cfg["ctrl"]["u_basal_mu_min"] == pytest.approx(6.25)
    assert cfg["analog_settle_us"] == 25_000
    assert client.ctrl_configured is True

    # Closed-loop arm=1 step with strict field checks.
    s1 = client.step(2001, 0, 14500, arm=1, mode=0)
    assert s1["step_fault_flag"] == 0
    assert s1["session_fault_latched"] is False
    assert s1["crc_errors"] == 0
    assert s1["transport_mode"] == "pwm_rc_ads1115"
    assert s1["analog_status"] == "NOT_RUN"
    assert s1["u_drive"] == pytest.approx(s1["u_eff"], abs=1e-4)

    # Fault mode=2 latches session_fault_latched and leaves step_fault_flag per-step.
    s_fault = client.step(2001, 1, 11000, arm=1, mode=2)
    assert s_fault["step_fault_flag"] != 0
    assert s_fault["session_fault_latched"] is True
    assert s_fault["u_drive"] > s_fault["u_cmd"]

    # arm==3 hardware iso_dose replay encodes 6th arg iso_u_x1000.
    s_iso = client.step(2001, 2, 11000, arm=3, mode=0, iso_u_mu_min=18.375)
    assert s_iso["arm"] == 3
    assert s_iso["u_cmd"] == pytest.approx(18.375, abs=1e-4)
    assert mock.last_commands[-1] == "STEP 2001 2 11000 3 0 18375"

    # CTRL RESET restores firmware defaults and disarms ctrl_configured until re-set.
    cr = client.ctrl_reset()
    assert cr["action"] == "reset"
    assert cr["ctrl"] == DEFAULT_CTRL_PARAMS_V2
    assert client.ctrl_configured is False
    with pytest.raises(ProtocolOrderError):
        client.step(2001, 3, 11000, arm=1, mode=0)


def test_protocol_v2_order_and_arg_guards() -> None:
    mock = MockFirmwareV2Transport()
    client = HilV2Client(mock)

    with pytest.raises(ProtocolOrderError):
        client.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0)
    with pytest.raises(ProtocolOrderError):
        client.step(2001, 0, 11000, arm=1, mode=0)

    client.reset()
    with pytest.raises(ProtocolOrderError):
        client.step(2001, 0, 11000, arm=1, mode=0)

    client.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0)

    with pytest.raises(ValueError, match="iso_u_mu_min is required"):
        client.step(2001, 0, 11000, arm=3, mode=0)
    with pytest.raises(ValueError, match="must be None"):
        client.step(2001, 0, 11000, arm=1, mode=0, iso_u_mu_min=10.0)
    with pytest.raises(ProtocolError, match="<= 2015"):
        client.step(2001, 2016, 11000, arm=1, mode=0)
    with pytest.raises(ProtocolError, match="analog_settle_us"):
        client.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=1000)


def test_protocol_v2_error_parsing_and_invalid_char() -> None:
    parsed = parse_v2_error(
        {"ok": False, "err": "invalid_char", "crc_errors": 1, "format_errors": 2, "overflows": 0}
    )
    assert parsed["err"] == "invalid_char"
    assert parsed["crc_errors"] == 1
    assert parsed["format_errors"] == 2
    assert parsed["overflows"] == 0

    mock = MockFirmwareV2Transport()
    client = HilV2Client(mock)
    mock.inject_next_error(
        {"ok": False, "err": "invalid_char", "crc_errors": 0, "format_errors": 3, "overflows": 1}
    )
    with pytest.raises(FirmwareErrorResponse) as exc_info:
        client.hello()
    assert exc_info.value.err == "invalid_char"
    assert exc_info.value.format_errors == 3
    assert exc_info.value.overflows == 1

    # Reject boolean masquerading as int counter.
    with pytest.raises(ProtocolError):
        parse_v2_error({"ok": False, "err": "bad_crc", "crc_errors": True})


def test_protocol_v2_analog_settle_us_by_transport() -> None:
    # single_board_pwm defaults to 0 us and allows 0 on reset / ctrl_reset / set_ctrl.
    mock_pwm = MockFirmwareV2Transport(transport_mode="single_board_pwm")
    c_pwm = HilV2Client(mock_pwm)
    h_pwm = c_pwm.hello()
    assert h_pwm["analog_settle_us"] == 0
    assert h_pwm["analog_path_enabled"] is False
    rst_pwm = c_pwm.reset()
    assert rst_pwm["analog_settle_us"] == 0
    assert c_pwm.last_analog_settle_us == 0
    cr_pwm = c_pwm.ctrl_reset()
    assert cr_pwm["analog_settle_us"] == 0
    cfg_pwm = c_pwm.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=0)
    assert cfg_pwm["analog_settle_us"] == 0
    with pytest.raises(ProtocolError, match="analog_settle_us"):
        c_pwm.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=1000)

    # pwm_rc_ads1115 defaults to 50_000 us (5 * 10 ms) and rejects 0.
    mock_rc = MockFirmwareV2Transport(transport_mode="pwm_rc_ads1115")
    c_rc = HilV2Client(mock_rc)
    h_rc = c_rc.hello()
    assert h_rc["analog_settle_us"] == 50_000
    assert h_rc["analog_path_enabled"] is True
    assert c_rc.reset()["analog_settle_us"] == 50_000
    assert c_rc.ctrl_reset()["analog_settle_us"] == 50_000
    with pytest.raises(ProtocolError, match=">= 2000"):
        c_rc.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=0)

    # mcp4725_dac_ads1115 defaults to 5_000 us and rejects 0.
    mock_dac = MockFirmwareV2Transport(transport_mode="mcp4725_dac_ads1115")
    c_dac = HilV2Client(mock_dac)
    h_dac = c_dac.hello()
    assert h_dac["analog_settle_us"] == 5_000
    assert h_dac["analog_path_enabled"] is True
    assert c_dac.reset()["analog_settle_us"] == 5_000
    assert c_dac.ctrl_reset()["analog_settle_us"] == 5_000
    with pytest.raises(ProtocolError, match=">= 2000"):
        c_dac.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=0)

    # If analog hardware erroneously echoes 0 on RESET after HELLO, client fails closed.
    mock_rc.analog_settle_us = 0
    with pytest.raises(ProtocolError, match=">= 2000"):
        c_rc.reset()


def test_protocol_v2_rejects_nonstandard_json_and_step_echo_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock = MockFirmwareV2Transport()
    client = HilV2Client(mock)

    with pytest.raises(ProtocolError, match="Non-standard JSON constant"):
        client._decode_json_line('{"ok":true,"val":NaN}', expect_crc16=False)
    with pytest.raises(ProtocolError, match="Non-standard JSON constant"):
        client._decode_json_line('{"ok":true,"val":Infinity}', expect_crc16=False)

    client.reset()
    client.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=0)
    valid = client.step(2001, 0, 12000, arm=1, mode=0)

    for field, bad_val in (
        ("seed", 2002),
        ("seed", 2_147_483_648),
        ("step", 1),
        ("arm", 2),
        ("mode", 3),
    ):
        bad_reply = dict(valid)
        bad_reply[field] = bad_val
        monkeypatch.setattr(client, "_transact", lambda _cmd, *, expected_cmd=None, _r=bad_reply: _r)
        if field == "seed" and bad_val > 2_147_483_647:
            with pytest.raises(ProtocolError, match="<= 2147483647"):
                client.step(2001, 0, 12000, arm=1, mode=0)
        else:
            with pytest.raises(ProtocolError, match="STEP echo mismatch"):
                client.step(2001, 0, 12000, arm=1, mode=0)


def test_protocol_v2_selftest_ctrl_reset_g_target_and_reset_echo_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock = MockFirmwareV2Transport(transport_mode="single_board_pwm")
    client = HilV2Client(mock)

    # 1. SELFTEST overall_pass mismatch against individual points fails closed.
    valid_st = client.selftest()
    bad_pass_points = [dict(p) for p in valid_st["points"]]
    bad_pass_points[2]["pass"] = False
    monkeypatch.setattr(
        client,
        "_transact",
        lambda _cmd, *, expected_cmd=None: {"ok": True, "cmd": "SELFTEST", "points": bad_pass_points, "pass": True},
    )
    with pytest.raises(ProtocolError, match="overall pass=True inconsistent"):
        client.selftest()

    all_pass_false = {"ok": True, "cmd": "SELFTEST", "points": valid_st["points"], "pass": False}
    monkeypatch.setattr(client, "_transact", lambda _cmd, *, expected_cmd=None: all_pass_false)
    with pytest.raises(ProtocolError, match="overall pass=False inconsistent"):
        client.selftest()

    # 2. SELFTEST duplicate or missing duty_cmd sweep points fail closed.
    dup_sweep = [dict(p, duty_cmd=50.0) for p in valid_st["points"]]
    monkeypatch.setattr(
        client,
        "_transact",
        lambda _cmd, *, expected_cmd=None: {"ok": True, "cmd": "SELFTEST", "points": dup_sweep, "pass": True},
    )
    with pytest.raises(ProtocolError, match="does not cover distinct expected points"):
        client.selftest()

    # 3. CTRL RESET echo mismatch against DEFAULT_CTRL_PARAMS_V2 fails closed.
    bad_defaults = dict(DEFAULT_CTRL_PARAMS_V2, u_basal_mu_min=12.0, g_target_mg_dl=110.0)
    monkeypatch.setattr(
        client,
        "_transact",
        lambda _cmd, *, expected_cmd=None: {
            "ok": True,
            "cmd": "CTRL",
            "action": "reset",
            "ctrl": bad_defaults,
            "analog_settle_us": 0,
        },
    )
    with pytest.raises(ProtocolError, match="CTRL RESET echo mismatch for u_basal_mu_min"):
        client.ctrl_reset()

    # 4. _validate_ctrl_echo rejects wrong g_target_mg_dl.
    bad_target = dict(DEFAULT_CTRL_PARAMS_V2, g_target_mg_dl=125.0)
    monkeypatch.setattr(
        client,
        "_transact",
        lambda _cmd, *, expected_cmd=None: {
            "ok": True,
            "cmd": "CTRL",
            "action": "reset",
            "ctrl": bad_target,
            "analog_settle_us": 0,
        },
    )
    with pytest.raises(ProtocolError, match="g_target_mg_dl mismatch"):
        client.ctrl_reset()

    # 5. RESET after set_ctrl verifies active ctrl echo was preserved.
    monkeypatch.undo()
    client.reset()
    client.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 6.25, analog_settle_us=0)
    mock.ctrl["u_basal_mu_min"] = 8.0
    with pytest.raises(ProtocolError, match="RESET ctrl echo mismatch for u_basal_mu_min"):
        client.reset()
