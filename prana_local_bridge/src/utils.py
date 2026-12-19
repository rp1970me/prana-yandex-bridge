# FILE_BUILD: bld-20261219T0050Z-c4d5e6f7 | src/utils.py
import math
from datetime import datetime, timezone

_SECRET_LOG_KEYS = (
    "password",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "cookie",
    "pin",
    "settings_pin",
    "ha_token",
    "supervisor_token",
)


def safe_float(val: object, fallback: float) -> float:
    if val is None or isinstance(val, bool):
        return fallback
    try:
        num = float(val)  # type: ignore[arg-type]
        return num if math.isfinite(num) else fallback
    except (TypeError, ValueError):
        return fallback


def safe_int(val: object, fallback: int) -> int:
    if val is None or isinstance(val, bool):
        return fallback
    try:
        return int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback


def parse_utc_dt(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def parse_hhmm_tuple(hhmm: object) -> tuple[int, int] | None:
    s = str(hhmm or "").strip()
    if ":" not in s:
        return None
    parts = s.split(":", 1)
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    hh, mm = int(parts[0]), int(parts[1])
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


def parse_hhmm_minutes(hhmm: object) -> int | None:
    parsed = parse_hhmm_tuple(hhmm)
    if parsed is None:
        return None
    return parsed[0] * 60 + parsed[1]


def normalize_hhmm(raw: object) -> str:
    parsed = parse_hhmm_tuple(raw)
    if parsed is None:
        return ""
    return f"{parsed[0]:02d}:{parsed[1]:02d}"


def compute_co2_level(
    co2_ppm: float,
    prev_level: str | None = None,
    yellow_ppm: float = 700.0,
    red_ppm: float = 1300.0,
    black_ppm: float = 1350.0,
    hysteresis_ppm: float = 50.0,
) -> str:
    if not math.isfinite(co2_ppm):
        return prev_level or "green"
    hyst = max(0.0, float(hysteresis_ppm))
    y_thr = float(yellow_ppm)
    r_thr = max(y_thr + 1.0, float(red_ppm))
    b_thr = max(r_thr + 1.0, float(black_ppm))
    prev = str(prev_level or "").strip().lower()

    if prev == "black":
        if co2_ppm >= b_thr - hyst:
            return "black"
        if co2_ppm >= r_thr - hyst:
            return "red"
        if co2_ppm >= y_thr - hyst:
            return "yellow"
        return "green"
    if prev == "red":
        if co2_ppm >= b_thr:
            return "black"
        if co2_ppm >= r_thr - hyst:
            return "red"
        if co2_ppm >= y_thr - hyst:
            return "yellow"
        return "green"
    if prev == "yellow":
        if co2_ppm >= b_thr:
            return "black"
        if co2_ppm >= r_thr:
            return "red"
        if co2_ppm >= y_thr - hyst:
            return "yellow"
        return "green"

    if co2_ppm >= b_thr:
        return "black"
    if co2_ppm >= r_thr:
        return "red"
    if co2_ppm >= y_thr:
        return "yellow"
    return "green"


def sanitize_for_log(obj: object) -> object:
    if isinstance(obj, dict):
        out: dict[object, object] = {}
        for k, v in obj.items():
            ks = str(k).lower()
            if any(sk in ks for sk in _SECRET_LOG_KEYS):
                out[k] = "***" if v else ""
            else:
                out[k] = sanitize_for_log(v)
        return out
    if isinstance(obj, list):
        return [sanitize_for_log(x) for x in obj]
    if isinstance(obj, tuple):
        return [sanitize_for_log(x) for x in obj]
    return obj

def extract_ingress_path(headers: dict[str, str] | None) -> str:
    if not headers:
        return ""
    raw = ""
    for k, v in headers.items():
        if str(k).lower() == "x-ingress-path":
            raw = str(v or "").strip()
            break
    if not raw or not raw.startswith("/") or "//" in raw or ".." in raw:
        return ""
    if any(c in raw for c in (" ", "\t", "\r", "\n", '"', "'", "<", ">", ";", "\\")):
        return ""
    return raw.rstrip("/")


def apply_ingress_prefix(html_text: str, base_path: str) -> str:
    bp = str(base_path or "").strip().rstrip("/")
    if not bp or not html_text:
        return html_text
    out = html_text
    for attr in ("href=", "action=", "src="):
        for q in ('"', "'"):
            for target in (
                "/settings",
                "/manifest.json",
                "/favicon.ico",
                "/prana.ico",
                "/prana-192.png",
                "/prana-512.png",
                "/sw.js",
                "/api/v1/",
            ):
                out = out.replace(f"{attr}{q}{target}", f"{attr}{q}{bp}{target}")
    out = out.replace("register('/sw.js'", f"register('{bp}/sw.js'")
    out = out.replace("scope:'/'", f"scope:'{bp}/'")
    return out

# BUILD_END: bld-20261219T0050Z-c4d5e6f7 | src/utils.py | support black_ppm fourth CO2 zone in compute_co2_level
