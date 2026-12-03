# FILE_BUILD: bld-20261201T1402Z-4a7e8d12
import os
from datetime import timedelta, timezone
from pathlib import Path

SECRET_KEY = os.environ.get(
    "SECRET_KEY",
    "PranaSecretKey_DefaultFallbackKey_ChangeInProduction",
)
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

TZ = timezone(timedelta(hours=int(os.environ.get("TZ_OFFSET_HOURS", "3"))))

POWER_ON_STEP_DELAY_SEC = float(os.environ.get("POWER_ON_STEP_DELAY_SEC", "1.0"))
TELEMETRY_COOLDOWN_SEC = float(os.environ.get("TELEMETRY_COOLDOWN_SEC", "120.0"))

CO2_STEP = float(os.environ.get("CO2_STEP", "5.0"))
TEMP_STEP = float(os.environ.get("TEMP_STEP", "0.25"))
HUM_STEP = float(os.environ.get("HUM_STEP", "2.0"))

CO2_YELLOW_PPM = float(os.environ.get("CO2_YELLOW_PPM", "700"))
CO2_RED_PPM = float(os.environ.get("CO2_RED_PPM", "1300"))
CO2_HYSTERESIS_PPM = float(os.environ.get("CO2_HYSTERESIS_PPM", "50"))

AUTO_SPEED_GREEN = os.environ.get("AUTO_SPEED_GREEN", "low")
AUTO_SPEED_YELLOW = os.environ.get("AUTO_SPEED_YELLOW", "medium")
AUTO_SPEED_RED = os.environ.get("AUTO_SPEED_RED", "high")

PRESET_BUTTONS = {
    "quiet": [41, 31],
    "low": [42, 33],
    "medium": [45, 36],
    "high": [48, 39],
    "turbo": [7],
}

PRESET_COORDS = {
    "quiet": (1, 1),
    "low": (2, 3),
    "medium": (5, 6),
    "high": (8, 9),
    "turbo": (10, 10),
}

BUTTONS_TO_SPEED = {tuple(btns): speed for speed, btns in PRESET_BUTTONS.items()}
# BUILD_END: bld-20261201T1402Z-4a7e8d12 | keep S3_MOUNT_DIR/LOGS_DIR for mounted bucket logs, state and telemetry in YDB
