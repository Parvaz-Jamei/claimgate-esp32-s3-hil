"""Reproducible Stage 2 dual-board ESP32-S3 HIL v2 (pwm_rc_ads1115) campaign runner.

Author: parvaz-jamie

Matches and exceeds the single-board R1+R2+R3 campaign breadth (40 interior
d=102 sessions / 1,600 steps + clean_40 ramps + stationary 3x60 baselines +
13-point arm=3 linearity sweep + settle-time & vref_mv ablations + 20-repeat
mode=3 aliasing/metastability cliff + multi-duty 3x4x3 + adversarial probe +
session-latch & CRC-16 checks on BOTH boards).

All seed blocks sit in 10101..10899 (strictly disjoint from v6 1001..1030,
v2 calibration 9001..9010, EVAL_SEEDS_V2 2001..2040, and single-board R1-R3
8004..8820). Uses explicit DTR=False / 120 ms RTS hardware reset pulses and
records full provenance including multimeter measurements.

Engineering research data acquisition only -- NOT clinical validation,
FDA/CE clearance, IEC 62304/60601-1-10 compliance, or ASME V&V 40 certification.
"""

from __future__ import annotations

import contextlib
import json
import math
import pathlib
import statistics
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from hil_study.dual_board_v2 import (
    ADS1115_LSB_V,
    AnalogCalibration,
    Board1Client,
    Board2GuardianClient,
    DualBoardCoordinator,
    GuardianConfig,
    ProtocolError,
)

PORT_BOARD1 = "COM6"
PORT_BOARD2 = "COM14"
EXPECTED_B1_MAC = "fc:01:2c:d2:08:44"
EXPECTED_B2_MAC = "fc:01:2c:d2:2d:98"
EXPECTED_B1_FW_SHA = "87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b"
EXPECTED_B2_FW_SHA = "ec11abacebfb798823dd0de23bce9eede0802dd540d944d6c2e936d4c09eb911"

RTS_PULSE_S = 0.120
BOOT_WAIT_S = 2.0
TIMEOUT_S = 2.0
VREF_B1_MV = 3284
VREF_NOM_MV = 3300
VREF_B2_MV = 3310
RC_TAU_MS = 9.467
GLUCOSE_X100 = 12000

DMM_METROLOGY: dict[str, Any] = {
    "recorded_utc": "2026-12-28T21:01:56Z",
    "board1_model": "ESP32-S3-CAM N16R8 (OV2640 removed)",
    "board1_mac": EXPECTED_B1_MAC,
    "board1_port": PORT_BOARD1,
    "board1_v_3v3_v": 3.284,
    "board1_v_5v_v": 4.970,
    "board2_model": "ESP32-S3-CAM N16R8 (OV2640 removed)",
    "board2_mac": EXPECTED_B2_MAC,
    "board2_port": PORT_BOARD2,
    "board2_v_3v3_v": 3.310,
    "board2_v_5v_v": 5.030,
    "board2_capture_in_gpio": 1,
    "board2_i2c_sda_gpio": 14,
    "board2_i2c_scl_gpio": 47,
    "ads1115_addr": "0x48",
    "ads1115_samples": 8,
    "ads1115_cfg_hex": "0xC3E3",
    "ads1115_vdd_source": "board2_3v3",
    "r1_ohm": 10000.0,
    "r1_tolerance_spec_pct": 5.0,
    "r1_dmm_note": "Digital multimeter displayed 10.0 kOhm (no finer decimal digit).",
    "r_prot_ohm": 991.0,
    "r_prot_tolerance_spec_pct": 5.0,
    "c1_nf": 946.7,
    "c1_uf": 0.9467,
    "c1_type": "film capacitor 105J100",
    "rc_tau_ms": RC_TAU_MS,
    "rc_five_tau_ms": 47.335,
    "rc_fc_hz": 16.8115,
    "role_swap_vs_stage1": True,
    "note": "Board fc:01:2c:d2:2d:98 ran Stage 1 single_board_pwm R1-R3 and now serves as Stage 2 Guardian; fc:01:2c:d2:08:44 serves as Stage 2 DUT.",
}

