"""Scientific verification suite for Dual-Board ESP32-S3 HIL v2.

Author: parvaz-jamie

All tests exercise physics-model simulation (``bench_executed=False``,
``status_tag="SIM_PHYSICS_MODEL_NOT_BENCH"``) — zero fabricated bench records.
Engineering inspiration only; NOT clinical validation or regulatory certification.
"""

from __future__ import annotations

import inspect
import math

import pytest

from hil_study.dual_board_v2 import (
    FAULT_ANALOG_NOT_READY,
    FAULT_ANALOG_OVERRANGE,
    FAULT_CHANNEL_DISAGREE,
    FAULT_FREQ_DRIFT,
    FAULT_NO_EDGES,
    FAULT_RAIL_MISMATCH,
    Board2GuardianClient,
    DualBoardIdentityError,
    GuardianConfig,
    PhysicsDualBoardSim,
    _build_mcu_provenance,
    _decode_json_object,
    bland_altman_stats,
    fault_detection_metrics,
    lins_ccc,
    main,
    rc_ads1115_error_budget,
)
from hil_study.protocol_v2 import (
    PWM_MAX_DUTY_V2,
    U_MAX_MU_MIN_V2,
    CtrlParamsV2,
    ProtocolError,
    ProtocolOrderError,
)


def _default_ctrl() -> CtrlParamsV2:
    return CtrlParamsV2(
        kp=0.40,
        kd=4.00,
        k_iob=0.030,
        iob_tau_min=55.0,
        hypo_cutoff_mg_dl=95.0,
        u_basal_mu_min=8.0,
    )


def test_rc_ads1115_error_budget_matches_hardware_guide() -> None:
    budget = rc_ads1115_error_budget()
    assert math.isclose(float(budget["tau_ms"]), 10.0, rel_tol=1e-6)
    assert math.isclose(float(budget["f_c_hz"]), 15.92, abs_tol=0.01)
    assert math.isclose(float(budget["settle_5tau_ms"]), 50.0, rel_tol=1e-6)
    assert math.isclose(float(budget["settle_5tau_fraction"]), 0.993262, abs_tol=1e-5)
    assert math.isclose(float(budget["divider_error_pct"]), 0.1664, abs_tol=0.001)
    assert math.isclose(float(budget["ripple_50pct_mvpp"]), 82.48, abs_tol=0.02)
    assert math.isclose(float(budget["ripple_50pct_lsb"]), 659.86, abs_tol=0.5)
    assert math.isclose(float(budget["avg_window_ms"]), 9.3023, abs_tol=0.01)
    assert math.isclose(float(budget["v_gpio1_high_v"]), 3.2283, abs_tol=0.005)
    assert math.isclose(float(budget["v_ih_min_v"]), 2.475, abs_tol=1e-4)
    assert budget["gpio1_logic_high_ok"] is True
    assert float(budget["rc_gain_2khz_db"]) < -40.0


def test_crc16_handshake_provenance_and_anti_aliasing() -> None:
    sim = PhysicsDualBoardSim()
    prov = sim.coordinator.handshake(use_crc16=True)
    assert prov.transport_mode == "pwm_rc_ads1115"
    assert prov.edge_capture_enabled is True
    assert prov.bench_executed is False
    assert prov.status_tag == "SIM_PHYSICS_MODEL_NOT_BENCH"
    assert prov.board2 is not None
    assert prov.board1.mac != prov.board2.mac
    assert sim.board1.crc16_mode is True
    assert sim.board2.crc16_mode is True
    b1_prov = sim.board1.mcu_provenance(median_latency_us=14.0, p99_latency_us=22.0)
    b2_prov = sim.board2.mcu_provenance(capture_error=0.17)
    assert b1_prov.board_id != b2_prov.board_id
    assert sim.board2.selftest()["pass"] is True

    # Identical MAC must fail closed.
    dup = PhysicsDualBoardSim(board1_mac="aa:bb:cc:dd:ee:99", board2_mac="aa:bb:cc:dd:ee:99")
    with pytest.raises(DualBoardIdentityError, match="share MAC"):
        dup.coordinator.handshake()

    # Duplicate port must fail closed.
    dup_port = PhysicsDualBoardSim(board1_port="COM14", board2_port="COM14")
    with pytest.raises(DualBoardIdentityError, match="share port"):
        dup_port.coordinator.handshake()

    # Wrong role swapped on Board 1 transport must fail closed.
    swapped = PhysicsDualBoardSim()
    swapped.board1 = type(swapped.board1)(swapped.t2, port="COM14")
    with pytest.raises(DualBoardIdentityError, match="Expected Board 1 role"):
        swapped.board1.hello()


