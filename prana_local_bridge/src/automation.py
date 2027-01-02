# FILE_BUILD: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/automation.py
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from config import (
    AUTO_SPEED_BLACK,
    AUTO_SPEED_GREEN,
    AUTO_SPEED_RED,
    AUTO_SPEED_YELLOW,
    CO2_BLACK_PPM,
    CO2_FRESHNESS_CUTOFF_SEC,
    CO2_SPIKE_DELTA_PPM,
    DEBUG_MODE,
    TELEMETRY_TTL_DAYS,
)
from ha_client import DeviceGateway, read_outdoor_temperature
from local_storage import (
    StateStore,
    append_log,
    resolve_effective_season,
    device_row_to_ui_dict,
    resolve_effective_window,
)
from utils import compute_co2_level, parse_hhmm_minutes, parse_utc_dt

_SPEED_RANK = {
    "quiet": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "turbo": 4,
}


@dataclass
class _PredictiveContext:
    store: StateStore
    dev_id: str
    dev_name: str
    cur_on: bool
    cur_speed: str
    rule: dict[str, Any]
    now_utc: datetime
    lh_state: dict[str, Any]


@dataclass
class _PranaCronRun:
    store: StateStore
    gateway: DeviceGateway
    dev_row: dict[str, Any]
    dev_id: str
    dev_name: str
    rule: dict[str, Any]
    auto_enabled: bool
    prev_sensor_level: str | None
    now_local: datetime
    now_utc: datetime
    states_by_id: dict[str, dict[str, Any]]
    catalog: dict[str, Any] | None
    pair_entities: dict[str, str]
    ha_tel: dict[str, Any]
    cur_on: bool
    cur_speed: str
    cur_heater: bool
    bound_active: bool | None
    prana_available: bool
    lh_state: dict[str, Any]
    weather_cfg: dict[str, Any] | None = None
    outdoor_temp: float | None = None
    eff_season: str | None = None


def _to_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_command_targets(
    state: dict[str, Any],
    is_on: bool | None,
    speed: str | None,
    mini_heater: bool | None,
    defrost: bool | None,
) -> tuple[bool, str, bool, bool]:
    cur_on = bool(state.get("is_on", False))
    saved_speed = str(state.get("speed") or "").strip()
    cur_heater = bool(state.get("mini_heater", False))
    cur_defrost = bool(state.get("defrost", False))

    if is_on is not None:
        target_on = bool(is_on)
    elif (speed is not None and str(speed).strip()) or (mini_heater is True):
        target_on = True
    else:
        target_on = cur_on

    if speed is not None and str(speed).strip():
        target_speed = str(speed).strip()
    elif saved_speed:
        target_speed = saved_speed
    else:
        target_speed = "quiet"

    target_heater = cur_heater if mini_heater is None else bool(mini_heater)
    target_defrost = cur_defrost if defrost is None else bool(defrost)
    return target_on, target_speed, target_heater, target_defrost


def _save_manual_hold_state(
    store: StateStore,
    dev_id: str,
    device_name: str,
    target_speed: str,
) -> None:
    try:
        rule = store.get_or_default_rule(dev_id, device_name=device_name, ensure_row=False)
        hold_mins = max(1, int(rule.get("min_hold_minutes") or 30))
        lh_cur = store.get_lookahead_state(dev_id) or {}
        now_utc = datetime.now(timezone.utc)
        store.upsert_lookahead_state(
            dev_id,
            {
                **lh_cur,
                "hold_until": _to_iso_utc(now_utc + timedelta(minutes=hold_mins)),
                "window_reset_at": _to_iso_utc(now_utc),
                "last_target_speed": f"manual:{target_speed}",
            },
        )
    except Exception as exc:
        append_log("prana_manual_hold_save_error", {"device_id": dev_id, "error": str(exc)}, level="warn")


def apply_prana_command(
    store: StateStore,
    gateway: DeviceGateway,
    device_id: str,
    *,
    is_on: bool | None = None,
    speed: str | None = None,
    mini_heater: bool | None = None,
    defrost: bool | None = None,
    manual: bool = False,
    catalog: dict[str, Any] | None = None,
    bound_active: bool | None = None,
    winter_mode: bool | None = None,
) -> dict[str, Any]:
    dev_row = store.get_device_state(device_id)
    if dev_row is None:
        return {"ok": False, "error": "device_not_found"}

    dev_ui = device_row_to_ui_dict(dev_row)
    state = dict(dev_ui.get("state") or {})
    cur_on = bool(state.get("is_on", False))
    saved_speed = str(state.get("speed") or "").strip()
    cur_heater = bool(state.get("mini_heater", False))

    target_on, target_speed, target_heater, target_defrost = _resolve_command_targets(
        state, is_on, speed, mini_heater, defrost
    )

    pair_entities = gateway.resolve_pair_entities(
        dev_row.get("prana_ha_device_id") or "",
        dev_row.get("sensor_ha_device_id") or "",
        catalog=catalog,
        entity_mapping=dev_row.get("entity_mapping") or {},
    )
    if not pair_entities.get("supply_fan") and not pair_entities.get("extract_fan"):
        append_log("prana_pair_entities_missing", {"device_id": device_id}, level="warn")
        return {"ok": False, "state": state, "error": "pair_entities_missing"}

    cmd_is_on: bool | None = None
    cmd_speed: str | None = None
    if not target_on:
        cmd_is_on = False
        target_heater = False
    elif manual or not cur_on or target_speed != saved_speed:
        cmd_is_on = True
        cmd_speed = target_speed

    cmd_heater: bool | None = None
    if target_on and ((manual and mini_heater is not None) or target_heater != cur_heater):
        cmd_heater = target_heater

    ok, diag = gateway.apply_prana_command(
        pair_entities,
        is_on=cmd_is_on,
        speed=cmd_speed,
        mini_heater=cmd_heater,
        bound_active=bound_active,
        winter_mode=winter_mode,
    )

    patch = {
        "is_on": target_on,
        "speed": target_speed,
        "mini_heater": target_heater,
        "defrost": target_defrost,
    }
    if ok:
        store.upsert_device_state(
            device_id,
            {**patch, "last_command_at": _to_iso_utc(datetime.now(timezone.utc))},
        )
        if manual and target_on and (speed is not None or is_on is True):
            _save_manual_hold_state(store, device_id, str(dev_row.get("device_name") or device_id), target_speed)
        append_log(
            "prana_command_applied",
            {
                "device_id": device_id,
                "manual": manual,
                "target": patch,
                "actions": [
                    {
                        "service": a.get("service"),
                        "entity_id": a.get("entity_id"),
                        "percentage": a.get("percentage"),
                        "status": a.get("status"),
                        "elapsed_ms": a.get("elapsed_ms"),
                        "ok": a.get("ok"),
                    }
                    for a in (diag.get("actions") or [])
                ],
            },
        )
    else:
        append_log(
            "prana_command_failed",
            {"device_id": device_id, "target": patch, "diag": diag},
            level="error",
        )

    return {"ok": ok, "state": patch, "diag": diag}


