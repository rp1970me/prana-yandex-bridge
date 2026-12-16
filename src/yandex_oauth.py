# FILE_BUILD: bld-20261216T0913Z-6a1b2c3d | src/yandex_oauth.py
import base64
import binascii
import copy
import hashlib
import hmac
import html
import json
import math
import os
import time
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from automation import apply_prana_command
from config import PRANA_EMAIL, PRANA_PASSWORD, SECRET_KEY, SETTINGS_COOKIE_NAME, SETTINGS_TOKEN_TTL_SEC
from sensors import fetch_prana_devices, list_tuya_co2_sensors
from settings_ui import (
    _html_page,
    _render_control_tab,
    _render_device_params_tables,
    _render_history_tab,
    _render_no_devices_notice,
    _render_profiles_tab,
    _render_timezone_select,
    _select_active_device,
    _toast_html,
)
from storage import (
    append_log,
    get_secret,
    apply_prana_room_profile,
    compute_next_window_boundary_utc,
    get_user_tz,
    get_user_tz_name,
    load_co2_telemetry_bounds,
    load_co2_telemetry_range,
    load_device_configs,
    load_device_regulation_rule,
    load_lookahead_state,
    load_prana_room_profiles,
    normalize_hhmm,
    save_applied_state,
    save_device_configs_async,
    save_device_regulation_rule,
    save_lookahead_state,
    save_prana_room_profile,
    save_user_credentials,
    save_user_timezone,
    update_device_configs_atomic,
)


_EPHEMERAL_TOKEN_KEY = ""


def _token_key() -> bytes:
    global _EPHEMERAL_TOKEN_KEY
    key = get_secret("prana", "token_secret_key", SECRET_KEY)
    val = str(key or SECRET_KEY or "").strip()
    if not val:
        if not _EPHEMERAL_TOKEN_KEY:
            _EPHEMERAL_TOKEN_KEY = os.urandom(32).hex()
        val = _EPHEMERAL_TOKEN_KEY
    return val.encode("utf-8")


