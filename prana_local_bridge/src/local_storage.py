# FILE_BUILD: bld-20261229T1640Z-4c8e1d9a | prana_local_bridge/src/local_storage.py
import json
import math
import os
import re
import sqlite3
import hashlib
import ipaddress
import secrets
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import DEBUG_MODE, INSTANCE_NAME, LOCAL_DB_PATH, LOCAL_LOG_DIR
from storage_devices import _DevicesMixin
from storage_helpers import (
    _opt_bool_int,
    _opt_float,
    _opt_int,
    _row_bool,
    _to_utc_iso,
    compute_next_window_boundary_utc,
    default_regulation_rule,
    device_row_to_ui_dict,
    diff_prana_rule_from_profile,
    is_prana_rule_matching_profile,
    resolve_effective_window,
)
from storage_profiles import _ProfilesRulesMixin
from storage_schema import SCHEMA_BACKUP_KEEP, SCHEMA_VERSION, _SchemaMixin
from storage_telemetry import _TelemetryMixin
from utils import sanitize_for_log


_VALID_PRANA_SPEEDS = ("quiet", "low", "medium", "high", "turbo")


def normalize_mmdd(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})$", s)
    if not m:
        return ""
    mm, dd = int(m.group(1)), int(m.group(2))
    if not (1 <= mm <= 12 and 1 <= dd <= 31):
        return ""
    max_days = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[mm - 1]
    if dd > max_days:
        return ""
    return f"{mm:02d}-{dd:02d}"


def _mmdd_in_range(cur_mmdd: str, start_mmdd: str, end_mmdd: str) -> bool:
    if not (cur_mmdd and start_mmdd and end_mmdd):
        return False
    if start_mmdd <= end_mmdd:
        return start_mmdd <= cur_mmdd <= end_mmdd
    return cur_mmdd >= start_mmdd or cur_mmdd <= end_mmdd


def resolve_effective_season(season_cfg: dict[str, Any], now_local: datetime) -> tuple[str | None, str]:
    """Returns (effective_season: 'winter'|'summer'|None, human_note)."""
    mode = str((season_cfg or {}).get("mode") or "auto").strip().lower()
    if mode == "winter":
        return "winter", "Зима (вручную)"
    if mode == "summer":
        return "summer", "Лето (вручную)"
    ws = normalize_mmdd((season_cfg or {}).get("winter_start"))
    we = normalize_mmdd((season_cfg or {}).get("winter_end"))
    ss = normalize_mmdd((season_cfg or {}).get("summer_start"))
    se = normalize_mmdd((season_cfg or {}).get("summer_end"))
    has_winter = bool(ws and we)
    has_summer = bool(ss and se)
    if not has_winter and not has_summer:
        return None, "Авто (диапазоны дат не заданы)"
    cur_mmdd = now_local.strftime("%m-%d")
    if has_winter and _mmdd_in_range(cur_mmdd, ws, we):
        return "winter", f"Авто · Зима ({ws}..{we})"
    if has_summer and _mmdd_in_range(cur_mmdd, ss, se):
        return "summer", f"Авто · Лето ({ss}..{se})"
    return None, "Авто (вне заданных диапазонов)"

DEFAULT_LOCAL_DB_PATH = os.environ.get("LOCAL_DB_PATH", "/data/prana_local.db")


