# FILE_BUILD: bld-20261214T0915Z-a3e1c901 | src/yandex_ui_api.py
import math
from typing import Any

from automation import apply_prana_command
from config import PRANA_EMAIL, PRANA_PASSWORD
from sensors import poll_sensor_branch
from storage import (
    append_log,
    load_device_configs,
    save_device_configs_async,
    save_sensor_state,
    save_user_credentials,
)


def _is_valid_number(val: Any, positive_only: bool = False) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        num = float(val)
        if not math.isfinite(num):
            return False
        if positive_only and num <= 0:
            return False
        return True
    except (TypeError, ValueError):
        return False


def _sync_session_credentials(user_id: str, sess: dict[str, Any]) -> tuple[str, str]:
    s_email = str(sess.get("email") or "").strip()
    s_pass = str(sess.get("password") or "")
    if s_email and s_pass:
        save_user_credentials(user_id, s_email, s_pass, wait_timeout=1.2)
    return s_email, s_pass


def _get_user_context_and_devices(
    user_id: str,
    session: dict[str, Any] | None = None,
) -> tuple[str, str, dict[str, dict[str, Any]]]:
    sess = session if isinstance(session, dict) else {}
    s_email, s_pass = _sync_session_credentials(user_id, sess)
    cfg = load_device_configs(user_id, wait_timeout=1.2)
    email = str(cfg.get("email") or s_email or PRANA_EMAIL).strip()
    password = str(cfg.get("password") or s_pass or PRANA_PASSWORD)

    by_id: dict[str, dict[str, Any]] = {}
    for d in sess.get("devices") or []:
        if isinstance(d, dict) and d.get("id"):
            by_id[str(d["id"])] = dict(d)
    for d in cfg.get("devices") or []:
        if isinstance(d, dict) and d.get("id"):
            by_id[str(d["id"])] = dict(d)

    return email, password, by_id


