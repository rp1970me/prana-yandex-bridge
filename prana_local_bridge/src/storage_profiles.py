# FILE_BUILD: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/storage_profiles.py
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from storage_helpers import (
    _RULE_PROFILE_KEYS,
    _opt_bool_int,
    _opt_float,
    _opt_int,
    _parse_ndjson_or_json_rows,
    _row_bool,
    _to_utc_iso,
    build_prana_profile_description,
    default_regulation_rule,
)


class _ProfilesRulesMixin:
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
            "manual_run": bool(row["manual_run"]) if ("manual_run" in row.keys() and row["manual_run"] is not None) else False,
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
                    window_start, window_end, manual_run, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    manual_run = excluded.manual_run,
                    updated_at = excluded.updated_at
                """,
                (
                    str(device_id),
                    str(merged.get("device_name") or ""),
                    (str(merged.get("profile_id") or "").strip() or None),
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
                    1 if bool(merged.get("manual_run", False)) else 0,
                    now_utc,
                ),
            )
            conn.commit()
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
                "pending_window_off": bool(row["pending_window_off"]) if "pending_window_off" in row.keys() and row["pending_window_off"] is not None else False,
                "device_unavailable_since": row["device_unavailable_since"] if "device_unavailable_since" in row.keys() else None,
                "window_end_reached_at": row["window_end_reached_at"] if "window_end_reached_at" in row.keys() else None,
                "window_exit_handled_at": row["window_exit_handled_at"] if "window_exit_handled_at" in row.keys() else None,
                "window_exit_status": (row["window_exit_status"] or "") if "window_exit_status" in row.keys() else "",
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
                    pending_window_off, device_unavailable_since,
                    window_end_reached_at, window_exit_handled_at, window_exit_status, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    pending_window_off = excluded.pending_window_off,
                    device_unavailable_since = excluded.device_unavailable_since,
                    window_end_reached_at = excluded.window_end_reached_at,
                    window_exit_handled_at = excluded.window_exit_handled_at,
                    window_exit_status = excluded.window_exit_status,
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
                    1 if merged.get("pending_window_off") else 0,
                    _to_utc_iso(merged["device_unavailable_since"]) if merged.get("device_unavailable_since") else None,
                    _to_utc_iso(merged["window_end_reached_at"]) if merged.get("window_end_reached_at") else None,
                    _to_utc_iso(merged["window_exit_handled_at"]) if merged.get("window_exit_handled_at") else None,
                    str(merged.get("window_exit_status") or ""),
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
            "manual_run": bool(row["manual_run"]) if ("manual_run" in row.keys() and row["manual_run"] is not None) else False,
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
                    window_start, window_end, manual_run, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    manual_run = excluded.manual_run,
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
                    1 if bool(merged.get("manual_run", False)) else 0,
                    created_at,
                    now_utc,
                ),
            )
            conn.commit()
    def find_profile_by_name(self, profile_name: str, *, exclude_id: str = "") -> dict[str, Any] | None:
        clean_name = str(profile_name or "").strip().lower()
        excl = str(exclude_id or "").strip()
        if not clean_name:
            return None
        for p in self.list_profiles():
            pid = str(p.get("profile_id") or "").strip()
            if excl and pid == excl:
                continue
            if str(p.get("profile_name") or "").strip().lower() == clean_name:
                return p
        return None

    def list_profile_usage(self, profile_id: str) -> list[str]:
        pid = str(profile_id or "").strip()
        if not pid:
            return []
        with self._lock:
            rows = self._get_conn().execute(
                "SELECT device_id, device_name FROM prana_co2_regulation_rules WHERE profile_id = ? ORDER BY device_name, device_id",
                (pid,),
            ).fetchall()
            return [str(r["device_name"] or r["device_id"]) for r in rows]

    def get_all_profile_usages(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        with self._lock:
            rows = self._get_conn().execute(
                "SELECT profile_id, device_id, device_name FROM prana_co2_regulation_rules WHERE profile_id IS NOT NULL AND profile_id != '' ORDER BY device_name, device_id"
            ).fetchall()
            for r in rows:
                pid = str(r["profile_id"] or "").strip()
                if pid:
                    out.setdefault(pid, []).append(str(r["device_name"] or r["device_id"]))
        return out

    def rename_room_profile(self, profile_id: str, new_name: str) -> bool:
        pid = str(profile_id or "").strip()
        clean_name = str(new_name or "").strip()
        if not pid or not clean_name:
            return False
        if self.find_profile_by_name(clean_name, exclude_id=pid) is not None:
            return False
        now_iso = _to_utc_iso()
        with self._lock:
            conn = self._get_conn()
            cur = conn.execute(
                "UPDATE prana_room_profiles SET profile_name = ?, updated_at = ? WHERE profile_id = ?",
                (clean_name, now_iso, pid),
            )
            conn.commit()
            return cur.rowcount > 0

    def update_room_profile_description(self, profile_id: str, description: str) -> bool:
        pid = str(profile_id or "").strip()
        if not pid:
            return False
        now_iso = _to_utc_iso()
        with self._lock:
            conn = self._get_conn()
            cur = conn.execute(
                "UPDATE prana_room_profiles SET description = ?, updated_at = ? WHERE profile_id = ?",
                (str(description or "").strip(), now_iso, pid),
            )
            conn.commit()
            return cur.rowcount > 0

    def delete_profile_with_report(self, profile_id: str) -> tuple[bool, list[str]]:
        pid = str(profile_id or "").strip()
        if not pid:
            return False, []
        now_iso = _to_utc_iso()
        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT device_id, device_name FROM prana_co2_regulation_rules WHERE profile_id = ? ORDER BY device_name, device_id",
                (pid,),
            ).fetchall()
            detached = [str(r["device_name"] or r["device_id"]) for r in rows]
            cur = conn.execute("DELETE FROM prana_room_profiles WHERE profile_id = ?", (pid,))
            conn.execute(
                "UPDATE prana_co2_regulation_rules SET profile_id = '', updated_at = ? WHERE profile_id = ?",
                (now_iso, pid),
            )
            conn.commit()
            return cur.rowcount > 0, detached

    def delete_profile(self, profile_id: str) -> bool:
        deleted, _ = self.delete_profile_with_report(profile_id)
        return deleted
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
            "description": (str(description or "").strip() or build_prana_profile_description(rule))[:400],
            **{k: rule.get(k) for k in _RULE_PROFILE_KEYS},
            "window_start": str(rule.get("window_start") or ""),
            "window_end": str(rule.get("window_end") or ""),
        }
        self.upsert_profile(pid, payload)
        rule["profile_id"] = pid
        self.upsert_rule(device_id, rule)
        return self.get_profile(pid) or payload
    def export_room_profiles_backup(self) -> str:
        profiles = self.list_profiles()
        return json.dumps(
            {"schema": "prana-profiles-v1", "exported_at": _to_utc_iso(), "profiles": profiles},
            ensure_ascii=False,
            indent=2,
        )

    def restore_room_profiles(self, raw_text: str) -> int:
        s = str(raw_text or "").strip()
        if not s:
            return 0
        rows: list[dict[str, Any]] = []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, dict) and isinstance(parsed.get("profiles"), list):
                rows = [x for x in parsed["profiles"] if isinstance(x, dict)]
            elif isinstance(parsed, list):
                rows = [x for x in parsed if isinstance(x, dict)]
            elif isinstance(parsed, dict):
                rows = [parsed]
        except (json.JSONDecodeError, TypeError, ValueError):
            rows = _parse_ndjson_or_json_rows(s)

        existing = self.list_profiles()
        existing_ids = {str(p.get("profile_id") or "").strip() for p in existing}
        existing_names = {str(p.get("profile_name") or "").strip() for p in existing}

        count = 0
        skip_keys = {"user_id", "created_at", "updated_at", "device_id"}
        for r in rows:
            pid = str(r.get("profile_id") or "").strip() or str(uuid.uuid4())
            if pid in existing_ids:
                pid = str(uuid.uuid4())
            pname = str(r.get("profile_name") or pid).strip()
            if pname in existing_names:
                pname = f"{pname} ({pid})"
            payload = {k: v for k, v in r.items() if k not in skip_keys}
            payload["profile_id"] = pid
            payload["profile_name"] = pname
            self.upsert_profile(pid, payload)
            existing_ids.add(pid)
            existing_names.add(pname)
            count += 1
        self._append_log("prana_profiles_restored", {"count": count, "mode": "append"}, level="info")
        return count

    def export_all_settings_backup(self) -> str:
        with self._lock:
            conn = self._get_conn()
            local_settings = {
                str(r["key"]): str(r["value"] or "")
                for r in conn.execute("SELECT key, value FROM local_settings ORDER BY key").fetchall()
            }
            devices = [dict(r) for r in conn.execute("SELECT * FROM prana_device_states ORDER BY device_id").fetchall()]
            room_profiles = [dict(r) for r in conn.execute("SELECT * FROM prana_room_profiles ORDER BY profile_name, profile_id").fetchall()]
            regulation_rules = [dict(r) for r in conn.execute("SELECT * FROM prana_co2_regulation_rules ORDER BY device_id").fetchall()]
        return json.dumps(
            {
                "schema": "prana-settings-v1",
                "exported_at": _to_utc_iso(),
                "local_settings": local_settings,
                "devices": devices,
                "room_profiles": room_profiles,
                "regulation_rules": regulation_rules,
            },
            ensure_ascii=False,
            indent=2,
        )

    def _bulk_restore_table_locked(
        self,
        conn: sqlite3.Connection,
        table: str,
        items: list[dict[str, Any]],
        now_iso: str,
    ) -> None:
        cols = [str(c[1]) for c in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        if not cols:
            return
        for item in items:
            row_map = {c: item[c] for c in cols if c in item}
            if "updated_at" in cols and not row_map.get("updated_at"):
                row_map["updated_at"] = now_iso
            if not row_map:
                continue
            use_cols = list(row_map.keys())
            cols_sql = ", ".join(use_cols)
            ph_sql = ", ".join("?" for _ in use_cols)
            conn.execute(
                f"INSERT OR REPLACE INTO {table} ({cols_sql}) VALUES ({ph_sql})",
                tuple(row_map[c] for c in use_cols),
            )

    def import_all_settings_backup(self, raw_text: str, *, preserve_instance_name: bool = True) -> dict[str, int]:
        s = str(raw_text or "").strip()
        if not s:
            raise ValueError("Файл настроек пуст.")
        try:
            parsed = json.loads(s)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректный JSON в файле настроек: {exc}") from exc
        if not isinstance(parsed, dict) or parsed.get("schema") != "prana-settings-v1":
            raise ValueError("Неверный формат файла настроек (ожидается schema: prana-settings-v1).")

        local_settings = parsed.get("local_settings") if isinstance(parsed.get("local_settings"), dict) else {}
        devices = [d for d in (parsed.get("devices") or []) if isinstance(d, dict) and str(d.get("device_id") or "").strip()]
        profiles = [p for p in (parsed.get("room_profiles") or []) if isinstance(p, dict) and str(p.get("profile_id") or "").strip()]
        rules = [r for r in (parsed.get("regulation_rules") or []) if isinstance(r, dict) and str(r.get("device_id") or "").strip()]

        dev_ids_seen: set[str] = set()
        for d in devices:
            did = str(d.get("device_id") or "").strip()
            if did in dev_ids_seen:
                raise ValueError(f"Дублирующийся device_id в резервной копии: «{did}».")
            dev_ids_seen.add(did)

        prof_ids_seen: set[str] = set()
        for p in profiles:
            pid = str(p.get("profile_id") or "").strip()
            if pid in prof_ids_seen:
                raise ValueError(f"Дублирующийся profile_id в резервной копии: «{pid}».")
            prof_ids_seen.add(pid)

        for r in rules:
            r_did = str(r.get("device_id") or "").strip()
            if r_did not in dev_ids_seen:
                raise ValueError(f"Правило ссылается на отсутствующее устройство «{r_did}».")
            r_pid = str(r.get("profile_id") or "").strip()
            if r_pid and r_pid not in prof_ids_seen:
                raise ValueError(f"Правило устройства «{r_did}» ссылается на отсутствующий профиль «{r_pid}».")
            if not r_pid:
                r["profile_id"] = None

        now_iso = _to_utc_iso()
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute("DELETE FROM prana_co2_regulation_rules")
                conn.execute("DELETE FROM prana_device_states")
                conn.execute("DELETE FROM prana_room_profiles")

                for k, v in local_settings.items():
                    key_s = str(k or "").strip()
                    if not key_s:
                        continue
                    if preserve_instance_name and key_s == "instance_name":
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO local_settings(key, value, updated_at) VALUES (?, ?, ?)",
                        (key_s, "" if v is None else str(v), now_iso),
                    )

                self._bulk_restore_table_locked(conn, "prana_device_states", devices, now_iso)
                self._bulk_restore_table_locked(conn, "prana_room_profiles", profiles, now_iso)
                self._bulk_restore_table_locked(conn, "prana_co2_regulation_rules", rules, now_iso)

                valid_dids = [str(d.get("device_id") or "").strip() for d in devices if str(d.get("device_id") or "").strip()]
                if valid_dids:
                    ph = ",".join("?" for _ in valid_dids)
                    conn.execute(f"DELETE FROM prana_telemetry_points WHERE device_id NOT IN ({ph})", tuple(valid_dids))
                    conn.execute(f"DELETE FROM prana_co2_lookahead_state WHERE device_id NOT IN ({ph})", tuple(valid_dids))
                else:
                    conn.execute("DELETE FROM prana_telemetry_points")
                    conn.execute("DELETE FROM prana_co2_lookahead_state")

        return {
            "devices": len(devices),
            "profiles": len(profiles),
            "rules": len(rules),
        }

# BUILD_END: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/storage_profiles.py | persist window_end_reached_at, window_exit_handled_at, window_exit_status in lookahead state
