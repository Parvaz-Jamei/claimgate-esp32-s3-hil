"""Stage 3b real-silicon campaign: Board 2 MCPWM v2 (chronological CAP0/CAP1 merge + edge-anchored RC).

Author: parvaz-jamie

Pairs frozen Stage 2 Board 1 (COM6, fc:01:2c:d2:08:44, FW 87f34060...) with
Stage 3b Board 2 (COM14, fc:01:2c:d2:2d:98, hil_dual_b2_mcpwm_v2).
Preserves Stage 3 v1 raw JSON intact and writes immutable output to
``data/raw_v3/dual_board_mcpwm_ads1115/stage3b_mcpwm_silicon.json``.

Engineering research only -- NOT clinical validation or regulatory certification.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import pathlib
import sys
import time
from datetime import UTC, datetime
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from run_stage2_dual_board_campaign import _RtsSerialTransport

from hil_study.line_frame import format_line_frame, parse_line_frame

PORT_B1 = "COM6"
PORT_B2 = "COM14"
EXPECTED_B1_MAC = "fc:01:2c:d2:08:44"
EXPECTED_B2_MAC = "fc:01:2c:d2:2d:98"
EXPECTED_B1_FW = "87f34060d08d8e838190b2a835be605c4b17e64cade00da94cb9407e14c4464b"
VREF_B1_MV = 3284
OUT_DIR = REPO_ROOT / "data" / "raw_v3" / "dual_board_mcpwm_ads1115"
OUT_FILE = OUT_DIR / "stage3b_mcpwm_silicon.json"


def _duty_to_iso_u(duty: int) -> float:
    target = round((duty * 120_000) / 1023.0)
    for delta in (0, 1, -1, 2, -2):
        cand = max(0, min(120_000, target + delta))
        if math.floor(((cand / 1000.0) / 120.0) * 1023.0 + 0.5) == duty:
            return cand / 1000.0
    raise ValueError(f"Could not map duty={duty} to exact iso_u_x1000")


def _tx(tr: _RtsSerialTransport, cmd: str, *, crc16: bool) -> dict[str, Any]:
    wire = format_line_frame(cmd).rstrip("\n") if crc16 else cmd
    raw = tr.send_line(wire)
    payload = parse_line_frame(raw) if crc16 else raw
    obj = json.loads(payload)
    if not isinstance(obj, dict):
        raise TypeError(f"Non-dict JSON response: {obj!r}")
    return obj


def _write_nowait(tr: _RtsSerialTransport, cmd: str, *, crc16: bool) -> None:
    wire = (format_line_frame(cmd).rstrip("\n") if crc16 else cmd) + "\n"
    tr._ser.write(wire.encode("utf-8"))
    tr._ser.flush()


def _read_reply(tr: _RtsSerialTransport, *, crc16: bool, label: str) -> dict[str, Any]:
    raw = tr._ser.readline().decode("utf-8", errors="replace").strip()
    if not raw:
        raise TimeoutError(f"{tr.port}: timeout waiting for {label}")
    payload = parse_line_frame(raw) if crc16 else raw
    obj = json.loads(payload)
    if not isinstance(obj, dict):
        raise TypeError(f"Non-dict JSON response for {label}: {obj!r}")
    return obj


def _tx_raw_expect_bad_crc(tr: _RtsSerialTransport, cmd: str) -> str:
    good = format_line_frame(cmd).rstrip("\n")
    star = good.rfind("*")
    crc_hex = good[star + 1 :]
    bad_hex = f"{(int(crc_hex, 16) ^ 0xFFFF):04X}"
    return tr.send_line(f"{good[:star]}*{bad_hex}")


def _step_pair(
    t1: _RtsSerialTransport,
    t2: _RtsSerialTransport,
    *,
    seed: int,
    step_i: int,
    duty: int,
    mode: int,
    seq: int,
    blind: bool,
    crc16: bool,
) -> dict[str, Any]:
    iso_u = _duty_to_iso_u(duty)
    iso_x1000 = round(iso_u * 1000.0)
    exp_pct = 100.0 if duty == 1023 else (duty / 1024.0) * 100.0
    exp_x100 = -1 if blind else round(exp_pct * 100.0)
    b1_r = _tx(t1, f"STEP {seed} {step_i} 12000 3 {mode} {iso_x1000}", crc16=crc16)
    assert b1_r.get("ok") is True, f"B1 STEP failed: {b1_r}"
    b2_r = _tx(t2, f"MEASURE {seq} {exp_x100}", crc16=crc16)
    assert b2_r.get("ok") is True, f"B2 MEASURE failed: {b2_r}"
    return {
        "seed": seed,
        "step": step_i,
        "duty_target": duty,
        "oracle_mode": mode,
        "blind": blind,
        "board1": b1_r,
        "board2": b2_r,
    }


def _step_rc_overlapped(
    t1: _RtsSerialTransport,
    t2: _RtsSerialTransport,
    *,
    seed: int,
    step_i: int,
    duty: int,
    seq: int,
    settle_us: int,
    adc_samples: int,
    crc16: bool,
    timeout_ms: int = 500,
) -> dict[str, Any]:
    iso_u = _duty_to_iso_u(duty)
    iso_x1000 = round(iso_u * 1000.0)
    arm_info = _tx(t2, f"ARM_WATCH {timeout_ms}", crc16=crc16)
    assert arm_info.get("ok") is True, f"ARM_WATCH failed: {arm_info}"
    # Write Board 1 STEP non-blocking so Board 2 begins watching immediately
    # before Board 1 completes its ~30 ms capture/USB-serial reply.
    _write_nowait(t1, f"STEP {seed} {step_i} 12000 3 0 {iso_x1000}", crc16=crc16)
    b2_r = _tx(t2, f"MEASURE_RC_ON_CHANGE {seq} {settle_us} {adc_samples} {timeout_ms}", crc16=crc16)
    b1_r = _read_reply(t1, crc16=crc16, label="B1 STEP")
    assert b1_r.get("ok") is True, f"B1 STEP failed: {b1_r}"
    assert b2_r.get("ok") is True, f"B2 MEASURE_RC_ON_CHANGE failed: {b2_r}"
    return {
        "seed": seed,
        "step": step_i,
        "duty_target": duty,
        "settle_us": settle_us,
        "adc_samples": adc_samples,
        "arm_watch": arm_info,
        "board1": b1_r,
        "board2": b2_r,
    }


def _reset_b2(t2: _RtsSerialTransport, *, settle_us: int, crc16: bool) -> None:
    r = _tx(t2, "RESET", crc16=crc16)
    assert r.get("ok") is True, f"B2 RESET failed: {r}"
    c = _tx(t2, f"CFG {settle_us} 5.0 5.0 {VREF_B1_MV}", crc16=crc16)
    assert c.get("ok") is True, f"B2 CFG failed: {c}"


def main() -> int:
    if OUT_FILE.exists():
        raise SystemExit(f"FAIL-CLOSED: refusing to overwrite {OUT_FILE}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t1 = _RtsSerialTransport(PORT_B1)
    t2 = _RtsSerialTransport(PORT_B2)
    try:
        t1.rts_reset()
        t2.rts_reset()
        time.sleep(2.0)
        t1.flush_boot()
        t2.flush_boot()

        h1_raw = _tx(t1, "HELLO", crc16=False)
        h2_raw = _tx(t2, "HELLO", crc16=False)
        assert h1_raw["mac"].lower() == EXPECTED_B1_MAC, f"B1 MAC mismatch: {h1_raw}"
        assert h1_raw["firmware_sha256"] == EXPECTED_B1_FW, f"B1 FW mismatch: {h1_raw}"
        assert h2_raw["mac"].lower() == EXPECTED_B2_MAC, f"B2 MAC mismatch: {h2_raw}"
        assert h2_raw.get("fw_schema") == "hil_dual_b2_mcpwm_v2", f"Unexpected B2 schema: {h2_raw}"
        assert h2_raw.get("capture_engine") == "mcpwm_dual_80mhz", f"Unexpected capture engine: {h2_raw}"

        f1 = json.loads(parse_line_frame(t1.send_line("FRAME CRC16")))
        f2 = json.loads(parse_line_frame(t2.send_line("FRAME CRC16")))
        assert f1.get("mode") == "crc16", f"B1 FRAME CRC16 failed: {f1}"
        assert f2.get("mode") == "crc16", f"B2 FRAME CRC16 failed: {f2}"
        crc16 = True

        h1 = _tx(t1, "HELLO", crc16=crc16)
        h2 = _tx(t2, "HELLO", crc16=crc16)
        st2 = _tx(t2, "SELFTEST", crc16=crc16)
        assert st2.get("pass") is True, f"B2 SELFTEST failed: {st2}"
        print(f"HANDSHAKE OK B1={h1['firmware_sha256'][:12]} B2={h2['firmware_sha256'][:12]} SELFTEST={st2['ads1115_voltage_v']}V")

        assert _tx(t1, "RESET", crc16=crc16).get("ok") is True
        assert _tx(t1, "OFF", crc16=crc16).get("ok") is True
        _reset_b2(t2, settle_us=50_000, crc16=crc16)

        t_start = time.monotonic()
        data: dict[str, Any] = {
            "schema_version": "stage3b_dual_board_mcpwm_v2_silicon_v1",
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "status_tag": "BENCH_EXECUTED",
            "bench_executed": True,
            "framing": "crc16",
            "board1_hello": h1,
            "board2_hello": h2,
            "board2_selftest": st2,
        }

        # 1. Block S3B-I: Aliasing cliff (12 cases x 20 reps = 240 steps)
        print("Running S3B-I aliasing cliff (12 x 20 = 240)...")
        cliff_cases = [
            ("m0_d1013_10p742us_notch", 0, 1013, False),
            ("m0_d1021_2p930us_notch", 0, 1021, False),
            ("m0_d1022_1p953us_notch", 0, 1022, False),
            ("m0_dc1_0p977us_blind", 0, 1, True),
            ("m0_dc1_0p977us_nonblind", 0, 1, False),
            ("m3_d1_0p488us", 3, 1, False),
            ("m3_d5_2p441us", 3, 5, False),
            ("m3_d6_2p930us", 3, 6, False),
            ("m3_d7_3p418us", 3, 7, False),
            ("m3_d8_3p906us", 3, 8, False),
            ("m3_d1018_2p930us_notch", 3, 1018, False),
            ("m3_d1022_0p977us_notch", 3, 1022, False),
        ]
        cliff_out: dict[str, Any] = {}
        for idx, (lbl, mode, dc, is_blind) in enumerate(cliff_cases):
            _reset_b2(t2, settle_us=50_000, crc16=crc16)
            rows = [
                _step_pair(
                    t1, t2, seed=21100 + idx, step_i=rep, duty=dc, mode=mode,
                    seq=rep, blind=is_blind, crc16=crc16,
                )
                for rep in range(20)
            ]
            caught = sum(1 for r in rows if int(r["board2"]["step_fault_flag"]) != 0)
            h_zero = sum(1 for r in rows if int(r["board2"]["high_min_ticks"]) == 0)
            cliff_out[lbl] = {"mode": mode, "duty_target": dc, "blind": is_blind, "steps": rows}
            print(
                f"  {lbl:26s}: caught={caught:2d}/20 hmin0={h_zero:2d}/20 "
                f"hmin={min(r['board2']['high_min_ticks'] for r in rows)} "
                f"lmin={min(r['board2']['low_min_ticks'] for r in rows)} "
                f"dd={rows[0]['board2']['duty_pct_digital']:.3f}%"
            )
        data["s3b_i_aliasing_cliff_20rep"] = cliff_out

        # 2. Block S3B-D: True unclipped edge-anchored RC step response (9 delays x 5 reps x 2 dirs = 90)
        print("Running S3B-D unclipped edge-anchored RC curve (9 x 5 x 2 = 90, 1-shot ADC)...")
        rc_delays = (0, 2_000, 5_000, 10_000, 15_000, 20_000, 30_000, 50_000, 100_000)
        rc_out: dict[str, Any] = {}
        for s_idx, settle_us in enumerate(rc_delays):
            reps_list = []
            for rep in range(5):
                _tx(t1, f"STEP {21200 + s_idx} {rep * 4} 12000 3 0 0", crc16=crc16)
                time.sleep(0.11)
                rise = _step_rc_overlapped(
                    t1, t2, seed=21200 + s_idx, step_i=rep * 4 + 1, duty=1023,
                    seq=rep * 2, settle_us=settle_us, adc_samples=1, crc16=crc16,
                )
                _tx(t1, f"STEP {21200 + s_idx} {rep * 4 + 2} 12000 3 0 120000", crc16=crc16)
                time.sleep(0.11)
                fall = _step_rc_overlapped(
                    t1, t2, seed=21200 + s_idx, step_i=rep * 4 + 3, duty=0,
                    seq=rep * 2 + 1, settle_us=settle_us, adc_samples=1, crc16=crc16,
                )
                reps_list.append({"rep": rep, "rise_0_to_1023": rise, "fall_1023_to_0": fall})
            rmid = sum(x["rise_0_to_1023"]["board2"]["adc_t_mid_us"] for x in reps_list) / 5.0
            rv = sum(x["rise_0_to_1023"]["board2"]["voltage_v"] for x in reps_list) / 5.0
            fmid = sum(x["fall_1023_to_0"]["board2"]["adc_t_mid_us"] for x in reps_list) / 5.0
            fv = sum(x["fall_1023_to_0"]["board2"]["voltage_v"] for x in reps_list) / 5.0
            anch = sum(1 for x in reps_list if x["rise_0_to_1023"]["board2"]["edge_anchored"])
            print(f"  settle={settle_us:6d}us: rise@{rmid/1000:5.2f}ms={rv:.4f}V (anch={anch}/5) | fall@{fmid/1000:5.2f}ms={fv:.4f}V")
            rc_out[f"settle_{settle_us}us"] = reps_list
        data["s3b_d_edge_anchored_rc_unclipped"] = rc_out

        # 3. Block S3B-H: 14-point linearity sweep @ 100 ms (42 steps)
        print("Running S3B-H 14-point linearity sweep (42 steps)...")
        _reset_b2(t2, settle_us=100_000, crc16=crc16)
        lin_dcs = [0, 9, 43, 85, 171, 256, 384, 512, 639, 767, 895, 980, 1022, 1023]
        lin_rows = []
        seq = 0
        for rep in range(3):
            for dc in lin_dcs:
                lin_rows.append(
                    _step_pair(
                        t1, t2, seed=21300 + rep, step_i=seq % 40, duty=dc, mode=0,
                        seq=seq, blind=False, crc16=crc16,
                    )
                )
                seq += 1
        data["s3b_h_linearity_14pt_100ms"] = lin_rows
        v1022 = sum(r["board2"]["voltage_v"] for r in lin_rows if r["duty_target"] == 1022) / 3.0
        v1023 = sum(r["board2"]["voltage_v"] for r in lin_rows if r["duty_target"] == 1023) / 3.0
        print(f"  d=1022 mean={v1022:.5f}V | d=1023 mean={v1023:.5f}V | jump={(v1023 - v1022)*1000:.3f} mV")

        # 4. Block S3B-J2: Adversarial probe (120 steps)
        print("Running S3B-J2 adversarial probe (60 non_blind + 60 blind = 120)...")
        probe_cases = [
            ("dc0_m0", 0, 0), ("dc0_m1", 0, 1), ("dc0_m2", 0, 2), ("dc0_m3", 0, 3),
            ("dc1_m0", 1, 0), ("dc1_m3", 1, 3),
            ("dc3_m0", 3, 0), ("dc3_m3", 3, 3),
            ("dc4_m0", 4, 0), ("dc4_m3", 4, 3),
            ("dc10_m0", 10, 0), ("dc10_m3", 10, 3),
            ("dc512_m0", 512, 0), ("dc512_m1", 512, 1), ("dc512_m2", 512, 2), ("dc512_m3", 512, 3),
            ("dc1023_m0", 1023, 0), ("dc1023_m1", 1023, 1), ("dc1023_m2", 1023, 2), ("dc1023_m3", 1023, 3),
        ]
        probe_out: dict[str, Any] = {}
        for is_blind in (False, True):
            key = "blind" if is_blind else "non_blind"
            _reset_b2(t2, settle_us=50_000, crc16=crc16)
            rows = []
            seq = 0
            for cname, dc, mode in probe_cases:
                for _rep in range(3):
                    rec = _step_pair(
                        t1, t2, seed=21400 + (10 if is_blind else 0), step_i=seq % 40,
                        duty=dc, mode=mode, seq=seq, blind=is_blind, crc16=crc16,
                    )
                    rec["case"] = cname
                    rows.append(rec)
                    seq += 1
            tp = sum(1 for r in rows if r["oracle_mode"] != 0 and int(r["board2"]["step_fault_flag"]) != 0)
            fp = sum(1 for r in rows if r["oracle_mode"] == 0 and int(r["board2"]["step_fault_flag"]) != 0)
            fn = sum(1 for r in rows if r["oracle_mode"] != 0 and int(r["board2"]["step_fault_flag"]) == 0)
            tn = sum(1 for r in rows if r["oracle_mode"] == 0 and int(r["board2"]["step_fault_flag"]) == 0)
            dc1_fp = sum(1 for r in rows if r["case"] == "dc1_m0" and int(r["board2"]["step_fault_flag"]) != 0)
            print(f"  {key:10s}: TP={tp} FP={fp} FN={fn} TN={tn} (dc1_m0 FP={dc1_fp}/3)")
            probe_out[key] = rows
        data["s3b_j2_observability_probe_120"] = probe_out

        # 5. Block S3B-K1: Latch (3x4) & S3B-K2: CRC-16 (3+3)
        print("Running S3B-K1 latch (3x4) & S3B-K2 CRC-16 (3+3)...")
        latch_out = []
        for rep in range(3):
            _reset_b2(t2, settle_us=50_000, crc16=crc16)
            lrows = [
                _step_pair(t1, t2, seed=21500 + rep, step_i=k, duty=102, mode=(3 if k == 0 else 0), seq=k, blind=False, crc16=crc16)
                for k in range(4)
            ]
            after_rst = _tx(t2, "RESET", crc16=crc16)
            latch_out.append({"rep": rep, "steps": lrows, "after_reset_latched": after_rst.get("session_fault_latched")})
        data["s3b_k1_latch_3x4"] = latch_out
        crc_b1 = [{"raw_resp": _tx_raw_expect_bad_crc(t1, "HELLO")} for _ in range(3)]
        crc_b2 = [{"raw_resp": _tx_raw_expect_bad_crc(t2, "HELLO")} for _ in range(3)]
        data["s3b_k2_crc16_checks"] = {"board1": crc_b1, "board2": crc_b2}
        h2_end = _tx(t2, "HELLO", crc16=crc16)
        data["board2_hello_end"] = h2_end
        data["elapsed_s"] = round(time.monotonic() - t_start, 2)
        _tx(t1, "OFF", crc16=crc16)

        raw_bytes = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
        with OUT_FILE.open("xb") as fh:
            fh.write(raw_bytes)
        print(f"WROTE {OUT_FILE} ({len(raw_bytes)} B, SHA256={hashlib.sha256(raw_bytes).hexdigest()}) elapsed={data['elapsed_s']}s i2c_rec={h2_end.get('i2c_recoveries')}")
        return 0
    finally:
        for tr in (t1, t2):
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                tr.close()


if __name__ == "__main__":
    raise SystemExit(main())
