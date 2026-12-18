"""JSON transfer history persistence."""

from __future__ import annotations

from datetime import datetime
import json
import os
from typing import Any


class History:
    """Stores up to ``max_entries`` send/receive records in a JSON file."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        max_entries: int = 500,
    ) -> None:
        self.path = os.fspath(path)
        self.max_entries = max_entries
        self.rows: list[dict[str, Any]] = []
        self.load()

    def load(self) -> None:
        try:
            if os.path.isfile(self.path):
                with open(self.path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, list):
                    self.rows = data
        except Exception:
            self.rows = []

    def save(self) -> None:
        try:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as fh:
                json.dump(
                    self.rows[-self.max_entries :],
                    fh,
                    ensure_ascii=False,
                    indent=2,
                )
        except OSError:
            pass

    def add(self, **entry: Any) -> dict[str, Any]:
        record = dict(entry)
        record.setdefault("at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.rows.append(record)
        self.save()
        return record
