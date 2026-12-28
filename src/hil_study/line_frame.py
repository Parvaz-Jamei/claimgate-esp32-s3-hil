"""Thin re-export shim for CRC-16/CCITT-FALSE line framing from codontrace-genesis.

Delegates to ``codontrace.swarm.transport.line_frame`` (commit ``a2461dc2``).
Fail-closed difference from legacy local code: empty payloads are rejected with
``ValueError("bad_frame: payload must not be empty")``.
"""

from __future__ import annotations

from hil_study._platform import require_codontrace_module

_line_frame = require_codontrace_module("codontrace.swarm.transport.line_frame")

crc16_ccitt_false = _line_frame.crc16_ccitt_false
format_line_frame = _line_frame.format_line_frame
parse_line_frame = _line_frame.parse_line_frame

__all__ = ["crc16_ccitt_false", "format_line_frame", "parse_line_frame"]
