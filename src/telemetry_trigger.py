# FILE_BUILD: bld-20261201T1402Z-5d7c2b18
from datetime import datetime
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
    save_applied_state,
    save_sensor_state,
)


def _in_command_cooldown(device_cfg: dict[str, Any]) -> bool:
    raw_ts = str(device_cfg.get("last_command_at") or "").strip()
    if not raw_ts or TELEMETRY_COOLDOWN_SEC <= 0:
        return False
    try:
        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        elapsed = (datetime.now(TZ) - dt).total_seconds()
        return 0 <= elapsed < TELEMETRY_COOLDOWN_SEC
    except Exception:
        return False


def reconcile_device_state(
    user_id: str,
    device_cfg: dict[str, Any],
    parsed: dict[str, Any],
) -> bool:
    dev_id = str(device_cfg.get("id") or "")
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
            if actual_s is None:
                continue
            if s_key == "co2_ppm" and float(actual_s) <= 0:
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
    return True


def run_telemetry_poll_trigger() -> dict[str, Any]:
    if DEBUG_MODE:
        append_log("system", "telemetry_trigger_started", {}, level="debug")

    checked = 0
    reconciled = 0
    skipped_off = 0
    skipped_cooldown = 0
    skipped_no_creds = 0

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
    }
# BUILD_END: bld-20261201T1402Z-5d7c2b18 | use PRANA_EMAIL/PRANA_PASSWORD fallback and log telemetry trigger start when DEBUG=true