def build_yandex_devices(devices_cfg: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for dev in devices_cfg:
        if not isinstance(dev, dict):
            continue
        dev_id = str(dev.get("id") or dev.get("device_id") or "").strip()
        if not dev_id:
            continue
        out.append(
            {
                "id": dev_id,
                "name": str(dev.get("name") or f"Prana {dev_id[:6]}").strip(),
                "type": "devices.types.fan",
                "capabilities": [
                    {
                        "type": "devices.capabilities.on_off",
                        "retrievable": True,
                        "reportable": True,
                    },
                    {
                        "type": "devices.capabilities.mode",
                        "retrievable": True,
                        "reportable": True,
                        "parameters": {
                            "instance": "fan_speed",
                            "modes": [
                                {"value": "quiet"},
                                {"value": "low"},
                                {"value": "medium"},
                                {"value": "high"},
                                {"value": "turbo"},
                            ],
                        },
                    },
                    {
                        "type": "devices.capabilities.mode",
                        "retrievable": True,
                        "reportable": True,
                        "parameters": {
                            "instance": "program",
                            "modes": [
                                {"value": "normal"},
                                {"value": "heat"},
                            ],
                        },
                    },
                ],
                "properties": [
                    {
                        "type": "devices.properties.float",
                        "retrievable": True,
                        "reportable": True,
                        "parameters": {"instance": "co2_level", "unit": "unit.ppm"},
                    },
                    {
                        "type": "devices.properties.float",
                        "retrievable": True,
                        "reportable": True,
                        "parameters": {"instance": "temperature", "unit": "unit.temperature.celsius"},
                    },
                    {
                        "type": "devices.properties.float",
                        "retrievable": True,
                        "reportable": True,
                        "parameters": {"instance": "humidity", "unit": "unit.percent"},
                    },
                ],
            }
        )
    return out


def _build_discovery_item(d: dict[str, Any]) -> dict[str, Any]:
    dev_id = str(d.get("id") or d.get("device_id") or "").strip()
    return {
        "id": dev_id,
        "name": str(d.get("name") or "").strip(),
        "co2_source": str(d.get("co2_source") or "none"),
        "sensor_id": str(d.get("sensor_id") or ""),
        "auto_co2": True,
    }


def _sync_discovery_devices(
    user_id: str,
    s_email: str,
    s_pass: str,
    session_devices: list[Any],
    existing_devices: list[Any],
) -> list[dict[str, Any]]:
    if existing_devices:
        devices_cfg = list(existing_devices)
        existing_by_id = {
            str(d.get("id") or d.get("device_id") or "").strip(): d
            for d in existing_devices
            if isinstance(d, dict) and str(d.get("id") or d.get("device_id") or "").strip()
        }
        new_devices: list[dict[str, Any]] = []
        for d in session_devices:
            if not isinstance(d, dict):
                continue
            dev_id = str(d.get("id") or d.get("device_id") or "").strip()
            if not dev_id or dev_id in existing_by_id:
                continue
            item = _build_discovery_item(d)
            devices_cfg.append(item)
            new_devices.append(item)
        if new_devices:
            save_device_configs_async(user_id, {"email": s_email, "password": s_pass, "devices": new_devices})
        return devices_cfg
    if session_devices:
        devices_cfg = [
            _build_discovery_item(d)
            for d in session_devices
            if isinstance(d, dict) and str(d.get("id") or d.get("device_id") or "").strip()
        ]
        save_device_configs_async(user_id, {"email": s_email, "password": s_pass, "devices": devices_cfg})
        return devices_cfg
    return []


def handle_discovery(
    user_id: str,
    request_id: str,
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sess = session if isinstance(session, dict) else {}
    s_email, s_pass = _sync_session_credentials(user_id, sess)
    session_devices = sess.get("devices") if isinstance(sess.get("devices"), list) else []
    cfg = load_device_configs(user_id, wait_timeout=1.2)
    existing_devices = cfg.get("devices") if isinstance(cfg.get("devices"), list) else []
    devices_cfg = _sync_discovery_devices(user_id, s_email, s_pass, session_devices, existing_devices)
    return {
        "request_id": request_id,
        "payload": {
            "user_id": user_id,
            "devices": build_yandex_devices(devices_cfg),
        },
    }


def handle_query(
    user_id: str,
    request_id: str,
    payload: dict[str, Any],
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    email, password, by_id = _get_user_context_and_devices(user_id, session)

    req_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
    req_devices = req_payload.get("devices") if isinstance(req_payload.get("devices"), list) else []
    target_ids = [str(d.get("id")) for d in req_devices if isinstance(d, dict) and d.get("id")]
    if not target_ids:
        target_ids = list(by_id.keys())

    out_devices: list[dict[str, Any]] = []
    for dev_id in target_ids:
        dev = by_id.get(dev_id)
        if not dev:
            out_devices.append({"id": dev_id, "error_code": "DEVICE_NOT_FOUND"})
            continue

        state = dev.get("state") if isinstance(dev.get("state"), dict) else {}
        sensor = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}

        has_cached_sensor = (
            _is_valid_number(sensor.get("co2_ppm"), positive_only=True)
            or _is_valid_number(sensor.get("temperature"), positive_only=False)
            or _is_valid_number(sensor.get("humidity"), positive_only=True)
        )
        if not has_cached_sensor and str(dev.get("co2_source") or "none").lower() != "none":
            reading = poll_sensor_branch(dev, email, password)
            if reading.get("ok"):
                sensor = {
                    "co2_ppm": reading.get("co2_ppm"),
                    "co2_level": reading.get("co2_level"),
                    "temperature": reading.get("temperature"),
                    "humidity": reading.get("humidity"),
                }
                save_sensor_state(user_id, dev_id, sensor)

        is_on = bool(state.get("is_on", False))
        speed = str(state.get("speed") or "low")
        program = "heat" if bool(state.get("mini_heater", False)) else "normal"

        caps = [
            {
                "type": "devices.capabilities.on_off",
                "state": {"instance": "on", "value": is_on},
            },
            {
                "type": "devices.capabilities.mode",
                "state": {"instance": "fan_speed", "value": speed},
            },
            {
                "type": "devices.capabilities.mode",
                "state": {"instance": "program", "value": program},
            },
        ]

        props: list[dict[str, Any]] = []
        if _is_valid_number(sensor.get("co2_ppm"), positive_only=True):
            props.append(
                {
                    "type": "devices.properties.float",
                    "state": {"instance": "co2_level", "value": float(sensor["co2_ppm"])},
                }
            )
        if _is_valid_number(sensor.get("temperature"), positive_only=False):
            props.append(
                {
                    "type": "devices.properties.float",
                    "state": {"instance": "temperature", "value": float(sensor["temperature"])},
                }
            )
        if _is_valid_number(sensor.get("humidity"), positive_only=True):
            props.append(
                {
                    "type": "devices.properties.float",
                    "state": {"instance": "humidity", "value": float(sensor["humidity"])},
                }
            )

        item: dict[str, Any] = {"id": dev_id, "capabilities": caps}
        if props:
            item["properties"] = props
        out_devices.append(item)

    return {
        "request_id": request_id,
        "payload": {"devices": out_devices},
    }


def handle_action(
    user_id: str,
    request_id: str,
    payload: dict[str, Any],
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    email, password, by_id = _get_user_context_and_devices(user_id, session)

    req_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
    req_devices = req_payload.get("devices") if isinstance(req_payload.get("devices"), list) else []

    out_devices: list[dict[str, Any]] = []
    for item in req_devices:
        if not isinstance(item, dict):
            continue
        dev_id = str(item.get("id") or "").strip()
        if not dev_id:
            continue
        dev = by_id.get(dev_id)
        if not dev:
            out_devices.append({"id": dev_id, "error_code": "DEVICE_NOT_FOUND"})
            continue

        caps_in = item.get("capabilities") if isinstance(item.get("capabilities"), list) else []
        is_on_req: bool | None = None
        speed_req: str | None = None
        heater_req: bool | None = None
        cap_meta: list[tuple[str, str]] = []

        for cap in caps_in:
            if not isinstance(cap, dict):
                continue
            cap_type = str(cap.get("type") or "")
            st = cap.get("state") if isinstance(cap.get("state"), dict) else {}
            instance = str(st.get("instance") or "")
            val = st.get("value")
            cap_meta.append((cap_type, instance))
            if cap_type == "devices.capabilities.on_off" and instance == "on":
                is_on_req = bool(val)
            elif cap_type == "devices.capabilities.mode" and instance == "fan_speed":
                speed_req = str(val or "").strip()
            elif cap_type == "devices.capabilities.mode" and instance == "program":
                heater_req = str(val or "").strip().lower() == "heat"

        res = apply_prana_command(
            user_id,
            email,
            password,
            dev,
            is_on=is_on_req,
            speed=speed_req,
            mini_heater=heater_req,
            manual=True,
        )
        ok = bool(res.get("ok"))
        action_res = {"status": "DONE"} if ok else {"status": "ERROR", "error_code": "DEVICE_UNREACHABLE"}
        caps_out = [
            {
                "type": c_type,
                "state": {"instance": inst, "action_result": action_res},
            }
            for c_type, inst in cap_meta
        ]
        out_devices.append({"id": dev_id, "capabilities": caps_out})

    return {
        "request_id": request_id,
        "payload": {"devices": out_devices},
    }


def handle_unlink(user_id: str, request_id: str) -> dict[str, Any]:
    append_log(user_id, "yandex_account_unlinked", {})
    return {"request_id": request_id}
# BUILD_END: bld-20261214T0915Z-a3e1c901 | src/yandex_ui_api.py | decompose handle_discovery
