# FILE_BUILD: bld-20261219T0050Z-c4d5e6f7 | src/automation.py
import math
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
    PASSIVE_OUT_OF_WINDOW_POLL_INTERVAL_SEC,
    TELEMETRY_TTL_DAYS,
)
from ha_client import DeviceGateway
from local_storage import (
    StateStore,
    append_log,
    device_row_to_ui_dict,
    resolve_effective_window,
)
from utils import compute_co2_level, parse_hhmm_minutes, parse_utc_dt

_PASSIVE_POLL_JITTER_SEC = 30
_SPEED_RANK = {
    "quiet": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "turbo": 4,
}


def _should_passive_poll_out_of_window(
    dev_row: dict[str, Any],
    now_utc: datetime,
) -> bool:
    last_dt = parse_utc_dt(dev_row.get("updated_at"))
    if last_dt is None:
        return True
    elapsed = (now_utc - last_dt).total_seconds()
    return elapsed >= max(60, PASSIVE_OUT_OF_WINDOW_POLL_INTERVAL_SEC - _PASSIVE_POLL_JITTER_SEC)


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
                "hold_until": (now_utc + timedelta(minutes=hold_mins)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "window_reset_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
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
) -> dict[str, Any]:
    dev_row = store.get_device_state(device_id)
    if dev_row is None:
        return {"ok": False, "error": "device_not_found"}

    dev_ui = device_row_to_ui_dict(dev_row)
    state = dict(dev_ui.get("state") or {})
    cur_on = bool(state.get("is_on", False))
    saved_speed = str(state.get("speed") or "").strip()
    cur_heater = bool(state.get("mini_heater", False))
    cur_defrost = bool(state.get("defrost", False))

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
    else:
        if manual or not cur_on or target_speed != saved_speed:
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
            {
                **patch,
                "last_command_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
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
    store: StateStore,
    dev_id: str,
    co2_val: float,
    now_utc: datetime,
    window_reset_at: Any,
    rule: dict[str, Any],
) -> tuple[float, float | None, float | None, int, bool, float | None, str]:
    slope_ppm_h: float | None = None
    r2: float | None = None
    n_pts = 0
    trend_valid = False
    predicted_co2: float | None = None
    eff_co2 = co2_val
    eval_co2 = co2_val

    if not rule.get("predictive_enabled", True):
        return eff_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, "predictive_disabled"

    pts = store.load_recent_co2_points(dev_id, int(rule["window_minutes"]), min_ts=window_reset_at)
    if not pts or (now_utc - pts[-1][0]).total_seconds() >= CO2_FRESHNESS_CUTOFF_SEC:
        pts.append((now_utc, co2_val))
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
    cur_on: bool,
    cur_speed: str,
    target_speed: str | None,
    lh_state: dict[str, Any],
    rule: dict[str, Any],
    now_utc: datetime,
    reason: str,
) -> tuple[str | None, datetime | None, bool, str]:
    hold_until_dt = parse_utc_dt(lh_state.get("hold_until"))
    new_hold_until = hold_until_dt
    hold_blocked = False
    is_manual_hold = str(lh_state.get("last_target_speed") or "").startswith("manual:")

    if cur_on and target_speed:
        cur_rank = _SPEED_RANK.get(cur_speed, 1)
        tgt_rank = _SPEED_RANK.get(target_speed, 1)
        if is_manual_hold and hold_until_dt is not None and now_utc < hold_until_dt:
            if tgt_rank != cur_rank:
                return cur_speed, new_hold_until, True, "manual_hold_blocked"
        elif tgt_rank > cur_rank:
            hold_mins = max(0, int(rule.get("min_hold_minutes", 0)))
            if hold_mins > 0:
                candidate_hold = now_utc + timedelta(minutes=hold_mins)
                if new_hold_until is None or candidate_hold > new_hold_until:
                    new_hold_until = candidate_hold
        elif tgt_rank < cur_rank and hold_until_dt is not None and now_utc < hold_until_dt:
            return cur_speed, new_hold_until, True, "hold_blocked"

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
        yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"], black_ppm=rule.get("black_ppm", CO2_BLACK_PPM), hysteresis_ppm=rule["hysteresis_ppm"],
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
    window_reset_at = lh_state.get("window_reset_at")
    eff_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, reason = _compute_predictive_trend(
        store, dev_id, co2_val, now_utc, window_reset_at, rule
    )

    prev_eff_level = _speed_to_level(cur_speed, rule) or fact_level
    eff_level = compute_co2_level(
        eff_co2, prev_level=prev_eff_level,
        yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"], black_ppm=rule.get("black_ppm", CO2_BLACK_PPM), hysteresis_ppm=rule["hysteresis_ppm"],
    )
    if trend_valid:
        reason = "predictive_boost" if eff_level != fact_level else "predictive_valid_same_level"

    would_target_speed = _target_speed_for_rule(eff_level, rule)
    target_speed, new_hold_until, hold_blocked, reason = _apply_hold_guard(
        cur_on, cur_speed, would_target_speed, lh_state, rule, now_utc, reason
    )

    hold_until_iso = new_hold_until.strftime("%Y-%m-%dT%H:%M:%SZ") if new_hold_until else None
    lh_payload = {
        **lh_state,
        "hold_until": hold_until_iso,
        "window_reset_at": window_reset_at,
        "last_predictive_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ") if trend_valid else lh_state.get("last_predictive_at"),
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