class StateStore(_SchemaMixin, _DevicesMixin, _ProfilesRulesMixin, _TelemetryMixin):
    """Thread-safe SQLite WAL state store for autonomous local operation."""

    def __init__(self, db_path: str | Path = DEFAULT_LOCAL_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conns_lock = threading.Lock()
        self._conns: dict[int, tuple[threading.Thread, sqlite3.Connection]] = {}
        self._local = threading.local()
        self._mem_conn: sqlite3.Connection | None = None
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            self._mem_conn = self._open_connection()
        self.init_schema()

    def _prune_dead_connections(self) -> None:
        dead: list[sqlite3.Connection] = []
        with self._conns_lock:
            for tid in list(self._conns.keys()):
                thr, conn = self._conns[tid]
                if not thr.is_alive():
                    dead.append(conn)
                    del self._conns[tid]
        for conn in dead:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def _open_connection(self) -> sqlite3.Connection:
        self._prune_dead_connections()
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        thr = threading.current_thread()
        tid = thr.ident or id(thr)
        with self._conns_lock:
            old = self._conns.get(tid)
            self._conns[tid] = (thr, conn)
        if old is not None and old[1] is not conn:
            try:
                old[1].close()
            except sqlite3.Error:
                pass
        return conn

    def _get_conn(self) -> sqlite3.Connection:
        if self._mem_conn is not None:
            return self._mem_conn
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open_connection()
            self._local.conn = conn
        return conn

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._get_conn()

    def close_thread_connection(self) -> None:
        if self._mem_conn is not None:
            return
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            self._local.conn = None
            thr = threading.current_thread()
            tid = thr.ident or id(thr)
            with self._conns_lock:
                self._conns.pop(tid, None)
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def close(self) -> None:
        with self._lock:
            with self._conns_lock:
                conns_to_close = [c for _t, c in self._conns.values()]
                self._conns.clear()
            if self._mem_conn is not None and self._mem_conn not in conns_to_close:
                conns_to_close.append(self._mem_conn)
            self._mem_conn = None
            self._local = threading.local()
            for conn in conns_to_close:
                try:
                    if str(self.db_path) != ":memory:":
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except sqlite3.Error:
                    pass
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def health_check(self) -> dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            val = conn.execute("SELECT 1").fetchone()[0]
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            return {"ok": val == 1, "journal_mode": str(mode), "db_path": str(self.db_path)}

    def _append_log(self, event_type: str, details: dict[str, Any] | None = None, level: str = "info") -> None:
        append_log(event_type, details, level=level)

    def get_season_config(self) -> dict[str, Any]:
        mode = str(self.get_setting("season_mode", "auto") or "auto").strip().lower()
        if mode not in ("auto", "winter", "summer"):
            mode = "auto"
        return {
            "mode": mode,
            "winter_start": normalize_mmdd(self.get_setting("season_winter_start", "")),
            "winter_end": normalize_mmdd(self.get_setting("season_winter_end", "")),
            "summer_start": normalize_mmdd(self.get_setting("season_summer_start", "")),
            "summer_end": normalize_mmdd(self.get_setting("season_summer_end", "")),
        }

    def set_season_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_season_config()
        mode = str(cfg.get("mode") if "mode" in cfg else cur["mode"]).strip().lower()
        if mode not in ("auto", "winter", "summer"):
            mode = "auto"
        ws = normalize_mmdd(cfg["winter_start"]) if "winter_start" in cfg else cur["winter_start"]
        we = normalize_mmdd(cfg["winter_end"]) if "winter_end" in cfg else cur["winter_end"]
        ss = normalize_mmdd(cfg["summer_start"]) if "summer_start" in cfg else cur["summer_start"]
        se = normalize_mmdd(cfg["summer_end"]) if "summer_end" in cfg else cur["summer_end"]
        self.set_setting("season_mode", mode)
        self.set_setting("season_winter_start", ws)
        self.set_setting("season_winter_end", we)
        self.set_setting("season_summer_start", ss)
        self.set_setting("season_summer_end", se)
        return self.get_season_config()

    def get_weather_config(self) -> dict[str, Any]:
        src = str(self.get_setting("weather_source", "none") or "none").strip().lower()
        if src not in ("none", "sensor", "weather", "manual"):
            src = "none"
        last_src = str(self.get_setting("weather_last_source", "sensor") or "sensor").strip().lower()
        if last_src not in ("sensor", "weather", "manual"):
            last_src = "sensor"
        eid = str(self.get_setting("weather_entity_id", "") or "").strip()

        def _f(key: str, default: float) -> float:
            raw = self.get_setting(key, "")
            if not raw:
                return default
            try:
                v = float(raw)
                return v if math.isfinite(v) else default
            except (TypeError, ValueError):
                return default

        def _b(key: str, default: bool = False) -> bool:
            raw = str(self.get_setting(key, "1" if default else "0") or "").strip().lower()
            return raw in ("1", "true", "on", "yes")

        def _i(key: str, default: int, lo: int, hi: int) -> int:
            raw = self.get_setting(key, "")
            try:
                v = int(float(raw)) if raw else default
                return max(lo, min(hi, v))
            except (TypeError, ValueError):
                return default

        def _spd(key: str, default: str) -> str:
            v = str(self.get_setting(key, default) or default).strip().lower()
            return v if v in _VALID_PRANA_SPEEDS else default

        return {
            "source": src,
            "last_source": last_src,
            "entity_id": eid,
            "manual_temp_c": round(_f("weather_manual_temp_c", 18.0), 1),
            "device_ctrl_enabled": _b("weather_device_ctrl_enabled", False),
            "heater_below_c": round(_f("weather_heater_below_c", 5.0), 1),
            "winter_below_c": round(_f("weather_winter_below_c", 0.0), 1),
            "limit_enabled": _b("weather_limit_enabled", False),
            "limit_winter_below_c": round(_f("weather_limit_winter_below_c", -5.0), 1),
            "limit_summer_above_c": round(_f("weather_limit_summer_above_c", 28.0), 1),
            "limit_step": _i("weather_limit_step", 1, 1, 4),
            "limit_min_speed": _spd("weather_limit_min_speed", "quiet"),
            "comfort_enabled": _b("weather_comfort_enabled", False),
            "comfort_winter_above_c": round(_f("weather_comfort_winter_above_c", 5.0), 1),
            "comfort_summer_below_c": round(_f("weather_comfort_summer_below_c", 20.0), 1),
            "comfort_step": _i("weather_comfort_step", 1, 1, 4),
            "comfort_max_speed": _spd("weather_comfort_max_speed", "high"),
        }

    def set_weather_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        src = str(cfg.get("source") or "none").strip().lower()
        if src not in ("none", "sensor", "weather", "manual"):
            src = "none"
        last_src = str(cfg.get("last_source") or (src if src != "none" else "sensor")).strip().lower()
        if last_src not in ("sensor", "weather", "manual"):
            last_src = "sensor"
        eid = str(cfg.get("entity_id") or "").strip()

        def _clamp(val: Any, default: float, lo: float, hi: float) -> float:
            try:
                v = float(val)
                if not math.isfinite(v):
                    return default
                return round(max(lo, min(hi, v)), 1)
            except (TypeError, ValueError):
                return default

        def _clamp_i(val: Any, default: int, lo: int, hi: int) -> int:
            try:
                v = int(float(val))
                return max(lo, min(hi, v))
            except (TypeError, ValueError):
                return default

        def _spd(val: Any, default: str) -> str:
            v = str(val or default).strip().lower()
            return v if v in _VALID_PRANA_SPEEDS else default

        self.set_setting("weather_source", src)
        self.set_setting("weather_last_source", last_src)
        self.set_setting("weather_entity_id", eid)
        self.set_setting("weather_manual_temp_c", str(_clamp(cfg.get("manual_temp_c"), 18.0, -40.0, 55.0)))
        self.set_setting("weather_device_ctrl_enabled", "1" if cfg.get("device_ctrl_enabled") else "0")
        self.set_setting("weather_heater_below_c", str(_clamp(cfg.get("heater_below_c"), 5.0, -30.0, 25.0)))
        self.set_setting("weather_winter_below_c", str(_clamp(cfg.get("winter_below_c"), 0.0, -30.0, 20.0)))
        self.set_setting("weather_limit_enabled", "1" if cfg.get("limit_enabled") else "0")
        self.set_setting("weather_limit_winter_below_c", str(_clamp(cfg.get("limit_winter_below_c"), -5.0, -40.0, 20.0)))
        self.set_setting("weather_limit_summer_above_c", str(_clamp(cfg.get("limit_summer_above_c"), 28.0, 15.0, 50.0)))
        self.set_setting("weather_limit_step", str(_clamp_i(cfg.get("limit_step"), 1, 1, 4)))
        self.set_setting("weather_limit_min_speed", _spd(cfg.get("limit_min_speed"), "quiet"))
        self.set_setting("weather_comfort_enabled", "1" if cfg.get("comfort_enabled") else "0")
        self.set_setting("weather_comfort_winter_above_c", str(_clamp(cfg.get("comfort_winter_above_c"), 5.0, -20.0, 30.0)))
        self.set_setting("weather_comfort_summer_below_c", str(_clamp(cfg.get("comfort_summer_below_c"), 20.0, 5.0, 35.0)))
        self.set_setting("weather_comfort_step", str(_clamp_i(cfg.get("comfort_step"), 1, 1, 4)))
        self.set_setting("weather_comfort_max_speed", _spd(cfg.get("comfort_max_speed"), "high"))
        return self.get_weather_config()



    def list_trusted_controllers(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT kid, pubkey_b64, allowed_cidrs_json, label, controller_ip, expires_at, created_at FROM trusted_controllers ORDER BY created_at DESC, kid"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                raw_cidrs = json.loads(str(r["allowed_cidrs_json"] or "[]"))
            except (json.JSONDecodeError, TypeError, ValueError):
                raw_cidrs = []
            out.append(
                {
                    "kid": str(r["kid"]),
                    "pubkey_b64": str(r["pubkey_b64"]),
                    "allowed_cidrs": normalize_cidr_entries(raw_cidrs),
                    "label": str(r["label"] or ""),
                    "controller_ip": str(r["controller_ip"] or ""),
                    "expires_at": r["expires_at"],
                    "created_at": str(r["created_at"] or ""),
                }
            )
        return out

    def get_trusted_controller(self, kid: str) -> dict[str, Any] | None:
        clean_kid = str(kid or "").strip()
        if not clean_kid:
            return None
        with self._lock:
            conn = self._get_conn()
            r = conn.execute(
                "SELECT kid, pubkey_b64, allowed_cidrs_json, label, controller_ip, expires_at, created_at FROM trusted_controllers WHERE kid = ?",
                (clean_kid,),
            ).fetchone()
        if not r:
            return None
        try:
            raw_cidrs = json.loads(str(r["allowed_cidrs_json"] or "[]"))
        except (json.JSONDecodeError, TypeError, ValueError):
            raw_cidrs = []
        return {
            "kid": str(r["kid"]),
            "pubkey_b64": str(r["pubkey_b64"]),
            "allowed_cidrs": normalize_cidr_entries(raw_cidrs),
            "label": str(r["label"] or ""),
            "controller_ip": str(r["controller_ip"] or ""),
            "expires_at": r["expires_at"],
            "created_at": str(r["created_at"] or ""),
        }

    def upsert_trusted_controller(
        self,
        *,
        kid: str,
        pubkey_b64: str,
        allowed_cidrs: Any = None,
        label: str = "",
        controller_ip: str = "",
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        clean_kid = str(kid or "").strip()
        clean_pub = str(pubkey_b64 or "").strip()
        if not clean_kid or not clean_pub:
            raise ValueError("kid and pubkey_b64 are required")
        cidrs = normalize_cidr_entries(allowed_cidrs)
        if not cidrs:
            cidrs = [{"cidr": "192.168.1.0/24", "enabled": False}]
        now_s = _to_utc_iso()
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute(
                    """
                    INSERT INTO trusted_controllers (kid, pubkey_b64, allowed_cidrs_json, label, controller_ip, expires_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(kid) DO UPDATE SET
                        pubkey_b64 = excluded.pubkey_b64,
                        allowed_cidrs_json = excluded.allowed_cidrs_json,
                        label = excluded.label,
                        controller_ip = CASE WHEN excluded.controller_ip != '' THEN excluded.controller_ip ELSE trusted_controllers.controller_ip END,
                        expires_at = excluded.expires_at
                    """,
                    (clean_kid, clean_pub, json.dumps(cidrs, ensure_ascii=False), str(label or "").strip(), str(controller_ip or "").strip(), expires_at, now_s),
                )
        return self.get_trusted_controller(clean_kid) or {}

    def update_controller_cidrs(self, kid: str, allowed_cidrs: Any) -> dict[str, Any] | None:
        clean_kid = str(kid or "").strip()
        if not clean_kid:
            return None
        cidrs = normalize_cidr_entries(allowed_cidrs)
        with self._lock:
            conn = self._get_conn()
            with conn:
                cur = conn.execute(
                    "UPDATE trusted_controllers SET allowed_cidrs_json = ? WHERE kid = ?",
                    (json.dumps(cidrs, ensure_ascii=False), clean_kid),
                )
                if cur.rowcount == 0:
                    return None
        return self.get_trusted_controller(clean_kid)

    def delete_trusted_controller(self, kid: str) -> bool:
        clean_kid = str(kid or "").strip()
        if not clean_kid:
            return False
        with self._lock:
            conn = self._get_conn()
            with conn:
                cur = conn.execute("DELETE FROM trusted_controllers WHERE kid = ?", (clean_kid,))
                return cur.rowcount > 0

    def consume_jti(self, jti: str, expires_at: int) -> bool:
        clean_jti = str(jti or "").strip()
        if not clean_jti:
            return False
        now_ts = int(time.time())
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute("DELETE FROM auth_jti_replay WHERE expires_at < ?", (now_ts,))
                try:
                    conn.execute(
                        "INSERT INTO auth_jti_replay (jti, expires_at) VALUES (?, ?)",
                        (clean_jti, int(expires_at)),
                    )
                    return True
                except sqlite3.IntegrityError:
                    return False

    def create_handoff_ticket(self, kid: str, ttl_sec: int = 30) -> str:
        raw_ticket = secrets.token_urlsafe(32)
        t_hash = hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest()
        now_ts = int(time.time())
        exp_ts = now_ts + max(10, min(120, int(ttl_sec)))
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute("DELETE FROM auth_handoff_tickets WHERE expires_at < ?", (now_ts,))
                conn.execute(
                    "INSERT INTO auth_handoff_tickets (ticket_hash, kid, expires_at, created_at) VALUES (?, ?, ?, ?)",
                    (t_hash, str(kid or "").strip(), exp_ts, _to_utc_iso()),
                )
        return raw_ticket

    def consume_handoff_ticket(self, raw_ticket: str) -> str | None:
        tok = str(raw_ticket or "").strip()
        if not tok:
            return None
        t_hash = hashlib.sha256(tok.encode("utf-8")).hexdigest()
        now_ts = int(time.time())
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute("DELETE FROM auth_handoff_tickets WHERE expires_at < ?", (now_ts,))
                row = conn.execute(
                    "SELECT kid, expires_at FROM auth_handoff_tickets WHERE ticket_hash = ?",
                    (t_hash,),
                ).fetchone()
                if not row:
                    return None
                conn.execute("DELETE FROM auth_handoff_tickets WHERE ticket_hash = ?", (t_hash,))
                if int(row["expires_at"]) < now_ts:
                    return None
                return str(row["kid"] or "")

    def create_pair_code(self, ttl_sec: int = 120) -> tuple[str, int]:
        code = f"{secrets.randbelow(1000000):06d}"
        c_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        now_ts = int(time.time())
        exp_ts = now_ts + max(30, min(600, int(ttl_sec)))
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute("DELETE FROM auth_pair_codes WHERE expires_at < ? OR attempts >= max_attempts", (now_ts,))
                conn.execute(
                    "INSERT INTO auth_pair_codes (code_hash, attempts, max_attempts, expires_at, created_at) VALUES (?, 0, 3, ?, ?)",
                    (c_hash, exp_ts, _to_utc_iso()),
                )
        return code, exp_ts

    def verify_and_consume_pair_code(self, code: str) -> tuple[bool, str]:
        clean = str(code or "").strip()
        if not clean:
            return False, "missing_pair_code"
        c_hash = hashlib.sha256(clean.encode("utf-8")).hexdigest()
        now_ts = int(time.time())
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute("DELETE FROM auth_pair_codes WHERE expires_at < ?", (now_ts,))
                row = conn.execute(
                    "SELECT code_hash, attempts, max_attempts, expires_at FROM auth_pair_codes ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
                if not row:
                    return False, "no_active_pair_code"
                if int(row["expires_at"]) < now_ts:
                    conn.execute("DELETE FROM auth_pair_codes WHERE code_hash = ?", (row["code_hash"],))
                    return False, "pair_code_expired"
                if int(row["attempts"]) >= int(row["max_attempts"]):
                    conn.execute("DELETE FROM auth_pair_codes WHERE code_hash = ?", (row["code_hash"],))
                    return False, "pair_code_locked"
                if row["code_hash"] != c_hash:
                    conn.execute(
                        "UPDATE auth_pair_codes SET attempts = attempts + 1 WHERE code_hash = ?",
                        (row["code_hash"],),
                    )
                    return False, "invalid_pair_code"
                conn.execute("DELETE FROM auth_pair_codes WHERE code_hash = ?", (row["code_hash"],))
                return True, "ok"

_LOG_LOCK = threading.Lock()
_DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024


def append_log(event_type: str, details: dict[str, Any] | None = None, level: str = "info") -> None:
    lvl = str(level or "info").lower()
    if lvl == "debug" and not DEBUG_MODE:
        return
    payload = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "level": lvl,
        "event": str(event_type),
        "details": sanitize_for_log(details or {}),
    }
    line = json.dumps(payload, ensure_ascii=False)
    print(line, flush=True)
    lp = LOCAL_LOG_DIR / "prana.jsonl"
    with _LOG_LOCK:
        try:
            LOCAL_LOG_DIR.mkdir(parents=True, exist_ok=True)
            if lp.exists() and lp.stat().st_size > _DEFAULT_LOG_MAX_BYTES:
                bak = lp.with_suffix(".jsonl.1")
                if bak.exists():
                    bak.unlink(missing_ok=True)
                lp.replace(bak)
            with lp.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def read_raw_log_text() -> str:
    lp = LOCAL_LOG_DIR / "prana.jsonl"
    with _LOG_LOCK:
        if not lp.exists():
            return ""
        try:
            return lp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

def read_recent_logs(tail: int = 200) -> list[dict[str, Any]]:
    raw = read_raw_log_text()
    if not raw.strip():
        return []
    limit = max(1, min(1000, int(tail or 200)))
    lines = [ln for ln in raw.splitlines() if ln.strip()][-limit:]
    out: list[dict[str, Any]] = []
    for ln in lines:
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                out.append(obj)
        except (json.JSONDecodeError, TypeError, ValueError):
            out.append({"ts": "", "level": "raw", "event": ln, "details": {}})
    return out


_MEM_INSTANCE_UUID = str(uuid.uuid4())
_MEM_HOST_UUID = str(uuid.uuid4())


def normalize_cidr_entries(raw: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(raw, str):
        raw_list: list[Any] = [p.strip() for p in re.split(r"[\s,;]+", raw) if p.strip()]
    elif isinstance(raw, (list, tuple)):
        raw_list = list(raw)
    else:
        raw_list = []
    for item in raw_list:
        if isinstance(item, dict):
            cidr_raw = str(item.get("cidr") or "").strip()
            enabled = bool(item.get("enabled", True))
        else:
            cidr_raw = str(item or "").strip()
            enabled = True
        if not cidr_raw:
            continue
        try:
            net = ipaddress.ip_network(cidr_raw, strict=False)
            norm = str(net)
        except ValueError:
            continue
        if norm in seen:
            continue
        seen.add(norm)
        items.append({"cidr": norm, "enabled": enabled})
    return items


def _read_or_create_uuid_file(base_dir: Path, filename: str, fallback: str) -> str:
    try:
        base_dir.mkdir(parents=True, exist_ok=True)
        fp = base_dir / filename
        if fp.is_file():
            val = fp.read_text(encoding="utf-8").strip()
            if val:
                return val
        new_val = str(uuid.uuid4())
        fp.write_text(new_val, encoding="utf-8")
        return new_val
    except OSError:
        return fallback


def resolve_instance_uuid(db_path: str | Path = LOCAL_DB_PATH) -> str:
    db_s = str(db_path or LOCAL_DB_PATH)
    if db_s == ":memory:":
        return _MEM_INSTANCE_UUID
    return _read_or_create_uuid_file(Path(db_s).parent, "instance_uuid", _MEM_INSTANCE_UUID)


def resolve_host_id(db_path: str | Path = LOCAL_DB_PATH) -> str:
    env_hid = os.environ.get("HOST_ID", "").strip()
    if env_hid:
        return env_hid
    opts_path = Path("/data/options.json")
    if opts_path.is_file():
        try:
            opts = json.loads(opts_path.read_text(encoding="utf-8"))
            if isinstance(opts, dict) and str(opts.get("host_id") or "").strip():
                return str(opts["host_id"]).strip()
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    mid_path = Path("/etc/machine-id")
    if mid_path.is_file():
        try:
            mid = mid_path.read_text(encoding="utf-8").strip()
            if mid:
                return f"machine-{mid[:16]}"
        except OSError:
            pass
    db_s = str(db_path or LOCAL_DB_PATH)
    if db_s == ":memory:":
        return _MEM_HOST_UUID
    return _read_or_create_uuid_file(Path(db_s).parent, "host_uuid", _MEM_HOST_UUID)


def resolve_runtime_mode() -> str:
    if os.environ.get("SUPERVISOR_TOKEN", "").strip():
        return "ha_addon"
    ha_url = os.environ.get("HA_URL", "").strip().lower()
    if "supervisor" in ha_url:
        return "ha_addon"
    return "standalone"


def resolve_instance_info(store: StateStore, gateway: Any = None, *, fetch_ha: bool = True) -> dict[str, str]:
    override_name = store.get_setting("instance_name", "").strip()
    env_name = str(INSTANCE_NAME or "").strip()
    ha_loc = ""
    if fetch_ha and gateway is not None:
        try:
            ha_loc = str(gateway.get_location_name() or "").strip()
        except Exception:
            ha_loc = ""
    host_fallback = socket.gethostname().strip() or "Prana Local"
    default_name = env_name or ha_loc or host_fallback
    effective = override_name or default_name
    return {
        "instance_name": effective,
        "override_name": override_name,
        "env_name": env_name,
        "ha_location_name": ha_loc,
        "default_name": default_name,
    }

__all__ = [
    "DEFAULT_LOCAL_DB_PATH",
    "SCHEMA_BACKUP_KEEP",
    "SCHEMA_VERSION",
    "StateStore",
    "_opt_bool_int",
    "_opt_float",
    "_opt_int",
    "_row_bool",
    "_to_utc_iso",
    "append_log",
    "compute_next_window_boundary_utc",
    "default_regulation_rule",
    "device_row_to_ui_dict",
    "diff_prana_rule_from_profile",
    "is_prana_rule_matching_profile",
    "normalize_mmdd",
    "resolve_effective_season",
    "read_raw_log_text",
    "read_recent_logs",
    "normalize_cidr_entries",
    "resolve_effective_window",
    "resolve_host_id",
    "resolve_instance_info",
    "resolve_instance_uuid",
    "resolve_runtime_mode",
]

# BUILD_END: bld-20261229T1640Z-4c8e1d9a | prana_local_bridge/src/local_storage.py | use threading.local SQLite connections with close_thread_connection and Stage 2 store methods
