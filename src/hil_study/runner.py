"""HIL campaign runner supporting --mode sim (CI loopback) and --mode serial (COM14)."""

from __future__ import annotations

import argparse
import csv
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from hil_study.bergman import (
    PDControllerRef,
    compute_glycemic_metrics,
    make_shuffled_glucose_stream,
    quantize_g_x100,
    rk4_advance,
    sample_virtual_patient,
    u_from_duty_pct,
)
from hil_study.journal import HilRunJournal
from hil_study.protocol import (
    ARMS,
    DEFAULT_SEEDS,
    FAULT_DUTY_MISMATCH,
    FAULT_FREQ_DRIFT,
    FAULT_INJECTED_MODE,
    FAULT_NO_EDGES,
    HARDWARE_SPEC,
    N_STEPS,
    PWM_MAX_DUTY,
    STEP_MINUTES,
    STUDY_ID,
    config_digest,
    preregistration_digest,
    sha256_file,
)


class HilTransport(Protocol):
    mode_name: str
    data_source: str

    def hello(self) -> dict[str, Any]: ...
    def selftest(self) -> dict[str, Any]: ...
    def reset(self) -> dict[str, Any]: ...
    def step(self, seed: int, step_idx: int, g_x100: int, arm_code: int, fault_mode: int) -> dict[str, Any]: ...
    def close(self) -> None: ...


class SimLoopbackTransport:
    """Deterministic host loopback emulator strictly tagged SYNTHETIC_SIM_SMOKE_ONLY."""

    mode_name = "sim"
    data_source = "SYNTHETIC_SIM_SMOKE_ONLY"

    def __init__(self, *, fault_override: int = 0) -> None:
        self._ctrl = PDControllerRef()
        self._fault_override = fault_override

    def hello(self) -> dict[str, Any]:
        return {
            "ok": True,
            "cmd": "HELLO",
            "mcu_arch": "esp32s3_sim_loopback",
            "chip_rev": 0,
            "cpu_mhz": 0,
            "flash_bytes": 0,
            "psram_bytes": 0,
            "firmware_sha256": "0" * 64,
            "reset_reason": "SIM_POWERON",
            "pins": dict(HARDWARE_SPEC["pins"]),
            "pwm_hz": HARDWARE_SPEC["pwm_hz"],
            "pwm_bits": HARDWARE_SPEC["pwm_bits"],
            "mac": "00:00:00:00:00:00",
            "synthetic": True,
        }

    def selftest(self) -> dict[str, Any]:
        points = []
        all_pass = True
        for pct in (0, 25, 50, 75, 100):
            duty_hw = int(math.floor((pct / 100.0) * PWM_MAX_DUTY + 0.5))
            cmd_pct = (duty_hw / PWM_MAX_DUTY) * 100.0
            interior = 5 <= duty_hw <= PWM_MAX_DUTY - 5
            edges = 50 if interior else 0
            period_us = 1000.0 if interior else 0.0
            pt_ok = True
            points.append(
                {
                    "duty_cmd": round(cmd_pct, 2),
                    "duty_cap": round(cmd_pct, 2),
                    "edges": edges,
                    "period_us": period_us,
                    "err_pct": 0.0,
                    "pass": pt_ok,
                }
            )
        return {"ok": True, "cmd": "SELFTEST", "points": points, "pass": all_pass, "synthetic": True}

    def reset(self) -> dict[str, Any]:
        self._ctrl.reset()
        return {"ok": True, "cmd": "RESET"}

    def step(self, seed: int, step_idx: int, g_x100: int, arm_code: int, fault_mode: int) -> dict[str, Any]:
        eff_mode = fault_mode if fault_mode != 0 else self._fault_override
        u_cmd, duty_cmd = self._ctrl.step(g_x100, arm_code)
        duty_cmd_pct = (duty_cmd / PWM_MAX_DUTY) * 100.0
        duty_drive = duty_cmd
        fault_flag = 0
        period_us = 1000.0 if 5 <= duty_cmd <= PWM_MAX_DUTY - 5 else 0.0
        edges = 50 if 5 <= duty_cmd <= PWM_MAX_DUTY - 5 else 0

        if eff_mode == 1:
            duty_drive = 0
            edges = 0
            period_us = 0.0
            fault_flag |= FAULT_INJECTED_MODE
        elif eff_mode == 2:
            duty_drive = PWM_MAX_DUTY
            edges = 0
            period_us = 0.0
            fault_flag |= FAULT_INJECTED_MODE
        elif eff_mode == 3:
            period_us = 500.0
            edges = 100
            fault_flag |= FAULT_INJECTED_MODE
        elif eff_mode == 4:
            # Open-wire emulation (not a firmware mode, used for sim fault testing).
            duty_drive = 0
            edges = 0
            period_us = 0.0
            fault_flag |= FAULT_INJECTED_MODE

        duty_cap = (duty_drive / PWM_MAX_DUTY) * 100.0
        if 5 <= duty_cmd <= PWM_MAX_DUTY - 5 and edges == 0:
            fault_flag |= FAULT_NO_EDGES
        if abs(duty_cap - duty_cmd_pct) > 5.0:
            fault_flag |= FAULT_DUTY_MISMATCH
        if period_us > 0.0 and (period_us < 950.0 or period_us > 1050.0):
            fault_flag |= FAULT_FREQ_DRIFT

        u_eff = u_from_duty_pct(duty_cap)
        return {
            "ok": True,
            "cmd": "STEP",
            "seed": seed,
            "step": step_idx,
            "arm": arm_code,
            "mode": eff_mode,
            "u_cmd": round(u_cmd, 4),
            "duty_cmd": duty_cmd,
            "duty_cap": round(duty_cap, 4),
            "edges": edges,
            "period_us": round(period_us, 2),
            "u_eff": round(u_eff, 4),
            "latency_us": 0,
            "fault_flag": fault_flag,
        }

    def close(self) -> None:
        return None


