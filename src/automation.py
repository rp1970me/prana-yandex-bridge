# FILE_BUILD: bld-20261215T0710Z-7c3d9a12 | src/automation.py
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from config import (
    AUTO_SPEED_GREEN,
    AUTO_SPEED_RED,
    AUTO_SPEED_YELLOW,
    CO2_FRESHNESS_CUTOFF_SEC,
    CO2_SPIKE_DELTA_PPM,
    DEBUG_MODE,
    POWER_ON_STEP_DELAY_SEC,
    PRANA_EMAIL,
    PRANA_PASSWORD,
    PRESET_BUTTONS,
)
from sensors import compute_co2_level, poll_sensor_branch, send_prana_button_with_diag
from storage import (
    append_analytics_row,
    append_log,
    get_user_tz,
    list_all_user_configs,
    load_device_regulation_rule,
    load_lookahead_state,
    resolve_effective_window,
    load_recent_co2_points,
    normalize_hhmm,
    save_applied_state,
    save_lookahead_state,
    save_sensor_state,
)


PASSIVE_OUT_OF_WINDOW_POLL_INTERVAL_SEC = 600
_PASSIVE_POLL_JITTER_SEC = 30


def _should_passive_poll_out_of_window(
    dev: dict[str, Any],
    prev_sensor: dict[str, Any],
    now_utc: datetime,
) -> bool:
    last_dt = _parse_utc_dt(prev_sensor.get("updated_at") or dev.get("updated_at"))
    if last_dt is None:
        return True
    elapsed = (now_utc - last_dt).total_seconds()
    return elapsed >= max(60, PASSIVE_OUT_OF_WINDOW_POLL_INTERVAL_SEC - _PASSIVE_POLL_JITTER_SEC)


def _poll_out_of_window_tuya_sensor(
    user_id: str,
    email: str,
    password: str,
    dev: dict[str, Any],
    dev_name: str,
    rule: dict[str, Any],
    prev_sensor: dict[str, Any],
    state: dict[str, Any],
    cur_on: bool,
) -> None:
    dev_id = str(dev.get("id") or "")
    if not _should_passive_poll_out_of_window(dev, prev_sensor, datetime.now(timezone.utc)):
        return
    reading = poll_sensor_branch(dev, email, password)
    if not reading.get("ok"):
        append_log(
            user_id,
            "cron_sensor_poll_failed",
            {"device_id": dev_id, "source": "tuya", "mode": "out_of_window_passive"},
            level="warn",
        )
        return
    raw_co2 = reading.get("co2_ppm")
    fact_level = reading.get("co2_level")
    try:
        co2_num = float(raw_co2) if raw_co2 is not None and not isinstance(raw_co2, bool) else float("nan")
    except (TypeError, ValueError):
        co2_num = float("nan")
    if math.isfinite(co2_num) and co2_num > 0:
        fact_level = compute_co2_level(
            co2_num,
            prev_level=prev_sensor.get("co2_level"),
            yellow_ppm=rule["yellow_ppm"],
            red_ppm=rule["red_ppm"],
            hysteresis_ppm=rule["hysteresis_ppm"],
        )
    clean_reading = {
        "co2_ppm": raw_co2,
        "co2_level": fact_level,
        "temperature": reading.get("temperature"),
        "humidity": reading.get("humidity"),
    }
    save_sensor_state(user_id, dev_id, clean_reading, prev_sensor=None)
    append_analytics_row(user_id, {
        "device_id": dev_id,
        "device_name": dev_name,
        "co2_ppm": clean_reading.get("co2_ppm") if clean_reading.get("co2_ppm") is not None else "",
        "temperature_c": clean_reading.get("temperature") if clean_reading.get("temperature") is not None else "",
        "humidity_pct": clean_reading.get("humidity") if clean_reading.get("humidity") is not None else "",
        "target_speed": "",
        "applied_speed": str(state.get("speed") or ""),
        "is_on": cur_on,
        "mini_heater": bool(state.get("mini_heater", False)),
        "defrost": bool(state.get("defrost", False)),
        "status": "out_of_window_passive",
    })


