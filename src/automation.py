# FILE_BUILD: bld-20261204T1559Z-8e3b1c4a | file=src/automation.py | built_at=2026-12-04T15:59:00Z
import time
from typing import Any

from config import (
    AUTO_SPEED_GREEN,
    AUTO_SPEED_RED,
    AUTO_SPEED_YELLOW,
    DEBUG_MODE,
    POWER_ON_STEP_DELAY_SEC,
    PRANA_EMAIL,
    PRANA_PASSWORD,
    PRESET_BUTTONS,
)
from sensors import poll_sensor_branch, send_prana_button
from storage import (
    append_analytics_row,
    append_log,
    list_all_user_configs,
    save_applied_state,
    save_sensor_state,
)

COMMAND_STATE_KEYS = ("is_on", "speed", "mini_heater", "defrost")


def _has_real_state_change(prev_state: dict[str, Any], target_patch: dict[str, Any]) -> bool:
    for key in COMMAND_STATE_KEYS:
        if key not in target_patch or target_patch[key] is None:
            continue
        old_val = prev_state.get(key)
        new_val = target_patch[key]
        if key in ("is_on", "mini_heater", "defrost"):
            if bool(old_val) != bool(new_val):
                return True
        else:
            if str(old_val or "").strip() != str(new_val).strip():
                return True
    return False


def apply_prana_command(
    user_id: str,
    email: str,
    password: str,
    device_cfg: dict[str, Any],
    *,
    is_on: bool | None = None,
    speed: str | None = None,
    mini_heater: bool | None = None,
    defrost: bool | None = None,
) -> dict[str, Any]:
    dev_id = str(device_cfg.get("id") or "")
    eff_email = str(email or PRANA_EMAIL).strip()
    eff_password = str(password or PRANA_PASSWORD)
    state = dict(device_cfg.get("state") or {})

    cur_on = bool(state.get("is_on", False))
    saved_speed = str(state.get("speed") or "low").strip()
    cur_heater = bool(state.get("mini_heater", False))
    cur_defrost = bool(state.get("defrost", False))

    target_on = cur_on if is_on is None else bool(is_on)
    target_speed = str(speed).strip() if (speed is not None and str(speed).strip()) else saved_speed
    target_heater = cur_heater if mini_heater is None else bool(mini_heater)
    target_defrost = cur_defrost if defrost is None else bool(defrost)

    if not eff_email or not eff_password:
        append_log(user_id, "prana_credentials_missing", {"device_id": dev_id}, level="warn")
        return {"ok": False, "state": state}

    ok = True
    if not target_on:
        if cur_heater:
            ok = send_prana_button(eff_email, eff_password, dev_id, 5) and ok
            time.sleep(POWER_ON_STEP_DELAY_SEC)
        ok = send_prana_button(eff_email, eff_password, dev_id, 10) and ok
        target_heater = False
    else:
        if not cur_on:
            for btn in PRESET_BUTTONS.get("quiet", [41, 31]):
                ok = send_prana_button(eff_email, eff_password, dev_id, btn) and ok
                time.sleep(0.15)
            time.sleep(POWER_ON_STEP_DELAY_SEC)
            for btn in PRESET_BUTTONS.get(target_speed, PRESET_BUTTONS.get("low", [42, 33])):
                ok = send_prana_button(eff_email, eff_password, dev_id, btn) and ok
                time.sleep(0.15)
        elif target_speed != saved_speed:
            for btn in PRESET_BUTTONS.get(target_speed, PRESET_BUTTONS.get("low", [42, 33])):
                ok = send_prana_button(eff_email, eff_password, dev_id, btn) and ok
                time.sleep(0.15)

        if target_heater != cur_heater:
            time.sleep(POWER_ON_STEP_DELAY_SEC)
            ok = send_prana_button(eff_email, eff_password, dev_id, 5) and ok

        if target_defrost != cur_defrost:
            time.sleep(POWER_ON_STEP_DELAY_SEC)
            ok = send_prana_button(eff_email, eff_password, dev_id, 22) and ok

    patch = {
        "is_on": target_on,
        "speed": target_speed,
        "mini_heater": target_heater,
        "defrost": target_defrost,
    }
    if ok:
        changed = _has_real_state_change(state, patch)
        save_applied_state(user_id, dev_id, patch, mark_command=changed)
        if DEBUG_MODE and not changed:
            append_log(
                user_id,
                "prana_command_noop",
                {"device_id": dev_id, "patch": patch},
                level="debug",
            )
    else:
        append_log(user_id, "prana_command_failed", {"device_id": dev_id, "patch": patch}, level="error")

    return {"ok": ok, "state": patch}