class SerialHilTransport:
    """UART0 115200 JSON-line transport for live ESP32-S3 CAM (N16R8) on COM14."""

    mode_name = "serial"
    data_source = "LIVE_ESP32S3_HARDWARE"

    def __init__(self, port: str, baud: int = 115200, timeout_s: float = 3.0) -> None:
        try:
            import serial  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "pyserial is required for --mode serial. Install with: pip install '.[serial]'"
            ) from exc
        self._ser = serial.Serial(port=port, baudrate=baud, timeout=timeout_s, write_timeout=timeout_s)
        # Allow USB-UART reset/boot settling without issuing Wi-Fi or touching GPIO35/36/37.
        time.sleep(0.4)
        self._ser.reset_input_buffer()

    def _exchange(self, command: str) -> dict[str, Any]:
        payload = (command.strip() + "\n").encode("ascii")
        self._ser.write(payload)
        self._ser.flush()
        raw = self._ser.readline()
        if not raw:
            raise TimeoutError(f"UART timeout waiting for reply to: {command}")
        text = raw.decode("utf-8", errors="strict").strip()
        msg = json.loads(text)
        if not isinstance(msg, dict):
            raise ValueError(f"Expected JSON object from ESP32-S3, got: {type(msg).__name__}")
        return msg

    def hello(self) -> dict[str, Any]:
        return self._exchange("HELLO")

    def selftest(self) -> dict[str, Any]:
        return self._exchange("SELFTEST")

    def reset(self) -> dict[str, Any]:
        return self._exchange("RESET")

    def step(self, seed: int, step_idx: int, g_x100: int, arm_code: int, fault_mode: int) -> dict[str, Any]:
        return self._exchange(f"STEP {seed} {step_idx} {g_x100} {arm_code} {fault_mode}")

    def trigger_wdt_test(self) -> dict[str, Any]:
        ack = self._exchange("WDT_TEST")
        time.sleep(4.2)  # Wait for 3 s TWDT reset and reboot.
        self._ser.reset_input_buffer()
        reboot_hello = self.hello()
        return {"ack": ack, "post_reset_hello": reboot_hello}

    def close(self) -> None:
        self._ser.close()


@dataclass(frozen=True, slots=True)
class RunArtifacts:
    output_dir: Path
    manifest_path: Path
    csv_path: Path
    telemetry_path: Path
    trajectories_path: Path
    journal_path: Path
    sha256sums_path: Path