def _send_buttons_batch(
    email: str,
    password: str,
    dev_id: str,
    buttons: list[int],
    step_delay: float = 0.05,
) -> tuple[bool, list[dict[str, Any]]]:
    ok = True
    steps: list[dict[str, Any]] = []
    total = len(buttons)
    for idx, btn in enumerate(buttons):
        btn_ok, diag = send_prana_button_with_diag(email, password, dev_id, btn)
        steps.append(diag)
        ok = btn_ok and ok
        if not ok:
            return False, steps
        if idx < total - 1 and step_delay > 0:
            time.sleep(step_delay)
    return ok, steps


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
    user_id: str,
    dev_id: str,
    device_name: str,
    target_speed: str,
) -> None:
    try:
        rule = load_device_regulation_rule(user_id, dev_id, device_name=device_name, ensure_row=False)
        hold_mins = max(1, int(rule.get("min_hold_minutes") or 30))
        lh_cur = load_lookahead_state(user_id, dev_id)
        now_utc = datetime.now(timezone.utc)
        save_lookahead_state(
            user_id,
            dev_id,
            {
                **lh_cur,
                "hold_until": (now_utc + timedelta(minutes=hold_mins)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "window_reset_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "last_target_speed": f"manual:{target_speed}",
            },
        )
    except Exception as exc:
        append_log(
            user_id,
            "prana_manual_hold_save_error",
            {"device_id": dev_id, "error": str(exc)},
            level="warn",
        )


def _execute_prana_button_sequence(
    eff_email: str,
    eff_password: str,
    dev_id: str,
    target_on: bool,
    target_speed: str,
    target_heater: bool,
    target_defrost: bool,
    cur_heater: bool,
    cur_defrost: bool,
    cur_on: bool,
    saved_speed: str,
    mini_heater: bool | None,
    manual: bool,
) -> tuple[bool, list[dict[str, Any]], bool]:
    between_groups_delay = min(0.2, max(0.0, float(POWER_ON_STEP_DELAY_SEC)))
    ok = True
    steps: list[dict[str, Any]] = []

    if not target_on:
        if cur_heater:
            btn_ok, diag = send_prana_button_with_diag(eff_email, eff_password, dev_id, 5)
            steps.append(diag)
            ok = btn_ok and ok
            if ok and between_groups_delay > 0:
                time.sleep(between_groups_delay)
        if ok:
            btn_ok, diag = send_prana_button_with_diag(eff_email, eff_password, dev_id, 10)
            steps.append(diag)
            ok = btn_ok and ok
        return ok, steps, False

    if manual or not cur_on or target_speed != saved_speed:
        target_btns = list(PRESET_BUTTONS.get(target_speed, PRESET_BUTTONS["quiet"]))
        batch_ok, batch_steps = _send_buttons_batch(eff_email, eff_password, dev_id, target_btns, step_delay=0.2)
        steps.extend(batch_steps)
        ok = batch_ok and ok
    if ok and ((manual and mini_heater is not None) or target_heater != cur_heater):
        if between_groups_delay > 0:
            time.sleep(between_groups_delay)
        btn_ok, diag = send_prana_button_with_diag(eff_email, eff_password, dev_id, 5)
        steps.append(diag)
        ok = btn_ok and ok
    if ok and target_defrost != cur_defrost:
        if between_groups_delay > 0:
            time.sleep(between_groups_delay)
        btn_ok, diag = send_prana_button_with_diag(eff_email, eff_password, dev_id, 22)
        steps.append(diag)
        ok = btn_ok and ok
    return ok, steps, target_heater


def _finalize_prana_command(
    user_id: str,
    dev_id: str,
    device_cfg: dict[str, Any],
    ok: bool,
    manual: bool,
    target_on: bool,
    target_speed: str,
    patch: dict[str, Any],
    cur_state: dict[str, Any],
    req_params: dict[str, Any],
    steps: list[dict[str, Any]],
) -> None:
    if ok:
        save_applied_state(user_id, dev_id, patch, mark_command=True)
        if manual and target_on and (req_params.get("speed") is not None or req_params.get("is_on") is True):
            _save_manual_hold_state(user_id, dev_id, str(device_cfg.get("name") or dev_id), target_speed)
        if DEBUG_MODE:
            append_log(user_id, "prana_command_trace", {"device_id": dev_id, "cur": cur_state, "req": req_params, "target": patch, "steps": steps}, level="debug")
        return

    offline_step = next(
        (s for s in reversed(steps) if isinstance(s, dict) and (s.get("offline_or_timeout") or s.get("status") == 0)),
        None,
    )
    if offline_step is not None:
        resp_obj = offline_step.get("resp")
        err_detail = offline_step.get("error") or (resp_obj.get("error") if isinstance(resp_obj, dict) else None)
        append_log(
            user_id,
            "prana_device_offline",
            {
                "device_id": dev_id,
                "device_name": str(device_cfg.get("name") or dev_id),
                "button": offline_step.get("button"),
                "status": offline_step.get("status"),
                "error": err_detail,
            },
            level="warn",
        )
    append_log(user_id, "prana_command_failed", {"device_id": dev_id, "cur": cur_state, "req": req_params, "patch": patch, "steps": steps}, level="error")


def apply_prana_command(
    user_id: str,
    email: str,
    password: str,
    device_cfg: dict[str, Any],
    *,
    is_on: bool | None = None,
    speed: str | None = None,
    mini_heater: bool | None = None,
    defrost: bool | None = None,
    manual: bool = False,
) -> dict[str, Any]:
    dev_id = str(device_cfg.get("id") or "")
    eff_email = str(email or PRANA_EMAIL).strip()
    eff_password = str(password or PRANA_PASSWORD)
    state = dict(device_cfg.get("state") or {})
    cur_on = bool(state.get("is_on", False))
    saved_speed = str(state.get("speed") or "").strip()
    cur_heater = bool(state.get("mini_heater", False))
    cur_defrost = bool(state.get("defrost", False))

    target_on, target_speed, target_heater, target_defrost = _resolve_command_targets(
        state, is_on, speed, mini_heater, defrost
    )

    if not eff_email or not eff_password:
        append_log(user_id, "prana_credentials_missing", {"device_id": dev_id}, level="warn")
        return {"ok": False, "state": state, "error": "prana_credentials_missing"}

    ok, steps, target_heater = _execute_prana_button_sequence(
        eff_email, eff_password, dev_id, target_on, target_speed,
        target_heater, target_defrost, cur_heater, cur_defrost,
        cur_on, saved_speed, mini_heater, manual,
    )
    patch = {"is_on": target_on, "speed": target_speed, "mini_heater": target_heater, "defrost": target_defrost}
    cur_state = {"is_on": cur_on, "speed": saved_speed or None, "mini_heater": cur_heater, "defrost": cur_defrost}
    req_params = {"is_on": is_on, "speed": speed, "mini_heater": mini_heater, "defrost": defrost}
    _finalize_prana_command(
        user_id, dev_id, device_cfg, ok, manual, target_on, target_speed,
        patch, cur_state, req_params, steps,
    )
    return {"ok": ok, "state": patch, "steps": steps}


_SPEED_RANK = {
    "quiet": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "turbo": 4,
}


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
    if sp == rule.get("speed_red"):
        return "red"
    if sp == rule.get("speed_yellow"):
        return "yellow"
    if sp == rule.get("speed_green"):
        return "green"
    return None


def _target_speed_for_rule(level: str | None, rule: dict[str, Any]) -> str | None:
    if level == "red":
        return str(rule.get("speed_red") or AUTO_SPEED_RED)
    if level == "yellow":
        return str(rule.get("speed_yellow") or AUTO_SPEED_YELLOW)
    if level == "green":
        return str(rule.get("speed_green") or AUTO_SPEED_GREEN)
    return None


def _parse_utc_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _compute_predictive_trend(
    user_id: str,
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

    pts = load_recent_co2_points(user_id, dev_id, int(rule["window_minutes"]), min_ts=window_reset_at)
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
    hold_until_dt = _parse_utc_dt(lh_state.get("hold_until"))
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
    user_id: str,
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
        rule = load_device_regulation_rule(user_id, dev_id, device_name=dev_name, ensure_row=True)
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
        yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"], hysteresis_ppm=rule["hysteresis_ppm"],
    )
    if not auto_enabled or not cur_on:
        return {
            "fact_level": fact_level, "eff_level": fact_level, "target_speed": None,
            "eff_co2": co2_val, "predicted_co2": None, "slope_ppm_h": None, "r2": None,
            "n_points": 0, "trend_valid": False, "hold_blocked": False,
            "reason": "device_off" if not cur_on else "auto_disabled", "rule": rule,
        }

    now_utc = datetime.now(timezone.utc)
    lh_state = load_lookahead_state(user_id, dev_id)
    window_reset_at = lh_state.get("window_reset_at")
    eff_co2, slope_ppm_h, r2, n_pts, trend_valid, predicted_co2, reason = _compute_predictive_trend(
        user_id, dev_id, co2_val, now_utc, window_reset_at, rule
    )

    prev_eff_level = _speed_to_level(cur_speed, rule) or fact_level
    eff_level = compute_co2_level(
        eff_co2, prev_level=prev_eff_level,
        yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"], hysteresis_ppm=rule["hysteresis_ppm"],
    )
    if trend_valid:
        reason = "predictive_boost" if eff_level != fact_level else "predictive_valid_same_level"

    would_target_speed = _target_speed_for_rule(eff_level, rule)
    target_speed, new_hold_until, hold_blocked, reason = _apply_hold_guard(
        cur_on, cur_speed, would_target_speed, lh_state, rule, now_utc, reason
    )

    hold_until_iso = new_hold_until.strftime("%Y-%m-%dT%H:%M:%SZ") if new_hold_until else None
    lh_payload = {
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
        for k in ("hold_until", "window_reset_at", "last_predictive_at", "last_target_speed", "last_eff_co2", "last_slope_ppm_h", "last_r2", "last_predicted_co2")
    )
    if lh_changed:
        save_lookahead_state(user_id, dev_id, lh_payload)

    return {
        "fact_level": fact_level, "eff_level": eff_level, "target_speed": target_speed,
        "would_target_speed": would_target_speed, "eff_co2": eff_co2, "predicted_co2": predicted_co2,
        "slope_ppm_h": slope_ppm_h, "r2": r2, "n_points": n_pts, "trend_valid": trend_valid,
        "hold_blocked": hold_blocked, "hold_until": hold_until_iso, "window_reset_at": window_reset_at,
        "reason": reason, "rule": rule, "lh_payload": lh_payload,
    }


def _hhmm_to_minutes(hhmm: str) -> int | None:
    norm = normalize_hhmm(hhmm)
    if not norm:
        return None
    hh, mm = norm.split(":")
    return int(hh) * 60 + int(mm)


def _in_window_close_grace(now_local: datetime, window_end: str, grace_minutes: int) -> bool:
    end_m = _hhmm_to_minutes(str(window_end or ""))
    if end_m is None or int(grace_minutes) <= 0:
        return False
    cur_m = now_local.hour * 60 + now_local.minute
    elapsed = (cur_m - end_m) % 1440
    return 0 <= elapsed < int(grace_minutes)


def _is_in_regulation_window(rule: dict[str, Any] | None, now_local: datetime) -> bool:
    if not isinstance(rule, dict):
        return True
    start_m = _hhmm_to_minutes(str(rule.get("window_start") or ""))
    end_m = _hhmm_to_minutes(str(rule.get("window_end") or ""))
    if start_m is None or end_m is None or start_m == end_m:
        return True
    cur_m = now_local.hour * 60 + now_local.minute
    if start_m < end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


def _handle_out_of_window_device(
    user_id: str,
    email: str,
    password: str,
    dev: dict[str, Any],
    rule: dict[str, Any],
    lh_state: dict[str, Any],
    now_local: datetime,
    auto_enabled: bool,
    cur_on: bool,
) -> int:
    dev_id = str(dev.get("id") or "")
    min_hold_min = max(1, int(rule.get("min_hold_minutes") or 30))
    already_closed = str(lh_state.get("last_target_speed") or "") == "__OUT_OF_WINDOW__"
    in_close_grace = _in_window_close_grace(now_local, str(rule.get("window_end") or ""), min_hold_min)
    changed_delta = 0
    if auto_enabled and cur_on and (not already_closed) and in_close_grace and email and password:
        off_res = apply_prana_command(user_id, email, password, dev, is_on=False)
        if off_res.get("ok"):
            changed_delta = 1
        append_log(
            user_id,
            "out_of_window_forced_off",
            {
                "device_id": dev_id,
                "window_start": rule.get("window_start"),
                "window_end": rule.get("window_end"),
                "min_hold_minutes": min_hold_min,
                "ok": bool(off_res.get("ok")),
            },
        )
    if lh_state.get("hold_until") is not None or lh_state.get("window_reset_at") is not None or not already_closed:
        save_lookahead_state(
            user_id,
            dev_id,
            {**lh_state, "hold_until": None, "window_reset_at": None, "last_target_speed": "__OUT_OF_WINDOW__"},
        )
    return changed_delta


def _handle_passive_or_auto_on_device(
    user_id: str,
    email: str,
    password: str,
    dev: dict[str, Any],
    dev_name: str,
    rule: dict[str, Any],
    reading: dict[str, Any],
    prev_sensor: dict[str, Any],
    state: dict[str, Any],
    auto_enabled: bool,
    cur_on: bool,
) -> tuple[int, int]:
    dev_id = str(dev.get("id") or "")
    raw_co2 = reading.get("co2_ppm")
    fact_level = reading.get("co2_level")
    try:
        co2_num = float(raw_co2) if raw_co2 is not None and not isinstance(raw_co2, bool) else float("nan")
    except (TypeError, ValueError):
        co2_num = float("nan")
    if math.isfinite(co2_num) and co2_num > 0:
        fact_level = compute_co2_level(
            co2_num, prev_level=prev_sensor.get("co2_level"),
            yellow_ppm=rule["yellow_ppm"], red_ppm=rule["red_ppm"], hysteresis_ppm=rule["hysteresis_ppm"],
        )
    clean_reading = {
        "co2_ppm": raw_co2,
        "co2_level": fact_level,
        "temperature": reading.get("temperature"),
        "humidity": reading.get("humidity"),
    }
    save_sensor_state(user_id, dev_id, clean_reading, prev_sensor=prev_sensor)
    if auto_enabled and (not cur_on) and email and password:
        on_res = apply_prana_command(user_id, email, password, dev, is_on=True, speed="quiet")
        ok_on = bool(on_res.get("ok"))
        append_log(
            user_id,
            "in_window_auto_on",
            {"device_id": dev_id, "speed": "quiet", "window_start": rule.get("window_start"), "window_end": rule.get("window_end"), "ok": ok_on},
            level="info" if ok_on else "warn",
        )
        if ok_on:
            append_analytics_row(user_id, {
                "device_id": dev_id,
                "device_name": dev_name,
                "co2_ppm": clean_reading.get("co2_ppm") if clean_reading.get("co2_ppm") is not None else "",
                "temperature_c": clean_reading.get("temperature") if clean_reading.get("temperature") is not None else "",
                "humidity_pct": clean_reading.get("humidity") if clean_reading.get("humidity") is not None else "",
                "target_speed": "quiet",
                "applied_speed": "quiet",
                "is_on": True,
                "mini_heater": bool(state.get("mini_heater", False)),
                "defrost": bool(state.get("defrost", False)),
                "status": "auto_on",
            })
            return 1, 0
    return 0, 1


def _log_predictive_eval_debug(
    user_id: str,
    dev_id: str,
    cur_on: bool,
    cur_speed: str,
    clean_reading: dict[str, Any],
    pred_res: dict[str, Any],
) -> None:
    if not DEBUG_MODE:
        return
    append_log(user_id, "cron_sensor_polled", {"device_id": dev_id, **clean_reading}, level="debug")
    if not (cur_on and clean_reading.get("co2_ppm") is not None):
        return
    rule_cfg = pred_res.get("rule") if isinstance(pred_res.get("rule"), dict) else {}
    append_log(
        user_id,
        "predictive_control_eval",
        {
            "device_id": dev_id, "reason": pred_res.get("reason"), "co2_ppm": clean_reading.get("co2_ppm"),
            "fact_level": pred_res.get("fact_level"),
            "eff_co2": round(pred_res["eff_co2"], 2) if pred_res.get("eff_co2") is not None else None,
            "eff_level": pred_res.get("eff_level"),
            "predicted_co2": round(pred_res["predicted_co2"], 2) if pred_res.get("predicted_co2") is not None else None,
            "slope_ppm_h": round(pred_res["slope_ppm_h"], 2) if pred_res.get("slope_ppm_h") is not None else None,
            "r2": round(pred_res["r2"], 4) if pred_res.get("r2") is not None else None,
            "n_points": pred_res.get("n_points"), "cur_speed": cur_speed, "target_speed": pred_res.get("target_speed"),
            "hold_blocked": pred_res.get("hold_blocked"), "hold_until": pred_res.get("hold_until"),
            "window_reset_at": pred_res.get("window_reset_at"), "window_minutes": rule_cfg.get("window_minutes"),
            "look_ahead_minutes": rule_cfg.get("look_ahead_minutes"), "red_ppm": rule_cfg.get("red_ppm"),
        },
        level="debug",
    )


def _apply_cron_speed_change(
    user_id: str,
    email: str,
    password: str,
    dev: dict[str, Any],
    dev_id: str,
    cur_speed: str,
    clean_reading: dict[str, Any],
    pred_res: dict[str, Any],
) -> tuple[int, str]:
    target_speed = pred_res.get("target_speed")
    if not (target_speed and target_speed != cur_speed and email and password):
        return 0, cur_speed
    res = apply_prana_command(user_id, email, password, dev, is_on=True, speed=target_speed)
    if not res.get("ok"):
        return 0, cur_speed
    lh_payload = dict(pred_res.get("lh_payload") or {})
    reset_ts = lh_payload.get("window_reset_at")
    if not reset_ts or str(pred_res.get("reason") or "") != "insufficient_points":
        reset_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lh_payload["window_reset_at"] = reset_ts
    save_lookahead_state(user_id, dev_id, lh_payload)
    append_log(
        user_id,
        "automation_decision_applied",
        {
            "device_id": dev_id, "reason": pred_res.get("reason"), "co2_ppm": clean_reading.get("co2_ppm"),
            "eff_co2": round(pred_res["eff_co2"], 2) if pred_res.get("eff_co2") is not None else None,
            "predicted_co2": round(pred_res["predicted_co2"], 2) if pred_res.get("predicted_co2") is not None else None,
            "slope_ppm_h": round(pred_res["slope_ppm_h"], 2) if pred_res.get("slope_ppm_h") is not None else None,
            "r2": round(pred_res["r2"], 4) if pred_res.get("r2") is not None else None,
            "co2_level": pred_res.get("eff_level") or clean_reading.get("co2_level"),
            "from_speed": cur_speed, "to_speed": target_speed,
            "window_reset_at": reset_ts, "hold_until": pred_res.get("hold_until"),
        },
    )
    return 1, str(target_speed)


def _process_cron_device(
    user_id: str,
    email: str,
    password: str,
    dev: dict[str, Any],
    now_local: datetime,
) -> tuple[int, int, int, int]:
    dev_id = str(dev.get("id") or "")
    if not dev_id:
        return 0, 0, 0, 0
    dev_name = str(dev.get("name") or dev_id)
    source = str(dev.get("co2_source") or "none").lower()
    state = dict(dev.get("state") or {})
    auto_enabled = bool(dev.get("auto_co2", True))
    cur_on = bool(state.get("is_on", False))
    cur_speed = str(state.get("speed") or "low")
    prev_sensor = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}

    if bool(dev.get("vacation_mode", False)):
        ch = 0
        if cur_on and email and password:
            off_res = apply_prana_command(user_id, email, password, dev, is_on=False)
            if off_res.get("ok"):
                ch = 1
            append_log(user_id, "vacation_forced_off", {"device_id": dev_id, "ok": bool(off_res.get("ok"))})
        return 1, ch, 0, 0

    rule = load_device_regulation_rule(user_id, dev_id, device_name=dev_name, ensure_row=False)
    lh_state = load_lookahead_state(user_id, dev_id)
    win_info = resolve_effective_window(
        now_local, str(rule.get("window_start") or ""), str(rule.get("window_end") or ""),
        lh_state, now_utc=datetime.now(timezone.utc),
    )
    if win_info.get("override_expired"):
        lh_state = {**lh_state, "window_override_mode": None, "window_override_until": None}
        save_lookahead_state(user_id, dev_id, lh_state)

    if not win_info.get("in_window"):
        ch = _handle_out_of_window_device(user_id, email, password, dev, rule, lh_state, now_local, auto_enabled, cur_on)
        if source == "tuya" and ch == 0:
            _poll_out_of_window_tuya_sensor(user_id, email, password, dev, dev_name, rule, prev_sensor, state, cur_on)
        return 1, ch, 1, 0

    if source == "none":
        save_sensor_state(user_id, dev_id, {"co2_ppm": None, "co2_level": None, "temperature": None, "humidity": None}, prev_sensor=prev_sensor)
        return 1, 0, 0, 1

    reading = poll_sensor_branch(dev, email, password)
    if not reading.get("ok"):
        append_log(user_id, "cron_sensor_poll_failed", {"device_id": dev_id, "source": source}, level="warn")
        return 0, 0, 0, 0

    if not auto_enabled or not cur_on:
        ch, sk_p = _handle_passive_or_auto_on_device(
            user_id, email, password, dev, dev_name, rule, reading, prev_sensor, state, auto_enabled, cur_on
        )
        return 1, ch, 0, sk_p

    pred_res = _evaluate_predictive_control(
        user_id=user_id, dev_id=dev_id, dev_name=dev_name,
        cur_co2=reading.get("co2_ppm"), prev_sensor_level=prev_sensor.get("co2_level"),
        cur_on=cur_on, cur_speed=cur_speed, auto_enabled=auto_enabled, rule=rule,
    )
    clean_reading = {
        "co2_ppm": reading.get("co2_ppm"),
        "co2_level": pred_res["fact_level"] if pred_res["fact_level"] is not None else reading.get("co2_level"),
        "temperature": reading.get("temperature"),
        "humidity": reading.get("humidity"),
    }
    save_sensor_state(user_id, dev_id, clean_reading, prev_sensor=prev_sensor)
    _log_predictive_eval_debug(user_id, dev_id, cur_on, cur_speed, clean_reading, pred_res)

    if pred_res.get("hold_blocked"):
        append_log(
            user_id,
            "predictive_hold_blocked",
            {
                "device_id": dev_id, "co2_ppm": clean_reading.get("co2_ppm"),
                "eff_co2": round(pred_res["eff_co2"], 2) if pred_res.get("eff_co2") is not None else None,
                "cur_speed": cur_speed, "would_target_speed": pred_res.get("would_target_speed"),
                "hold_until": pred_res.get("hold_until"),
            },
        )

    changed_delta, applied_speed = _apply_cron_speed_change(
        user_id, email, password, dev, dev_id, cur_speed, clean_reading, pred_res
    )
    append_analytics_row(user_id, {
        "device_id": dev_id, "device_name": dev_name,
        "co2_ppm": clean_reading.get("co2_ppm") if clean_reading.get("co2_ppm") is not None else "",
        "temperature_c": clean_reading.get("temperature") if clean_reading.get("temperature") is not None else "",
        "humidity_pct": clean_reading.get("humidity") if clean_reading.get("humidity") is not None else "",
        "target_speed": pred_res.get("target_speed") or "", "applied_speed": applied_speed, "is_on": cur_on,
        "mini_heater": bool(state.get("mini_heater", False)), "defrost": bool(state.get("defrost", False)), "status": "ok",
    })
    return 1, changed_delta, 0, 0


def run_cron_automation() -> dict[str, Any]:
    if DEBUG_MODE:
        append_log("system", "cron_branch_entered", {}, level="debug")

    processed = 0
    changed = 0
    skipped_window = 0
    skipped_points = 0

    for user_id, cfg in list_all_user_configs():
        now_local = datetime.now(get_user_tz(user_id))
        email = str(cfg.get("email") or PRANA_EMAIL).strip()
        password = str(cfg.get("password") or PRANA_PASSWORD)

        for dev in cfg.get("devices", []):
            if not isinstance(dev, dict):
                continue
            p_d, c_d, sw_d, sp_d = _process_cron_device(user_id, email, password, dev, now_local)
            processed += p_d
            changed += c_d
            skipped_window += sw_d
            skipped_points += sp_d

    return {
        "status": "ok",
        "processed": processed,
        "changed": changed,
        "skipped_window": skipped_window,
        "skipped_points": skipped_points,
    }
# BUILD_END: bld-20261215T0710Z-7c3d9a12 | src/automation.py | use CO2 smoothing/freshness constants from config and narrow exception type
