"""Hash-chained HIL telemetry journal backed by codontrace.genesis.journal.store."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hil_study._platform import ensure_codontrace_importable

ensure_codontrace_importable()

from codontrace.genesis.journal.store import HashChainedJournal


class HilRunJournal(HashChainedJournal):
    """Event-sourced, SHA-256 hash-chained journal for one HIL campaign run."""

    _checkpoint_schema = "claimgate_hil_journal_checkpoint_v1"
    _journal_label = "hil_run"

    def __init__(
        self,
        journal_path: Path | None,
        *,
        run_id: str,
        mode: str,
        config_digest: str,
        segment_bytes: int = 262_144,
        lock_timeout_s: float = 5.0,
        restore: bool = True,
    ) -> None:
        self.run_id = run_id
        self.mode = mode
        self.config_digest = config_digest
        self._init_journal(
            journal_path,
            segment_bytes=segment_bytes,
            retention_bytes=None,
            archive_max_bytes=None,
            lock_timeout_s=lock_timeout_s,
            restore=restore,
        )

    def _empty_state(self) -> dict[str, Any]:
        return {
            "event_count": 0,
            "step_count": 0,
            "fault_count": 0,
            "last_seq": 0,
            "last_action": "",
        }

    def _record_header(self) -> Mapping[str, Any]:
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "config_digest": self.config_digest,
        }

    def _apply(self, action: str, args: dict[str, Any], now: int) -> dict[str, Any]:
        self._state["event_count"] = int(self._state["event_count"]) + 1
        self._state["last_seq"] = self._state["event_count"]
        self._state["last_action"] = action
        if action == "step_batch":
            self._state["step_count"] = int(self._state["step_count"]) + int(args.get("count", 0))
            self._state["fault_count"] = int(self._state["fault_count"]) + int(args.get("faults", 0))
        elif action == "fault":
            self._state["fault_count"] = int(self._state["fault_count"]) + 1
        return {
            "seq": self._state["last_seq"],
            "event_count": self._state["event_count"],
            "step_count": self._state["step_count"],
            "fault_count": self._state["fault_count"],
            "now_ms": now,
        }

    def record(self, action: str, args: Mapping[str, Any], *, now_ms: int) -> dict[str, Any]:
        """Append one durable hash-chained event record."""
        return dict(self._transaction(action, dict(args), now_ms))

    def snapshot(self) -> dict[str, Any]:
        """Return current state summary and chain tip digest."""
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "chain_tip": self._chain,
            "state": dict(self._state),
            "health": dict(self.journal_health()),
        }
