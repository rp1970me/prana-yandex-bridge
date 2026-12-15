# FILE_BUILD: bld-20261215T1135Z-7a4e1c90 | src/sensors.py
import base64
import binascii
import hashlib
import hmac
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import (
    CO2_HYSTERESIS_PPM,
    CO2_RED_PPM,
    CO2_STEP,
    CO2_YELLOW_PPM,
    HUM_STEP,
    PRANA_API_BASE,
    PRESET_COORDS,
    TEMP_STEP,
    TUYA_CO2_SENSOR_CATEGORIES,
    TUYA_CO2_SENSOR_KEYWORDS,
    TUYA_API_BASE as _CFG_TUYA_API_BASE,
    TUYA_CLIENT_ID as _CFG_TUYA_CLIENT_ID,
    TUYA_SECRET as _CFG_TUYA_SECRET,
)
from storage import get_secret

TUYA_API_BASE = _CFG_TUYA_API_BASE
TUYA_CLIENT_ID = _CFG_TUYA_CLIENT_ID
TUYA_SECRET = _CFG_TUYA_SECRET

_PRANA_JWT_CACHE: dict[str, dict[str, Any]] = {}
_TUYA_TOKEN_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0}


def _prana_api_base() -> str:
    base = get_secret("prana", "api_base", PRANA_API_BASE)
    return str(base or PRANA_API_BASE).rstrip("/")


def _tuya_creds() -> tuple[str, str, str]:
    api_base = str(get_secret("tuya", "api_base", TUYA_API_BASE) or TUYA_API_BASE).rstrip("/")
    cid = TUYA_CLIENT_ID if TUYA_CLIENT_ID != _CFG_TUYA_CLIENT_ID else (get_secret("tuya", "client_id", TUYA_CLIENT_ID) or TUYA_CLIENT_ID)
    sec = TUYA_SECRET if TUYA_SECRET != _CFG_TUYA_SECRET else (get_secret("tuya", "client_secret", TUYA_SECRET) or TUYA_SECRET)
    return api_base, str(cid), str(sec)

TEMP_KEY_CANDIDATES = (
    "temperature_2",
    "temperature_1",
    "temp_in",
    "temperature",
    "temp",
    "t_in",
    "t_inside",
    "tempin",
    "temp_out",
    "t_out",
    "t_outside",
    "tempout",
    "temp1",
    "temp2",
)


def _decode_jwt_exp(token: str) -> float:
    try:
        parts = str(token or "").split(".")
        if len(parts) != 3:
            return 0.0
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8"))
        return float(payload.get("exp") or 0)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, binascii.Error, UnicodeDecodeError):
        return 0.0


def _http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 3.5,
) -> tuple[int, Any]:
    req_headers = {"Accept": "application/json", **(headers or {})}
    data_bytes = None
    if body is not None:
        req_headers.setdefault("Content-Type", "application/json")
        data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            parsed = json.loads(raw) if raw.strip() else {"error": raw}
        except (json.JSONDecodeError, TypeError, ValueError):
            parsed = {"error": raw or str(exc)}
        return exc.code, parsed
    except Exception as exc:
        return 0, {"error": str(exc)}


def prana_login(email: str, password: str, force_refresh: bool = False) -> str:
    key = f"{email.strip().lower()}::{password}"
    now = time.time()
    cached = _PRANA_JWT_CACHE.get(key)
    if not force_refresh and cached and cached.get("token") and now < float(cached.get("expires_at", 0)) - 120:
        return str(cached["token"])

    status, data = _http_json(
        f"{_prana_api_base()}/api/auth/login",
        method="POST",
        body={"username": email.strip(), "password": password},
    )
    if status == 200 and isinstance(data, dict) and data.get("token"):
        token = str(data["token"])
        exp = _decode_jwt_exp(token)
        expires_at = exp if exp > now + 300 else (now + 3600 * 6)
        _PRANA_JWT_CACHE[key] = {"token": token, "expires_at": expires_at}
        return token
    return ""


