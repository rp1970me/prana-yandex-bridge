# FILE_BUILD: bld-20261218T1115Z-1a2b3c4d | src/local_storage.py
import math
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from utils import parse_utc_dt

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
                    predictive_enabled INTEGER,
                    yellow_ppm REAL,
                    red_ppm REAL,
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
                    predictive_enabled INTEGER,
                    yellow_ppm REAL,
                    red_ppm REAL,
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
                    window_start TEXT,
                    window_end TEXT,
                    created_at TEXT,
                    updated_at TEXT
                );
                """
            )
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
        return {
            "device_id": row["device_id"],
            "device_name": row["device_name"] or "",
            "prana_ha_device_id": row["prana_ha_device_id"] or "",
            "prana_ha_device_name": row["prana_ha_device_name"] or "",
            "sensor_ha_device_id": row["sensor_ha_device_id"] or "",
            "sensor_ha_device_name": row["sensor_ha_device_name"] or "",
            "auto_co2": _row_bool(row["auto_co2"]),
            "vacation_mode": _row_bool(row["vacation_mode"]),
            "mini_heater": _row_bool(row["mini_heater"]),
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
            conn.execute(
                """
                INSERT INTO prana_device_states (
                    device_id, device_name,
                    prana_ha_device_id, prana_ha_device_name,
                    sensor_ha_device_id, sensor_ha_device_name,
                    auto_co2, vacation_mode, mini_heater, is_on, speed,
                    co2_ppm, co2_level, temperature, humidity,
                    last_command_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            "predictive_enabled": _row_bool(row["predictive_enabled"]),
            "yellow_ppm": _opt_float(row["yellow_ppm"]),
            "red_ppm": _opt_float(row["red_ppm"]),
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
                    device_id, device_name, profile_id, predictive_enabled,
                    yellow_ppm, red_ppm, hysteresis_ppm,
                    window_minutes, look_ahead_minutes, min_r2, min_slope_ppm_h,
                    min_hold_minutes, min_points, ignore_negative_slope,
                    speed_green, speed_yellow, speed_red,
                    window_start, window_end, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    device_name = excluded.device_name,
                    profile_id = excluded.profile_id,
                    predictive_enabled = excluded.predictive_enabled,
                    yellow_ppm = excluded.yellow_ppm,
                    red_ppm = excluded.red_ppm,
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
                    window_start = excluded.window_start,
                    window_end = excluded.window_end,
                    updated_at = excluded.updated_at
                """,
                (
                    str(device_id),
                    str(merged.get("device_name") or ""),
                    str(merged.get("profile_id") or ""),
                    _opt_bool_int(merged.get("predictive_enabled")),
                    _opt_float(merged.get("yellow_ppm")),
                    _opt_float(merged.get("red_ppm")),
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
            "predictive_enabled": _row_bool(row["predictive_enabled"]),
            "yellow_ppm": _opt_float(row["yellow_ppm"]),
            "red_ppm": _opt_float(row["red_ppm"]),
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
                    profile_id, profile_name, description, predictive_enabled,
                    yellow_ppm, red_ppm, hysteresis_ppm,
                    window_minutes, look_ahead_minutes, min_r2, min_slope_ppm_h,
                    min_hold_minutes, min_points, ignore_negative_slope,
                    speed_green, speed_yellow, speed_red,
                    window_start, window_end, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                    profile_name = excluded.profile_name,
                    description = excluded.description,
                    predictive_enabled = excluded.predictive_enabled,
                    yellow_ppm = excluded.yellow_ppm,
                    red_ppm = excluded.red_ppm,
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
                    window_start = excluded.window_start,
                    window_end = excluded.window_end,
                    updated_at = excluded.updated_at
                """,
                (
                    str(profile_id),
                    str(merged.get("profile_name") or ""),
                    str(merged.get("description") or ""),
                    _opt_bool_int(merged.get("predictive_enabled")),
                    _opt_float(merged.get("yellow_ppm")),
                    _opt_float(merged.get("red_ppm")),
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
# BUILD_END: bld-20261218T1115Z-1a2b3c4d | src/local_storage.py | add thread-safe SQLite WAL StateStore for local branch