OUT_DIR = REPO_ROOT / "data" / "raw_v2" / "dual_board_pwm_rc_ads1115"


def _duty_to_iso_u(duty: int) -> float:
    """Choose iso_u_mu_min (rounded to 0.001 uU/min) that maps back to exact 10-bit duty."""
    target = round((duty * 120_000) / 1023.0)
    for delta in (0, 1, -1, 2, -2):
        cand = max(0, min(120_000, target + delta))
        if math.floor(((cand / 1000.0) / 120.0) * 1023.0 + 0.5) == duty:
            return cand / 1000.0
    raise ValueError(f"Could not map duty={duty} to exact iso_u_x1000")


def _linear_pct(vals: Sequence[float], pct: float) -> float:
    ordered = sorted(vals)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo, hi = math.floor(pos), math.ceil(pos)
    return float(ordered[lo] if lo == hi else ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo))


def _lat_summary(vals: Sequence[float]) -> dict[str, float | int | None]:
    if not vals:
        return {"count": 0, "min_us": None, "median_us": None, "p95_us": None, "p99_us": None, "max_us": None, "mean_us": None}
    return {
        "count": len(vals),
        "min_us": float(min(vals)),
        "median_us": float(statistics.median(vals)),
        "p95_us": _linear_pct(vals, 95.0),
        "p99_us": _linear_pct(vals, 99.0),
        "max_us": float(max(vals)),
        "mean_us": float(statistics.fmean(vals)),
    }


class _RtsSerialTransport:
    def __init__(self, port: str, *, baud: int = 115200, timeout_s: float = TIMEOUT_S) -> None:
        import serial

        self._ser = serial.Serial(port=port, baudrate=baud, timeout=timeout_s, write_timeout=timeout_s)
        self.port = port

    def rts_reset(self) -> None:
        self._ser.dtr = False
        self._ser.rts = True
        time.sleep(RTS_PULSE_S)
        self._ser.rts = False

    def flush_boot(self) -> None:
        self._ser.reset_input_buffer()

    def send_line(self, cmd: str) -> str:
        wire = cmd.rstrip("\r\n") + "\n"
        self._ser.write(wire.encode("utf-8"))
        self._ser.flush()
        line = self._ser.readline().decode("utf-8", errors="replace").strip()
        if not line:
            raise ProtocolError(f"{self.port}: serial timeout waiting for response to {cmd.strip()!r}")
        return line

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._ser.dtr = False
            self._ser.rts = False
        self._ser.close()


def _open_pair() -> tuple[_RtsSerialTransport, _RtsSerialTransport, Board1Client, Board2GuardianClient, DualBoardCoordinator, dict[str, Any]]:
    t1 = _RtsSerialTransport(PORT_BOARD1)
    t2 = _RtsSerialTransport(PORT_BOARD2)
    try:
        t1.rts_reset()
        t2.rts_reset()
        time.sleep(BOOT_WAIT_S)
        t1.flush_boot()
        t2.flush_boot()
        b1 = Board1Client(t1, port=PORT_BOARD1)
        b2 = Board2GuardianClient(t2, port=PORT_BOARD2)
        coord = DualBoardCoordinator(
            b1,
            b2,
            replicate_id="stage2_dual",
            calibration=AnalogCalibration(
                adc_slope_v_per_count=ADS1115_LSB_V,
                adc_intercept_v=0.0,
                vref_v=VREF_B1_MV / 1000.0,
                rc_tau_ms=RC_TAU_MS,
            ),
            bench_executed=True,
            status_tag="BENCH_EXECUTED",
        )
        prov = coord.handshake(use_crc16=True)
        assert prov.board1.mac.lower() == EXPECTED_B1_MAC, f"B1 MAC mismatch: {prov.board1}"
        assert prov.board2.mac.lower() == EXPECTED_B2_MAC, f"B2 MAC mismatch: {prov.board2}"
        assert prov.board1.firmware_sha256 == EXPECTED_B1_FW_SHA, f"B1 FW SHA mismatch: {prov.board1}"
        assert prov.board2.firmware_sha256 == EXPECTED_B2_FW_SHA, f"B2 FW SHA mismatch: {prov.board2}"
        st = b2.selftest()
        if st.get("pass") is not True or st.get("analog_status") != "ok":
            raise ProtocolError(f"Board 2 SELFTEST failed: {st}")
        return t1, t2, b1, b2, coord, {"provenance": prov.to_dict(), "selftest": st}
    except BaseException:
        with contextlib.suppress(Exception):
            t1.close()
        with contextlib.suppress(Exception):
            t2.close()
        raise


