"""Interop tests for CodonTraceSwarm 0.13.0 LineFrame CRC-16 and McuProvenance."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from codontrace.errors import ConfigurationError
from codontrace.swarm.devices.esp32 import McuProvenance, parse_mcu_provenance

from hil_study.line_frame import crc16_ccitt_false, format_line_frame, parse_line_frame
from hil_study.protocol import SWARM_LIB_COMMIT, SWARM_LIB_VERSION
from hil_study.runner import SimLoopbackTransport


def test_crc16_ccitt_false_check_vector() -> None:
    assert crc16_ccitt_false(b"123456789") == 0x29B1


def test_line_frame_roundtrip_hil_commands() -> None:
    samples = [
        "HELLO",
        "RESET",
        "FRAME CRC16",
        "STEP 1001 42 15230 1 0",
        '{"ok":true,"cmd":"STEP","guard_fault":"none","guard_latched":false,"crc_errors":0}',
    ]
    for msg in samples:
        framed = format_line_frame(msg)
        assert framed.endswith("\n")
        assert "*" in framed
        crc_part = framed.rstrip("\n").rsplit("*", 1)[1]
        assert len(crc_part) == 4
        assert crc_part == crc_part.upper()
        assert parse_line_frame(framed) == msg
        assert parse_line_frame(framed.rstrip("\n")) == msg


@pytest.mark.parametrize(
    "bad_frame",
    [
        '{"ok":true}',  # missing delimiter
        '{"ok":true}*123\n',  # truncated CRC
        '{"ok":true}*12345\n',  # overlong CRC
        '{"ok":true}*zzzz\n',  # non-hex CRC
        '{"ok":true}**1234\n',  # duplicate delimiter
        '{"ok":true}*1234\r\n',  # embedded CR rejected
        '{"ok":true}\x00*1234\n',  # embedded NUL rejected
    ],
)
def test_line_frame_rejects_malformed(bad_frame: str) -> None:
    with pytest.raises(ValueError):
        parse_line_frame(bad_frame)


def test_line_frame_rejects_bit_flip_and_lowercase_crc() -> None:
    framed = format_line_frame('{"ok":true,"cmd":"STEP","u_cmd":15.0000}')
    # Flip 1 bit in payload.
    flipped = bytearray(framed.encode("utf-8"))
    idx = flipped.index(b"15.0000") + 1
    flipped[idx] ^= 0x01
    with pytest.raises(ValueError, match="bad_crc"):
        parse_line_frame(flipped.decode("utf-8"))

    # Flip 1 bit in CRC.
    crc_flipped = bytearray(framed.encode("utf-8"))
    crc_flipped[-2] = ord("0") if crc_flipped[-2] != ord("0") else ord("1")
    with pytest.raises(ValueError, match="bad_crc"):
        parse_line_frame(crc_flipped.decode("utf-8"))

    # Lowercase CRC hex must be rejected (matches cts::LineFrameDecoder::parseHexUpper).
    payload, crc_hex = framed.rstrip("\n").split("*")
    if any(ch.isalpha() for ch in crc_hex):
        with pytest.raises(ValueError, match="uppercase"):
            parse_line_frame(f"{payload}*{crc_hex.lower()}\n")
    else:
        # Construct a payload whose CRC contains an alpha hex digit.
        for i in range(200):
            cand = format_line_frame(f"probe_{i}")
            p, h = cand.rstrip("\n").split("*")
            if any(ch.isalpha() for ch in h):
                with pytest.raises(ValueError, match="uppercase"):
                    parse_line_frame(f"{p}*{h.lower()}\n")
                break
        else:
            pytest.fail("Could not find payload with alpha CRC hex nibble")


def test_format_line_frame_rejects_reserved_chars() -> None:
    for bad in ("a*b", "a\rb", "a\nb", "a\x00b"):
        with pytest.raises(ValueError):
            format_line_frame(bad)


def test_line_frame_rejects_empty_payload_fail_closed() -> None:
    """codontrace.swarm.transport.line_frame enforces non-empty payloads fail-closed."""
    with pytest.raises(ValueError, match="payload must not be empty"):
        format_line_frame("")
    with pytest.raises(ValueError, match="payload must not be empty"):
        parse_line_frame("*FFFF\n")


def test_sim_transport_reports_swarm_013_fields_and_crc16_roundtrip() -> None:
    t = SimLoopbackTransport(crc16=True)
    hello = t.hello()
    assert hello["swarm_lib_version"] == SWARM_LIB_VERSION
    assert hello["swarm_lib_commit"] == SWARM_LIB_COMMIT
    assert hello["frame_mode"] == "crc16"
    assert hello["crc_errors"] == 0

    normal = t.step(1001, 0, 15000, 1, 0)
    assert normal["guard_fault"] == "none"
    assert normal["guard_latched"] is False
    assert normal["window_us"] == 10000

    for fault_mode in (1, 2, 3, 4):
        bad = t.step(1001, 1, 15000, 1, fault_mode)
        assert bad["guard_fault"] == "freq_drift"
        assert bad["guard_latched"] is True
        assert bad["fault_flag"] != 0


def test_live_01_manifest_maps_to_mcu_provenance() -> None:
    raw_dir = Path(__file__).resolve().parents[1] / "data" / "raw" / "live_01"
    manifest_path = raw_dir / "run_manifest.json"
    if not manifest_path.is_file():
        pytest.skip("data/raw/live_01/run_manifest.json not present")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hello = manifest["hello"]
    hw = manifest["hardware_spec"]
    selftest = manifest["selftest"]
    max_selftest_err = max(float(pt["err_pct"]) for pt in selftest["points"])

    tel_path = raw_dir / "telemetry.jsonl"
    latencies = sorted(
        float(json.loads(line)["latency_us"])
        for line in tel_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    mid = len(latencies) // 2
    median_lat = (
        latencies[mid]
        if len(latencies) % 2 == 1
        else 0.5 * (latencies[mid - 1] + latencies[mid])
    )
    p99_idx = min(len(latencies) - 1, max(0, math.ceil(0.99 * len(latencies)) - 1))
    p99_lat = latencies[p99_idx]

    payload = {
        "mcu_arch": hello["mcu_arch"],
        "board_id": f"{hw['board']} ({hw['package_rev']}, {hello['mac']})",
        "flash_bytes": int(hello["flash_bytes"]),
        "psram_bytes": int(hello["psram_bytes"]),
        "firmware_sha256": hello["firmware_sha256"],
        "reset_reason": hello["reset_reason"],
        "cpu_mhz": float(hello["cpu_mhz"]),
        "transport_mode": f"uart_{manifest['mode']}_{hw['baud']}",
        "loopback_mode": True,
        "capture_metric_name": "pwm_selftest_max_abs_err_pct",
        "capture_error": max_selftest_err,
        "median_latency_us": median_lat,
        "p99_latency_us": p99_lat,
    }
    prov = parse_mcu_provenance(payload)
    assert isinstance(prov, McuProvenance)
    assert prov.mcu_arch == "esp32s3"
    assert prov.flash_bytes == 16_777_216
    assert prov.psram_bytes > 8_000_000
    assert prov.loopback_mode is True
    assert prov.p99_latency_us >= prov.median_latency_us
    assert prov.to_dict() == payload

    # Negative check: unknown field must fail closed.
    bad_payload = dict(payload)
    bad_payload["unexpected"] = True
    with pytest.raises(ConfigurationError):
        parse_mcu_provenance(bad_payload)


def test_platform_rejects_nonexistent_env_and_split_brain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import types

    from hil_study import _platform

    missing_dir = tmp_path / "does_not_exist_src"
    monkeypatch.setenv("CODONTRACE_SRC", str(missing_dir))
    with pytest.raises(ImportError, match="does not exist"):
        _platform.ensure_codontrace_importable()

    fake_base = types.ModuleType("codontrace")
    fake_base.__file__ = str(tmp_path / "repo_a" / "src" / "codontrace" / "__init__.py")
    fake_sub = types.ModuleType("codontrace.swarm.transport.line_frame")
    fake_sub.__file__ = str(
        tmp_path / "repo_b" / "src" / "codontrace" / "swarm" / "transport" / "line_frame.py"
    )
    with pytest.raises(ImportError, match="Split-brain"):
        _platform._ensure_same_codontrace_root(
            fake_base, fake_sub, "codontrace.swarm.transport.line_frame"
        )

    fake_sub_ok = types.ModuleType("codontrace.swarm.transport.line_frame")
    fake_sub_ok.__file__ = str(
        tmp_path / "repo_a" / "src" / "codontrace" / "swarm" / "transport" / "line_frame.py"
    )
    _platform._ensure_same_codontrace_root(
        fake_base, fake_sub_ok, "codontrace.swarm.transport.line_frame"
    )


def test_platform_detects_pep660_editable_install_without_shadowing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import importlib.metadata
    import json as _json

    from hil_study import _platform

    editable_repo = tmp_path / "editable_genesis"
    for mod in _platform.REQUIRED_CODONTRACE_MODULES:
        target = editable_repo / "src" / Path(*mod.split(".")).with_suffix(".py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# stub\n", encoding="utf-8")

    class _FakeEditableDist:
        files = ()

        def read_text(self, name: str) -> str | None:
            if name == "direct_url.json":
                return _json.dumps(
                    {
                        "url": editable_repo.as_uri(),
                        "dir_info": {"editable": True},
                    }
                )
            return None

    monkeypatch.setattr(importlib.metadata, "distribution", lambda _name: _FakeEditableDist())
    assert _platform._has_installed_extracted_codontrace() is True