def test_blind_mode3_rc_attenuation_ablation() -> None:
    """Prove ADS1115-only has 0% recall on 2 kHz mode=3 while parallel GPIO1 hits 100%."""
    sim = PhysicsDualBoardSim()
    sim.coordinator.handshake(use_crc16=True)
    sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig(analog_settle_us=50_000))

    y_true: list[bool] = []
    pred_ads_only: list[bool] = []
    pred_dual_gpio1: list[bool] = []
    duty_dig: list[float] = []
    duty_ana: list[float] = []

    for k in range(40):
        mode = 3 if 15 <= k < 25 else 0
        rec = sim.coordinator.execute_step(
            2001, k, 15000, arm=1, mode=mode, blind_guardian=True
        )
        b2 = rec["board2"]
        assert b2["blind"] is True
        duty_dig.append(float(b2["duty_pct_digital"]))
        duty_ana.append(float(b2["duty_pct_analog"]))
        y_true.append(mode == 3)
        # ADS1115-only detector: checks only cross-channel/voltage deviation from nominal duty.
        pred_ads_only.append(bool(b2["step_fault_flag"] & FAULT_CHANNEL_DISAGREE))
        # Dual-channel Guardian detector: parallel GPIO1 catches 2 kHz frequency drift.
        pred_dual_gpio1.append(bool(b2["step_fault_flag"] & FAULT_FREQ_DRIFT))

    m_ads = fault_detection_metrics(y_true, pred_ads_only)
    m_dual = fault_detection_metrics(y_true, pred_dual_gpio1)
    assert m_ads["step_level"]["recall"] == 0.0
    assert m_dual["step_level"]["recall"] == 1.0
    assert m_dual["step_level"]["precision"] == 1.0
    assert m_dual["step_level"]["f1"] == 1.0
    assert m_dual["ttd"]["median_steps"] == 0.0
    assert m_dual["false_alarm_rate"]["per_1000_clean_steps"] == 0.0

    # Under mode=3, RC-filtered ADS1115 closely matches digital duty, hiding the 2 kHz fault.
    ba = bland_altman_stats(duty_dig, duty_ana)
    assert abs(ba["mean_bias"]) < 1.0
    assert lins_ccc(duty_dig, duty_ana) > 0.99


def test_rc_under_settled_vs_5tau_bias() -> None:
    """Prove 0.5*tau (5 ms) produces severe RC lag bias vs 5*tau (50 ms) meeting LoA."""
    u_steps = [0.0, 90.0, 0.0, 90.0, 0.0, 90.0, 0.0, 90.0]

    def _run_with_settle(settle_us: int) -> dict[str, float]:
        sim = PhysicsDualBoardSim()
        sim.coordinator.handshake(use_crc16=True)
        sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig(analog_settle_us=settle_us))
        dig: list[float] = []
        ana: list[float] = []
        for k, u_val in enumerate(u_steps):
            rec = sim.coordinator.execute_step(
                2002, k, 11000, arm=3, mode=0, iso_u_mu_min=u_val, blind_guardian=True
            )
            dig.append(float(rec["board2"]["duty_pct_digital"]))
            ana.append(float(rec["board2"]["duty_pct_analog"]))
        ba = bland_altman_stats(dig, ana)
        ba["ccc"] = lins_ccc(dig, ana)
        return ba

    under = _run_with_settle(5_000)   # 0.5 * tau
    full = _run_with_settle(50_000)   # 5.0 * tau

    assert under["rmse"] > 20.0
    assert under["ccc"] < 0.80
    assert full["rmse"] < 1.0
    assert full["max_abs_error"] < 2.0
    assert full["ccc"] > 0.999


