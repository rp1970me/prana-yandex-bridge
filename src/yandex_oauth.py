# FILE_BUILD: bld-20261210T0848Z-7c4e9b21 | src/yandex_oauth.py
import base64
import hashlib
import hmac
import html
import json
import os
import time
import urllib.parse
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from config import PRANA_EMAIL, PRANA_PASSWORD, SECRET_KEY, SUPPORTED_TIMEZONES
from sensors import fetch_prana_devices, list_tuya_co2_sensors
from storage import (
    append_log,
    get_user_tz,
    get_user_tz_name,
    load_device_configs,
    load_device_regulation_rule,
    normalize_hhmm,
    save_device_configs_async,
    save_device_regulation_rule,
    save_user_credentials,
    save_user_timezone,
    update_device_configs_atomic,
)


def _keystream(salt: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(
            SECRET_KEY.encode("utf-8"),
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
    mac = hmac.new(SECRET_KEY.encode("utf-8"), salt + cipher, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(salt + mac + cipher).decode("ascii")


def unpack_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    try:
        blob = base64.urlsafe_b64decode(token.strip().encode("ascii"))
        if len(blob) < 33:
            return None
        salt, mac, cipher = blob[:16], blob[16:32], blob[32:]
        expected = hmac.new(SECRET_KEY.encode("utf-8"), salt + cipher, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            return None
        raw = bytes(a ^ b for a, b in zip(cipher, _keystream(salt, len(cipher))))
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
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
        except Exception:
            return None, False

    if isinstance(body_raw, str):
        s = body_raw.strip()
        if not s:
            return ({}, True) if allow_form_qs else (dict(event), True)

        if not allow_form_qs or s.startswith("{") or s.startswith("["):
            try:
                parsed = json.loads(s)
                return (parsed if isinstance(parsed, dict) else {}), True
            except Exception:
                return None, False

        try:
            parsed = {
                k: v[0] if len(v) == 1 else v
                for k, v in urllib.parse.parse_qs(s, keep_blank_values=True).items()
            }
            return parsed, True
        except Exception:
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


def _html_page(title: str, body_html: str, extra_headers: dict[str, str] | None = None) -> dict[str, Any]:
    page = f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;max-width:560px;margin:24px auto;padding:0 16px;background:#f7f8fa;color:#1f2328}}
.card{{background:#fff;border:1px solid #d0d7de;border-radius:12px;padding:20px;box-shadow:0 2px 8px rgba(0,0,0,.04)}}
h1{{font-size:20px;margin:0 0 16px}}
label{{display:block;font-size:13px;font-weight:600;margin:12px 0 4px}}
input[type=text],input[type=password],input[type=email],input[type=time],select{{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #d0d7de;border-radius:8px;font-size:14px}}
.row{{display:grid;grid-template-columns:1fr 1fr;gap:8px}}
.meta{{font-size:12px;color:#57606a;margin-top:4px}}
.dev{{border:1px solid #e5e8ec;border-radius:10px;padding:12px;margin:12px 0;background:#fbfcfd}}
button{{margin-top:16px;width:100%;padding:11px;border:0;border-radius:8px;background:#1f6feb;color:#fff;font-size:15px;font-weight:600;cursor:pointer}}
button.sec{{background:#6e7781}}
.err{{color:#cf222e;font-size:13px;margin-bottom:10px}}
.ok{{color:#1a7f37;font-size:13px;margin-bottom:10px}}
</style>
</head>
<body><div class="card">{body_html}</div></body>
</html>"""
    headers = {"Content-Type": "text/html; charset=utf-8", **(extra_headers or {})}
    return {"statusCode": 200, "headers": headers, "body": page}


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
        "expires_in": 31536000,
        "refresh_token": access_token,
    }
    return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(resp)}


def _render_timezone_select(active_tz_name: str) -> str:
    options_list = list(SUPPORTED_TIMEZONES)
    if active_tz_name and active_tz_name not in options_list:
        options_list.insert(0, active_tz_name)
    opts_html = []
    for tz_item in options_list:
        sel = "selected" if tz_item == active_tz_name else ""
        opts_html.append(f'<option value="{html.escape(tz_item)}" {sel}>{html.escape(tz_item)}</option>')
    return "".join(opts_html)


def handle_settings(event: dict[str, Any]) -> dict[str, Any]:
    method = str(event.get("httpMethod") or "GET").upper()
    cookies = _cookies(event)
    auth_cookie = unpack_token(cookies.get("prana_settings_auth", ""))
    form = _parse_form_or_json(event) if method == "POST" else {}

    if method == "POST" and form.get("action") == "logout":
        clear_cookie = "prana_settings_auth=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax"
        return _html_page(
            "Настройки Prana",
            '<h1>Вы вышли из настроек</h1><p><a href="/settings">Войти снова</a></p>',
            {"Set-Cookie": clear_cookie},
        )

    extra_headers: dict[str, str] = {}
    notice = ""
    login_devices: list[dict[str, Any]] = []
    if not auth_cookie or not auth_cookie.get("user_id"):
        if method == "POST" and form.get("action") == "login":
            email = str(form.get("email") or "").strip()
            password = str(form.get("password") or "")
            login_devices = fetch_prana_devices(email, password)
            if not login_devices:
                return _html_page(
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
            extra_headers["Set-Cookie"] = f"prana_settings_auth={cookie_val}; Path=/; Max-Age=31536000; HttpOnly; Secure; SameSite=Lax"
            auth_cookie = {"user_id": user_id, "email": email, "password": password}
        else:
            return _html_page(
                "Вход в настройки Prana",
                """<h1>Настройки моста Prana</h1>
<form method="post" action="/settings">
<input type="hidden" name="action" value="login">
<label>Email от облака Prana</label><input type="email" name="email" required>
<label>Пароль</label><input type="password" name="password" required>
<button type="submit">Войти</button>
</form>""",
            )

    user_id = str(auth_cookie["user_id"])
    cookie_email = str(auth_cookie.get("email") or "").strip()
    cookie_pass = str(auth_cookie.get("password") or "")
    if cookie_email and cookie_pass:
        save_user_credentials(user_id, cookie_email, cookie_pass, wait_timeout=1.5)

    cfg = load_device_configs(user_id, wait_timeout=2.5)
    if not cfg.get("devices") and login_devices:
        cfg["devices"] = [
            {
                "id": d["id"],
                "name": d["name"],
                "co2_source": "none",
                "sensor_id": "",
                "auto_co2": True,
                "state": {"is_on": False, "speed": "low", "mini_heater": False, "defrost": False},
                "last_sensor": {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None},
            }
            for d in login_devices
        ]
        cfg["email"] = cookie_email
        cfg["password"] = cookie_pass
        save_device_configs_async(user_id, cfg)

    if method == "POST" and form.get("action") == "save":
        devices = cfg.get("devices", [])

        def _apply_settings(cur: dict[str, Any]) -> dict[str, Any]:
            devs = cur.get("devices") if cur.get("devices") else devices
            for idx, dev in enumerate(devs):
                src = str(form.get(f"src_{idx}") or dev.get("co2_source") or "none")
                sensor_id = str(form.get(f"sensor_{idx}") or "")
                auto_co2 = str(form.get(f"auto_{idx}") or "") == "1"
                if src != dev.get("co2_source") or sensor_id != dev.get("sensor_id"):
                    dev["last_sensor"] = {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None}
                dev["co2_source"] = src
                dev["sensor_id"] = sensor_id if src == "tuya" else ""
                dev["auto_co2"] = auto_co2
            cur["devices"] = devs
            if cookie_email and cookie_pass:
                cur["email"] = cookie_email
                cur["password"] = cookie_pass
            return cur

        cfg, _ = update_device_configs_atomic(user_id, _apply_settings)
        for idx, dev in enumerate(cfg.get("devices", [])):
            dev_id = str(dev.get("id") or "").strip()
            if not dev_id:
                continue
            dev_name = str(dev.get("name") or dev_id).strip()
            win_start = normalize_hhmm(form.get(f"win_start_{idx}"))
            win_end = normalize_hhmm(form.get(f"win_end_{idx}"))
            rule = load_device_regulation_rule(user_id, dev_id, device_name=dev_name, ensure_row=True)
            rule["device_name"] = dev_name
            rule["window_start"] = win_start
            rule["window_end"] = win_end
            save_device_regulation_rule(rule, wait_timeout=2.0)
        req_tz = str(form.get("tz_name") or "").strip()
        if req_tz and req_tz != get_user_tz_name(user_id):
            try:
                ZoneInfo(req_tz)
                if save_user_timezone(user_id, req_tz, wait_timeout=2.0):
                    append_log(user_id, "settings_timezone_updated", {"tz_name": req_tz}, level="info")
            except Exception:
                pass
        append_log(user_id, "settings_updated", {"count": len(cfg.get("devices", []))})
        notice = '<div class="ok">Настройки сохранены.</div>'

    active_tz_name = get_user_tz_name(user_id)
    now_local = datetime.now(get_user_tz(user_id))
    tz_options_html = _render_timezone_select(active_tz_name)
    tuya_sensors = list_tuya_co2_sensors()
    blocks = []
    for idx, dev in enumerate(cfg.get("devices", [])):
        dev_id = str(dev.get("id") or "").strip()
        dev_name = str(dev.get("name") or dev_id)
        cur_src = str(dev.get("co2_source") or "none")
        cur_sensor = str(dev.get("sensor_id") or "")
        auto_checked = "checked" if bool(dev.get("auto_co2", True)) else ""
        rule = load_device_regulation_rule(user_id, dev_id, device_name=dev_name, ensure_row=False)
        win_start = str(rule.get("window_start") or "")
        win_end = str(rule.get("window_end") or "")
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
<div class="row">
  <div>
    <label>Начало окна регулирования</label>
    <input type="time" name="win_start_{idx}" value="{html.escape(win_start)}">
  </div>
  <div>
    <label>Конец окна регулирования</label>
    <input type="time" name="win_end_{idx}" value="{html.escape(win_end)}">
  </div>
</div>
<div class="meta">Оставьте оба поля пустыми для круглосуточной работы (24/7).</div>
<label><input type="checkbox" name="auto_{idx}" value="1" {auto_checked}> Автоматически регулировать скорость по CO₂</label>
</div>""")

    body = f"""<h1>Настройки устройств Prana</h1>
{notice}
<form method="post" action="/settings">
<input type="hidden" name="action" value="save">
<div class="dev">
<label for="tz_name">Часовой пояс (для логов и окон времени)</label>
<select id="tz_name" name="tz_name">{tz_options_html}</select>
<div class="meta">Текущее время сервера в выбранном поясе: {html.escape(now_local.strftime('%Y-%m-%d %H:%M (%Z)'))}</div>
</div>
{''.join(blocks) if blocks else '<p>Подключённые устройства не найдены.</p>'}
<button type="submit">Сохранить настройки</button>
</form>
<form method="post" action="/settings">
<input type="hidden" name="action" value="logout">
<button type="submit" class="sec">Выйти</button>
</form>"""
    return _html_page("Настройки устройств Prana", body, extra_headers)
# BUILD_END: bld-20261210T0848Z-7c4e9b21 | src/yandex_oauth.py | add ZoneInfo timezone selector to /settings
