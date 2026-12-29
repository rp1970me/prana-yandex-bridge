# FILE_BUILD: bld-20261229T1610Z-6c4e8a2f | prana_local_bridge/src/config.py
import hashlib
import json
import os
import re
import secrets
from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError



LOCAL_DB_PATH = Path(os.environ.get("LOCAL_DB_PATH", "/data/prana_local.db"))


def resolve_or_create_secret_key(db_path: str | Path = LOCAL_DB_PATH) -> str:
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    db_str = str(db_path)
    base_dir = Path("/data") if db_str == ":memory:" else Path(db_str).parent
    if not str(base_dir).strip() or str(base_dir) == ".":
        return ""
    key_file = base_dir / "secret.key"
    try:
        if key_file.is_file():
            existing = key_file.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        base_dir.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(32)
        key_file.write_text(generated, encoding="utf-8")
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return generated
    except OSError:
        return ""


SECRET_KEY = resolve_or_create_secret_key()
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
SANDBOX_MODE = os.environ.get("SANDBOX_MODE", "false").strip().lower() in ("true", "1", "yes", "on")
SANDBOX_REQUIRE_AUTH = os.environ.get("SANDBOX_REQUIRE_AUTH", "false").strip().lower() in ("true", "1", "yes", "on")


def _read_instance_name() -> str:
    env_val = os.environ.get("INSTANCE_NAME", "").strip()
    if env_val:
        return env_val
    opts_path = Path("/data/options.json")
    if opts_path.is_file():
        try:
            opts = json.loads(opts_path.read_text(encoding="utf-8"))
            if isinstance(opts, dict) and opts.get("instance_name"):
                return str(opts["instance_name"]).strip()
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    return ""


INSTANCE_NAME = _read_instance_name()

HA_URL = (os.environ.get("HA_URL", "").strip() or "http://supervisor/core").rstrip("/")
HA_TOKEN = (
    os.environ.get("HA_TOKEN", "").strip()
    or os.environ.get("SUPERVISOR_TOKEN", "").strip()
)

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
    env_ver = os.environ.get("ADDON_VERSION", "").strip()
    if env_ver:
        return env_ver
    for cfg_path in (
        Path(__file__).resolve().parent.parent / "config.yaml",
        Path("/app/config.yaml"),
        Path(__file__).resolve().parent / "config.yaml",
    ):
        try:
            txt = cfg_path.read_text(encoding="utf-8")
            m = re.search(r'(?m)^version:\s*["\']?([^"\'\s]+)["\']?', txt)
            if m:
                return m.group(1).strip()
        except OSError:
            continue
    return _assets_fingerprint()


ADDON_VERSION = _load_addon_version()
# BUILD_END: bld-20261229T1610Z-6c4e8a2f | prana_local_bridge/src/config.py | auto-generate persistent SECRET_KEY, add INSTANCE_NAME and SANDBOX flags