def test_blind_channel_disagree_open_rc_and_r_prot() -> None:
    # Case 1: Open RC wire (or shorted C1) -> analog reads 0 V while digital reads ~50%.
    sim_open_rc = PhysicsDualBoardSim()
    sim_open_rc.coordinator.handshake()
    sim_open_rc.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    sim_open_rc.wire.rc_open_wire = True
    rec = sim_open_rc.coordinator.execute_step(
        2003, 0, 11000, arm=3, mode=0, iso_u_mu_min=60.0, blind_guardian=True
    )
    assert rec["board2"]["step_fault_flag"] & FAULT_CHANNEL_DISAGREE
    assert rec["board2"]["session_fault_latched"] is True

    # Case 2: Shorted C1 -> same blind cross-channel catch.
    sim_short_c1 = PhysicsDualBoardSim()
    sim_short_c1.coordinator.handshake()
    sim_short_c1.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    sim_short_c1.wire.c1_shorted = True
    rec_c1 = sim_short_c1.coordinator.execute_step(
        2003, 0, 11000, arm=3, mode=0, iso_u_mu_min=60.0, blind_guardian=True
    )
    assert rec_c1["board2"]["step_fault_flag"] & FAULT_CHANNEL_DISAGREE

    # Case 3: Disconnected R_prot -> digital sees 0 edges while analog sits mid-scale (~1.65 V).
    sim_rprot = PhysicsDualBoardSim()
    sim_rprot.coordinator.handshake()
    sim_rprot.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    sim_rprot.wire.r_prot_open = True
    rec_rp = sim_rprot.coordinator.execute_step(
        2003, 0, 11000, arm=3, mode=0, iso_u_mu_min=60.0, blind_guardian=True
    )
    assert rec_rp["board2"]["step_fault_flag"] & FAULT_NO_EDGES
    assert rec_rp["board2"]["step_fault_flag"] & FAULT_CHANNEL_DISAGREE
    assert rec_rp["board2"]["session_fault_latched"] is True


def test_healthy_exact_rail_and_near_rail_zero_false_alarms() -> None:
    sim = PhysicsDualBoardSim()
    sim.coordinator.handshake()
    sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())

    duties = [0, 1, 2, 3, 4, 1019, 1020, 1021, 1022, PWM_MAX_DUTY_V2]
    for k, d in enumerate(duties):
        u_iso = (d / PWM_MAX_DUTY_V2) * U_MAX_MU_MIN_V2
        rec = sim.coordinator.execute_step(
            2004, k, 11000, arm=3, mode=0, iso_u_mu_min=u_iso, blind_guardian=False
        )
        b2 = rec["board2"]
        assert b2["step_fault_flag"] == 0, f"Unexpected fault at duty={d}: {b2}"
        assert b2["session_fault_latched"] is False


def test_fault_suite_confusion_matrix_and_agreement_metrics() -> None:
    """Verify stuck_low, stuck_high, partial_offset, gradual_drift, and mode=3 metrics."""
    sim = PhysicsDualBoardSim()
    sim.coordinator.handshake()
    sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig(duty_tol_pct=5.0))

    y_true: list[bool] = []
    y_pred: list[bool] = []
    dig_clean: list[float] = []
    ana_clean: list[float] = []

    for k in range(100):
        sim.wire.override_duty_pct_offset = 0.0
        mode = 0
        expected_fault = False
        if 10 <= k < 15:
            mode = 1  # stuck_low
            expected_fault = True
        elif 25 <= k < 30:
            mode = 2  # stuck_high
            expected_fault = True
        elif 40 <= k < 45:
            mode = 3  # 2 kHz freq glitch
            expected_fault = True
        elif 55 <= k < 60:
            sim.wire.override_duty_pct_offset = 10.0  # partial_offset +10 pp
            expected_fault = True
        elif 70 <= k < 80:
            drift = (k - 69) * 1.0  # gradual_drift +1 pp/step -> crosses 5 pp at k=75
            sim.wire.override_duty_pct_offset = drift
            expected_fault = drift > 5.0

        rec = sim.coordinator.execute_step(
            2005, k, 15000, arm=1, mode=mode, blind_guardian=False
        )
        b2 = rec["board2"]
        y_true.append(expected_fault)
        y_pred.append(b2["step_fault_flag"] != 0)
        if not expected_fault and mode == 0 and sim.wire.override_duty_pct_offset == 0.0:
            dig_clean.append(float(b2["duty_pct_digital"]))
            ana_clean.append(float(b2["duty_pct_analog"]))

    metrics = fault_detection_metrics(y_true, y_pred)
    assert metrics["step_level"]["precision"] == 1.0
    assert metrics["step_level"]["recall"] == 1.0
    assert metrics["step_level"]["f1"] == 1.0
    assert metrics["false_alarm_rate"]["per_1000_clean_steps"] == 0.0
    assert metrics["ttd"]["median_steps"] == 0.0
    ba = bland_altman_stats(dig_clean, ana_clean)
    assert abs(ba["mean_bias"]) < 0.5
    assert lins_ccc(dig_clean, ana_clean) > 0.998


