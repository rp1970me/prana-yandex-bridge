# FILE_BUILD: bld-20261214T1115Z-c8d9e104 | src/storage.py
import json
import math
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any

from config import (
    AUTO_SPEED_GREEN,
    AUTO_SPEED_RED,
    AUTO_SPEED_YELLOW,
    CO2_HYSTERESIS_PPM,
    CO2_IGNORE_NEGATIVE_SLOPE,
    CO2_LOOK_AHEAD_MINUTES,
    CO2_MIN_HOLD_MINUTES,
    CO2_MIN_POINTS,
    CO2_MIN_R2,
    CO2_MIN_SLOPE_PPM_H,
    CO2_PREDICTIVE_ENABLED,
    CO2_RED_PPM,
    CO2_WINDOW_MINUTES,
    CO2_YELLOW_PPM,
    DEBUG_MODE,
    LOGS_DIR,
    PRANA_API_BASE,
    PRANA_EMAIL,
    PRANA_PASSWORD,
    SECRET_KEY,
    TELEMETRY_TTL_DAYS,
    TUYA_API_BASE,
    TUYA_CLIENT_ID,
    TUYA_SECRET,
    TZ,
    TZ_NAME,
    YDB_DATABASE,
    resolve_timezone,
    YDB_ENDPOINT,
)

_SENSITIVE_KEYS = {
    "authorization",
    "access_token",
    "refresh_token",
    "token",
    "password",
    "secret",
    "client_secret",
    "tuya_secret",
    "token_secret_key",
    "oauth_password_hash",
}