def _smooth_co2_points(
    points: list[tuple[datetime, float]],
    smooth_points: int = 3,
    spike_delta_ppm: float = CO2_SPIKE_DELTA_PPM,
) -> list[tuple[datetime, float]]:
    n = len(points)
    if n < 3 or smooth_points < 3:
        return list(points)
    out: list[tuple[datetime, float]] = [points[0]]
    for i in range(1, n - 1):
        med = sorted((points[i - 1][1], points[i][1], points[i + 1][1]))[1]
        out.append((points[i][0], med))
    last_ts, last_val = points[-1]
    prev_val = out[-1][1]
    if abs(last_val - prev_val) > spike_delta_ppm:
        last_val = sorted((points[-3][1], points[-2][1], points[-1][1]))[1]
    out.append((last_ts, last_val))
    return out


def _compute_ols_trend(
    points: list[tuple[datetime, float]],
    min_points: int = 10,
) -> tuple[float | None, float | None, int]:
    n = len(points)
    if n < max(3, int(min_points)):
        return None, None, n
    t0 = points[0][0]
    xs = [(ts - t0).total_seconds() / 3600.0 for ts, _ in points]
    ys = [float(val) for _, val in points]
    x_mean = sum(xs) / n
    y_mean = sum(ys) / n
    s_xx = sum((x - x_mean) ** 2 for x in xs)
    if s_xx <= 1e-9:
        return None, None, n
    s_xy = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys))
    slope = s_xy / s_xx
    intercept = y_mean - slope * x_mean
    ss_tot = sum((y - y_mean) ** 2 for y in ys)
    if ss_tot <= 1e-9:
        r2 = 0.0
    else:
        ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
        r2 = max(0.0, 1.0 - ss_res / ss_tot)
    if not (math.isfinite(slope) and math.isfinite(r2)):
        return None, None, n
    return slope, r2, n


def _speed_to_level(speed: str | None, rule: dict[str, Any]) -> str | None:
    sp = str(speed or "").strip()
    if not sp:
        return None
    if sp == (rule.get("speed_black") or AUTO_SPEED_BLACK):
        return "black"
    if sp == rule.get("speed_red"):
        return "red"
    if sp == rule.get("speed_yellow"):
        return "yellow"
    if sp == rule.get("speed_green"):
        return "green"
    return None


def _target_speed_for_rule(level: str | None, rule: dict[str, Any]) -> str | None:
    if level == "black":
        return str(rule.get("speed_black") or AUTO_SPEED_BLACK)
    if level == "red":
        return str(rule.get("speed_red") or AUTO_SPEED_RED)
    if level == "yellow":
        return str(rule.get("speed_yellow") or AUTO_SPEED_YELLOW)
    if level == "green":
        return str(rule.get("speed_green") or AUTO_SPEED_GREEN)
    return None


def _compute_predictive_trend(
    pctx: _PredictiveContext,
    co2_val: float,
    window_reset_at: Any,
) -> tuple[float, float | None, float | None, int, bool, float | None, str]:
    slope_ppm_h: float | None = None
    r2: float | None = None
    n_pts = 0
    trend_valid = False
    predicted_co2: float | None = None
    rule = pctx.rule

    if not rule.get("predictive_enabled", True):
        return co2_val, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, "predictive_disabled"

    pts = pctx.store.load_recent_co2_points(pctx.dev_id, int(rule["window_minutes"]), min_ts=window_reset_at)
    if not pts or (pctx.now_utc - pts[-1][0]).total_seconds() >= CO2_FRESHNESS_CUTOFF_SEC:
        pts.append((pctx.now_utc, co2_val))
    smoothed_pts = _smooth_co2_points(pts, smooth_points=3)
    eval_co2 = smoothed_pts[-1][1] if smoothed_pts else co2_val
    slope_ppm_h, r2, n_pts = _compute_ols_trend(smoothed_pts, min_points=int(rule["min_points"]))
    if n_pts < int(rule["min_points"]) or slope_ppm_h is None or r2 is None:
        return eval_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, "insufficient_points"
    if r2 < float(rule["min_r2"]):
        return eval_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, "low_r2"

    min_slope = float(rule["min_slope_ppm_h"])
    slope_ok = (slope_ppm_h >= min_slope) if rule.get("ignore_negative_slope", True) else (abs(slope_ppm_h) >= min_slope)
    if not slope_ok:
        return eval_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, "slope_below_min"

    trend_valid = True
    predicted_co2 = eval_co2 + slope_ppm_h * (float(rule["look_ahead_minutes"]) / 60.0)
    eff_co2 = max(eval_co2, predicted_co2) if rule.get("ignore_negative_slope", True) else max(0.0, predicted_co2)
    return eff_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, "reactive_only"


