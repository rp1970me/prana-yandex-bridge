# FILE_BUILD: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/validator.py
import math
from typing import Any

from config import CRON_INTERVAL_SEC
from ha_client import DeviceGateway
from local_storage import StateStore
from utils import parse_hhmm_tuple, safe_float, safe_int


def validate_room_settings(
    store: StateStore,
    gateway: DeviceGateway | None,
    device_id: str,
) -> dict[str, Any]:
    """Non-blocking diagnostic validator for a Prana room configuration."""
    errors: list[str] = []
    warnings: list[str] = []
    info: list[str] = []

    dev = store.get_device_state(device_id)
    if not dev:
        return {
            "ok": False,
            "errors": [f"Комната '{device_id}' не найдена в базе данных."],
            "warnings": [],
            "info": [],
        }

    rule = store.get_or_default_rule(device_id, device_name=str(dev.get("device_name") or device_id), ensure_row=False)
    em = dev.get("entity_mapping") or {}
    if not isinstance(em, dict):
        em = {}

    supply_eid = str(em.get("supply_fan") or "").strip()
    extract_eid = str(em.get("extract_fan") or "").strip()
    heater_eid = str(em.get("heater_switch") or "").strip()
    co2_eid = str(em.get("co2_sensor") or "").strip()
    temp_eid = str(em.get("temperature_sensor") or "").strip()
    hum_eid = str(em.get("humidity_sensor") or "").strip()

    if not supply_eid and not extract_eid:
        errors.append("Не привязана ни одна сущность вентилятора Prana (supply_fan / extract_fan).")
    auto_co2 = bool(rule.get("auto_co2") if rule.get("auto_co2") is not None else dev.get("auto_co2", True))
    if not co2_eid:
        if auto_co2:
            errors.append("Включено авторегулирование CO₂, но не привязан датчик CO₂ (co2_sensor).")
        else:
            warnings.append("Датчик CO₂ не привязан (доступно только ручное управление).")

    if gateway is not None:
        for label, eid, unit in (
            ("Приточный вентилятор", supply_eid, ""),
            ("Вытяжной вентилятор", extract_eid, ""),
            ("Мини-догрев", heater_eid, ""),
            ("Датчик CO₂", co2_eid, " ppm"),
            ("Датчик температуры", temp_eid, " °C"),
            ("Датчик влажности", hum_eid, " %"),
        ):
            if not eid:
                continue
            st = gateway.get_state(eid)
            if not isinstance(st, dict):
                warnings.append(f"{label} ({eid}) не найден в Home Assistant.")
            else:
                state_val = str(st.get("state") or "").strip()
                if state_val.lower() in ("", "unavailable", "unknown"):
                    warnings.append(f"{label} ({eid}) сейчас в статусе '{state_val or 'empty'}'.")
                else:
                    info.append(f"{label} ({eid}) доступен ({state_val}{unit}).")

    yellow_ppm = safe_float(rule.get("yellow_ppm"), 700.0)
    red_ppm = safe_float(rule.get("red_ppm"), 1300.0)
    black_ppm = safe_float(rule.get("black_ppm"), 1350.0)
    hyst_ppm = safe_float(rule.get("hysteresis_ppm"), 50.0)

    if not (math.isfinite(yellow_ppm) and math.isfinite(red_ppm) and math.isfinite(black_ppm)):
        errors.append("Пороги CO₂ должны быть конечными числами.")
    else:
        if not (yellow_ppm < red_ppm < black_ppm):
            errors.append(
                f"Нарушен порядок порогов CO₂: должно быть yellow ({yellow_ppm:.0f}) < red ({red_ppm:.0f}) < black ({black_ppm:.0f})."
            )
        if hyst_ppm <= 0:
            errors.append("Гистерезис CO₂ должен быть больше 0.")
        elif hyst_ppm >= (red_ppm - yellow_ppm):
            warnings.append(
                f"Гистерезис ({hyst_ppm:.0f} ppm) слишком велик относительно разницы red - yellow ({red_ppm - yellow_ppm:.0f} ppm)."
            )

    win_min = safe_int(rule.get("window_minutes"), 60)
    la_min = safe_int(rule.get("look_ahead_minutes"), 60)
    min_r2 = safe_float(rule.get("min_r2"), 0.6)
    min_pts = safe_int(rule.get("min_points"), 10)
    min_hold = safe_int(rule.get("min_hold_minutes"), 30)

    if win_min < 5 or la_min < 5:
        errors.append("Окно OLS и горизонт прогноза должны быть не меньше 5 минут.")
    if not (0.0 <= min_r2 <= 1.0):
        errors.append("Мин. достоверность R² должна быть в диапазоне [0.0; 1.0].")
    if min_pts < 3:
        errors.append("Мин. число точек OLS должно быть не менее 3.")
    if min_hold < 0:
        errors.append("Удержание (min_hold_minutes) не может быть отрицательным.")

    ws = str(rule.get("window_start") or "").strip()
    we = str(rule.get("window_end") or "").strip()
    if bool(rule.get("manual_run", False)):
        if not we:
            warnings.append("При ручном запуске цикла не задан конец окна (window_end); окно будет считаться круглосуточным 24/7.")
        elif parse_hhmm_tuple(we) is None:
            errors.append("Некорректный формат времени конца окна (ожидается HH:MM).")
    else:
        if bool(ws) != bool(we):
            warnings.append("Задана только одна граница окна расписания; окно будет считаться круглосуточным 24/7.")
        elif ws and we and (parse_hhmm_tuple(ws) is None or parse_hhmm_tuple(we) is None):
            errors.append("Некорректный формат времени окна расписания (ожидается HH:MM).")

    info.append(f"Период цикла автоматики (cron_interval_sec): {CRON_INTERVAL_SEC} с.")
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "info": info,
    }
# BUILD_END: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/validator.py | validate only window_end when manual_run is enabled