def sanitize_for_log(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if ks.lower() in _SENSITIVE_KEYS:
                out[ks] = "***"
            else:
                out[ks] = sanitize_for_log(v)
        return out
    if isinstance(obj, list):
        return [sanitize_for_log(x) for x in obj]
    return obj


TRIGGER_START_EVENTS = {
    "cron_branch_entered",
    "telemetry_trigger_started",
    "trigger_started",
}

_YDB_DRIVER = None
_YDB_POOL = None
_YDB_LOCK = threading.Lock()
_REGULATION_TABLES_READY = False
_DEVICE_STATES_AUTO_CO2_READY = False
_USER_TZ_CACHE: dict[str, str] = {}

_SECRETS_LOCK = threading.Lock()
_SECRETS_CACHE: dict[tuple[str, str], str] = {}
_SECRETS_CACHE_TS = 0.0
_SECRETS_INIT_DONE = False
_SECRETS_TTL_SEC = 300.0

try:
    import ydb
except ImportError:
    ydb = None


def get_user_tz_name(user_id: str = "") -> str:
    uid = str(user_id or "").strip()
    if uid and uid != "system":
        return load_user_timezone(uid)
    return TZ_NAME


def get_user_tz(user_id: str = "") -> tzinfo:
    uid = str(user_id or "").strip()
    if uid and uid != "system":
        return resolve_timezone(load_user_timezone(uid))
    return TZ


def _now_dt(user_id: str = "") -> datetime:
    return datetime.now(get_user_tz(user_id))


def _now_iso(user_id: str = "") -> str:
    return _now_dt(user_id).isoformat(timespec="seconds")


def _ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def _safe_id(value: str, fallback: str = "default") -> str:
    cleaned = "".join(ch for ch in str(value or "") if ch.isalnum() or ch in ("-", "_", "@", "."))
    return cleaned or fallback


def _normalize_ydb_endpoint(raw: str) -> str:
    ep = str(raw or "").strip()
    if not ep:
        return ""
    if "?" in ep:
        ep = ep.split("?", 1)[0].strip()
    if ep.startswith("rpcs://"):
        ep = "grpcs://" + ep[len("rpcs://"):]
    elif ep.startswith("rpc://"):
        ep = "grpc://" + ep[len("rpc://"):]
    return ep


def _get_ydb_pool(wait_timeout: float = 1.5):
    global _YDB_DRIVER, _YDB_POOL
    if _YDB_POOL is not None:
        return _YDB_POOL
    endpoint = _normalize_ydb_endpoint(YDB_ENDPOINT)
    if ydb is None or not endpoint or not YDB_DATABASE:
        return None
    with _YDB_LOCK:
        if _YDB_POOL is not None:
            return _YDB_POOL
        try:
            creds = ydb.credentials_from_env_variables()
            cfg = ydb.DriverConfig(
                endpoint=endpoint,
                database=YDB_DATABASE,
                credentials=creds,
            )
            driver = ydb.Driver(cfg)
            driver.wait(timeout=wait_timeout, fail_fast=False)
            _YDB_DRIVER = driver
            _YDB_POOL = ydb.SessionPool(driver)
            return _YDB_POOL
        except Exception as exc:
            if DEBUG_MODE:
                print(
                    json.dumps(
                        {"ts": _now_iso(), "level": "debug", "event": "ydb_init_failed", "error": str(exc)},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            return None


def _ydb_exec(
    query: str,
    params: dict[str, Any] | None = None,
    wait_timeout: float = 1.5,
    read_only: bool = False,
):
    pool = _get_ydb_pool(wait_timeout=wait_timeout)
    if pool is None:
        return None

    def _op(session):
        tx_mode = ydb.OnlineReadOnly() if read_only else ydb.SerializableReadWrite()
        tx = session.transaction(tx_mode)
        if params:
            prepared = session.prepare(query)
            return tx.execute(prepared, params, commit_tx=True)
        return tx.execute(query, {}, commit_tx=True)

    return pool.retry_operation_sync(_op)


def _ydb_scheme_exec(ddl: str, wait_timeout: float = 2.5) -> bool:
    pool = _get_ydb_pool(wait_timeout=wait_timeout)
    if pool is None:
        return False

    def _op(session):
        return session.execute_scheme(ddl)

    try:
        pool.retry_operation_sync(_op)
        return True
    except Exception:
        return False


def _ensure_device_states_auto_co2(wait_timeout: float = 2.0) -> None:
    global _DEVICE_STATES_AUTO_CO2_READY
    if _DEVICE_STATES_AUTO_CO2_READY:
        return
    _ydb_scheme_exec(
        "ALTER TABLE prana_device_states ADD COLUMN auto_co2 Bool;",
        wait_timeout=wait_timeout,
    )
    _ydb_scheme_exec(
        "ALTER TABLE prana_device_states ADD COLUMN vacation_mode Bool;",
        wait_timeout=wait_timeout,
    )
    _DEVICE_STATES_AUTO_CO2_READY = True


def _seed_defaults_map() -> dict[tuple[str, str], str]:
    seeds: dict[tuple[str, str], str] = {}
    if PRANA_API_BASE:
        seeds[("prana", "api_base")] = PRANA_API_BASE
    if PRANA_EMAIL:
        seeds[("prana", "email")] = PRANA_EMAIL
    if PRANA_PASSWORD:
        seeds[("prana", "password")] = PRANA_PASSWORD
    if SECRET_KEY:
        seeds[("prana", "token_secret_key")] = SECRET_KEY
    if TZ_NAME:
        seeds[("prana", "tz_name")] = TZ_NAME
    if TUYA_API_BASE:
        seeds[("tuya", "api_base")] = TUYA_API_BASE
    if TUYA_CLIENT_ID:
        seeds[("tuya", "client_id")] = TUYA_CLIENT_ID
    if TUYA_SECRET:
        seeds[("tuya", "client_secret")] = TUYA_SECRET
    return seeds


def ensure_base_secrets(force_refresh: bool = False, wait_timeout: float = 1.5) -> dict[tuple[str, str], str]:
    global _SECRETS_CACHE, _SECRETS_CACHE_TS, _SECRETS_INIT_DONE
    now = time.monotonic()
    if (
        not force_refresh
        and _SECRETS_INIT_DONE
        and _SECRETS_CACHE
        and (now - _SECRETS_CACHE_TS) < _SECRETS_TTL_SEC
    ):
        return dict(_SECRETS_CACHE)

    with _SECRETS_LOCK:
        now = time.monotonic()
        if (
            not force_refresh
            and _SECRETS_INIT_DONE
            and _SECRETS_CACHE
            and (now - _SECRETS_CACHE_TS) < _SECRETS_TTL_SEC
        ):
            return dict(_SECRETS_CACHE)

        loaded: dict[tuple[str, str], str] = {}
        try:
            res = _ydb_exec(
                "SELECT scope, secret_key, secret_value FROM base_secrets;",
                wait_timeout=wait_timeout,
                read_only=True,
            )
            if res and res[0].rows:
                for r in res[0].rows:
                    sc = str(_decode_val(r.get("scope")) or "").strip()
                    sk = str(_decode_val(r.get("secret_key")) or "").strip()
                    sv = _decode_val(r.get("secret_value"))
                    if sc and sk and sv is not None:
                        loaded[(sc, sk)] = str(sv)

            seeds = _seed_defaults_map()
            missing = {k: v for k, v in seeds.items() if k not in loaded and v}
            if missing:
                now_utc = _to_utc_iso()
                values_sql = ",\n".join(
                    f"({_yql_str(sc)}, {_yql_str(sk)}, {_yql_str(sv)}, Timestamp(\"{now_utc}\"))"
                    for (sc, sk), sv in missing.items()
                )
                upsert_q = f"""
                UPSERT INTO base_secrets (scope, secret_key, secret_value, updated_at)
                VALUES
                {values_sql};
                """
                _ydb_exec(upsert_q, wait_timeout=wait_timeout)
                loaded.update(missing)
                append_log(
                    "system",
                    "base_secrets_initialized",
                    {"added_keys": [f"{sc}:{sk}" for sc, sk in missing.keys()]},
                    level="info",
                )
        except Exception as exc:
            append_log("system", "base_secrets_error", {"error": str(exc)}, level="warn")

        if not loaded:
            loaded = _seed_defaults_map()

        _SECRETS_CACHE = dict(loaded)
        _SECRETS_CACHE_TS = time.monotonic()
        _SECRETS_INIT_DONE = True
        return dict(_SECRETS_CACHE)


def get_secret(scope: str, key: str, default: str = "") -> str:
    secrets = ensure_base_secrets()
    val = secrets.get((str(scope), str(key)))
    return val if val is not None else default


def set_secret(scope: str, key: str, value: str, wait_timeout: float = 1.5) -> bool:
    sc = str(scope or "").strip()
    sk = str(key or "").strip()
    sv = str(value or "").strip()
    if not sc or not sk:
        return False
    now_utc = _to_utc_iso()
    try:
        q = """
        DECLARE $sc AS Utf8;
        DECLARE $sk AS Utf8;
        DECLARE $sv AS Utf8;
        DECLARE $now_ts AS Utf8;
        UPSERT INTO base_secrets (scope, secret_key, secret_value, updated_at)
        VALUES ($sc, $sk, $sv, CAST($now_ts AS Timestamp));
        """
        _ydb_exec(q, params={"$sc": sc, "$sk": sk, "$sv": sv, "$now_ts": now_utc}, wait_timeout=wait_timeout)
        with _SECRETS_LOCK:
            _SECRETS_CACHE[(sc, sk)] = sv
            _SECRETS_CACHE_TS = time.monotonic()
        return True
    except Exception as exc:
        append_log("system", "base_secrets_write_error", {"scope": sc, "key": sk, "error": str(exc)}, level="warn")
        return False


def _to_utc_iso(val: Any = None) -> str:
    if isinstance(val, datetime):
        dt = val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        num = float(val)
        if abs(num) > 1e14:
            num /= 1_000_000.0
        elif abs(num) > 1e11:
            num /= 1_000.0
        dt = datetime.fromtimestamp(num, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(val, str) and val.strip():
        s = val.strip()
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            try:
                return _to_utc_iso(float(s))
            except (ValueError, TypeError, OverflowError):
                return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _latest_ts(*values: Any) -> str:
    best_dt: datetime | None = None
    best_iso: str | None = None
    for val in values:
        if val is None or val == "":
            continue
        iso = _to_utc_iso(val)
        try:
            dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except Exception:
            continue
        if best_dt is None or dt > best_dt:
            best_dt = dt
            best_iso = iso
    return best_iso or _to_utc_iso(_now_iso())


def _yql_str(val: Any) -> str:
    if val is None:
        return "NULL"
    s = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _yql_bool(val: Any) -> str:
    if isinstance(val, str):
        return "true" if val.strip().lower() in ("true", "1", "yes", "on") else "false"
    return "true" if bool(val) else "false"


def _yql_double(val: Any) -> str:
    if val is None or val == "" or isinstance(val, bool):
        return "NULL"
    try:
        num = float(val)
        return repr(num) if math.isfinite(num) else "NULL"
    except (ValueError, TypeError):
        return "NULL"


def _yql_int(val: Any) -> str:
    if val is None or val == "" or isinstance(val, bool):
        return "NULL"
    try:
        return str(int(val))
    except (ValueError, TypeError):
        return "NULL"


def _yql_ts(val: Any) -> str:
    if val is None or val == "":
        return "NULL"
    return f'Timestamp("{_to_utc_iso(val)}")'


def _decode_val(val: Any) -> Any:
    return val.decode("utf-8") if isinstance(val, bytes) else val


def _param_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "on")
    return bool(val)


def _param_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def normalize_hhmm(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or ":" not in s:
        return ""
    parts = s.split(":")
    if len(parts) < 2:
        return ""
    try:
        hh = int(parts[0])
        mm = int(parts[1])
    except (TypeError, ValueError):
        return ""
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return f"{hh:02d}:{mm:02d}"
    return ""


def _opt_double(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (ValueError, TypeError):
        return None


def _opt_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val)
    return s


def _sensor_values_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    for k in ("co2_ppm", "temperature", "humidity"):
        fa = _opt_double(a.get(k))
        fb = _opt_double(b.get(k))
        if fa is None and fb is None:
            continue
        if fa is None or fb is None or abs(fa - fb) > 1e-4:
            return False
    la = str(a.get("co2_level") or "")
    lb = str(b.get("co2_level") or "")
    return la == lb


def save_user_credentials(user_id: str, email: str, password: str, wait_timeout: float = 2.0) -> bool:
    uid = str(user_id or "").strip()
    clean_email = str(email or "").strip()
    clean_pass = str(password or "")
    if not uid or not clean_email or not clean_pass:
        return False
    scope = f"prana:{uid}"
    now_utc = _to_utc_iso()
    try:
        query = """
        DECLARE $sc AS Utf8;
        DECLARE $email AS Utf8;
        DECLARE $password AS Utf8;
        DECLARE $now_ts AS Utf8;
        UPSERT INTO base_secrets (scope, secret_key, secret_value, updated_at)
        VALUES
            ($sc, "email"u, $email, CAST($now_ts AS Timestamp)),
            ($sc, "password"u, $password, CAST($now_ts AS Timestamp));
        """
        _ydb_exec(
            query,
            params={"$sc": scope, "$email": clean_email, "$password": clean_pass, "$now_ts": now_utc},
            wait_timeout=wait_timeout,
        )
        with _SECRETS_LOCK:
            _SECRETS_CACHE[(scope, "email")] = clean_email
            _SECRETS_CACHE[(scope, "password")] = clean_pass
            _SECRETS_CACHE_TS = time.monotonic()
        return True
    except Exception as exc:
        append_log(uid, "ydb_credentials_write_error", {"error": str(exc)}, level="warn")
        return False


def load_user_timezone(user_id: str, wait_timeout: float = 1.5) -> str:
    uid = str(user_id or "").strip()
    if not uid or uid == "system":
        return TZ_NAME
    cached = _USER_TZ_CACHE.get(uid)
    if cached:
        return cached
    scope = f"prana:{uid}"
    try:
        res = _ydb_exec(
            'DECLARE $sc AS Utf8; SELECT secret_value FROM base_secrets WHERE scope = $sc AND secret_key = "tz_name"u;',
            params={"$sc": scope},
            wait_timeout=wait_timeout,
            read_only=True,
        )
        if res and res[0].rows:
            tz_val = (_decode_val(res[0].rows[0].get("secret_value")) or "").strip()
            if tz_val:
                try:
                    ZoneInfo(tz_val)
                    _USER_TZ_CACHE[uid] = tz_val
                    return tz_val
                except Exception as exc:
                    append_log(uid, "ydb_timezone_invalid", {"tz_name": tz_val, "error": str(exc)}, level="warn")
    except Exception as exc:
        append_log(uid, "ydb_timezone_read_error", {"error": str(exc)}, level="warn")
    return TZ_NAME


def save_user_timezone(user_id: str, tz_name: str, wait_timeout: float = 2.0) -> bool:
    uid = str(user_id or "").strip()
    clean_tz = str(tz_name or "").strip()
    if not uid or not clean_tz:
        return False
    try:
        ZoneInfo(clean_tz)
    except Exception:
        return False
    scope = f"prana:{uid}"
    now_utc_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        query = """
        DECLARE $sc AS Utf8;
        DECLARE $tz AS Utf8;
        DECLARE $now_ts AS Utf8;
        UPSERT INTO base_secrets (scope, secret_key, secret_value, updated_at)
        VALUES ($sc, "tz_name"u, $tz, CAST($now_ts AS Timestamp));
        """
        _ydb_exec(query, params={"$sc": scope, "$tz": clean_tz, "$now_ts": now_utc_iso}, wait_timeout=wait_timeout)
        _USER_TZ_CACHE[uid] = clean_tz
        with _SECRETS_LOCK:
            _SECRETS_CACHE[(scope, "tz_name")] = clean_tz
            _SECRETS_CACHE_TS = time.monotonic()
        return True
    except Exception as exc:
        append_log(uid, "ydb_timezone_write_error", {"error": str(exc)}, level="warn")
        return False


def load_user_credentials(user_id: str, wait_timeout: float = 1.5) -> tuple[str, str]:
    uid = str(user_id or "").strip()
    if not uid:
        return PRANA_EMAIL, PRANA_PASSWORD
    scope = f"prana:{uid}"
    try:
        res = _ydb_exec(
            'DECLARE $sc AS Utf8; SELECT secret_key, secret_value FROM base_secrets WHERE scope = $sc AND secret_key IN ("email"u, "password"u);',
            params={"$sc": scope},
            wait_timeout=wait_timeout,
            read_only=True,
        )
        if res and res[0].rows:
            kv = {
                str(_decode_val(r.get("secret_key")) or ""): str(_decode_val(r.get("secret_value")) or "")
                for r in res[0].rows
            }
            email = kv.get("email", "").strip()
            password = kv.get("password", "")
            if email and password:
                return email, password
    except Exception as exc:
        append_log(uid, "ydb_credentials_read_error", {"error": str(exc)}, level="warn")
    return PRANA_EMAIL, PRANA_PASSWORD


def _load_all_credentials(wait_timeout: float = 2.0) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    try:
        res = _ydb_exec(
            'SELECT scope, secret_key, secret_value FROM base_secrets WHERE StartsWith(scope, "prana:"u);',
            wait_timeout=wait_timeout,
            read_only=True,
        )
        if res and res[0].rows:
            tmp: dict[str, dict[str, str]] = {}
            for row in res[0].rows:
                sc = str(_decode_val(row.get("scope")) or "")
                sk = str(_decode_val(row.get("secret_key")) or "")
                sv = str(_decode_val(row.get("secret_value")) or "")
                if sc.startswith("prana:") and sk in ("email", "password"):
                    uid = sc[len("prana:") :]
                    if uid:
                        tmp.setdefault(uid, {})[sk] = sv
            for uid, kv in tmp.items():
                email = kv.get("email", "").strip()
                password = kv.get("password", "")
                if email and password:
                    out[uid] = (email, password)
    except Exception as exc:
        append_log("system", "ydb_all_credentials_read_error", {"error": str(exc)}, level="warn")
    return out


def _rows_to_devices_dict(
    user_id: str,
    rows: list[dict[str, Any]],
    creds: tuple[str, str] | None = None,
) -> dict[str, Any]:
    devices: list[dict[str, Any]] = []
    for r in rows:
        dev_id = _decode_val(r.get("device_id")) or ""
        dev_name = _decode_val(r.get("device_name")) or dev_id
        co2_source = _decode_val(r.get("co2_source")) or "none"
        sensor_id = _decode_val(r.get("sensor_id"))
        raw_auto = r.get("auto_co2")
        auto_co2 = True if raw_auto is None else bool(raw_auto)
        vacation_mode = bool(r.get("vacation_mode", False))
        mini_heater = bool(r.get("mini_heater", False))
        is_on = bool(r.get("is_on", False))
        speed = _decode_val(r.get("speed"))
        co2_ppm = r.get("co2_ppm")
        co2_level = _decode_val(r.get("co2_level"))
        temperature = r.get("temperature")
        humidity = r.get("humidity")
        last_cmd_raw = r.get("last_command_at")
        updated_raw = r.get("updated_at")
        updated_iso = _to_utc_iso(updated_raw) if updated_raw is not None else _now_iso()

        devices.append(
            {
                "id": dev_id,
                "name": dev_name,
                "co2_source": co2_source,
                "sensor_id": sensor_id,
                "auto_co2": auto_co2,
                "vacation_mode": vacation_mode,
                "mini_heater": mini_heater,
                "last_command_at": _to_utc_iso(last_cmd_raw) if last_cmd_raw is not None else None,
                "updated_at": updated_iso,
                "last_sensor": {
                    "co2_ppm": co2_ppm,
                    "co2_level": co2_level,
                    "temperature": temperature,
                    "humidity": humidity,
                    "updated_at": updated_iso,
                },
                "state": {
                    "is_on": is_on,
                    "speed": speed,
                    "mini_heater": mini_heater,
                    "defrost": False,
                    "updated_at": updated_iso,
                },
            }
        )
    email, password = creds if creds else (PRANA_EMAIL, PRANA_PASSWORD)
    return {
        "user_id": user_id,
        "email": email or PRANA_EMAIL,
        "password": password or PRANA_PASSWORD,
        "devices": devices,
    }


def list_all_user_configs() -> list[tuple[str, dict[str, Any]]]:
    try:
        _ensure_device_states_auto_co2(wait_timeout=2.0)
        res = _ydb_exec(
            """
            SELECT
                user_id, device_id, device_name, co2_source, sensor_id,
                auto_co2, vacation_mode, mini_heater, is_on, speed, co2_ppm, co2_level,
                temperature, humidity, last_command_at, updated_at
            FROM prana_device_states;
            """,
            wait_timeout=3.0,
            read_only=True,
        )
        creds_map = _load_all_credentials(wait_timeout=2.0)
        grouped: dict[str, list[dict[str, Any]]] = {}
        if res and res[0].rows:
            for row in res[0].rows:
                uid = _decode_val(row.get("user_id")) or ""
                if uid:
                    grouped.setdefault(uid, []).append(row)
        return [
            (uid, _rows_to_devices_dict(uid, r_list, creds=creds_map.get(uid)))
            for uid, r_list in sorted(grouped.items())
        ]
    except Exception as exc:
        append_log("system", "ydb_list_configs_error", {"error": str(exc)}, level="error")
        return []


def load_device_configs(user_id: str, wait_timeout: float = 1.5) -> dict[str, Any]:
    uid = str(user_id or "").strip()
    if not uid:
        return {"user_id": "", "email": PRANA_EMAIL, "password": PRANA_PASSWORD, "devices": []}
    creds = load_user_credentials(uid, wait_timeout=wait_timeout)
    try:
        _ensure_device_states_auto_co2(wait_timeout=wait_timeout)
        query = """
        DECLARE $uid AS Utf8;
        SELECT
            user_id, device_id, device_name, co2_source, sensor_id,
            auto_co2, vacation_mode, mini_heater, is_on, speed, co2_ppm, co2_level,
            temperature, humidity, last_command_at, updated_at
        FROM prana_device_states
        WHERE user_id = $uid;
        """
        res = _ydb_exec(query, params={"$uid": uid}, wait_timeout=wait_timeout, read_only=True)
        if res and res[0].rows:
            return _rows_to_devices_dict(uid, list(res[0].rows), creds=creds)
    except Exception as exc:
        append_log(uid, "ydb_config_read_error", {"error": str(exc)}, level="error")
    return {"user_id": uid, "email": creds[0], "password": creds[1], "devices": []}


def save_device_configs(user_id: str, data: dict[str, Any], wait_timeout: float = 2.0) -> bool:
    uid = str(user_id or "").strip()
    if not uid:
        return False
    payload_dict = data if isinstance(data, dict) else {"devices": []}
    devices = payload_dict.get("devices") if isinstance(payload_dict.get("devices"), list) else []

    email = str(payload_dict.get("email") or "").strip()
    password = str(payload_dict.get("password") or "")
    if email and password:
        save_user_credentials(uid, email, password, wait_timeout=wait_timeout)

    try:
        _ensure_device_states_auto_co2(wait_timeout=wait_timeout)
        for dev in devices:
            if not isinstance(dev, dict):
                continue
            dev_id = str(dev.get("id") or dev.get("device_id") or "").strip()
            if not dev_id:
                continue
            state = dev.get("state") if isinstance(dev.get("state"), dict) else {}
            last_sensor = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}
            updated_at = _latest_ts(
                dev.get("updated_at"),
                state.get("updated_at"),
                last_sensor.get("updated_at"),
            )
            last_cmd_at = dev.get("last_command_at") or state.get("last_command_at")

            query = f"""
            UPSERT INTO prana_device_states (
                user_id, device_id, device_name, co2_source, sensor_id,
                auto_co2, vacation_mode, mini_heater, is_on, speed, co2_ppm, co2_level,
                temperature, humidity, last_command_at, updated_at
            ) VALUES (
                {_yql_str(uid)},
                {_yql_str(dev_id)},
                {_yql_str(dev.get("name") or dev.get("device_name") or dev_id)},
                {_yql_str(dev.get("co2_source") or "none")},
                {_yql_str(dev.get("sensor_id"))},
                {_yql_bool(dev.get("auto_co2", True))},
                {_yql_bool(dev.get("vacation_mode", False))},
                {_yql_bool(state.get("mini_heater") if "mini_heater" in state else dev.get("mini_heater", False))},
                {_yql_bool(state.get("is_on", False))},
                {_yql_str(state.get("speed"))},
                {_yql_double(last_sensor.get("co2_ppm", state.get("co2_ppm")))},
                {_yql_str(last_sensor.get("co2_level", state.get("co2_level")))},
                {_yql_double(last_sensor.get("temperature", state.get("temperature")))},
                {_yql_double(last_sensor.get("humidity", state.get("humidity")))},
                {_yql_ts(last_cmd_at)},
                {_yql_ts(updated_at)}
            );
            """
            _ydb_exec(query, wait_timeout=wait_timeout)
        return True
    except Exception as exc:
        append_log(uid, "ydb_config_write_error", {"error": str(exc)}, level="error")
        return False


def save_device_configs_async(user_id: str, data: dict[str, Any]) -> None:
    snapshot = json.loads(json.dumps(data if isinstance(data, dict) else {"devices": []}, ensure_ascii=False))

    def _worker() -> None:
        try:
            save_device_configs(user_id, snapshot, wait_timeout=3.0)
        except Exception as exc:
            append_log(user_id, "ydb_async_config_write_error", {"error": str(exc)}, level="warn")

    threading.Thread(target=_worker, daemon=True).start()


def update_device_configs_atomic(user_id: str, mutator: Any) -> tuple[dict[str, Any], bool]:
    current = load_device_configs(user_id, wait_timeout=2.0)
    candidate = mutator(json.loads(json.dumps(current, ensure_ascii=False)))
    if not isinstance(candidate, dict) or not isinstance(candidate.get("devices"), list):
        candidate = current
    ok = save_device_configs(user_id, candidate, wait_timeout=2.0)
    if not ok:
        append_log(user_id, "config_atomic_update_failed", {"user_id": str(user_id)}, level="warn")
    return candidate, ok


def save_sensor_state(
    user_id: str,
    device_id: str,
    sensor_reading: dict[str, Any],
    prev_sensor: dict[str, Any] | None = None,
    wait_timeout: float = 1.5,
) -> dict[str, Any]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    if not uid or not dev_id:
        return {}
    if isinstance(prev_sensor, dict) and _sensor_values_equal(prev_sensor, sensor_reading):
        return {"skipped": True}
    now_utc = _to_utc_iso(_now_iso())
    try:
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        DECLARE $co2_ppm AS Double?;
        DECLARE $co2_level AS Utf8?;
        DECLARE $temperature AS Double?;
        DECLARE $humidity AS Double?;
        DECLARE $now_ts AS Utf8;
        UPDATE prana_device_states
        SET co2_ppm = $co2_ppm,
            co2_level = $co2_level,
            temperature = $temperature,
            humidity = $humidity,
            updated_at = CAST($now_ts AS Timestamp)
        WHERE user_id = $uid AND device_id = $dev_id;
        """
        raw_lvl = sensor_reading.get("co2_level")
        params = {
            "$uid": uid,
            "$dev_id": dev_id,
            "$co2_ppm": _opt_double(sensor_reading.get("co2_ppm")),
            "$co2_level": str(raw_lvl) if raw_lvl is not None and raw_lvl != "" else None,
            "$temperature": _opt_double(sensor_reading.get("temperature")),
            "$humidity": _opt_double(sensor_reading.get("humidity")),
            "$now_ts": now_utc,
        }
        _ydb_exec(query, params=params, wait_timeout=wait_timeout)
    except Exception as exc:
        append_log(uid, "ydb_sensor_state_write_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
    return {}


def save_applied_state(
    user_id: str,
    device_id: str,
    patch: dict[str, Any],
    mark_command: bool = False,
    wait_timeout: float = 2.0,
) -> dict[str, Any]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    if not uid or not dev_id or not isinstance(patch, dict):
        return {"ok": False}

    now_utc = _to_utc_iso(_now_iso())
    is_on_val = bool(patch["is_on"]) if "is_on" in patch and patch["is_on"] is not None else None
    raw_speed = patch.get("speed") if "speed" in patch else None
    speed_val = str(raw_speed).strip() if raw_speed is not None and str(raw_speed).strip() else None
    heater_val = bool(patch["mini_heater"]) if "mini_heater" in patch and patch["mini_heater"] is not None else None
    vac_val = bool(patch["vacation_mode"]) if "vacation_mode" in patch and patch["vacation_mode"] is not None else None
    last_cmd_val = now_utc if mark_command else None

    try:
        _ensure_device_states_auto_co2(wait_timeout=wait_timeout)
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        DECLARE $is_on AS Bool?;
        DECLARE $speed AS Utf8?;
        DECLARE $mini_heater AS Bool?;
        DECLARE $vacation_mode AS Bool?;
        DECLARE $last_command_at AS Utf8?;
        DECLARE $now_ts AS Utf8;
        UPDATE prana_device_states
        SET is_on = COALESCE($is_on, is_on),
            speed = COALESCE($speed, speed),
            mini_heater = COALESCE($mini_heater, mini_heater),
            vacation_mode = COALESCE($vacation_mode, vacation_mode),
            last_command_at = COALESCE(CAST($last_command_at AS Timestamp?), last_command_at),
            updated_at = CAST($now_ts AS Timestamp)
        WHERE user_id = $uid AND device_id = $dev_id;
        """
        params = {
            "$uid": uid,
            "$dev_id": dev_id,
            "$is_on": is_on_val,
            "$speed": speed_val,
            "$mini_heater": heater_val,
            "$vacation_mode": vac_val,
            "$last_command_at": last_cmd_val,
            "$now_ts": now_utc,
        }
        res = _ydb_exec(query, params=params, wait_timeout=wait_timeout)
        if res is None:
            append_log(uid, "ydb_applied_state_write_none", {"device_id": dev_id}, level="warn")
            return {"ok": False}
        return {"ok": True}
    except Exception as exc:
        append_log(uid, "ydb_applied_state_write_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
        return {"ok": False}


def _ensure_regulation_tables(wait_timeout: float = 2.0) -> None:
    global _REGULATION_TABLES_READY
    if _REGULATION_TABLES_READY:
        return
    ddl_rules = """
    CREATE TABLE prana_co2_regulation_rules (
        user_id Utf8 NOT NULL,
        device_id Utf8 NOT NULL,
        device_name Utf8,
        profile_id Utf8,
        predictive_enabled Bool,
        yellow_ppm Double,
        red_ppm Double,
        hysteresis_ppm Double,
        window_minutes Int32,
        look_ahead_minutes Int32,
        min_r2 Double,
        min_slope_ppm_h Double,
        min_hold_minutes Int32,
        min_points Int32,
        ignore_negative_slope Bool,
        speed_green Utf8,
        speed_yellow Utf8,
        speed_red Utf8,
        window_start Utf8,
        window_end Utf8,
        updated_at Timestamp,
        PRIMARY KEY (user_id, device_id)
    );
    """
    _ydb_scheme_exec(ddl_rules, wait_timeout=wait_timeout)

    lookahead_cols = (
        ("hold_until", "Timestamp"),
        ("window_reset_at", "Timestamp"),
        ("last_predictive_at", "Timestamp"),
        ("last_slope_ppm_h", "Double"),
        ("last_r2", "Double"),
        ("last_predicted_co2", "Double"),
        ("last_eff_co2", "Double"),
        ("last_target_speed", "Utf8"),
        ("window_override_mode", "Utf8"),
        ("window_override_until", "Timestamp"),
    )
    for col_name, col_type in lookahead_cols:
        _ydb_scheme_exec(
            f"ALTER TABLE prana_co2_lookahead_state ADD COLUMN {col_name} {col_type};",
            wait_timeout=wait_timeout,
        )
    ddl_profiles = """
    CREATE TABLE prana_room_profiles (
        user_id Utf8 NOT NULL,
        profile_id Utf8 NOT NULL,
        profile_name Utf8,
        description Utf8,
        predictive_enabled Bool,
        yellow_ppm Double,
        red_ppm Double,
        hysteresis_ppm Double,
        window_minutes Int32,
        look_ahead_minutes Int32,
        min_r2 Double,
        min_slope_ppm_h Double,
        min_hold_minutes Int32,
        min_points Int32,
        ignore_negative_slope Bool,
        speed_green Utf8,
        speed_yellow Utf8,
        speed_red Utf8,
        window_start Utf8,
        window_end Utf8,
        created_at Timestamp,
        updated_at Timestamp,
        PRIMARY KEY (user_id, profile_id)
    );
    """
    _ydb_scheme_exec(ddl_profiles, wait_timeout=wait_timeout)
    for col_name, col_type in (("profile_id", "Utf8"), ("window_start", "Utf8"), ("window_end", "Utf8")):
        _ydb_scheme_exec(
            f"ALTER TABLE prana_co2_regulation_rules ADD COLUMN {col_name} {col_type};",
            wait_timeout=wait_timeout,
        )
    _REGULATION_TABLES_READY = True


def default_regulation_rule(user_id: str, device_id: str, device_name: str = "") -> dict[str, Any]:
    return {
        "user_id": str(user_id or "").strip(),
        "device_id": str(device_id or "").strip(),
        "device_name": str(device_name or device_id or "").strip(),
        "profile_id": "",
        "predictive_enabled": bool(CO2_PREDICTIVE_ENABLED),
        "yellow_ppm": float(CO2_YELLOW_PPM),
        "red_ppm": float(CO2_RED_PPM),
        "hysteresis_ppm": float(CO2_HYSTERESIS_PPM),
        "window_minutes": int(CO2_WINDOW_MINUTES),
        "look_ahead_minutes": int(CO2_LOOK_AHEAD_MINUTES),
        "min_r2": float(CO2_MIN_R2),
        "min_slope_ppm_h": float(CO2_MIN_SLOPE_PPM_H),
        "min_hold_minutes": int(CO2_MIN_HOLD_MINUTES),
        "min_points": int(CO2_MIN_POINTS),
        "ignore_negative_slope": bool(CO2_IGNORE_NEGATIVE_SLOPE),
        "speed_green": str(AUTO_SPEED_GREEN),
        "speed_yellow": str(AUTO_SPEED_YELLOW),
        "speed_red": str(AUTO_SPEED_RED),
        "window_start": "",
        "window_end": "",
    }


def _pick_float(val: Any, fallback: float) -> float:
    if val is None or isinstance(val, bool):
        return fallback
    try:
        num = float(val)
        return num if math.isfinite(num) else fallback
    except (TypeError, ValueError):
        return fallback


def _pick_int(val: Any, fallback: int) -> int:
    if val is None or isinstance(val, bool):
        return fallback
    try:
        return int(val)
    except (TypeError, ValueError):
        return fallback


def save_device_regulation_rule(rule: dict[str, Any], wait_timeout: float = 2.0) -> bool:
    uid = str(rule.get("user_id") or "").strip()
    dev_id = str(rule.get("device_id") or "").strip()
    if not uid or not dev_id:
        return False
    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))
    now_utc = _to_utc_iso(_now_iso())
    try:
        _ensure_regulation_tables(wait_timeout=wait_timeout)
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        DECLARE $dev_name AS Utf8;
        DECLARE $profile_id AS Utf8;
        DECLARE $predictive_enabled AS Bool;
        DECLARE $yellow_ppm AS Double?;
        DECLARE $red_ppm AS Double?;
        DECLARE $hysteresis_ppm AS Double?;
        DECLARE $window_minutes AS Int32;
        DECLARE $look_ahead_minutes AS Int32;
        DECLARE $min_r2 AS Double?;
        DECLARE $min_slope_ppm_h AS Double?;
        DECLARE $min_hold_minutes AS Int32;
        DECLARE $min_points AS Int32;
        DECLARE $ignore_negative_slope AS Bool;
        DECLARE $speed_green AS Utf8;
        DECLARE $speed_yellow AS Utf8;
        DECLARE $speed_red AS Utf8;
        DECLARE $window_start AS Utf8;
        DECLARE $window_end AS Utf8;
        DECLARE $now_ts AS Utf8;
        UPSERT INTO prana_co2_regulation_rules (
            user_id, device_id, device_name, profile_id, predictive_enabled,
            yellow_ppm, red_ppm, hysteresis_ppm,
            window_minutes, look_ahead_minutes, min_r2, min_slope_ppm_h,
            min_hold_minutes, min_points, ignore_negative_slope,
            speed_green, speed_yellow, speed_red, window_start, window_end, updated_at
        ) VALUES (
            $uid, $dev_id, $dev_name, $profile_id, $predictive_enabled,
            $yellow_ppm, $red_ppm, $hysteresis_ppm,
            $window_minutes, $look_ahead_minutes, $min_r2, $min_slope_ppm_h,
            $min_hold_minutes, $min_points, $ignore_negative_slope,
            $speed_green, $speed_yellow, $speed_red, $window_start, $window_end, CAST($now_ts AS Timestamp)
        );
        """
        params = {
            "$uid": uid,
            "$dev_id": dev_id,
            "$dev_name": str(rule.get("device_name") or dev_id),
            "$profile_id": str(rule.get("profile_id") or "").strip(),
            "$predictive_enabled": _param_bool(rule.get("predictive_enabled"), True),
            "$yellow_ppm": _opt_double(rule.get("yellow_ppm")),
            "$red_ppm": _opt_double(rule.get("red_ppm")),
            "$hysteresis_ppm": _opt_double(rule.get("hysteresis_ppm")),
            "$window_minutes": _param_int(rule.get("window_minutes"), int(CO2_WINDOW_MINUTES)),
            "$look_ahead_minutes": _param_int(rule.get("look_ahead_minutes"), int(CO2_LOOK_AHEAD_MINUTES)),
            "$min_r2": _opt_double(rule.get("min_r2")),
            "$min_slope_ppm_h": _opt_double(rule.get("min_slope_ppm_h")),
            "$min_hold_minutes": _param_int(rule.get("min_hold_minutes"), int(CO2_MIN_HOLD_MINUTES)),
            "$min_points": _param_int(rule.get("min_points"), int(CO2_MIN_POINTS)),
            "$ignore_negative_slope": _param_bool(rule.get("ignore_negative_slope"), True),
            "$speed_green": str(rule.get("speed_green") or AUTO_SPEED_GREEN),
            "$speed_yellow": str(rule.get("speed_yellow") or AUTO_SPEED_YELLOW),
            "$speed_red": str(rule.get("speed_red") or AUTO_SPEED_RED),
            "$window_start": win_start,
            "$window_end": win_end,
            "$now_ts": now_utc,
        }
        _ydb_exec(query, params=params, wait_timeout=wait_timeout)
        return True
    except Exception as exc:
        append_log(uid, "ydb_regulation_rule_write_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
        return False


def load_device_regulation_rule(
    user_id: str,
    device_id: str,
    device_name: str = "",
    ensure_row: bool = True,
    wait_timeout: float = 1.5,
) -> dict[str, Any]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    rule = default_regulation_rule(uid, dev_id, device_name=device_name)
    if not uid or not dev_id:
        return rule
    try:
        _ensure_regulation_tables(wait_timeout=wait_timeout)
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        SELECT
            device_name, profile_id, predictive_enabled, yellow_ppm, red_ppm, hysteresis_ppm,
            window_minutes, look_ahead_minutes, min_r2, min_slope_ppm_h,
            min_hold_minutes, min_points, ignore_negative_slope,
            speed_green, speed_yellow, speed_red, window_start, window_end
        FROM prana_co2_regulation_rules
        WHERE user_id = $uid AND device_id = $dev_id;
        """
        res = _ydb_exec(query, params={"$uid": uid, "$dev_id": dev_id}, wait_timeout=wait_timeout, read_only=True)
        if res and res[0].rows:
            r = res[0].rows[0]
            if r.get("predictive_enabled") is not None:
                rule["predictive_enabled"] = bool(r.get("predictive_enabled"))
            rule["device_name"] = _decode_val(r.get("device_name")) or rule["device_name"]
            rule["profile_id"] = str(_decode_val(r.get("profile_id")) or "").strip()
            rule["yellow_ppm"] = _pick_float(r.get("yellow_ppm"), rule["yellow_ppm"])
            rule["red_ppm"] = _pick_float(r.get("red_ppm"), rule["red_ppm"])
            rule["hysteresis_ppm"] = _pick_float(r.get("hysteresis_ppm"), rule["hysteresis_ppm"])
            rule["window_minutes"] = max(5, _pick_int(r.get("window_minutes"), rule["window_minutes"]))
            rule["look_ahead_minutes"] = max(0, _pick_int(r.get("look_ahead_minutes"), rule["look_ahead_minutes"]))
            rule["min_r2"] = min(1.0, max(0.0, _pick_float(r.get("min_r2"), rule["min_r2"])))
            rule["min_slope_ppm_h"] = max(0.0, _pick_float(r.get("min_slope_ppm_h"), rule["min_slope_ppm_h"]))
            rule["min_hold_minutes"] = max(0, _pick_int(r.get("min_hold_minutes"), rule["min_hold_minutes"]))
            rule["min_points"] = max(3, _pick_int(r.get("min_points"), rule["min_points"]))
            if r.get("ignore_negative_slope") is not None:
                rule["ignore_negative_slope"] = bool(r.get("ignore_negative_slope"))
            rule["speed_green"] = (_decode_val(r.get("speed_green")) or rule["speed_green"]).strip()
            rule["speed_yellow"] = (_decode_val(r.get("speed_yellow")) or rule["speed_yellow"]).strip()
            rule["speed_red"] = (_decode_val(r.get("speed_red")) or rule["speed_red"]).strip()
            rule["window_start"] = normalize_hhmm(_decode_val(r.get("window_start")))
            rule["window_end"] = normalize_hhmm(_decode_val(r.get("window_end")))
            return rule
        if ensure_row:
            if save_device_regulation_rule(rule, wait_timeout=wait_timeout):
                append_log(
                    uid,
                    "co2_regulation_rule_seeded",
                    {
                        "device_id": dev_id,
                        "device_name": rule["device_name"],
                        "red_ppm": rule["red_ppm"],
                        "window_minutes": rule["window_minutes"],
                        "look_ahead_minutes": rule["look_ahead_minutes"],
                        "min_hold_minutes": rule["min_hold_minutes"],
                    },
                )
    except Exception as exc:
        append_log(uid, "ydb_regulation_rule_read_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
    return rule


def load_recent_co2_points(
    user_id: str,
    device_id: str,
    window_minutes: int,
    min_ts: Any = None,
    wait_timeout: float = 1.5,
) -> list[tuple[datetime, float]]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    if not uid or not dev_id or window_minutes <= 0:
        return []
    since_dt = datetime.now(timezone.utc) - timedelta(minutes=int(window_minutes))
    if min_ts is not None and min_ts != "":
        try:
            min_iso = _to_utc_iso(min_ts)
            min_dt = datetime.fromisoformat(min_iso.replace("Z", "+00:00"))
            if min_dt > since_dt:
                since_dt = min_dt
        except Exception as exc:
            append_log(uid, "ydb_recent_co2_min_ts_error", {"device_id": dev_id, "min_ts": str(min_ts), "error": str(exc)}, level="warn")
    since_utc = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    points: list[tuple[datetime, float]] = []
    try:
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        DECLARE $since_ts AS Utf8;
        SELECT ts, co2_ppm
        FROM prana_telemetry_points
        WHERE user_id = $uid
          AND device_id = $dev_id
          AND ts >= CAST($since_ts AS Timestamp)
        ORDER BY ts ASC;
        """
        res = _ydb_exec(
            query,
            params={"$uid": uid, "$dev_id": dev_id, "$since_ts": since_utc},
            wait_timeout=wait_timeout,
            read_only=True,
        )
        if res and res[0].rows:
            for r in res[0].rows:
                raw_co2 = r.get("co2_ppm")
                if raw_co2 is None or isinstance(raw_co2, bool):
                    continue
                try:
                    co2_val = float(raw_co2)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(co2_val) or co2_val <= 0:
                    continue
                raw_ts = r.get("ts")
                if raw_ts is None:
                    continue
                ts_iso = _to_utc_iso(raw_ts)
                dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
                points.append((dt, co2_val))
    except Exception as exc:
        append_log(uid, "ydb_recent_co2_read_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
    return points


def _parse_hhmm_minutes(hhmm: str) -> tuple[int, int] | None:
    norm = normalize_hhmm(hhmm)
    if not norm:
        return None
    hh, mm = norm.split(":", 1)
    return int(hh), int(mm)


def compute_next_window_boundary_utc(
    now_local: datetime,
    window_start: str,
    window_end: str,
    target_boundary: str,
) -> datetime | None:
    start_hm = _parse_hhmm_minutes(window_start)
    end_hm = _parse_hhmm_minutes(window_end)
    if start_hm is None or end_hm is None or start_hm == end_hm:
        return None
    hm = end_hm if target_boundary == "end" else start_hm
    cand = now_local.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    if cand <= now_local:
        cand = cand + timedelta(days=1)
    return cand.astimezone(timezone.utc)


def resolve_effective_window(
    now_local: datetime,
    window_start: str,
    window_end: str,
    lh_state: dict[str, Any] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    start_hm = _parse_hhmm_minutes(window_start)
    end_hm = _parse_hhmm_minutes(window_end)
    has_window = start_hm is not None and end_hm is not None and start_hm != end_hm
    if not has_window:
        base_in = True
    else:
        start_m = start_hm[0] * 60 + start_hm[1]
        end_m = end_hm[0] * 60 + end_hm[1]
        cur_m = now_local.hour * 60 + now_local.minute
        if start_m < end_m:
            base_in = start_m <= cur_m < end_m
        else:
            base_in = cur_m >= start_m or cur_m < end_m

    st = lh_state if isinstance(lh_state, dict) else {}
    mode = str(st.get("window_override_mode") or "").strip().lower()
    until_raw = st.get("window_override_until")
    until_dt = None
    if until_raw:
        try:
            until_dt = datetime.fromisoformat(str(until_raw).replace("Z", "+00:00"))
            if until_dt.tzinfo is None:
                until_dt = until_dt.replace(tzinfo=timezone.utc)
        except Exception:
            until_dt = None
    cur_utc = now_utc if now_utc is not None else now_local.astimezone(timezone.utc)

    override_active = False
    override_expired = False
    eff_in = base_in
    if has_window and mode in ("force_in", "force_out") and until_dt is not None:
        if cur_utc < until_dt:
            override_active = True
            eff_in = (mode == "force_in")
        else:
            override_expired = True
    elif (not has_window) and (mode or until_raw):
        override_expired = True

    return {
        "in_window": eff_in,
        "base_in_window": base_in,
        "has_window": has_window,
        "override_mode": mode if override_active else "",
        "override_until": _to_utc_iso(until_dt) if (override_active and until_dt is not None) else None,
        "override_active": override_active,
        "override_expired": override_expired,
    }


def load_lookahead_state(user_id: str, device_id: str, wait_timeout: float = 1.5) -> dict[str, Any]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    if not uid or not dev_id:
        return {}
    try:
        _ensure_regulation_tables(wait_timeout=wait_timeout)
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        SELECT
            hold_until, window_reset_at, last_predictive_at, last_slope_ppm_h, last_r2,
            last_predicted_co2, last_eff_co2, last_target_speed,
            window_override_mode, window_override_until, updated_at
        FROM prana_co2_lookahead_state
        WHERE user_id = $uid AND device_id = $dev_id;
        """
        res = _ydb_exec(query, params={"$uid": uid, "$dev_id": dev_id}, wait_timeout=wait_timeout, read_only=True)
        if res and res[0].rows:
            r = res[0].rows[0]
            hold_raw = r.get("hold_until")
            reset_raw = r.get("window_reset_at")
            pred_raw = r.get("last_predictive_at")
            upd_raw = r.get("updated_at")
            return {
                "hold_until": _to_utc_iso(hold_raw) if hold_raw is not None else None,
                "window_reset_at": _to_utc_iso(reset_raw) if reset_raw is not None else None,
                "last_predictive_at": _to_utc_iso(pred_raw) if pred_raw is not None else None,
                "last_slope_ppm_h": r.get("last_slope_ppm_h"),
                "last_r2": r.get("last_r2"),
                "last_predicted_co2": r.get("last_predicted_co2"),
                "last_eff_co2": r.get("last_eff_co2"),
                "last_target_speed": _decode_val(r.get("last_target_speed")),
                "window_override_mode": _decode_val(r.get("window_override_mode")),
                "window_override_until": _to_utc_iso(r.get("window_override_until")) if r.get("window_override_until") is not None else None,
                "updated_at": _to_utc_iso(upd_raw) if upd_raw is not None else None,
            }
    except Exception as exc:
        append_log(uid, "ydb_lookahead_read_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
    return {}


def save_lookahead_state(user_id: str, device_id: str, state: dict[str, Any], wait_timeout: float = 1.5) -> bool:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    if not uid or not dev_id:
        return False
    try:
        _ensure_regulation_tables(wait_timeout=wait_timeout)
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        DECLARE $hold_until AS Utf8?;
        DECLARE $window_reset_at AS Utf8?;
        DECLARE $last_predictive_at AS Utf8?;
        DECLARE $last_slope_ppm_h AS Double?;
        DECLARE $last_r2 AS Double?;
        DECLARE $last_predicted_co2 AS Double?;
        DECLARE $last_eff_co2 AS Double?;
        DECLARE $last_target_speed AS Utf8?;
        DECLARE $window_override_mode AS Utf8?;
        DECLARE $window_override_until AS Utf8?;
        DECLARE $now_ts AS Utf8;
        UPSERT INTO prana_co2_lookahead_state (
            user_id, device_id, hold_until, window_reset_at, last_predictive_at,
            last_slope_ppm_h, last_r2, last_predicted_co2, last_eff_co2,
            last_target_speed, window_override_mode, window_override_until, updated_at
        ) VALUES (
            $uid,
            $dev_id,
            CAST($hold_until AS Timestamp),
            CAST($window_reset_at AS Timestamp),
            CAST($last_predictive_at AS Timestamp),
            $last_slope_ppm_h,
            $last_r2,
            $last_predicted_co2,
            $last_eff_co2,
            $last_target_speed,
            $window_override_mode,
            CAST($window_override_until AS Timestamp),
            CAST($now_ts AS Timestamp)
        );
        """
        ov_mode = str(state.get("window_override_mode") or "").strip().lower() or None
        ov_until = _to_utc_iso(state.get("window_override_until")) if state.get("window_override_until") else None
        params = {
            "$uid": uid,
            "$dev_id": dev_id,
            "$hold_until": _to_utc_iso(state.get("hold_until")) if state.get("hold_until") else None,
            "$window_reset_at": _to_utc_iso(state.get("window_reset_at")) if state.get("window_reset_at") else None,
            "$last_predictive_at": _to_utc_iso(state.get("last_predictive_at")) if state.get("last_predictive_at") else None,
            "$last_slope_ppm_h": _opt_double(state.get("last_slope_ppm_h")),
            "$last_r2": _opt_double(state.get("last_r2")),
            "$last_predicted_co2": _opt_double(state.get("last_predicted_co2")),
            "$last_eff_co2": _opt_double(state.get("last_eff_co2")),
            "$last_target_speed": str(state.get("last_target_speed")) if state.get("last_target_speed") else None,
            "$window_override_mode": ov_mode,
            "$window_override_until": ov_until,
            "$now_ts": _to_utc_iso(_now_iso()),
        }
        _ydb_exec(query, params=params, wait_timeout=wait_timeout)
        return True
    except Exception as exc:
        append_log(uid, "ydb_lookahead_write_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
        return False


def append_analytics_row(user_id: str, row: dict[str, Any]) -> None:
    uid = str(user_id or "").strip()
    dev_id = str(row.get("device_id") or "").strip()
    if not uid or not dev_id:
        return

    ts_raw = row.get("timestamp") or _now_iso()
    ts_utc = _to_utc_iso(ts_raw)
    dt_utc = datetime.fromisoformat(ts_utc.replace("Z", "+00:00"))
    exp_utc = (dt_utc + timedelta(days=max(1, TELEMETRY_TTL_DAYS))).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        query = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        DECLARE $ts_str AS Utf8;
        DECLARE $dev_name AS Utf8;
        DECLARE $co2_ppm AS Double?;
        DECLARE $temp_c AS Double?;
        DECLARE $hum_pct AS Double?;
        DECLARE $target_speed AS Utf8?;
        DECLARE $applied_speed AS Utf8?;
        DECLARE $is_on AS Bool;
        DECLARE $mini_heater AS Bool;
        DECLARE $defrost AS Bool;
        DECLARE $status AS Utf8;
        DECLARE $exp_str AS Utf8;
        UPSERT INTO prana_telemetry_points (
            user_id, device_id, ts, device_name, co2_ppm, temperature_c, humidity_pct,
            target_speed, applied_speed, is_on, mini_heater, defrost, status, expires_at
        ) VALUES (
            $uid, $dev_id, COALESCE(CAST($ts_str AS Timestamp), CurrentUtcTimestamp()), $dev_name, $co2_ppm, $temp_c, $hum_pct,
            $target_speed, $applied_speed, $is_on, $mini_heater, $defrost, $status, CAST($exp_str AS Timestamp)
        );
        """
        params = {
            "$uid": uid,
            "$dev_id": dev_id,
            "$ts_str": ts_utc,
            "$dev_name": str(row.get("device_name") or dev_id),
            "$co2_ppm": _opt_double(row.get("co2_ppm")),
            "$temp_c": _opt_double(row.get("temperature_c")),
            "$hum_pct": _opt_double(row.get("humidity_pct")),
            "$target_speed": str(row.get("target_speed")) if row.get("target_speed") is not None else None,
            "$applied_speed": str(row.get("applied_speed")) if row.get("applied_speed") is not None else None,
            "$is_on": bool(row.get("is_on", True)),
            "$mini_heater": bool(row.get("mini_heater", False)),
            "$defrost": bool(row.get("defrost", False)),
            "$status": str(row.get("status") or "ok"),
            "$exp_str": exp_utc,
        }
        _ydb_exec(query, params=params, wait_timeout=2.5)
    except Exception as exc:
        append_log(uid, "ydb_telemetry_write_error", {"device_id": dev_id, "error": str(exc)}, level="warn")


def append_log(user_id: str, event_type: str, details: dict[str, Any] | None = None, level: str = "info") -> None:
    ev = str(event_type or "").strip()
    safe_details = sanitize_for_log(details or {})
    lvl = str(level or "info").lower()
    raw_uid = str(user_id or "").strip()
    now_dt = _now_dt(raw_uid)
    day_str = now_dt.strftime("%Y-%m-%d")

    if ev in TRIGGER_START_EVENTS:
        if not DEBUG_MODE:
            return
        triggers_path = Path(LOGS_DIR) / f"{day_str}_triggers.log"
        entry = {
            "ts": _now_iso(),
            "level": "debug",
            "event": ev,
            "details": safe_details,
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        try:
            _ensure_parent(triggers_path)
            with triggers_path.open("a", encoding="utf-8") as f:
                f.write(line)
        except Exception as exc:
            print(
                json.dumps(
                    {
                        "ts": _now_iso(),
                        "level": "error",
                        "event": "trigger_log_write_failed",
                        "path": str(triggers_path),
                        "error": str(exc),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        return

    if lvl == "debug" and not DEBUG_MODE:
        return

    if not raw_uid or raw_uid.lower() == "system":
        entry = {
            "ts": _now_iso(raw_uid),
            "level": lvl,
            "event": ev,
            "details": safe_details,
        }
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        return

    safe_user = _safe_id(raw_uid, "default")
    log_path = Path(LOGS_DIR) / f"{day_str}_{safe_user}.log"
    entry = {
        "ts": _now_iso(raw_uid),
        "level": lvl,
        "user_id": raw_uid,
        "event": ev,
        "details": safe_details,
    }
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    try:
        _ensure_parent(log_path)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ts": _now_iso(),
                    "level": "error",
                    "event": "log_write_failed",
                    "path": str(log_path),
                    "error": str(exc),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )


def load_co2_telemetry_bounds(
    user_id: str,
    device_id: str,
    wait_timeout: float = 1.5,
) -> tuple[datetime | None, datetime | None]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    if not uid or not dev_id:
        return None, None
    try:
        q = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        SELECT MIN(ts) AS min_ts, MAX(ts) AS max_ts
        FROM prana_telemetry_points
        WHERE user_id = $uid
          AND device_id = $dev_id;
        """
        res = _ydb_exec(
            q,
            params={"$uid": uid, "$dev_id": dev_id},
            wait_timeout=wait_timeout,
            read_only=True,
        )
        if res and res[0].rows:
            row = res[0].rows[0]
            min_raw = row.get("min_ts")
            max_raw = row.get("max_ts")
            min_dt = (
                datetime.fromisoformat(_to_utc_iso(min_raw).replace("Z", "+00:00"))
                if min_raw is not None
                else None
            )
            max_dt = (
                datetime.fromisoformat(_to_utc_iso(max_raw).replace("Z", "+00:00"))
                if max_raw is not None
                else None
            )
            return min_dt, max_dt
    except Exception as exc:
        append_log(uid, "ydb_co2_telemetry_bounds_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
    return None, None


def load_co2_telemetry_range(
    user_id: str,
    device_id: str,
    start_utc: datetime,
    end_utc: datetime,
    wait_timeout: float = 2.0,
) -> list[dict[str, Any]]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    if not uid or not dev_id:
        return []
    start_iso = start_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out: list[dict[str, Any]] = []
    try:
        q = """
        DECLARE $uid AS Utf8;
        DECLARE $dev_id AS Utf8;
        DECLARE $start_ts AS Utf8;
        DECLARE $end_ts AS Utf8;
        SELECT ts, co2_ppm, temperature_c, humidity_pct, target_speed, applied_speed, is_on, mini_heater, defrost, status
        FROM prana_telemetry_points
        WHERE user_id = $uid
          AND device_id = $dev_id
          AND ts >= CAST($start_ts AS Timestamp)
          AND ts <= CAST($end_ts AS Timestamp)
        ORDER BY ts ASC;
        """
        res = _ydb_exec(
            q,
            params={"$uid": uid, "$dev_id": dev_id, "$start_ts": start_iso, "$end_ts": end_iso},
            wait_timeout=wait_timeout,
            read_only=True,
        )
        if res and res[0].rows:
            for r in res[0].rows:
                raw_ts = r.get("ts")
                if raw_ts is None:
                    continue
                co2_val = _opt_double(r.get("co2_ppm"))
                if co2_val is None or co2_val <= 0:
                    continue
                dt = datetime.fromisoformat(_to_utc_iso(raw_ts).replace("Z", "+00:00"))
                out.append(
                    {
                        "ts": dt,
                        "co2_ppm": co2_val,
                        "temperature_c": _opt_double(r.get("temperature_c")),
                        "humidity_pct": _opt_double(r.get("humidity_pct")),
                        "target_speed": _decode_val(r.get("target_speed")) or "",
                        "applied_speed": _decode_val(r.get("applied_speed")) or "",
                        "is_on": bool(r.get("is_on", False)),
                        "mini_heater": bool(r.get("mini_heater", False)),
                        "defrost": bool(r.get("defrost", False)),
                        "status": _decode_val(r.get("status")) or "",
                    }
                )
    except Exception as exc:
        append_log(uid, "ydb_co2_telemetry_range_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
    return out

def _row_to_prana_room_profile(r: dict[str, Any], default_uid: str = "") -> dict[str, Any]:
    return {
        "user_id": str(_decode_val(r.get("user_id")) or default_uid),
        "profile_id": str(_decode_val(r.get("profile_id")) or ""),
        "profile_name": str(_decode_val(r.get("profile_name")) or _decode_val(r.get("profile_id")) or ""),
        "description": str(_decode_val(r.get("description")) or ""),
        "predictive_enabled": bool(r.get("predictive_enabled", True)),
        "yellow_ppm": _opt_double(r.get("yellow_ppm")),
        "red_ppm": _opt_double(r.get("red_ppm")),
        "hysteresis_ppm": _opt_double(r.get("hysteresis_ppm")),
        "window_minutes": r.get("window_minutes"),
        "look_ahead_minutes": r.get("look_ahead_minutes"),
        "min_r2": _opt_double(r.get("min_r2")),
        "min_slope_ppm_h": _opt_double(r.get("min_slope_ppm_h")),
        "min_hold_minutes": r.get("min_hold_minutes"),
        "min_points": r.get("min_points"),
        "ignore_negative_slope": bool(r.get("ignore_negative_slope", True)),
        "speed_green": str(_decode_val(r.get("speed_green")) or AUTO_SPEED_GREEN).strip(),
        "speed_yellow": str(_decode_val(r.get("speed_yellow")) or AUTO_SPEED_YELLOW).strip(),
        "speed_red": str(_decode_val(r.get("speed_red")) or AUTO_SPEED_RED).strip(),
        "window_start": normalize_hhmm(_decode_val(r.get("window_start"))),
        "window_end": normalize_hhmm(_decode_val(r.get("window_end"))),
        "created_at": (
            _to_utc_iso(r.get("created_at"))
            if r.get("created_at") is not None
            else (_to_utc_iso(r.get("updated_at")) if r.get("updated_at") is not None else None)
        ),
        "updated_at": _to_utc_iso(r.get("updated_at")) if r.get("updated_at") is not None else None,
    }


def load_prana_room_profiles(user_id: str, wait_timeout: float = 1.5) -> list[dict[str, Any]]:
    uid = str(user_id or "").strip()
    if not uid:
        return []
    try:
        _ensure_regulation_tables(wait_timeout=wait_timeout)
        q = """
        DECLARE $uid AS Utf8;
        SELECT user_id, profile_id, profile_name, description, predictive_enabled,
               yellow_ppm, red_ppm, hysteresis_ppm, window_minutes, look_ahead_minutes,
               min_r2, min_slope_ppm_h, min_hold_minutes, min_points, ignore_negative_slope,
               speed_green, speed_yellow, speed_red, window_start, window_end,
               created_at, updated_at
        FROM prana_room_profiles
        WHERE user_id = $uid
        ORDER BY profile_name;
        """
        res = _ydb_exec(q, params={"$uid": uid}, wait_timeout=wait_timeout, read_only=True)
        if not res or not res[0].rows:
            return []
        return [_row_to_prana_room_profile(r, default_uid=uid) for r in res[0].rows]
    except Exception as exc:
        append_log(uid, "ydb_load_prana_room_profiles_error", {"error": str(exc)}, level="warn")
        return []


def apply_prana_room_profile(
    user_id: str,
    device_id: str,
    profile_id: str,
    wait_timeout: float = 1.5,
) -> tuple[bool, str]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    pid = str(profile_id or "").strip()
    if not uid or not dev_id or not pid:
        return False, "invalid_params"
    profiles = load_prana_room_profiles(uid, wait_timeout=wait_timeout)
    prof = next((p for p in profiles if p.get("profile_id") == pid), None)
    if not prof:
        return False, "profile_not_found"
    cfg = load_device_configs(uid, wait_timeout=wait_timeout)
    dev = next((d for d in (cfg.get("devices") or []) if str(d.get("id") or "").strip() == dev_id), None)
    if not dev:
        return False, "device_not_found"
    dev_name = str(dev.get("name") or dev_id).strip()
    rule = load_device_regulation_rule(uid, dev_id, device_name=dev_name, ensure_row=False, wait_timeout=wait_timeout)
    copy_fields = (
        "predictive_enabled", "yellow_ppm", "red_ppm", "hysteresis_ppm",
        "window_minutes", "look_ahead_minutes", "min_r2", "min_slope_ppm_h",
        "min_hold_minutes", "min_points", "ignore_negative_slope",
        "speed_green", "speed_yellow", "speed_red", "window_start", "window_end",
    )
    for k in copy_fields:
        if prof.get(k) is not None:
            rule[k] = prof[k]
    rule["profile_id"] = pid
    ok = save_device_regulation_rule(rule, wait_timeout=wait_timeout)
    append_log(
        uid,
        "prana_room_profile_applied",
        {
            "device_id": dev_id,
            "profile_id": pid,
            "profile_name": prof.get("profile_name"),
            "ok": bool(ok),
        },
        level="info" if ok else "warn",
    )
    return bool(ok), str(prof.get("profile_name") or pid)


def save_prana_room_profile(
    user_id: str,
    device_id: str,
    profile_name: str,
    description: str = "",
    wait_timeout: float = 1.5,
) -> tuple[bool, str, str]:
    uid = str(user_id or "").strip()
    dev_id = str(device_id or "").strip()
    name = str(profile_name or "").strip()
    if not uid or not dev_id:
        return False, "invalid_params", ""
    if not name:
        return False, "empty_profile_name", ""
    cfg = load_device_configs(uid, wait_timeout=wait_timeout)
    dev = next((d for d in (cfg.get("devices") or []) if str(d.get("id") or "").strip() == dev_id), None)
    if not dev:
        return False, "device_not_found", ""
    dev_name = str(dev.get("name") or dev_id).strip()
    rule = load_device_regulation_rule(uid, dev_id, device_name=dev_name, ensure_row=False, wait_timeout=wait_timeout)

    win_s = normalize_hhmm(rule.get("window_start"))
    win_e = normalize_hhmm(rule.get("window_end"))
    win_label = f"{win_s}–{win_e}" if (win_s and win_e) else "24/7"
    y_val = _pick_float(rule.get("yellow_ppm"), float(CO2_YELLOW_PPM))
    r_val = _pick_float(rule.get("red_ppm"), float(CO2_RED_PPM))
    h_val = _pick_float(rule.get("hysteresis_ppm"), float(CO2_HYSTERESIS_PPM))
    desc = str(description or "").strip()
    if not desc:
        desc = f"Окно: {win_label} | Жёлтый: {int(round(y_val))} ppm | Красный: {int(round(r_val))} ppm | Гистерезис: {int(round(h_val))} ppm"

    pid = str(uuid.uuid4())
    now_utc = _to_utc_iso(_now_iso())
    try:
        _ensure_regulation_tables(wait_timeout=wait_timeout)
        q = """
        DECLARE $uid AS Utf8;
        DECLARE $pid AS Utf8;
        DECLARE $pname AS Utf8;
        DECLARE $desc AS Utf8;
        DECLARE $predictive_enabled AS Bool;
        DECLARE $yellow_ppm AS Double;
        DECLARE $red_ppm AS Double;
        DECLARE $hysteresis_ppm AS Double;
        DECLARE $window_minutes AS Int32;
        DECLARE $look_ahead_minutes AS Int32;
        DECLARE $min_r2 AS Double;
        DECLARE $min_slope_ppm_h AS Double;
        DECLARE $min_hold_minutes AS Int32;
        DECLARE $min_points AS Int32;
        DECLARE $ignore_negative_slope AS Bool;
        DECLARE $speed_green AS Utf8;
        DECLARE $speed_yellow AS Utf8;
        DECLARE $speed_red AS Utf8;
        DECLARE $window_start AS Utf8;
        DECLARE $window_end AS Utf8;
        DECLARE $created_at AS Utf8;
        DECLARE $updated_at AS Utf8;
        UPSERT INTO prana_room_profiles (
            user_id, profile_id, profile_name, description, predictive_enabled,
            yellow_ppm, red_ppm, hysteresis_ppm, window_minutes, look_ahead_minutes,
            min_r2, min_slope_ppm_h, min_hold_minutes, min_points, ignore_negative_slope,
            speed_green, speed_yellow, speed_red, window_start, window_end,
            created_at, updated_at
        ) VALUES (
            $uid, $pid, $pname, $desc, $predictive_enabled,
            $yellow_ppm, $red_ppm, $hysteresis_ppm, $window_minutes, $look_ahead_minutes,
            $min_r2, $min_slope_ppm_h, $min_hold_minutes, $min_points, $ignore_negative_slope,
            $speed_green, $speed_yellow, $speed_red, $window_start, $window_end,
            CAST($created_at AS Timestamp), CAST($updated_at AS Timestamp)
        );
        """
        params = {
            "$uid": uid,
            "$pid": pid,
            "$pname": name,
            "$desc": desc,
            "$predictive_enabled": _param_bool(rule.get("predictive_enabled"), True),
            "$yellow_ppm": float(y_val),
            "$red_ppm": float(r_val),
            "$hysteresis_ppm": float(h_val),
            "$window_minutes": _param_int(rule.get("window_minutes"), int(CO2_WINDOW_MINUTES)),
            "$look_ahead_minutes": _param_int(rule.get("look_ahead_minutes"), int(CO2_LOOK_AHEAD_MINUTES)),
            "$min_r2": float(_pick_float(rule.get("min_r2"), float(CO2_MIN_R2))),
            "$min_slope_ppm_h": float(_pick_float(rule.get("min_slope_ppm_h"), float(CO2_MIN_SLOPE_PPM_H))),
            "$min_hold_minutes": _param_int(rule.get("min_hold_minutes"), int(CO2_MIN_HOLD_MINUTES)),
            "$min_points": _param_int(rule.get("min_points"), int(CO2_MIN_POINTS)),
            "$ignore_negative_slope": _param_bool(rule.get("ignore_negative_slope"), True),
            "$speed_green": str(rule.get("speed_green") or AUTO_SPEED_GREEN),
            "$speed_yellow": str(rule.get("speed_yellow") or AUTO_SPEED_YELLOW),
            "$speed_red": str(rule.get("speed_red") or AUTO_SPEED_RED),
            "$window_start": win_s,
            "$window_end": win_e,
            "$created_at": now_utc,
            "$updated_at": now_utc,
        }
        _ydb_exec(q, params=params, wait_timeout=wait_timeout)
        append_log(
            uid,
            "prana_room_profile_saved",
            {"device_id": dev_id, "profile_id": pid, "profile_name": name},
            level="info",
        )
        return True, name, pid
    except Exception as exc:
        append_log(uid, "ydb_save_prana_room_profile_error", {"device_id": dev_id, "error": str(exc)}, level="warn")
        return False, str(exc), ""


def is_prana_rule_matching_profile(
    rule: dict[str, Any] | None,
    prof: dict[str, Any] | None,
) -> bool:
    if not isinstance(prof, dict) or not prof:
        return False
    r = rule if isinstance(rule, dict) else {}
    for k in ("predictive_enabled", "ignore_negative_slope"):
        if prof.get(k) is not None and bool(r.get(k, True)) != bool(prof[k]):
            return False
    for k in ("window_start", "window_end"):
        if prof.get(k) is not None and normalize_hhmm(r.get(k)) != normalize_hhmm(prof.get(k)):
            return False
    for k in ("speed_green", "speed_yellow", "speed_red"):
        if prof.get(k) is not None and str(r.get(k) or "").strip() != str(prof.get(k) or "").strip():
            return False
    for k in ("yellow_ppm", "red_ppm", "hysteresis_ppm", "min_r2", "min_slope_ppm_h"):
        pv = _opt_double(prof.get(k))
        if pv is not None:
            rv = _opt_double(r.get(k))
            if rv is None or abs(rv - pv) > 1e-3:
                return False
    for k in ("window_minutes", "look_ahead_minutes", "min_hold_minutes", "min_points"):
        if prof.get(k) is not None:
            try:
                if int(r.get(k) if r.get(k) is not None else -999999) != int(prof[k]):
                    return False
            except (TypeError, ValueError):
                return False
    return True
# BUILD_END: bld-20261214T1115Z-c8d9e104 | src/storage.py | add sanitize_for_log masking in append_log and remove silent pass