def _write_sha256sums(output_dir: Path, files: list[Path]) -> Path:
    lines = []
    for path in sorted(files, key=lambda p: p.name):
        lines.append(f"{sha256_file(path)}  {path.name}")
    target = output_dir / "SHA256SUMS"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def execute_campaign(
    transport: HilTransport,
    output_dir: Path,
    *,
    seeds: tuple[int, ...] = DEFAULT_SEEDS,
    n_steps: int = N_STEPS,
    fault_mode: int = 0,
    run_id: str | None = None,
) -> RunArtifacts:
    """Execute the 3-arm paired HIL campaign and write reproducible artifacts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    effective_run_id = run_id or f"{STUDY_ID}-{transport.mode_name}"
    cfg_digest = config_digest(mode=transport.mode_name, seeds=seeds)
    prereg_digest = preregistration_digest()

    journal_path = output_dir / "events.journal"
    if journal_path.exists():
        journal_path.unlink()
    journal = HilRunJournal(journal_path, run_id=effective_run_id, mode=transport.mode_name, config_digest=cfg_digest)

    now_ms = 1_800_000_000_000
    hello = transport.hello()
    if not hello.get("ok"):
        raise RuntimeError(f"HELLO failed: {hello}")
    journal.record("hello", {"firmware_sha256": hello.get("firmware_sha256"), "reset_reason": hello.get("reset_reason")}, now_ms=now_ms)
    now_ms += 10

    selftest = transport.selftest()
    journal.record("selftest", {"pass": bool(selftest.get("pass"))}, now_ms=now_ms)
    now_ms += 10
    if not selftest.get("pass") and fault_mode == 0:
        raise RuntimeError(f"SELFTEST failed (check GPIO21->GPIO1 jumper): {selftest}")

    telemetry_path = output_dir / "telemetry.jsonl"
    summary_rows: list[dict[str, Any]] = []
    trajectories: dict[str, dict[str, list[float]]] = {a["name"]: {} for a in ARMS}
    total_fault_flags = 0

    with telemetry_path.open("w", encoding="utf-8", newline="\n") as tel_fh:
        for seed in seeds:
            patient = sample_virtual_patient(seed)
            closed_loop_g: list[float] = []

            for arm in ARMS:
                arm_name = str(arm["name"])
                arm_code = int(arm["fw_arm"])
                reset_resp = transport.reset()
                if not reset_resp.get("ok"):
                    raise RuntimeError(f"RESET failed for seed={seed} arm={arm_name}: {reset_resp}")

                shuffled_stream = (
                    make_shuffled_glucose_stream(closed_loop_g, seed)
                    if arm_name == "shuffled_glucose"
                    else None
                )

                g, x, ins = patient.gb, 0.0, patient.ib
                gs: list[float] = []
                u_cmds: list[float] = []
                u_effs: list[float] = []
                duty_errs: list[float] = []
                lats: list[float] = []
                arm_faults = 0

                for step_idx in range(n_steps):
                    g_obs = shuffled_stream[step_idx] if shuffled_stream is not None else g
                    g_x100 = quantize_g_x100(g_obs)
                    resp = transport.step(seed, step_idx, g_x100, arm_code, fault_mode)
                    if not resp.get("ok"):
                        raise RuntimeError(f"STEP failed seed={seed} arm={arm_name} step={step_idx}: {resp}")

                    u_cmd = float(resp["u_cmd"])
                    duty_cmd_pct = (float(resp["duty_cmd"]) / PWM_MAX_DUTY) * 100.0
                    duty_cap = float(resp["duty_cap"])
                    u_eff = float(resp["u_eff"])
                    fault_flag = int(resp["fault_flag"])
                    lat_us = float(resp["latency_us"])

                    if not all(math.isfinite(v) for v in (u_cmd, duty_cap, u_eff, lat_us)):
                        raise ValueError(f"Non-finite telemetry at seed={seed} arm={arm_name} step={step_idx}")

                    g, x, ins = rk4_advance(patient, g, x, ins, step_idx * STEP_MINUTES, u_eff)
                    gs.append(round(g, 4))
                    u_cmds.append(u_cmd)
                    u_effs.append(u_eff)
                    duty_errs.append(duty_cap - duty_cmd_pct)
                    lats.append(lat_us)
                    if fault_flag != 0:
                        arm_faults += 1

                    record = {
                        "data_source": transport.data_source,
                        "seed": seed,
                        "arm": arm_name,
                        "arm_code": arm_code,
                        "step": step_idx,
                        "g_obs_mg_dl": round(g_obs, 4),
                        "g_next_mg_dl": round(g, 4),
                        "u_cmd": u_cmd,
                        "duty_cmd": int(resp["duty_cmd"]),
                        "duty_cap": duty_cap,
                        "edges": int(resp["edges"]),
                        "period_us": float(resp["period_us"]),
                        "u_eff": u_eff,
                        "latency_us": lat_us,
                        "fault_flag": fault_flag,
                    }
                    tel_fh.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")

                if arm_name == "closed_loop_pd":
                    closed_loop_g = list(gs)

                metrics = compute_glycemic_metrics(gs, u_cmds, u_effs, duty_errs, lats)
                row = {
                    "data_source": transport.data_source,
                    "seed": seed,
                    "arm": arm_name,
                    "role": arm["role"],
                    "fault_steps": arm_faults,
                    **metrics,
                }
                summary_rows.append(row)
                trajectories[arm_name][str(seed)] = gs
                total_fault_flags += arm_faults
                journal.record(
                    "step_batch",
                    {
                        "seed": seed,
                        "arm": arm_name,
                        "count": n_steps,
                        "faults": arm_faults,
                        "tir_70_180_pct": metrics["tir_70_180_pct"],
                    },
                    now_ms=now_ms,
                )
                now_ms += 10

    csv_path = output_dir / "seed_summary.csv"
    fieldnames = list(summary_rows[0].keys())
    with csv_path.open("w", encoding="utf-8", newline="") as csv_fh:
        writer = csv.DictWriter(csv_fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(summary_rows)

    trajectories_path = output_dir / "trajectories.json"
    trajectories_path.write_text(
        json.dumps(
            {
                "data_source": transport.data_source,
                "study_id": STUDY_ID,
                "step_minutes": STEP_MINUTES,
                "n_steps": n_steps,
                "seeds": list(seeds),
                "trajectories": trajectories,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    journal_snap = journal.snapshot()
    manifest_path = output_dir / "run_manifest.json"
    manifest = {
        "schema": "claimgate_hil_manifest_v1",
        "study_id": STUDY_ID,
        "run_id": effective_run_id,
        "mode": transport.mode_name,
        "data_source": transport.data_source,
        "synthetic": transport.mode_name == "sim",
        "seeds": list(seeds),
        "n_steps": n_steps,
        "fault_mode": fault_mode,
        "total_fault_steps": total_fault_flags,
        "config_digest": cfg_digest,
        "preregistration_digest": prereg_digest,
        "hardware_spec": HARDWARE_SPEC,
        "hello": hello,
        "selftest": selftest,
        "journal_chain_tip": journal_snap["chain_tip"],
        "journal_state": journal_snap["state"],
        "files": {
            "seed_summary.csv": sha256_file(csv_path),
            "telemetry.jsonl": sha256_file(telemetry_path),
            "trajectories.json": sha256_file(trajectories_path),
            "events.journal": sha256_file(journal_path),
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    sha256sums_path = _write_sha256sums(
        output_dir,
        [csv_path, telemetry_path, trajectories_path, journal_path, manifest_path],
    )
    return RunArtifacts(
        output_dir=output_dir,
        manifest_path=manifest_path,
        csv_path=csv_path,
        telemetry_path=telemetry_path,
        trajectories_path=trajectories_path,
        journal_path=journal_path,
        sha256sums_path=sha256sums_path,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run ClaimGate ESP32-S3 HIL campaign.")
    parser.add_argument("--mode", choices=("sim", "serial"), default="sim")
    parser.add_argument("--port", default=HARDWARE_SPEC["default_port"])
    parser.add_argument("--baud", type=int, default=HARDWARE_SPEC["baud"])
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--n-seeds", type=int, default=len(DEFAULT_SEEDS))
    parser.add_argument("--n-steps", type=int, default=N_STEPS)
    parser.add_argument("--fault-mode", type=int, choices=(0, 1, 2, 3, 4), default=0)
    parser.add_argument("--selftest-only", action="store_true")
    parser.add_argument("--wdt-test", action="store_true")
    args = parser.parse_args()

    if args.mode == "sim":
        transport: HilTransport = SimLoopbackTransport(fault_override=args.fault_mode)
    else:
        transport = SerialHilTransport(args.port, baud=args.baud)

    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        if args.selftest_only:
            out = {"data_source": transport.data_source, "hello": transport.hello(), "selftest": transport.selftest()}
            target = args.output_dir / "selftest.json"
            target.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(json.dumps(out, indent=2, sort_keys=True))
            return 0 if out["selftest"].get("pass") else 1

        if args.wdt_test:
            if not isinstance(transport, SerialHilTransport):
                raise ValueError("--wdt-test requires --mode serial")
            out = transport.trigger_wdt_test()
            target = args.output_dir / "wdt_test.json"
            target.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(json.dumps(out, indent=2, sort_keys=True))
            return 0

        seeds = DEFAULT_SEEDS[: args.n_seeds] if args.n_seeds <= len(DEFAULT_SEEDS) else tuple(1001 + i for i in range(args.n_seeds))
        artifacts = execute_campaign(
            transport,
            args.output_dir,
            seeds=seeds,
            n_steps=args.n_steps,
            fault_mode=args.fault_mode,
        )
        print(f"Wrote campaign artifacts to {artifacts.output_dir} (data_source={transport.data_source})")
        return 0
    finally:
        transport.close()


if __name__ == "__main__":
    raise SystemExit(main())
