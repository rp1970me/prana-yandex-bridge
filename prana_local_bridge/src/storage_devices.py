# FILE_BUILD: bld-20261222T1200Z-3c7d9e1a | src/storage_devices.py
import json
import sqlite3
from datetime import tzinfo
from typing import Any

from config import SUPPORTED_TIMEZONES, TZ_NAME, resolve_timezone
from storage_helpers import _opt_bool_int, _opt_float, _row_bool, _to_utc_iso


class _DevicesMixin:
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
    def is_onboarding_dismissed(self) -> bool:
        return str(self.get_setting("onboarding_dismissed") or "").strip() == "1"

    def set_onboarding_dismissed(self, dismissed: bool = True) -> None:
        self.set_setting("onboarding_dismissed", "1" if dismissed else "0")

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

# BUILD_END: bld-20261222T1200Z-3c7d9e1a | src/storage_devices.py | add onboarding_dismissed setting helpers
