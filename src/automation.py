# automation.py | FILE_BUILD: bld-20261202T1706Z-3c4d5e6f
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from config import (
    CO2_HYSTERESIS_PPM,
    CO2_RED_PPM,
    CO2_YELLOW_PPM,
    PRANA_BTN_MINI_HEATER,
    PRANA_BTN_POWER,
    SPEED_TO_BUTTONS,
    TZ,
)
from sensors import (
    fetch_prana_telemetry,
    fetch_tuya_co2,
    prana_login,
    send_prana_buttons,
)
from storage import (
    append_log,
    classify_co2_level,
    insert_telemetry_point,
    list_all_users,
    load_user_devices,
    save_user_device,
    target_speed_for_level,
    ydb_exec,
    ydb_query,
)

LOOKAHEAD_TABLE = "co2_lookahead_state"
TELEMETRY_TABLE = "telemetry_points"

DEFAULT_LOOKAHEAD_CONFIG = {
    "enabled": True,
    "interval_start": 21 * 60,           # 21:00 (1260 мин)
    "interval_end": 1 * 60,              # 01:00 (60 мин)
    "lookahead_minutes": 60,             # 1 час опережения
    "trend_window_minutes": 30,          # окно оценки тренда (30 мин)
    "min_slope_ppm_per_hour": 60.0,      # порог скорости роста (ppm/ч)
}

TREND_MIN_POINTS = 10
TREND_MIN_SPAN_SEC = 600.0


def _minutes_since_midnight(dt: datetime) -> int:
    local_dt = dt.astimezone(TZ) if TZ else dt
    return local_dt.hour * 60 + local_dt.minute


def _is_interval_active(minutes_now: int, interval_start: int, interval_end: int) -> bool:
    if interval_start == interval_end:
        return True
    if interval_start < interval_end:
        return interval_start <= minutes_now < interval_end
    return minutes_now >= interval_start or minutes_now < interval_end


def _estimate_slope_per_hour(points: list[tuple[datetime, float]]) -> float:
    if len(points) < TREND_MIN_POINTS:
        return 0.0
    span_sec = (points[-1][0] - points[0][0]).total_seconds()
    if span_sec < TREND_MIN_SPAN_SEC:
        return 0.0

    t0 = points[0][0]
    xs_hours = [(ts - t0).total_seconds() / 3600.0 for ts, _ in points]
    ys = [val for _, val in points]

    mean_x = sum(xs_hours) / len(xs_hours)
    mean_y = sum(ys) / len(ys)
    denom = sum((x - mean_x) ** 2 for x in xs_hours)
    if denom <= 1e-9:
        return 0.0

    numer = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs_hours, ys))
    return numer / denom


def _parse_utc_ts(ts_val: Any) -> datetime | None:
    if ts_val is None:
        return None
    if isinstance(ts_val, datetime):
        dt_item = ts_val if ts_val.tzinfo else ts_val.replace(tzinfo=timezone.utc)
        return dt_item.astimezone(timezone.utc)
    try:
        dt_item = datetime.fromisoformat(str(ts_val))
        if dt_item.tzinfo is None:
            dt_item = dt_item.replace(tzinfo=timezone.utc)
        return dt_item.astimezone(timezone.utc)
    except Exception:
        return None


def _load_lookahead_state_ydb(
    ydb_query_fn: Callable[[str, dict[str, Any]], list[dict[str, Any]]],
    user_id: str,
    device_id: str,
) -> dict[str, Any]:
    yql = f"""
    DECLARE $user_id AS Utf8;
    DECLARE $device_id AS Utf8;
    SELECT
        enabled,
        interval_start,
        interval_end,
        lookahead_minutes,
        trend_window_minutes,
        min_slope_ppm_per_hour,
        window_active,
        preempted_active
    FROM `{LOOKAHEAD_TABLE}`
    WHERE user_id = $user_id AND device_id = $device_id;
    """
    rows = ydb_query_fn(yql, {"$user_id": user_id, "$device_id": device_id})
    merged = dict(DEFAULT_LOOKAHEAD_CONFIG)
    merged["window_active"] = False
    merged["preempted_active"] = False
    if rows:
        for k, v in rows[0].items():
            if v is not None:
                merged[k] = v
    return merged