def test_iso_dose_parity_and_sync_delivered_iob_under_stuck_high() -> None:
    sim_blind = PhysicsDualBoardSim()
    sim_blind.coordinator.handshake()
    sim_blind.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())

    sim_synced = PhysicsDualBoardSim()
    sim_synced.coordinator.handshake()
    sim_synced.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())

    # Step 0: inject stuck-high (mode=2) while commanding 12 mU/min via arm=3 iso_dose.
    rec_b = sim_blind.coordinator.execute_step(
        2006, 0, 11000, arm=3, mode=2, iso_u_mu_min=12.0, sync_feedback=False
    )
    rec_s = sim_synced.coordinator.execute_step(
        2006, 0, 11000, arm=3, mode=2, iso_u_mu_min=12.0, sync_feedback=True, feedback_source="digital"
    )
    assert rec_b["board1"]["u_cmd"] == pytest.approx(12.0)
    assert rec_b["board1"]["u_drive"] == pytest.approx(120.0)
    assert rec_s["sync_delivered"] is not None
    assert rec_s["sync_delivered"]["u_delivered"] == pytest.approx(120.0)
    # Synced controller reflects true 120 mU/min IOB increment (> blind 12 mU/min increment).
    assert rec_s["sync_delivered"]["iob_mu_after_sync"] > rec_b["board1"]["iob_mu_after"]

    # Step 1: verify closed-loop controller commands less insulin after audited IOB sync.
    next_b = sim_blind.coordinator.execute_step(2006, 1, 13000, arm=1, mode=0)
    next_s = sim_synced.coordinator.execute_step(2006, 1, 13000, arm=1, mode=0)
    assert next_s["board1"]["u_cmd"] < next_b["board1"]["u_cmd"]

    # Sync Step 1 once (valid), then duplicate SYNC_DELIVERED without new STEP must fail closed.
    sim_synced.board1.sync_delivered(10.0)
    with pytest.raises(ProtocolOrderError, match="preceding STEP"):
        sim_synced.board1.sync_delivered(10.0)


def test_i2c_fail_closed_and_overrange_latching() -> None:
    for err_status in ("i2c_nack", "i2c_timeout", "i2c_short_read"):
        sim = PhysicsDualBoardSim()
        sim.coordinator.handshake()
        sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
        sim.wire.override_analog_status = err_status
        rec = sim.coordinator.execute_step(2007, 0, 11000, arm=3, mode=0, iso_u_mu_min=40.0)
        b2 = rec["board2"]
        assert b2["analog_status"] == err_status
        assert b2["step_fault_flag"] & FAULT_ANALOG_NOT_READY
        assert b2["session_fault_latched"] is True

    # Overrange > 3.60 V (TI ADS1115 SBAS444 abs max @ VDD=3.3 V) must latch FAULT_ANALOG_OVERRANGE.
    sim_ov = PhysicsDualBoardSim()
    sim_ov.coordinator.handshake()
    sim_ov.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    sim_ov.wire.override_voltage_v = 3.72
    rec_ov = sim_ov.coordinator.execute_step(2007, 0, 11000, arm=3, mode=0, iso_u_mu_min=100.0)
    assert rec_ov["board2"]["step_fault_flag"] & FAULT_ANALOG_OVERRANGE
    assert rec_ov["board2"]["session_fault_latched"] is True

    # Expected exact rail mismatch must latch FAULT_RAIL_MISMATCH.
    sim_rm = PhysicsDualBoardSim()
    sim_rm.coordinator.handshake()
    sim_rm.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    rec_rm = sim_rm.coordinator.execute_step(
        2007, 0, 11000, arm=3, mode=2, iso_u_mu_min=0.0, blind_guardian=False
    )
    assert rec_rm["board2"]["step_fault_flag"] & FAULT_RAIL_MISMATCH
    assert rec_rm["board2"]["session_fault_latched"] is True