def _run_jsonl_session(
    fname: str,
    *,
    seed: int,
    steps: int,
    modes: tuple[int, ...],
    blind: bool,
    settle_us: int,
    vref_mv: int,
    reset_between_modes: bool,
    sync_feedback: bool,
    feedback_source: str,
    block_label: str,
) -> dict[str, Any]:
    out = OUT_DIR / fname
    if out.exists():
        raise SystemExit(f"FAIL-CLOSED: refusing to overwrite {out}")
    t1, t2, b1, _b2, coord, meta = _open_pair()
    try:
        gcfg = GuardianConfig(analog_settle_us=settle_us, duty_tol_pct=5.0, ch_disagree_pct=5.0, vref_mv=vref_mv)
        coord.calibration = AnalogCalibration(
            adc_slope_v_per_count=ADS1115_LSB_V,
            adc_intercept_v=0.0,
            vref_v=vref_mv / 1000.0,
            rc_tau_ms=RC_TAU_MS,
        )
        coord.replicate_id = out.stem
        coord.prepare_episode(guardian_cfg=gcfg)
        started_utc = datetime.now(UTC).isoformat()
        lats: list[float] = []
        meas_durs: list[float] = []
        prev_mode: int | None = None
        crc_b1 = crc_b2 = 0
        steps_written = 0
        run_err: str | None = None
        with out.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(
                json.dumps(
                    {
                        "record_type": "provenance",
                        "block": block_label,
                        "timestamp_utc": started_utc,
                        "bench_executed": True,
                        "status_tag": "BENCH_EXECUTED",
                        "transport_mode": "pwm_rc_ads1115",
                        "framing": "crc16",
                        "reset_method": "rts_hardware_reset",
                        "rts_reset_pulsed": True,
                        "seed": seed,
                        "modes": list(modes),
                        "blind_guardian": blind,
                        "guardian_cfg": {
                            "analog_settle_us": settle_us,
                            "duty_tol_pct": 5.0,
                            "ch_disagree_pct": 5.0,
                            "vref_mv": vref_mv,
                        },
                        "sync_feedback": sync_feedback,
                        "feedback_source": feedback_source,
                        "allow_digital_fallback": False,
                        "reset_between_modes": reset_between_modes,
                        "swarm_b1_version": "0.13.0",
                        "swarm_b1_commit": "b1cd7dd",
                        "swarm_b2_version": "0.14.0",
                        "swarm_b2_commit": "50f2d86",
                        "chip_rev_b1": 0,
                        "chip_rev_b2": 0,
                        "selftest_b2": meta["selftest"],
                        "dmm_metrology": DMM_METROLOGY,
                        "provenance": meta["provenance"],
                    }
                )
                + "\n"
            )
            fh.flush()
            try:
                for k in range(steps):
                    mode = modes[k % len(modes)]
                    if reset_between_modes and prev_mode is not None and mode != prev_mode:
                        coord.prepare_episode(guardian_cfg=gcfg)
                    rec = coord.execute_step(
                        seed,
                        k,
                        GLUCOSE_X100,
                        arm=1,
                        mode=mode,
                        blind_guardian=blind,
                        sync_feedback=sync_feedback,
                        feedback_source=feedback_source,
                        allow_digital_fallback=False,
                    )
                    b1_r = rec.get("board1", {})
                    b2_r = rec.get("board2", {})
                    if isinstance(b1_r.get("latency_us"), (int, float)):
                        lats.append(float(b1_r["latency_us"]))
                    if isinstance(b2_r.get("meas_duration_us"), (int, float)):
                        meas_durs.append(float(b2_r["meas_duration_us"]))
                    crc_b1 = max(crc_b1, int(b1_r.get("crc_errors", 0)))
                    crc_b2 = max(crc_b2, int(b2_r.get("crc_errors", 0)))
                    fh.write(json.dumps({"record_type": "step", **rec}) + "\n")
                    fh.flush()
                    steps_written += 1
                    prev_mode = mode
            except BaseException as exc:
                run_err = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                fh.write(
                    json.dumps(
                        {
                            "record_type": "summary",
                            "timestamp_utc": datetime.now(UTC).isoformat(),
                            "bench_executed": True,
                            "status_tag": "BENCH_EXECUTED",
                            "transport_mode": "pwm_rc_ads1115",
                            "complete": run_err is None,
                            "steps_requested": steps,
                            "steps_written": steps_written,
                            "crc_errors_b1_sum": crc_b1,
                            "crc_errors_b2_sum": crc_b2,
                            "b1_latency_us_summary": _lat_summary(lats),
                            "b2_meas_duration_us_summary": _lat_summary(meas_durs),
                            "error": run_err,
                        }
                    )
                    + "\n"
                )
                fh.flush()
        return {"file": fname, "seed": seed, "steps": steps_written, "bytes": out.stat().st_size, "crc_b1": crc_b1, "crc_b2": crc_b2}
    finally:
        with contextlib.suppress(Exception):
            b1.off()
        t1.close()
        t2.close()


