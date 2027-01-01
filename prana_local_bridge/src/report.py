# FILE_BUILD: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/report.py
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from local_storage import StateStore, read_recent_logs
from utils import normalize_hhmm, parse_utc_dt

_SPEED_ORDER = ("quiet", "low", "medium", "high", "turbo")


def _esc_md(val: Any) -> str:
    s = str(val if val is not None else "")
    return s.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _fmt_local_dt(ts_raw: Any, tz: Any) -> str:
    dt = parse_utc_dt(ts_raw)
    if dt is None:
        return _esc_md(ts_raw or "—")
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_num(val: Any, digits: int = 1) -> str:
    if val is None or isinstance(val, bool):
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(num):
        return "—"
    if digits <= 0:
        return str(int(round(num)))
    return f"{num:.{digits}f}"


def build_report_filename(store: StateStore, now_utc: datetime | None = None) -> str:
    now_dt = now_utc or datetime.now(timezone.utc)
    now_local = now_dt.astimezone(store.get_tz())
    return f"prana-yandex-bridge_local_{now_local.strftime('%Y-%m-%d-%H%M')}_telemetry.md"


def build_logs_filename(store: StateStore, now_utc: datetime | None = None) -> str:
    now_dt = now_utc or datetime.now(timezone.utc)
    now_local = now_dt.astimezone(store.get_tz())
    return f"prana-yandex-bridge_local_{now_local.strftime('%Y-%m-%d-%H%M')}_logs.jsonl"


def _compute_device_metrics(
    points: list[dict[str, Any]],
    yellow_ppm: float,
    red_ppm: float,
    black_ppm: float = 1350.0,
) -> dict[str, Any]:
    total = len(points)
    on_cnt = 0
    co2_vals: list[float] = []
    green_cnt = 0
    yellow_cnt = 0
    red_cnt = 0
    black_cnt = 0
    speed_counts: dict[str, int] = {sp: 0 for sp in _SPEED_ORDER}
    speed_total = 0

    for p in points:
        is_on = bool(p.get("is_on"))
        if is_on:
            on_cnt += 1
            sp = str(p.get("applied_speed") or "").strip().lower()
            if sp in speed_counts:
                speed_counts[sp] += 1
                speed_total += 1
        c_raw = p.get("co2_ppm")
        if c_raw is not None and not isinstance(c_raw, bool):
            try:
                c_val = float(c_raw)
                if math.isfinite(c_val) and c_val > 0:
                    co2_vals.append(c_val)
                    if c_val >= black_ppm:
                        black_cnt += 1
                    elif c_val >= red_ppm:
                        red_cnt += 1
                    elif c_val >= yellow_ppm:
                        yellow_cnt += 1
                    else:
                        green_cnt += 1
            except (TypeError, ValueError):
                pass

    co2_cnt = len(co2_vals)
    noisy_cnt = speed_counts["high"] + speed_counts["turbo"]
    return {
        "total": total,
        "on_cnt": on_cnt,
        "on_pct": round(100.0 * on_cnt / total, 1) if total else 0.0,
        "co2_cnt": co2_cnt,
        "co2_min": min(co2_vals) if co2_vals else None,
        "co2_avg": (sum(co2_vals) / co2_cnt) if co2_vals else None,
        "co2_max": max(co2_vals) if co2_vals else None,
        "green_cnt": green_cnt,
        "green_pct": round(100.0 * green_cnt / co2_cnt, 1) if co2_cnt else 0.0,
        "yellow_cnt": yellow_cnt,
        "yellow_pct": round(100.0 * yellow_cnt / co2_cnt, 1) if co2_cnt else 0.0,
        "red_cnt": red_cnt,
        "red_pct": round(100.0 * red_cnt / co2_cnt, 1) if co2_cnt else 0.0,
        "black_cnt": black_cnt,
        "black_pct": round(100.0 * black_cnt / co2_cnt, 1) if co2_cnt else 0.0,
        "speed_counts": speed_counts,
        "speed_total": speed_total,
        "noisy_pct": round(100.0 * noisy_cnt / speed_total, 1) if speed_total else 0.0,
    }