def _keystream(salt: bytes, length: int) -> bytes:
    key = _token_key()
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(
            key,
            salt + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def pack_token(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    salt = os.urandom(16)
    stream = _keystream(salt, len(raw))
    cipher = bytes(a ^ b for a, b in zip(raw, stream))
    mac = hmac.new(_token_key(), salt + cipher, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(salt + mac + cipher).decode("ascii")


def unpack_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    try:
        blob = base64.urlsafe_b64decode(token.strip().encode("ascii"))
        if len(blob) < 33:
            return None
        salt, mac, cipher = blob[:16], blob[16:32], blob[32:]
        expected = hmac.new(_token_key(), salt + cipher, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            return None
        raw = bytes(a ^ b for a, b in zip(cipher, _keystream(salt, len(cipher))))
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, binascii.Error, UnicodeDecodeError):
        return None


def parse_request_payload(
    event: dict[str, Any],
    allow_form_qs: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    body_raw = event.get("body")
    if body_raw is None or body_raw == "":
        return ({}, True) if allow_form_qs else (dict(event), True)
    if isinstance(body_raw, dict):
        return body_raw, True

    if event.get("isBase64Encoded") and isinstance(body_raw, str):
        try:
            body_raw = base64.b64decode(body_raw.encode("ascii")).decode("utf-8", errors="replace")
        except (ValueError, TypeError, binascii.Error, UnicodeEncodeError):
            return None, False

    if isinstance(body_raw, str):
        s = body_raw.strip()
        if not s:
            return ({}, True) if allow_form_qs else (dict(event), True)

        if not allow_form_qs or s.startswith("{") or s.startswith("["):
            try:
                parsed = json.loads(s)
                return (parsed if isinstance(parsed, dict) else {}), True
            except (json.JSONDecodeError, TypeError, ValueError):
                return None, False

        try:
            parsed = {
                k: v[0] if len(v) == 1 else v
                for k, v in urllib.parse.parse_qs(s, keep_blank_values=True).items()
            }
            return parsed, True
        except (ValueError, TypeError):
            return None, False

    return ({}, True) if allow_form_qs else (dict(event), True)


def _parse_form_or_json(event: dict[str, Any]) -> dict[str, Any]:
    parsed, ok = parse_request_payload(event, allow_form_qs=True)
    return parsed if (ok and isinstance(parsed, dict)) else {}


def _query_params(event: dict[str, Any]) -> dict[str, str]:
    q = dict(event.get("queryStringParameters") or {})
    raw_url = str(event.get("url") or event.get("path") or "")
    if "?" in raw_url:
        for k, v in urllib.parse.parse_qs(raw_url.split("?", 1)[1]).items():
            q.setdefault(k, v[0])
    return {str(k): str(v) for k, v in q.items()}


def _cookies(event: dict[str, Any]) -> dict[str, str]:
    headers = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
    raw = headers.get("cookie") or ""
    out: dict[str, str] = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _user_id_from_email(email: str) -> str:
    h = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]
    return f"prana-{h}"


def handle_oauth_authorize(event: dict[str, Any]) -> dict[str, Any]:
    q = _query_params(event)
    redirect_uri = q.get("redirect_uri", "")
    state = q.get("state", "")
    body = f"""<h1>Подключение Prana к Яндекс Дому</h1>
<form method="post" action="/oauth/authorize">
<input type="hidden" name="step" value="login">
<input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
<input type="hidden" name="state" value="{html.escape(state)}">
<label>Email от облака Prana</label>
<input type="email" name="email" required>
<label>Пароль</label>
<input type="password" name="password" required>
<button type="submit">Найти устройства</button>
</form>"""
    return _html_page("Авторизация Prana", body)


def handle_oauth_authorize_post(event: dict[str, Any]) -> dict[str, Any]:
    form = _parse_form_or_json(event)
    step = str(form.get("step") or "login")
    redirect_uri = str(form.get("redirect_uri") or "")
    state = str(form.get("state") or "")
    email = str(form.get("email") or "").strip()
    password = str(form.get("password") or "")

    if step == "login":
        devices = fetch_prana_devices(email, password)
        if not devices:
            body = f"""<h1>Подключение Prana</h1>
<div class="err">Не удалось войти или устройства не найдены. Проверьте логин и пароль.</div>
<form method="post" action="/oauth/authorize">
<input type="hidden" name="step" value="login">
<input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
<input type="hidden" name="state" value="{html.escape(state)}">
<label>Email</label><input type="email" name="email" value="{html.escape(email)}" required>
<label>Пароль</label><input type="password" name="password" required>
<button type="submit">Повторить</button>
</form>"""
            return _html_page("Ошибка входа Prana", body)

        user_id = _user_id_from_email(email)
        save_user_credentials(user_id, email, password, wait_timeout=2.0)

        tuya_sensors = list_tuya_co2_sensors()
        sensor_opts = '<option value="">— Не выбран —</option>' + "".join(
            f'<option value="{html.escape(s["id"])}">{html.escape(s["name"])}</option>' for s in tuya_sensors
        )
        dev_blocks = []
        for idx, dev in enumerate(devices):
            dev_blocks.append(f"""<div class="dev">
<label><input type="checkbox" name="use_{idx}" value="1" checked> Подключить рекуператор</label>
<input type="hidden" name="id_{idx}" value="{html.escape(dev['id'])}">
<label>Название в Яндекс Доме</label>
<input type="text" name="name_{idx}" value="{html.escape(dev['name'])}">
<label>Источник CO₂ и климата</label>
<select name="src_{idx}">
  <option value="none">Нет датчика</option>
  <option value="internal">Встроенный датчик Prana</option>
  <option value="tuya">Внешний датчик Tuya</option>
</select>
<label>Внешний датчик Tuya (если выбран Tuya)</label>
<select name="sensor_{idx}">{sensor_opts}</select>
</div>""")

        body = f"""<h1>Выбор рекуператоров Prana</h1>
<form method="post" action="/oauth/authorize">
<input type="hidden" name="step" value="select">
<input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
<input type="hidden" name="state" value="{html.escape(state)}">
<input type="hidden" name="email" value="{html.escape(email)}">
<input type="hidden" name="password" value="{html.escape(password)}">
<input type="hidden" name="count" value="{len(devices)}">
{''.join(dev_blocks)}
<button type="submit">Подключить к Яндекс Дому</button>
</form>"""
        return _html_page("Выбор устройств Prana", body)

    count = int(form.get("count") or 0)
    user_id = _user_id_from_email(email)
    selected: list[dict[str, Any]] = []
    compact_devices: list[dict[str, Any]] = []
    for idx in range(count):
        if str(form.get(f"use_{idx}") or "") != "1":
            continue
        dev_id = str(form.get(f"id_{idx}") or "").strip()
        if not dev_id:
            continue
        dev_name = str(form.get(f"name_{idx}") or f"Prana {dev_id[:6]}").strip()
        co2_source = str(form.get(f"src_{idx}") or "none")
        sensor_id = str(form.get(f"sensor_{idx}") or "")
        selected.append({
            "id": dev_id,
            "name": dev_name,
            "co2_source": co2_source,
            "sensor_id": sensor_id,
            "auto_co2": True,
            "state": {"is_on": False, "speed": "low", "mini_heater": False, "defrost": False},
            "last_sensor": {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None},
        })
        compact_devices.append({
            "id": dev_id,
            "name": dev_name,
            "co2_source": co2_source,
            "sensor_id": sensor_id,
        })

    def _save_oauth_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
        old_by_id = {str(d.get("id")): d for d in cfg.get("devices", []) if isinstance(d, dict)}
        merged = []
        for item in selected:
            prev = old_by_id.get(item["id"])
            if prev and isinstance(prev.get("state"), dict):
                item["state"] = prev["state"]
            merged.append(item)
        return {"user_id": user_id, "email": email, "password": password, "devices": merged}

    update_device_configs_atomic(user_id, _save_oauth_cfg)
    append_log(user_id, "oauth_devices_linked", {"count": len(selected)})

    token_payload = {
        "user_id": user_id,
        "email": email,
        "password": password,
        "devices": compact_devices,
        "ts": int(time.time()),
    }
    code = pack_token(token_payload)
    if redirect_uri:
        sep = "&" if "?" in redirect_uri else "?"
        loc = f"{redirect_uri}{sep}code={urllib.parse.quote(code)}&state={urllib.parse.quote(state)}"
        return {"statusCode": 302, "headers": {"Location": loc}, "body": ""}
    return _html_page("Готово", f"<h1>Устройства подключены ({len(selected)})</h1><p>Код авторизации сформирован.</p>")


def handle_oauth_token(event: dict[str, Any]) -> dict[str, Any]:
    form = _parse_form_or_json(event)
    raw_code = str(form.get("code") or form.get("refresh_token") or "")
    session = unpack_token(raw_code)
    if not session or not session.get("user_id"):
        return {"statusCode": 400, "headers": {"Content-Type": "application/json"}, "body": json.dumps({"error": "invalid_grant"})}
    user_id = str(session["user_id"])
    email = str(session.get("email") or PRANA_EMAIL).strip()
    password = str(session.get("password") or PRANA_PASSWORD)
    if email and password:
        save_user_credentials(user_id, email, password, wait_timeout=1.5)
    token_payload = {
        "user_id": user_id,
        "email": email,
        "password": password,
        "devices": session.get("devices") if isinstance(session.get("devices"), list) else [],
        "ts": int(time.time()),
    }
    access_token = pack_token(token_payload)
    resp = {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": SETTINGS_TOKEN_TTL_SEC,
        "refresh_token": access_token,
    }
    return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(resp)}


def _format_prana_cmd_error(res: dict[str, Any] | None) -> str:
    if not isinstance(res, dict):
        return "нет ответа от обработчика"
    if res.get("error") == "prana_credentials_missing":
        return "не заданы логин/пароль Prana"
    if res.get("error"):
        return str(res.get("error"))
    steps = res.get("steps")
    if isinstance(steps, list) and steps:
        bad = [s for s in steps if isinstance(s, dict) and not s.get("ok", True)]
        target = bad[-1] if bad else (steps[-1] if isinstance(steps[-1], dict) else {})
        parts: list[str] = []
        if target.get("button") is not None:
            parts.append(f"кнопка {target.get('button')}")
        resp_obj = target.get("resp")
        err_txt = str(
            target.get("error")
            or target.get("msg")
            or (resp_obj.get("error") or resp_obj.get("message") if isinstance(resp_obj, dict) else "")
            or ""
        ).strip()
        if target.get("offline_or_timeout") or target.get("status") == 0:
            parts.append("устройство офлайн или таймаут облака Prana (HTTP 0)")
        elif target.get("status") is not None:
            parts.append(f"HTTP {target.get('status')}")
        if err_txt:
            parts.append(err_txt)
        if parts:
            return ", ".join(parts)
    return "облако Prana отклонило запрос или не ответило"


def _load_ico_bytes() -> bytes:
    ico_path = Path(__file__).resolve().parent / "assets" / "prana.ico"
    if ico_path.is_file():
        return ico_path.read_bytes()
    return b""


def _serve_pwa_asset(q_params: dict[str, str]) -> dict[str, Any] | None:
    if q_params.get("manifest") == "1":
        manifest = {
            "name": "Prana Управление",
            "short_name": "Prana",
            "start_url": "/settings?tab=control",
            "scope": "/settings",
            "display": "standalone",
            "background_color": "#f7f8fa",
            "theme_color": "#1f6feb",
            "icons": [
                {"src": "/settings?icon=192", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": "/settings?icon=512", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            ],
        }
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/manifest+json; charset=utf-8"},
            "body": json.dumps(manifest, ensure_ascii=False),
        }
    icon_q = q_params.get("icon")
    if icon_q in ("ico", "192", "512", "180"):
        if icon_q == "ico":
            ico_bytes = _load_ico_bytes()
            if not ico_bytes:
                return {"statusCode": 404, "headers": {"Content-Type": "text/plain; charset=utf-8"}, "body": "icon_not_found"}
            return {
                "statusCode": 200,
                "headers": {"Content-Type": "image/x-icon", "Cache-Control": "public, max-age=86400"},
                "body": base64.b64encode(ico_bytes).decode("ascii"),
                "isBase64Encoded": True,
            }
        png_name = "prana-512.png" if icon_q == "512" else "prana-192.png"
        png_path = Path(__file__).resolve().parent / "assets" / png_name
        if not png_path.is_file():
            return {"statusCode": 404, "headers": {"Content-Type": "text/plain; charset=utf-8"}, "body": "icon_not_found"}
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "image/png", "Cache-Control": "public, max-age=86400"},
            "body": base64.b64encode(png_path.read_bytes()).decode("ascii"),
            "isBase64Encoded": True,
        }
    if q_params.get("sw") == "1":
        sw_js = (
            "self.addEventListener('install', function(){self.skipWaiting();});"
            "self.addEventListener('activate', function(e){e.waitUntil(self.clients.claim());});"
            "self.addEventListener('fetch', function(){});"
        )
        return {"statusCode": 200, "headers": {"Content-Type": "application/javascript; charset=utf-8"}, "body": sw_js}
    return None


def _authenticate_settings_request(
    method: str,
    form: dict[str, Any],
    cookies: dict[str, str],
) -> tuple[dict[str, Any] | None, dict[str, str], list[dict[str, Any]], dict[str, Any] | None]:
    if method == "POST" and form.get("action") == "logout":
        clear_cookie = f"{SETTINGS_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax"
        return None, {}, [], _html_page(
            "Настройки Prana",
            '<h1>Вы вышли из настроек</h1><p><a href="/settings">Войти снова</a></p>',
            {"Set-Cookie": clear_cookie},
        )
    auth_cookie = unpack_token(cookies.get(SETTINGS_COOKIE_NAME, ""))
    extra_headers: dict[str, str] = {}
    if auth_cookie and auth_cookie.get("user_id"):
        return auth_cookie, extra_headers, [], None
    if method == "POST" and form.get("action") == "login":
        email = str(form.get("email") or "").strip()
        password = str(form.get("password") or "")
        login_devices = fetch_prana_devices(email, password)
        if not login_devices:
            return None, {}, [], _html_page(
                "Вход в настройки Prana",
                """<h1>Настройки моста Prana</h1>
<div class="err">Неверный логин или пароль Prana.</div>
<form method="post" action="/settings">
<input type="hidden" name="action" value="login">
<label>Email</label><input type="email" name="email" required>
<label>Пароль</label><input type="password" name="password" required>
<button type="submit">Войти</button>
</form>""",
            )
        user_id = _user_id_from_email(email)
        save_user_credentials(user_id, email, password, wait_timeout=2.0)
        cookie_val = pack_token({"user_id": user_id, "email": email, "password": password, "ts": int(time.time())})
        extra_headers["Set-Cookie"] = f"{SETTINGS_COOKIE_NAME}={cookie_val}; Path=/; Max-Age={SETTINGS_TOKEN_TTL_SEC}; HttpOnly; Secure; SameSite=Lax"
        return {"user_id": user_id, "email": email, "password": password}, extra_headers, login_devices, None
    return None, {}, [], _html_page(
        "Вход в настройки Prana",
        """<h1>Настройки моста Prana</h1>
<form method="post" action="/settings">
<input type="hidden" name="action" value="login">
<label>Email от облака Prana</label><input type="email" name="email" required>
<label>Пароль</label><input type="password" name="password" required>
<button type="submit">Войти</button>
</form>""",
    )


def _handle_post_save(
    user_id: str,
    form: dict[str, Any],
    cfg: dict[str, Any],
    cookie_email: str,
    cookie_pass: str,
) -> tuple[dict[str, Any], str]:
    devices = cfg.get("devices", [])

    def _apply_settings(cur: dict[str, Any]) -> dict[str, Any]:
        devs = cur.get("devices") if cur.get("devices") else devices
        for idx, dev in enumerate(devs):
            src = str(form.get(f"src_{idx}") or dev.get("co2_source") or "none")
            sensor_id = str(form.get(f"sensor_{idx}") or "")
            if src != dev.get("co2_source") or sensor_id != dev.get("sensor_id"):
                dev["last_sensor"] = {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None}
            dev["co2_source"] = src
            dev["sensor_id"] = sensor_id if src == "tuya" else ""
        cur["devices"] = devs
        if cookie_email and cookie_pass:
            cur["email"] = cookie_email
            cur["password"] = cookie_pass
        return cur

    new_cfg, ok_cfg = update_device_configs_atomic(user_id, _apply_settings)
    req_tz = str(form.get("tz_name") or "").strip()
    tz_err = ""
    if req_tz and req_tz != get_user_tz_name(user_id):
        try:
            ZoneInfo(req_tz)
            if save_user_timezone(user_id, req_tz, wait_timeout=2.0):
                append_log(user_id, "settings_timezone_updated", {"tz_name": req_tz}, level="info")
            else:
                tz_err = " не удалось сохранить часовой пояс в YDB"
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            tz_err = f" некорректный часовой пояс ({req_tz})"
    append_log(user_id, "settings_updated", {"count": len(new_cfg.get("devices", []))})
    if not ok_cfg:
        return new_cfg, _toast_html("err", "Ошибка записи привязок в YDB.")
    if tz_err:
        return new_cfg, _toast_html("err", f"Привязки сохранены, но возникла ошибка:{tz_err}.")
    return new_cfg, _toast_html("ok", "Привязки сохранены.")


def _handle_post_control_cmd(
    user_id: str,
    req_dev_id: str,
    target_dev: dict[str, Any],
    form: dict[str, Any],
    eff_email: str,
    eff_pass: str,
    cfg: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    power_cmd = str(form.get("power_cmd") or "").strip().lower()
    is_on_req = (power_cmd == "on") if power_cmd in ("on", "off") else None
    speed_req = str(form.get("speed_cmd") or "").strip() or None
    prog_raw = str(form.get("program_cmd") or "").strip().lower()
    heater_req = (prog_raw == "heat") if prog_raw in ("normal", "heat") else None
    if is_on_req is None and speed_req is None and heater_req is None:
        return cfg, _toast_html("err", "Не выбрана команда для отправки.")
    res = apply_prana_command(
        user_id,
        eff_email,
        eff_pass,
        target_dev,
        is_on=is_on_req,
        speed=speed_req,
        mini_heater=heater_req,
        manual=True,
    )
    new_cfg = load_device_configs(user_id, wait_timeout=2.0)
    if res.get("ok"):
        return new_cfg, _toast_html("ok", "Команда выполнена.")
    return new_cfg, _toast_html("err", f"Ошибка отправки команды в Prana: {_format_prana_cmd_error(res)}.")


def _handle_post_cycle_override(
    user_id: str,
    req_dev_id: str,
    target_dev: dict[str, Any],
    mode_cmd: str,
    eff_email: str,
    eff_pass: str,
    cfg: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    dev_name = str(target_dev.get("name") or req_dev_id).strip()
    rule = load_device_regulation_rule(user_id, req_dev_id, device_name=dev_name, ensure_row=False)
    win_s = normalize_hhmm(rule.get("window_start"))
    win_e = normalize_hhmm(rule.get("window_end"))
    user_tz = get_user_tz(user_id)
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(user_tz)
    target_boundary = "end" if mode_cmd == "cycle_start" else "start"
    until_dt = compute_next_window_boundary_utc(now_local, win_s, win_e, target_boundary)
    if until_dt is None:
        return cfg, _toast_html("err", "Для круглосуточного режима (24/7) границы окна не заданы.")
    until_iso = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    until_hhmm = until_dt.astimezone(user_tz).strftime("%H:%M")
    lh_cur = load_lookahead_state(user_id, req_dev_id)
    if mode_cmd == "cycle_start":
        new_lh = {
            **lh_cur,
            "hold_until": None,
            "last_target_speed": None if str(lh_cur.get("last_target_speed") or "") == "__OUT_OF_WINDOW__" else lh_cur.get("last_target_speed"),
            "window_override_mode": "force_in",
            "window_override_until": until_iso,
        }
        saved_ok = save_lookahead_state(user_id, req_dev_id, new_lh)
        append_log(user_id, "prana_window_override", {"device_id": req_dev_id, "mode": "force_in", "until": until_iso, "ok": saved_ok})
        if saved_ok:
            return cfg, _toast_html("ok", f"Цикл запущен досрочно (до {until_hhmm}).")
        return cfg, _toast_html("err", "Ошибка: не удалось сохранить состояние цикла в YDB.")

    off_err = ""
    new_cfg = cfg
    if bool((target_dev.get("state") or {}).get("is_on", False)):
        off_res = apply_prana_command(user_id, eff_email, eff_pass, target_dev, is_on=False, manual=True)
        if not off_res.get("ok"):
            off_err = _format_prana_cmd_error(off_res)
        new_cfg = load_device_configs(user_id, wait_timeout=2.0)
    new_lh = {
        **lh_cur,
        "hold_until": None,
        "window_reset_at": None,
        "last_target_speed": "__OUT_OF_WINDOW__",
        "window_override_mode": "force_out",
        "window_override_until": until_iso,
    }
    saved_ok = save_lookahead_state(user_id, req_dev_id, new_lh)
    append_log(user_id, "prana_window_override", {"device_id": req_dev_id, "mode": "force_out", "until": until_iso, "off_err": off_err or None, "ok": saved_ok})
    if saved_ok and not off_err:
        return new_cfg, _toast_html("ok", f"Цикл завершён досрочно (до {until_hhmm}).")
    if saved_ok:
        return new_cfg, _toast_html("err", f"Цикл завершён (до {until_hhmm}), но не удалось выключить Prana: {off_err}.")
    return new_cfg, _toast_html("err", "Ошибка: не удалось сохранить завершение цикла в YDB.")


def _handle_post_control_modes(
    user_id: str,
    req_dev_id: str,
    target_dev: dict[str, Any],
    form: dict[str, Any],
    eff_email: str,
    eff_pass: str,
    cfg: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    mode_cmd = str(form.get("mode_cmd") or "").strip().lower()
    if mode_cmd in ("vac_on", "vac_off"):
        vac_val = mode_cmd == "vac_on"
        off_err = ""
        if vac_val and bool((target_dev.get("state") or {}).get("is_on", False)):
            off_res = apply_prana_command(user_id, eff_email, eff_pass, target_dev, is_on=False, manual=True)
            if not off_res.get("ok"):
                off_err = _format_prana_cmd_error(off_res)
        save_applied_state(user_id, req_dev_id, {"vacation_mode": vac_val}, mark_command=False)
        new_cfg = load_device_configs(user_id, wait_timeout=2.0)
        if off_err:
            return new_cfg, _toast_html("err", f"Режим «Отпуск» включён, но не удалось выключить Prana: {off_err}.")
        return new_cfg, _toast_html("ok", "Режим «Отпуск» включён." if vac_val else "Режим «Отпуск» выключен.")
    if mode_cmd in ("cycle_start", "cycle_stop"):
        return _handle_post_cycle_override(user_id, req_dev_id, target_dev, mode_cmd, eff_email, eff_pass, cfg)
    return cfg, _toast_html("err", f"Неизвестная команда режима: {mode_cmd or '—'}.")


def _handle_post_control_params(
    user_id: str,
    req_dev_id: str,
    target_dev: dict[str, Any],
    form: dict[str, Any],
) -> str:
    dev_name = str(target_dev.get("name") or req_dev_id).strip()
    rule = load_device_regulation_rule(user_id, req_dev_id, device_name=dev_name, ensure_row=True)
    raw_ws = str(form.get("win_start") or "").strip()
    raw_we = str(form.get("win_end") or "").strip()
    win_s = normalize_hhmm(raw_ws)
    win_e = normalize_hhmm(raw_we)
    val_errs: list[str] = []
    if (raw_ws and not win_s) or (raw_we and not win_e):
        val_errs.append("некорректный формат времени окна (ожидается HH:MM)")
    elif bool(win_s) != bool(win_e):
        val_errs.append("укажите обе границы окна регулирования или очистите оба поля")
    else:
        rule["window_start"] = win_s
        rule["window_end"] = win_e
    rule["device_name"] = dev_name
    if "yellow_ppm" in form:
        try:
            yp = float(form.get("yellow_ppm") or 0)
            if math.isfinite(yp) and 400 <= yp <= 2000:
                rule["yellow_ppm"] = round(yp)
            else:
                val_errs.append("Жёлтый порог должен быть 400–2000 ppm")
        except (TypeError, ValueError):
            val_errs.append("некорректный Жёлтый порог")
    if "red_ppm" in form:
        try:
            rp = float(form.get("red_ppm") or 0)
            y_cur = float(rule.get("yellow_ppm") or 700)
            if math.isfinite(rp) and rp > y_cur and rp <= 3000:
                rule["red_ppm"] = round(rp)
            else:
                val_errs.append(f"Красный порог должен быть от {int(y_cur) + 1} до 3000 ppm")
        except (TypeError, ValueError):
            val_errs.append("некорректный Красный порог")
    if "hysteresis_ppm" in form:
        try:
            hp = float(form.get("hysteresis_ppm") or 0)
            if math.isfinite(hp) and 10 <= hp <= 300:
                rule["hysteresis_ppm"] = round(hp)
            else:
                val_errs.append("гистерезис должен быть 10–300 ppm")
        except (TypeError, ValueError):
            val_errs.append("некорректный гистерезис")
    if val_errs:
        return _toast_html("err", f"Параметры не сохранены: {'; '.join(val_errs)}.")
    if not save_device_regulation_rule(rule, wait_timeout=2.0):
        return _toast_html("err", "Ошибка: не удалось сохранить параметры контура в YDB.")
    return _toast_html("ok", "Параметры контура сохранены.")


def _dispatch_settings_post(
    user_id: str,
    post_action: str,
    req_dev_id: str,
    form: dict[str, Any],
    cfg: dict[str, Any],
    cookie_email: str,
    cookie_pass: str,
    eff_email: str,
    eff_pass: str,
) -> tuple[dict[str, Any], str, str]:
    if post_action == "save":
        new_cfg, notice = _handle_post_save(user_id, form, cfg, cookie_email, cookie_pass)
        return new_cfg, "settings", notice
    if post_action in ("control_cmd", "control_modes", "control_params", "control_apply_profile", "profile_save"):
        post_tab = "profiles" if post_action in ("control_apply_profile", "profile_save", "control_params") else "control"
        devs_now = cfg.get("devices", [])
        target_dev = next((d for d in devs_now if str(d.get("id") or "").strip() == req_dev_id), None)
        if not target_dev:
            return cfg, post_tab, _toast_html("err", "Устройство не привязано или не найдено.")
        if post_action == "control_cmd":
            new_cfg, notice = _handle_post_control_cmd(user_id, req_dev_id, target_dev, form, eff_email, eff_pass, cfg)
            return new_cfg, post_tab, notice
        if post_action == "control_modes":
            new_cfg, notice = _handle_post_control_modes(user_id, req_dev_id, target_dev, form, eff_email, eff_pass, cfg)
            return new_cfg, post_tab, notice
        if post_action == "control_apply_profile":
            profile_id = str(form.get("profile_id") or "").strip()
            ok_p, prof_label = apply_prana_room_profile(user_id, req_dev_id, profile_id, wait_timeout=1.5)
            notice = _toast_html("ok", f"Профиль «{prof_label}» применён.") if ok_p else _toast_html("err", f"Не удалось применить профиль ({prof_label}).")
            return cfg, post_tab, notice
        if post_action == "profile_save":
            prof_name = str(form.get("profile_name") or "").strip()
            prof_desc = str(form.get("description") or "").strip()
            ok_p, prof_label, _ = save_prana_room_profile(user_id, req_dev_id, prof_name, prof_desc, wait_timeout=1.5)
            notice = _toast_html("ok", f"Профиль «{prof_label}» сохранён в БД.") if ok_p else _toast_html("err", f"Не удалось сохранить профиль ({prof_label}).")
            return cfg, post_tab, notice
        return cfg, post_tab, _handle_post_control_params(user_id, req_dev_id, target_dev, form)
    return cfg, "", ""



_SETTINGS_CACHE_TTL_SEC = 25.0
_SETTINGS_TABLE_CACHE: dict[tuple[str, str, str], tuple[float, Any]] = {}
_SETTINGS_CACHE_LOCK = threading.Lock()


def _settings_cache_get(kind: str, user_id: str, sub_key: str, loader: Any) -> Any:
    key = (kind, user_id, sub_key)
    now = time.monotonic()
    with _SETTINGS_CACHE_LOCK:
        entry = _SETTINGS_TABLE_CACHE.get(key)
        if entry is not None and (now - entry[0]) < _SETTINGS_CACHE_TTL_SEC:
            return copy.deepcopy(entry[1])
    val = loader()
    with _SETTINGS_CACHE_LOCK:
        _SETTINGS_TABLE_CACHE[key] = (time.monotonic(), copy.deepcopy(val))
    return val


def _invalidate_settings_cache(user_id: str) -> None:
    with _SETTINGS_CACHE_LOCK:
        for k in [k for k in _SETTINGS_TABLE_CACHE if k[1] == user_id]:
            del _SETTINGS_TABLE_CACHE[k]


def _get_cached_device_configs(user_id: str, known_creds: tuple[str, str] | None) -> dict[str, Any]:
    def _load() -> dict[str, Any]:
        try:
            return load_device_configs(user_id, wait_timeout=2.5, known_credentials=known_creds)
        except TypeError:
            return load_device_configs(user_id, wait_timeout=2.5)
    return _settings_cache_get("cfg", user_id, "", _load)

_TUYA_SENSORS_CACHE_TTL_SEC = 90.0
_TUYA_SENSORS_CACHE: dict[str, Any] = {"ts": 0.0, "items": None}
_TUYA_SENSORS_LOCK = threading.Lock()


def _get_cached_tuya_co2_sensors(force_refresh: bool = False) -> list[dict[str, Any]]:
    now = time.monotonic()
    if not force_refresh:
        with _TUYA_SENSORS_LOCK:
            cached = _TUYA_SENSORS_CACHE.get("items")
            if cached is not None and (now - float(_TUYA_SENSORS_CACHE.get("ts") or 0.0)) < _TUYA_SENSORS_CACHE_TTL_SEC:
                return list(cached)
    items = list_tuya_co2_sensors()
    with _TUYA_SENSORS_LOCK:
        _TUYA_SENSORS_CACHE["items"] = list(items)
        _TUYA_SENSORS_CACHE["ts"] = time.monotonic()
    return items


def _render_active_settings_tab(
    active_tab: str,
    user_id: str,
    devices_list: list[dict[str, Any]],
    req_dev_id: str,
    q_params: dict[str, str],
    active_tz_name: str,
    active_tz: ZoneInfo,
    local_time_str: str,
) -> str:
    if active_tab in ("control", "params", "profiles", "history"):
        if not devices_list:
            return _render_no_devices_notice()
        _, active_dev, active_dev_id = _select_active_device(devices_list, req_dev_id)
        dname = str((active_dev or {}).get("name") or active_dev_id)
        def _load_rule() -> dict[str, Any]:
            return _settings_cache_get(
                "rule", user_id, active_dev_id,
                lambda: load_device_regulation_rule(user_id, active_dev_id, device_name=dname, ensure_row=False),
            )
        if active_tab == "profiles":
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_rule = pool.submit(_load_rule) if active_dev_id else None
                f_prof = pool.submit(_settings_cache_get, "profiles", user_id, "", lambda: load_prana_room_profiles(user_id, wait_timeout=1.5))
                rules_by_id = {active_dev_id: f_rule.result()} if f_rule else {}
                profiles_pre = f_prof.result()
            return _render_profiles_tab(devices_list, rules_by_id, user_id, req_dev_id, active_tz, load_profiles_fn=lambda *_a, **_kw: profiles_pre)
        if active_tab == "history":
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_rule = pool.submit(_load_rule) if active_dev_id else None
                f_bounds = pool.submit(_settings_cache_get, "bounds", user_id, active_dev_id, lambda: load_co2_telemetry_bounds(user_id, active_dev_id, wait_timeout=1.5)) if active_dev_id else None
                rules_by_id = {active_dev_id: f_rule.result()} if f_rule else {}
                pre_bounds = f_bounds.result() if f_bounds else (None, None)
            return _render_history_tab(user_id, devices_list, rules_by_id, q_params, active_tz, load_bounds_fn=load_co2_telemetry_bounds, load_range_fn=load_co2_telemetry_range, preloaded_bounds=pre_bounds)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_rule = pool.submit(_load_rule) if active_dev_id else None
            f_lh = pool.submit(_settings_cache_get, "lookahead", user_id, active_dev_id, lambda: load_lookahead_state(user_id, active_dev_id, wait_timeout=1.5)) if active_dev_id else None
            rules_by_id = {active_dev_id: f_rule.result()} if f_rule else {}
            lookahead_by_id = {active_dev_id: f_lh.result()} if f_lh else {}
        if active_tab == "control":
            return _render_control_tab(devices_list, rules_by_id, lookahead_by_id, req_dev_id)
        return _render_device_params_tables(devices_list, rules_by_id, lookahead_by_id, active_tz, req_dev_id=req_dev_id)

    tz_options_html = _render_timezone_select(active_tz_name)
    force_tuya_refresh = str(q_params.get("refresh") or "").strip() == "1"
    tuya_sensors = _get_cached_tuya_co2_sensors(force_refresh=force_tuya_refresh)
    blocks = []
    for idx, dev in enumerate(devices_list):
        dev_id = str(dev.get("id") or "").strip()
        dev_name = str(dev.get("name") or dev_id)
        cur_src = str(dev.get("co2_source") or "none")
        cur_sensor = str(dev.get("sensor_id") or "")
        opts = ['<option value="">— Не выбран —</option>']
        for s in tuya_sensors:
            sel = "selected" if s["id"] == cur_sensor else ""
            opts.append(f'<option value="{html.escape(s["id"])}" {sel}>{html.escape(s["name"])}</option>')
        blocks.append(f"""<div class="dev">
<strong>{html.escape(dev_name)}</strong>
<label>Источник CO₂ и климата</label>
<select name="src_{idx}">
  <option value="none" {'selected' if cur_src == 'none' else ''}>Нет датчика</option>
  <option value="internal" {'selected' if cur_src == 'internal' else ''}>Встроенный датчик Prana</option>
  <option value="tuya" {'selected' if cur_src == 'tuya' else ''}>Внешний датчик Tuya</option>
</select>
<label>Внешний датчик Tuya</label>
<select name="sensor_{idx}">{''.join(opts)}</select>
</div>""")
    return f"""<form method="post" action="/settings">
<input type="hidden" name="action" value="save">
<div class="dev">
<label for="tz_name">Часовой пояс (для логов и окон времени)</label>
<select id="tz_name" name="tz_name">{tz_options_html}</select>
<div class="meta">Текущее время сервера в выбранном поясе: {html.escape(local_time_str)}</div>
</div>
{''.join(blocks) if blocks else '<p>Подключённые устройства не найдены.</p>'}
<button type="submit">Сохранить настройки</button>
</form>"""


def _bootstrap_login_devices(
    user_id: str,
    cfg: dict[str, Any],
    login_devices: list[dict[str, Any]],
    cookie_email: str,
    cookie_pass: str,
) -> dict[str, Any]:
    if cfg.get("devices") or not login_devices:
        return cfg
    cfg["devices"] = [
        {
            "id": d["id"],
            "name": d["name"],
            "co2_source": "none",
            "sensor_id": "",
            "auto_co2": True,
            "vacation_mode": False,
            "state": {"is_on": False, "speed": "low", "mini_heater": False, "defrost": False},
            "last_sensor": {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None},
        }
        for d in login_devices
    ]
    cfg["email"] = cookie_email
    cfg["password"] = cookie_pass
    save_device_configs_async(user_id, cfg)
    return cfg


def _render_settings_tabs_bar(active_tab: str, dev_suffix: str) -> str:
    tabs = (
        ("control", "Управление", dev_suffix),
        ("params", "Параметры", dev_suffix),
        ("profiles", "Профили", dev_suffix),
        ("history", "История", dev_suffix),
        ("settings", "Настройки", ""),
    )
    links = []
    for tid, lbl, sfx in tabs:
        cls = "tab active" if active_tab == tid else "tab"
        pwa_attr = ' data-pwa-hide="1"' if tid in ("params", "profiles") else ""
        links.append(f'<a class="{cls}"{pwa_attr} href="/settings?tab={tid}{sfx}">{lbl}</a>')
    return '<div class="tabs">' + "".join(links) + "</div>"


def handle_settings(event: dict[str, Any]) -> dict[str, Any]:
    q_params = _query_params(event)
    asset_res = _serve_pwa_asset(q_params)
    if asset_res is not None:
        return asset_res

    method = str(event.get("httpMethod") or "GET").upper()
    form = _parse_form_or_json(event) if method == "POST" else {}
    auth_cookie, extra_headers, login_devices, auth_res = _authenticate_settings_request(method, form, _cookies(event))
    if auth_res is not None or not auth_cookie:
        return auth_res or _html_page("Вход в настройки Prana", "")

    user_id = str(auth_cookie["user_id"])
    cookie_email = str(auth_cookie.get("email") or "").strip()
    cookie_pass = str(auth_cookie.get("password") or "")
    if login_devices and cookie_email and cookie_pass:
        save_user_credentials(user_id, cookie_email, cookie_pass, wait_timeout=1.5)

    if method == "POST" or str(q_params.get("refresh") or "").strip() == "1" or login_devices:
        _invalidate_settings_cache(user_id)
    known_creds = (cookie_email, cookie_pass) if (cookie_email and cookie_pass) else None
    raw_cfg = _get_cached_device_configs(user_id, known_creds)
    cfg = _bootstrap_login_devices(
        user_id, raw_cfg, login_devices, cookie_email, cookie_pass
    )
    post_action = str(form.get("action") or "").strip() if method == "POST" else ""
    req_dev_id = str(q_params.get("device_id") or form.get("device_id") or "").strip()
    eff_email = str(cfg.get("email") or cookie_email or PRANA_EMAIL).strip()
    eff_pass = str(cfg.get("password") or cookie_pass or PRANA_PASSWORD)

    notice, post_tab = "", ""
    if method == "POST":
        cfg, post_tab, notice = _dispatch_settings_post(
            user_id, post_action, req_dev_id, form, cfg, cookie_email, cookie_pass, eff_email, eff_pass
        )
        _invalidate_settings_cache(user_id)

    raw_tab = post_tab or str(q_params.get("tab") or "").strip().lower()
    active_tab = raw_tab if raw_tab in ("control", "params", "profiles", "history", "settings") else "settings"
    active_tz_raw = get_user_tz(user_id)
    active_tz = active_tz_raw if isinstance(active_tz_raw, ZoneInfo) else ZoneInfo("UTC")
    local_time_str = datetime.now(active_tz_raw).strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    dev_suffix = f"&device_id={urllib.parse.quote(req_dev_id)}" if req_dev_id else ""

    main_html = _render_active_settings_tab(
        active_tab, user_id, cfg.get("devices", []), req_dev_id, q_params, get_user_tz_name(user_id), active_tz, local_time_str
    )
    body = f"""<h1>Настройки устройств Prana</h1>
<p class="meta">Пользователь: <code>{html.escape(user_id)}</code></p>
<p class="meta">Локальное время: <code>{html.escape(local_time_str)}</code></p>
{_render_settings_tabs_bar(active_tab, dev_suffix)}
{notice}
{main_html}
<form class="logout-form" method="post" action="/settings">
<input type="hidden" name="action" value="logout">
<button type="submit" class="sec">Выйти</button>
</form>"""
    return _html_page("Настройки устройств Prana", body, extra_headers)
# BUILD_END: bld-20261216T0913Z-6a1b2c3d | src/yandex_oauth.py | add 25s TTL table cache for /settings with POST/refresh invalidation
