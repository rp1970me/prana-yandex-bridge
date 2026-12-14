# FILE_BUILD: bld-20261214T0915Z-a3e1c901 | src/telemetry_trigger.py
from datetime import datetime, timezone
from typing import Any

from config import DEBUG_MODE, PRANA_EMAIL, PRANA_PASSWORD, TELEMETRY_COOLDOWN_SEC, TZ
from sensors import (
    compute_co2_level,
    fetch_prana_telemetry,
    parse_prana_full_telemetry,
)
from storage import (
    append_log,
    list_all_user_configs,
    load_lookahead_state,
    save_applied_state,
    save_lookahead_state,
    save_sensor_state,
)


def _parse_dt(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        dt = raw
    else:
        s = str(raw).strip()
        if not s:
            return None
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
        except Exception:
            try:
                num = float(s)
                if num > 1e11:
                    num /= 1000.0
                dt = datetime.fromtimestamp(num, tz=timezone.utc)
            except Exception:
                return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(timezone.utc)


def _in_command_cooldown(device_cfg: dict[str, Any]) -> bool:
    last_cmd_dt = _parse_dt(device_cfg.get("last_command_at"))
    if last_cmd_dt is None or TELEMETRY_COOLDOWN_SEC <= 0:
        return False
    now_utc = datetime.now(timezone.utc)
    elapsed = (now_utc - last_cmd_dt).total_seconds()
    return 0 <= elapsed < TELEMETRY_COOLDOWN_SEC


def _extract_latest_telemetry_ts(telemetry: dict[str, Any]) -> datetime | None:
    latest: datetime | None = None
    if not isinstance(telemetry, dict):
        return None
    for series in telemetry.values():
        if not isinstance(series, list):
            continue
        for item in series:
            if not isinstance(item, dict):
                continue
            ts_dt = _parse_dt(item.get("ts"))
            if ts_dt is not None and (latest is None or ts_dt > latest):
                latest = ts_dt
    return latest


def _has_telemetry_after_last_command(device_cfg: dict[str, Any], telemetry: dict[str, Any]) -> bool:
    last_cmd_dt = _parse_dt(device_cfg.get("last_command_at"))
    if last_cmd_dt is None:
        return True
    latest_ts = _extract_latest_telemetry_ts(telemetry)
    if latest_ts is None:
        return False
    return latest_ts > last_cmd_dt


def _collect_reconcile_patches(
    device_cfg: dict[str, Any],
    parsed: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
    state = dict(device_cfg.get("state") or {})
    prev_sensor = dict(device_cfg.get("last_sensor") or {})
    co2_source = str(device_cfg.get("co2_source") or "none").lower()

    state_patch: dict[str, Any] = {}
    forced_changes: dict[str, dict[str, Any]] = {}

    for key in ("is_on", "mini_heater", "defrost"):
        actual_val = parsed.get(key)
        if actual_val is None:
            continue
        stored_val = state.get(key)
        if stored_val is None or bool(stored_val) != bool(actual_val):
            state_patch[key] = bool(actual_val)
            forced_changes[key] = {"old": stored_val, "new": bool(actual_val)}

    actual_is_on = parsed.get("is_on")
    effective_on = bool(actual_is_on) if actual_is_on is not None else bool(state.get("is_on", False))
    actual_speed = parsed.get("speed")
    if effective_on and actual_speed is not None:
        stored_speed = state.get("speed")
        if stored_speed != actual_speed:
            state_patch["speed"] = actual_speed
            forced_changes["speed"] = {"old": stored_speed, "new": actual_speed}

    for motor_key in ("supply", "exhaust"):
        actual_motor = parsed.get(motor_key)
        if actual_motor is not None and state.get(motor_key) != actual_motor:
            state_patch[motor_key] = actual_motor

    sensor_patch: dict[str, Any] = {}
    if co2_source == "internal":
        for s_key in ("co2_ppm", "temperature", "humidity"):
            actual_s = parsed.get(s_key)
            if actual_s is None or (s_key == "co2_ppm" and float(actual_s) <= 0):
                continue
            stored_s = prev_sensor.get(s_key)
            if stored_s != actual_s:
                sensor_patch[s_key] = actual_s
                forced_changes[s_key] = {"old": stored_s, "new": actual_s}

        if "co2_ppm" in sensor_patch:
            new_level = compute_co2_level(sensor_patch["co2_ppm"], prev_level=prev_sensor.get("co2_level"))
            if new_level is not None and new_level != prev_sensor.get("co2_level"):
                sensor_patch["co2_level"] = new_level
                forced_changes["co2_level"] = {"old": prev_sensor.get("co2_level"), "new": new_level}

    return state_patch, sensor_patch, forced_changes


def reconcile_device_state(
    user_id: str,
    device_cfg: dict[str, Any],
    parsed: dict[str, Any],
) -> bool:
    dev_id = str(device_cfg.get("id") or "")
    prev_sensor = dict(device_cfg.get("last_sensor") or {})
    state_patch, sensor_patch, forced_changes = _collect_reconcile_patches(device_cfg, parsed)

    if state_patch:
        save_applied_state(user_id, dev_id, state_patch, mark_command=False)

    if sensor_patch:
        merged_sensor = {
            "co2_ppm": sensor_patch.get("co2_ppm", prev_sensor.get("co2_ppm")),
            "co2_level": sensor_patch.get("co2_level", prev_sensor.get("co2_level")),
            "temperature": sensor_patch.get("temperature", prev_sensor.get("temperature")),
            "humidity": sensor_patch.get("humidity", prev_sensor.get("humidity")),
        }
        save_sensor_state(user_id, dev_id, merged_sensor)

    if not forced_changes:
        return False

    append_log(
        user_id,
        "telemetry_forced_sync",
        {
            "device_id": dev_id,
            "changes": forced_changes,
            "state_patch": state_patch,
            "sensor_patch": sensor_patch,
        },
    )
    if "speed" in forced_changes or "is_on" in forced_changes:
        lh_state = load_lookahead_state(user_id, dev_id)
        prev_hold = lh_state.get("hold_until")
        prev_reset = lh_state.get("window_reset_at")
        save_lookahead_state(
            user_id,
            dev_id,
            {
                **lh_state,
                "hold_until": None,
                "window_reset_at": None,
                "last_target_speed": state_patch.get("speed", lh_state.get("last_target_speed")),
            },
        )
        append_log(
            user_id,
            "predictive_state_reset_on_sync",
            {
                "device_id": dev_id,
                "forced_changes": {k: v for k, v in forced_changes.items() if k in ("speed", "is_on")},
                "prev_hold_until": prev_hold,
                "prev_window_reset_at": prev_reset,
            },
            level="warn",
        )
    return True


def run_telemetry_poll_trigger() -> dict[str, Any]:
    if DEBUG_MODE:
        append_log("system", "telemetry_trigger_started", {}, level="debug")

    checked = 0
    reconciled = 0
    skipped_off = 0
    skipped_cooldown = 0
    skipped_no_creds = 0
    skipped_stale_telemetry = 0

    for user_id, cfg in list_all_user_configs():
        email = str(cfg.get("email") or PRANA_EMAIL).strip()
        password = str(cfg.get("password") or PRANA_PASSWORD)

        for dev in cfg.get("devices", []):
            if not isinstance(dev, dict):
                continue
            dev_id = str(dev.get("id") or "")
            if not dev_id:
                continue

            if not email or not password:
                skipped_no_creds += 1
                if DEBUG_MODE:
                    append_log(user_id, "telemetry_poll_skipped_no_creds", {"device_id": dev_id}, level="debug")
                continue

            state = dict(dev.get("state") or {})
            if not bool(state.get("is_on", False)):
                skipped_off += 1
                if DEBUG_MODE:
                    append_log(user_id, "telemetry_poll_skipped_off", {"device_id": dev_id}, level="debug")
                continue

            if _in_command_cooldown(dev):
                skipped_cooldown += 1
                if DEBUG_MODE:
                    append_log(user_id, "telemetry_poll_skipped_cooldown", {"device_id": dev_id}, level="debug")
                continue

            telemetry = fetch_prana_telemetry(email, password, dev_id)
            if not telemetry:
                append_log(user_id, "telemetry_poll_empty_or_error", {"device_id": dev_id}, level="warn")
                continue

            checked += 1
            if DEBUG_MODE:
                append_log(
                    user_id,
                    "telemetry_raw_keys",
                    {"device_id": dev_id, "keys": sorted(str(k) for k in telemetry.keys())},
                    level="debug",
                )

            if not _has_telemetry_after_last_command(dev, telemetry):
                skipped_stale_telemetry += 1
                if DEBUG_MODE:
                    latest_ts = _extract_latest_telemetry_ts(telemetry)
                    append_log(
                        user_id,
                        "telemetry_poll_skipped_stale_command",
                        {
                            "device_id": dev_id,
                            "last_command_at": dev.get("last_command_at"),
                            "latest_telemetry_ts": latest_ts.isoformat() if latest_ts else None,
                        },
                        level="debug",
                    )
                continue

            parsed = parse_prana_full_telemetry(telemetry)
            if reconcile_device_state(user_id, dev, parsed):
                reconciled += 1

    return {
        "status": "ok",
        "checked": checked,
        "reconciled": reconciled,
        "skipped_off": skipped_off,
        "skipped_cooldown": skipped_cooldown,
        "skipped_no_creds": skipped_no_creds,
        "skipped_stale_telemetry": skipped_stale_telemetry,
    }
# BUILD_END: bld-20261214T0915Z-a3e1c901 | src/telemetry_trigger.py | decompose reconcile_device_state
