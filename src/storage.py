# FILE_BUILD: bld-20261205T1015Z-b099e95a | src/storage.py
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from config import (
    DEBUG_MODE,
    LOGS_DIR,
    PRANA_EMAIL,
    PRANA_PASSWORD,
    TELEMETRY_TTL_DAYS,
    TZ,
    YDB_DATABASE,
    YDB_ENDPOINT,
)

TRIGGER_START_EVENTS = {
    "cron_branch_entered",
    "telemetry_trigger_started",
    "trigger_started",
}

_YDB_DRIVER = None
_YDB_POOL = None
_YDB_LOCK = threading.Lock()
_CRED_TABLE_READY = False

try:
    import ydb
except ImportError:
    ydb = None


def _now_dt() -> datetime:
    return datetime.now(TZ)


def _now_iso() -> str:
    return _now_dt().isoformat(timespec="seconds")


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


def _ydb_exec(query: str, params: dict[str, Any] | None = None, wait_timeout: float = 1.5):
    pool = _get_ydb_pool(wait_timeout=wait_timeout)
    if pool is None:
        return None

    def _op(session):
        tx = session.transaction(ydb.SerializableReadWrite())
        return tx.execute(query, params or {}, commit_tx=True)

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


def _ensure_credentials_table(wait_timeout: float = 2.0) -> None:
    global _CRED_TABLE_READY
    if _CRED_TABLE_READY:
        return
    ddl = """
    CREATE TABLE user_credentials (
        user_id Utf8 NOT NULL,
        email Utf8,
        password Utf8,
        updated_at Timestamp,
        PRIMARY KEY (user_id)
    );
    """
    _ydb_scheme_exec(ddl, wait_timeout=wait_timeout)
    _CRED_TABLE_READY = True


def _to_utc_iso(val: Any) -> str:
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
            except Exception:
                pass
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
    if val is None or val == "":
        return "NULL"
    try:
        num = float(val)
        return "NULL" if num != num else repr(num)
    except (ValueError, TypeError):
        return "NULL"


def _yql_ts(val: Any) -> str:
    if val is None or val == "":
        return "NULL"
    return f'Timestamp("{_to_utc_iso(val)}")'


def _decode_val(val: Any) -> Any:
    return val.decode("utf-8") if isinstance(val, bytes) else val


def save_user_credentials(user_id: str, email: str, password: str, wait_timeout: float = 2.0) -> bool:
    uid = str(user_id or "").strip()
    clean_email = str(email or "").strip()
    clean_pass = str(password or "")
    if not uid or not clean_email or not clean_pass:
        return False
    try:
        _ensure_credentials_table(wait_timeout=wait_timeout)
        query = f"""
        UPSERT INTO user_credentials (
            user_id, email, password, updated_at
        ) VALUES (
            {_yql_str(uid)},
            {_yql_str(clean_email)},
            {_yql_str(clean_pass)},
            {_yql_ts(_now_iso())}
        );
        """
        _ydb_exec(query, wait_timeout=wait_timeout)
        return True
    except Exception as exc:
        append_log(uid, "ydb_credentials_write_error", {"error": str(exc)}, level="warn")
        return False


def load_user_credentials(user_id: str, wait_timeout: float = 1.5) -> tuple[str, str]:
    uid = str(user_id or "").strip()
    if not uid:
        return PRANA_EMAIL, PRANA_PASSWORD
    try:
        res = _ydb_exec(
            f"SELECT email, password FROM user_credentials WHERE user_id = {_yql_str(uid)};",
            wait_timeout=wait_timeout,
        )
        if res and res[0].rows:
            row = res[0].rows[0]
            email = (_decode_val(row.get("email")) or "").strip()
            password = _decode_val(row.get("password")) or ""
            if email and password:
                return email, password
    except Exception:
        pass
    return PRANA_EMAIL, PRANA_PASSWORD