def _apply_hold_guard(
    pctx: _PredictiveContext,
    target_speed: str | None,
    reason: str,
) -> tuple[str | None, datetime | None, bool, str]:
    hold_until_dt = parse_utc_dt(pctx.lh_state.get("hold_until"))
    new_hold_until = hold_until_dt
    hold_blocked = False
    is_manual_hold = str(pctx.lh_state.get("last_target_speed") or "").startswith("manual:")

    if pctx.cur_on and target_speed:
        cur_rank = _SPEED_RANK.get(pctx.cur_speed, 1)
        tgt_rank = _SPEED_RANK.get(target_speed, 1)
        if is_manual_hold and hold_until_dt is not None and pctx.now_utc < hold_until_dt:
            if tgt_rank != cur_rank:
                return pctx.cur_speed, new_hold_until, True, "manual_hold_blocked"
        elif tgt_rank > cur_rank:
            hold_mins = max(0, int(pctx.rule.get("min_hold_minutes", 0)))
            if hold_mins > 0:
                candidate_hold = pctx.now_utc + timedelta(minutes=hold_mins)
                if new_hold_until is None or candidate_hold > new_hold_until:
                    new_hold_until = candidate_hold
        elif tgt_rank < cur_rank and hold_until_dt is not None and pctx.now_utc < hold_until_dt:
            return pctx.cur_speed, new_hold_until, True, "hold_blocked"

    return target_speed, new_hold_until, hold_blocked, reason


