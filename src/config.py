# FILE_BUILD: bld-20261215T1135Z-7a4e1c90 | src/config.py
import os
from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SECRET_KEY = os.environ.get("SECRET_KEY", "").strip()
DEBUG_MODE = os.environ.get("DEBUG", "false").lower() in ("true", "1", "yes", "on")

PRANA_API_BASE = os.environ.get("PRANA_API_BASE", "https://iot.sensesaytech.com").rstrip("/")
PRANA_EMAIL = os.environ.get("PRANA_EMAIL", "").strip()
PRANA_PASSWORD = os.environ.get("PRANA_PASSWORD", "")

TUYA_API_BASE = os.environ.get("TUYA_API_BASE", "https://openapi.tuyaeu.com").rstrip("/")
TUYA_CLIENT_ID = os.environ.get("TUYA_CLIENT_ID", "")
TUYA_SECRET = os.environ.get("TUYA_SECRET", "")

S3_MOUNT_DIR = Path(os.environ.get("S3_MOUNT_DIR", "/function/storage/s3"))
LOGS_DIR = S3_MOUNT_DIR / "logs"

YDB_ENDPOINT = os.environ.get("YDB_ENDPOINT", "").strip()
YDB_DATABASE = os.environ.get("YDB_DATABASE", "").strip()
TELEMETRY_TTL_DAYS = int(os.environ.get("TELEMETRY_TTL_DAYS", "30"))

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
CO2_HYSTERESIS_PPM = float(os.environ.get("CO2_HYSTERESIS_PPM", "50"))

AUTO_SPEED_GREEN = os.environ.get("AUTO_SPEED_GREEN", "low")
AUTO_SPEED_YELLOW = os.environ.get("AUTO_SPEED_YELLOW", "medium")
AUTO_SPEED_RED = os.environ.get("AUTO_SPEED_RED", "high")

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


def _parse_csv_tuple(env_name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    items = tuple(p.strip().lower() for p in raw.split(",") if p.strip())
    return items or default


TUYA_CO2_SENSOR_CATEGORIES = _parse_csv_tuple("TUYA_CO2_SENSOR_CATEGORIES", ("co2bj", "hjjcy"))
TUYA_CO2_SENSOR_KEYWORDS = _parse_csv_tuple("TUYA_CO2_SENSOR_KEYWORDS", ("co2",))

PRESET_BUTTONS = {
    "quiet": [41, 31],
    "low": [42, 33],
    "medium": [45, 36],
    "high": [47, 38],
    "turbo": [7],
}

PRESET_COORDS = {
    "quiet": (1, 1),
    "low": (2, 3),
    "medium": (5, 6),
    "high": (7, 8),
    "turbo": (10, 10),
}

BUTTONS_TO_SPEED = {tuple(btns): speed for speed, btns in PRESET_BUTTONS.items()}
# BUILD_END: bld-20261215T1135Z-7a4e1c90 | src/config.py | narrow ZoneInfo exceptions in resolve_timezone