def _load_recent_co2_points_ydb(
    ydb_query_fn: Callable[[str, dict[str, Any]], list[dict[str, Any]]],
    user_id: str,
    device_id: str,
    now_dt: datetime,
    window_minutes: int,
) -> list[tuple[datetime, float]]:
    since_dt = now_dt - timedelta(minutes=max(1, int(window_minutes)))
    yql = f"""
    DECLARE $user_id AS Utf8;
    DECLARE $device_id AS Utf8;
    DECLARE $since_ts AS Timestamp;
    SELECT ts, co2_ppm
    FROM `{TELEMETRY_TABLE}`
    WHERE user_id = $user_id
      AND device_id = $device_id
      AND ts >= $since_ts
      AND co2_ppm IS NOT NULL
    ORDER BY ts ASC;
    """
    rows = ydb_query_fn(
        yql,
        {
            "$user_id": user_id,
            "$device_id": device_id,
            "$since_ts": since_dt,
        },
    )
    points: list[tuple[datetime, float]] = []
    for r in rows:
        dt_item = _parse_utc_ts(r.get("ts"))
        co2_val = r.get("co2_ppm")
        if dt_item is not None and co2_val is not None:
            points.append((dt_item, float(co2_val)))
    return points


def _save_lookahead_state_ydb(
    ydb_exec_fn: Callable[[str, dict[str, Any]], Any],
    user_id: str,
    device_id: str,
    cfg: dict[str, Any],
    window_active: bool,
    preempted_active: bool,
    slope_per_hour: float,
    projected_co2: float | None,
    now_dt: datetime,
) -> None:
    yql = f"""
    DECLARE $user_id AS Utf8;
    DECLARE $device_id AS Utf8;
    DECLARE $enabled AS Bool;
    DECLARE $interval_start AS Int32;
    DECLARE $interval_end AS Int32;
    DECLARE $lookahead_minutes AS Int32;
    DECLARE $trend_window_minutes AS Int32;
    DECLARE $min_slope_ppm_per_hour AS Double;
    DECLARE $window_active AS Bool;
    DECLARE $preempted_active AS Bool;
    DECLARE $last_slope_ppm_per_hour AS Double;
    DECLARE $last_projected_co2 AS Double?;
    DECLARE $last_evaluated_at AS Timestamp;
    DECLARE $updated_at AS Timestamp;

    UPSERT INTO `{LOOKAHEAD_TABLE}` (
        user_id,
        device_id,
        enabled,
        interval_start,
        interval_end,
        lookahead_minutes,
        trend_window_minutes,
        min_slope_ppm_per_hour,
        window_active,
        preempted_active,
        last_slope_ppm_per_hour,
        last_projected_co2,
        last_evaluated_at,
        updated_at
    ) VALUES (
        $user_id,
        $device_id,
        $enabled,
        $interval_start,
        $interval_end,
        $lookahead_minutes,
        $trend_window_minutes,
        $min_slope_ppm_per_hour,
        $window_active,
        $preempted_active,
        $last_slope_ppm_per_hour,
        $last_projected_co2,
        $last_evaluated_at,
        $updated_at
    );
    """
    ydb_exec_fn(
        yql,
        {
            "$user_id": user_id,
            "$device_id": device_id,
            "$enabled": bool(cfg["enabled"]),
            "$interval_start": int(cfg["interval_start"]),
            "$interval_end": int(cfg["interval_end"]),
            "$lookahead_minutes": int(cfg["lookahead_minutes"]),
            "$trend_window_minutes": int(cfg["trend_window_minutes"]),
            "$min_slope_ppm_per_hour": float(cfg["min_slope_ppm_per_hour"]),
            "$window_active": bool(window_active),
            "$preempted_active": bool(preempted_active),
            "$last_slope_ppm_per_hour": float(slope_per_hour),
            "$last_projected_co2": float(projected_co2) if projected_co2 is not None else None,
            "$last_evaluated_at": now_dt,
            "$updated_at": now_dt,
        },
    )