def _evaluate_predictive_control(
    store: StateStore,
    dev_id: str,
    dev_name: str,
    cur_co2: Any,
    prev_sensor_level: str | None,
    cur_on: bool,
    cur_speed: str,
    auto_enabled: bool,
    rule: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if rule is None:
        rule = store.get_or_default_rule(dev_id, device_name=dev_name, ensure_row=True)
    if cur_co2 is None or isinstance(cur_co2, bool):
        return {
            "fact_level": prev_sensor_level, "eff_level": prev_sensor_level, "target_speed": None,
            "eff_co2": None, "predicted_co2": None, "slope_ppm_h": None, "r2": None,
            "n_points": 0, "trend_valid": False, "hold_blocked": False,
        }
    try:
        co2_val = float(cur_co2)
    except (TypeError, ValueError):
        co2_val = float("nan")
    if not math.isfinite(co2_val) or co2_val <= 0:
        return {
            "fact_level": prev_sensor_level, "eff_level": prev_sensor_level, "target_speed": None,
            "eff_co2": None, "predicted_co2": None, "slope_ppm_h": None, "r2": None,
            "n_points": 0, "trend_valid": False, "hold_blocked": False,
        }

    fact_level = compute_co2_level(
        co2_val, prev_level=prev_sensor_level,
        yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"],
        black_ppm=rule.get("black_ppm", CO2_BLACK_PPM), hysteresis_ppm=rule["hysteresis_ppm"],
    )
    if not auto_enabled or not cur_on:
        return {
            "fact_level": fact_level, "eff_level": fact_level, "target_speed": None,
            "eff_co2": co2_val, "predicted_co2": None, "slope_ppm_h": None, "r2": None,
            "n_points": 0, "trend_valid": False, "hold_blocked": False,
            "reason": "device_off" if not cur_on else "auto_disabled", "rule": rule,
        }

    now_utc = datetime.now(timezone.utc)
    lh_state = store.get_lookahead_state(dev_id) or {}
    pctx = _PredictiveContext(
        store=store, dev_id=dev_id, dev_name=dev_name,
        cur_on=cur_on, cur_speed=cur_speed, rule=rule,
        now_utc=now_utc, lh_state=lh_state,
    )
    window_reset_at = lh_state.get("window_reset_at")
    eff_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, reason = _compute_predictive_trend(
        pctx, co2_val, window_reset_at
    )

    prev_eff_level = _speed_to_level(cur_speed, rule) or fact_level
    eff_level = compute_co2_level(
        eff_co2, prev_level=prev_eff_level,
        yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"],
        black_ppm=rule.get("black_ppm", CO2_BLACK_PPM), hysteresis_ppm=rule["hysteresis_ppm"],
    )
    if trend_valid:
        reason = "predictive_boost" if eff_level != fact_level else "predictive_valid_same_level"

    would_target_speed = _target_speed_for_rule(eff_level, rule)
    target_speed, new_hold_until, hold_blocked, reason = _apply_hold_guard(pctx, would_target_speed, reason)

    hold_until_iso = _to_iso_utc(new_hold_until) if new_hold_until else None
    lh_payload = {
        **lh_state,
        "hold_until": hold_until_iso,
        "window_reset_at": window_reset_at,
        "last_predictive_at": _to_iso_utc(now_utc) if trend_valid else lh_state.get("last_predictive_at"),
        "last_slope_ppm_h": round(slope_ppm_h, 2) if slope_ppm_h is not None else None,
        "last_r2": round(r2, 4) if r2 is not None else None,
        "last_predicted_co2": round(predicted_co2, 2) if predicted_co2 is not None else None,
        "last_eff_co2": round(eff_co2, 2),
        "last_target_speed": target_speed,
    }
    lh_changed = any(
        lh_state.get(k) != lh_payload.get(k)
        for k in (
            "hold_until", "window_reset_at", "last_predictive_at", "last_target_speed",
            "last_eff_co2", "last_slope_ppm_h", "last_r2", "last_predicted_co2",
        )
    )
    if lh_changed:
        store.upsert_lookahead_state(dev_id, lh_payload)

    return {
        "fact_level": fact_level, "eff_level": eff_level, "target_speed": target_speed,
        "would_target_speed": would_target_speed, "eff_co2": eff_co2, "predicted_co2": predicted_co2,
        "slope_ppm_h": slope_ppm_h, "r2": r2, "n_points": n_pts, "trend_valid": trend_valid,
        "hold_blocked": hold_blocked, "hold_until": hold_until_iso, "window_reset_at": window_reset_at,
        "reason": reason, "rule": rule, "lh_payload": lh_payload,
    }


def _in_window_close_grace(now_local: datetime, window_end: str, grace_minutes: int) -> bool:
    end_m = parse_hhmm_minutes(str(window_end or ""))
    if end_m is None or int(grace_minutes) <= 0:
        return False
    cur_m = now_local.hour * 60 + now_local.minute
    elapsed = (cur_m - end_m) % 1440
    return 0 <= elapsed < int(grace_minutes)


def resolve_start_speed_for_co2(
    rule: dict[str, Any],
    co2_val: float | None,
    *,
    prev_level: str | None = None,
) -> str:
    if co2_val is None or co2_val <= 0:
        return "quiet"
    lvl = compute_co2_level(
        co2_val,
        prev_level=prev_level,
        yellow_ppm=rule["yellow_ppm"],
        red_ppm=rule["red_ppm"],
        black_ppm=rule.get("black_ppm", CO2_BLACK_PPM),
        hysteresis_ppm=rule["hysteresis_ppm"],
    )
    return _target_speed_for_rule(lvl, rule) or "quiet"


def _calc_fact_level(run: _PranaCronRun, co2_val: float | None, rule_override: dict[str, Any] | None = None) -> str | None:
    if co2_val is None or co2_val <= 0:
        return run.prev_sensor_level
    r = rule_override or run.rule
    return compute_co2_level(
        co2_val,
        prev_level=run.prev_sensor_level,
        yellow_ppm=r["yellow_ppm"],
        red_ppm=r["red_ppm"],
        black_ppm=r.get("black_ppm", CO2_BLACK_PPM),
        hysteresis_ppm=r["hysteresis_ppm"],
    )


def _record_sensor_state_and_telemetry(
    run: _PranaCronRun,
    *,
    is_on: bool,
    mini_heater: bool,
    target_speed: str,
    applied_speed: str,
    status: str,
    fact_lvl: str | None = None,
) -> None:
    co2_val = run.ha_tel.get("co2_ppm")
    eff_lvl = fact_lvl if fact_lvl is not None else _calc_fact_level(run, co2_val)
    run.store.upsert_device_state(
        run.dev_id,
        {
            "is_on": is_on,
            "speed": run.cur_speed,
            "mini_heater": mini_heater,
            "co2_ppm": co2_val,
            "co2_level": eff_lvl,
            "temperature": run.ha_tel.get("temperature"),
            "humidity": run.ha_tel.get("humidity"),
        },
    )
    run.store.append_telemetry_point(
        run.dev_id,
        {
            "device_name": run.dev_name,
            "co2_ppm": co2_val,
            "temperature_c": run.ha_tel.get("temperature"),
            "humidity_pct": run.ha_tel.get("humidity"),
            "target_speed": target_speed,
            "applied_speed": applied_speed,
            "is_on": is_on,
            "mini_heater": mini_heater,
            "defrost": bool(run.dev_row.get("defrost", False)),
            "status": status,
        },
        ttl_days=TELEMETRY_TTL_DAYS,
    )


def _has_sensor_data(run: _PranaCronRun) -> bool:
    return bool(run.pair_entities.get("co2_sensor")) and (
        run.ha_tel.get("co2_ppm") is not None
        or run.ha_tel.get("temperature") is not None
        or run.ha_tel.get("humidity") is not None
    )


def _handle_vacation_mode(run: _PranaCronRun) -> tuple[int, int, int, int]:
    ch = 0
    if run.cur_on or bool(run.lh_state.get("pending_window_off")):
        off_res = apply_prana_command(
            run.store, run.gateway, run.dev_id, is_on=False, catalog=run.catalog, bound_active=run.bound_active
        )
        if off_res.get("ok"):
            ch = 1
            if run.lh_state.get("pending_window_off") or run.lh_state.get("device_unavailable_since"):
                run.store.upsert_lookahead_state(
                    run.dev_id,
                    {**run.lh_state, "pending_window_off": False, "device_unavailable_since": None},
                )
        append_log("vacation_forced_off", {"device_id": run.dev_id, "ok": bool(off_res.get("ok"))})
    if _has_sensor_data(run):
        _record_sensor_state_and_telemetry(
            run,
            is_on=False if ch else run.cur_on,
            mini_heater=False if ch else run.cur_heater,
            target_speed="",
            applied_speed=run.cur_speed,
            status="vacation",
        )
    return 1, ch, 0, 0


def _handle_out_of_window(run: _PranaCronRun) -> tuple[int, int, int, int]:
    lh = dict(run.lh_state)
    min_hold_min = max(1, int(run.rule.get("min_hold_minutes") or 30))
    already_closed = str(lh.get("last_target_speed") or "") == "__OUT_OF_WINDOW__"
    pending_off = bool(lh.get("pending_window_off"))
    manual_run = bool(run.rule.get("manual_run", False))
    in_close_grace = _in_window_close_grace(run.now_local, str(run.rule.get("window_end") or ""), min_hold_min)
    force_close_manual = manual_run and in_close_grace and run.cur_on
    now_iso = _to_iso_utc(run.now_utc)
    if ((not already_closed) and not lh.get("window_end_reached_at")) or (force_close_manual and not lh.get("window_end_reached_at")):
        lh["window_end_reached_at"] = now_iso
        lh["window_exit_handled_at"] = None
        lh["window_exit_status"] = ""
        append_log(
            "window_end_reached",
            {
                "device_id": run.dev_id,
                "window_start": run.rule.get("window_start"),
                "window_end": run.rule.get("window_end"),
                "is_on": run.cur_on,
                "missed_grace": not in_close_grace,
            },
        )
    unhandled_exit = bool(lh.get("window_end_reached_at")) and not lh.get("window_exit_handled_at")
    need_off_now = run.auto_enabled and (run.cur_on or pending_off) and (
        (not already_closed) or unhandled_exit or force_close_manual or pending_off
    )

    ch = 0
    if need_off_now:
        if not run.prana_available:
            since = lh.get("device_unavailable_since") or now_iso
            prev_st = lh.get("window_exit_status")
            lh.update({
                "hold_until": None,
                "window_reset_at": None,
                "last_target_speed": "__OUT_OF_WINDOW__",
                "pending_window_off": True,
                "device_unavailable_since": since,
                "window_exit_status": "deferred",
            })
            run.store.upsert_lookahead_state(run.dev_id, lh)
            append_log(
                "out_of_window_pending_off",
                {"device_id": run.dev_id, "device_unavailable_since": since},
                level="warn",
            )
            if prev_st != "deferred":
                append_log(
                    "window_exit_handled",
                    {"device_id": run.dev_id, "status": "deferred", "missed_grace": not in_close_grace},
                    level="warn",
                )
            if _has_sensor_data(run):
                _record_sensor_state_and_telemetry(
                    run,
                    is_on=run.cur_on,
                    mini_heater=run.cur_heater,
                    target_speed="",
                    applied_speed=run.cur_speed,
                    status="out_of_window_pending_off",
                )
            return 1, 0, 1, 0

        off_res = apply_prana_command(
            run.store, run.gateway, run.dev_id, is_on=False, catalog=run.catalog, bound_active=run.bound_active
        )
        if off_res.get("ok"):
            ch = 1
            exit_status = "missed_grace" if not in_close_grace else "off_sent"
            lh.update({
                "hold_until": None,
                "window_reset_at": None,
                "last_target_speed": "__OUT_OF_WINDOW__",
                "pending_window_off": False,
                "device_unavailable_since": None,
                "window_exit_handled_at": now_iso,
                "window_exit_status": exit_status,
            })
            run.store.upsert_lookahead_state(run.dev_id, lh)
            append_log("out_of_window_forced_off", {"device_id": run.dev_id, "ok": True})
            append_log(
                "window_exit_handled",
                {"device_id": run.dev_id, "status": exit_status, "missed_grace": not in_close_grace, "ok": True},
            )
        else:
            since = lh.get("device_unavailable_since") or now_iso
            prev_st = lh.get("window_exit_status")
            lh.update({
                "hold_until": None,
                "window_reset_at": None,
                "last_target_speed": "__OUT_OF_WINDOW__",
                "pending_window_off": True,
                "device_unavailable_since": since,
                "window_exit_status": "deferred",
            })
            run.store.upsert_lookahead_state(run.dev_id, lh)
            append_log("out_of_window_forced_off", {"device_id": run.dev_id, "ok": False, "deferred": True}, level="warn")
            if prev_st != "deferred":
                append_log(
                    "window_exit_handled",
                    {"device_id": run.dev_id, "status": "deferred", "missed_grace": not in_close_grace, "ok": False},
                    level="warn",
                )
    else:
        exit_changed = False
        if lh.get("window_end_reached_at") and not lh.get("window_exit_handled_at"):
            if not run.auto_enabled and run.cur_on:
                exit_status = "auto_disabled"
            elif not in_close_grace:
                exit_status = "missed_grace_already_off"
            else:
                exit_status = "already_off"
            lh["window_exit_handled_at"] = now_iso
            lh["window_exit_status"] = exit_status
            exit_changed = True
            append_log(
                "window_exit_handled",
                {"device_id": run.dev_id, "status": exit_status, "missed_grace": not in_close_grace},
            )
        if (
            exit_changed
            or lh.get("hold_until") is not None
            or lh.get("window_reset_at") is not None
            or not already_closed
            or (run.prana_available and lh.get("device_unavailable_since") is not None)
        ):
            run.store.upsert_lookahead_state(
                run.dev_id,
                {
                    **lh,
                    "hold_until": None,
                    "window_reset_at": None,
                    "last_target_speed": "__OUT_OF_WINDOW__",
                    "device_unavailable_since": None if run.prana_available else lh.get("device_unavailable_since"),
                },
            )

    if _has_sensor_data(run):
        eff_on = False if ch == 1 else run.cur_on
        _record_sensor_state_and_telemetry(
            run,
            is_on=eff_on,
            mini_heater=False if ch == 1 else run.cur_heater,
            target_speed="",
            applied_speed=run.cur_speed,
            status="out_of_window_forced_off" if ch == 1 else ("out_of_window_on" if run.cur_on else "out_of_window_passive"),
        )
    return 1, ch, 1, 0


def _handle_in_window_inactive(run: _PranaCronRun) -> tuple[int, int, int, int]:
    co2_val = run.ha_tel.get("co2_ppm")
    fact_lvl = _calc_fact_level(run, co2_val)
    run.store.upsert_device_state(
        run.dev_id,
        {
            "is_on": run.cur_on,
            "speed": run.cur_speed,
            "mini_heater": run.cur_heater,
            "co2_ppm": co2_val,
            "co2_level": fact_lvl,
            "temperature": run.ha_tel.get("temperature"),
            "humidity": run.ha_tel.get("humidity"),
        },
    )
    if run.auto_enabled and not run.cur_on:
        start_speed = resolve_start_speed_for_co2(run.rule, co2_val, prev_level=run.prev_sensor_level)
        on_res = apply_prana_command(
            run.store, run.gateway, run.dev_id, is_on=True, speed=start_speed, catalog=run.catalog, bound_active=run.bound_active
        )
        ok_on = bool(on_res.get("ok"))
        append_log("in_window_auto_on", {"device_id": run.dev_id, "speed": start_speed, "ok": ok_on}, level="info" if ok_on else "warn")
        if ok_on:
            run.store.append_telemetry_point(
                run.dev_id,
                {
                    "device_name": run.dev_name,
                    "co2_ppm": co2_val,
                    "temperature_c": run.ha_tel.get("temperature"),
                    "humidity_pct": run.ha_tel.get("humidity"),
                    "target_speed": start_speed,
                    "applied_speed": start_speed,
                    "is_on": True,
                    "mini_heater": run.cur_heater,
                    "defrost": False,
                    "status": "auto_on",
                },
                ttl_days=TELEMETRY_TTL_DAYS,
            )
            return 1, 1, 0, 0

    run.store.append_telemetry_point(
        run.dev_id,
        {
            "device_name": run.dev_name,
            "co2_ppm": co2_val,
            "temperature_c": run.ha_tel.get("temperature"),
            "humidity_pct": run.ha_tel.get("humidity"),
            "target_speed": "",
            "applied_speed": run.cur_speed,
            "is_on": run.cur_on,
            "mini_heater": run.cur_heater,
            "defrost": bool(run.dev_row.get("defrost", False)),
            "status": "manual" if run.cur_on else "manual_off",
        },
        ttl_days=TELEMETRY_TTL_DAYS,
    )
    return 1, 0, 0, 0



_WEATHER_SPEED_ORDER = ("quiet", "low", "medium", "high", "turbo")


def _apply_weather_speed_adjustments(
    base_speed: str,
    eff_level: str | None,
    fact_level: str | None,
    rule: dict[str, Any],
    w_cfg: dict[str, Any] | None,
    outdoor_temp: float | None,
    eff_season: str | None,
) -> tuple[str, str | None]:
    if eff_level == "black" or fact_level == "black":
        return str(rule.get("speed_black") or AUTO_SPEED_BLACK), "black_override"
    if not w_cfg or outdoor_temp is None or eff_season not in ("winter", "summer"):
        return base_speed, None
    if base_speed not in _WEATHER_SPEED_ORDER:
        return base_speed, None
    idx = _WEATHER_SPEED_ORDER.index(base_speed)

    limit_hit = bool(w_cfg.get("limit_enabled")) and (
        (eff_season == "winter" and outdoor_temp < float(w_cfg.get("limit_winter_below_c", -5.0)))
        or (eff_season == "summer" and outdoor_temp > float(w_cfg.get("limit_summer_above_c", 28.0)))
    )
    if limit_hit:
        min_spd = str(w_cfg.get("limit_min_speed") or "quiet").strip().lower()
        min_idx = _WEATHER_SPEED_ORDER.index(min_spd) if min_spd in _WEATHER_SPEED_ORDER else 0
        step = max(1, int(w_cfg.get("limit_step") or 1))
        new_idx = max(min_idx, idx - step)
        return _WEATHER_SPEED_ORDER[new_idx], ("weather_limit" if new_idx != idx else "weather_limit_noop")

    comfort_hit = bool(w_cfg.get("comfort_enabled")) and (
        (eff_season == "winter" and outdoor_temp > float(w_cfg.get("comfort_winter_above_c", 5.0)))
        or (eff_season == "summer" and outdoor_temp < float(w_cfg.get("comfort_summer_below_c", 20.0)))
    )
    if comfort_hit:
        max_spd = str(w_cfg.get("comfort_max_speed") or "high").strip().lower()
        max_idx = _WEATHER_SPEED_ORDER.index(max_spd) if max_spd in _WEATHER_SPEED_ORDER else 3
        step = max(1, int(w_cfg.get("comfort_step") or 1))
        new_idx = min(max_idx, idx + step)
        return _WEATHER_SPEED_ORDER[new_idx], ("weather_comfort" if new_idx != idx else "weather_comfort_noop")

    return base_speed, None


def _compute_weather_device_targets(run: _PranaCronRun) -> tuple[bool | None, bool | None]:
    w_cfg = run.weather_cfg
    out_t = run.outdoor_temp
    if not w_cfg or out_t is None or not bool(w_cfg.get("device_ctrl_enabled")):
        return None, None
    heater_thr = float(w_cfg.get("heater_below_c", 5.0))
    winter_thr = float(w_cfg.get("winter_below_c", 0.0))

    tgt_heater: bool | None = None
    if out_t < heater_thr and not run.cur_heater:
        tgt_heater = True
    elif out_t >= heater_thr + 2.0 and run.cur_heater:
        tgt_heater = False

    cur_winter = run.ha_tel.get("winter")
    tgt_winter: bool | None = None
    if cur_winter is not None:
        if out_t < winter_thr and not bool(cur_winter):
            tgt_winter = True
        elif out_t >= winter_thr + 2.0 and bool(cur_winter):
            tgt_winter = False

    return tgt_heater, tgt_winter


def _handle_active_predictive(run: _PranaCronRun) -> tuple[int, int, int, int]:
    co2_val = run.ha_tel.get("co2_ppm")
    pred_res = _evaluate_predictive_control(
        store=run.store,
        dev_id=run.dev_id,
        dev_name=run.dev_name,
        cur_co2=co2_val,
        prev_sensor_level=run.prev_sensor_level,
        cur_on=run.cur_on,
        cur_speed=run.cur_speed,
        auto_enabled=run.auto_enabled,
        rule=run.rule,
    )
    fact_lvl = pred_res.get("fact_level") or run.prev_sensor_level
    run.store.upsert_device_state(
        run.dev_id,
        {
            "is_on": run.cur_on,
            "speed": run.cur_speed,
            "mini_heater": run.cur_heater,
            "co2_ppm": co2_val,
            "co2_level": fact_lvl,
            "temperature": run.ha_tel.get("temperature"),
            "humidity": run.ha_tel.get("humidity"),
        },
    )

    if DEBUG_MODE:
        append_log(
            "predictive_control_eval",
            {
                "device_id": run.dev_id,
                "reason": pred_res.get("reason"),
                "co2_ppm": co2_val,
                "eff_co2": pred_res.get("eff_co2"),
                "eff_level": pred_res.get("eff_level"),
                "slope_ppm_h": pred_res.get("slope_ppm_h"),
                "r2": pred_res.get("r2"),
                "cur_speed": run.cur_speed,
                "target_speed": pred_res.get("target_speed"),
                "hold_blocked": pred_res.get("hold_blocked"),
            },
            level="debug",
        )

    changed = 0
    applied_speed = run.cur_speed
    applied_heater = run.cur_heater
    base_speed = str(pred_res.get("target_speed") or run.cur_speed)
    adj_speed, w_adj_reason = _apply_weather_speed_adjustments(
        base_speed,
        pred_res.get("eff_level"),
        fact_lvl,
        run.rule,
        run.weather_cfg,
        run.outdoor_temp,
        run.eff_season,
    )
    target_speed = adj_speed if adj_speed != run.cur_speed else pred_res.get("target_speed")
    need_speed_change = bool(target_speed and target_speed != run.cur_speed)
    tgt_heater, tgt_winter = _compute_weather_device_targets(run)

    if need_speed_change or tgt_heater is not None or tgt_winter is not None:
        res = apply_prana_command(
            run.store,
            run.gateway,
            run.dev_id,
            is_on=True,
            speed=(target_speed if need_speed_change else run.cur_speed),
            mini_heater=tgt_heater,
            winter_mode=tgt_winter,
            catalog=run.catalog,
            bound_active=run.bound_active,
        )
        if res.get("ok"):
            changed = 1
            if need_speed_change and target_speed:
                applied_speed = str(target_speed)
                lh_payload = dict(pred_res.get("lh_payload") or {})
                if not lh_payload.get("window_reset_at") or str(pred_res.get("reason") or "") != "insufficient_points":
                    lh_payload["window_reset_at"] = _to_iso_utc(run.now_utc)
                run.store.upsert_lookahead_state(run.dev_id, lh_payload)
            if tgt_heater is not None:
                applied_heater = bool(tgt_heater)
            append_log(
                "automation_decision_applied",
                {
                    "device_id": run.dev_id,
                    "reason": w_adj_reason or pred_res.get("reason"),
                    "co2_ppm": co2_val,
                    "from_speed": run.cur_speed,
                    "to_speed": applied_speed,
                    "mini_heater": applied_heater,
                    "winter_mode": tgt_winter,
                },
            )

    status = "changed" if changed else ("hold_blocked" if pred_res.get("hold_blocked") else "ok")
    run.store.append_telemetry_point(
        run.dev_id,
        {
            "device_name": run.dev_name,
            "co2_ppm": co2_val,
            "temperature_c": run.ha_tel.get("temperature"),
            "humidity_pct": run.ha_tel.get("humidity"),
            "target_speed": target_speed or "",
            "applied_speed": applied_speed,
            "is_on": run.cur_on,
            "mini_heater": run.cur_heater,
            "defrost": bool(run.dev_row.get("defrost", False)),
            "status": status,
        },
        ttl_days=TELEMETRY_TTL_DAYS,
    )
    return 1, changed, 0, 0


def _process_cron_device(
    store: StateStore,
    gateway: DeviceGateway,
    dev_row: dict[str, Any],
    now_local: datetime,
    now_utc: datetime,
    states_by_id: dict[str, dict[str, Any]],
    catalog: dict[str, Any] | None,
    weather_cfg: dict[str, Any] | None = None,
    outdoor_temp: float | None = None,
    eff_season: str | None = None,
) -> tuple[int, int, int, int]:
    dev_id = str(dev_row.get("device_id") or "")
    if not dev_id:
        return 0, 0, 0, 0
    dev_name = str(dev_row.get("device_name") or dev_id)
    rule = store.get_or_default_rule(dev_id, device_name=dev_name, ensure_row=False)
    raw_auto = rule.get("auto_co2") if rule.get("auto_co2") is not None else dev_row.get("auto_co2")
    auto_enabled = True if raw_auto is None else bool(raw_auto)
    pair_entities = gateway.resolve_pair_entities(
        dev_row.get("prana_ha_device_id") or "",
        dev_row.get("sensor_ha_device_id") or "",
        catalog=catalog,
        entity_mapping=dev_row.get("entity_mapping") or {},
    )
    ha_tel = gateway.read_pair_telemetry(pair_entities, states_by_id=states_by_id)
    lh_state = store.get_lookahead_state(dev_id) or {}
    prana_available = bool(ha_tel.get("prana_available"))
    run = _PranaCronRun(
        store=store,
        gateway=gateway,
        dev_row=dev_row,
        dev_id=dev_id,
        dev_name=dev_name,
        rule=rule,
        auto_enabled=auto_enabled,
        prev_sensor_level=dev_row.get("co2_level"),
        now_local=now_local,
        now_utc=now_utc,
        states_by_id=states_by_id,
        catalog=catalog,
        pair_entities=pair_entities,
        ha_tel=ha_tel,
        cur_on=bool(ha_tel["is_on"]) if ha_tel.get("is_on") is not None else bool(dev_row.get("is_on", False)),
        cur_speed=str(ha_tel.get("speed") or dev_row.get("speed") or "low"),
        cur_heater=bool(ha_tel["mini_heater"]) if ha_tel.get("mini_heater") is not None else bool(dev_row.get("mini_heater", False)),
        bound_active=ha_tel.get("bound"),
        prana_available=prana_available,
        lh_state=lh_state,
        weather_cfg=weather_cfg,
        outdoor_temp=outdoor_temp,
        eff_season=eff_season,
    )

    if bool(dev_row.get("vacation_mode", False)):
        return _handle_vacation_mode(run)

    win_info = resolve_effective_window(
        now_local,
        str(rule.get("window_start") or ""),
        str(rule.get("window_end") or ""),
        lh_state,
        now_utc=now_utc,
        manual_run=bool(rule.get("manual_run", False)),
    )
    if win_info.get("override_expired"):
        run.lh_state = {**lh_state, "window_override_mode": "", "window_override_until": None}
        store.upsert_lookahead_state(dev_id, run.lh_state)

    if not win_info.get("in_window"):
        return _handle_out_of_window(run)

    # Entering active window clears stale pending_window_off and past window-exit markers
    if (
        run.lh_state.get("pending_window_off")
        or run.lh_state.get("window_end_reached_at")
        or run.lh_state.get("window_exit_handled_at")
        or run.lh_state.get("window_exit_status")
        or (prana_available and run.lh_state.get("device_unavailable_since"))
    ):
        run.lh_state = {
            **run.lh_state,
            "pending_window_off": False,
            "window_end_reached_at": None,
            "window_exit_handled_at": None,
            "window_exit_status": "",
            "device_unavailable_since": None if prana_available else run.lh_state.get("device_unavailable_since"),
        }
        store.upsert_lookahead_state(dev_id, run.lh_state)

    if not pair_entities.get("co2_sensor"):
        store.upsert_device_state(
            dev_id,
            {"is_on": run.cur_on, "speed": run.cur_speed, "mini_heater": run.cur_heater, "co2_ppm": None, "co2_level": None},
        )
        return 1, 0, 0, 1

    if ha_tel.get("co2_ppm") is None and ha_tel.get("temperature") is None and not prana_available:
        since = run.lh_state.get("device_unavailable_since") or _to_iso_utc(now_utc)
        if not run.lh_state.get("device_unavailable_since"):
            store.upsert_lookahead_state(dev_id, {**run.lh_state, "device_unavailable_since": since})
        append_log("cron_ha_device_unavailable", {"device_id": dev_id, "device_unavailable_since": since}, level="warn")
        return 0, 0, 0, 0

    if not auto_enabled or not run.cur_on:
        return _handle_in_window_inactive(run)

    return _handle_active_predictive(run)


def run_cron_cycle(
    store: StateStore,
    gateway: DeviceGateway,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    devices = store.list_device_states()
    if not devices:
        return {"ok": True, "processed": 0, "changed": 0, "out_of_window": 0, "passive": 0}

    user_tz = store.get_tz()
    now_utc = now_utc or datetime.now(timezone.utc)
    now_local = now_utc.astimezone(user_tz)

    states_list = gateway.get_states()
    states_by_id = {str(st.get("entity_id")): st for st in states_list if st.get("entity_id")}
    weather_cfg = store.get_weather_config()
    outdoor_temp, _ = read_outdoor_temperature(
        states_by_id,
        str(weather_cfg.get("source") or "none"),
        str(weather_cfg.get("entity_id") or ""),
        weather_cfg.get("manual_temp_c"),
    )
    eff_season, _ = resolve_effective_season(store.get_season_config(), now_local)

    catalog: dict[str, Any] | None = None
    need_catalog = any(
        not ((d.get("entity_mapping") or {}).get("supply_fan") or (d.get("entity_mapping") or {}).get("extract_fan"))
        for d in devices
    )
    if need_catalog:
        try:
            catalog = gateway.list_available_devices()
        except Exception as exc:
            append_log("ha_registry_fetch_failed", {"error": str(exc)}, level="warn")
            catalog = {"prana_devices": [], "co2_devices": [], "areas": []}

    processed = 0
    changed = 0
    out_of_window = 0
    passive = 0
    for dev_row in devices:
        try:
            p, c, oow, sk_p = _process_cron_device(store, gateway, dev_row, now_local, now_utc, states_by_id, catalog, weather_cfg=weather_cfg, outdoor_temp=outdoor_temp, eff_season=eff_season)
            processed += p
            changed += c
            out_of_window += oow
            passive += sk_p
        except Exception as exc:
            append_log("cron_device_error", {"device_id": dev_row.get("device_id"), "error": str(exc)}, level="error")

    try:
        store.prune_expired_telemetry(now_utc)
    except Exception as exc:
        append_log("telemetry_prune_error", {"error": str(exc)}, level="warn")

    return {
        "ok": True,
        "processed": processed,
        "changed": changed,
        "out_of_window": out_of_window,
        "passive": passive,
        "ts": _to_iso_utc(now_utc),
    }
# BUILD_END: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/automation.py | log window_end_reached/window_exit_handled and recover missed out-of-window OFF via DB state
