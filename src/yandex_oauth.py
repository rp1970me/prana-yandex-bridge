# FILE_BUILD: bld-20261210T1250Z-5b9d3e21 | src/yandex_oauth.py
import base64
import hashlib
import hmac
import html
import json
import math
import os
import time
import urllib.parse
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from config import PRANA_EMAIL, PRANA_PASSWORD, SECRET_KEY, SUPPORTED_TIMEZONES
from sensors import fetch_prana_devices, list_tuya_co2_sensors
from storage import (
    append_log,
    get_user_tz,
    get_user_tz_name,
    load_co2_telemetry_bounds,
    load_co2_telemetry_range,
    load_device_configs,
    load_device_regulation_rule,
    load_lookahead_state,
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
body{{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;max-width:600px;margin:24px auto;padding:0 16px;background:#f7f8fa;color:#1f2328}}
.card{{background:#fff;border:1px solid #d0d7de;border-radius:12px;padding:20px;box-shadow:0 2px 8px rgba(0,0,0,.04)}}
h1{{font-size:20px;margin:0 0 14px}}
h2{{font-size:15px;margin:16px 0 8px;color:#0969da}}
label{{display:block;font-size:13px;font-weight:600;margin:12px 0 4px}}
input[type=text],input[type=password],input[type=email],input[type=time],input[type=date],select{{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #d0d7de;border-radius:8px;font-size:14px}}
.row{{display:grid;grid-template-columns:1fr 1fr;gap:8px}}
.meta{{font-size:12px;color:#57606a;margin-top:4px}}
.dev{{border:1px solid #e5e8ec;border-radius:10px;padding:12px;margin:12px 0;background:#fbfcfd}}
button{{margin-top:16px;width:100%;padding:11px;border:0;border-radius:8px;background:#1f6feb;color:#fff;font-size:15px;font-weight:600;cursor:pointer}}
button.sec{{background:#6e7781}}
.err{{color:#cf222e;font-size:13px;margin-bottom:10px}}
.ok{{color:#1a7f37;font-size:13px;margin-bottom:10px}}
.tabs{{display:flex;gap:8px;margin:12px 0 14px;border-bottom:1px solid #d0d7de;padding-bottom:8px}}
.tab{{font-size:13px;font-weight:600;padding:6px 12px;border-radius:6px;text-decoration:none;color:#57606a;background:#f6f8fa;border:1px solid #d0d7de}}
.tab.active{{color:#fff;background:#1f6feb;border-color:#1f6feb}}
.tbl-wrap{{overflow-x:auto}}
.ptbl{{width:100%;border-collapse:collapse;margin:8px 0 16px;font-size:11px;line-height:1.35}}
.ptbl th,.ptbl td{{border:1px solid #d0d7de;padding:4px 6px;text-align:left;vertical-align:top}}
.ptbl th{{background:#f6f8fa;font-size:11px;font-weight:600}}
.ptbl tr.sec td{{background:#f0f3f6;font-weight:600;font-size:10.5px;color:#24292f}}
.ptbl code{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;white-space:nowrap}}
.ptbl td.val{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:10.5px;white-space:nowrap}}
.ptbl td.desc{{font-size:11px;color:#424a53;word-break:break-word}}
.hist-box{{border:1px solid #d0d7de;border-radius:10px;padding:12px;margin:10px 0 14px;background:#f6f8fa}}
.hist-sub{{font-size:11.5px;color:#57606a;margin:4px 0 10px}}
.hist-chart-wrap{{border:1px solid #d0d7de;border-radius:10px;padding:8px;background:#fff;margin-bottom:10px}}
.hist-legend{{display:flex;flex-wrap:wrap;gap:10px;font-size:10.5px;color:#57606a;margin:6px 4px 2px}}
.hist-legend span{{display:inline-flex;align-items:center;gap:4px}}
.leg-sw{{display:inline-block;width:10px;height:10px;border-radius:2px}}
.hist-stats{{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:8px}}
@media (max-width:520px){{.hist-stats{{grid-template-columns:repeat(2,1fr)}}}}
.stat-card{{border:1px solid #d0d7de;border-radius:8px;padding:8px 10px;background:#f6f8fa}}
.stat-lbl{{font-size:10px;color:#57606a;margin-bottom:2px}}
.stat-val{{font-size:13px;font-weight:700;color:#1f2328}}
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




def _fmt_num(val: Any, suffix: str = "", signed: bool = False, digits: int = 2) -> str:
    if val is None or isinstance(val, bool):
        return "—"
    try:
        num = float(val)
    except Exception:
        return "—"
    if not math.isfinite(num):
        return "—"
    if digits == 0:
        txt = f"{int(round(num)):+d}" if signed else f"{int(round(num))}"
    else:
        fmt = f"{{:{'+' if signed else ''}.{digits}f}}"
        txt = fmt.format(num).rstrip("0").rstrip(".")
        if txt in ("", "-", "+"):
            txt = "0"
    return f"{txt}{suffix}"


def _fmt_bool(val: Any) -> str:
    if val is None:
        return "—"
    return "true" if bool(val) else "false"


def _fmt_local_ts(ts_iso: Any, tz: ZoneInfo) -> str:
    s = str(ts_iso or "").strip()
    if not s:
        return "—"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return s
        return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        return s


def _render_device_params_tables(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    lookahead_by_id: dict[str, dict[str, Any]],
    active_tz: ZoneInfo,
) -> str:
    if not devices:
        return '<p class="meta">Нет подключённых устройств.</p>'

    ordered = sorted(
        devices,
        key=lambda d: (str(d.get("name") or "").lower(), str(d.get("id") or "")),
    )
    chunks: list[str] = []
    for dev in ordered:
        dev_id = str(dev.get("id") or "").strip()
        dev_name = str(dev.get("name") or dev_id or "Prana").strip()
        rule = rules_by_id.get(dev_id) or {}
        lh = lookahead_by_id.get(dev_id) or {}
        st = dev.get("state") if isinstance(dev.get("state"), dict) else {}
        ls = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}

        win_start = normalize_hhmm(rule.get("window_start"))
        win_end = normalize_hhmm(rule.get("window_end"))
        win_str = f"{win_start} – {win_end}" if (win_start and win_end) else "24/7"

        co2_str = f"{_fmt_num(ls.get('co2_ppm'), ' ppm', digits=0)} ({ls.get('co2_level') or '—'})"
        temp_hum = f"{_fmt_num(ls.get('temperature'), ' °C', digits=1)} / {_fmt_num(ls.get('humidity'), '%', digits=0)}"
        speeds_str = f"{rule.get('speed_green', 'low')} / {rule.get('speed_yellow', 'medium')} / {rule.get('speed_red', 'high')}"

        rows: list[tuple[str, str, str, bool]] = [
            ("Профиль и состояние (device_states)", "", "", True),
            ("co2_source", str(dev.get("co2_source") or "none"), "Источник данных CO₂ (none / internal / tuya)", False),
            ("sensor_id", str(dev.get("sensor_id") or "—"), "ID внешнего датчика Tuya", False),
            ("auto_co2", _fmt_bool(dev.get("auto_co2", True)), "Включено ли автоматическое регулирование по CO₂", False),
            ("is_on / speed", f"{_fmt_bool(st.get('is_on', False))} / {st.get('speed') or '—'}", "Текущее питание и скорость вентилятора", False),
            ("mini_heater", _fmt_bool(st.get("mini_heater", False)), "Состояние мини-догрева", False),
            ("co2_ppm / co2_level", co2_str, "Последние показания CO₂ и уровень", False),
            ("temperature / humidity", temp_hum, "Последние показания температуры и влажности", False),
            ("Правило регулирования (co2_regulation_rules)", "", "", True),
            ("predictive_enabled", _fmt_bool(rule.get("predictive_enabled", True)), "Упреждающее повышение скорости по тренду OLS", False),
            ("yellow_ppm / red_ppm", f"{_fmt_num(rule.get('yellow_ppm'), ' ppm', digits=0)} / {_fmt_num(rule.get('red_ppm'), ' ppm', digits=0)}", "Пороги перехода в жёлтую и красную зоны", False),
            ("hysteresis_ppm", _fmt_num(rule.get("hysteresis_ppm"), " ppm", digits=0), "Гистерезис при снижении уровня CO₂", False),
            ("window_start / window_end", win_str, "Разрешённое окно работы (пустые поля = 24/7)", False),
            ("speed_green / yellow / red", speeds_str, "Целевые пресеты скорости по зонам CO₂", False),
            ("min_hold_minutes", _fmt_num(rule.get("min_hold_minutes"), " мин", digits=0), "Удержание повышенной скорости от «пилы»", False),
            ("window_minutes / look_ahead", f"{_fmt_num(rule.get('window_minutes'), ' мин', digits=0)} / {_fmt_num(rule.get('look_ahead_minutes'), ' мин', digits=0)}", "Окно истории для OLS / горизонт прогноза", False),
            ("min_r2 / min_slope_ppm_h", f"{_fmt_num(rule.get('min_r2'), '', digits=2)} / {_fmt_num(rule.get('min_slope_ppm_h'), ' ppm/ч', digits=1)}", "Мин. достоверность R² и мин. скорость роста CO₂", False),
            ("min_points / ignore_neg", f"{_fmt_num(rule.get('min_points'), '', digits=0)} / {_fmt_bool(rule.get('ignore_negative_slope', True))}", "Мин. точек в окне / игнорировать спад CO₂", False),
            ("Состояние предиктора (co2_lookahead_state)", "", "", True),
            ("hold_until", _fmt_local_ts(lh.get("hold_until"), active_tz), "Время окончания блокировки снижения скорости", False),
            ("last_predictive_at", _fmt_local_ts(lh.get("last_predictive_at"), active_tz), "Время последнего срабатывания предиктора", False),
            ("last_slope_ppm_h", _fmt_num(lh.get("last_slope_ppm_h"), " ppm/ч", signed=True, digits=1), "Последняя оценённая скорость изменения CO₂", False),
            ("last_r2", _fmt_num(lh.get("last_r2"), "", digits=2), "Последний коэффициент достоверности тренда R²", False),
            ("last_predicted_co2", _fmt_num(lh.get("last_predicted_co2"), " ppm", digits=0), "Последний прогноз CO₂ на горизонте", False),
            ("last_eff_co2", _fmt_num(lh.get("last_eff_co2"), " ppm", digits=0), "Эффективный CO₂ (max от факта и прогноза)", False),
            ("last_target_speed", str(lh.get("last_target_speed") or "—"), "Последняя целевая скорость предиктора", False),
        ]

        tr_html: list[str] = []
        for var_name, val_str, desc_str, is_sec in rows:
            if is_sec:
                tr_html.append(f'<tr class="sec"><td colspan="3">{html.escape(var_name)}</td></tr>')
            else:
                tr_html.append(
                    f'<tr><td><code>{html.escape(var_name)}</code></td>'
                    f'<td class="val">{html.escape(val_str)}</td>'
                    f'<td class="desc">{html.escape(desc_str)}</td></tr>'
                )

        chunks.append(
            f'<h2>{html.escape(dev_name)} (<code>{html.escape(dev_id)}</code>)</h2>'
            '<div class="tbl-wrap"><table class="ptbl">'
            '<thead><tr><th>Переменная</th><th>Значение</th><th>Описание</th></tr></thead>'
            f'<tbody>{"".join(tr_html)}</tbody>'
            '</table></div>'
        )
    return "".join(chunks)


def _parse_hhmm_tuple(hhmm: str) -> tuple[int, int] | None:
    s = normalize_hhmm(hhmm)
    if not s:
        return None
    try:
        hh, mm = s.split(":")
        return int(hh), int(mm)
    except Exception:
        return None


def _telemetry_dt_to_interval_date(local_dt: datetime, win_start: str, win_end: str) -> date:
    st = _parse_hhmm_tuple(win_start)
    en = _parse_hhmm_tuple(win_end)
    if st and en and st > en:
        start_t = dt_time(st[0], st[1])
        if local_dt.time() >= start_t:
            return local_dt.date() + timedelta(days=1)
    return local_dt.date()


def _interval_bounds_for_date(
    target_date: date,
    win_start: str,
    win_end: str,
    active_tz: ZoneInfo,
) -> tuple[datetime, datetime, str]:
    st = _parse_hhmm_tuple(win_start)
    en = _parse_hhmm_tuple(win_end)
    if st and en:
        if st > en:
            start_local = datetime.combine(target_date - timedelta(days=1), dt_time(st[0], st[1]), tzinfo=active_tz)
            end_local = datetime.combine(target_date, dt_time(en[0], en[1]), tzinfo=active_tz)
        elif st < en:
            start_local = datetime.combine(target_date, dt_time(st[0], st[1]), tzinfo=active_tz)
            end_local = datetime.combine(target_date, dt_time(en[0], en[1]), tzinfo=active_tz)
        else:
            start_local = datetime.combine(target_date, dt_time(0, 0), tzinfo=active_tz)
            end_local = start_local + timedelta(days=1)
    else:
        start_local = datetime.combine(target_date, dt_time(0, 0), tzinfo=active_tz)
        end_local = start_local + timedelta(days=1)
    label = f"{start_local.strftime('%Y-%m-%d %H:%M')} — {end_local.strftime('%Y-%m-%d %H:%M')}"
    return start_local, end_local, label


def _render_co2_history_svg(
    points: list[dict[str, Any]],
    start_local: datetime,
    end_local: datetime,
    active_tz: ZoneInfo,
    yellow_ppm: float,
    red_ppm: float,
) -> tuple[str, dict[str, str]]:
    w, h = 560.0, 215.0
    ml, mr, mt, mb = 40.0, 12.0, 14.0, 26.0
    pw = w - ml - mr
    ph = h - mt - mb

    co2_vals: list[float] = []
    local_pts: list[tuple[datetime, float, bool]] = []
    for pt in points:
        raw_co2 = pt.get("co2_ppm")
        if raw_co2 is None or isinstance(raw_co2, bool):
            continue
        try:
            c_val = float(raw_co2)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(c_val) or c_val <= 0:
            continue
        dt_loc = pt["ts"].astimezone(active_tz)
        is_on = bool(pt.get("is_on", False))
        co2_vals.append(c_val)
        local_pts.append((dt_loc, c_val, is_on))

    all_vals = co2_vals + [yellow_ppm, red_ppm]
    y_min = max(350.0, math.floor((min(all_vals) - 50.0) / 100.0) * 100.0)
    y_max = math.ceil((max(all_vals) + 100.0) / 100.0) * 100.0
    if y_max <= y_min:
        y_max = y_min + 200.0

    total_sec = max(60.0, (end_local - start_local).total_seconds())

    def sx(dt_val: datetime) -> float:
        ratio = (dt_val - start_local).total_seconds() / total_sec
        ratio = max(0.0, min(1.0, ratio))
        return ml + ratio * pw

    def sy(val: float) -> float:
        ratio = (val - y_min) / (y_max - y_min)
        ratio = max(0.0, min(1.0, ratio))
        return mt + (1.0 - ratio) * ph

    svg_parts: list[str] = [
        f'<svg viewBox="0 0 {int(w)} {int(h)}" width="100%" style="display:block;height:auto" role="img" aria-label="График CO₂">',
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#e1e4e8" stroke-width="1"/>',
    ]

    # CO2 zones background bands
    y_yel = sy(yellow_ppm)
    y_red = sy(red_ppm)
    if mt + ph > y_yel:
        svg_parts.append(
            f'<rect x="{ml:.1f}" y="{y_yel:.1f}" width="{pw:.1f}" height="{(mt + ph - y_yel):.1f}" fill="#dcfce7" opacity="0.45"/>'
        )
    if y_yel > y_red:
        svg_parts.append(
            f'<rect x="{ml:.1f}" y="{y_red:.1f}" width="{pw:.1f}" height="{(y_yel - y_red):.1f}" fill="#fef9c3" opacity="0.55"/>'
        )
    if y_red > mt:
        svg_parts.append(
            f'<rect x="{ml:.1f}" y="{mt:.1f}" width="{pw:.1f}" height="{(y_red - mt):.1f}" fill="#fee2e2" opacity="0.55"/>'
        )

    # ON intervals shading
    for idx, (dt_loc, _, is_on) in enumerate(local_pts):
        if not is_on:
            continue
        x1 = sx(dt_loc)
        if idx + 1 < len(local_pts):
            dt_next = min(end_local, local_pts[idx + 1][0])
        else:
            dt_next = min(end_local, dt_loc + timedelta(minutes=10))
        x2 = sx(dt_next)
        if x2 > x1:
            svg_parts.append(
                f'<rect x="{x1:.1f}" y="{mt:.1f}" width="{x2 - x1:.1f}" height="{ph:.1f}" fill="#dbeafe" opacity="0.55"/>'
            )

    # Horizontal grid & Y labels
    y_span = y_max - y_min
    y_step = 100.0 if y_span <= 700.0 else (200.0 if y_span <= 1400.0 else 500.0)
    y_tick = y_min
    while y_tick <= y_max + 1e-6:
        yy = sy(y_tick)
        svg_parts.append(
            f'<line x1="{ml:.1f}" y1="{yy:.1f}" x2="{ml + pw:.1f}" y2="{yy:.1f}" stroke="#e5e8ec" stroke-width="0.8"/>'
        )
        svg_parts.append(
            f'<text x="{ml - 4:.1f}" y="{yy + 3:.1f}" text-anchor="end" font-size="9.5" fill="#57606a">{int(round(y_tick))}</text>'
        )
        y_tick += y_step

    # X axis ticks (5 ticks)
    for step_i in range(5):
        frac = step_i / 4.0
        dt_tick = start_local + timedelta(seconds=total_sec * frac)
        xx = ml + pw * frac
        svg_parts.append(
            f'<line x1="{xx:.1f}" y1="{mt:.1f}" x2="{xx:.1f}" y2="{mt + ph:.1f}" stroke="#eef1f4" stroke-width="0.8"/>'
        )
        anchor = "start" if step_i == 0 else ("end" if step_i == 4 else "middle")
        svg_parts.append(
            f'<text x="{xx:.1f}" y="{mt + ph + 15:.1f}" text-anchor="{anchor}" font-size="9.5" fill="#57606a">{dt_tick.strftime("%H:%M")}</text>'
        )

    # Threshold lines
    svg_parts.append(
        f'<line x1="{ml:.1f}" y1="{y_yel:.1f}" x2="{ml + pw:.1f}" y2="{y_yel:.1f}" stroke="#d97706" stroke-width="1.2" stroke-dasharray="4,3"/>'
    )
    svg_parts.append(
        f'<line x1="{ml:.1f}" y1="{y_red:.1f}" x2="{ml + pw:.1f}" y2="{y_red:.1f}" stroke="#dc2626" stroke-width="1.2" stroke-dasharray="4,3"/>'
    )

    # CO2 polyline & dots
    if local_pts:
        poly_coords = " ".join(f"{sx(dt_loc):.1f},{sy(c_val):.1f}" for dt_loc, c_val, _ in local_pts)
        svg_parts.append(
            f'<polyline fill="none" stroke="#1d4ed8" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="{poly_coords}"/>'
        )
        for dt_loc, c_val, _ in local_pts:
            svg_parts.append(
                f'<circle cx="{sx(dt_loc):.1f}" cy="{sy(c_val):.1f}" r="2.1" fill="#1d4ed8"/>'
            )

    svg_parts.append("</svg>")

    n_pts = len(local_pts)
    if n_pts > 0:
        in_green = sum(1 for _, c_val, _ in local_pts if c_val < yellow_ppm)
        on_cnt = sum(1 for _, _, is_on in local_pts if is_on)
        stats = {
            "minmax": f"{int(round(min(co2_vals)))} / {int(round(max(co2_vals)))} ppm",
            "green_pct": f"{round(100.0 * in_green / n_pts)}%",
            "on_pct": f"{round(100.0 * on_cnt / n_pts)}%",
            "count": str(n_pts),
        }
    else:
        stats = {"minmax": "—", "green_pct": "—", "on_pct": "—", "count": "0"}

    return "".join(svg_parts), stats


def _render_history_tab(
    user_id: str,
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    q_params: dict[str, str],
    active_tz: ZoneInfo,
) -> str:
    if not devices:
        return '<p class="meta">Нет подключённых устройств для отображения истории.</p>'

    ordered = sorted(
        devices,
        key=lambda d: (str(d.get("name") or "").lower(), str(d.get("id") or "")),
    )
    req_dev_id = str(q_params.get("device_id") or "").strip()
    selected_dev = next((d for d in ordered if str(d.get("id") or "").strip() == req_dev_id), ordered[0])
    dev_id = str(selected_dev.get("id") or "").strip()
    rule = rules_by_id.get(dev_id) or {}
    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))

    min_ts, max_ts = load_co2_telemetry_bounds(user_id, dev_id, wait_timeout=1.5)
    min_date_obj = _telemetry_dt_to_interval_date(min_ts.astimezone(active_tz), win_start, win_end) if min_ts else None
    max_date_obj = _telemetry_dt_to_interval_date(max_ts.astimezone(active_tz), win_start, win_end) if max_ts else None

    default_date = max_date_obj or datetime.now(active_tz).date()
    req_date_str = str(q_params.get("date") or "").strip()
    selected_date = default_date
    if req_date_str:
        try:
            parsed_d = date.fromisoformat(req_date_str)
            if min_date_obj and parsed_d < min_date_obj:
                parsed_d = min_date_obj
            if max_date_obj and parsed_d > max_date_obj:
                parsed_d = max_date_obj
            selected_date = parsed_d
        except ValueError:
            selected_date = default_date

    start_local, end_local, interval_label = _interval_bounds_for_date(
        selected_date, win_start, win_end, active_tz
    )
    points = load_co2_telemetry_range(
        user_id,
        dev_id,
        start_local.astimezone(timezone.utc),
        end_local.astimezone(timezone.utc),
        wait_timeout=2.0,
    )

    try:
        yellow_ppm = float(rule.get("yellow_ppm") if rule.get("yellow_ppm") is not None else 700.0)
    except Exception:
        yellow_ppm = 700.0
    try:
        red_ppm = float(rule.get("red_ppm") if rule.get("red_ppm") is not None else 1100.0)
    except Exception:
        red_ppm = 1100.0
    if not math.isfinite(yellow_ppm) or yellow_ppm <= 0:
        yellow_ppm = 700.0
    if not math.isfinite(red_ppm) or red_ppm <= yellow_ppm:
        red_ppm = max(1100.0, yellow_ppm + 200.0)

    dev_options = []
    for d in ordered:
        did = str(d.get("id") or "").strip()
        dname = str(d.get("name") or did or "Prana").strip()
        sel = "selected" if did == dev_id else ""
        dev_options.append(f'<option value="{html.escape(did)}" {sel}>{html.escape(dname)}</option>')

    min_attr = f' min="{min_date_obj.isoformat()}"' if min_date_obj else ""
    max_attr = f' max="{max_date_obj.isoformat()}"' if max_date_obj else ""

    filter_html = f"""<form method="get" action="/settings" class="hist-box">
<input type="hidden" name="tab" value="history">
<div class="row">
  <div>
    <label for="hist_dev" style="margin-top:0">Рекуператор</label>
    <select id="hist_dev" name="device_id" onchange="this.form.submit()">{"".join(dev_options)}</select>
  </div>
  <div>
    <label for="hist_date" style="margin-top:0">Дата интервала</label>
    <input type="date" id="hist_date" name="date" value="{selected_date.isoformat()}"{min_attr}{max_attr} onchange="this.form.submit()">
  </div>
</div>
<noscript><button type="submit" style="margin-top:8px">Показать</button></noscript>
</form>"""

    win_desc = f"{win_start}–{win_end}" if (win_start and win_end) else "24/7"
    sub_html = (
        f'<div class="hist-sub">Интервал: <code>{html.escape(interval_label)}</code> '
        f'(окно {html.escape(win_desc)}, пороги {int(round(yellow_ppm))} / {int(round(red_ppm))} ppm)</div>'
    )

    if not points:
        chart_html = '<div class="hist-chart-wrap"><p class="meta" style="margin:12px 4px">Нет данных телеметрии за выбранный интервал.</p></div>'
        stats = {"minmax": "—", "green_pct": "—", "on_pct": "—", "count": "0"}
    else:
        svg_html, stats = _render_co2_history_svg(
            points, start_local, end_local, active_tz, yellow_ppm, red_ppm
        )
        chart_html = (
            '<div class="hist-chart-wrap">'
            f'{svg_html}'
            '<div class="hist-legend">'
            '<span><i class="leg-sw" style="background:#1d4ed8"></i>CO₂ (ppm)</span>'
            '<span><i class="leg-sw" style="background:#d97706"></i>Жёлтый порог</span>'
            '<span><i class="leg-sw" style="background:#dc2626"></i>Красный порог</span>'
            '<span><i class="leg-sw" style="background:#dbeafe;border:1px solid #93c5fd"></i>Работа ON</span>'
            '</div></div>'
        )

    stats_html = (
        '<div class="hist-stats">'
        f'<div class="stat-card"><div class="stat-lbl">CO₂ мин / макс</div><div class="stat-val">{html.escape(stats["minmax"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">В зелёной зоне</div><div class="stat-val">{html.escape(stats["green_pct"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">Работа ON</div><div class="stat-val">{html.escape(stats["on_pct"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">Точек</div><div class="stat-val">{html.escape(stats["count"])}</div></div>'
        '</div>'
    )
    return filter_html + sub_html + chart_html + stats_html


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

    q_params = _query_params(event)
    raw_tab = str(q_params.get("tab") or "").strip().lower() if method != "POST" else "settings"
    active_tab = raw_tab if raw_tab in ("params", "history") else "settings"

    active_tz_name = get_user_tz_name(user_id)
    active_tz_raw = get_user_tz(user_id)
    active_tz = active_tz_raw if isinstance(active_tz_raw, ZoneInfo) else ZoneInfo("UTC")
    now_local = datetime.now(active_tz_raw)
    local_time_str = now_local.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")

    tabs_html = (
        '<div class="tabs">'
        f'<a class="tab {"active" if active_tab == "settings" else ""}" href="/settings">Настройки</a>'
        f'<a class="tab {"active" if active_tab == "params" else ""}" href="/settings?tab=params">Параметры</a>'
        f'<a class="tab {"active" if active_tab == "history" else ""}" href="/settings?tab=history">История</a>'
        '</div>'
    )

    devices_list = cfg.get("devices", [])
    rules_by_id: dict[str, dict[str, Any]] = {}
    for d in devices_list:
        did = str(d.get("id") or "").strip()
        dname = str(d.get("name") or did)
        if did:
            rules_by_id[did] = load_device_regulation_rule(user_id, did, device_name=dname, ensure_row=False)

    if active_tab == "params":
        lookahead_by_id: dict[str, dict[str, Any]] = {}
        for d in devices_list:
            did = str(d.get("id") or "").strip()
            if did:
                lookahead_by_id[did] = load_lookahead_state(user_id, did, wait_timeout=1.5)
        main_html = _render_device_params_tables(devices_list, rules_by_id, lookahead_by_id, active_tz)
    elif active_tab == "history":
        main_html = _render_history_tab(user_id, devices_list, rules_by_id, q_params, active_tz)
    else:
        tz_options_html = _render_timezone_select(active_tz_name)
        tuya_sensors = list_tuya_co2_sensors()
        blocks = []
        for idx, dev in enumerate(devices_list):
            dev_id = str(dev.get("id") or "").strip()
            dev_name = str(dev.get("name") or dev_id)
            cur_src = str(dev.get("co2_source") or "none")
            cur_sensor = str(dev.get("sensor_id") or "")
            auto_checked = "checked" if bool(dev.get("auto_co2", True)) else ""
            rule = rules_by_id.get(dev_id) or {}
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
        main_html = f"""<form method="post" action="/settings">
<input type="hidden" name="action" value="save">
<div class="dev">
<label for="tz_name">Часовой пояс (для логов и окон времени)</label>
<select id="tz_name" name="tz_name">{tz_options_html}</select>
<div class="meta">Текущее время сервера в выбранном поясе: {html.escape(local_time_str)}</div>
</div>
{''.join(blocks) if blocks else '<p>Подключённые устройства не найдены.</p>'}
<button type="submit">Сохранить настройки</button>
</form>"""

    body = f"""<h1>Настройки устройств Prana</h1>
<p class="meta">Пользователь: <code>{html.escape(user_id)}</code></p>
<p class="meta">Локальное время: <code>{html.escape(local_time_str)}</code></p>
{tabs_html}
{notice}
{main_html}
<form method="post" action="/settings">
<input type="hidden" name="action" value="logout">
<button type="submit" class="sec">Выйти</button>
</form>"""
    return _html_page("Настройки устройств Prana", body, extra_headers)
# BUILD_END: bld-20261210T1250Z-5b9d3e21 | src/yandex_oauth.py | add /settings?tab=params and /settings?tab=history CO2 SVG chart