def build_markdown_report(
    store: StateStore,
    hours: int = 24,
    log_tail: int = 200,
    now_utc: datetime | None = None,
    instance_name: str = "",
) -> str:
    now_dt = now_utc or datetime.now(timezone.utc)
    tz = store.get_tz()
    tz_name = store.get_tz_name()
    now_local = now_dt.astimezone(tz)
    h_val = max(1, min(720, int(hours)))
    start_utc = now_dt - timedelta(hours=h_val)

    devices = store.list_device_states()
    rules_by_id: dict[str, dict[str, Any]] = {}
    lh_by_id: dict[str, dict[str, Any]] = {}
    pts_by_id: dict[str, list[dict[str, Any]]] = {}

    for dev in devices:
        did = str(dev.get("device_id") or "")
        if not did:
            continue
        dname = str(dev.get("device_name") or did)
        rules_by_id[did] = store.get_or_default_rule(did, device_name=dname, ensure_row=False)
        lh_by_id[did] = store.get_lookahead_state(did) or {}
        pts_by_id[did] = store.load_telemetry_range(did, start_utc, now_dt)

    lines: list[str] = [
        "# Отчёт телеметрии prana-yandex-bridge (local)",
        "",
        *( [f"- **Инстанс:** {_esc_md(instance_name.strip())}"] if str(instance_name or "").strip() else [] ),
        f"- **Сформирован:** {now_local.strftime('%Y-%m-%d %H:%M:%S')} ({tz_name})",
        f"- **Период телеметрии:** последние {h_val} ч",
        f"- **Устройств (пар):** {len(devices)}",
        "",
        f"## 1. Сводка метрик (за последние {h_val} ч)",
        "",
    ]

    if not devices:
        lines.append("Настроенных пар устройств пока нет.")
        lines.append("")
    else:
        for dev in devices:
            did = str(dev.get("device_id") or "")
            dname = _esc_md(dev.get("device_name") or did)
            rule = rules_by_id.get(did) or {}
            y_ppm = float(rule.get("yellow_ppm") if rule.get("yellow_ppm") is not None else 700.0)
            r_ppm = float(rule.get("red_ppm") if rule.get("red_ppm") is not None else 1100.0)
            b_ppm = float(rule.get("black_ppm") if rule.get("black_ppm") is not None else 1350.0)
            pts = pts_by_id.get(did) or []
            m = _compute_device_metrics(pts, y_ppm, r_ppm, b_ppm)

            sp_parts = []
            for sp in _SPEED_ORDER:
                cnt = m["speed_counts"][sp]
                pct = round(100.0 * cnt / m["speed_total"], 1) if m["speed_total"] else 0.0
                sp_parts.append(f"`{sp}`: {cnt} ({pct}%)")

            lines.extend([
                f"### {dname} (`{_esc_md(did)}`)",
                f"- **Точек телеметрии:** {m['total']} (включено: {m['on_cnt']}, {m['on_pct']}%)",
                f"- **CO2 (ppm):** мин {_fmt_num(m['co2_min'], 0)} / средн. {_fmt_num(m['co2_avg'], 0)} / макс {_fmt_num(m['co2_max'], 0)} (валидных точек: {m['co2_cnt']})",
                f"- **Зоны CO2** (пороги {int(y_ppm)} / {int(r_ppm)} / {int(b_ppm)} ppm): зелёная {m['green_cnt']} ({m['green_pct']}%), жёлтая {m['yellow_cnt']} ({m['yellow_pct']}%), красная {m['red_cnt']} ({m['red_pct']}%), чёрная {m['black_cnt']} ({m['black_pct']}%)",
                f"- **Распределение скоростей:** {', '.join(sp_parts)}; шумные (`high`+`turbo`): {m['noisy_pct']}%",
                "",
            ])

    lines.extend([
        "## 2. Настройки и параметры пар",
        "",
    ])
    if not devices:
        lines.append("Нет данных о парах устройств.")
        lines.append("")
    else:
        for dev in devices:
            did = str(dev.get("device_id") or "")
            dname = _esc_md(dev.get("device_name") or did)
            rule = rules_by_id.get(did) or {}
            lh = lh_by_id.get(did) or {}
            ws = normalize_hhmm(rule.get("window_start"))
            we = normalize_hhmm(rule.get("window_end"))
            win_str = f"вручную до {we}" if (bool(rule.get("manual_run", False)) and we) else (f"{ws}–{we}" if ws and we else "круглосуточно")
            auto_str = "вкл" if (True if dev.get("auto_co2") is None else bool(dev.get("auto_co2"))) else "выкл"
            vac_str = "да" if bool(dev.get("vacation_mode")) else "нет"
            pred_str = "вкл" if bool(rule.get("predictive_enabled")) else "выкл"

            lines.extend([
                f"### {dname} (`{_esc_md(did)}`)",
                f"- **Привязка HA:** Prana=`{_esc_md(dev.get('prana_ha_device_id') or '—')}`, Датчик CO2=`{_esc_md(dev.get('sensor_ha_device_id') or '—')}`",
                f"- **Текущее состояние:** {'вкл' if dev.get('is_on') else 'выкл'}, скорость=`{_esc_md(dev.get('speed') or '—')}`, догрев={'вкл' if dev.get('mini_heater') else 'выкл'}, Авто-CO2={auto_str}, отпуск={vac_str}",
                f"- **Окно работы:** {win_str}",
                f"- **Пороги CO2:** жёлтый={_fmt_num(rule.get('yellow_ppm'), 0)} ppm, красный={_fmt_num(rule.get('red_ppm'), 0)} ppm, чёрный={_fmt_num(rule.get('black_ppm'), 0)} ppm, гистерезис={_fmt_num(rule.get('hysteresis_ppm'), 0)} ppm",
                f"- **Скорости по зонам:** зелёная=`{_esc_md(rule.get('speed_green'))}`, жёлтая=`{_esc_md(rule.get('speed_yellow'))}`, красная=`{_esc_md(rule.get('speed_red'))}`, чёрная=`{_esc_md(rule.get('speed_black'))}`",
                f"- **Предиктор:** {pred_str} (окно={rule.get('window_minutes')} мин, горизонт={rule.get('look_ahead_minutes')} мин, мин. R²={_fmt_num(rule.get('min_r2'), 2)}, мин. наклон={_fmt_num(rule.get('min_slope_ppm_h'), 1)} ppm/ч, удержание={rule.get('min_hold_minutes')} мин, мин. точек={rule.get('min_points')})",
                f"- **Состояние предиктора:** hold_until=`{_esc_md(lh.get('hold_until') or '—')}`, last_target=`{_esc_md(lh.get('last_target_speed') or '—')}`",
                "",
            ])

    logs = read_recent_logs(tail=max(10, min(1000, int(log_tail))))
    lines.extend([
        f"## 3. Журнал событий (последние {len(logs)})",
        "",
    ])
    if not logs:
        lines.append("Записей в журнале событий пока нет.")
        lines.append("")
    else:
        lines.append("| Время | Уровень | Событие | Детали |")
        lines.append("| --- | --- | --- | --- |")
        for entry in logs:
            ts_s = _fmt_local_dt(entry.get("ts"), tz)
            lvl_s = _esc_md(str(entry.get("level") or "info").upper())
            ev_s = _esc_md(entry.get("event") or "")
            det_raw = entry.get("details") or {}
            det_s = _esc_md(json.dumps(det_raw, ensure_ascii=False)) if det_raw else "—"
            lines.append(f"| {ts_s} | {lvl_s} | `{ev_s}` | {det_s} |")
        lines.append("")

    lines.extend([
        "## 4. Телеметрия",
        "",
    ])
    if not devices:
        lines.append("Данных телеметрии нет.")
        lines.append("")
    else:
        for dev in devices:
            did = str(dev.get("device_id") or "")
            dname = _esc_md(dev.get("device_name") or did)
            pts = pts_by_id.get(did) or []
            lines.append(f"### {dname} (`{_esc_md(did)}`) — {len(pts)} точек")
            lines.append("")
            if not pts:
                lines.append("Точек за выбранный период нет.")
                lines.append("")
                continue
            lines.append("| Время | CO2 (ppm) | Темп. (°C) | Влажн. (%) | Вкл | Целевая | Фактическая | Статус |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
            for p in pts:
                ts_s = _fmt_local_dt(p.get("ts"), tz)
                c_s = _fmt_num(p.get("co2_ppm"), 0)
                t_s = _fmt_num(p.get("temperature_c"), 1)
                h_s = _fmt_num(p.get("humidity_pct"), 1)
                on_s = "да" if p.get("is_on") else "нет"
                tgt_s = _esc_md(p.get("target_speed") or "—")
                app_s = _esc_md(p.get("applied_speed") or "—")
                st_s = _esc_md(p.get("status") or "—")
                lines.append(f"| {ts_s} | {c_s} | {t_s} | {h_s} | {on_s} | {tgt_s} | {app_s} | {st_s} |")
            lines.append("")

    return "\n".join(lines)
# BUILD_END: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/report.py | format manual_run window in telemetry report
