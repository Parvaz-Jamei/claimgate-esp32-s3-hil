"""Fail-closed live CLI runner for single-board ESP32-S3 HIL v2 (``single_board_pwm``).

Author: parvaz-jamie

Connects to ``firmware/esp32s3_hil_v2/esp32s3_hil_v2.ino`` over a real serial
port, verifies ``transport_mode == "single_board_pwm"`` and 5-point loopback
``SELFTEST`` before creating ``--out``, runs ``STEP`` across the requested
fault modes, and drives PWM back to idle 0% via ``RESET`` in ``finally``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import re
import statistics
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from hil_study.protocol_v2 import (
    DEFAULT_CTRL_PARAMS_V2,
    MAX_STEP_INDEX_V2,
    HilV2Client,
    ProtocolError,
    mcu_provenance_from_hello,
)

_MODE_TOKEN_RE = re.compile(r"[0-3]")
_RESET_METHODS = (
    "unspecified",
    "flash_poweron",
    "cold_usb_power_cycle",
    "rts_hardware_reset",
    "soft_reset",
)
# Espressif ESP32-S3 Datasheet tRST >= 50 us; use 120 ms for CH343 RC auto-reset margin.
_RTS_RESET_PULSE_S = 0.120
_RESERVED_EVAL_SEED_RANGE = (2001, 2040)


def _linear_percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolation percentile matching numpy default for sorted samples."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(ordered[lo])
    return float(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo))


def _latency_summary(latencies_us: Sequence[float]) -> dict[str, float | int | None]:
    """Compute firmware compute-only latency summary for the JSONL summary record."""
    if not latencies_us:
        return {
            "count": 0,
            "min_us": None,
            "median_us": None,
            "p95_us": None,
            "p99_us": None,
            "max_us": None,
            "mean_us": None,
        }
    return {
        "count": len(latencies_us),
        "min_us": float(min(latencies_us)),
        "median_us": float(statistics.median(latencies_us)),
        "p95_us": _linear_percentile(latencies_us, 95.0),
        "p99_us": _linear_percentile(latencies_us, 99.0),
        "max_us": float(max(latencies_us)),
        "mean_us": float(statistics.fmean(latencies_us)),
    }


def _parse_modes(raw: str) -> tuple[int, ...]:
    """Parse a comma-separated non-empty subset of fault modes ``{0,1,2,3}``."""
    if not raw or not raw.strip():
        raise SystemExit(
            f"FAIL-CLOSED: --modes must be a non-empty comma-separated subset of {{0,1,2,3}}, got {raw!r}."
        )
    out: list[int] = []
    for tok in raw.split(","):
        cleaned = tok.strip()
        if _MODE_TOKEN_RE.fullmatch(cleaned) is None:
            raise SystemExit(
                f"FAIL-CLOSED: invalid mode token {tok!r} in --modes={raw!r}; expected values in {{0,1,2,3}}."
            )
        out.append(int(cleaned))
    return tuple(out)


class _SingleBoardSerialTransport:
    """Thin live pyserial adapter for ``HilV2Client`` (lazy pyserial import).

    Contract: ``HilV2Client._transact()`` already terminates every outgoing
    frame/command with a single ``\\n`` (via ``format_line_frame()`` or
    ``command + "\\n"``). ``send_line()`` therefore never appends a second
    newline, preventing ``bad_frame`` desynchronization in ``CRC16`` mode.
    """

    def __init__(
        self,
        port: str,
        *,
        baud: int = 115200,
        timeout_s: float = 2.0,
        boot_wait_s: float = 2.0,
        rts_reset: bool = False,
    ) -> None:
        import serial  # type: ignore[import-not-found,import-untyped]

        if baud <= 0:
            raise ValueError(f"baud must be > 0, got {baud!r}")
        if not math.isfinite(timeout_s) or timeout_s <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0.0, got {timeout_s!r}")
        if not math.isfinite(boot_wait_s) or boot_wait_s < 0.0:
            raise ValueError(f"boot_wait_s must be finite and >= 0.0, got {boot_wait_s!r}")
        self._ser = serial.Serial(
            port=port,
            baudrate=baud,
            timeout=timeout_s,
            write_timeout=timeout_s,
        )
        try:
            # Explicit DTR=False, RTS pulse resets ESP32-S3 out of persistent CH343 CRC16 RAM state.
            if rts_reset:
                self._ser.dtr = False
                self._ser.rts = True
                time.sleep(_RTS_RESET_PULSE_S)
                self._ser.rts = False
            # ESP32-S3 USB-UART DTR/RTS reset + ROM bootloader chatter + setup() takes ~0.6-1.8 s.
            if boot_wait_s > 0.0:
                time.sleep(boot_wait_s)
            self._ser.reset_input_buffer()
        except BaseException:
            with contextlib.suppress(Exception):
                self._ser.close()
            raise

    def send_line(self, cmd: str) -> str:
        # Ensure exactly one LF terminator; never emit a double LF after HilV2Client._transact().
        wire = cmd.rstrip("\r\n") + "\n"
        self._ser.write(wire.encode("utf-8"))
        self._ser.flush()
        line = self._ser.readline().decode("utf-8", errors="replace").strip()
        if not line:
            raise ProtocolError(f"Serial timeout waiting for response to {cmd.strip()!r}")
        return line

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._ser.dtr = False
            self._ser.rts = False
        self._ser.close()


def _parse_cli_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Live single-board ESP32-S3 HIL v2 CLI runner (fail-closed; requires "
            "a real serial port running transport_mode='single_board_pwm')."
        )
    )
    parser.add_argument("--port", required=False, default="", help="Serial port for ESP32-S3 DUT.")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--boot-wait-s", type=float, default=2.0)
    parser.add_argument("--timeout-s", type=float, default=2.0)
    parser.add_argument("--seed", type=int, default=2001)
    parser.add_argument("--steps", type=int, default=8)
    parser.add_argument("--glucose-x100", type=int, default=12000, help="Constant bench smoke glucose (mg/dL x 100).")
    parser.add_argument("--modes", default="0,1,2,3", help="Comma-separated fault modes from {0,1,2,3}.")
    parser.add_argument(
        "--reset-between-modes",
        action="store_true",
        help="Send RESET + CTRL whenever the cycled fault mode changes.",
    )
    parser.add_argument("--out", type=Path, default=Path("single_board_v2_bench.jsonl"))
    parser.add_argument("--raw-framing", action="store_true", help="Disable CRC-16 line framing.")
    parser.add_argument(
        "--rts-reset",
        action="store_true",
        help="Pulse RTS low-to-high (120 ms) before boot wait to clear persistent CH343 CRC16 state.",
    )
    parser.add_argument(
        "--reset-method",
        choices=_RESET_METHODS,
        default="unspecified",
        help="Reset provenance tag recorded in the JSONL header (auto-set to rts_hardware_reset with --rts-reset).",
    )
    parser.add_argument(
        "--dmm-r-prot-ohm",
        type=float,
        default=None,
        help="Optional multimeter-measured R_prot resistance in ohms (logged in provenance).",
    )
    parser.add_argument(
        "--dmm-vref-b1-v",
        type=float,
        default=None,
        help="Optional multimeter-measured Board 1 3.3 V rail in volts (logged in provenance).",
    )
    return parser.parse_args(argv)


def _configure_default_ctrl(client: HilV2Client) -> None:
    client.set_ctrl(
        kp=DEFAULT_CTRL_PARAMS_V2["kp"],
        kd=DEFAULT_CTRL_PARAMS_V2["kd"],
        k_iob=DEFAULT_CTRL_PARAMS_V2["k_iob"],
        iob_tau_min=DEFAULT_CTRL_PARAMS_V2["iob_tau_min"],
        hypo_cutoff_mg_dl=DEFAULT_CTRL_PARAMS_V2["hypo_cutoff_mg_dl"],
        u_basal_mu_min=DEFAULT_CTRL_PARAMS_V2["u_basal_mu_min"],
        analog_settle_us=0,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Fail-closed live single-board HIL v2 CLI runner."""
    args = _parse_cli_args(argv)
    port = str(args.port).strip()
    if not port:
        raise SystemExit("FAIL-CLOSED: --port is required for live single-board HIL v2 execution.")
    if args.baud <= 0:
        raise SystemExit(f"FAIL-CLOSED: --baud must be > 0, got {args.baud}.")
    if not math.isfinite(args.boot_wait_s) or args.boot_wait_s < 0.0:
        raise SystemExit(f"FAIL-CLOSED: --boot-wait-s must be finite and >= 0.0, got {args.boot_wait_s!r}.")
    if not math.isfinite(args.timeout_s) or args.timeout_s <= 0.0:
        raise SystemExit(f"FAIL-CLOSED: --timeout-s must be finite and > 0.0, got {args.timeout_s!r}.")
    if not (0 <= args.seed <= 2_147_483_647):
        raise SystemExit(f"FAIL-CLOSED: --seed out of range [0, 2147483647], got {args.seed}.")
    if args.steps < 1 or args.steps > MAX_STEP_INDEX_V2 + 1:
        raise SystemExit(f"FAIL-CLOSED: --steps must be in [1, {MAX_STEP_INDEX_V2 + 1}], got {args.steps}.")
    if not (0 <= args.glucose_x100 <= 100_000):
        raise SystemExit(f"FAIL-CLOSED: --glucose-x100 out of range [0, 100000], got {args.glucose_x100}.")
    if args.dmm_r_prot_ohm is not None and (not math.isfinite(args.dmm_r_prot_ohm) or args.dmm_r_prot_ohm <= 0.0):
        raise SystemExit(f"FAIL-CLOSED: --dmm-r-prot-ohm must be finite and > 0.0, got {args.dmm_r_prot_ohm!r}.")
    if args.dmm_vref_b1_v is not None and (not math.isfinite(args.dmm_vref_b1_v) or args.dmm_vref_b1_v <= 0.0):
        raise SystemExit(f"FAIL-CLOSED: --dmm-vref-b1-v must be finite and > 0.0, got {args.dmm_vref_b1_v!r}.")
    if _RESERVED_EVAL_SEED_RANGE[0] <= args.seed <= _RESERVED_EVAL_SEED_RANGE[1]:
        print(
            f"WARNING: --seed={args.seed} falls inside reserved EVAL_SEEDS_V2 "
            f"({_RESERVED_EVAL_SEED_RANGE[0]}..{_RESERVED_EVAL_SEED_RANGE[1]}); "
            "use a disjoint smoke-seed block (e.g. 8001..8999) for bench runs.",
            file=sys.stderr,
        )
    reset_method = str(args.reset_method)
    if args.rts_reset and reset_method == "unspecified":
        reset_method = "rts_hardware_reset"
    modes = _parse_modes(str(args.modes))

    with contextlib.ExitStack() as stack:
        transport_kwargs: dict[str, object] = {
            "baud": args.baud,
            "timeout_s": args.timeout_s,
            "boot_wait_s": args.boot_wait_s,
        }
        if args.rts_reset:
            transport_kwargs["rts_reset"] = True
        ser = _SingleBoardSerialTransport(port, **transport_kwargs)  # type: ignore[arg-type]

        def _safe_close(t: _SingleBoardSerialTransport) -> None:
            with contextlib.suppress(Exception):
                t.close()

        stack.callback(_safe_close, ser)
        client = HilV2Client(ser, crc16=False)
        try:
            hello = client.hello()
            transport_mode = hello.get("transport_mode")
            if transport_mode != "single_board_pwm":
                raise ProtocolError(
                    f"Expected transport_mode='single_board_pwm', got {transport_mode!r}; "
                    "refusing to run wrong firmware build."
                )
            if not args.raw_framing:
                client.set_frame_mode("CRC16")
            st = client.selftest()
            if st.get("pass") is not True:
                raise ProtocolError(
                    f"Single-board SELFTEST failed (points={st.get('points')!r}); aborting bench run."
                )
            max_err_pct = max((float(pt["err_pct"]) for pt in st["points"]), default=0.0)
            prov = mcu_provenance_from_hello(
                hello,
                board_id=str(hello.get("mac") or port),
                capture_metric_name="pwm_selftest_max_abs_err_pct",
                capture_error=max_err_pct,
                median_latency_us=0.0,
                p99_latency_us=0.0,
                loopback_mode=True,
            )
            client.reset()
            _configure_default_ctrl(client)

            args.out.parent.mkdir(parents=True, exist_ok=True)
            started_utc = datetime.now(UTC).isoformat()
            with args.out.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(
                    json.dumps(
                        {
                            "record_type": "provenance",
                            "timestamp_utc": started_utc,
                            "bench_executed": True,
                            "status_tag": "BENCH_EXECUTED",
                            "transport_mode": "single_board_pwm",
                            "framing": "raw" if args.raw_framing else "crc16",
                            "seed": int(args.seed),
                            "modes": list(modes),
                            "reset_between_modes": bool(args.reset_between_modes),
                            "reset_method": reset_method,
                            "rts_reset_pulsed": bool(args.rts_reset),
                            "chip_rev": hello.get("chip_rev"),
                            "swarm_lib_version": hello.get("swarm_lib_version"),
                            "swarm_lib_commit": hello.get("swarm_lib_commit"),
                            "dmm_r_prot_ohm": args.dmm_r_prot_ohm,
                            "dmm_vref_b1_v": args.dmm_vref_b1_v,
                            "latency_header_placeholder": True,
                            "selftest_pass": True,
                            "selftest_max_err_pct": max_err_pct,
                            "provenance": prov.to_dict(),
                        }
                    )
                    + "\n"
                )
                fh.flush()
                steps_written = 0
                latencies_us: list[float] = []
                run_error: str | None = None
                prev_mode: int | None = None
                try:
                    for k in range(args.steps):
                        mode = modes[k % len(modes)]
                        if args.reset_between_modes and prev_mode is not None and mode != prev_mode:
                            client.reset()
                            _configure_default_ctrl(client)
                        rec = client.step(args.seed, k, args.glucose_x100, arm=1, mode=mode)
                        lat_val = rec.get("latency_us")
                        if isinstance(lat_val, (int, float)) and not isinstance(lat_val, bool):
                            latencies_us.append(float(lat_val))
                        fh.write(
                            json.dumps(
                                {
                                    "record_type": "step",
                                    "bench_executed": True,
                                    "status_tag": "BENCH_EXECUTED",
                                    "transport_mode": "single_board_pwm",
                                    **rec,
                                }
                            )
                            + "\n"
                        )
                        fh.flush()
                        steps_written += 1
                        prev_mode = mode
                except BaseException as exc:
                    run_error = f"{type(exc).__name__}: {exc}"
                    raise
                finally:
                    fh.write(
                        json.dumps(
                            {
                                "record_type": "summary",
                                "timestamp_utc": datetime.now(UTC).isoformat(),
                                "bench_executed": True,
                                "status_tag": "BENCH_EXECUTED",
                                "transport_mode": "single_board_pwm",
                                "complete": run_error is None,
                                "steps_requested": int(args.steps),
                                "steps_written": steps_written,
                                "latency_us_summary": _latency_summary(latencies_us),
                                "error": run_error,
                            }
                        )
                        + "\n"
                    )
                    fh.flush()
        finally:
            with contextlib.suppress(Exception):
                client.reset()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
