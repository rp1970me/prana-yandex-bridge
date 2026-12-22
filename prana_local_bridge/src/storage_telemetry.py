# FILE_BUILD: bld-20261222T1140Z-9a2e4c1d | prana_local_bridge/src/storage_telemetry.py
from datetime import datetime, timedelta, timezone
from typing import Any

from storage_helpers import _opt_bool_int, _opt_float, _row_bool, _to_utc_iso
from utils import parse_utc_dt


class _TelemetryMixin:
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

# BUILD_END: bld-20261222T1140Z-9a2e4c1d | prana_local_bridge/src/storage_telemetry.py | extract telemetry history methods
