# FILE_BUILD: bld-20261223T1400Z-4d7e2a9c | prana_local_bridge/src/local_storage.py
import json
import math
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import DEBUG_MODE, LOCAL_LOG_DIR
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


_VALID_PRANA_SPEEDS = ("quiet", "low", "medium", "high", "turbo")


def normalize_mmdd(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})$", s)
    if not m:
        return ""
    mm, dd = int(m.group(1)), int(m.group(2))
    if not (1 <= mm <= 12 and 1 <= dd <= 31):
        return ""
    max_days = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[mm - 1]
    if dd > max_days:
        return ""
    return f"{mm:02d}-{dd:02d}"


def _mmdd_in_range(cur_mmdd: str, start_mmdd: str, end_mmdd: str) -> bool:
    if not (cur_mmdd and start_mmdd and end_mmdd):
        return False
    if start_mmdd <= end_mmdd:
        return start_mmdd <= cur_mmdd <= end_mmdd
    return cur_mmdd >= start_mmdd or cur_mmdd <= end_mmdd


def resolve_effective_season(season_cfg: dict[str, Any], now_local: datetime) -> tuple[str | None, str]:
    """Returns (effective_season: 'winter'|'summer'|None, human_note)."""
    mode = str((season_cfg or {}).get("mode") or "auto").strip().lower()
    if mode == "winter":
        return "winter", "Зима (вручную)"
    if mode == "summer":
        return "summer", "Лето (вручную)"
    ws = normalize_mmdd((season_cfg or {}).get("winter_start"))
    we = normalize_mmdd((season_cfg or {}).get("winter_end"))
    ss = normalize_mmdd((season_cfg or {}).get("summer_start"))
    se = normalize_mmdd((season_cfg or {}).get("summer_end"))
    has_winter = bool(ws and we)
    has_summer = bool(ss and se)
    if not has_winter and not has_summer:
        return None, "Авто (диапазоны дат не заданы)"
    cur_mmdd = now_local.strftime("%m-%d")
    if has_winter and _mmdd_in_range(cur_mmdd, ws, we):
        return "winter", f"Авто · Зима ({ws}..{we})"
    if has_summer and _mmdd_in_range(cur_mmdd, ss, se):
        return "summer", f"Авто · Лето ({ss}..{se})"
    return None, "Авто (вне заданных диапазонов)"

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

    def get_season_config(self) -> dict[str, Any]:
        mode = str(self.get_setting("season_mode", "auto") or "auto").strip().lower()
        if mode not in ("auto", "winter", "summer"):
            mode = "auto"
        return {
            "mode": mode,
            "winter_start": normalize_mmdd(self.get_setting("season_winter_start", "")),
            "winter_end": normalize_mmdd(self.get_setting("season_winter_end", "")),
            "summer_start": normalize_mmdd(self.get_setting("season_summer_start", "")),
            "summer_end": normalize_mmdd(self.get_setting("season_summer_end", "")),
        }

    def set_season_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_season_config()
        mode = str(cfg.get("mode") if "mode" in cfg else cur["mode"]).strip().lower()
        if mode not in ("auto", "winter", "summer"):
            mode = "auto"
        ws = normalize_mmdd(cfg["winter_start"]) if "winter_start" in cfg else cur["winter_start"]
        we = normalize_mmdd(cfg["winter_end"]) if "winter_end" in cfg else cur["winter_end"]
        ss = normalize_mmdd(cfg["summer_start"]) if "summer_start" in cfg else cur["summer_start"]
        se = normalize_mmdd(cfg["summer_end"]) if "summer_end" in cfg else cur["summer_end"]
        self.set_setting("season_mode", mode)
        self.set_setting("season_winter_start", ws)
        self.set_setting("season_winter_end", we)
        self.set_setting("season_summer_start", ss)
        self.set_setting("season_summer_end", se)
        return self.get_season_config()

    def get_weather_config(self) -> dict[str, Any]:
        src = str(self.get_setting("weather_source", "none") or "none").strip().lower()
        if src not in ("none", "sensor", "weather", "manual"):
            src = "none"
        last_src = str(self.get_setting("weather_last_source", "sensor") or "sensor").strip().lower()
        if last_src not in ("sensor", "weather", "manual"):
            last_src = "sensor"
        eid = str(self.get_setting("weather_entity_id", "") or "").strip()

        def _f(key: str, default: float) -> float:
            raw = self.get_setting(key, "")
            if not raw:
                return default
            try:
                v = float(raw)
                return v if math.isfinite(v) else default
            except (TypeError, ValueError):
                return default

        def _b(key: str, default: bool = False) -> bool:
            raw = str(self.get_setting(key, "1" if default else "0") or "").strip().lower()
            return raw in ("1", "true", "on", "yes")

        def _i(key: str, default: int, lo: int, hi: int) -> int:
            raw = self.get_setting(key, "")
            try:
                v = int(float(raw)) if raw else default
                return max(lo, min(hi, v))
            except (TypeError, ValueError):
                return default

        def _spd(key: str, default: str) -> str:
            v = str(self.get_setting(key, default) or default).strip().lower()
            return v if v in _VALID_PRANA_SPEEDS else default

        return {
            "source": src,
            "last_source": last_src,
            "entity_id": eid,
            "manual_temp_c": round(_f("weather_manual_temp_c", 18.0), 1),
            "device_ctrl_enabled": _b("weather_device_ctrl_enabled", False),
            "heater_below_c": round(_f("weather_heater_below_c", 5.0), 1),
            "winter_below_c": round(_f("weather_winter_below_c", 0.0), 1),
            "limit_enabled": _b("weather_limit_enabled", False),
            "limit_winter_below_c": round(_f("weather_limit_winter_below_c", -5.0), 1),
            "limit_summer_above_c": round(_f("weather_limit_summer_above_c", 28.0), 1),
            "limit_step": _i("weather_limit_step", 1, 1, 4),
            "limit_min_speed": _spd("weather_limit_min_speed", "quiet"),
            "comfort_enabled": _b("weather_comfort_enabled", False),
            "comfort_winter_above_c": round(_f("weather_comfort_winter_above_c", 5.0), 1),
            "comfort_summer_below_c": round(_f("weather_comfort_summer_below_c", 20.0), 1),
            "comfort_step": _i("weather_comfort_step", 1, 1, 4),
            "comfort_max_speed": _spd("weather_comfort_max_speed", "high"),
        }

    def set_weather_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        src = str(cfg.get("source") or "none").strip().lower()
        if src not in ("none", "sensor", "weather", "manual"):
            src = "none"
        last_src = str(cfg.get("last_source") or (src if src != "none" else "sensor")).strip().lower()
        if last_src not in ("sensor", "weather", "manual"):
            last_src = "sensor"
        eid = str(cfg.get("entity_id") or "").strip()

        def _clamp(val: Any, default: float, lo: float, hi: float) -> float:
            try:
                v = float(val)
                if not math.isfinite(v):
                    return default
                return round(max(lo, min(hi, v)), 1)
            except (TypeError, ValueError):
                return default

        def _clamp_i(val: Any, default: int, lo: int, hi: int) -> int:
            try:
                v = int(float(val))
                return max(lo, min(hi, v))
            except (TypeError, ValueError):
                return default

        def _spd(val: Any, default: str) -> str:
            v = str(val or default).strip().lower()
            return v if v in _VALID_PRANA_SPEEDS else default

        self.set_setting("weather_source", src)
        self.set_setting("weather_last_source", last_src)
        self.set_setting("weather_entity_id", eid)
        self.set_setting("weather_manual_temp_c", str(_clamp(cfg.get("manual_temp_c"), 18.0, -40.0, 55.0)))
        self.set_setting("weather_device_ctrl_enabled", "1" if cfg.get("device_ctrl_enabled") else "0")
        self.set_setting("weather_heater_below_c", str(_clamp(cfg.get("heater_below_c"), 5.0, -30.0, 25.0)))
        self.set_setting("weather_winter_below_c", str(_clamp(cfg.get("winter_below_c"), 0.0, -30.0, 20.0)))
        self.set_setting("weather_limit_enabled", "1" if cfg.get("limit_enabled") else "0")
        self.set_setting("weather_limit_winter_below_c", str(_clamp(cfg.get("limit_winter_below_c"), -5.0, -40.0, 20.0)))
        self.set_setting("weather_limit_summer_above_c", str(_clamp(cfg.get("limit_summer_above_c"), 28.0, 15.0, 50.0)))
        self.set_setting("weather_limit_step", str(_clamp_i(cfg.get("limit_step"), 1, 1, 4)))
        self.set_setting("weather_limit_min_speed", _spd(cfg.get("limit_min_speed"), "quiet"))
        self.set_setting("weather_comfort_enabled", "1" if cfg.get("comfort_enabled") else "0")
        self.set_setting("weather_comfort_winter_above_c", str(_clamp(cfg.get("comfort_winter_above_c"), 5.0, -20.0, 30.0)))
        self.set_setting("weather_comfort_summer_below_c", str(_clamp(cfg.get("comfort_summer_below_c"), 20.0, 5.0, 35.0)))
        self.set_setting("weather_comfort_step", str(_clamp_i(cfg.get("comfort_step"), 1, 1, 4)))
        self.set_setting("weather_comfort_max_speed", _spd(cfg.get("comfort_max_speed"), "high"))
        return self.get_weather_config()


