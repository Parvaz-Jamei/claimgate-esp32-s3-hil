"""Unit tests for single-board ESP32-S3 HIL v2 live CLI runner and WDT state reset.

Author: parvaz-jamie
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

import hil_study.single_board_v2 as sb_mod
from hil_study.protocol_v2 import HilV2Client, MockFirmwareV2Transport, ProtocolError


def test_wdt_test_resets_client_framing_and_session_state() -> None:
    mock = MockFirmwareV2Transport(transport_mode="single_board_pwm")
    client = HilV2Client(mock, crc16=True)
    client.hello()
    client.reset()
    client.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=0)
    assert client.crc16_enabled is True
    assert client.reset_done is True
    assert client.ctrl_configured is True
    assert client.last_analog_settle_us == 0

    wdt = client.wdt_test()
    assert wdt["ok"] is True
    assert wdt["cmd"] == "WDT_TEST"
    assert client.crc16_enabled is False
    assert client.reset_done is False
    assert client.ctrl_configured is False
    assert client.last_analog_settle_us is None


def test_single_board_serial_transport_never_emits_double_lf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written_raw: list[bytes] = []
    written_crc: list[bytes] = []
    state = {"reset_buf_calls": 0, "closed": False}

    class _FakePySerial:
        def __init__(
            self,
            *,
            port: str,
            baudrate: int,
            timeout: float,
            write_timeout: float | None = None,
        ) -> None:
            self.port = port
            self.baudrate = baudrate
            self.timeout = timeout
            self.write_timeout = write_timeout
            assert write_timeout == 1.5
            self._mock = MockFirmwareV2Transport(transport_mode="single_board_pwm")
            self._reply = b""
            self._active_log = written_raw

        def reset_input_buffer(self) -> None:
            state["reset_buf_calls"] += 1

        def write(self, data: bytes) -> int:
            self._active_log.append(data)
            assert b"\n\n" not in data
            assert data.endswith(b"\n")
            assert data.count(b"\n") == 1
            self._reply = self._mock.send_line(data.decode("utf-8")).encode("utf-8")
            return len(data)

        def flush(self) -> None:
            return None

        def readline(self) -> bytes:
            return self._reply

        def close(self) -> None:
            state["closed"] = True

    fake_serial_mod = types.SimpleNamespace(Serial=_FakePySerial)
    monkeypatch.setitem(sys.modules, "serial", fake_serial_mod)

    transport = sb_mod._SingleBoardSerialTransport("COM9", baud=115200, timeout_s=1.5, boot_wait_s=0.0)
    try:
        assert state["reset_buf_calls"] == 1
        client = HilV2Client(transport, crc16=False)
        client.hello()
        transport._ser._active_log = written_crc  # type: ignore[attr-defined]
        client.set_frame_mode("CRC16")
        client.reset()
        client.set_ctrl(0.40, 4.00, 0.030, 55.0, 95.0, 8.0, analog_settle_us=0)
        client.step(2001, 0, 12000, arm=1, mode=0)
    finally:
        transport.close()

    assert state["closed"] is True
    assert written_raw == [b"HELLO\n"]
    assert len(written_crc) == 4
    for frame in written_crc:
        assert frame.endswith(b"\n")
        assert b"\n\n" not in frame
        assert frame.count(b"\n") == 1
    assert written_crc[0] == b"FRAME CRC16\n"
    assert b"*" in written_crc[1]
    assert b"*" in written_crc[2]
    assert b"*" in written_crc[3]


def test_single_board_main_fail_closed_validation_and_gates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _boom_serial(*_args, **_kwargs) -> None:
        raise AssertionError("Serial transport must not be opened on invalid CLI args.")

    monkeypatch.setattr(sb_mod, "_SingleBoardSerialTransport", _boom_serial)

    with pytest.raises(SystemExit, match="--port"):
        sb_mod.main([])
    with pytest.raises(SystemExit, match=r"\[1, 2016\]"):
        sb_mod.main(["--port", "COM9", "--steps", "0"])
    with pytest.raises(SystemExit, match=r"\[1, 2016\]"):
        sb_mod.main(["--port", "COM9", "--steps", "2017"])
    with pytest.raises(SystemExit, match="--modes"):
        sb_mod.main(["--port", "COM9", "--modes", "9"])
    with pytest.raises(SystemExit, match="--modes"):
        sb_mod.main(["--port", "COM9", "--modes", ""])

    # Wrong transport_mode fails closed before creating --out; RESET and close still run.
    wrong_events: list[str] = []
    wrong_out = tmp_path / "wrong_fw.jsonl"

    class _WrongFwTransport:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            self._mock = MockFirmwareV2Transport(transport_mode="pwm_rc_ads1115")

        def send_line(self, cmd: str) -> str:
            if cmd.strip().startswith("RESET"):
                wrong_events.append("reset")
            return self._mock.send_line(cmd)

        def close(self) -> None:
            wrong_events.append("close")

    monkeypatch.setattr(sb_mod, "_SingleBoardSerialTransport", _WrongFwTransport)
    with pytest.raises(ProtocolError, match="single_board_pwm"):
        sb_mod.main(["--port", "COM9", "--boot-wait-s", "0.0", "--out", str(wrong_out)])
    assert not wrong_out.exists()
    assert "reset" in wrong_events
    assert "close" in wrong_events

    # Failed SELFTEST aborts before creating --out; RESET runs in finally and port closes.
    st_events: list[str] = []
    st_out = tmp_path / "failed_selftest.jsonl"

    class _FailSelftestTransport:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            self._mock = MockFirmwareV2Transport(transport_mode="single_board_pwm")

        def send_line(self, cmd: str) -> str:
            stripped = cmd.strip()
            if stripped.startswith("RESET"):
                st_events.append("reset")
            if stripped.startswith("SELFTEST"):
                points = [
                    {
                        "duty_cmd": float(pct),
                        "duty_cap": 0.0 if pct == 50 else float(pct),
                        "edges": 0 if pct in (0, 50, 100) else 20,
                        "period_us": 0.0 if pct in (0, 50, 100) else 1000.0,
                        "err_pct": 50.0 if pct == 50 else 0.0,
                        "guard_fault": "stuck" if pct == 50 else "none",
                        "pass": pct != 50,
                    }
                    for pct in (0, 25, 50, 75, 100)
                ]
                return self._mock._emit({"ok": True, "cmd": "SELFTEST", "points": points, "pass": False})
            return self._mock.send_line(cmd)

        def close(self) -> None:
            st_events.append("close")

    monkeypatch.setattr(sb_mod, "_SingleBoardSerialTransport", _FailSelftestTransport)
    with pytest.raises(ProtocolError, match="SELFTEST failed"):
        sb_mod.main(["--port", "COM9", "--boot-wait-s", "0.0", "--out", str(st_out)])
    assert not st_out.exists()
    assert "reset" in st_events
    assert "close" in st_events


def test_single_board_main_mocked_run_all_modes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    out_file = tmp_path / "sb_bench.jsonl"
    commands_seen: list[str] = []

    class _OkTransport:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            self._mock = MockFirmwareV2Transport(transport_mode="single_board_pwm")
            assert boot_wait_s == 0.0

        def send_line(self, cmd: str) -> str:
            assert cmd.count("\n") == 1 and cmd.endswith("\n")
            commands_seen.append(cmd.strip())
            return self._mock.send_line(cmd)

        def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(sb_mod, "_SingleBoardSerialTransport", _OkTransport)
    rc = sb_mod.main(
        [
            "--port",
            "COM9",
            "--boot-wait-s",
            "0.0",
            "--modes",
            "0,1,2,3",
            "--steps",
            "4",
            "--out",
            str(out_file),
        ]
    )
    assert rc == 0
    assert events == ["close"]
    assert commands_seen[-1].startswith("RESET")

    lines = [json.loads(ln) for ln in out_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 6
    hdr = lines[0]
    assert hdr["record_type"] == "provenance"
    assert hdr["bench_executed"] is True
    assert hdr["status_tag"] == "BENCH_EXECUTED"
    assert hdr["transport_mode"] == "single_board_pwm"
    assert hdr["framing"] == "crc16"
    assert hdr["modes"] == [0, 1, 2, 3]
    assert hdr["provenance"]["transport_mode"] == "single_board_pwm"

    steps = lines[1:-1]
    assert [s["record_type"] for s in steps] == ["step"] * 4
    assert [s["step"] for s in steps] == [0, 1, 2, 3]
    assert [s["mode"] for s in steps] == [0, 1, 2, 3]
    assert all(s["bench_executed"] is True for s in steps)
    assert all(s["status_tag"] == "BENCH_EXECUTED" for s in steps)
    assert all(s["transport_mode"] == "single_board_pwm" for s in steps)

    summary = lines[-1]
    assert summary["record_type"] == "summary"
    assert summary["complete"] is True
    assert summary["steps_requested"] == 4
    assert summary["steps_written"] == 4
    assert summary["error"] is None


def test_single_board_main_writes_incomplete_summary_on_midrun_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out_file = tmp_path / "sb_partial.jsonl"

    class _MidFailTransport:
        def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = 2.0, boot_wait_s: float = 2.0) -> None:
            self._mock = MockFirmwareV2Transport(transport_mode="single_board_pwm")
            self._step_calls = 0

        def send_line(self, cmd: str) -> str:
            if "STEP " in cmd or cmd.startswith("STEP "):
                self._step_calls += 1
                if self._step_calls == 2:
                    raise ProtocolError("simulated single-board mid-run fault")
            return self._mock.send_line(cmd)

        def close(self) -> None:
            return None

    monkeypatch.setattr(sb_mod, "_SingleBoardSerialTransport", _MidFailTransport)
    with pytest.raises(ProtocolError, match="simulated single-board mid-run fault"):
        sb_mod.main(
            [
                "--port",
                "COM9",
                "--boot-wait-s",
                "0.0",
                "--raw-framing",
                "--steps",
                "3",
                "--out",
                str(out_file),
            ]
        )

    lines = [json.loads(ln) for ln in out_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 3
    assert lines[0]["record_type"] == "provenance"
    assert lines[1]["record_type"] == "step"
    summary = lines[-1]
    assert summary["record_type"] == "summary"
    assert summary["complete"] is False
    assert summary["steps_requested"] == 3
    assert summary["steps_written"] == 1
    assert "simulated single-board mid-run fault" in summary["error"]


def test_single_board_serial_transport_closes_on_boot_wait_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_state = {"closed": False}

    class _InterruptPySerial:
        def __init__(
            self,
            *,
            port: str,
            baudrate: int,
            timeout: float,
            write_timeout: float | None = None,
        ) -> None:
            return None

        def reset_input_buffer(self) -> None:
            return None

        def close(self) -> None:
            closed_state["closed"] = True

    def _interrupt_sleep(_secs: float) -> None:
        raise KeyboardInterrupt("simulated ctrl-c during boot wait")

    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=_InterruptPySerial))
    monkeypatch.setattr(sb_mod.time, "sleep", _interrupt_sleep)
    with pytest.raises(KeyboardInterrupt, match="simulated ctrl-c"):
        sb_mod._SingleBoardSerialTransport("COM9", boot_wait_s=0.5)
    assert closed_state["closed"] is True


def test_single_board_rts_reset_provenance_latency_summary_and_seed_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_file = tmp_path / "sb_r2.jsonl"
    rts_events: list[tuple[str, bool]] = []

    class _FakeRtsSerial:
        def __init__(self, port: str, baudrate: int, timeout: float, write_timeout: float) -> None:
            self._mock = MockFirmwareV2Transport(transport_mode="single_board_pwm")
            self._reply = b""

        def __setattr__(self, name: str, value: object) -> None:
            if name in ("dtr", "rts"):
                rts_events.append((name, bool(value)))
            object.__setattr__(self, name, value)

        def reset_input_buffer(self) -> None:
            return None

        def write(self, data: bytes) -> int:
            self._reply = self._mock.send_line(data.decode("utf-8")).encode("utf-8")
            return len(data)

        def flush(self) -> None:
            return None

        def readline(self) -> bytes:
            return self._reply

        def close(self) -> None:
            return None

    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=_FakeRtsSerial))
    monkeypatch.setattr(sb_mod.time, "sleep", lambda _s: None)

    rc = sb_mod.main(
        [
            "--port",
            "COM9",
            "--boot-wait-s",
            "0.0",
            "--rts-reset",
            "--seed",
            "2001",
            "--steps",
            "4",
            "--modes",
            "0,1,2,3",
            "--reset-between-modes",
            "--dmm-r-prot-ohm",
            "998.5",
            "--dmm-vref-b1-v",
            "3.294",
            "--out",
            str(out_file),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "EVAL_SEEDS_V2" in captured.err
    assert ("dtr", False) in rts_events
    assert ("rts", True) in rts_events
    assert ("rts", False) in rts_events

    lines = [json.loads(ln) for ln in out_file.read_text(encoding="utf-8").splitlines()]
    hdr, summary = lines[0], lines[-1]
    assert hdr["timestamp_utc"]
    assert hdr["seed"] == 2001
    assert hdr["reset_method"] == "rts_hardware_reset"
    assert hdr["rts_reset_pulsed"] is True
    assert hdr["chip_rev"] == 2
    assert hdr["dmm_r_prot_ohm"] == 998.5
    assert hdr["dmm_vref_b1_v"] == 3.294
    assert hdr["latency_header_placeholder"] is True
    assert summary["timestamp_utc"]
    assert summary["latency_us_summary"]["count"] == 4
    assert summary["latency_us_summary"]["min_us"] is not None
    assert summary["latency_us_summary"]["p99_us"] is not None

    with pytest.raises(SystemExit, match="dmm-r-prot-ohm"):
        sb_mod.main(["--port", "COM9", "--dmm-r-prot-ohm", "-1.0", "--out", str(out_file)])
    with pytest.raises(SystemExit, match="dmm-vref-b1-v"):
        sb_mod.main(["--port", "COM9", "--dmm-vref-b1-v", "nan", "--out", str(out_file)])