def apply_prana_command(
    prana_token: str,
    device_cfg: dict[str, Any],
    action: str,
    value: Any = None,
) -> bool:
    device_id = str(device_cfg.get("device_id") or "")
    state = device_cfg.setdefault("state", {})
    now_iso = datetime.now(timezone.utc).isoformat()

    if action == "on_off":
        target_on = bool(value)
        current_on = bool(state.get("is_on", False))
        if target_on == current_on:
            return True
        if not target_on:
            ok = send_prana_buttons(prana_token, device_id, [PRANA_BTN_POWER])
            if ok:
                state["is_on"] = False
                state["mini_heater"] = False
                state["last_command_at"] = now_iso
                state["updated_at"] = now_iso
            return ok
        target_speed = str(state.get("speed") or "low")
        buttons = SPEED_TO_BUTTONS.get(target_speed, SPEED_TO_BUTTONS["low"])
        ok = send_prana_buttons(prana_token, device_id, buttons)
        if ok:
            state["is_on"] = True
            state["speed"] = target_speed
            state["last_command_at"] = now_iso
            state["updated_at"] = now_iso
        return ok

    if action == "speed":
        target_speed = str(value or "low")
        buttons = SPEED_TO_BUTTONS.get(target_speed)
        if not buttons:
            return False
        ok = send_prana_buttons(prana_token, device_id, buttons)
        if ok:
            state["is_on"] = True
            state["speed"] = target_speed
            state["mini_heater"] = False
            state["last_command_at"] = now_iso
            state["updated_at"] = now_iso
        return ok

    if action == "mini_heater":
        target_heat = bool(value)
        current_heat = bool(state.get("mini_heater", False))
        if target_heat == current_heat:
            return True
        ok = send_prana_buttons(prana_token, device_id, [PRANA_BTN_MINI_HEATER])
        if ok:
            state["mini_heater"] = target_heat
            state["last_command_at"] = now_iso
            state["updated_at"] = now_iso
        return ok

    return False


def evaluate_and_apply_co2_automation(
    user_id: str,
    device_cfg: dict[str, Any],
    send_speed_fn: Callable[[dict[str, Any], str], bool],
    ydb_query_fn: Callable[[str, dict[str, Any]], list[dict[str, Any]]] = ydb_query,
    ydb_exec_fn: Callable[[str, dict[str, Any]], Any] = ydb_exec,
    now_dt: datetime | None = None,
) -> bool:
    state = device_cfg.setdefault("state", {})
    if not state.get("is_on"):
        return False

    co2_ppm = state.get("co2_ppm")
    if co2_ppm is None:
        return False

    dt = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    device_id = str(device_cfg.get("device_id") or "")
    device_name = str(device_cfg.get("name") or device_id).strip()
    co2_source = str(device_cfg.get("co2_source") or "none")
    prev_level = state.get("co2_level")
    val = float(co2_ppm)

    y_thr = float(CO2_YELLOW_PPM)
    r_thr = float(CO2_RED_PPM)
    hyst = max(0.0, float(CO2_HYSTERESIS_PPM))

    look_cfg = _load_lookahead_state_ydb(ydb_query_fn, user_id=user_id, device_id=device_id)
    interval_start = int(look_cfg["interval_start"])
    interval_end = int(look_cfg["interval_end"])
    window_active = _is_interval_active(_minutes_since_midnight(dt), interval_start, interval_end)

    points = _load_recent_co2_points_ydb(
        ydb_query_fn=ydb_query_fn,
        user_id=user_id,
        device_id=device_id,
        now_dt=dt,
        window_minutes=int(look_cfg["trend_window_minutes"]),
    )
    slope_per_hour = _estimate_slope_per_hour(points)
    horizon_hours = float(look_cfg["lookahead_minutes"]) / 60.0
    projected_co2 = val + slope_per_hour * horizon_hours
    min_slope = float(look_cfg["min_slope_ppm_per_hour"])

    base_level = classify_co2_level(val, prev_level=prev_level)
    level = base_level
    preempted_active = bool(look_cfg.get("preempted_active"))

    if bool(look_cfg["enabled"]) and window_active:
        if val >= r_thr or projected_co2 >= r_thr:
            level = "red"
            preempted_active = base_level != "red"
        elif slope_per_hour >= min_slope and projected_co2 >= y_thr:
            if base_level == "green":
                level = "yellow"
                preempted_active = True
        elif preempted_active and val >= (y_thr - hyst):
            level = "yellow"
        elif val < (y_thr - hyst):
            preempted_active = False
    elif val < (y_thr - hyst):
        preempted_active = False

    _save_lookahead_state_ydb(
        ydb_exec_fn=ydb_exec_fn,
        user_id=user_id,
        device_id=device_id,
        cfg=look_cfg,
        window_active=window_active,
        preempted_active=preempted_active,
        slope_per_hour=round(slope_per_hour, 2),
        projected_co2=round(projected_co2, 2),
        now_dt=dt,
    )

    state["co2_level"] = level
    current_speed = state.get("speed")
    custom_map = device_cfg.get("speed_by_level")
    if isinstance(custom_map, dict) and custom_map.get(level):
        target_speed = str(custom_map[level])
    else:
        target_speed = target_speed_for_level(level)

    if not target_speed or current_speed == target_speed:
        return False

    append_log(
        user_id=user_id,
        event="automation_decision",
        details={
            "device_id": device_id,
            "device_name": device_name,
            "co2_source": co2_source,
            "co2_ppm": val,
            "co2_level": level,
            "interval_start": interval_start,
            "interval_end": interval_end,
            "window_active": window_active,
            "preempted_active": preempted_active,
            "slope_per_hour": round(slope_per_hour, 2),
            "projected_co2_lookahead": round(projected_co2, 2),
            "lookahead_minutes": int(look_cfg["lookahead_minutes"]),
            "from_speed": current_speed,
            "to_speed": target_speed,
            "decision": "change_speed",
        },
        level="info",
    )

    ok = bool(send_speed_fn(device_cfg, target_speed))
    if ok:
        state["speed"] = target_speed
        state["mini_heater"] = False
        state["updated_at"] = dt.isoformat()
        append_log(
            user_id=user_id,
            event="automation_executed",
            details={
                "device_id": device_id,
                "device_name": device_name,
                "co2_ppm": val,
                "co2_level": level,
                "preempted_active": preempted_active,
                "speed": target_speed,
            },
            level="info",
        )
    return ok