def _process_cron_device(
    store: StateStore,
    gateway: DeviceGateway,
    dev_row: dict[str, Any],
    now_local: datetime,
    now_utc: datetime,
    states_by_id: dict[str, dict[str, Any]],
    catalog: dict[str, Any] | None,
) -> tuple[int, int, int, int]:
    dev_id = str(dev_row.get("device_id") or "")
    if not dev_id:
        return 0, 0, 0, 0
    dev_name = str(dev_row.get("device_name") or dev_id)
    auto_enabled = True if dev_row.get("auto_co2") is None else bool(dev_row.get("auto_co2"))
    prev_sensor_level = dev_row.get("co2_level")

    pair_entities = gateway.resolve_pair_entities(
        dev_row.get("prana_ha_device_id") or "",
        dev_row.get("sensor_ha_device_id") or "",
        catalog=catalog,
        entity_mapping=dev_row.get("entity_mapping") or {},
    )
    ha_tel = gateway.read_pair_telemetry(pair_entities, states_by_id=states_by_id)
    cur_on = bool(ha_tel["is_on"]) if ha_tel.get("is_on") is not None else bool(dev_row.get("is_on", False))
    cur_speed = str(ha_tel.get("speed") or dev_row.get("speed") or "low")
    cur_heater = bool(ha_tel["mini_heater"]) if ha_tel.get("mini_heater") is not None else bool(dev_row.get("mini_heater", False))
    bound_active = ha_tel.get("bound")

    if bool(dev_row.get("vacation_mode", False)):
        ch = 0
        if cur_on:
            off_res = apply_prana_command(store, gateway, dev_id, is_on=False, catalog=catalog, bound_active=bound_active)
            if off_res.get("ok"):
                ch = 1
            append_log("vacation_forced_off", {"device_id": dev_id, "ok": bool(off_res.get("ok"))})
        if pair_entities.get("co2_sensor") and (
            ha_tel.get("co2_ppm") is not None or ha_tel.get("temperature") is not None or ha_tel.get("humidity") is not None
        ):
            co2_val = ha_tel.get("co2_ppm")
            rule_v = store.get_or_default_rule(dev_id, device_name=dev_name, ensure_row=False)
            fact_lvl = (
                compute_co2_level(co2_val, prev_level=prev_sensor_level, yellow_ppm=rule_v["yellow_ppm"], red_ppm=rule_v["red_ppm"], black_ppm=rule_v.get("black_ppm", CO2_BLACK_PPM), hysteresis_ppm=rule_v["hysteresis_ppm"])
                if co2_val is not None and co2_val > 0
                else prev_sensor_level
            )
            store.upsert_device_state(
                dev_id,
                {
                    "is_on": False if ch else cur_on,
                    "speed": cur_speed,
                    "mini_heater": False if ch else cur_heater,
                    "co2_ppm": co2_val,
                    "co2_level": fact_lvl,
                    "temperature": ha_tel.get("temperature"),
                    "humidity": ha_tel.get("humidity"),
                },
            )
            store.append_telemetry_point(
                dev_id,
                {
                    "device_name": dev_name,
                    "co2_ppm": co2_val,
                    "temperature_c": ha_tel.get("temperature"),
                    "humidity_pct": ha_tel.get("humidity"),
                    "target_speed": "",
                    "applied_speed": cur_speed,
                    "is_on": False if ch else cur_on,
                    "mini_heater": False if ch else cur_heater,
                    "defrost": bool(dev_row.get("defrost", False)),
                    "status": "vacation",
                },
                ttl_days=TELEMETRY_TTL_DAYS,
            )
        return 1, ch, 0, 0

    rule = store.get_or_default_rule(dev_id, device_name=dev_name, ensure_row=False)
    lh_state = store.get_lookahead_state(dev_id) or {}
    win_info = resolve_effective_window(
        now_local,
        str(rule.get("window_start") or ""),
        str(rule.get("window_end") or ""),
        lh_state,
        now_utc=now_utc,
    )
    if win_info.get("override_expired"):
        lh_state = {**lh_state, "window_override_mode": "", "window_override_until": None}
        store.upsert_lookahead_state(dev_id, lh_state)

    if not win_info.get("in_window"):
        min_hold_min = max(1, int(rule.get("min_hold_minutes") or 30))
        already_closed = str(lh_state.get("last_target_speed") or "") == "__OUT_OF_WINDOW__"
        in_close_grace = _in_window_close_grace(now_local, str(rule.get("window_end") or ""), min_hold_min)
        ch = 0
        if auto_enabled and cur_on and (not already_closed) and in_close_grace:
            off_res = apply_prana_command(store, gateway, dev_id, is_on=False, catalog=catalog, bound_active=bound_active)
            if off_res.get("ok"):
                ch = 1
            append_log("out_of_window_forced_off", {"device_id": dev_id, "ok": bool(off_res.get("ok"))})
        if lh_state.get("hold_until") is not None or lh_state.get("window_reset_at") is not None or not already_closed:
            store.upsert_lookahead_state(
                dev_id,
                {**lh_state, "hold_until": None, "window_reset_at": None, "last_target_speed": "__OUT_OF_WINDOW__"},
            )
        if pair_entities.get("co2_sensor") and (
            ha_tel.get("co2_ppm") is not None or ha_tel.get("temperature") is not None or ha_tel.get("humidity") is not None
        ):
            co2_val = ha_tel.get("co2_ppm")
            eff_on = False if ch == 1 else cur_on
            fact_lvl = (
                compute_co2_level(co2_val, prev_level=prev_sensor_level, yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"], black_ppm=rule.get("black_ppm", CO2_BLACK_PPM), hysteresis_ppm=rule["hysteresis_ppm"])
                if co2_val is not None and co2_val > 0
                else prev_sensor_level
            )
            store.upsert_device_state(
                dev_id,
                {
                    "is_on": eff_on,
                    "speed": cur_speed,
                    "mini_heater": False if ch == 1 else cur_heater,
                    "co2_ppm": co2_val,
                    "co2_level": fact_lvl,
                    "temperature": ha_tel.get("temperature"),
                    "humidity": ha_tel.get("humidity"),
                },
            )
            store.append_telemetry_point(
                dev_id,
                {
                    "device_name": dev_name,
                    "co2_ppm": co2_val,
                    "temperature_c": ha_tel.get("temperature"),
                    "humidity_pct": ha_tel.get("humidity"),
                    "target_speed": "",
                    "applied_speed": cur_speed,
                    "is_on": eff_on,
                    "mini_heater": False if ch == 1 else cur_heater,
                    "defrost": bool(dev_row.get("defrost", False)),
                    "status": "out_of_window_forced_off" if ch == 1 else ("out_of_window_on" if cur_on else "out_of_window_passive"),
                },
                ttl_days=TELEMETRY_TTL_DAYS,
            )
        return 1, ch, 1, 0

    co2_val = ha_tel.get("co2_ppm")
    if not pair_entities.get("co2_sensor"):
        store.upsert_device_state(
            dev_id,
            {"is_on": cur_on, "speed": cur_speed, "mini_heater": cur_heater, "co2_ppm": None, "co2_level": None},
        )
        return 1, 0, 0, 1

    if co2_val is None and ha_tel.get("temperature") is None and not ha_tel.get("prana_available"):
        append_log("cron_ha_device_unavailable", {"device_id": dev_id}, level="warn")
        return 0, 0, 0, 0

    if not auto_enabled or not cur_on:
        fact_lvl = (
            compute_co2_level(co2_val, prev_level=prev_sensor_level, yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"], black_ppm=rule.get("black_ppm", CO2_BLACK_PPM), hysteresis_ppm=rule["hysteresis_ppm"])
            if co2_val is not None and co2_val > 0
            else prev_sensor_level
        )
        store.upsert_device_state(
            dev_id,
            {
                "is_on": cur_on,
                "speed": cur_speed,
                "mini_heater": cur_heater,
                "co2_ppm": co2_val,
                "co2_level": fact_lvl,
                "temperature": ha_tel.get("temperature"),
                "humidity": ha_tel.get("humidity"),
            },
        )
        if auto_enabled and not cur_on:
            on_res = apply_prana_command(store, gateway, dev_id, is_on=True, speed="quiet", catalog=catalog, bound_active=bound_active)
            ok_on = bool(on_res.get("ok"))
            append_log("in_window_auto_on", {"device_id": dev_id, "speed": "quiet", "ok": ok_on}, level="info" if ok_on else "warn")
            if ok_on:
                store.append_telemetry_point(
                    dev_id,
                    {
                        "device_name": dev_name,
                        "co2_ppm": co2_val,
                        "temperature_c": ha_tel.get("temperature"),
                        "humidity_pct": ha_tel.get("humidity"),
                        "target_speed": "quiet",
                        "applied_speed": "quiet",
                        "is_on": True,
                        "mini_heater": cur_heater,
                        "defrost": False,
                        "status": "auto_on",
                    },
                    ttl_days=TELEMETRY_TTL_DAYS,
                )
                return 1, 1, 0, 0
        store.append_telemetry_point(
            dev_id,
            {
                "device_name": dev_name,
                "co2_ppm": co2_val,
                "temperature_c": ha_tel.get("temperature"),
                "humidity_pct": ha_tel.get("humidity"),
                "target_speed": "",
                "applied_speed": cur_speed,
                "is_on": cur_on,
                "mini_heater": cur_heater,
                "defrost": bool(dev_row.get("defrost", False)),
                "status": "manual" if cur_on else "manual_off",
            },
            ttl_days=TELEMETRY_TTL_DAYS,
        )
        return 1, 0, 0, 0

    pred_res = _evaluate_predictive_control(
        store=store,
        dev_id=dev_id,
        dev_name=dev_name,
        cur_co2=co2_val,
        prev_sensor_level=prev_sensor_level,
        cur_on=cur_on,
        cur_speed=cur_speed,
        auto_enabled=auto_enabled,
        rule=rule,
    )
    fact_lvl = pred_res.get("fact_level") or prev_sensor_level
    store.upsert_device_state(
        dev_id,
        {
            "is_on": cur_on,
            "speed": cur_speed,
            "mini_heater": cur_heater,
            "co2_ppm": co2_val,
            "co2_level": fact_lvl,
            "temperature": ha_tel.get("temperature"),
            "humidity": ha_tel.get("humidity"),
        },
    )

    if DEBUG_MODE:
        append_log(
            "predictive_control_eval",
            {
                "device_id": dev_id,
                "reason": pred_res.get("reason"),
                "co2_ppm": co2_val,
                "eff_co2": pred_res.get("eff_co2"),
                "eff_level": pred_res.get("eff_level"),
                "slope_ppm_h": pred_res.get("slope_ppm_h"),
                "r2": pred_res.get("r2"),
                "cur_speed": cur_speed,
                "target_speed": pred_res.get("target_speed"),
                "hold_blocked": pred_res.get("hold_blocked"),
            },
            level="debug",
        )

    changed = 0
    applied_speed = cur_speed
    target_speed = pred_res.get("target_speed")
    if target_speed and target_speed != cur_speed:
        res = apply_prana_command(store, gateway, dev_id, is_on=True, speed=target_speed, catalog=catalog, bound_active=bound_active)
        if res.get("ok"):
            changed = 1
            applied_speed = str(target_speed)
            lh_payload = dict(pred_res.get("lh_payload") or {})
            if not lh_payload.get("window_reset_at") or str(pred_res.get("reason") or "") != "insufficient_points":
                lh_payload["window_reset_at"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            store.upsert_lookahead_state(dev_id, lh_payload)
            append_log(
                "automation_decision_applied",
                {
                    "device_id": dev_id,
                    "reason": pred_res.get("reason"),
                    "co2_ppm": co2_val,
                    "from_speed": cur_speed,
                    "to_speed": applied_speed,
                },
            )

    status = "changed" if changed else ("hold_blocked" if pred_res.get("hold_blocked") else "ok")
    store.append_telemetry_point(
        dev_id,
        {
            "device_name": dev_name,
            "co2_ppm": co2_val,
            "temperature_c": ha_tel.get("temperature"),
            "humidity_pct": ha_tel.get("humidity"),
            "target_speed": target_speed or "",
            "applied_speed": applied_speed,
            "is_on": cur_on,
            "mini_heater": cur_heater,
            "defrost": bool(dev_row.get("defrost", False)),
            "status": status,
        },
        ttl_days=TELEMETRY_TTL_DAYS,
    )
    return 1, changed, 0, 0


def run_cron_cycle(
    store: StateStore,
    gateway: DeviceGateway,
) -> dict[str, Any]:
    devices = store.list_device_states()
    if not devices:
        return {"ok": True, "processed": 0, "changed": 0, "out_of_window": 0, "passive": 0}

    user_tz = store.get_tz()
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(user_tz)

    states_list = gateway.get_states()
    states_by_id = {str(st.get("entity_id")): st for st in states_list if st.get("entity_id")}

    catalog: dict[str, Any] | None = None
    # Fetch registry catalog only if any device has no complete entity_mapping yet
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
            p, c, oow, sk_p = _process_cron_device(store, gateway, dev_row, now_local, now_utc, states_by_id, catalog)
            processed += p
            changed += c
            out_of_window += oow
            passive += sk_p
        except Exception as exc:
            append_log("cron_device_error", {"device_id": dev_row.get("device_id"), "error": str(exc)}, level="error")

    try:
        store.prune_expired_telemetry(now_utc)
    except Exception:
        pass

    return {
        "ok": True,
        "processed": processed,
        "changed": changed,
        "out_of_window": out_of_window,
        "passive": passive,
        "ts": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
# BUILD_END: bld-20261219T0050Z-c4d5e6f7 | src/automation.py | support black_ppm zone and speed_black (turbo) in predictive control
