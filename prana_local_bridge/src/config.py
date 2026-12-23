# FILE_BUILD: bld-20261223T1155Z-7d3e9a2c | prana_local_bridge/src/config.py
import hashlib
import json
import os
import re
from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SECRET_KEY = os.environ.get("SECRET_KEY", "").strip()
def _read_ha_public_url() -> str:
    env_val = os.environ.get("HA_PUBLIC_URL", "").strip().rstrip("/")
    if env_val:
        return env_val
    opts_path = Path("/data/options.json")
    if opts_path.is_file():
        try:
            opts = json.loads(opts_path.read_text(encoding="utf-8"))
            if isinstance(opts, dict) and opts.get("ha_public_url"):
                return str(opts["ha_public_url"]).strip().rstrip("/")
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    return ""


HA_PUBLIC_URL = _read_ha_public_url()
DEBUG_MODE = os.environ.get("DEBUG", "false").lower() in ("true", "1", "yes", "on")

HA_URL = (os.environ.get("HA_URL", "").strip() or "http://supervisor/core").rstrip("/")
HA_TOKEN = (
    os.environ.get("HA_TOKEN", "").strip()
    or os.environ.get("SUPERVISOR_TOKEN", "").strip()
)

LOCAL_DB_PATH = Path(os.environ.get("LOCAL_DB_PATH", "/data/prana_local.db"))
LOCAL_LOG_DIR = Path(os.environ.get("LOCAL_LOG_DIR", "/data/logs"))
TELEMETRY_TTL_DAYS = int(os.environ.get("TELEMETRY_TTL_DAYS", "7"))

LOCAL_HTTP_HOST = os.environ.get("LOCAL_HTTP_HOST", "0.0.0.0").strip() or "0.0.0.0"
LOCAL_HTTP_PORT = int(os.environ.get("LOCAL_HTTP_PORT", "8099"))
CRON_INTERVAL_SEC = max(30, int(os.environ.get("CRON_INTERVAL_SEC", "300")))

TZ_NAME = os.environ.get("TZ_NAME", "Europe/Podgorica").strip() or "Europe/Podgorica"
SUPPORTED_TIMEZONES = (
    "Europe/Podgorica",
    "Europe/Belgrade",
    "Europe/Moscow",
    "Europe/Berlin",
    "Europe/London",
    "UTC",
)


def resolve_timezone(tz_name: str = "") -> tzinfo:
    name = str(tz_name or TZ_NAME).strip() or "Europe/Podgorica"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        try:
            return ZoneInfo("Europe/Podgorica")
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            return timezone(timedelta(hours=int(os.environ.get("TZ_OFFSET_HOURS", "1"))))


TZ = resolve_timezone(TZ_NAME)

POWER_ON_STEP_DELAY_SEC = float(os.environ.get("POWER_ON_STEP_DELAY_SEC", "1.0"))

CO2_STEP = float(os.environ.get("CO2_STEP", "5.0"))
TEMP_STEP = float(os.environ.get("TEMP_STEP", "0.25"))
HUM_STEP = float(os.environ.get("HUM_STEP", "2.0"))

CO2_YELLOW_PPM = float(os.environ.get("CO2_YELLOW_PPM", "700"))
CO2_RED_PPM = float(os.environ.get("CO2_RED_PPM", "1300"))
CO2_BLACK_PPM = float(os.environ.get("CO2_BLACK_PPM", "1350"))
CO2_HYSTERESIS_PPM = float(os.environ.get("CO2_HYSTERESIS_PPM", "50"))

AUTO_SPEED_GREEN = os.environ.get("AUTO_SPEED_GREEN", "low")
AUTO_SPEED_YELLOW = os.environ.get("AUTO_SPEED_YELLOW", "medium")
AUTO_SPEED_RED = os.environ.get("AUTO_SPEED_RED", "high")
AUTO_SPEED_BLACK = os.environ.get("AUTO_SPEED_BLACK", "turbo")

CO2_PREDICTIVE_ENABLED = os.environ.get("CO2_PREDICTIVE_ENABLED", "false").lower() in ("true", "1", "yes", "on")
CO2_WINDOW_MINUTES = int(os.environ.get("CO2_WINDOW_MINUTES", "60"))
CO2_LOOK_AHEAD_MINUTES = int(os.environ.get("CO2_LOOK_AHEAD_MINUTES", "60"))
CO2_MIN_R2 = float(os.environ.get("CO2_MIN_R2", "0.6"))
CO2_MIN_SLOPE_PPM_H = float(os.environ.get("CO2_MIN_SLOPE_PPM_H", "30.0"))
CO2_MIN_HOLD_MINUTES = int(os.environ.get("CO2_MIN_HOLD_MINUTES", "30"))
CO2_MIN_POINTS = int(os.environ.get("CO2_MIN_POINTS", "10"))
CO2_IGNORE_NEGATIVE_SLOPE = os.environ.get("CO2_IGNORE_NEGATIVE_SLOPE", "true").lower() in ("true", "1", "yes", "on")
CO2_SPIKE_DELTA_PPM = float(os.environ.get("CO2_SPIKE_DELTA_PPM", "100.0"))
CO2_FRESHNESS_CUTOFF_SEC = float(os.environ.get("CO2_FRESHNESS_CUTOFF_SEC", "5.0"))
PASSIVE_OUT_OF_WINDOW_POLL_INTERVAL_SEC = int(os.environ.get("PASSIVE_OUT_OF_WINDOW_POLL_INTERVAL_SEC", "600"))
SETTINGS_COOKIE_NAME = "prana_settings_auth"
SETTINGS_TOKEN_TTL_SEC = 31536000

def _assets_fingerprint() -> str:
    assets_dir = Path(__file__).resolve().parent / "assets"
    h = hashlib.sha256()
    any_file = False
    for name in ("app.js", "app.css"):
        fp = assets_dir / name
        if fp.is_file():
            try:
                h.update(fp.read_bytes())
                any_file = True
            except OSError:
                pass
    return f"h-{h.hexdigest()[:8]}" if any_file else "h-0"


def _load_addon_version() -> str:
    cfg_path = Path(__file__).resolve().parent.parent / "config.yaml"
    try:
        txt = cfg_path.read_text(encoding="utf-8")
        m = re.search(r'(?m)^version:\s*["\']?([^"\'\s]+)["\']?', txt)
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    return _assets_fingerprint()


ADDON_VERSION = _load_addon_version()
# BUILD_END: bld-20261223T1155Z-7d3e9a2c | prana_local_bridge/src/config.py | replace SETTINGS_PIN with HA_PUBLIC_URL option