def _run_diagnostics_json() -> dict[str, Any]:
    out = OUT_DIR / "d2_metrology_cliff_and_diagnostics.json"
    if out.exists():
        raise SystemExit(f"FAIL-CLOSED: refusing to overwrite {out}")
    t1, t2, b1, b2, coord, meta = _open_pair()
    diag: dict[str, Any] = {
        "schema_version": "dual_board_pwm_rc_ads1115_diagnostics_v1",
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "bench_executed": True,
        "status_tag": "BENCH_EXECUTED",
        "transport_mode": "pwm_rc_ads1115",
        "framing": "crc16",
        "reset_method": "rts_hardware_reset",
        "rts_reset_pulsed": True,
        "dmm_metrology": DMM_METROLOGY,
        "provenance": meta["provenance"],
        "selftest_b2": meta["selftest"],
    }
    try:
        def _prep(settle_us: int, vref_mv: int = VREF_B1_MV) -> GuardianConfig:
            gc = GuardianConfig(analog_settle_us=settle_us, duty_tol_pct=5.0, ch_disagree_pct=5.0, vref_mv=vref_mv)
            coord.calibration = AnalogCalibration(
                adc_slope_v_per_count=ADS1115_LSB_V,
                adc_intercept_v=0.0,
                vref_v=vref_mv / 1000.0,
                rc_tau_ms=RC_TAU_MS,
            )
            coord.prepare_episode(guardian_cfg=gc)
            return gc

        # Block G: Stationary constant-setpoint baselines (3x60 @ 50 ms + 3x60 @ 100 ms, seeds 10301..10303)
        print("=== BLOCK G: stationary 3x60 baselines (50 ms & 100 ms) ===")
        stat_out: dict[str, Any] = {}
        for settle_us in (50_000, 100_000):
            skey = f"settle_{settle_us // 1000}ms"
            stat_out[skey] = {}
            for label, duty, seed in (("low_10pct", 102, 10301), ("mid_50pct", 512, 10302), ("high_90pct", 921, 10303)):
                iso_u = _duty_to_iso_u(duty)
                _prep(settle_us, VREF_B1_MV)
                rows = [
                    coord.execute_step(seed, k, GLUCOSE_X100, arm=3, mode=0, blind_guardian=False, iso_u_mu_min=iso_u)
                    for k in range(60)
                ]
                stat_out[skey][label] = {"duty_target": duty, "iso_u_mu_min": iso_u, "seed": seed, "settle_us": settle_us, "steps": rows}
                print(f"  {skey} {label}: {len(rows)} steps OK")
        diag["stationary_baselines"] = stat_out

        # Block H: arm=3 13-point duty linearity sweep (x3 @ 50 ms & 100 ms, seeds 10401..10403)
        print("=== BLOCK H: arm=3 13-point linearity sweep (50 ms & 100 ms) ===")
        sweep_u = (0.0, 1.0, 5.0, 10.0, 20.0, 30.0, 45.0, 60.0, 75.0, 90.0, 105.0, 115.0, 120.0)
        lin_out: dict[str, Any] = {}
        for settle_us in (50_000, 100_000):
            skey = f"settle_{settle_us // 1000}ms"
            lin_rows = []
            for seed in (10401, 10402, 10403):
                _prep(settle_us, VREF_B1_MV)
                for k, u in enumerate(sweep_u):
                    lin_rows.append(
                        coord.execute_step(seed, k, GLUCOSE_X100, arm=3, mode=0, blind_guardian=False, iso_u_mu_min=u)
                    )
            lin_out[skey] = lin_rows
            print(f"  {skey}: {len(lin_rows)} steps OK")
        diag["linearity_sweep_13pt"] = lin_out

        # Block D: Settle-time transient stress (5 ms vs 50 ms vs 100 ms, alternating m=0,2, no reset between steps, 10601..10603)
        print("=== BLOCK D: settle-time transient stress (5 / 50 / 100 ms) ===")
        settle_stress: dict[str, Any] = {}
        for settle_us in (5_000, 50_000, 100_000):
            skey = f"settle_{settle_us // 1000}ms"
            reps = []
            for seed in (10601, 10602, 10603):
                _prep(settle_us, VREF_B1_MV)
                seq_rows = [
                    coord.execute_step(seed, k, GLUCOSE_X100, arm=1, mode=(0 if k % 2 == 0 else 2), blind_guardian=False)
                    for k in range(16)
                ]
                reps.append({"seed": seed, "steps": seq_rows})
            settle_stress[skey] = reps
            print(f"  {skey}: 3x16 steps OK")
        diag["settle_transient_stress"] = settle_stress

        # Block E: Non-ratiometric vref_mv ablation (3284 vs 3300 vs 3310 @ D=10,50,90,100%, 50 ms & 100 ms, seeds 10604..10606)
        print("=== BLOCK E: vref_mv ablation (3284 / 3300 / 3310) ===")
        vref_out: dict[str, Any] = {}
        for settle_us in (50_000, 100_000):
            skey = f"settle_{settle_us // 1000}ms"
            vref_out[skey] = {}
            for vref_mv, seed in ((VREF_B1_MV, 10604), (VREF_NOM_MV, 10605), (VREF_B2_MV, 10606)):
                vrows = []
                for duty in (102, 512, 921, 1023):
                    iso_u = _duty_to_iso_u(duty)
                    _prep(settle_us, vref_mv)
                    for k in range(5):
                        vrows.append(
                            coord.execute_step(seed, k, GLUCOSE_X100, arm=3, mode=0, blind_guardian=False, iso_u_mu_min=iso_u)
                        )
                vref_out[skey][f"vref_{vref_mv}mV"] = vrows
                print(f"  {skey} vref={vref_mv}: {len(vrows)} steps OK")
        diag["vref_ablation"] = vref_out

        # Block I: Hardened dual_board2 mode=3 aliasing/metastability cliff (R=20, seeds 10501..10520)
        print("=== BLOCK I: mode=3 aliasing & metastability cliff (9x20 = 180 steps) ===")
        cliff_targets = (
            ("m3_d5_2p441us", 3, 5),
            ("m3_d6_2p930us", 3, 6),
            ("m3_d7_3p418us", 3, 7),
            ("m3_d8_3p906us", 3, 8),
            ("m3_d1016_3p906us", 3, 1016),
            ("m3_d1017_3p418us", 3, 1017),
            ("m3_d1018_2p930us", 3, 1018),
            ("m0_d1013_10p742us", 0, 1013),
            ("m0_d1021_1p953us", 0, 1021),
        )
        cliff_out: dict[str, Any] = {}
        for label, mode, duty in cliff_targets:
            iso_u = _duty_to_iso_u(duty)
            crows = []
            for rep_i, seed in enumerate(range(10501, 10521)):
                _prep(50_000, VREF_B1_MV)
                crows.append(
                    coord.execute_step(seed, 0, GLUCOSE_X100, arm=3, mode=mode, blind_guardian=False, iso_u_mu_min=iso_u)
                )
            cliff_out[label] = {"mode": mode, "duty_target": duty, "iso_u_mu_min": iso_u, "steps": crows}
            caught = sum(1 for r in crows if r["board2"]["step_fault_flag"] != 0)
            print(f"  {label}: caught={caught}/20")
        diag["aliasing_cliff_20rep"] = cliff_out

        # Block J1: Multi-duty interior sweep (d=256,512,768 x modes 0..3 x 3 = 36 steps, seeds 10701..10703)
        print("=== BLOCK J1: multi-duty interior (3x4x3 = 36 steps) ===")
        md_rows = []
        for seed in (10701, 10702, 10703):
            for duty in (256, 512, 768):
                iso_u = _duty_to_iso_u(duty)
                for mode in (0, 1, 2, 3):
                    _prep(50_000, VREF_B1_MV)
                    md_rows.append(
                        coord.execute_step(seed, 0, GLUCOSE_X100, arm=3, mode=mode, blind_guardian=False, iso_u_mu_min=iso_u)
                    )
        diag["multiduty_interior_36"] = md_rows

        # Block J2: 20-case adversarial observability probe (blind & non-blind x 3 = 120 steps)
        print("=== BLOCK J2: adversarial observability probe (20x2x3 = 120 steps) ===")
        probe_cases = [
            ("dc0_m0", 0, 0), ("dc0_m1", 0, 1), ("dc0_m2", 0, 2), ("dc0_m3", 0, 3),
            ("dc1_m0", 1, 0), ("dc1_m3", 1, 3), ("dc3_m0", 3, 0), ("dc3_m3", 3, 3),
            ("dc4_m0", 4, 0), ("dc4_m3", 4, 3), ("dc10_m0", 10, 0), ("dc10_m3", 10, 3),
            ("dc512_m0", 512, 0), ("dc512_m1", 512, 1), ("dc512_m2", 512, 2), ("dc512_m3", 512, 3),
            ("dc1023_m0", 1023, 0), ("dc1023_m1", 1023, 1), ("dc1023_m2", 1023, 2), ("dc1023_m3", 1023, 3),
        ]
        probe_out: dict[str, Any] = {}
        for blind in (False, True):
            bkey = "blind" if blind else "non_blind"
            prows = []
            for seed in (10701, 10702, 10703):
                for cname, duty, mode in probe_cases:
                    iso_u = _duty_to_iso_u(duty)
                    _prep(50_000, VREF_B1_MV)
                    r = coord.execute_step(seed, 0, GLUCOSE_X100, arm=3, mode=mode, blind_guardian=blind, iso_u_mu_min=iso_u)
                    prows.append({"case": cname, "duty_target": duty, "mode": mode, "seed": seed, **r})
            probe_out[bkey] = prows
            print(f"  probe {bkey}: {len(prows)} steps OK")
        diag["observability_probe_120"] = probe_out

        # Block K1: Session latch persistence (3x4 = 12 steps, seeds 10701..10703)
        print("=== BLOCK K1: session latch persistence (3x4 = 12 steps) ===")
        latch_out = []
        for seed in (10701, 10702, 10703):
            _prep(50_000, VREF_B1_MV)
            lrows = [
                coord.execute_step(seed, k, GLUCOSE_X100, arm=1, mode=(2 if k == 0 else 0), blind_guardian=False)
                for k in range(4)
            ]
            b2_after_reset = b2.reset()
            latch_out.append({"seed": seed, "steps": lrows, "after_reset_latched": b2_after_reset.get("session_fault_latched")})
        diag["latch_persistence_3x4"] = latch_out

        # Block K2: CRC-16 bad-frame injection on BOTH boards (3 each)
        print("=== BLOCK K2: CRC-16 bad-frame rejection on BOTH boards ===")
        crc_out: dict[str, Any] = {"board1": [], "board2": []}
        for i in range(3):
            crc_out["board1"].append({"raw_resp": t1.send_line("HELLO*0000")})
            crc_out["board2"].append({"raw_resp": t2.send_line("HELLO*0000")})
        diag["crc16_bad_frame_checks"] = crc_out

        out.write_bytes((json.dumps(diag, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        print(f"WROTE {out} ({out.stat().st_size} bytes)")
        return {"file": out.name, "bytes": out.stat().st_size}
    finally:
        with contextlib.suppress(Exception):
            b1.off()
        t1.close()
        t2.close()


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t_all = time.time()
    manifest_rows = []

    # 1) 40 interior d=102 sessions (1,600 steps): 10 blind 50ms + 20 nonblind 50ms + 10 nonblind 100ms
    print("=== BLOCK A: blind_50ms (10x40 = 400 steps, seeds 10101..10110) ===")
    for i in range(1, 11):
        r = _run_jsonl_session(
            f"d2_blind50_rep{i:02d}_40steps.jsonl",
            seed=10100 + i, steps=40, modes=(0, 1, 2, 3),
            blind=True, settle_us=50_000, vref_mv=VREF_B1_MV,
            reset_between_modes=True, sync_feedback=False, feedback_source="analog",
            block_label="blind_50ms",
        )
        manifest_rows.append(r)
        print(f"  blind50 [{i:02d}/10] OK crc=({r['crc_b1']},{r['crc_b2']})")

    print("=== BLOCK B: nonblind_50ms (20x40 = 800 steps, seeds 10111..10130) ===")
    for i in range(1, 21):
        r = _run_jsonl_session(
            f"d2_nonblind50_rep{i:02d}_40steps.jsonl",
            seed=10110 + i, steps=40, modes=(0, 1, 2, 3),
            blind=False, settle_us=50_000, vref_mv=VREF_B1_MV,
            reset_between_modes=True, sync_feedback=True, feedback_source="analog",
            block_label="nonblind_50ms",
        )
        manifest_rows.append(r)
        print(f"  nonblind50 [{i:02d}/20] OK crc=({r['crc_b1']},{r['crc_b2']})")

    print("=== BLOCK C: nonblind_100ms (10x40 = 400 steps, seeds 10131..10140) ===")
    for i in range(1, 11):
        r = _run_jsonl_session(
            f"d2_nonblind100_rep{i:02d}_40steps.jsonl",
            seed=10130 + i, steps=40, modes=(0, 1, 2, 3),
            blind=False, settle_us=100_000, vref_mv=VREF_B1_MV,
            reset_between_modes=True, sync_feedback=True, feedback_source="analog",
            block_label="nonblind_100ms",
        )
        manifest_rows.append(r)
        print(f"  nonblind100 [{i:02d}/10] OK crc=({r['crc_b1']},{r['crc_b2']})")

    # 2) clean_40 non-reset PD+IOB ramps (3x40 = 120 steps, seeds 10201..10203)
    print("=== BLOCK F: clean_40 ramps (no_sync, sync_digital, sync_analog) ===")
    for name, seed, do_sync, src in (
        ("d2_clean40_nosync.jsonl", 10201, False, "digital"),
        ("d2_clean40_sync_digital.jsonl", 10202, True, "digital"),
        ("d2_clean40_sync_analog.jsonl", 10203, True, "analog"),
    ):
        r = _run_jsonl_session(
            name, seed=seed, steps=40, modes=(0,),
            blind=False, settle_us=50_000, vref_mv=VREF_B1_MV,
            reset_between_modes=False, sync_feedback=do_sync, feedback_source=src,
            block_label="clean_40_ramp",
        )
        manifest_rows.append(r)
        print(f"  {name} OK crc=({r['crc_b1']},{r['crc_b2']})")

    # 3) Diagnostics JSON (Blocks G, H, D, E, I, J1, J2, K1, K2)
    diag_meta = _run_diagnostics_json()
    manifest_rows.append(diag_meta)
    print(f"=== ALL STAGE 2 DUAL-BOARD DATA COMPLETE in {time.time() - t_all:.2f}s ({len(manifest_rows)} files) ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