def _target_speed_for_level(level: str | None) -> str | None:
    if level == "red":
        return AUTO_SPEED_RED
    if level == "yellow":
        return AUTO_SPEED_YELLOW
    if level == "green":
        return AUTO_SPEED_GREEN
    return None


def run_cron_automation() -> dict[str, Any]:
    if DEBUG_MODE:
        append_log("system", "cron_branch_entered", {}, level="debug")

    processed = 0
    changed = 0
    for user_id, cfg in list_all_user_configs():
        email = str(cfg.get("email") or PRANA_EMAIL).strip()
        password = str(cfg.get("password") or PRANA_PASSWORD)

        for dev in cfg.get("devices", []):
            if not isinstance(dev, dict):
                continue
            dev_id = str(dev.get("id") or "")
            if not dev_id:
                continue
            dev_name = str(dev.get("name") or dev_id)
            source = str(dev.get("co2_source") or "none").lower()
            state = dict(dev.get("state") or {})

            if source == "none":
                save_sensor_state(
                    user_id,
                    dev_id,
                    {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None},
                )
                processed += 1
                append_analytics_row(user_id, {
                    "device_id": dev_id,
                    "device_name": dev_name,
                    "target_speed": "",
                    "applied_speed": str(state.get("speed") or ""),
                    "is_on": bool(state.get("is_on", False)),
                    "mini_heater": bool(state.get("mini_heater", False)),
                    "defrost": bool(state.get("defrost", False)),
                    "status": "ok",
                })
                continue

            reading = poll_sensor_branch(dev, email, password)
            if not reading.get("ok"):
                append_log(user_id, "cron_sensor_poll_failed", {"device_id": dev_id, "source": source}, level="warn")
                append_analytics_row(user_id, {
                    "device_id": dev_id,
                    "device_name": dev_name,
                    "is_on": bool(state.get("is_on", False)),
                    "mini_heater": bool(state.get("mini_heater", False)),
                    "defrost": bool(state.get("defrost", False)),
                    "status": "sensor_error",
                })
                continue

            clean_reading = {
                "co2_ppm": reading.get("co2_ppm"),
                "co2_level": reading.get("co2_level"),
                "temperature": reading.get("temperature"),
                "humidity": reading.get("humidity"),
            }
            save_sensor_state(user_id, dev_id, clean_reading)
            processed += 1

            if DEBUG_MODE:
                append_log(user_id, "cron_sensor_polled", {"device_id": dev_id, **clean_reading}, level="debug")

            auto_enabled = bool(dev.get("auto_co2", True))
            target_speed = _target_speed_for_level(clean_reading.get("co2_level")) if auto_enabled else None
            cur_on = bool(state.get("is_on", False))
            cur_speed = str(state.get("speed") or "low")
            applied_speed = cur_speed

            if auto_enabled and cur_on and target_speed and target_speed != cur_speed and email and password:
                res = apply_prana_command(
                    user_id,
                    email,
                    password,
                    dev,
                    is_on=True,
                    speed=target_speed,
                )
                if res.get("ok"):
                    changed += 1
                    applied_speed = target_speed
                    append_log(
                        user_id,
                        "automation_decision_applied",
                        {
                            "device_id": dev_id,
                            "co2_ppm": clean_reading.get("co2_ppm"),
                            "co2_level": clean_reading.get("co2_level"),
                            "from_speed": cur_speed,
                            "to_speed": target_speed,
                        },
                    )

            append_analytics_row(user_id, {
                "device_id": dev_id,
                "device_name": dev_name,
                "co2_ppm": clean_reading.get("co2_ppm") if clean_reading.get("co2_ppm") is not None else "",
                "temperature_c": clean_reading.get("temperature") if clean_reading.get("temperature") is not None else "",
                "humidity_pct": clean_reading.get("humidity") if clean_reading.get("humidity") is not None else "",
                "target_speed": target_speed or "",
                "applied_speed": applied_speed,
                "is_on": cur_on,
                "mini_heater": bool(state.get("mini_heater", False)),
                "defrost": bool(state.get("defrost", False)),
                "status": "ok",
            })

    return {"status": "ok", "processed": processed, "changed": changed}
# BUILD_END: bld-20261204T1559Z-8e3b1c4a | set mark_command=True only when command changes is_on, speed, mini_heater or defrost