def prana_request(
    path: str,
    email: str,
    password: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    jwt = prana_login(email, password, force_refresh=False)
    if not jwt:
        return 401, {"error": "prana_login_failed"}

    url = f"{_prana_api_base()}{path if path.startswith('/') else '/' + path}"
    auth_headers = {"Authorization": f"Bearer {jwt}", "X-Authorization": f"Bearer {jwt}"}
    status, data = _http_json(url, method=method, headers=auth_headers, body=body)
    if status == 401:
        jwt = prana_login(email, password, force_refresh=True)
        if not jwt:
            return 401, {"error": "prana_relogin_failed"}
        auth_headers = {"Authorization": f"Bearer {jwt}", "X-Authorization": f"Bearer {jwt}"}
        status, data = _http_json(url, method=method, headers=auth_headers, body=body)
    return status, data


def fetch_prana_devices(email: str, password: str) -> list[dict[str, Any]]:
    status, data = prana_request(
        "/api/tenant/devices?pageSize=100&page=0",
        email=email,
        password=password,
        method="GET",
    )
    if status != 200 or not isinstance(data, dict):
        status, data = prana_request(
            "/api/user/devices?pageSize=100&page=0",
            email=email,
            password=password,
            method="GET",
        )
    if status != 200 or not isinstance(data, dict):
        return []
    items = data.get("data") if isinstance(data.get("data"), list) else []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        id_obj = item.get("id")
        dev_id = id_obj.get("id") if isinstance(id_obj, dict) else id_obj
        if not dev_id:
            continue
        raw_name = str(item.get("label") or item.get("name") or "").strip()
        out.append({
            "id": str(dev_id),
            "name": raw_name or f"Prana {str(dev_id)[:6]}",
            "type": str(item.get("type") or "prana"),
        })
    return out


def fetch_prana_telemetry_with_diag(email: str, password: str, device_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    base_path = f"/api/plugins/telemetry/DEVICE/{device_id}/values/timeseries"
    status, data = prana_request(
        base_path,
        email=email,
        password=password,
        method="GET",
    )
    if status == 200 and isinstance(data, dict) and data:
        return data, {"status": status, "endpoint": "timeseries", "keys": sorted(str(k) for k in data.keys())}

    attr_path = f"/api/plugins/telemetry/DEVICE/{device_id}/values/attributes"
    status2, data2 = prana_request(
        attr_path,
        email=email,
        password=password,
        method="GET",
    )
    if status2 == 200 and isinstance(data2, list) and data2:
        converted: dict[str, Any] = {}
        for item in data2:
            if isinstance(item, dict) and item.get("key") is not None:
                converted[str(item["key"])] = [{"value": item.get("value")}]
        if converted:
            return converted, {"status": status2, "endpoint": "attributes", "keys": sorted(converted.keys())}

    return {}, {
        "ts_status": status,
        "ts_body": data if not isinstance(data, dict) else (list(data.keys()) or data),
        "attr_status": status2,
        "attr_len": len(data2) if isinstance(data2, list) else -1,
    }


def fetch_prana_telemetry(email: str, password: str, device_id: str) -> dict[str, Any]:
    data, _ = fetch_prana_telemetry_with_diag(email, password, device_id)
    return data


def _compact_rpc_resp(data: Any) -> Any:
    if data is None or isinstance(data, (bool, int, float)):
        return data
    if isinstance(data, str):
        s = data.strip()
        return s[:200] + "..." if len(s) > 200 else s
    if isinstance(data, dict):
        return {str(k): _compact_rpc_resp(v) for k, v in list(data.items())[:10]}
    if isinstance(data, list):
        return [_compact_rpc_resp(v) for v in data[:5]]
    return str(data)[:200]


def send_prana_button_with_diag(
    email: str,
    password: str,
    device_id: str,
    button_code: int,
) -> tuple[bool, dict[str, Any]]:
    btn = int(button_code)
    cmd_body = {"method": "buttonClicked", "params": {"buttonNumber": btn}}
    status, data = prana_request(
        f"/api/rpc/twoway/{device_id}",
        email=email,
        password=password,
        method="POST",
        body=cmd_body,
    )
    if status in (200, 201, 202, 204):
        return True, {
            "button": btn,
            "endpoint": "/api/rpc/twoway",
            "status": status,
            "resp": _compact_rpc_resp(data),
        }
    if status == 0:
        err_msg = str(data.get("error") or "timeout_or_offline").strip() if isinstance(data, dict) else "timeout_or_offline"
        return False, {
            "button": btn,
            "endpoint": "/api/rpc/twoway",
            "status": 0,
            "offline_or_timeout": True,
            "error": err_msg,
            "resp": _compact_rpc_resp(data),
        }
    status2, data2 = prana_request(
        f"/api/plugins/rpc/twoway/{device_id}",
        email=email,
        password=password,
        method="POST",
        body=cmd_body,
    )
    ok2 = status2 in (200, 201, 202, 204)
    diag2: dict[str, Any] = {
        "button": btn,
        "endpoint": "/api/plugins/rpc/twoway",
        "primary_status": status,
        "primary_resp": _compact_rpc_resp(data),
        "status": status2,
        "resp": _compact_rpc_resp(data2),
    }
    if status2 == 0:
        diag2["offline_or_timeout"] = True
        diag2["error"] = str(data2.get("error") or "timeout_or_offline").strip() if isinstance(data2, dict) else "timeout_or_offline"
    return ok2, diag2


def send_prana_button(email: str, password: str, device_id: str, button_code: int) -> bool:
    ok, _ = send_prana_button_with_diag(email, password, device_id, button_code)
    return ok


def _extract_ts_raw_items(telemetry: dict[str, Any], keys: tuple[str, ...]):
    low_map = {str(k).lower(): v for k, v in telemetry.items()}
    for key in keys:
        arr = low_map.get(key.lower())
        if isinstance(arr, list) and arr:
            yield arr[0].get("value") if isinstance(arr[0], dict) else arr[0]


def _extract_ts_float(telemetry: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for raw in _extract_ts_raw_items(telemetry, keys):
        try:
            val = float(raw)
            if math.isfinite(val):
                return val
        except (TypeError, ValueError):
            continue
    return None


def _extract_ts_bool(telemetry: dict[str, Any], keys: tuple[str, ...]) -> bool | None:
    for raw in _extract_ts_raw_items(telemetry, keys):
        if isinstance(raw, bool):
            return raw
        s = str(raw).strip().lower()
        if s in ("1", "true", "on", "yes", "enabled"):
            return True
        if s in ("0", "false", "off", "no", "disabled"):
            return False
        try:
            return float(s) > 0
        except (TypeError, ValueError):
            continue
    return None


def parse_prana_full_telemetry(telemetry: dict[str, Any]) -> dict[str, Any]:
    sup_raw = _extract_ts_float(telemetry, ("motorssup", "sup", "supply", "speed_sup"))
    ext_raw = _extract_ts_float(telemetry, ("motorsext", "ext", "exhaust", "speed_ext"))
    sup = int(sup_raw // 10) if sup_raw is not None and sup_raw >= 10 else (int(sup_raw) if sup_raw is not None else None)
    ext = int(ext_raw // 10) if ext_raw is not None and ext_raw >= 10 else (int(ext_raw) if ext_raw is not None else None)

    power_flag = _extract_ts_bool(telemetry, ("powerposition", "power", "is_on", "ison", "on", "state", "work"))
    if sup is not None or ext is not None:
        is_on: bool | None = bool((sup or 0) > 0 or (ext or 0) > 0)
        if power_flag is False:
            is_on = False
    else:
        is_on = power_flag

    mini_heater = _extract_ts_bool(
        telemetry,
        ("heaterposition", "mini_heater", "miniheater", "heater", "winter", "wintermode", "heat"),
    )
    defrost = _extract_ts_bool(
        telemetry,
        ("defrostingposition", "defrost", "auto_defrost", "defrosting", "defrost_mode"),
    )

    speed: str | None = None
    if sup is not None and ext is not None and (sup > 0 or ext > 0):
        best = "low"
        best_dist = float("inf")
        for preset_name, (p_ex, p_sup) in PRESET_COORDS.items():
            dist = abs(ext - p_ex) + abs(sup - p_sup)
            if dist < best_dist:
                best_dist = dist
                best = preset_name
        speed = best

    raw_co2 = _extract_ts_float(telemetry, ("co2", "co2_ppm", "carbon_dioxide"))
    if raw_co2 is not None and raw_co2 <= 0:
        raw_co2 = None
    raw_temp = _extract_ts_float(telemetry, TEMP_KEY_CANDIDATES)
    raw_hum = _extract_ts_float(telemetry, ("humidity", "hum", "rh"))
    if raw_hum is not None and raw_hum <= 0:
        raw_hum = None

    return {
        "is_on": is_on,
        "speed": speed,
        "mini_heater": mini_heater,
        "defrost": defrost,
        "supply": sup,
        "exhaust": ext,
        "co2_ppm": quantize_step(raw_co2, CO2_STEP),
        "temperature": quantize_step(raw_temp, TEMP_STEP),
        "humidity": quantize_step(raw_hum, HUM_STEP),
    }



def _tuya_sign(method: str, path_with_query: str, body_str: str, access_token: str = "") -> dict[str, str]:
    _, client_id, client_secret = _tuya_creds()
    t = str(int(time.time() * 1000))
    content_hash = hashlib.sha256(body_str.encode("utf-8")).hexdigest()
    string_to_sign = f"{method.upper()}\n{content_hash}\n\n{path_with_query}"
    sign_str = f"{client_id}{access_token}{t}{string_to_sign}"
    sign = hmac.new(
        client_secret.encode("utf-8"),
        sign_str.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest().upper()
    headers = {
        "client_id": client_id,
        "sign": sign,
        "t": t,
        "sign_method": "HMAC-SHA256",
    }
    if access_token:
        headers["access_token"] = access_token
    return headers


def get_tuya_token(force_refresh: bool = False) -> str:
    api_base, client_id, client_secret = _tuya_creds()
    if not client_id or not client_secret:
        return ""
    now = time.time()
    if not force_refresh and _TUYA_TOKEN_CACHE.get("token") and now < float(_TUYA_TOKEN_CACHE.get("expires_at", 0)) - 300:
        return str(_TUYA_TOKEN_CACHE["token"])

    path = "/v1.0/token?grant_type=1"
    headers = _tuya_sign("GET", path, "", access_token="")
    status, data = _http_json(f"{api_base}{path}", method="GET", headers=headers)
    if status == 200 and isinstance(data, dict) and data.get("success") and isinstance(data.get("result"), dict):
        res = data["result"]
        token = str(res.get("access_token") or "")
        expire_sec = float(res.get("expire_time") or 7200)
        if token:
            _TUYA_TOKEN_CACHE["token"] = token
            _TUYA_TOKEN_CACHE["expires_at"] = now + expire_sec
            return token
    return ""


def tuya_request(path_with_query: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any]:
    token = get_tuya_token(force_refresh=False)
    if not token:
        return {}
    body_str = json.dumps(body, ensure_ascii=False) if body is not None else ""
    headers = _tuya_sign(method, path_with_query, body_str, access_token=token)
    api_base, _, _ = _tuya_creds()
    status, data = _http_json(f"{api_base}{path_with_query}", method=method, headers=headers, body=body)
    code = data.get("code") if isinstance(data, dict) else None
    if status == 401 or code in (1010, "1010"):
        token = get_tuya_token(force_refresh=True)
        if not token:
            return {}
        headers = _tuya_sign(method, path_with_query, body_str, access_token=token)
        api_base, _, _ = _tuya_creds()
    status, data = _http_json(f"{api_base}{path_with_query}", method=method, headers=headers, body=body)
    return data if status == 200 and isinstance(data, dict) else {}


def _extract_tuya_devices_list(resp: dict[str, Any]) -> list[dict[str, Any]]:
    res = resp.get("result")
    if isinstance(res, list):
        return [d for d in res if isinstance(d, dict)]
    if isinstance(res, dict):
        for key in ("list", "devices", "items", "records"):
            arr = res.get(key)
            if isinstance(arr, list):
                return [d for d in arr if isinstance(d, dict)]
    return []


def _extract_tuya_properties_list(resp: dict[str, Any]) -> list[dict[str, Any]]:
    res = resp.get("result")
    if isinstance(res, list):
        return [p for p in res if isinstance(p, dict)]
    if isinstance(res, dict):
        for key in ("properties", "list", "items", "status"):
            arr = res.get(key)
            if isinstance(arr, list):
                return [p for p in arr if isinstance(p, dict)]
    return []


def list_tuya_co2_sensors(page_size: int = 10, max_pages: int = 20) -> list[dict[str, str]]:
    _, client_id, client_secret = _tuya_creds()
    if not client_id or not client_secret:
        return []
    devices: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    last_id = ""

    for _ in range(max_pages):
        params: dict[str, str] = {"page_size": str(page_size)}
        if last_id:
            params["last_id"] = last_id
        qs = urllib.parse.urlencode(sorted(params.items()))
        data = tuya_request(f"/v2.0/cloud/thing/device?{qs}", method="GET")
        if not data or not data.get("success"):
            break
        batch = _extract_tuya_devices_list(data)
        if not batch:
            break

        new_last_id = ""
        for dev in batch:
            dev_id = str(dev.get("id") or dev.get("devId") or "").strip()
            if dev_id:
                new_last_id = dev_id
                if dev_id not in seen_ids:
                    seen_ids.add(dev_id)
                    devices.append(dev)

        if len(batch) < page_size or not new_last_id or new_last_id == last_id:
            break
        last_id = new_last_id

    sensors: list[dict[str, str]] = []
    for dev in devices:
        dev_id = str(dev.get("id") or dev.get("devId") or "").strip()
        if not dev_id:
            continue
        cat = str(dev.get("category") or "").strip().lower()
        name = ""
        for cand in (dev.get("custom_name"), dev.get("customName"), dev.get("name")):
            s = str(cand or "").strip()
            if s:
                name = s
                break
        name_low = name.lower()
        if cat in TUYA_CO2_SENSOR_CATEGORIES or any(kw in cat or kw in name_low for kw in TUYA_CO2_SENSOR_KEYWORDS):
            sensors.append({"id": dev_id, "name": name or f"Tuya {dev_id[:6]}"})
    return sensors


def fetch_tuya_sensor_reading(sensor_id: str) -> dict[str, Any]:
    clean_id = str(sensor_id or "").strip()
    if not clean_id:
        return {}
    data = tuya_request(f"/v2.0/cloud/thing/{urllib.parse.quote(clean_id)}/shadow/properties", method="GET")
    if not isinstance(data, dict) or not data.get("success"):
        return {}
    items = _extract_tuya_properties_list(data)
    co2_val: float | None = None
    temp_val: float | None = None
    hum_val: float | None = None

    for item in items:
        code = str(item.get("code") or item.get("dp_code") or "").strip().lower()
        if not code or "calibration" in code or "offset" in code or "alarm" in code:
            continue
        val = item.get("value")
        if val is None or isinstance(val, bool):
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(num):
            continue
        if "co2" in code:
            co2_val = num
        elif "temp" in code:
            temp_val = num / 10.0 if abs(num) > 80 else num
        elif "humidity" in code or "hum" in code:
            hum_val = num / 10.0 if num > 100 else num

    return {
        "co2_ppm": co2_val,
        "temperature": temp_val,
        "humidity": hum_val,
    }


def quantize_step(value: float | None, step: float) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    if step <= 0:
        return round(value, 2)
    return round(round(value / step) * step, 2)


def compute_co2_level(
    co2_ppm: float | None,
    prev_level: str | None = None,
    *,
    yellow_ppm: float | None = None,
    red_ppm: float | None = None,
    hysteresis_ppm: float | None = None,
) -> str | None:
    if co2_ppm is None or not math.isfinite(co2_ppm) or co2_ppm <= 0:
        return None
    y_thr = float(yellow_ppm) if yellow_ppm is not None and math.isfinite(float(yellow_ppm)) else CO2_YELLOW_PPM
    r_thr = float(red_ppm) if red_ppm is not None and math.isfinite(float(red_ppm)) else CO2_RED_PPM
    h_raw = float(hysteresis_ppm) if hysteresis_ppm is not None and math.isfinite(float(hysteresis_ppm)) else CO2_HYSTERESIS_PPM
    hyst = max(0.0, h_raw)
    if prev_level == "red":
        if co2_ppm >= r_thr - hyst:
            return "red"
        if co2_ppm >= y_thr - hyst:
            return "yellow"
        return "green"
    if prev_level == "yellow":
        if co2_ppm >= r_thr:
            return "red"
        if co2_ppm >= y_thr - hyst:
            return "yellow"
        return "green"
    if co2_ppm >= r_thr:
        return "red"
    if co2_ppm >= y_thr:
        return "yellow"
    return "green"


def poll_sensor_branch(
    device_cfg: dict[str, Any],
    email: str,
    password: str,
) -> dict[str, Any]:
    source = str(device_cfg.get("co2_source") or "none").lower()
    prev_sensor = device_cfg.get("last_sensor") if isinstance(device_cfg.get("last_sensor"), dict) else {}
    prev_level = prev_sensor.get("co2_level")

    if source == "none":
        return {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None, "ok": True}

    raw_co2: float | None = None
    raw_temp: float | None = None
    raw_hum: float | None = None

    if source == "internal":
        telemetry, diag = fetch_prana_telemetry_with_diag(email, password, str(device_cfg.get("id") or ""))
        if not telemetry:
            return {"ok": False, "diag": diag}
        raw_co2 = _extract_ts_float(telemetry, ("co2", "co2_ppm", "carbon_dioxide"))
        if raw_co2 is not None and raw_co2 <= 0:
            raw_co2 = None
        raw_temp = _extract_ts_float(telemetry, TEMP_KEY_CANDIDATES)
        raw_hum = _extract_ts_float(telemetry, ("humidity", "hum", "rh"))
        if raw_hum is not None and raw_hum <= 0:
            raw_hum = None
    elif source == "tuya":
        sensor_id = str(device_cfg.get("sensor_id") or "")
        reading = fetch_tuya_sensor_reading(sensor_id)
        if not reading:
            return {"ok": False}
        raw_co2 = reading.get("co2_ppm")
        if raw_co2 is not None and raw_co2 <= 0:
            raw_co2 = None
        raw_temp = reading.get("temperature")
        raw_hum = reading.get("humidity")
        if raw_hum is not None and raw_hum <= 0:
            raw_hum = None
    else:
        return {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None, "ok": True}

    q_co2 = quantize_step(raw_co2, CO2_STEP)
    q_temp = quantize_step(raw_temp, TEMP_STEP)
    q_hum = quantize_step(raw_hum, HUM_STEP)
    level = compute_co2_level(q_co2, prev_level=prev_level)

    return {
        "co2_ppm": q_co2,
        "co2_level": level,
        "temperature": q_temp,
        "humidity": q_hum,
        "ok": True,
    }
# BUILD_END: bld-20261215T1135Z-7a4e1c90 | src/sensors.py | narrow JWT and JSON parsing exceptions
