"""Pure-Python CRC-16/CCITT-FALSE line framing matching CodonTraceSwarm cts/LineFrame.h."""

from __future__ import annotations

_POLY = 0x1021
_INIT = 0xFFFF


def crc16_ccitt_false(data: bytes) -> int:
    """Compute CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflect, xorout 0x0000)."""
    crc = _INIT
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ _POLY) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def format_line_frame(payload: str) -> str:
    """Format ``<payload>*<XXXX>\\n`` matching ``cts::formatLineFrame``."""
    for bad in ("\x00", "\r", "\n", "*"):
        if bad in payload:
            raise ValueError(f"invalid_char: payload must not contain {bad!r}")
    raw = payload.encode("utf-8")
    crc = crc16_ccitt_false(raw)
    return f"{payload}*{crc:04X}\n"


def parse_line_frame(raw_line: str) -> str:
    """Strictly verify and unwrap ``<payload>*<XXXX>[\\n]`` matching ``cts::LineFrameDecoder``."""
    if "\x00" in raw_line or "\r" in raw_line:
        raise ValueError("invalid_char: frame must not contain NUL or CR")
    line = raw_line.removesuffix("\n")
    if "\n" in line:
        raise ValueError("bad_frame: embedded LF inside frame")
    star = line.find("*")
    if star < 0:
        raise ValueError("bad_frame: missing '*' CRC delimiter")
    if line.find("*", star + 1) >= 0:
        raise ValueError("bad_frame: multiple '*' delimiters")
    payload = line[:star]
    crc_hex = line[star + 1 :]
    if len(crc_hex) != 4:
        raise ValueError("bad_frame: CRC must be exactly 4 uppercase hex digits")
    if any(ch not in "0123456789ABCDEF" for ch in crc_hex):
        raise ValueError("bad_frame: CRC must use uppercase hex digits [0-9A-F]")
    expected = int(crc_hex, 16)
    actual = crc16_ccitt_false(payload.encode("utf-8"))
    if actual != expected:
        raise ValueError(f"bad_crc: expected {expected:04X}, computed {actual:04X}")
    return payload
