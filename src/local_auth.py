# FILE_BUILD: bld-20261218T1210Z-2b3c4d5e | src/local_auth.py
import base64
import hashlib
import hmac
import html
import json
import secrets
import time
from typing import Any

from config import SECRET_KEY, SETTINGS_COOKIE_NAME, SETTINGS_PIN, SETTINGS_TOKEN_TTL_SEC

_EPHEMERAL_SECRET = secrets.token_hex(32)


def _get_signing_key() -> bytes:
    key = SECRET_KEY or _EPHEMERAL_SECRET
    return key.encode("utf-8")


def is_pin_enabled() -> bool:
    return bool(str(SETTINGS_PIN or "").strip())


def verify_pin(candidate: str) -> bool:
    expected = str(SETTINGS_PIN or "").strip()
    if not expected:
        return True
    return hmac.compare_digest(str(candidate or "").strip(), expected)


def create_session_token(ttl_sec: int = SETTINGS_TOKEN_TTL_SEC) -> str:
    payload = {
        "sub": "local-admin",
        "iat": int(time.time()),
        "exp": int(time.time()) + max(60, int(ttl_sec)),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_get_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_token(token: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    expected_sig = hmac.new(_get_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    pad = "=" * (-len(b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(b64 + pad)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if int(data.get("exp") or 0) < int(time.time()):
            return None
        return data
    except Exception:
        return None


def parse_cookies(cookie_header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in str(cookie_header or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def is_request_authenticated(headers: dict[str, str]) -> bool:
    if not is_pin_enabled():
        return True
    cookie_hdr = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "cookie":
            cookie_hdr = str(v or "")
            break
    cookies = parse_cookies(cookie_hdr)
    tok = cookies.get(SETTINGS_COOKIE_NAME, "")
    return verify_session_token(tok) is not None


def build_auth_cookie_header(token: str, max_age: int = SETTINGS_TOKEN_TTL_SEC) -> str:
    return f"{SETTINGS_COOKIE_NAME}={token}; Path=/; Max-Age={int(max_age)}; HttpOnly; SameSite=Lax"


def build_logout_cookie_header() -> str:
    return f"{SETTINGS_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"


def render_pin_login_page(error_msg: str = "", next_url: str = "/settings") -> str:
    err_html = (
        f'<div style="background:#3b1d24;border:1px solid #ef4444;color:#fecaca;padding:10px 12px;'
        f'border-radius:10px;margin-bottom:14px;font-size:13px;">{html.escape(error_msg)}</div>'
        if error_msg
        else ""
    )
    safe_next = html.escape(next_url or "/settings", quote=True)
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Prana Local — Вход</title>
<link rel="icon" type="image/x-icon" href="/favicon.ico">
<style>
  body{{margin:0;background:#0f172a;color:#e2e8f0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
       display:flex;align-items:center;justify-content:center;min-height:100vh;padding:16px;box-sizing:border-box;}}
  .card{{width:100%;max-width:340px;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:24px;
        box-shadow:0 16px 40px rgba(0,0,0,.45);}}
  h1{{margin:0 0 8px 0;font-size:18px;color:#f8fafc;display:flex;align-items:center;gap:8px;}}
  p{{margin:0 0 18px 0;font-size:13px;color:#94a3b8;line-height:1.4;}}
  label{{display:block;font-size:12px;color:#94a3b8;margin-bottom:6px;}}
  input{{width:100%;box-sizing:border-box;padding:12px;border-radius:10px;border:1px solid #475569;
        background:#0f172a;color:#f8fafc;font-size:18px;letter-spacing:4px;text-align:center;margin-bottom:14px;}}
  button{{width:100%;padding:12px;border-radius:10px;border:0;background:#0284c7;color:#fff;
         font-size:14px;font-weight:600;cursor:pointer;}}
  button:hover{{background:#0369a1;}}
</style>
</head>
<body>
  <div class="card">
    <h1>Prana Local</h1>
    <p>Введите PIN-код доступа к панели управления и настроек.</p>
    {err_html}
    <form method="post" action="/settings">
      <input type="hidden" name="action" value="pin_login">
      <input type="hidden" name="next" value="{safe_next}">
      <label for="pin">PIN-код</label>
      <input id="pin" name="pin" type="password" inputmode="numeric" autocomplete="current-password" autofocus required>
      <button type="submit">Войти</button>
    </form>
  </div>
</body>
</html>"""
# BUILD_END: bld-20261218T1210Z-2b3c4d5e | src/local_auth.py | add lightweight PIN authentication and signed session cookie
