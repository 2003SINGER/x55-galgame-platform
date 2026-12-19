"""Tiny append-only JSONL audit log for launch/preflight events (stdlib only)."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AuditLog:
    def __init__(self, path: str | os.PathLike[str] | None) -> None:
        self.path = Path(path) if path is not None else None

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:
        row: dict[str, Any] = {"ts": _utc_now(), "event": event, "pid": os.getpid()}
        row.update(fields)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
            # Append is atomic enough for short JSONL rows on the local FS and
            # avoids interleaving separate session logs.
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
        return row

    def read(self) -> list[dict[str, Any]]:
        if self.path is None or not self.path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
            except ValueError:
                continue
        return rows