def run_cron_automation() -> dict[str, Any]:
    users = list_all_users()
    processed_devices = 0
    changed_devices = 0

    for u in users:
        user_id = str(u.get("user_id") or "")
        username = str(u.get("prana_username") or "")
        password = str(u.get("prana_password") or "")
        if not user_id or not username or not password:
            continue

        devices = load_user_devices(user_id)
        if not devices:
            continue

        prana_token: str | None = None
        for dev_id, dev_cfg in devices.items():
            if not dev_cfg.get("auto_co2"):
                continue

            state = dev_cfg.setdefault("state", {})
            co2_source = str(dev_cfg.get("co2_source") or "none")
            now_dt = datetime.now(timezone.utc)

            if prana_token is None:
                prana_token = prana_login(username, password)
            if not prana_token:
                break

            telem = fetch_prana_telemetry(prana_token, dev_id)
            if telem:
                state["is_on"] = bool(telem.get("is_on", state.get("is_on", False)))
                if telem.get("speed"):
                    state["speed"] = telem["speed"]
                if telem.get("mini_heater") is not None:
                    state["mini_heater"] = bool(telem["mini_heater"])
                if telem.get("temperature") is not None:
                    state["temperature"] = telem["temperature"]
                if telem.get("humidity") is not None:
                    state["humidity"] = telem["humidity"]

            co2_val: float | None = None
            if co2_source == "tuya" and dev_cfg.get("tuya_device_id"):
                co2_val = fetch_tuya_co2(str(dev_cfg["tuya_device_id"]))
            elif co2_source == "prana" and telem and telem.get("co2_ppm") is not None:
                co2_val = float(telem["co2_ppm"])

            if co2_val is not None:
                state["co2_ppm"] = co2_val

            insert_telemetry_point(
                user_id=user_id,
                device_id=dev_id,
                co2_ppm=state.get("co2_ppm"),
                temperature=state.get("temperature"),
                humidity=state.get("humidity"),
                speed=state.get("speed"),
                is_on=state.get("is_on"),
                source="cron",
                ts_dt=now_dt,
            )

            processed_devices += 1
            changed = evaluate_and_apply_co2_automation(
                user_id=user_id,
                device_cfg=dev_cfg,
                send_speed_fn=lambda cfg, spd, tok=prana_token: apply_prana_command(tok, cfg, "speed", spd),
                now_dt=now_dt,
            )
            if changed:
                changed_devices += 1

            save_user_device(user_id, dev_cfg)

    return {
        "status": "ok",
        "processed_devices": processed_devices,
        "changed_devices": changed_devices,
    }
# BUILD_END: bld-20261202T1706Z-3c4d5e6f | automation.py: lookahead interval_start/end, removed defrost