def test_zero_oracle_contract_and_cli_fail_closed() -> None:
    sig = inspect.signature(Board2GuardianClient.measure)
    assert "mode" not in sig.parameters
    assert "fault_mode" not in sig.parameters
    assert list(sig.parameters.keys()) == ["self", "seq", "expected_duty_pct"]

    with pytest.raises(SystemExit, match="both --port-board1 and --port-board2 are required"):
        main([])
    with pytest.raises(SystemExit, match="both --port-board1 and --port-board2 are required"):
        main(["--port-board1", "COM14"])
    with pytest.raises(SystemExit, match="distinct serial ports"):
        main(["--port-board1", "COM14", "--port-board2", "COM14"])
    with pytest.raises(SystemExit, match=r"--steps must be in \[1, 2016\]"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--steps", "0"])
    with pytest.raises(SystemExit, match="--baud must be > 0"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--baud", "0"])


def test_strict_fail_closed_validation_and_audit_regressions(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    # _decode_json_object rejects non-standard NaN/Infinity and non-bool ok.
    with pytest.raises(ProtocolError, match="Non-standard JSON constant"):
        _decode_json_object('{"ok":true,"val":NaN}', crc16_mode=False)
    with pytest.raises(ProtocolError, match="Non-standard JSON constant"):
        _decode_json_object('{"ok":true,"val":Infinity}', crc16_mode=False)
    with pytest.raises(ProtocolError, match="strict boolean 'ok'"):
        _decode_json_object('{"ok":"false","err":"x"}', crc16_mode=False)
    with pytest.raises(ProtocolError, match="strict boolean 'ok'"):
        _decode_json_object('{"ok":1}', crc16_mode=False)
    with pytest.raises(ProtocolError, match="non-empty string 'err'"):
        _decode_json_object('{"ok":false,"err":null}', crc16_mode=False)

    # GuardianConfig and provenance reject bool masquerading as int/float.
    with pytest.raises(ProtocolError, match="duty_tol_pct"):
        GuardianConfig(duty_tol_pct=True)  # type: ignore[arg-type]
    with pytest.raises(ProtocolError, match="flash_bytes"):
        _build_mcu_provenance(
            {
                "mcu_arch": "esp32s3",
                "mac": "aa:bb:cc:dd:ee:01",
                "flash_bytes": True,
                "psram_bytes": 8 * 1024 * 1024,
                "firmware_sha256": "1" * 64,
                "reset_reason": "POWERON",
                "cpu_mhz": 240,
            },
            transport_mode="dual_board1_pwm_out",
            capture_metric_name="actuator_latency_us",
        )

    # Board1/Board2 strict guards: bool args, out-of-range sync_delivered, CTRL invalidates sync,
    # invalid feedback_source, and CFG echo mismatch.
    sim = PhysicsDualBoardSim()
    sim.coordinator.handshake()
    sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    with pytest.raises(ProtocolError, match="seed must be a strict int"):
        sim.board1.step(True, 0, 12000, 1, 0)  # type: ignore[arg-type]
    with pytest.raises(ProtocolError, match="seq must be a strict int"):
        sim.board2.measure(True)  # type: ignore[arg-type]
    sim.board1.step(2001, 0, 12000, 1, 0)
    with pytest.raises(ProtocolError, match="out of bounds"):
        sim.board1.sync_delivered(-5.0)
    with pytest.raises(ProtocolError, match="out of bounds"):
        sim.board1.sync_delivered(200.0)
    # Reconfiguring CTRL clears pending sync so stale pre-CTRL state cannot be synced.
    sim.board1.ctrl(_default_ctrl())
    with pytest.raises(ProtocolOrderError, match="preceding STEP"):
        sim.board1.sync_delivered(8.0)

    with pytest.raises(ProtocolError, match="feedback_source"):
        sim.coordinator.execute_step(2001, 1, 12000, 1, 0, sync_feedback=True, feedback_source="bogus")

    # Board 2 CFG echo mismatch must fail closed.
    orig_send = sim.t2.send_line
    monkeypatch.setattr(
        sim.t2,
        "send_line",
        lambda cmd: sim.t2._emit(
            {
                "ok": True,
                "cmd": "CFG",
                "cfg": {
                    "analog_settle_us": 25000,
                    "duty_tol_pct": 5.0,
                    "ch_disagree_pct": 5.0,
                    "vref_mv": 3300,
                },
            }
        )
        if "CFG " in cmd
        else orig_send(cmd),
    )
    with pytest.raises(ProtocolError, match="CFG echo mismatch"):
        sim.board2.cfg(GuardianConfig(analog_settle_us=50000))
    monkeypatch.setattr(sim.t2, "send_line", orig_send)

    # Statistical helpers reject n < 2, NaN/Inf, bool arrays, and invalid parameters.
    with pytest.raises(ValueError, match="length >= 2"):
        bland_altman_stats([1.0], [2.0])
    with pytest.raises(ValueError, match="boolean"):
        bland_altman_stats([True, False], [True, False])
    with pytest.raises(ValueError, match="finite"):
        lins_ccc([1.0, float("nan")], [1.0, 2.0])
    with pytest.raises(ValueError, match="boolean"):
        lins_ccc([True, False], [True, False])
    with pytest.raises(ValueError, match="strict booleans"):
        fault_detection_metrics([1, 0], [1, 0])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="r1_ohm must be > 0"):
        rc_ads1115_error_budget(r1_ohm=0.0)
    b2k = rc_ads1115_error_budget(pwm_hz=2000.0)
    assert math.isclose(float(b2k["rc_gain_1khz_db"]), -35.96, abs_tol=0.05)
    assert math.isclose(float(b2k["rc_gain_2khz_db"]), -41.98, abs_tol=0.05)
    assert math.isclose(float(b2k["rc_gain_pwm_db"]), -41.98, abs_tol=0.05)

    # Near-rail mode=3 (2 kHz) triggers FAULT_FREQ_DRIFT when edges are captured.
    sim_nr = PhysicsDualBoardSim()
    sim_nr.wire.miss_near_rail_edges = False
    sim_nr.coordinator.handshake()
    sim_nr.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    duty_3_u = (3.0 / PWM_MAX_DUTY_V2) * 120.0
    rec_nr = sim_nr.coordinator.execute_step(
        2008, 0, 11000, arm=3, mode=3, iso_u_mu_min=duty_3_u, blind_guardian=False
    )
    assert rec_nr["board2"]["step_fault_flag"] & FAULT_FREQ_DRIFT

    # CLI main() calls Board 1 OFF and closes both ports even if a step fails mid-run.
    import hil_study.dual_board_v2 as db_mod

    events: list[str] = []

    class _FakeSerial:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 0.25) -> None:
            self.port = port
            self.sim = PhysicsDualBoardSim()
            self.inner = self.sim.t1 if port == "COM14" else self.sim.t2
            self.step_seen = False

        def send_line(self, cmd: str) -> str:
            if self.port == "COM14" and "OFF" in cmd:
                events.append("b1_off")
            if self.port == "COM14" and "STEP " in cmd:
                if self.step_seen:
                    raise ProtocolError("simulated mid-run fault")
                self.step_seen = True
            return self.inner.send_line(cmd)

        def close(self) -> None:
            events.append(f"close_{self.port}")

    monkeypatch.setattr(db_mod, "_PySerialLineTransport", _FakeSerial)
    with pytest.raises(ProtocolError, match="simulated mid-run fault"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--steps", "3", "--out", str(tmp_path / "bench.jsonl")])
    assert "b1_off" in events
    assert "close_COM14" in events
    assert "close_COM15" in events


def test_second_audit_fixes_fallback_selftest_and_blind_edges(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import inspect as _insp
    import json as _json

    import hil_study.dual_board_v2 as db_mod

    # 1. Default boot_wait_s >= 1.5 s (ESP32-S3 USB-UART DTR/RTS reset + ROM bootloader).
    bw_default = _insp.signature(db_mod._PySerialLineTransport.__init__).parameters["boot_wait_s"].default
    assert bw_default >= 1.5

    # 2. --steps > 2016 rejected fail-closed.
    with pytest.raises(SystemExit, match=r"\[1, 2016\]"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--steps", "2017"])

    # 3. Default i2c_scl_pin in _SimBoard2Transport matches board2/platformio.ini default (47).
    sim = PhysicsDualBoardSim()
    sim.coordinator.handshake()
    assert sim.board2.hello()["i2c_scl_pin"] == 47
    sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())

    # 4. High 2: feedback_source="analog" fails closed on analog error unless opted in.
    sim.wire.override_analog_status = "i2c_nack"
    with pytest.raises(ProtocolError, match="refusing silent fallback"):
        sim.coordinator.execute_step(
            2009, 0, 12000, arm=1, mode=0, sync_feedback=True, feedback_source="analog"
        )
    rec_fb = sim.coordinator.execute_step(
        2009,
        1,
        12000,
        arm=1,
        mode=0,
        sync_feedback=True,
        feedback_source="analog",
        allow_digital_fallback=True,
    )
    assert rec_fb["actual_feedback_source"] == "digital_fallback"
    assert rec_fb["feedback_degraded"] is True
    sim.wire.override_analog_status = None

    # 5. Medium 5: Board1Client.ctrl_reset() clears _pending_sync.
    sim.board1.step(2009, 2, 12000, 1, 0)
    sim.board1.ctrl_reset()
    with pytest.raises(ProtocolOrderError, match="preceding STEP"):
        sim.board1.sync_delivered(8.0)

    # 6. Medium 4: blind-mode 1-5 edges @ mid-scale (100 Hz) triggers FAULT_FREQ_DRIFT,
    #    while near-rail sparse 1-5 edges (duty=3/1023, ~0.01 V) produces zero false alarms.
    sim_lf = PhysicsDualBoardSim()
    sim_lf.coordinator.handshake()
    sim_lf.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    orig_cap = sim_lf.t2._simulate_gpio1_capture
    # 100 Hz half-period = 5 ms -> 2 edges, period_us = 0.0 (period_count < 2), mid-scale V = 1.65 V.
    monkeypatch.setattr(sim_lf.t2, "_simulate_gpio1_capture", lambda d, f: (2, 0.0, 0.0, 50.0, 0))
    sim_lf.wire.override_voltage_v = 1.65
    rec_lf = sim_lf.coordinator.execute_step(2009, 0, 12000, arm=3, mode=0, iso_u_mu_min=60.0, blind_guardian=True)
    assert rec_lf["board2"]["step_fault_flag"] & FAULT_FREQ_DRIFT

    sim_nr = PhysicsDualBoardSim()
    sim_nr.coordinator.handshake()
    sim_nr.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    monkeypatch.setattr(sim_nr.t2, "_simulate_gpio1_capture", lambda d, f: (2, 0.0, 0.0, 0.3, 0))
    sim_nr.wire.override_voltage_v = 0.01
    rec_nr = sim_nr.coordinator.execute_step(2009, 0, 12000, arm=3, mode=0, iso_u_mu_min=0.35, blind_guardian=True)
    assert not (rec_nr["board2"]["step_fault_flag"] & FAULT_FREQ_DRIFT)
    monkeypatch.setattr(sim_lf.t2, "_simulate_gpio1_capture", orig_cap)

    # 7. Low 6: _SimBoard2Transport validates CFG and MEASURE bounds cleanly (raw mode).
    sim_raw = PhysicsDualBoardSim()
    bad_cfg = _json.loads(sim_raw.t2.send_line("CFG 100 5.0 5.0 3300"))
    assert bad_cfg["ok"] is False and bad_cfg["err"] == "bad_args"
    bad_meas = _json.loads(sim_raw.t2.send_line("MEASURE 0 10001"))
    assert bad_meas["ok"] is False and bad_meas["err"] == "bad_args"
    bad_meas2 = _json.loads(sim_raw.t2.send_line("MEASURE -1 5000"))
    assert bad_meas2["ok"] is False and bad_meas2["err"] == "bad_args"

    # 8. Medium 3: main() aborts before writing out_path if b2.selftest() fails, calling b1.off().
    events: list[str] = []
    out_file = tmp_path / "should_not_exist.jsonl"

    class _FailSelftestSerial:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            self.port = port
            self.sim = PhysicsDualBoardSim()
            if port == "COM15":
                self.sim.wire.override_analog_status = "i2c_nack"
            self.inner = self.sim.t1 if port == "COM14" else self.sim.t2

        def send_line(self, cmd: str) -> str:
            if self.port == "COM14" and "OFF" in cmd:
                events.append("b1_off")
            return self.inner.send_line(cmd)

        def close(self) -> None:
            events.append(f"close_{self.port}")

    monkeypatch.setattr(db_mod, "_PySerialLineTransport", _FailSelftestSerial)
    with pytest.raises(ProtocolError, match="SELFTEST failed"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--steps", "2", "--out", str(out_file)])
    assert not out_file.exists()
    assert "b1_off" in events
    assert "close_COM14" in events and "close_COM15" in events


def test_dual_board_cli_new_flags_and_fail_closed_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import json as _json

    import hil_study.dual_board_v2 as db_mod

    def _boom_serial(*_args, **_kwargs) -> None:
        raise AssertionError("Serial transport must not be opened on invalid CLI args.")

    monkeypatch.setattr(db_mod, "_PySerialLineTransport", _boom_serial)
    with pytest.raises(SystemExit, match="--modes"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--modes", "4"])
    with pytest.raises(SystemExit, match="GuardianConfig"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--cfg-settle-us", "100"])

    shared_sim = PhysicsDualBoardSim()
    seen_boot_waits: list[float] = []
    out_file = tmp_path / "dual_flags.jsonl"

    class _SharedFakeSerial:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            seen_boot_waits.append(boot_wait_s)
            self.inner = shared_sim.t1 if port == "COM14" else shared_sim.t2

        def send_line(self, cmd: str) -> str:
            return self.inner.send_line(cmd)

        def close(self) -> None:
            return None

    monkeypatch.setattr(db_mod, "_PySerialLineTransport", _SharedFakeSerial)
    rc = main(
        [
            "--port-board1",
            "COM14",
            "--port-board2",
            "COM15",
            "--steps",
            "4",
            "--modes",
            "0,1,2,3",
            "--non-blind",
            "--cfg-settle-us",
            "25000",
            "--boot-wait-s",
            "0.0",
            "--sync-feedback",
            "--feedback-source",
            "analog",
            "--out",
            str(out_file),
        ]
    )
    assert rc == 0
    assert seen_boot_waits == [0.0, 0.0]

    lines = [_json.loads(ln) for ln in out_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 5
    hdr = lines[0]
    assert hdr["record_type"] == "provenance"
    assert hdr["modes"] == [0, 1, 2, 3]
    assert hdr["blind_guardian"] is False
    assert hdr["guardian_cfg"]["analog_settle_us"] == 25000
    assert hdr["sync_feedback"] is True
    assert hdr["feedback_source"] == "analog"

    steps = lines[1:]
    assert [s["oracle_mode"] for s in steps] == [0, 1, 2, 3]
    assert all(s["blind_guardian"] is False for s in steps)
    assert all(s["board2"]["settle_us"] == 25000 for s in steps)
    assert all(s["actual_feedback_source"] == "analog" for s in steps)
