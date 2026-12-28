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
    """Prove 5 ms cfg settle (~2.14*tau incl. 10 ms capture + 6.44 ms ADC mid) shows large RC lag vs 50 ms (~6.6*tau)."""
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

    under = _run_with_settle(5_000)   # 5 ms cfg + 10 ms capture + 6.44 ms ADC mid (~2.14 * tau)
    full = _run_with_settle(50_000)   # 50 ms cfg + 10 ms capture + 6.44 ms ADC mid (~6.64 * tau)

    # Analytical step-response RMSE at t_eff=21.44 ms (tau=10 ms, 75 pp swing) is ~8.36 pp (~8.2-8.4 pp with ripple).
    assert 7.5 < under["rmse"] < 9.5
    assert under["rmse"] > 40.0 * full["rmse"]
    assert 0.94 < under["ccc"] < 0.99
    assert full["rmse"] < 0.5
    assert full["max_abs_error"] < 1.0
    assert full["ccc"] > 0.9999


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
    mid_out = tmp_path / "bench.jsonl"
    with pytest.raises(ProtocolError, match="simulated mid-run fault"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--steps", "3", "--out", str(mid_out)])
    assert "b1_off" in events
    assert "close_COM14" in events
    assert "close_COM15" in events
    import json as _json_mid

    mid_lines = [_json_mid.loads(ln) for ln in mid_out.read_text(encoding="utf-8").splitlines()]
    assert mid_lines[-1]["record_type"] == "summary"
    assert mid_lines[-1]["complete"] is False
    assert mid_lines[-1]["steps_requested"] == 3
    assert mid_lines[-1]["steps_written"] == 1
    assert "simulated mid-run fault" in mid_lines[-1]["error"]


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
    assert len(lines) == 6
    hdr = lines[0]
    assert hdr["record_type"] == "provenance"
    assert hdr["modes"] == [0, 1, 2, 3]
    assert hdr["blind_guardian"] is False
    assert hdr["guardian_cfg"]["analog_settle_us"] == 25000
    assert hdr["sync_feedback"] is True
    assert hdr["feedback_source"] == "analog"

    steps = lines[1:-1]
    assert [s["oracle_mode"] for s in steps] == [0, 1, 2, 3]
    assert all(s["blind_guardian"] is False for s in steps)
    assert all(s["board2"]["settle_us"] == 25000 for s in steps)
    assert all(s["actual_feedback_source"] == "analog" for s in steps)

    summary = lines[-1]
    assert summary["record_type"] == "summary"
    assert summary["complete"] is True
    assert summary["steps_requested"] == 4
    assert summary["steps_written"] == 4
    assert summary["error"] is None


def test_dual_board_echo_checks_calibration_serial_and_pulse_span(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import json as _json
    import sys as _sys
    import types as _types

    import hil_study.dual_board_v2 as db_mod

    # 1. Exact continuous PERIOD_MIN_US / PERIOD_MAX_US match 1e6/1150 and 1e6/850.
    assert db_mod.PERIOD_MIN_US == pytest.approx(1_000_000.0 / 1150.0, rel=0.0, abs=1e-12)
    assert db_mod.PERIOD_MAX_US == pytest.approx(1_000_000.0 / 850.0, rel=0.0, abs=1e-12)

    # 2. Board 1 STEP & SYNC_DELIVERED and Board 2 MEASURE echo mismatch checks.
    sim = PhysicsDualBoardSim()
    sim.coordinator.handshake()
    sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    orig_b1_send = sim.t1.send_line
    valid_step = sim.board1.step(2001, 0, 12000, 1, 0)
    for field, bad_val in (("seed", 2002), ("step", 9), ("arm", 2), ("mode", 3)):
        bad = dict(valid_step)
        bad[field] = bad_val
        monkeypatch.setattr(sim.t1, "send_line", lambda _cmd, _b=bad: sim.t1._emit(_b))
        with pytest.raises(ProtocolError, match="Board 1 STEP echo mismatch"):
            sim.board1.step(2001, 0, 12000, 1, 0)
    monkeypatch.setattr(sim.t1, "send_line", orig_b1_send)

    sim.board1.step(2001, 3, 12000, 1, 0)
    monkeypatch.setattr(
        sim.t1,
        "send_line",
        lambda _cmd: sim.t1._emit(
            {
                "ok": True,
                "cmd": "SYNC_DELIVERED",
                "step": 2,
                "u_delivered": 8.0,
                "iob_mu_before_sync": 0.0,
                "iob_mu_after_sync": 8.0,
                "crc_errors": 0,
            }
        ),
    )
    with pytest.raises(ProtocolError, match="SYNC_DELIVERED step echo mismatch"):
        sim.board1.sync_delivered(8.0)
    monkeypatch.setattr(sim.t1, "send_line", orig_b1_send)

    orig_b2_send = sim.t2.send_line
    valid_meas = sim.board2.measure(4, expected_duty_pct=None)
    for field, bad_val in (("seq", 5), ("blind", False)):
        bad_m = dict(valid_meas)
        bad_m[field] = bad_val
        monkeypatch.setattr(sim.t2, "send_line", lambda _cmd, _b=bad_m: sim.t2._emit(_b))
        with pytest.raises(ProtocolError, match="Board 2 MEASURE echo mismatch"):
            sim.board2.measure(4, expected_duty_pct=None)
    monkeypatch.setattr(sim.t2, "send_line", orig_b2_send)

    # 3. _PySerialLineTransport validation, write_timeout, and single LF normalization.
    written: list[bytes] = []

    class _FakeSerialObj:
        def __init__(self, *, port: str, baudrate: int, timeout: float, write_timeout: float) -> None:
            assert baudrate == 115200
            assert timeout == 1.25
            assert write_timeout == 1.25

        def reset_input_buffer(self) -> None:
            return None

        def write(self, data: bytes) -> int:
            written.append(data)
            return len(data)

        def flush(self) -> None:
            return None

        def readline(self) -> bytes:
            return b'{"ok":true}\n'

        def close(self) -> None:
            return None

    monkeypatch.setitem(_sys.modules, "serial", _types.SimpleNamespace(Serial=_FakeSerialObj))
    with pytest.raises(ValueError, match="baud"):
        db_mod._PySerialLineTransport("COM14", baud=0, boot_wait_s=0.0)
    for bad_t in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="timeout_s"):
            db_mod._PySerialLineTransport("COM14", timeout_s=bad_t, boot_wait_s=0.0)
    tr = db_mod._PySerialLineTransport("COM14", baud=115200, timeout_s=1.25, boot_wait_s=0.0)
    tr.send_line("HELLO\r\n\n")
    tr.close()
    assert written == [b"HELLO\n"]

    # 4. CLI --timeout-s validation/forwarding and --vref-mv reflected in provenance calibration.
    for bad_cli_t in ("0", "-0.5", "nan"):
        with pytest.raises(SystemExit, match="--timeout-s"):
            main(["--port-board1", "COM14", "--port-board2", "COM15", "--timeout-s", bad_cli_t])

    seen_timeouts: list[float] = []
    shared_sim = PhysicsDualBoardSim()
    out_vref = tmp_path / "vref_cal.jsonl"

    class _TimeoutCapturingSerial:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            seen_timeouts.append(timeout_s)
            self.inner = shared_sim.t1 if port == "COM14" else shared_sim.t2

        def send_line(self, cmd: str) -> str:
            return self.inner.send_line(cmd)

        def close(self) -> None:
            return None

    monkeypatch.setattr(db_mod, "_PySerialLineTransport", _TimeoutCapturingSerial)
    rc = main(
        [
            "--port-board1",
            "COM14",
            "--port-board2",
            "COM15",
            "--steps",
            "1",
            "--timeout-s",
            "3.5",
            "--vref-mv",
            "3400",
            "--boot-wait-s",
            "0.0",
            "--out",
            str(out_vref),
        ]
    )
    assert rc == 0
    assert seen_timeouts == [3.5, 3.5]
    hdr_v = _json.loads(out_vref.read_text(encoding="utf-8").splitlines()[0])
    assert hdr_v["provenance"]["calibration"]["vref_v"] == pytest.approx(3.4)
    assert hdr_v["guardian_cfg"]["vref_mv"] == 3400

    # 5. handshake() failure still invokes b1.off() without masking original error.
    hs_events: list[str] = []

    class _FailHandshakeSerial:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            self.port = port
            hs_sim = PhysicsDualBoardSim()
            # Force anti-aliasing collision (identical MAC on both boards).
            hs_sim.t2.mac = hs_sim.t1.mac
            self.inner = hs_sim.t1 if port == "COM14" else hs_sim.t2

        def send_line(self, cmd: str) -> str:
            if self.port == "COM14" and "OFF" in cmd:
                hs_events.append("b1_off")
            return self.inner.send_line(cmd)

        def close(self) -> None:
            hs_events.append(f"close_{self.port}")

    monkeypatch.setattr(db_mod, "_PySerialLineTransport", _FailHandshakeSerial)
    with pytest.raises(db_mod.DualBoardIdentityError, match="share MAC"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--boot-wait-s", "0.0"])
    assert "b1_off" in hs_events
    assert "close_COM14" in hs_events and "close_COM15" in hs_events

    # 6. Exact pulse-window span (rising-to-rising) eliminates overshoot & duty-cycle false latches.
    sim_bw = PhysicsDualBoardSim()
    sim_bw.coordinator.handshake()
    sim_bw.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    sim_bw.wire.duty_10b = 512
    exp_pct_512 = (512 / PWM_MAX_DUTY_V2) * 100.0
    for freq_ok in (850.0, 1000.0, 1150.0):
        sim_bw.wire.pwm_freq_hz = freq_ok
        resp = sim_bw.board2.measure(0, expected_duty_pct=exp_pct_512)
        assert resp["step_fault_flag"] & FAULT_FREQ_DRIFT == 0
    for freq_bad in (840.0, 1160.0, 2000.0):
        sim_bw.wire.pwm_freq_hz = freq_bad
        resp = sim_bw.board2.measure(0, expected_duty_pct=exp_pct_512)
        assert resp["step_fault_flag"] & FAULT_FREQ_DRIFT

    for freq_hz in (850.2, 851.0, 1000.0, 1149.0, 1149.8):
        period_us = 1_000_000.0 / freq_hz
        for win_us in (10_000, 10_010, 10_050, 10_200):
            n_periods = int(win_us / period_us) - 1
            span_us = round(n_periods * period_us)
            assert db_mod.observe_pulse_window_cycles(
                2 * n_periods, win_us, periods=n_periods, period_sum_us=span_us
            ) is True
    for freq_bad in (840.0, 849.0, 1151.0, 1160.0, 2000.0):
        period_us = 1_000_000.0 / freq_bad
        n_periods = int(10_000 / period_us) - 1
        span_us = round(n_periods * period_us)
        assert db_mod.observe_pulse_window_cycles(
            2 * n_periods, 10_000, periods=n_periods, period_sum_us=span_us
        ) is False
    # Zero/single-edge fallback catches stuck wire and ultra-low frequency.
    assert db_mod.observe_pulse_window_cycles(0, 10_000, periods=0, period_sum_us=0) is False
    assert db_mod.observe_pulse_window_cycles(2, 10_000, periods=0, period_sum_us=0) is False


def test_per_cycle_period_bounds_measure_validation_serial_close_and_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import json as _json
    import sys as _sys
    import types as _types

    import hil_study.dual_board_v2 as db_mod
    from hil_study.transport_interface import PwmRcAds1115Transport

    # 1. Exact reciprocal bounds in PwmRcAds1115Transport match board2.ino and dual_board_v2.py.
    assert PwmRcAds1115Transport.period_min_us == pytest.approx(1_000_000.0 / 1150.0, rel=0.0, abs=1e-12)
    assert PwmRcAds1115Transport.period_max_us == pytest.approx(1_000_000.0 / 850.0, rel=0.0, abs=1e-12)

    # 2. Per-cycle min/max bounds catch partial-window 2 kHz glitch, single EMI bounce,
    #    and single 780 Hz stretched cycle even when reciprocal average stays inside [850, 1150] Hz.
    partial_2khz = (1000,) * 8 + (500,) * 2  # avg = 900 us = 1111.11 Hz (inside avg band!)
    assert db_mod.observe_pulse_window_cycles(
        2 * len(partial_2khz), 10_000, periods=len(partial_2khz), period_sum_us=sum(partial_2khz)
    ) is True
    assert db_mod.observe_pulse_window_cycles(
        2 * len(partial_2khz),
        10_000,
        periods=len(partial_2khz),
        period_sum_us=sum(partial_2khz),
        period_min_us=min(partial_2khz),
        period_max_us=max(partial_2khz),
    ) is False

    emi_bounce = (1000,) * 9 + (50,)  # avg = 905 us = 1104.97 Hz (inside avg band!)
    assert db_mod.observe_pulse_window_cycles(
        2 * len(emi_bounce),
        10_000,
        periods=len(emi_bounce),
        period_sum_us=sum(emi_bounce),
        period_min_us=min(emi_bounce),
        period_max_us=max(emi_bounce),
    ) is False

    stretched_780 = (1000,) * 8 + (1282,)  # avg = 1031.3 us = 969.6 Hz (inside avg band!)
    assert db_mod.observe_pulse_window_cycles(
        2 * len(stretched_780),
        10_000,
        periods=len(stretched_780),
        period_sum_us=sum(stretched_780),
        period_min_us=min(stretched_780),
        period_max_us=max(stretched_780),
    ) is False

    # Integer boundary verification: 869 fails, 870 passes; 1176 passes, 1177 fails.
    assert db_mod.observe_pulse_window_cycles(20, 10_000, periods=10, period_sum_us=10_000, period_min_us=869, period_max_us=1000) is False
    assert db_mod.observe_pulse_window_cycles(20, 10_000, periods=10, period_sum_us=10_000, period_min_us=870, period_max_us=1000) is True
    assert db_mod.observe_pulse_window_cycles(20, 10_000, periods=10, period_sum_us=10_000, period_min_us=1000, period_max_us=1176) is True
    assert db_mod.observe_pulse_window_cycles(20, 10_000, periods=10, period_sum_us=10_000, period_min_us=1000, period_max_us=1177) is False

    # End-to-end through _SimBoard2Transport + Board2GuardianClient.measure().
    sim = PhysicsDualBoardSim()
    sim.coordinator.handshake()
    sim.coordinator.prepare_episode(_default_ctrl(), GuardianConfig())
    for glitch in (partial_2khz, emi_bounce, stretched_780):
        sim.wire.cycle_periods_us = glitch
        rec = sim.coordinator.execute_step(2010, 0, 11000, arm=3, mode=0, iso_u_mu_min=60.0, blind_guardian=True)
        b2 = rec["board2"]
        assert b2["step_fault_flag"] & FAULT_FREQ_DRIFT
        assert b2["guard_fault"] == "period_oob"
        assert b2["periods"] == len(glitch)
        assert b2["period_sum_us"] == sum(glitch)
        assert b2["period_min_us"] == min(glitch)
        assert b2["period_max_us"] == max(glitch)
        assert b2["session_fault_latched"] is True
    sim.wire.cycle_periods_us = None

    # 3. MEASURE backward compatibility without optional cycle keys + validation of bad bounds/non-finite u_meas.
    orig_b2_send = sim.t2.send_line
    base_meas = sim.board2.measure(0, expected_duty_pct=None)
    legacy_meas = {k: v for k, v in base_meas.items() if k not in ("periods", "period_sum_us", "period_min_us", "period_max_us")}
    monkeypatch.setattr(sim.t2, "send_line", lambda _cmd: sim.t2._emit(legacy_meas))
    parsed_legacy = sim.board2.measure(0, expected_duty_pct=None)
    assert "periods" not in parsed_legacy

    inconsistent_meas = dict(base_meas, periods=5, period_min_us=1100, period_max_us=900)
    monkeypatch.setattr(sim.t2, "send_line", lambda _cmd: sim.t2._emit(inconsistent_meas))
    with pytest.raises(ProtocolError, match="inconsistent cycle bounds"):
        sim.board2.measure(0, expected_duty_pct=None)

    orig_b2_client_send = sim.board2._send
    for u_key in ("u_meas_digital_mu_min", "u_meas_analog_mu_min"):
        bad_u = dict(base_meas)
        bad_u[u_key] = float("inf")
        monkeypatch.setattr(sim.board2, "_send", lambda _cmd, _r=bad_u: _r)
        with pytest.raises(ProtocolError, match="must be finite"):
            sim.board2.measure(0, expected_duty_pct=None)
    monkeypatch.setattr(sim.board2, "_send", orig_b2_client_send)
    monkeypatch.setattr(sim.t2, "send_line", orig_b2_send)

    # 4. Board1Client.step() rejects out-of-range or bool duty_cmd.
    valid_b1 = sim.board1.step(2010, 0, 12000, 1, 0)
    orig_b1_send = sim.t1.send_line
    for bad_duty in (-1, 1024, True):
        bad_b1 = dict(valid_b1, duty_cmd=bad_duty)
        monkeypatch.setattr(sim.t1, "send_line", lambda _cmd, _b=bad_b1: sim.t1._emit(_b))
        with pytest.raises(ProtocolError, match="duty_cmd"):
            sim.board1.step(2010, 0, 12000, 1, 0)
    monkeypatch.setattr(sim.t1, "send_line", orig_b1_send)

    # 5. _PySerialLineTransport closes port on KeyboardInterrupt during boot_wait_s.
    closed_flag = {"closed": False}

    class _InterruptSerialObj:
        def __init__(self, *, port: str, baudrate: int, timeout: float, write_timeout: float) -> None:
            return None

        def reset_input_buffer(self) -> None:
            return None

        def close(self) -> None:
            closed_flag["closed"] = True

    def _boom_sleep(_secs: float) -> None:
        raise KeyboardInterrupt("simulated ctrl-c during boot wait")

    monkeypatch.setitem(_sys.modules, "serial", _types.SimpleNamespace(Serial=_InterruptSerialObj))
    monkeypatch.setattr(db_mod.time, "sleep", _boom_sleep)
    with pytest.raises(KeyboardInterrupt, match="simulated ctrl-c"):
        db_mod._PySerialLineTransport("COM14", boot_wait_s=0.5)
    assert closed_flag["closed"] is True

    # 6. CLI rejects timeout_s <= cfg_settle_us/1e6 + 0.15 and invalid --rc-tau-ms;
    #    stores valid --rc-tau-ms in DualBoardProvenance.
    with pytest.raises(SystemExit, match="cfg_settle_us"):
        main(["--port-board1", "COM14", "--port-board2", "COM15", "--cfg-settle-us", "500000", "--timeout-s", "0.65"])
    for bad_tau in ("0", "-2.5", "nan", "inf"):
        with pytest.raises(SystemExit, match="--rc-tau-ms"):
            main(["--port-board1", "COM14", "--port-board2", "COM15", "--rc-tau-ms", bad_tau])

    shared_sim = PhysicsDualBoardSim()
    out_tau = tmp_path / "rc_tau_prov.jsonl"

    class _TauFakeSerial:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            self.inner = shared_sim.t1 if port == "COM14" else shared_sim.t2

        def send_line(self, cmd: str) -> str:
            return self.inner.send_line(cmd)

        def close(self) -> None:
            return None

    monkeypatch.setattr(db_mod, "_PySerialLineTransport", _TauFakeSerial)
    rc = main(
        [
            "--port-board1",
            "COM14",
            "--port-board2",
            "COM15",
            "--steps",
            "1",
            "--rc-tau-ms",
            "22.5",
            "--boot-wait-s",
            "0.0",
            "--out",
            str(out_tau),
        ]
    )
    assert rc == 0
    hdr_tau = _json.loads(out_tau.read_text(encoding="utf-8").splitlines()[0])
    assert hdr_tau["provenance"]["calibration"]["rc_tau_ms"] == pytest.approx(22.5)