def _load_all_credentials(wait_timeout: float = 2.0) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    try:
        res = _ydb_exec("SELECT user_id, email, password FROM user_credentials;", wait_timeout=wait_timeout)
        if res and res[0].rows:
            for row in res[0].rows:
                uid = _decode_val(row.get("user_id")) or ""
                email = (_decode_val(row.get("email")) or "").strip()
                password = _decode_val(row.get("password")) or ""
                if uid and email and password:
                    out[uid] = (email, password)
    except Exception:
        pass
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
                "auto_co2": True,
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
        res = _ydb_exec(
            """
            SELECT
                user_id, device_id, device_name, co2_source, sensor_id,
                mini_heater, is_on, speed, co2_ppm, co2_level,
                temperature, humidity, last_command_at, updated_at
            FROM device_states;
            """,
            wait_timeout=3.0,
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
        query = f"""
        SELECT
            user_id, device_id, device_name, co2_source, sensor_id,
            mini_heater, is_on, speed, co2_ppm, co2_level,
            temperature, humidity, last_command_at, updated_at
        FROM device_states
        WHERE user_id = {_yql_str(uid)};
        """
        res = _ydb_exec(query, wait_timeout=wait_timeout)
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
            UPSERT INTO device_states (
                user_id, device_id, device_name, co2_source, sensor_id,
                mini_heater, is_on, speed, co2_ppm, co2_level,
                temperature, humidity, last_command_at, updated_at
            ) VALUES (
                {_yql_str(uid)},
                {_yql_str(dev_id)},
                {_yql_str(dev.get("name") or dev.get("device_name") or dev_id)},
                {_yql_str(dev.get("co2_source") or "none")},
                {_yql_str(dev.get("sensor_id"))},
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
        except Exception:
            pass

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


def save_sensor_state(user_id: str, device_id: str, sensor_reading: dict[str, Any]) -> dict[str, Any]:
    now_str = _now_iso()

    def _mutate(cfg: dict[str, Any]) -> dict[str, Any]:
        for dev in cfg.get("devices", []):
            if str(dev.get("id")) == str(device_id):
                dev["last_sensor"] = {
                    **sensor_reading,
                    "updated_at": now_str,
                }
                dev["updated_at"] = now_str
                break
        return cfg

    updated, _ = update_device_configs_atomic(user_id, _mutate)
    return updated


def save_applied_state(
    user_id: str,
    device_id: str,
    patch: dict[str, Any],
    mark_command: bool = False,
) -> dict[str, Any]:
    now_str = _now_iso()

    def _mutate(cfg: dict[str, Any]) -> dict[str, Any]:
        for dev in cfg.get("devices", []):
            if str(dev.get("id")) == str(device_id):
                state = dev.get("state") if isinstance(dev.get("state"), dict) else {}
                state.update(patch)
                state["updated_at"] = now_str
                dev["state"] = state
                dev["updated_at"] = now_str
                if "mini_heater" in patch:
                    dev["mini_heater"] = bool(patch["mini_heater"])
                if mark_command:
                    dev["last_command_at"] = now_str
                break
        return cfg

    updated, _ = update_device_configs_atomic(user_id, _mutate)
    return updated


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
        query = f"""
        UPSERT INTO telemetry_points (
            user_id, device_id, ts, device_name, co2_ppm, temperature_c, humidity_pct,
            target_speed, applied_speed, is_on, mini_heater, defrost, status, expires_at
        ) VALUES (
            {_yql_str(uid)},
            {_yql_str(dev_id)},
            Timestamp("{ts_utc}"),
            {_yql_str(row.get("device_name") or dev_id)},
            {_yql_double(row.get("co2_ppm"))},
            {_yql_double(row.get("temperature_c"))},
            {_yql_double(row.get("humidity_pct"))},
            {_yql_str(row.get("target_speed"))},
            {_yql_str(row.get("applied_speed"))},
            {_yql_bool(row.get("is_on", True))},
            {_yql_bool(row.get("mini_heater", False))},
            {_yql_bool(row.get("defrost", False))},
            {_yql_str(row.get("status") or "ok")},
            Timestamp("{exp_utc}")
        );
        """
        _ydb_exec(query, wait_timeout=2.5)
    except Exception as exc:
        append_log(uid, "ydb_telemetry_write_error", {"device_id": dev_id, "error": str(exc)}, level="warn")


def append_log(user_id: str, event_type: str, details: dict[str, Any] | None = None, level: str = "info") -> None:
    ev = str(event_type or "").strip()
    lvl = str(level or "info").lower()
    now_dt = _now_dt()
    day_str = now_dt.strftime("%Y-%m-%d")

    if ev in TRIGGER_START_EVENTS:
        if not DEBUG_MODE:
            return
        triggers_path = Path(LOGS_DIR) / f"{day_str}_triggers.log"
        entry = {
            "ts": _now_iso(),
            "level": "debug",
            "event": ev,
            "details": details or {},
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

    raw_uid = str(user_id or "").strip()
    if not raw_uid or raw_uid.lower() == "system":
        entry = {
            "ts": _now_iso(),
            "level": lvl,
            "event": ev,
            "details": details or {},
        }
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        return

    safe_user = _safe_id(raw_uid, "default")
    log_path = Path(LOGS_DIR) / f"{day_str}_{safe_user}.log"
    entry = {
        "ts": _now_iso(),
        "level": lvl,
        "user_id": raw_uid,
        "event": ev,
        "details": details or {},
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
# BUILD_END: bld-20261205T1015Z-b099e95a | src/storage.py | sync top-level mini_heater in save_applied_state and prioritize state.mini_heater in save_device_configs
