# FILE_BUILD: bld-20261219T0305Z-e6f7a8b9 | src/local_storage.py
import json
import math
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

from config import (
    AUTO_SPEED_BLACK,
    AUTO_SPEED_GREEN,
    AUTO_SPEED_RED,
    AUTO_SPEED_YELLOW,
    CO2_BLACK_PPM,
    CO2_HYSTERESIS_PPM,
    CO2_IGNORE_NEGATIVE_SLOPE,
    CO2_LOOK_AHEAD_MINUTES,
    CO2_MIN_HOLD_MINUTES,
    CO2_MIN_POINTS,
    CO2_MIN_R2,
    CO2_MIN_SLOPE_PPM_H,
    CO2_PREDICTIVE_ENABLED,
    CO2_RED_PPM,
    CO2_WINDOW_MINUTES,
    CO2_YELLOW_PPM,
    LOCAL_LOG_DIR,
    SUPPORTED_TIMEZONES,
    TZ_NAME,
    resolve_timezone,
)
from utils import normalize_hhmm, parse_hhmm_tuple, parse_utc_dt, sanitize_for_log

DEFAULT_LOCAL_DB_PATH = os.environ.get("LOCAL_DB_PATH", "/data/prana_local.db")


def _to_utc_iso(val: Any = None) -> str:
    if val is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dt = parse_utc_dt(val)
    if dt is not None:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        num = float(val)
        if math.isfinite(num):
            if abs(num) > 1e14:
                num /= 1_000_000.0
            elif abs(num) > 1e11:
                num /= 1_000.0
            return datetime.fromtimestamp(num, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _opt_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _opt_bool_int(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return 1 if val != 0 else 0
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return 1
    if s in ("0", "false", "no", "off"):
        return 0
    return None


def _row_bool(val: Any) -> bool | None:
    if val is None:
        return None
    return bool(int(val))


class StateStore:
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

    def init_schema(self) -> None:
        with self._lock:
            conn = self._get_conn()
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS local_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS prana_device_states (
                    device_id TEXT PRIMARY KEY,
                    device_name TEXT,
                    prana_ha_device_id TEXT,
                    prana_ha_device_name TEXT,
                    sensor_ha_device_id TEXT,
                    sensor_ha_device_name TEXT,
                    auto_co2 INTEGER,
                    vacation_mode INTEGER,
                    mini_heater INTEGER,
                    is_on INTEGER,
                    speed TEXT,
                    co2_ppm REAL,
                    co2_level TEXT,
                    temperature REAL,
                    humidity REAL,
                    defrost INTEGER,
                    entity_mapping_json TEXT,
                    last_command_at TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS prana_telemetry_points (
                    device_id TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    device_name TEXT,
                    co2_ppm REAL,
                    temperature_c REAL,
                    humidity_pct REAL,
                    target_speed TEXT,
                    applied_speed TEXT,
                    is_on INTEGER,
                    mini_heater INTEGER,
                    defrost INTEGER,
                    status TEXT,
                    expires_at TEXT,
                    PRIMARY KEY (device_id, ts)
                );

                CREATE INDEX IF NOT EXISTS idx_prana_telemetry_expires
                    ON prana_telemetry_points (expires_at);

                CREATE TABLE IF NOT EXISTS prana_co2_regulation_rules (
                    device_id TEXT PRIMARY KEY,
                    device_name TEXT,
                    profile_id TEXT,
                    auto_co2 INTEGER,
                    predictive_enabled INTEGER,
                    yellow_ppm REAL,
                    red_ppm REAL,
                    black_ppm REAL,
                    hysteresis_ppm REAL,
                    window_minutes INTEGER,
                    look_ahead_minutes INTEGER,
                    min_r2 REAL,
                    min_slope_ppm_h REAL,
                    min_hold_minutes INTEGER,
                    min_points INTEGER,
                    ignore_negative_slope INTEGER,
                    speed_green TEXT,
                    speed_yellow TEXT,
                    speed_red TEXT,
                    speed_black TEXT,
                    window_start TEXT,
                    window_end TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS prana_co2_lookahead_state (
                    device_id TEXT PRIMARY KEY,
                    hold_until TEXT,
                    window_reset_at TEXT,
                    last_predictive_at TEXT,
                    last_slope_ppm_h REAL,
                    last_r2 REAL,
                    last_predicted_co2 REAL,
                    last_eff_co2 REAL,
                    last_target_speed TEXT,
                    window_override_mode TEXT,
                    window_override_until TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS prana_room_profiles (
                    profile_id TEXT PRIMARY KEY,
                    profile_name TEXT,
                    description TEXT,
                    auto_co2 INTEGER,
                    predictive_enabled INTEGER,
                    yellow_ppm REAL,
                    red_ppm REAL,
                    black_ppm REAL,
                    hysteresis_ppm REAL,
                    window_minutes INTEGER,
                    look_ahead_minutes INTEGER,
                    min_r2 REAL,
                    min_slope_ppm_h REAL,
                    min_hold_minutes INTEGER,
                    min_points INTEGER,
                    ignore_negative_slope INTEGER,
                    speed_green TEXT,
                    speed_yellow TEXT,
                    speed_red TEXT,
                    speed_black TEXT,
                    window_start TEXT,
                    window_end TEXT,
                    created_at TEXT,
                    updated_at TEXT
                );
                """
            )
            cols = {r[1] for r in conn.execute("PRAGMA table_info(prana_device_states)").fetchall()}
            if "defrost" not in cols:
                conn.execute("ALTER TABLE prana_device_states ADD COLUMN defrost INTEGER;")
            if "entity_mapping_json" not in cols:
                conn.execute("ALTER TABLE prana_device_states ADD COLUMN entity_mapping_json TEXT;")
            for tbl in ("prana_co2_regulation_rules", "prana_room_profiles"):
                t_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "auto_co2" not in t_cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN auto_co2 INTEGER;")
                if "black_ppm" not in t_cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN black_ppm REAL;")
                if "speed_black" not in t_cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN speed_black TEXT;")
            conn.commit()

    def health_check(self) -> dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            val = conn.execute("SELECT 1").fetchone()[0]
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            return {"ok": val == 1, "journal_mode": str(mode), "db_path": str(self.db_path)}

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT value FROM local_settings WHERE key = ?",
                (str(key),),
            ).fetchone()
            if row is None or row["value"] is None:
                return default
            return str(row["value"])

    def set_setting(self, key: str, value: str) -> None:
        now_utc = _to_utc_iso()
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO local_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (str(key), str(value), now_utc),
            )
            conn.commit()

    @staticmethod
    def _row_to_device_state(row: sqlite3.Row) -> dict[str, Any]:
        raw_map = row["entity_mapping_json"] if "entity_mapping_json" in row.keys() else None
        entity_mapping: dict[str, str] = {}
        if isinstance(raw_map, str) and raw_map.strip():
            try:
                parsed = json.loads(raw_map)
                if isinstance(parsed, dict):
                    entity_mapping = {str(k): str(v) for k, v in parsed.items() if str(v or "").strip()}
            except (json.JSONDecodeError, TypeError, ValueError):
                entity_mapping = {}
        defrost_val = _row_bool(row["defrost"]) if "defrost" in row.keys() else None
        return {
            "device_id": row["device_id"],
            "device_name": row["device_name"] or "",
            "prana_ha_device_id": row["prana_ha_device_id"] or "",
            "prana_ha_device_name": row["prana_ha_device_name"] or "",
            "sensor_ha_device_id": row["sensor_ha_device_id"] or "",
            "sensor_ha_device_name": row["sensor_ha_device_name"] or "",
            "entity_mapping": entity_mapping,
            "auto_co2": _row_bool(row["auto_co2"]),
            "vacation_mode": _row_bool(row["vacation_mode"]),
            "mini_heater": _row_bool(row["mini_heater"]),
            "defrost": defrost_val,
            "is_on": _row_bool(row["is_on"]),
            "speed": row["speed"],
            "co2_ppm": _opt_float(row["co2_ppm"]),
            "co2_level": row["co2_level"],
            "temperature": _opt_float(row["temperature"]),
            "humidity": _opt_float(row["humidity"]),
            "last_command_at": row["last_command_at"],
            "updated_at": row["updated_at"],
        }

    def list_device_states(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._get_conn().execute(
                "SELECT * FROM prana_device_states ORDER BY device_name, device_id"
            ).fetchall()
            return [self._row_to_device_state(r) for r in rows]

    def get_device_state(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT * FROM prana_device_states WHERE device_id = ?",
                (str(device_id),),
            ).fetchone()
            return self._row_to_device_state(row) if row is not None else None

    def upsert_device_state(self, device_id: str, data: dict[str, Any]) -> None:
        now_utc = _to_utc_iso()
        with self._lock:
            existing = self.get_device_state(device_id) or {}
            merged = {**existing, **data, "device_id": str(device_id)}
            conn = self._get_conn()
            raw_map = merged.get("entity_mapping")
            if isinstance(raw_map, dict):
                clean_map = {str(k): str(v).strip() for k, v in raw_map.items() if str(v or "").strip()}
                map_json = json.dumps(clean_map, ensure_ascii=False)
            else:
                map_json = str(merged.get("entity_mapping_json") or "{}")
            conn.execute(
                """
                INSERT INTO prana_device_states (
                    device_id, device_name,
                    prana_ha_device_id, prana_ha_device_name,
                    sensor_ha_device_id, sensor_ha_device_name,
                    auto_co2, vacation_mode, mini_heater, is_on, speed,
                    co2_ppm, co2_level, temperature, humidity,
                    defrost, entity_mapping_json,
                    last_command_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    device_name = excluded.device_name,
                    prana_ha_device_id = excluded.prana_ha_device_id,
                    prana_ha_device_name = excluded.prana_ha_device_name,
                    sensor_ha_device_id = excluded.sensor_ha_device_id,
                    sensor_ha_device_name = excluded.sensor_ha_device_name,
                    auto_co2 = excluded.auto_co2,
                    vacation_mode = excluded.vacation_mode,
                    mini_heater = excluded.mini_heater,
                    is_on = excluded.is_on,
                    speed = excluded.speed,
                    co2_ppm = excluded.co2_ppm,
                    co2_level = excluded.co2_level,
                    temperature = excluded.temperature,
                    humidity = excluded.humidity,
                    defrost = excluded.defrost,
                    entity_mapping_json = excluded.entity_mapping_json,
                    last_command_at = excluded.last_command_at,
                    updated_at = excluded.updated_at
                """,
                (
                    str(device_id),
                    str(merged.get("device_name") or ""),
                    str(merged.get("prana_ha_device_id") or ""),
                    str(merged.get("prana_ha_device_name") or ""),
                    str(merged.get("sensor_ha_device_id") or ""),
                    str(merged.get("sensor_ha_device_name") or ""),
                    _opt_bool_int(merged.get("auto_co2")),
                    _opt_bool_int(merged.get("vacation_mode")),
                    _opt_bool_int(merged.get("mini_heater")),
                    _opt_bool_int(merged.get("is_on")),
                    merged.get("speed"),
                    _opt_float(merged.get("co2_ppm")),
                    merged.get("co2_level"),
                    _opt_float(merged.get("temperature")),
                    _opt_float(merged.get("humidity")),
                    _opt_bool_int(merged.get("defrost")),
                    map_json,
                    _to_utc_iso(merged["last_command_at"]) if merged.get("last_command_at") else None,
                    now_utc,
                ),
            )
            conn.commit()

    def delete_device_state(self, device_id: str) -> bool:
        with self._lock:
            conn = self._get_conn()
            cur = conn.execute("DELETE FROM prana_device_states WHERE device_id = ?", (str(device_id),))
            conn.execute("DELETE FROM prana_co2_regulation_rules WHERE device_id = ?", (str(device_id),))
            conn.execute("DELETE FROM prana_co2_lookahead_state WHERE device_id = ?", (str(device_id),))
            conn.execute("DELETE FROM prana_telemetry_points WHERE device_id = ?", (str(device_id),))
            conn.commit()
            return cur.rowcount > 0

    def append_telemetry_point(
        self,
        device_id: str,
        point: dict[str, Any],
        ttl_days: int = 30,
    ) -> None:
        ts_iso = _to_utc_iso(point.get("ts"))
        ts_dt = parse_utc_dt(ts_iso) or datetime.now(timezone.utc)
        exp_iso = (ts_dt + timedelta(days=max(1, int(ttl_days)))).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO prana_telemetry_points (
                    device_id, ts, device_name,
                    co2_ppm, temperature_c, humidity_pct,
                    target_speed, applied_speed,
                    is_on, mini_heater, defrost, status, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, ts) DO UPDATE SET
                    device_name = excluded.device_name,
                    co2_ppm = excluded.co2_ppm,
                    temperature_c = excluded.temperature_c,
                    humidity_pct = excluded.humidity_pct,
                    target_speed = excluded.target_speed,
                    applied_speed = excluded.applied_speed,
                    is_on = excluded.is_on,
                    mini_heater = excluded.mini_heater,
                    defrost = excluded.defrost,
                    status = excluded.status,
                    expires_at = excluded.expires_at
                """,
                (
                    str(device_id),
                    ts_iso,
                    str(point.get("device_name") or ""),
                    _opt_float(point.get("co2_ppm")),
                    _opt_float(point.get("temperature_c")),
                    _opt_float(point.get("humidity_pct")),
                    point.get("target_speed"),
                    point.get("applied_speed"),
                    _opt_bool_int(point.get("is_on")),
                    _opt_bool_int(point.get("mini_heater")),
                    _opt_bool_int(point.get("defrost")),
                    point.get("status"),
                    exp_iso,
                ),
            )
            conn.commit()

    def load_telemetry_range(
        self,
        device_id: str,
        start_utc: Any,
        end_utc: Any,
    ) -> list[dict[str, Any]]:
        start_iso = _to_utc_iso(start_utc)
        end_iso = _to_utc_iso(end_utc)
        with self._lock:
            rows = self._get_conn().execute(
                """
                SELECT * FROM prana_telemetry_points
                WHERE device_id = ? AND ts >= ? AND ts <= ?
                ORDER BY ts ASC
                """,
                (str(device_id), start_iso, end_iso),
            ).fetchall()
            return [
                {
                    "device_id": r["device_id"],
                    "ts": r["ts"],
                    "device_name": r["device_name"] or "",
                    "co2_ppm": _opt_float(r["co2_ppm"]),
                    "temperature_c": _opt_float(r["temperature_c"]),
                    "humidity_pct": _opt_float(r["humidity_pct"]),
                    "target_speed": r["target_speed"],
                    "applied_speed": r["applied_speed"],
                    "is_on": _row_bool(r["is_on"]),
                    "mini_heater": _row_bool(r["mini_heater"]),
                    "defrost": _row_bool(r["defrost"]),
                    "status": r["status"],
                    "expires_at": r["expires_at"],
                }
                for r in rows
            ]

    def prune_expired_telemetry(self, now_utc: Any = None) -> int:
        now_iso = _to_utc_iso(now_utc)
        with self._lock:
            conn = self._get_conn()
            cur = conn.execute(
                "DELETE FROM prana_telemetry_points WHERE expires_at IS NOT NULL AND expires_at < ?",
                (now_iso,),
            )
            conn.commit()
            return cur.rowcount

    @staticmethod
    def _row_to_rule(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "device_id": row["device_id"],
            "device_name": row["device_name"] or "",
            "profile_id": row["profile_id"] or "",
            "auto_co2": _row_bool(row["auto_co2"]),
            "predictive_enabled": _row_bool(row["predictive_enabled"]),
            "yellow_ppm": _opt_float(row["yellow_ppm"]),
            "red_ppm": _opt_float(row["red_ppm"]),
            "black_ppm": _opt_float(row["black_ppm"]),
            "hysteresis_ppm": _opt_float(row["hysteresis_ppm"]),
            "window_minutes": _opt_int(row["window_minutes"]),
            "look_ahead_minutes": _opt_int(row["look_ahead_minutes"]),
            "min_r2": _opt_float(row["min_r2"]),
            "min_slope_ppm_h": _opt_float(row["min_slope_ppm_h"]),
            "min_hold_minutes": _opt_int(row["min_hold_minutes"]),
            "min_points": _opt_int(row["min_points"]),
            "ignore_negative_slope": _row_bool(row["ignore_negative_slope"]),
            "speed_green": row["speed_green"],
            "speed_yellow": row["speed_yellow"],
            "speed_red": row["speed_red"],
            "speed_black": row["speed_black"],
            "window_start": row["window_start"] or "",
            "window_end": row["window_end"] or "",
            "updated_at": row["updated_at"],
        }

    def get_rule(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT * FROM prana_co2_regulation_rules WHERE device_id = ?",
                (str(device_id),),
            ).fetchone()
            return self._row_to_rule(row) if row is not None else None

    def upsert_rule(self, device_id: str, data: dict[str, Any]) -> None:
        now_utc = _to_utc_iso()
        with self._lock:
            existing = self.get_rule(device_id) or {}
            merged = {**existing, **data, "device_id": str(device_id)}
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO prana_co2_regulation_rules (
                    device_id, device_name, profile_id, auto_co2, predictive_enabled,
                    yellow_ppm, red_ppm, black_ppm, hysteresis_ppm,
                    window_minutes, look_ahead_minutes, min_r2, min_slope_ppm_h,
                    min_hold_minutes, min_points, ignore_negative_slope,
                    speed_green, speed_yellow, speed_red, speed_black,
                    window_start, window_end, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    device_name = excluded.device_name,
                    profile_id = excluded.profile_id,
                    auto_co2 = excluded.auto_co2,
                    predictive_enabled = excluded.predictive_enabled,
                    yellow_ppm = excluded.yellow_ppm,
                    red_ppm = excluded.red_ppm,
                    black_ppm = excluded.black_ppm,
                    hysteresis_ppm = excluded.hysteresis_ppm,
                    window_minutes = excluded.window_minutes,
                    look_ahead_minutes = excluded.look_ahead_minutes,
                    min_r2 = excluded.min_r2,
                    min_slope_ppm_h = excluded.min_slope_ppm_h,
                    min_hold_minutes = excluded.min_hold_minutes,
                    min_points = excluded.min_points,
                    ignore_negative_slope = excluded.ignore_negative_slope,
                    speed_green = excluded.speed_green,
                    speed_yellow = excluded.speed_yellow,
                    speed_red = excluded.speed_red,
                    speed_black = excluded.speed_black,
                    window_start = excluded.window_start,
                    window_end = excluded.window_end,
                    updated_at = excluded.updated_at
                """,
                (
                    str(device_id),
                    str(merged.get("device_name") or ""),
                    str(merged.get("profile_id") or ""),
                    _opt_bool_int(merged.get("auto_co2")),
                    _opt_bool_int(merged.get("predictive_enabled")),
                    _opt_float(merged.get("yellow_ppm")),
                    _opt_float(merged.get("red_ppm")),
                    _opt_float(merged.get("black_ppm")),
                    _opt_float(merged.get("hysteresis_ppm")),
                    _opt_int(merged.get("window_minutes")),
                    _opt_int(merged.get("look_ahead_minutes")),
                    _opt_float(merged.get("min_r2")),
                    _opt_float(merged.get("min_slope_ppm_h")),
                    _opt_int(merged.get("min_hold_minutes")),
                    _opt_int(merged.get("min_points")),
                    _opt_bool_int(merged.get("ignore_negative_slope")),
                    merged.get("speed_green"),
                    merged.get("speed_yellow"),
                    merged.get("speed_red"),
                    merged.get("speed_black"),
                    str(merged.get("window_start") or ""),
                    str(merged.get("window_end") or ""),
                    now_utc,
                ),
            )
            conn.commit()

    def get_lookahead_state(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT * FROM prana_co2_lookahead_state WHERE device_id = ?",
                (str(device_id),),
            ).fetchone()
            if row is None:
                return None
            return {
                "device_id": row["device_id"],
                "hold_until": row["hold_until"],
                "window_reset_at": row["window_reset_at"],
                "last_predictive_at": row["last_predictive_at"],
                "last_slope_ppm_h": _opt_float(row["last_slope_ppm_h"]),
                "last_r2": _opt_float(row["last_r2"]),
                "last_predicted_co2": _opt_float(row["last_predicted_co2"]),
                "last_eff_co2": _opt_float(row["last_eff_co2"]),
                "last_target_speed": row["last_target_speed"],
                "window_override_mode": row["window_override_mode"] or "",
                "window_override_until": row["window_override_until"],
                "updated_at": row["updated_at"],
            }

    def upsert_lookahead_state(self, device_id: str, data: dict[str, Any]) -> None:
        now_utc = _to_utc_iso()
        with self._lock:
            existing = self.get_lookahead_state(device_id) or {}
            merged = {**existing, **data, "device_id": str(device_id)}
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO prana_co2_lookahead_state (
                    device_id, hold_until, window_reset_at, last_predictive_at,
                    last_slope_ppm_h, last_r2, last_predicted_co2, last_eff_co2,
                    last_target_speed, window_override_mode, window_override_until,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    hold_until = excluded.hold_until,
                    window_reset_at = excluded.window_reset_at,
                    last_predictive_at = excluded.last_predictive_at,
                    last_slope_ppm_h = excluded.last_slope_ppm_h,
                    last_r2 = excluded.last_r2,
                    last_predicted_co2 = excluded.last_predicted_co2,
                    last_eff_co2 = excluded.last_eff_co2,
                    last_target_speed = excluded.last_target_speed,
                    window_override_mode = excluded.window_override_mode,
                    window_override_until = excluded.window_override_until,
                    updated_at = excluded.updated_at
                """,
                (
                    str(device_id),
                    _to_utc_iso(merged["hold_until"]) if merged.get("hold_until") else None,
                    _to_utc_iso(merged["window_reset_at"]) if merged.get("window_reset_at") else None,
                    _to_utc_iso(merged["last_predictive_at"]) if merged.get("last_predictive_at") else None,
                    _opt_float(merged.get("last_slope_ppm_h")),
                    _opt_float(merged.get("last_r2")),
                    _opt_float(merged.get("last_predicted_co2")),
                    _opt_float(merged.get("last_eff_co2")),
                    merged.get("last_target_speed"),
                    str(merged.get("window_override_mode") or ""),
                    _to_utc_iso(merged["window_override_until"]) if merged.get("window_override_until") else None,
                    now_utc,
                ),
            )
            conn.commit()

    @staticmethod
    def _row_to_profile(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "profile_id": row["profile_id"],
            "profile_name": row["profile_name"] or "",
            "description": row["description"] or "",
            "auto_co2": _row_bool(row["auto_co2"]),
            "predictive_enabled": _row_bool(row["predictive_enabled"]),
            "yellow_ppm": _opt_float(row["yellow_ppm"]),
            "red_ppm": _opt_float(row["red_ppm"]),
            "black_ppm": _opt_float(row["black_ppm"]),
            "hysteresis_ppm": _opt_float(row["hysteresis_ppm"]),
            "window_minutes": _opt_int(row["window_minutes"]),
            "look_ahead_minutes": _opt_int(row["look_ahead_minutes"]),
            "min_r2": _opt_float(row["min_r2"]),
            "min_slope_ppm_h": _opt_float(row["min_slope_ppm_h"]),
            "min_hold_minutes": _opt_int(row["min_hold_minutes"]),
            "min_points": _opt_int(row["min_points"]),
            "ignore_negative_slope": _row_bool(row["ignore_negative_slope"]),
            "speed_green": row["speed_green"],
            "speed_yellow": row["speed_yellow"],
            "speed_red": row["speed_red"],
            "speed_black": row["speed_black"],
            "window_start": row["window_start"] or "",
            "window_end": row["window_end"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._get_conn().execute(
                "SELECT * FROM prana_room_profiles ORDER BY profile_name, profile_id"
            ).fetchall()
            return [self._row_to_profile(r) for r in rows]

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT * FROM prana_room_profiles WHERE profile_id = ?",
                (str(profile_id),),
            ).fetchone()
            return self._row_to_profile(row) if row is not None else None

    def upsert_profile(self, profile_id: str, data: dict[str, Any]) -> None:
        now_utc = _to_utc_iso()
        with self._lock:
            existing = self.get_profile(profile_id) or {}
            merged = {**existing, **data, "profile_id": str(profile_id)}
            created_at = merged.get("created_at") or now_utc
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO prana_room_profiles (
                    profile_id, profile_name, description, auto_co2, predictive_enabled,
                    yellow_ppm, red_ppm, black_ppm, hysteresis_ppm,
                    window_minutes, look_ahead_minutes, min_r2, min_slope_ppm_h,
                    min_hold_minutes, min_points, ignore_negative_slope,
                    speed_green, speed_yellow, speed_red, speed_black,
                    window_start, window_end, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                    profile_name = excluded.profile_name,
                    description = excluded.description,
                    auto_co2 = excluded.auto_co2,
                    predictive_enabled = excluded.predictive_enabled,
                    yellow_ppm = excluded.yellow_ppm,
                    red_ppm = excluded.red_ppm,
                    black_ppm = excluded.black_ppm,
                    hysteresis_ppm = excluded.hysteresis_ppm,
                    window_minutes = excluded.window_minutes,
                    look_ahead_minutes = excluded.look_ahead_minutes,
                    min_r2 = excluded.min_r2,
                    min_slope_ppm_h = excluded.min_slope_ppm_h,
                    min_hold_minutes = excluded.min_hold_minutes,
                    min_points = excluded.min_points,
                    ignore_negative_slope = excluded.ignore_negative_slope,
                    speed_green = excluded.speed_green,
                    speed_yellow = excluded.speed_yellow,
                    speed_red = excluded.speed_red,
                    speed_black = excluded.speed_black,
                    window_start = excluded.window_start,
                    window_end = excluded.window_end,
                    updated_at = excluded.updated_at
                """,
                (
                    str(profile_id),
                    str(merged.get("profile_name") or ""),
                    str(merged.get("description") or ""),
                    _opt_bool_int(merged.get("auto_co2")),
                    _opt_bool_int(merged.get("predictive_enabled")),
                    _opt_float(merged.get("yellow_ppm")),
                    _opt_float(merged.get("red_ppm")),
                    _opt_float(merged.get("black_ppm")),
                    _opt_float(merged.get("hysteresis_ppm")),
                    _opt_int(merged.get("window_minutes")),
                    _opt_int(merged.get("look_ahead_minutes")),
                    _opt_float(merged.get("min_r2")),
                    _opt_float(merged.get("min_slope_ppm_h")),
                    _opt_int(merged.get("min_hold_minutes")),
                    _opt_int(merged.get("min_points")),
                    _opt_bool_int(merged.get("ignore_negative_slope")),
                    merged.get("speed_green"),
                    merged.get("speed_yellow"),
                    merged.get("speed_red"),
                    merged.get("speed_black"),
                    str(merged.get("window_start") or ""),
                    str(merged.get("window_end") or ""),
                    created_at,
                    now_utc,
                ),
            )
            conn.commit()

    def delete_profile(self, profile_id: str) -> bool:
        with self._lock:
            conn = self._get_conn()
            cur = conn.execute("DELETE FROM prana_room_profiles WHERE profile_id = ?", (str(profile_id),))
            conn.commit()
            return cur.rowcount > 0

    def load_telemetry_bounds(self, device_id: str) -> tuple[datetime | None, datetime | None]:
        with self._lock:
            row = self._get_conn().execute(
                "SELECT MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM prana_telemetry_points WHERE device_id = ?",
                (str(device_id),),
            ).fetchone()
            if row is None:
                return None, None
            return parse_utc_dt(row["min_ts"]), parse_utc_dt(row["max_ts"])

    def load_recent_co2_points(
        self,
        device_id: str,
        window_minutes: int,
        min_ts: Any = None,
    ) -> list[tuple[datetime, float]]:
        now_utc = datetime.now(timezone.utc)
        cutoff_dt = now_utc - timedelta(minutes=max(5, int(window_minutes)))
        min_dt = parse_utc_dt(min_ts)
        if min_dt is not None and min_dt > cutoff_dt:
            cutoff_dt = min_dt
        cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            rows = self._get_conn().execute(
                """
                SELECT ts, co2_ppm FROM prana_telemetry_points
                WHERE device_id = ? AND ts >= ? AND co2_ppm IS NOT NULL
                ORDER BY ts ASC
                """,
                (str(device_id), cutoff_iso),
            ).fetchall()
        out: list[tuple[datetime, float]] = []
        for r in rows:
            dt = parse_utc_dt(r["ts"])
            val = _opt_float(r["co2_ppm"])
            if dt is not None and val is not None and val > 0:
                out.append((dt, val))
        return out

    def get_tz_name(self) -> str:
        val = str(self.get_setting("tz_name", TZ_NAME) or TZ_NAME).strip()
        return val if val in SUPPORTED_TIMEZONES else TZ_NAME

    def set_tz_name(self, tz_name: str) -> str:
        clean = str(tz_name or "").strip()
        if clean not in SUPPORTED_TIMEZONES:
            raise ValueError(f"Unsupported timezone: {clean}")
        self.set_setting("tz_name", clean)
        return clean

    def get_tz(self) -> tzinfo:
        return resolve_timezone(self.get_tz_name())

    def get_or_default_rule(self, device_id: str, device_name: str = "", ensure_row: bool = False) -> dict[str, Any]:
        existing = self.get_rule(device_id)
        base = default_regulation_rule(device_id, device_name=device_name)
        if existing is not None:
            merged = {k: (existing.get(k) if existing.get(k) is not None else v) for k, v in base.items()}
            if existing.get("auto_co2") is None:
                dev = self.get_device_state(device_id)
                if dev is not None and dev.get("auto_co2") is not None:
                    merged["auto_co2"] = bool(dev["auto_co2"])
            merged["window_start"] = str(existing.get("window_start") or "")
            merged["window_end"] = str(existing.get("window_end") or "")
            merged["profile_id"] = str(existing.get("profile_id") or "")
            merged["device_name"] = str(existing.get("device_name") or device_name or device_id)
            return merged
        dev = self.get_device_state(device_id)
        if dev is not None and dev.get("auto_co2") is not None:
            base["auto_co2"] = bool(dev["auto_co2"])
        if ensure_row:
            self.upsert_rule(device_id, base)
        return base

    def apply_room_profile(self, device_id: str, profile_id: str) -> dict[str, Any] | None:
        prof = self.get_profile(profile_id)
        if prof is None:
            return None
        dev = self.get_device_state(device_id)
        dev_name = str((dev or {}).get("device_name") or device_id)
        rule = self.get_or_default_rule(device_id, device_name=dev_name, ensure_row=False)
        for k in _RULE_PROFILE_KEYS:
            if prof.get(k) is not None:
                rule[k] = prof[k]
        rule["window_start"] = str(prof.get("window_start") or "")
        rule["window_end"] = str(prof.get("window_end") or "")
        rule["profile_id"] = str(profile_id)
        rule["device_name"] = dev_name
        self.upsert_rule(device_id, rule)
        if prof.get("auto_co2") is not None:
            self.upsert_device_state(device_id, {"auto_co2": bool(prof["auto_co2"])})
        return rule

    def save_room_profile_from_device(
        self,
        device_id: str,
        profile_name: str,
        description: str = "",
        profile_id: str = "",
    ) -> dict[str, Any]:
        dev = self.get_device_state(device_id)
        dev_name = str((dev or {}).get("device_name") or device_id)
        rule = self.get_or_default_rule(device_id, device_name=dev_name, ensure_row=False)
        slug = re.sub(r"[^a-z0-9_-]+", "_", str(profile_name or "").strip().lower()).strip("_")
        pid = str(profile_id or slug or f"prof_{int(datetime.now(timezone.utc).timestamp())}")
        payload = {
            "profile_id": pid,
            "profile_name": str(profile_name or pid).strip(),
            "description": str(description or "").strip(),
            **{k: rule.get(k) for k in _RULE_PROFILE_KEYS},
            "window_start": str(rule.get("window_start") or ""),
            "window_end": str(rule.get("window_end") or ""),
        }
        self.upsert_profile(pid, payload)
        rule["profile_id"] = pid
        self.upsert_rule(device_id, rule)
        return self.get_profile(pid) or payload


_RULE_PROFILE_KEYS = (
    "auto_co2",
    "predictive_enabled",
    "yellow_ppm",
    "red_ppm",
    "black_ppm",
    "hysteresis_ppm",
    "window_minutes",
    "look_ahead_minutes",
    "min_r2",
    "min_slope_ppm_h",
    "min_hold_minutes",
    "min_points",
    "ignore_negative_slope",
    "speed_green",
    "speed_yellow",
    "speed_red",
    "speed_black",
    "window_start",
    "window_end",
)


def default_regulation_rule(device_id: str, device_name: str = "") -> dict[str, Any]:
    return {
        "device_id": str(device_id),
        "device_name": str(device_name or device_id),
        "profile_id": "",
        "auto_co2": True,
        "predictive_enabled": bool(CO2_PREDICTIVE_ENABLED),
        "yellow_ppm": float(CO2_YELLOW_PPM),
        "red_ppm": float(CO2_RED_PPM),
        "black_ppm": float(CO2_BLACK_PPM),
        "hysteresis_ppm": float(CO2_HYSTERESIS_PPM),
        "window_minutes": int(CO2_WINDOW_MINUTES),
        "look_ahead_minutes": int(CO2_LOOK_AHEAD_MINUTES),
        "min_r2": float(CO2_MIN_R2),
        "min_slope_ppm_h": float(CO2_MIN_SLOPE_PPM_H),
        "min_hold_minutes": int(CO2_MIN_HOLD_MINUTES),
        "min_points": int(CO2_MIN_POINTS),
        "ignore_negative_slope": bool(CO2_IGNORE_NEGATIVE_SLOPE),
        "speed_green": str(AUTO_SPEED_GREEN),
        "speed_yellow": str(AUTO_SPEED_YELLOW),
        "speed_red": str(AUTO_SPEED_RED),
        "speed_black": str(AUTO_SPEED_BLACK),
        "window_start": "",
        "window_end": "",
    }


def compute_next_window_boundary_utc(
    now_local: datetime,
    window_start: str,
    window_end: str,
    target_boundary: str = "end",
) -> datetime | None:
    hhmm = normalize_hhmm(window_end if target_boundary == "end" else window_start)
    parsed = parse_hhmm_tuple(hhmm)
    if parsed is None:
        return None
    hh, mm = parsed
    cand = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand <= now_local:
        cand += timedelta(days=1)
    return cand.astimezone(timezone.utc)


def resolve_effective_window(
    now_local: datetime,
    window_start: str,
    window_end: str,
    lh_state: dict[str, Any] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    s_norm = normalize_hhmm(window_start)
    e_norm = normalize_hhmm(window_end)
    s_parsed = parse_hhmm_tuple(s_norm)
    e_parsed = parse_hhmm_tuple(e_norm)
    if s_parsed is None or e_parsed is None or s_parsed == e_parsed:
        schedule_in_window = True
    else:
        sm = s_parsed[0] * 60 + s_parsed[1]
        em = e_parsed[0] * 60 + e_parsed[1]
        cm = now_local.hour * 60 + now_local.minute
        schedule_in_window = (sm <= cm < em) if sm < em else (cm >= sm or cm < em)

    cur_utc = now_utc or now_local.astimezone(timezone.utc)
    lh = lh_state if isinstance(lh_state, dict) else {}
    mode = str(lh.get("window_override_mode") or "").strip().lower()
    until_dt = parse_utc_dt(lh.get("window_override_until"))
    override_active = False
    override_expired = False

    if mode in ("force_in", "force_out"):
        if until_dt is not None and cur_utc >= until_dt:
            override_expired = True
            mode = ""
        else:
            override_active = True

    if override_active and mode == "force_in":
        in_window = True
    elif override_active and mode == "force_out":
        in_window = False
    else:
        in_window = schedule_in_window

    has_window = s_parsed is not None and e_parsed is not None and s_parsed != e_parsed
    return {
        "has_window": has_window,
        "in_window": in_window,
        "schedule_in_window": schedule_in_window,
        "override_active": override_active,
        "override_mode": mode if override_active else "",
        "override_until": until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if (override_active and until_dt) else None,
        "override_expired": override_expired,
    }


_RULE_FIELD_LABELS: dict[str, str] = {
    "auto_co2": "Авто CO₂",
    "predictive_enabled": "Предиктор OLS",
    "yellow_ppm": "Жёлтый порог CO₂",
    "red_ppm": "Красный порог CO₂",
    "black_ppm": "Чёрный порог CO₂",
    "hysteresis_ppm": "Гистерезис CO₂",
    "window_minutes": "Окно OLS (мин)",
    "look_ahead_minutes": "Горизонт прогноза (мин)",
    "min_r2": "Мин. R²",
    "min_slope_ppm_h": "Мин. наклон (ppm/ч)",
    "min_hold_minutes": "Мин. удержание (мин)",
    "min_points": "Мин. точек OLS",
    "ignore_negative_slope": "Игнорировать спад",
    "speed_green": "Скорость (зелёная)",
    "speed_yellow": "Скорость (жёлтая)",
    "speed_red": "Скорость (красная)",
    "speed_black": "Скорость (чёрная)",
    "window_start": "Начало окна",
    "window_end": "Конец окна",
}


def _fmt_rule_diff_val(key: str, val: Any) -> str:
    if key in ("auto_co2", "predictive_enabled", "ignore_negative_slope"):
        return "вкл" if bool(val) else "выкл"
    if key in ("window_start", "window_end", "speed_green", "speed_yellow", "speed_red", "speed_black"):
        return str(val or "").strip() or "—"
    if val is None:
        return "—"
    try:
        num = float(val)
        if key == "min_r2":
            return f"{num:.2f}"
        if key == "min_slope_ppm_h":
            return f"{num:.1f}"
        return str(int(round(num))) if num.is_integer() else f"{num:.2f}"
    except (TypeError, ValueError):
        return str(val)


def diff_prana_rule_from_profile(rule: dict[str, Any], prof: dict[str, Any]) -> list[dict[str, str]]:
    diffs: list[dict[str, str]] = []
    for k in _RULE_PROFILE_KEYS:
        rv = rule.get(k)
        pv = prof.get(k)
        if k in ("auto_co2", "black_ppm", "speed_black") and pv is None:
            continue
        changed = False
        if k in ("window_start", "window_end", "speed_green", "speed_yellow", "speed_red", "speed_black"):
            changed = str(rv or "").strip() != str(pv or "").strip()
        elif k in ("auto_co2", "predictive_enabled", "ignore_negative_slope"):
            changed = bool(rv) != bool(pv)
        else:
            try:
                changed = abs(float(rv) - float(pv)) > 1e-6
            except (TypeError, ValueError):
                changed = rv != pv
        if changed:
            diffs.append({
                "field": k,
                "label": _RULE_FIELD_LABELS.get(k, k),
                "old": _fmt_rule_diff_val(k, pv),
                "new": _fmt_rule_diff_val(k, rv),
            })
    return diffs


def is_prana_rule_matching_profile(rule: dict[str, Any], prof: dict[str, Any]) -> bool:
    return len(diff_prana_rule_from_profile(rule, prof)) == 0


def device_row_to_ui_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["device_id"],
        "name": row.get("device_name") or row["device_id"],
        "prana_ha_device_id": row.get("prana_ha_device_id") or "",
        "prana_ha_device_name": row.get("prana_ha_device_name") or "",
        "sensor_ha_device_id": row.get("sensor_ha_device_id") or "",
        "sensor_ha_device_name": row.get("sensor_ha_device_name") or "",
        "entity_mapping": row.get("entity_mapping") or {},
        "co2_source": "ha" if row.get("sensor_ha_device_id") or (row.get("entity_mapping") or {}).get("co2_sensor") else "none",
        "auto_co2": True if row.get("auto_co2") is None else bool(row.get("auto_co2")),
        "vacation_mode": bool(row.get("vacation_mode", False)),
        "updated_at": row.get("updated_at"),
        "state": {
            "is_on": bool(row.get("is_on", False)),
            "speed": row.get("speed") or "quiet",
            "mini_heater": bool(row.get("mini_heater", False)),
            "defrost": bool(row.get("defrost", False)),
            "last_command_at": row.get("last_command_at"),
        },
        "last_sensor": {
            "co2_ppm": row.get("co2_ppm"),
            "co2_level": row.get("co2_level"),
            "temperature": row.get("temperature"),
            "humidity": row.get("humidity"),
            "updated_at": row.get("updated_at"),
        },
    }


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

# BUILD_END: bld-20261219T0305Z-e6f7a8b9 | src/local_storage.py | store auto_co2 in rules and room profiles with migration
