# FILE_BUILD: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/storage_helpers.py
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from config import (
    AUTO_SPEED_BLACK,
    AUTO_SPEED_GREEN,
    AUTO_SPEED_RED,
    AUTO_SPEED_YELLOW,
    CO2_BLACK_PPM,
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
)
from utils import normalize_hhmm, parse_hhmm_tuple, parse_utc_dt


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ndjson_or_json_rows(raw_text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    txt = str(raw_text or "").strip()
    if not txt:
        return rows
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict):
            if isinstance(parsed.get("rows"), list):
                return [x for x in parsed["rows"] if isinstance(x, dict)]
            return [parsed]
    except json.JSONDecodeError:
        pass
    for line in txt.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                if isinstance(obj.get("rows"), list):
                    rows.extend([x for x in obj["rows"] if isinstance(x, dict)])
                else:
                    rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows

def _to_utc_iso(val: Any = None) -> str:
    if val is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dt = parse_utc_dt(val)
    if dt is not None:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        num = float(val)
        if math.isfinite(num):
            if abs(num) > 1e14:
                num /= 1_000_000.0
            elif abs(num) > 1e11:
                num /= 1_000.0
            return datetime.fromtimestamp(num, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None

def _opt_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None

def _opt_bool_int(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return 1 if val != 0 else 0
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return 1
    if s in ("0", "false", "no", "off"):
        return 0
    return None

def _row_bool(val: Any) -> bool | None:
    if val is None:
        return None
    return bool(int(val))

_RULE_PROFILE_KEYS = (
    "auto_co2",
    "predictive_enabled",
    "yellow_ppm",
    "red_ppm",
    "black_ppm",
    "hysteresis_ppm",
    "window_minutes",
    "look_ahead_minutes",
    "min_r2",
    "min_slope_ppm_h",
    "min_hold_minutes",
    "min_points",
    "ignore_negative_slope",
    "speed_green",
    "speed_yellow",
    "speed_red",
    "speed_black",
    "window_start",
    "window_end",
    "manual_run",
)

def default_regulation_rule(device_id: str, device_name: str = "") -> dict[str, Any]:
    return {
        "device_id": str(device_id),
        "device_name": str(device_name or device_id),
        "profile_id": "",
        "auto_co2": True,
        "predictive_enabled": bool(CO2_PREDICTIVE_ENABLED),
        "yellow_ppm": float(CO2_YELLOW_PPM),
        "red_ppm": float(CO2_RED_PPM),
        "black_ppm": float(CO2_BLACK_PPM),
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
        "speed_black": str(AUTO_SPEED_BLACK),
        "window_start": "",
        "window_end": "",
        "manual_run": False,
    }

def compute_next_window_boundary_utc(
    now_local: datetime,
    window_start: str,
    window_end: str,
    target_boundary: str = "end",
    manual_run: bool = False,
) -> datetime | None:
    if manual_run and target_boundary != "end":
        return None
    hhmm = normalize_hhmm(window_end if target_boundary == "end" else window_start)
    parsed = parse_hhmm_tuple(hhmm)
    if parsed is None:
        return None
    hh, mm = parsed
    cand = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand <= now_local:
        cand += timedelta(days=1)
    return cand.astimezone(timezone.utc)

def resolve_effective_window(
    now_local: datetime,
    window_start: str,
    window_end: str,
    lh_state: dict[str, Any] | None = None,
    now_utc: datetime | None = None,
    manual_run: bool = False,
) -> dict[str, Any]:
    s_norm = normalize_hhmm(window_start)
    e_norm = normalize_hhmm(window_end)
    s_parsed = parse_hhmm_tuple(s_norm)
    e_parsed = parse_hhmm_tuple(e_norm)
    is_manual = bool(manual_run)
    if is_manual:
        schedule_in_window = False if e_parsed is not None else True
    elif s_parsed is None or e_parsed is None or s_parsed == e_parsed:
        schedule_in_window = True
    else:
        sm = s_parsed[0] * 60 + s_parsed[1]
        em = e_parsed[0] * 60 + e_parsed[1]
        cm = now_local.hour * 60 + now_local.minute
        schedule_in_window = (sm <= cm < em) if sm < em else (cm >= sm or cm < em)

    cur_utc = now_utc or now_local.astimezone(timezone.utc)
    lh = lh_state if isinstance(lh_state, dict) else {}
    mode = str(lh.get("window_override_mode") or "").strip().lower()
    until_dt = parse_utc_dt(lh.get("window_override_until"))
    override_active = False
    override_expired = False

    allowed_modes = ("force_in",) if is_manual else ("force_in", "force_out")
    if mode in allowed_modes:
        if until_dt is not None and cur_utc >= until_dt:
            override_expired = True
            mode = ""
        else:
            override_active = True
    elif mode in ("force_in", "force_out"):
        mode = ""

    if override_active and mode == "force_in":
        in_window = True
    elif override_active and mode == "force_out":
        in_window = False
    else:
        in_window = schedule_in_window

    has_window = (e_parsed is not None) if is_manual else (s_parsed is not None and e_parsed is not None and s_parsed != e_parsed)
    return {
        "has_window": has_window,
        "in_window": in_window,
        "schedule_in_window": schedule_in_window,
        "override_active": override_active,
        "override_mode": mode if override_active else "",
        "override_until": until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if (override_active and until_dt) else None,
        "override_expired": override_expired,
    }

_RULE_FIELD_LABELS: dict[str, str] = {
    "auto_co2": "Авто CO₂",
    "predictive_enabled": "Предиктор OLS",
    "yellow_ppm": "Жёлтый порог CO₂",
    "red_ppm": "Красный порог CO₂",
    "black_ppm": "Чёрный порог CO₂",
    "hysteresis_ppm": "Гистерезис CO₂",
    "window_minutes": "Окно OLS (мин)",
    "look_ahead_minutes": "Горизонт прогноза (мин)",
    "min_r2": "Мин. R²",
    "min_slope_ppm_h": "Мин. наклон (ppm/ч)",
    "min_hold_minutes": "Мин. удержание (мин)",
    "min_points": "Мин. точек OLS",
    "ignore_negative_slope": "Игнорировать спад",
    "speed_green": "Скорость (зелёная)",
    "speed_yellow": "Скорость (жёлтая)",
    "speed_red": "Скорость (красная)",
    "speed_black": "Скорость (чёрная)",
    "window_start": "Начало окна",
    "window_end": "Конец окна",
    "manual_run": "Ручной запуск цикла",
}

def _fmt_rule_diff_val(key: str, val: Any) -> str:
    if key in ("auto_co2", "predictive_enabled", "ignore_negative_slope", "manual_run"):
        return "вкл" if bool(val) else "выкл"
    if key in ("window_start", "window_end", "speed_green", "speed_yellow", "speed_red", "speed_black"):
        return str(val or "").strip() or "—"
    if val is None:
        return "—"
    try:
        num = float(val)
        if key == "min_r2":
            return f"{num:.2f}"
        if key == "min_slope_ppm_h":
            return f"{num:.1f}"
        return str(int(round(num))) if num.is_integer() else f"{num:.2f}"
    except (TypeError, ValueError):
        return str(val)

def diff_prana_rule_from_profile(rule: dict[str, Any], prof: dict[str, Any]) -> list[dict[str, str]]:
    diffs: list[dict[str, str]] = []
    for k in _RULE_PROFILE_KEYS:
        rv = rule.get(k)
        pv = prof.get(k)
        if k in ("auto_co2", "black_ppm", "speed_black", "manual_run") and pv is None:
            continue
        changed = False
        if k in ("window_start", "window_end", "speed_green", "speed_yellow", "speed_red", "speed_black"):
            changed = str(rv or "").strip() != str(pv or "").strip()
        elif k in ("auto_co2", "predictive_enabled", "ignore_negative_slope"):
            changed = bool(rv) != bool(pv)
        else:
            try:
                changed = abs(float(rv) - float(pv)) > 1e-6
            except (TypeError, ValueError):
                changed = rv != pv
        if changed:
            diffs.append({
                "field": k,
                "label": _RULE_FIELD_LABELS.get(k, k),
                "old": _fmt_rule_diff_val(k, pv),
                "new": _fmt_rule_diff_val(k, rv),
            })
    return diffs

def is_prana_rule_matching_profile(rule: dict[str, Any], prof: dict[str, Any]) -> bool:
    return len(diff_prana_rule_from_profile(rule, prof)) == 0

def device_row_to_ui_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["device_id"],
        "name": row.get("device_name") or row["device_id"],
        "prana_ha_device_id": row.get("prana_ha_device_id") or "",
        "prana_ha_device_name": row.get("prana_ha_device_name") or "",
        "sensor_ha_device_id": row.get("sensor_ha_device_id") or "",
        "sensor_ha_device_name": row.get("sensor_ha_device_name") or "",
        "entity_mapping": row.get("entity_mapping") or {},
        "co2_source": "ha" if row.get("sensor_ha_device_id") or (row.get("entity_mapping") or {}).get("co2_sensor") else "none",
        "auto_co2": True if row.get("auto_co2") is None else bool(row.get("auto_co2")),
        "vacation_mode": bool(row.get("vacation_mode", False)),
        "updated_at": row.get("updated_at"),
        "state": {
            "is_on": bool(row.get("is_on", False)),
            "speed": row.get("speed") or "quiet",
            "mini_heater": bool(row.get("mini_heater", False)),
            "defrost": bool(row.get("defrost", False)),
            "last_command_at": row.get("last_command_at"),
        },
        "last_sensor": {
            "co2_ppm": row.get("co2_ppm"),
            "co2_level": row.get("co2_level"),
            "temperature": row.get("temperature"),
            "humidity": row.get("humidity"),
            "updated_at": row.get("updated_at"),
        },
    }

def build_prana_profile_description(rule: dict[str, Any]) -> str:
    def _num(key: str, default: float) -> str:
        val = rule.get(key)
        try:
            f = float(default if val is None else val)
            return str(int(round(f))) if f.is_integer() else f"{f:.2f}"
        except (TypeError, ValueError):
            return str(int(round(default)))

    y_ppm = _num("yellow_ppm", CO2_YELLOW_PPM)
    r_ppm = _num("red_ppm", CO2_RED_PPM)
    b_ppm = _num("black_ppm", CO2_BLACK_PPM)
    h_ppm = _num("hysteresis_ppm", CO2_HYSTERESIS_PPM)
    ws = normalize_hhmm(rule.get("window_start"))
    we = normalize_hhmm(rule.get("window_end"))
    win_str = f"вручную до {we}" if (bool(rule.get("manual_run", False)) and we) else (f"{ws}–{we}" if (ws and we and ws != we) else "24/7")
    auto_str = "вкл" if (True if rule.get("auto_co2") is None else bool(rule.get("auto_co2"))) else "выкл"
    pred_on = bool(CO2_PREDICTIVE_ENABLED if rule.get("predictive_enabled") is None else rule.get("predictive_enabled"))
    if pred_on:
        w_m = _num("window_minutes", CO2_WINDOW_MINUTES)
        la_m = _num("look_ahead_minutes", CO2_LOOK_AHEAD_MINUTES)
        try:
            r2_s = f"{float(CO2_MIN_R2 if rule.get('min_r2') is None else rule.get('min_r2')):.2f}"
        except (TypeError, ValueError):
            r2_s = f"{CO2_MIN_R2:.2f}"
        sl_s = _num("min_slope_ppm_h", CO2_MIN_SLOPE_PPM_H)
        hm_s = _num("min_hold_minutes", CO2_MIN_HOLD_MINUTES)
        pred_str = f"вкл (окно {w_m}м, гориз. {la_m}м, R²>={r2_s}, наклон>={sl_s}, удерж. {hm_s}м)"
    else:
        pred_str = "выкл"
    sp_g = str(rule.get("speed_green") or AUTO_SPEED_GREEN).strip()
    sp_y = str(rule.get("speed_yellow") or AUTO_SPEED_YELLOW).strip()
    sp_r = str(rule.get("speed_red") or AUTO_SPEED_RED).strip()
    sp_b = str(rule.get("speed_black") or AUTO_SPEED_BLACK).strip()
    desc = (
        f"CO₂: {y_ppm}/{r_ppm}/{b_ppm} ppm (гист. {h_ppm}) | "
        f"Окно: {win_str} | Авто: {auto_str}, OLS: {pred_str} | "
        f"Скорости: {sp_g}/{sp_y}/{sp_r}/{sp_b}"
    )
    return desc[:400]
# BUILD_END: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/storage_helpers.py | support manual_run in window resolution, diffs, and profile description
