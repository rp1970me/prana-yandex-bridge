# FILE_BUILD: bld-20261214T0735Z-01eb6920 | src/yandex_oauth.py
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
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from automation import apply_prana_command
from config import PRANA_EMAIL, PRANA_PASSWORD, SECRET_KEY, SUPPORTED_TIMEZONES
from sensors import fetch_prana_devices, list_tuya_co2_sensors
from storage import (
    append_log,
    get_user_tz,
    get_user_tz_name,
    load_co2_telemetry_bounds,
    load_co2_telemetry_range,
    load_device_configs,
    compute_next_window_boundary_utc,
    load_device_regulation_rule,
    resolve_effective_window,
    apply_prana_room_profile,
    is_prana_rule_matching_profile,
    load_lookahead_state,
    load_prana_room_profiles,
    normalize_hhmm,
    save_lookahead_state,
    save_prana_room_profile,
    save_applied_state,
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
<meta name="theme-color" content="#1f6feb">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="Prana">
<link rel="manifest" href="/settings?manifest=1">
<link rel="icon" type="image/x-icon" href="/settings?icon=ico">
<link rel="shortcut icon" type="image/x-icon" href="/settings?icon=ico">
<link rel="apple-touch-icon" href="/settings?icon=192">
<title>{html.escape(title)}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;max-width:600px;margin:24px auto;padding:0 16px;background:#f7f8fa;color:#1f2328}}
.card{{background:#fff;border:1px solid #d0d7de;border-radius:12px;padding:20px;box-shadow:0 2px 8px rgba(0,0,0,.04)}}
h1{{font-size:20px;margin:0 0 14px}}
h2{{font-size:15px;margin:16px 0 8px;color:#0969da}}
label{{display:block;font-size:13px;font-weight:600;margin:12px 0 4px}}
input[type=text],input[type=password],input[type=email],input[type=number],input[type=time],input[type=date],select{{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #d0d7de;border-radius:8px;font-size:14px}}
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
.tabs{{flex-wrap:wrap}}
.btn-grid{{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px}}
.btn-grid button{{margin-top:0}}
button.ok-btn{{background:#1a7f37}}
button.warn-btn{{background:#bf8700}}
button.off-btn{{background:#cf222e}}
button.btn-neutral{{background:#f6f8fa;color:#24292f;border:2px solid #d0d7de}}
button.btn-neutral.is-active{{background:#ddf4ff;color:#0969da;border-color:#1f6feb;box-shadow:0 0 0 1px rgba(31,111,235,.25)}}
button:disabled{{opacity:0.48;cursor:not-allowed}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;background:#eef1f4;color:#24292f}}
.badge.on{{background:#dafbe1;color:#1a7f37}}
.badge.vac{{background:#fff8c5;color:#9a6700}}
.toast-wrap{{position:fixed;top:12px;left:50%;transform:translateX(-50%);width:calc(100% - 24px);max-width:560px;z-index:9999;pointer-events:none}}
.toast{{pointer-events:auto;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;padding:11px 14px;border-radius:10px;font-size:13px;font-weight:600;box-shadow:0 6px 20px rgba(0,0,0,.16);border:1px solid transparent;transition:opacity .3s ease,transform .3s ease}}
.toast.ok{{background:#dafbe1;color:#116329;border-color:#4ac26b}}
.toast.err{{background:#ffebe9;color:#a40e26;border-color:#ff8182}}
.toast.hide{{opacity:0;transform:translateY(-8px);pointer-events:none}}
.toast-close{{margin:0;padding:0 4px;width:auto;background:transparent;color:inherit;font-size:16px;line-height:1;font-weight:700;cursor:pointer;border:0;flex-shrink:0}}
.pwa-bar{{display:none;align-items:center;justify-content:space-between;gap:10px;margin:0 0 12px;padding:8px 12px;border:1px solid #bfdbfe;border-radius:10px;background:#eff6ff;font-size:12.5px;color:#1e3a8a}}
.pwa-bar.show{{display:flex}}
.pwa-btn{{margin:0;width:auto;padding:6px 12px;font-size:12.5px;border-radius:7px;background:#1f6feb;color:#fff;flex-shrink:0}}
.pwa-close{{margin:0;width:auto;padding:2px 6px;background:transparent;color:#1e3a8a;font-size:15px;line-height:1;border:0}}
</style>
</head>
<body><div class="card"><div id="pwaInstallWrap" class="pwa-bar"><span>Установить Prana как приложение</span><button type="button" id="pwaInstallBtn" class="pwa-btn">Установить</button></div><div id="pwaIosHint" class="pwa-bar"><span>Для установки на iPhone: <b>Поделиться</b> &rarr; <b>На экран &laquo;Домой&raquo;</b></span><button type="button" id="pwaIosClose" class="pwa-close" aria-label="Скрыть">&times;</button></div>{body_html}</div>
<script>
if('serviceWorker' in navigator){{navigator.serviceWorker.register('/settings?sw=1',{{scope:'/settings'}}).catch(function(){{}});}}
(function(){{
  var isStandalone=(window.matchMedia&&window.matchMedia('(display-mode: standalone)').matches)||window.navigator.standalone===true;
  if(isStandalone)return;
  var wrap=document.getElementById('pwaInstallWrap');
  var btn=document.getElementById('pwaInstallBtn');
  var iosHint=document.getElementById('pwaIosHint');
  var iosClose=document.getElementById('pwaIosClose');
  var deferredPrompt=null;
  window.addEventListener('beforeinstallprompt',function(e){{
    e.preventDefault();
    deferredPrompt=e;
    if(wrap)wrap.classList.add('show');
    if(iosHint)iosHint.classList.remove('show');
  }});
  if(btn){{
    btn.addEventListener('click',function(){{
      if(!deferredPrompt)return;
      deferredPrompt.prompt();
      deferredPrompt.userChoice.then(function(){{deferredPrompt=null;if(wrap)wrap.classList.remove('show');}}).catch(function(){{}});
    }});
  }}
  var isIos=/iphone|ipad|ipod/i.test(navigator.userAgent||'');
  var dismissed=false;
  try{{dismissed=localStorage.getItem('prana_pwa_ios_dismissed')==='1';}}catch(_e){{}}
  if(isIos&&!dismissed&&iosHint){{iosHint.classList.add('show');}}
  if(iosClose&&iosHint){{
    iosClose.addEventListener('click',function(){{
      iosHint.classList.remove('show');
      try{{localStorage.setItem('prana_pwa_ios_dismissed','1');}}catch(_e){{}}
    }});
  }}
}})();
document.querySelectorAll('.toast').forEach(function(t){{
  var closeBtn=t.querySelector('.toast-close');
  function dismiss(){{t.classList.add('hide');setTimeout(function(){{if(t.parentNode)t.parentNode.style.display='none';}},320);}}
  if(closeBtn)closeBtn.addEventListener('click',function(e){{e.stopPropagation();dismiss();}});
  t.addEventListener('click',dismiss);
  if(t.getAttribute('data-toast-kind')==='ok'){{setTimeout(dismiss,3500);}}
}});
document.querySelectorAll('form[data-dirty-guard="1"]').forEach(function(form){{
  var btn=form.querySelector('button[type="submit"]');
  if(!btn)return;
  var fields=Array.prototype.slice.call(form.querySelectorAll('select,input:not([type=hidden])'));
  var init=fields.map(function(el){{return el.type==='checkbox'?String(el.checked):String(el.value);}});
  function sync(){{
    var dirty=fields.some(function(el,i){{
      var cur=el.type==='checkbox'?String(el.checked):String(el.value);
      return cur!==init[i];
    }});
    btn.disabled=!dirty;
  }}
  fields.forEach(function(el){{
    el.addEventListener('change',sync);
    el.addEventListener('input',sync);
  }});
  sync();
}});
</script>
</body>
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


def _select_active_device(
    devices: list[dict[str, Any]],
    req_dev_id: str,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str]:
    ordered = sorted(
        devices,
        key=lambda d: (str(d.get("name") or "").lower(), str(d.get("id") or "")),
    )
    if not ordered:
        return [], None, ""
    req_id = str(req_dev_id or "").strip()
    selected = next((d for d in ordered if str(d.get("id") or "").strip() == req_id), ordered[0])
    dev_id = str(selected.get("id") or "").strip()
    return ordered, selected, dev_id


def _render_device_selector_form(
    tab_name: str,
    ordered: list[dict[str, Any]],
    selected_dev_id: str,
    label_text: str = "Рекуператор",
) -> str:
    opts = []
    for d in ordered:
        did = str(d.get("id") or "").strip()
        dname = str(d.get("name") or did or "Prana").strip()
        sel = "selected" if did == selected_dev_id else ""
        opts.append(f'<option value="{html.escape(did)}" {sel}>{html.escape(dname)}</option>')
    return f"""<form method="get" action="/settings" class="hist-box">
<input type="hidden" name="tab" value="{html.escape(tab_name)}">
<label for="sel_dev_{html.escape(tab_name)}" style="margin-top:0">{html.escape(label_text)}</label>
<select id="sel_dev_{html.escape(tab_name)}" name="device_id" onchange="this.form.submit()">{"".join(opts)}</select>
<noscript><button type="submit" style="margin-top:8px">Выбрать</button></noscript>
</form>"""


def _render_no_devices_notice() -> str:
    return (
        '<div class="dev">'
        '<p class="meta" style="margin:0 0 8px">Устройства ещё не привязаны. Сначала выполните привязку пары «рекуператор–датчик».</p>'
        '<a class="tab" href="/settings">Перейти в Настройки</a>'
        '</div>'
    )


def _render_control_tab(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    lookahead_by_id: dict[str, dict[str, Any]],
    req_dev_id: str,
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("control", ordered, dev_id)
    rule = rules_by_id.get(dev_id) or {}
    st = dev.get("state") if isinstance(dev.get("state"), dict) else {}
    ls = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}

    is_on = bool(st.get("is_on", False))
    cur_speed = str(st.get("speed") or "low").strip()
    mini_heater = bool(st.get("mini_heater", False))
    auto_co2 = bool(dev.get("auto_co2", True))
    vacation_mode = bool(dev.get("vacation_mode", False))

    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))

    co2_str = f"{_fmt_num(ls.get('co2_ppm'), ' ppm', digits=0)}"
    temp_str = f"{_fmt_num(ls.get('temperature'), ' °C', digits=1)}"

    now_utc = datetime.now(timezone.utc)
    user_tz = get_user_tz(str(dev.get("user_id") or rule.get("user_id") or ""))
    now_local = now_utc.astimezone(user_tz)
    lh_state = lookahead_by_id.get(dev_id) or {}
    win_info = resolve_effective_window(now_local, win_start, win_end, lh_state, now_utc=now_utc)
    eff_in_window = bool(win_info.get("in_window"))
    has_window = bool(win_info.get("has_window"))
    ov_mode = str(win_info.get("override_mode") or "")
    ov_until_iso = win_info.get("override_until")
    ov_badge = ""
    if win_info.get("override_active") and ov_until_iso:
        try:
            ov_local = datetime.fromisoformat(str(ov_until_iso).replace("Z", "+00:00")).astimezone(user_tz)
            ov_hhmm = ov_local.strftime("%H:%M")
        except Exception:
            ov_hhmm = str(ov_until_iso)
        if ov_mode == "force_in":
            ov_badge = f' <span class="badge on">Досрочный старт до {html.escape(ov_hhmm)}</span>'
        elif ov_mode == "force_out":
            ov_badge = f' <span class="badge vac">Досрочный стоп до {html.escape(ov_hhmm)}</span>'

    on_badge = '<span class="badge on">ВКЛ</span>' if is_on else '<span class="badge">ВЫКЛ</span>'
    auto_badge = '<span class="badge on">Авто CO₂: ВКЛ</span>' if auto_co2 else '<span class="badge vac">Пауза</span>'
    vac_badge = '<span class="badge vac">Отпуск: ВКЛ</span>' if vacation_mode else '<span class="badge">Отпуск: ВЫКЛ</span>'

    status_html = (
        f'<div class="dev">'
        f'<div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:6px">{on_badge} {auto_badge} {vac_badge}{ov_badge}</div>'
        f'<div class="meta">Скорость: <code>{html.escape(cur_speed)}</code> | Подогрев: <code>{_fmt_bool(mini_heater)}</code> | CO₂: <code>{html.escape(co2_str)}</code> | T: <code>{html.escape(temp_str)}</code></div>'
        f'</div>'
    )

    speed_opts = []
    for sp_val, sp_lbl in (
        ("quiet", "Тихая (quiet)"),
        ("low", "Низкая (low)"),
        ("medium", "Средняя (medium)"),
        ("high", "Высокая (high)"),
        ("turbo", "Турбо (turbo)"),
    ):
        sel = "selected" if cur_speed == sp_val else ""
        speed_opts.append(f'<option value="{sp_val}" {sel}>{sp_lbl}</option>')

    is_paused = not auto_co2
    cmd_html = f"""<div class="dev">
<h2 style="margin-top:0">Оперативные команды (УДЯ)</h2>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}">
<input type="hidden" name="action" value="control_cmd">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="btn-grid">
  <button type="submit" name="power_cmd" value="on" class="btn-neutral{' is-active' if is_on else ''}">Включить</button>
  <button type="submit" name="power_cmd" value="off" class="btn-neutral{' is-active' if not is_on else ''}">Выключить</button>
</div>
</form>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}" style="margin-top:10px" data-dirty-guard="1">
<input type="hidden" name="action" value="control_cmd">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="row">
  <div>
    <label for="ctrl_speed">Скорость (fan_speed)</label>
    <select id="ctrl_speed" name="speed_cmd">{"".join(speed_opts)}</select>
  </div>
  <div>
    <label for="ctrl_prog">Режим (program)</label>
    <select id="ctrl_prog" name="program_cmd">
      <option value="normal" {'selected' if not mini_heater else ''}>Обычный (normal)</option>
      <option value="heat" {'selected' if mini_heater else ''}>Подогрев (heat)</option>
    </select>
  </div>
</div>
<button type="submit" disabled>Применить скорость и подогрев</button>
</form>
</div>"""

    cycle_btn_html = ""
    if has_window:
        if eff_in_window:
            cycle_btn_html = '<button type="submit" name="mode_cmd" value="cycle_stop" class="btn-neutral" style="margin-top:8px">Завершить цикл сейчас</button>'
        else:
            cycle_btn_html = '<button type="submit" name="mode_cmd" value="cycle_start" class="btn-neutral" style="margin-top:8px">Начать цикл сейчас</button>'

    modes_html = f"""<div class="dev">
<h2 style="margin-top:0">Режимы автоматики</h2>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}">
<input type="hidden" name="action" value="control_modes">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="btn-grid">
  <button type="submit" name="mode_cmd" value="{'resume' if is_paused else 'pause'}" class="btn-neutral{' is-active' if is_paused else ''}">Пауза авто (Pause)</button>
  <button type="submit" name="mode_cmd" value="{'vac_off' if vacation_mode else 'vac_on'}" class="btn-neutral{' is-active' if vacation_mode else ''}">Отпуск (Vacation)</button>
</div>
{cycle_btn_html}
</form>
</div>"""

    return selector_html + status_html + cmd_html + modes_html


def _render_profiles_tab(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    user_id: str,
    req_dev_id: str,
    active_tz: ZoneInfo,
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("profiles", ordered, dev_id)
    dev_name = str(dev.get("name") or dev_id).strip()
    rule = rules_by_id.get(dev_id) or {}
    cur_profile_id = str(rule.get("profile_id") or "").strip()
    profiles = load_prana_room_profiles(user_id, wait_timeout=1.5)
    dev_q = urllib.parse.quote(dev_id)

    if profiles:
        matched_prof = next((p for p in profiles if str(p.get("profile_id") or "") == cur_profile_id), None)
        is_modified = bool(matched_prof and not is_prana_rule_matching_profile(rule, matched_prof))
        opts_list = [f'<option value="" {"selected" if not matched_prof else ""}>— Не выбран —</option>']
        prof_meta: dict[str, dict[str, str]] = {"": {"desc": "", "created": "—"}}
        for p in profiles:
            pid = str(p.get("profile_id") or "")
            pname = str(p.get("profile_name") or pid)
            sel = "selected" if matched_prof and pid == cur_profile_id else ""
            opts_list.append(f'<option value="{html.escape(pid)}" {sel}>{html.escape(pname)}</option>')
            c_lbl = _fmt_local_ts(p.get("created_at") or p.get("updated_at"), active_tz)
            prof_meta[pid] = {
                "desc": str(p.get("description") or ""),
                "created": c_lbl,
            }
        opts_html = "".join(opts_list)
        active_pid = cur_profile_id if matched_prof else ""
        first_info = prof_meta.get(active_pid, {"desc": "", "created": "—"})
        meta_json = html.escape(json.dumps(prof_meta, ensure_ascii=False))
        diff_badge = (
            '<div style="margin-top:6px"><span class="badge vac">Настройки изменены вручную</span></div>'
            if is_modified
            else ""
        )
        apply_disabled = "disabled" if not matched_prof else ""
        apply_html = f"""<div class="dev">
<h2 style="margin-top:0">Применить профиль комнаты</h2>
<form method="post" action="/settings?tab=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="control_apply_profile">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<label for="ctrl_room_profile">Выберите профиль из БД</label>
<select id="ctrl_room_profile" name="profile_id" data-profiles="{meta_json}" onchange="var m=JSON.parse(this.getAttribute('data-profiles')||'{{}}');var x=m[this.value]||{{}};var d=document.getElementById('ctrl_profile_desc');if(d)d.textContent=x.desc||'';var c=document.getElementById('ctrl_profile_created');if(c)c.textContent=x.created||'—';var b=document.getElementById('ctrl_profile_apply_btn');if(b)b.disabled=!this.value;">
{opts_html}
</select>
{diff_badge}
<div class="meta" style="margin-top:8px">Создан: <strong id="ctrl_profile_created">{html.escape(first_info["created"])}</strong></div>
<div id="ctrl_profile_desc" class="meta" style="margin-top:4px">{html.escape(first_info["desc"])}</div>
<button id="ctrl_profile_apply_btn" type="submit" class="btn-neutral" style="margin-top:8px" {apply_disabled}>Применить профиль</button>
</form>
</div>"""
    else:
        apply_html = '<div class="dev"><h2 style="margin-top:0">Применить профиль комнаты</h2><div class="meta">Сохранённых профилей в БД пока нет.</div></div>'

    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))
    yellow_ppm = int(round(float(rule.get("yellow_ppm") if rule.get("yellow_ppm") is not None else 700)))
    red_ppm = int(round(float(rule.get("red_ppm") if rule.get("red_ppm") is not None else 1100)))
    hyst_ppm = int(round(float(rule.get("hysteresis_ppm") if rule.get("hysteresis_ppm") is not None else 50)))

    save_html = f"""<div class="dev">
<h2 style="margin-top:0">Сохранить текущие настройки как профиль</h2>
<div class="meta">Будут сохранены все текущие правила контура устройства <code>{html.escape(dev_name)}</code>. Привязка текущего устройства к выбранному профилю при сохранении не меняется.</div>
<form method="post" action="/settings?tab=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="profile_save">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<label for="prof_new_name">Название профиля</label>
<input id="prof_new_name" type="text" name="profile_name" required maxlength="80" placeholder="Например: Спальня (ночь)">
<label for="prof_new_desc">Описание</label>
<input id="prof_new_desc" type="text" name="description" maxlength="400" placeholder="Необязательно — если оставить пустым, заполнится сводкой параметров">
<button type="submit" style="margin-top:10px">Сохранить профиль</button>
</form>
</div>"""

    params_html = f"""<div class="dev">
<h2 style="margin-top:0">Параметры контура регулирования</h2>
<form method="post" action="/settings?tab=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="control_params">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="row">
  <div>
    <label for="ctrl_win_start">Начало окна регулирования</label>
    <input id="ctrl_win_start" type="time" name="win_start" value="{html.escape(win_start)}">
  </div>
  <div>
    <label for="ctrl_win_end">Конец окна регулирования</label>
    <input id="ctrl_win_end" type="time" name="win_end" value="{html.escape(win_end)}">
  </div>
</div>
<div class="meta">Пустые поля = круглосуточно 24/7; поддерживается ночное окно (например, 22:00 – 10:00).</div>
<div class="row">
  <div>
    <label for="ctrl_yellow">Порог Жёлтый (ppm)</label>
    <input id="ctrl_yellow" type="number" name="yellow_ppm" min="400" max="2000" step="10" value="{yellow_ppm}">
  </div>
  <div>
    <label for="ctrl_red">Порог Красный (ppm)</label>
    <input id="ctrl_red" type="number" name="red_ppm" min="500" max="3000" step="10" value="{red_ppm}">
  </div>
</div>
<div>
  <label for="ctrl_hyst">Гистерезис CO₂ (ppm)</label>
  <input id="ctrl_hyst" type="number" name="hysteresis_ppm" min="10" max="300" step="5" value="{hyst_ppm}">
</div>
<button type="submit">Сохранить параметры контура</button>
</form>
</div>"""

    return selector_html + apply_html + save_html + params_html


def _render_device_params_tables(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    lookahead_by_id: dict[str, dict[str, Any]],
    active_tz: ZoneInfo,
    req_dev_id: str = "",
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("params", ordered, dev_id)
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

    rows: list[tuple[str, str, str, bool]] = [
        ("Профиль устройства (device_states)", "", "", True),
        ("co2_source / sensor_id", f"{dev.get('co2_source') or 'none'} / {dev.get('sensor_id') or '—'}", "Источник CO₂ и ID внешнего датчика", False),
        ("auto_co2", _fmt_bool(dev.get("auto_co2", True)), "Включено ли автоматическое регулирование скорости по CO₂", False),
        ("vacation_mode", _fmt_bool(dev.get("vacation_mode", False)), "Режим «Отпуск» (блокировка автоматики)", False),
        ("is_on / speed", f"{_fmt_bool(st.get('is_on', False))} / {st.get('speed') or '—'}", "Текущее питание и активная скорость", False),
        ("mini_heater", _fmt_bool(st.get("mini_heater", False)), "Состояние мини-догрева", False),
        ("co2_ppm (level)", co2_str, "Последнее измерение CO₂ и уровень", False),
        ("temperature / humidity", temp_hum, "Последние показания температуры и влажности", False),
        ("Пороги и скорости (co2_regulation_rules)", "", "", True),
        ("profile_id", str(rule.get("profile_id") or "—"), "Идентификатор привязанного профиля комнаты", False),
        ("yellow_ppm / red_ppm", f"{_fmt_num(rule.get('yellow_ppm', 700), digits=0)} / {_fmt_num(rule.get('red_ppm', 1100), digits=0)} ppm", "Пороги перехода в жёлтую и красную зоны", False),
        ("hysteresis_ppm", _fmt_num(rule.get("hysteresis_ppm", 50), " ppm", digits=0), "Гистерезис при снижении CO₂", False),
        ("speed_green / yellow / red", f"{rule.get('speed_green') or 'quiet'} / {rule.get('speed_yellow') or 'low'} / {rule.get('speed_red') or 'medium'}", "Целевые скорости для зон CO₂", False),
        ("window_start / window_end", win_str, "Разрешённое окно работы (пустые поля = 24/7)", False),
        ("Предиктивное управление (OLS)", "", "", True),
        ("predictive_enabled", _fmt_bool(rule.get("predictive_enabled", True)), "Упреждающее повышение скорости по тренду dCO₂/dt", False),
        ("window_minutes", _fmt_num(rule.get("window_minutes", 45), " мин", digits=0), "Окно истории из telemetry_points для расчёта тренда", False),
        ("look_ahead_minutes", _fmt_num(rule.get("look_ahead_minutes", 30), " мин", digits=0), "Горизонт прогноза CO₂ вперёд", False),
        ("min_r2 / min_slope_ppm_h", f"{_fmt_num(rule.get('min_r2', 0.65), digits=2)} / {_fmt_num(rule.get('min_slope_ppm_h', 60), ' ppm/ч', digits=0)}", "Мин. достоверность R² и мин. наклон тренда", False),
        ("min_hold_minutes", _fmt_num(rule.get("min_hold_minutes", 30), " мин", digits=0), "Минимальное удержание повышенной скорости (и запас закрытия окна)", False),
        ("min_points / ignore_neg", f"{_fmt_num(rule.get('min_points', 6), digits=0)} / {_fmt_bool(rule.get('ignore_negative_slope', True))}", "Мин. точек в окне и игнорирование падения CO₂", False),
        ("Состояние предиктора (co2_lookahead_state)", "", "", True),
        ("hold_until", _fmt_local_ts(lh.get("hold_until"), active_tz), "Время окончания активного удержания (hold)", False),
        ("last_slope_ppm_h", _fmt_num(lh.get("last_slope_ppm_h"), " ppm/ч", signed=True, digits=1), "Последняя оценённая скорость изменения CO₂", False),
        ("last_predicted_co2", _fmt_num(lh.get("last_predicted_co2"), " ppm", digits=0), "Последний прогноз CO₂ на горизонте", False),
        ("last_target_speed", str(lh.get("last_target_speed") or "—"), "Последняя целевая скорость автоматики", False),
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

    return (
        selector_html
        + f'<h2>{html.escape(dev_name)} (<code>{html.escape(dev_id)}</code>)</h2>'
        '<div class="tbl-wrap"><table class="ptbl">'
        '<thead><tr><th>Переменная</th><th>Значение</th><th>Описание</th></tr></thead>'
        f'<tbody>{"".join(tr_html)}</tbody>'
        '</table></div>'
    )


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
    label = f"{start_local.strftime('%d.%m %H:%M')} - {end_local.strftime('%d.%m %H:%M')}"
    return start_local, end_local, label


def _build_available_intervals(
    min_ts: datetime | None,
    max_ts: datetime | None,
    win_start: str,
    win_end: str,
    active_tz: ZoneInfo,
    max_items: int = 8,
) -> list[dict[str, Any]]:
    if min_ts is not None and max_ts is not None:
        min_d = _telemetry_dt_to_interval_date(min_ts.astimezone(active_tz), win_start, win_end)
        max_d = _telemetry_dt_to_interval_date(max_ts.astimezone(active_tz), win_start, win_end)
        if max_d < min_d:
            max_d = min_d
    else:
        max_d = datetime.now(active_tz).date()
        min_d = max_d

    items: list[dict[str, Any]] = []
    cur_d = max_d
    while cur_d >= min_d and len(items) < max(1, int(max_items)):
        win_s, win_e, label = _interval_bounds_for_date(cur_d, win_start, win_end, active_tz)
        items.append({
            "key": cur_d.isoformat(),
            "label": label,
            "win_start": win_s,
            "win_end": win_e,
            "plot_start": win_s - timedelta(hours=1),
            "plot_end": win_e + timedelta(hours=1),
        })
        cur_d -= timedelta(days=1)
    return items


def _render_co2_history_svg(
    points: list[dict[str, Any]],
    start_local: datetime,
    end_local: datetime,
    active_tz: ZoneInfo,
    yellow_ppm: float,
    red_ppm: float,
    win_start_local: datetime | None = None,
    win_end_local: datetime | None = None,
) -> tuple[str, dict[str, str]]:
    w, h = 560.0, 215.0
    ml, mr, mt, mb = 40.0, 12.0, 14.0, 26.0
    pw = w - ml - mr
    ph = h - mt - mb

    co2_vals: list[float] = []
    local_pts: list[tuple[datetime, float, bool, str]] = []
    for pt in points:
        raw_c = pt.get("co2_ppm")
        if raw_c is None or isinstance(raw_c, bool) or not math.isfinite(float(raw_c)) or float(raw_c) <= 0:
            continue
        c_val = float(raw_c)
        dt_loc = pt["ts"].astimezone(active_tz)
        is_on = bool(pt.get("is_on", False))
        spd_raw = str(pt.get("applied_speed") or pt.get("target_speed") or "").strip().lower()
        co2_vals.append(c_val)
        local_pts.append((dt_loc, c_val, is_on, spd_raw))

    y_min = max(300.0, math.floor((min(co2_vals + [400.0]) - 50.0) / 100.0) * 100.0)
    y_max = math.ceil((max(co2_vals + [red_ppm + 100.0]) + 50.0) / 100.0) * 100.0
    if y_max <= y_min:
        y_max = y_min + 400.0

    total_sec = max(60.0, (end_local - start_local).total_seconds())

    def sx(dt_val: datetime) -> float:
        ratio = (dt_val - start_local).total_seconds() / total_sec
        ratio = max(0.0, min(1.0, ratio))
        return ml + ratio * pw

    def sy(val: float) -> float:
        ratio = (val - y_min) / (y_max - y_min)
        return mt + (1.0 - ratio) * ph

    def _speed_style(spd: str) -> tuple[str, str, str]:
        if spd in ("high", "turbo"):
            return "#fee2e2", "#ef4444", "T" if spd == "turbo" else "H"
        if spd == "medium":
            return "#fef3c7", "#f59e0b", "M"
        if spd == "quiet":
            return "#e0f2fe", "#0ea5e9", "Q"
        return "#dbeafe", "#38bdf8", "L"

    svg_parts: list[str] = [
        f'<svg viewBox="0 0 {int(w)} {int(h)}" width="100%" style="display:block;height:auto" role="img" aria-label="График CO2">',
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#e1e4e8" stroke-width="1"/>',
    ]

    band_h = 6.0
    for idx, (dt_loc, _, is_on, spd) in enumerate(local_pts):
        if not is_on:
            continue
        x1 = sx(dt_loc)
        if idx + 1 < len(local_pts):
            dt_next = min(end_local, local_pts[idx + 1][0])
        else:
            dt_next = min(end_local, dt_loc + timedelta(minutes=10))
        x2 = sx(dt_next)
        if x2 > x1:
            bg_fill, bar_fill, _ = _speed_style(spd)
            svg_parts.append(
                f'<rect x="{x1:.1f}" y="{mt:.1f}" width="{x2 - x1:.1f}" height="{ph:.1f}" fill="{bg_fill}" opacity="0.65"/>'
            )
            svg_parts.append(
                f'<rect x="{x1:.1f}" y="{mt:.1f}" width="{x2 - x1:.1f}" height="{band_h:.1f}" fill="{bar_fill}" opacity="0.9"/>'
            )

    y_yel = sy(yellow_ppm)
    y_bot = sy(y_min)
    svg_parts.append(
        f'<rect x="{ml:.1f}" y="{y_yel:.1f}" width="{pw:.1f}" height="{max(1.0, y_bot - y_yel):.1f}" fill="#dcfce7" opacity="0.55"/>'
    )

    step_y = 200.0 if (y_max - y_min) <= 1200.0 else 400.0
    y_tick = y_min
    while y_tick <= y_max + 1e-6:
        yy = sy(y_tick)
        svg_parts.append(
            f'<line x1="{ml:.1f}" y1="{yy:.1f}" x2="{ml + pw:.1f}" y2="{yy:.1f}" stroke="#e5e8ec" stroke-width="0.8"/>'
        )
        svg_parts.append(
            f'<text x="{ml - 4:.1f}" y="{yy + 3:.1f}" text-anchor="end" font-size="9.5" fill="#57606a">{int(round(y_tick))}</text>'
        )
        y_tick += step_y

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

    for bnd_dt in (win_start_local, win_end_local):
        if bnd_dt is not None and start_local < bnd_dt < end_local:
            bx = sx(bnd_dt)
            svg_parts.append(
                f'<line x1="{bx:.1f}" y1="{mt:.1f}" x2="{bx:.1f}" y2="{mt + ph:.1f}" stroke="#94a3b8" stroke-width="1" stroke-dasharray="3,3"/>'
            )

    svg_parts.append(
        f'<line x1="{ml:.1f}" y1="{y_yel:.1f}" x2="{ml + pw:.1f}" y2="{y_yel:.1f}" stroke="#ca8a04" stroke-width="1.2" stroke-dasharray="4,3"/>'
    )
    y_red = sy(red_ppm)
    svg_parts.append(
        f'<line x1="{ml:.1f}" y1="{y_red:.1f}" x2="{ml + pw:.1f}" y2="{y_red:.1f}" stroke="#dc2626" stroke-width="1.2" stroke-dasharray="4,3"/>'
    )

    if local_pts:
        last_marker_x = -999.0
        prev_mode_key: tuple[bool, str] | None = None
        for dt_loc, _, is_on, spd in local_pts:
            cur_mode_key = (is_on, spd if is_on else "off")
            if prev_mode_key is not None and cur_mode_key != prev_mode_key:
                mx = sx(dt_loc)
                _, bar_fill, lbl = _speed_style(spd)
                m_color = bar_fill if is_on else "#64748b"
                m_lbl = lbl if is_on else "OFF"
                svg_parts.append(
                    f'<line x1="{mx:.1f}" y1="{mt + band_h:.1f}" x2="{mx:.1f}" y2="{mt + ph:.1f}" stroke="{m_color}" stroke-width="0.9" stroke-dasharray="2,2" opacity="0.75"/>'
                )
                if mx - last_marker_x >= 16.0 and mx <= (ml + pw - 10.0):
                    svg_parts.append(
                        f'<text x="{mx + 2:.1f}" y="{mt + band_h + 9:.1f}" font-size="8.5" font-weight="600" fill="{m_color}">{m_lbl}</text>'
                    )
                    last_marker_x = mx
            prev_mode_key = cur_mode_key

        poly_coords = " ".join(f"{sx(dt_loc):.1f},{sy(c_val):.1f}" for dt_loc, c_val, _, _ in local_pts)
        svg_parts.append(
            f'<polyline fill="none" stroke="#1d4ed8" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="{poly_coords}"/>'
        )
        for dt_loc, c_val, _, _ in local_pts:
            svg_parts.append(
                f'<circle cx="{sx(dt_loc):.1f}" cy="{sy(c_val):.1f}" r="2.2" fill="#1d4ed8"/>'
            )

    svg_parts.append("</svg>")

    if win_start_local is not None and win_end_local is not None:
        stat_pts = [(dt_loc, c_val, is_on, spd) for dt_loc, c_val, is_on, spd in local_pts if win_start_local <= dt_loc <= win_end_local]
        if not stat_pts:
            stat_pts = local_pts
    else:
        stat_pts = local_pts

    n_pts = len(stat_pts)
    if n_pts > 0:
        stat_c = [c for _, c, _, _ in stat_pts]
        in_green = sum(1 for _, c_val, _, _ in stat_pts if c_val < yellow_ppm)
        on_cnt = sum(1 for _, _, is_on, _ in stat_pts if is_on)
        stats = {
            "minmax": f"{int(round(min(stat_c)))} / {int(round(max(stat_c)))} ppm",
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
    ordered, selected_dev, dev_id = _select_active_device(devices, str(q_params.get("device_id") or ""))
    if not selected_dev:
        return _render_no_devices_notice()

    rule = rules_by_id.get(dev_id) or {}
    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))

    min_ts, max_ts = load_co2_telemetry_bounds(user_id, dev_id, wait_timeout=1.5)
    intervals = _build_available_intervals(min_ts, max_ts, win_start, win_end, active_tz, max_items=8)
    req_int = str(q_params.get("interval") or q_params.get("date") or "").strip()
    selected_int = next((it for it in intervals if it["key"] == req_int), intervals[0])

    win_s = selected_int["win_start"]
    win_e = selected_int["win_end"]
    plot_s = selected_int["plot_start"]
    plot_e = selected_int["plot_end"]

    points = load_co2_telemetry_range(
        user_id,
        dev_id,
        plot_s.astimezone(timezone.utc),
        plot_e.astimezone(timezone.utc),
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

    int_options = []
    for it in intervals:
        sel = "selected" if it["key"] == selected_int["key"] else ""
        int_options.append(f'<option value="{html.escape(it["key"])}" {sel}>{html.escape(it["label"])}</option>')

    filter_html = f"""<form method="get" action="/settings" class="hist-box">
<input type="hidden" name="tab" value="history">
<div class="row">
  <div>
    <label for="hist_dev" style="margin-top:0">Рекуператор</label>
    <select id="hist_dev" name="device_id" onchange="this.form.submit()">{"".join(dev_options)}</select>
  </div>
  <div>
    <label for="hist_interval" style="margin-top:0">Интервал телеметрии</label>
    <select id="hist_interval" name="interval" onchange="this.form.submit()">{"".join(int_options)}</select>
  </div>
</div>
<noscript><button type="submit" style="margin-top:8px">Показать</button></noscript>
</form>"""

    win_desc = f"{win_start}–{win_end}" if (win_start and win_end) else "24/7"
    sub_html = (
        f'<div class="hist-sub">Интервал: <code>{html.escape(selected_int["label"])}</code> '
        f'(масштаб ±1 ч, окно {html.escape(win_desc)}, пороги {int(round(yellow_ppm))} / {int(round(red_ppm))} ppm)</div>'
    )

    if not points:
        chart_html = '<div class="hist-chart-wrap"><p class="meta" style="margin:12px 4px">Нет данных телеметрии за выбранный интервал.</p></div>'
        stats = {"minmax": "—", "green_pct": "—", "on_pct": "—", "count": "0"}
    else:
        svg_html, stats = _render_co2_history_svg(
            points,
            plot_s,
            plot_e,
            active_tz,
            yellow_ppm,
            red_ppm,
            win_start_local=win_s,
            win_end_local=win_e,
        )
        chart_html = (
            '<div class="hist-chart-wrap">'
            f'{svg_html}'
            '<div class="hist-legend">'
            '<span><i class="leg-sw" style="background:#1d4ed8"></i>CO₂ (ppm)</span>'
            '<span><i class="leg-sw" style="background:#ca8a04"></i>Жёлтый</span>'
            '<span><i class="leg-sw" style="background:#dc2626"></i>Красный</span>'
            '<span><i class="leg-sw" style="background:#38bdf8"></i>low</span>'
            '<span><i class="leg-sw" style="background:#f59e0b"></i>medium</span>'
            '<span><i class="leg-sw" style="background:#ef4444"></i>high</span>'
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


def _toast_html(kind: str, msg: str) -> str:
    k = "err" if kind == "err" else "ok"
    return (
        '<div class="toast-wrap" role="status" aria-live="polite">'
        f'<div class="toast {k}" data-toast-kind="{k}">'
        f'<span>{html.escape(msg)}</span>'
        '<button type="button" class="toast-close" aria-label="Закрыть">&times;</button>'
        '</div></div>'
    )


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
        if target.get("status") is not None:
            parts.append(f"HTTP {target.get('status')}")
        err_txt = str(target.get("error") or target.get("msg") or "").strip()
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


def handle_settings(event: dict[str, Any]) -> dict[str, Any]:
    q_params = _query_params(event)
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
                {
                    "src": "/settings?icon=192",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any",
                },
                {
                    "src": "/settings?icon=512",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any",
                },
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
                "headers": {
                    "Content-Type": "image/x-icon",
                    "Cache-Control": "public, max-age=86400",
                },
                "body": base64.b64encode(ico_bytes).decode("ascii"),
                "isBase64Encoded": True,
            }
        png_name = "prana-512.png" if icon_q == "512" else "prana-192.png"
        png_path = Path(__file__).resolve().parent / "assets" / png_name
        if not png_path.is_file():
            return {"statusCode": 404, "headers": {"Content-Type": "text/plain; charset=utf-8"}, "body": "icon_not_found"}
        return {
            "statusCode": 200,
            "headers": {
                "Content-Type": "image/png",
                "Cache-Control": "public, max-age=86400",
            },
            "body": base64.b64encode(png_path.read_bytes()).decode("ascii"),
            "isBase64Encoded": True,
        }
    if q_params.get("sw") == "1":
        sw_js = (
            "self.addEventListener('install', function(){self.skipWaiting();});"
            "self.addEventListener('activate', function(e){e.waitUntil(self.clients.claim());});"
            "self.addEventListener('fetch', function(){});"
        )
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/javascript; charset=utf-8"},
            "body": sw_js,
        }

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
                "vacation_mode": False,
                "state": {"is_on": False, "speed": "low", "mini_heater": False, "defrost": False},
                "last_sensor": {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None},
            }
            for d in login_devices
        ]
        cfg["email"] = cookie_email
        cfg["password"] = cookie_pass
        save_device_configs_async(user_id, cfg)

    post_action = str(form.get("action") or "").strip() if method == "POST" else ""
    post_tab = ""
    req_dev_id = str(q_params.get("device_id") or form.get("device_id") or "").strip()
    eff_email = str(cfg.get("email") or cookie_email or PRANA_EMAIL).strip()
    eff_pass = str(cfg.get("password") or cookie_pass or PRANA_PASSWORD)

    if method == "POST" and post_action == "save":
        post_tab = "settings"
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

        cfg, ok_cfg = update_device_configs_atomic(user_id, _apply_settings)
        req_tz = str(form.get("tz_name") or "").strip()
        tz_err = ""
        if req_tz and req_tz != get_user_tz_name(user_id):
            try:
                ZoneInfo(req_tz)
                if save_user_timezone(user_id, req_tz, wait_timeout=2.0):
                    append_log(user_id, "settings_timezone_updated", {"tz_name": req_tz}, level="info")
                else:
                    tz_err = " не удалось сохранить часовой пояс в YDB"
            except Exception:
                tz_err = f" некорректный часовой пояс ({req_tz})"
        append_log(user_id, "settings_updated", {"count": len(cfg.get("devices", []))})
        if not ok_cfg:
            notice = _toast_html("err", "Ошибка записи привязок в YDB.")
        elif tz_err:
            notice = _toast_html("err", f"Привязки сохранены, но возникла ошибка:{tz_err}.")
        else:
            notice = _toast_html("ok", "Привязки сохранены.")
    elif method == "POST" and post_action in ("control_cmd", "control_modes", "control_params", "control_apply_profile", "profile_save"):
        post_tab = "profiles" if post_action in ("control_apply_profile", "profile_save", "control_params") else "control"
        devs_now = cfg.get("devices", [])
        target_dev = next((d for d in devs_now if str(d.get("id") or "").strip() == req_dev_id), None)
        if not target_dev:
            notice = _toast_html("err", "Устройство не привязано или не найдено.")
        elif post_action == "control_cmd":
            power_cmd = str(form.get("power_cmd") or "").strip().lower()
            is_on_req = (power_cmd == "on") if power_cmd in ("on", "off") else None
            speed_req = str(form.get("speed_cmd") or "").strip() or None
            prog_raw = str(form.get("program_cmd") or "").strip().lower()
            heater_req = (prog_raw == "heat") if prog_raw in ("normal", "heat") else None
            if is_on_req is None and speed_req is None and heater_req is None:
                notice = _toast_html("err", "Не выбрана команда для отправки.")
            else:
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
                cfg = load_device_configs(user_id, wait_timeout=2.0)
                if res.get("ok"):
                    notice = _toast_html("ok", "Команда выполнена.")
                else:
                    notice = _toast_html("err", f"Ошибка отправки команды в Prana: {_format_prana_cmd_error(res)}.")
        elif post_action == "control_modes":
            mode_cmd = str(form.get("mode_cmd") or "").strip().lower()
            if mode_cmd in ("pause", "resume"):
                def _toggle_auto(cur: dict[str, Any]) -> dict[str, Any]:
                    for d in cur.get("devices", []):
                        if str(d.get("id") or "").strip() == req_dev_id:
                            d["auto_co2"] = (mode_cmd == "resume")
                    return cur
                cfg, ok_auto = update_device_configs_atomic(user_id, _toggle_auto)
                if not ok_auto:
                    notice = _toast_html("err", "Ошибка: не удалось сохранить режим автоматики в YDB.")
                else:
                    notice = _toast_html("ok", "Автоматика поставлена на паузу." if mode_cmd == "pause" else "Автоматика возобновлена.")
            elif mode_cmd in ("vac_on", "vac_off"):
                vac_val = mode_cmd == "vac_on"
                off_err = ""
                if vac_val and bool((target_dev.get("state") or {}).get("is_on", False)):
                    off_res = apply_prana_command(user_id, eff_email, eff_pass, target_dev, is_on=False, manual=True)
                    if not off_res.get("ok"):
                        off_err = _format_prana_cmd_error(off_res)
                save_applied_state(user_id, req_dev_id, {"vacation_mode": vac_val}, mark_command=False)
                cfg = load_device_configs(user_id, wait_timeout=2.0)
                if off_err:
                    notice = _toast_html("err", f"Режим «Отпуск» включён, но не удалось выключить Prana: {off_err}.")
                else:
                    notice = _toast_html("ok", "Режим «Отпуск» включён." if vac_val else "Режим «Отпуск» выключен.")
            elif mode_cmd in ("cycle_start", "cycle_stop"):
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
                    notice = _toast_html("err", "Для круглосуточного режима (24/7) границы окна не заданы.")
                else:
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
                            notice = _toast_html("ok", f"Цикл запущен досрочно (до {until_hhmm}).")
                        else:
                            notice = _toast_html("err", "Ошибка: не удалось сохранить состояние цикла в YDB.")
                    else:
                        off_err = ""
                        if bool((target_dev.get("state") or {}).get("is_on", False)):
                            off_res = apply_prana_command(user_id, eff_email, eff_pass, target_dev, is_on=False, manual=True)
                            if not off_res.get("ok"):
                                off_err = _format_prana_cmd_error(off_res)
                            cfg = load_device_configs(user_id, wait_timeout=2.0)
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
                            notice = _toast_html("ok", f"Цикл завершён досрочно (до {until_hhmm}).")
                        elif saved_ok:
                            notice = _toast_html("err", f"Цикл завершён (до {until_hhmm}), но не удалось выключить Prana: {off_err}.")
                        else:
                            notice = _toast_html("err", "Ошибка: не удалось сохранить завершение цикла в YDB.")
            else:
                notice = _toast_html("err", f"Неизвестная команда режима: {mode_cmd or '—'}.")
        elif post_action == "control_apply_profile":
            profile_id = str(form.get("profile_id") or "").strip()
            ok_p, prof_label = apply_prana_room_profile(user_id, req_dev_id, profile_id, wait_timeout=1.5)
            if ok_p:
                notice = _toast_html("ok", f"Профиль «{prof_label}» применён.")
            else:
                notice = _toast_html("err", f"Не удалось применить профиль ({prof_label}).")
        elif post_action == "profile_save":
            prof_name = str(form.get("profile_name") or "").strip()
            prof_desc = str(form.get("description") or "").strip()
            ok_p, prof_label, _ = save_prana_room_profile(user_id, req_dev_id, prof_name, prof_desc, wait_timeout=1.5)
            if ok_p:
                notice = _toast_html("ok", f"Профиль «{prof_label}» сохранён в БД.")
            else:
                notice = _toast_html("err", f"Не удалось сохранить профиль ({prof_label}).")
        elif post_action == "control_params":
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
                notice = _toast_html("err", f"Параметры не сохранены: {'; '.join(val_errs)}.")
            elif not save_device_regulation_rule(rule, wait_timeout=2.0):
                notice = _toast_html("err", "Ошибка: не удалось сохранить параметры контура в YDB.")
            else:
                notice = _toast_html("ok", "Параметры контура сохранены.")

    raw_tab = post_tab or str(q_params.get("tab") or "").strip().lower()
    active_tab = raw_tab if raw_tab in ("control", "params", "profiles", "history", "settings") else "settings"

    active_tz_name = get_user_tz_name(user_id)
    active_tz_raw = get_user_tz(user_id)
    active_tz = active_tz_raw if isinstance(active_tz_raw, ZoneInfo) else ZoneInfo("UTC")
    now_local = datetime.now(active_tz_raw)
    local_time_str = now_local.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")

    devices_list = cfg.get("devices", [])
    dev_suffix = f"&device_id={urllib.parse.quote(req_dev_id)}" if req_dev_id else ""

    tabs_html = (
        '<div class="tabs">'
        f'<a class="tab {"active" if active_tab == "control" else ""}" href="/settings?tab=control{dev_suffix}">Управление</a>'
        f'<a class="tab {"active" if active_tab == "params" else ""}" href="/settings?tab=params{dev_suffix}">Параметры</a>'
        f'<a class="tab {"active" if active_tab == "profiles" else ""}" href="/settings?tab=profiles{dev_suffix}">Профили</a>'
        f'<a class="tab {"active" if active_tab == "history" else ""}" href="/settings?tab=history{dev_suffix}">История</a>'
        f'<a class="tab {"active" if active_tab == "settings" else ""}" href="/settings">Настройки</a>'
        '</div>'
    )

    if active_tab == "control":
        if not devices_list:
            main_html = _render_no_devices_notice()
        else:
            _, active_dev, active_dev_id = _select_active_device(devices_list, req_dev_id)
            dname = str((active_dev or {}).get("name") or active_dev_id)
            rules_by_id = {active_dev_id: load_device_regulation_rule(user_id, active_dev_id, device_name=dname, ensure_row=False)} if active_dev_id else {}
            lookahead_by_id = {active_dev_id: load_lookahead_state(user_id, active_dev_id, wait_timeout=1.5)} if active_dev_id else {}
            main_html = _render_control_tab(devices_list, rules_by_id, lookahead_by_id, req_dev_id)
    elif active_tab == "params":
        if not devices_list:
            main_html = _render_no_devices_notice()
        else:
            _, active_dev, active_dev_id = _select_active_device(devices_list, req_dev_id)
            dname = str((active_dev or {}).get("name") or active_dev_id)
            rules_by_id = {active_dev_id: load_device_regulation_rule(user_id, active_dev_id, device_name=dname, ensure_row=False)} if active_dev_id else {}
            lookahead_by_id = {active_dev_id: load_lookahead_state(user_id, active_dev_id, wait_timeout=1.5)} if active_dev_id else {}
            main_html = _render_device_params_tables(devices_list, rules_by_id, lookahead_by_id, active_tz, req_dev_id=req_dev_id)
    elif active_tab == "profiles":
        if not devices_list:
            main_html = _render_no_devices_notice()
        else:
            _, active_dev, active_dev_id = _select_active_device(devices_list, req_dev_id)
            dname = str((active_dev or {}).get("name") or active_dev_id)
            rules_by_id = {active_dev_id: load_device_regulation_rule(user_id, active_dev_id, device_name=dname, ensure_row=False)} if active_dev_id else {}
            main_html = _render_profiles_tab(devices_list, rules_by_id, user_id, req_dev_id, active_tz)
    elif active_tab == "history":
        if not devices_list:
            main_html = _render_no_devices_notice()
        else:
            _, active_dev, active_dev_id = _select_active_device(devices_list, req_dev_id)
            dname = str((active_dev or {}).get("name") or active_dev_id)
            rules_by_id = {active_dev_id: load_device_regulation_rule(user_id, active_dev_id, device_name=dname, ensure_row=False)} if active_dev_id else {}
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
# BUILD_END: bld-20261214T0735Z-01eb6920 | src/yandex_oauth.py | validate paired window_start/window_end in control_params with explicit error toast