_LOG_LOCK = threading.Lock()
_DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024


def append_log(event_type: str, details: dict[str, Any] | None = None, level: str = "info") -> None:
    lvl = str(level or "info").lower()
    if lvl == "debug" and not DEBUG_MODE:
        return
    payload = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "level": lvl,
        "event": str(event_type),
        "details": sanitize_for_log(details or {}),
    }
    line = json.dumps(payload, ensure_ascii=False)
    print(line, flush=True)
    lp = LOCAL_LOG_DIR / "prana.jsonl"
    with _LOG_LOCK:
        try:
            LOCAL_LOG_DIR.mkdir(parents=True, exist_ok=True)
            if lp.exists() and lp.stat().st_size > _DEFAULT_LOG_MAX_BYTES:
                bak = lp.with_suffix(".jsonl.1")
                if bak.exists():
                    bak.unlink(missing_ok=True)
                lp.replace(bak)
            with lp.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def read_raw_log_text() -> str:
    lp = LOCAL_LOG_DIR / "prana.jsonl"
    with _LOG_LOCK:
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
    "normalize_mmdd",
    "resolve_effective_season",
    "read_raw_log_text",
    "read_recent_logs",
    "resolve_effective_window",
]

# BUILD_END: bld-20261223T1400Z-4d7e2a9c | prana_local_bridge/src/local_storage.py | add season and weather settings persistence
