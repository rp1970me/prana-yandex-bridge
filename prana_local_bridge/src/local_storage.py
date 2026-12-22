# FILE_BUILD: bld-20261222T1140Z-9a2e4c1d | prana_local_bridge/src/local_storage.py
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import LOCAL_LOG_DIR
from storage_devices import _DevicesMixin
from storage_helpers import (
    _opt_bool_int,
    _opt_float,
    _opt_int,
    _row_bool,
    _to_utc_iso,
    compute_next_window_boundary_utc,
    default_regulation_rule,
    device_row_to_ui_dict,
    diff_prana_rule_from_profile,
    is_prana_rule_matching_profile,
    resolve_effective_window,
)
from storage_profiles import _ProfilesRulesMixin
from storage_schema import SCHEMA_BACKUP_KEEP, SCHEMA_VERSION, _SchemaMixin
from storage_telemetry import _TelemetryMixin
from utils import sanitize_for_log

DEFAULT_LOCAL_DB_PATH = os.environ.get("LOCAL_DB_PATH", "/data/prana_local.db")


class StateStore(_SchemaMixin, _DevicesMixin, _ProfilesRulesMixin, _TelemetryMixin):
    """Thread-safe SQLite WAL state store for autonomous local operation."""

    def __init__(self, db_path: str | Path = DEFAULT_LOCAL_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self.init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            if str(self.db_path) != ":memory:":
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")
            self._conn = conn
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    if str(self.db_path) != ":memory:":
                        self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except sqlite3.Error:
                    pass
                self._conn.close()
                self._conn = None

    def health_check(self) -> dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            val = conn.execute("SELECT 1").fetchone()[0]
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            return {"ok": val == 1, "journal_mode": str(mode), "db_path": str(self.db_path)}

    def _append_log(self, event_type: str, details: dict[str, Any] | None = None, level: str = "info") -> None:
        append_log(event_type, details, level=level)


def append_log(event_type: str, details: dict[str, Any] | None = None, level: str = "info") -> None:
    payload = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "level": str(level or "info"),
        "event": str(event_type),
        "details": sanitize_for_log(details or {}),
    }
    line = json.dumps(payload, ensure_ascii=False)
    print(line, flush=True)
    try:
        LOCAL_LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOCAL_LOG_DIR / "prana.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass

def read_raw_log_text() -> str:
    lp = LOCAL_LOG_DIR / "prana.jsonl"
    if not lp.exists():
        return ""
    try:
        return lp.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

def read_recent_logs(tail: int = 200) -> list[dict[str, Any]]:
    raw = read_raw_log_text()
    if not raw.strip():
        return []
    limit = max(1, min(1000, int(tail or 200)))
    lines = [ln for ln in raw.splitlines() if ln.strip()][-limit:]
    out: list[dict[str, Any]] = []
    for ln in lines:
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                out.append(obj)
        except (json.JSONDecodeError, TypeError, ValueError):
            out.append({"ts": "", "level": "raw", "event": ln, "details": {}})
    return out

__all__ = [
    "DEFAULT_LOCAL_DB_PATH",
    "SCHEMA_BACKUP_KEEP",
    "SCHEMA_VERSION",
    "StateStore",
    "_opt_bool_int",
    "_opt_float",
    "_opt_int",
    "_row_bool",
    "_to_utc_iso",
    "append_log",
    "compute_next_window_boundary_utc",
    "default_regulation_rule",
    "device_row_to_ui_dict",
    "diff_prana_rule_from_profile",
    "is_prana_rule_matching_profile",
    "read_raw_log_text",
    "read_recent_logs",
    "resolve_effective_window",
]

# BUILD_END: bld-20261222T1140Z-9a2e4c1d | prana_local_bridge/src/local_storage.py | modular StateStore facade with schema migrations and backup/restore
