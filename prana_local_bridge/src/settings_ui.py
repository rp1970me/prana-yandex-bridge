# FILE_BUILD: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/settings_ui.py
import html
import json
from pathlib import Path
import math
import urllib.parse
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from utils import normalize_hhmm, parse_hhmm_tuple, parse_utc_dt
from config import (
    ADDON_VERSION,
    CRON_INTERVAL_SEC,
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
    SUPPORTED_TIMEZONES,
    TZ as DEFAULT_TZ,
)
from local_storage import (
    diff_prana_rule_from_profile,
    get_daily_log_health,
    is_prana_rule_matching_profile,
    resolve_effective_window,
)


def get_user_tz(_user_id: str = "local") -> Any:
    return DEFAULT_TZ


def load_co2_telemetry_bounds(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
    return None, None


def load_co2_telemetry_range(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
    return []


def load_prana_room_profiles(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
    return []



def _load_onboarding_html() -> str:
    fp = Path(__file__).resolve().parent / "assets" / "onboarding.html"
    try:
        return fp.read_text(encoding="utf-8")
    except OSError:
        return "<p>Добавьте первую пару «Prana + Датчик CO₂» на вкладке «Настройки».</p>"

def _html_page(title: str, body_html: str, extra_headers: dict[str, str] | None = None, onboarding_modal_html: str = "", active_tab: str = "", last_cron_at: str = "") -> dict[str, Any]:
    wrap_cls = "wrap wrap-narrow" if active_tab in ("control", "history") else "wrap"
    page = f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#1f6feb">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="Prana">
<link rel="manifest" href="/manifest.json">
<link rel="icon" type="image/x-icon" href="/favicon.ico">
<link rel="shortcut icon" type="image/x-icon" href="/favicon.ico">
<link rel="apple-touch-icon" href="/prana-192.png">
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="/assets/app.css?v={html.escape(ADDON_VERSION, quote=True)}">
</head>
<body data-active-tab="{html.escape(active_tab, quote=True)}" data-cron-interval="{CRON_INTERVAL_SEC}" data-last-cron-at="{html.escape(last_cron_at, quote=True)}">{onboarding_modal_html}<div class="{wrap_cls}">{'' if active_tab == 'settings' else '<div class="card">'}<div id="pwaInstallWrap" class="pwa-bar"><span>Установить Prana как приложение</span><button type="button" id="pwaInstallBtn" class="pwa-btn">Установить</button></div><div id="pwaIosHint" class="pwa-bar"><span>Для установки на iPhone: <b>Поделиться</b> &rarr; <b>На экран &laquo;Домой&raquo;</b></span><button type="button" id="pwaIosClose" class="pwa-close" aria-label="Скрыть">&times;</button></div>{body_html}{'' if active_tab == 'settings' else '</div>'}</div>
<div id="histZoomOverlay" class="hist-zoom-ov" role="dialog" aria-modal="true" aria-label="Увеличенный график"><button type="button" id="histZoomClose" class="hist-zoom-close" aria-label="Закрыть">&times;</button><div id="histZoomStage" class="hist-zoom-stage"></div></div>
<div id="appConfirmModal" class="modal-backdrop" style="display:none" role="dialog" aria-modal="true" aria-label="Подтверждение"><div class="modal-box"><h2 style="margin-top:0">Подтверждение</h2><p id="appConfirmMsg" style="margin:8px 0 14px"></p><div class="actions-row" style="justify-content:flex-end;gap:8px;margin-top:0"><button type="button" id="appConfirmCancel" class="btn muted-btn">Отмена</button><button type="button" id="appConfirmOk" class="btn-danger">Удалить</button></div></div></div>
<div id="navSpinner" class="nav-spin-ov" aria-hidden="true"><div class="nav-spin-ring"></div></div>
<script src="/assets/app.js?v={html.escape(ADDON_VERSION, quote=True)}"></script>
</body>
</html>"""
    headers = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", **(extra_headers or {})}
    return {"statusCode": 200, "headers": headers, "body": page}


def _render_timezone_select(active_tz_name: str) -> str:
    options_list = list(SUPPORTED_TIMEZONES)
    if active_tz_name and active_tz_name not in options_list:
        options_list.insert(0, active_tz_name)
    opts_html = []
    for tz_item in options_list:
        sel = "selected" if tz_item == active_tz_name else ""
        opts_html.append(f'<option value="{html.escape(tz_item)}" {sel}>{html.escape(tz_item)}</option>')
    return "".join(opts_html)




def _fmt_num(val: Any, suffix: str = "", signed: bool = False, digits: int = 2) -> str:
    if val is None or isinstance(val, bool):
        return "—"
    try:
        num = float(val)
    except (ValueError, TypeError):
        return "—"
    if not math.isfinite(num):
        return "—"
    if digits == 0:
        txt = f"{int(round(num)):+d}" if signed else f"{int(round(num))}"
    else:
        fmt = f"{{:{'+' if signed else ''}.{digits}f}}"
        txt = fmt.format(num).rstrip("0").rstrip(".")
        if txt in ("", "-", "+"):
            txt = "0"
    return f"{txt}{suffix}"


def _fmt_bool(val: Any) -> str:
    if val is None:
        return "—"
    return "true" if bool(val) else "false"


def _fmt_local_ts(ts_iso: Any, tz: ZoneInfo, fmt: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    s = str(ts_iso or "").strip()
    if not s:
        return "—"
    dt = parse_utc_dt(s)
    return dt.astimezone(tz).strftime(fmt) if dt is not None else s


def _select_active_device(
    devices: list[dict[str, Any]],
    req_dev_id: str,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str]:
    ordered = sorted(
        devices,
        key=lambda d: (str(d.get("name") or "").lower(), str(d.get("id") or "")),
    )
    if not ordered:
        return [], None, ""
    req_id = str(req_dev_id or "").strip()
    selected = next((d for d in ordered if str(d.get("id") or "").strip() == req_id), ordered[0])
    dev_id = str(selected.get("id") or "").strip()
    return ordered, selected, dev_id


def _render_device_selector_form(
    tab_name: str,
    ordered: list[dict[str, Any]],
    selected_dev_id: str,
    label_text: str = "Рекуператор",
) -> str:
    opts = []
    for d in ordered:
        did = str(d.get("id") or "").strip()
        dname = str(d.get("name") or did or "Prana").strip()
        sel = "selected" if did == selected_dev_id else ""
        opts.append(f'<option value="{html.escape(did)}" {sel}>{html.escape(dname)}</option>')
    return f"""<form method="get" action="/settings" class="hist-box">
<input type="hidden" name="tab" value="{html.escape(tab_name)}">
<label for="sel_dev_{html.escape(tab_name)}" style="margin-top:0">{html.escape(label_text)}</label>
<select id="sel_dev_{html.escape(tab_name)}" name="device_id" onchange="this.form.submit()">{"".join(opts)}</select>
<noscript><button type="submit" style="margin-top:8px">Выбрать</button></noscript>
</form>"""


def _render_no_devices_notice() -> str:
    return (
        '<div class="dev">'
        '<p class="meta" style="margin:0 0 8px">Устройства ещё не привязаны. Сначала выполните привязку пары «рекуператор–датчик».</p>'
        '<a class="tab" href="/settings">Перейти в Настройки</a>'
        '</div>'
    )


def _format_override_badge(win_info: dict[str, Any], user_tz: Any) -> str:
    ov_mode = str(win_info.get("override_mode") or "")
    ov_until_iso = win_info.get("override_until")
    if not (win_info.get("override_active") and ov_until_iso):
        return ""
    ov_dt = parse_utc_dt(ov_until_iso)
    ov_hhmm = ov_dt.astimezone(user_tz).strftime("%H:%M") if ov_dt is not None else str(ov_until_iso)
    if ov_mode == "force_in":
        return f' <span class="badge on">Досрочный старт до {html.escape(ov_hhmm)}</span>'
    if ov_mode == "force_out":
        return f' <span class="badge vac">Досрочный стоп до {html.escape(ov_hhmm)}</span>'
    return ""


def _render_log_health_badge(health: dict[str, Any], tz: Any) -> tuple[str, str]:
    status = str(health.get("status") or "healthy")
    ev = health.get("event")
    if status not in ("error", "warn") or not isinstance(ev, dict):
        return '<span class="badge on">ОК</span>', ""
    is_err = status == "error"
    badge_cls = "err" if is_err else "vac"
    badge_lbl = "Лог: Ошибки" if is_err else "Лог: Предупреждения"
    pop_cls = "diff-pop err" if is_err else "diff-pop"
    ev_name = str(ev.get("event") or "log")
    ev_lvl = str(ev.get("level") or status).upper()
    ev_ts = _fmt_local_ts(ev.get("ts"), tz)
    ev_data = ev.get("details") if isinstance(ev.get("details"), dict) else ev.get("data")
    data_line = ""
    if isinstance(ev_data, dict) and ev_data:
        data_line = f'<div>Детали: <code>{html.escape(json.dumps(ev_data, ensure_ascii=False))}</code></div>'
    badge_html = (
        f'<button type="button" class="badge {badge_cls} badge-btn{(" err" if is_err else "")}" aria-expanded="false" '
        'onclick="toggleLogHealthPop(this);">'
        f"{badge_lbl} &#9662;</button>"
    )
    pop_html = (
        f'<div id="logHealthPop" class="{pop_cls}">'
        f'<div><b>Последнее событие ({html.escape(ev_lvl)}):</b> <code>{html.escape(ev_name)}</code> · {html.escape(ev_ts)}</div>'
        f"{data_line}"
        "</div>"
    )
    return badge_html, pop_html


def _render_control_tab(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    lookahead_by_id: dict[str, dict[str, Any]],
    req_dev_id: str,
    active_tz: Any = None,
    season_cfg: dict[str, Any] | None = None,
    season_note: str = "",
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("control", ordered, dev_id)
    rule = rules_by_id.get(dev_id) or {}
    st = dev.get("state") if isinstance(dev.get("state"), dict) else {}
    ls = dev.get("last_sensor") if isinstance(dev.get("last_sensor"), dict) else {}

    is_on = bool(st.get("is_on", False))
    cur_speed = str(st.get("speed") or "low").strip()
    mini_heater = bool(st.get("mini_heater", False))
    auto_co2 = bool(dev.get("auto_co2", True))
    vacation_mode = bool(dev.get("vacation_mode", False))

    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))
    manual_run = bool(rule.get("manual_run", False))
    manual_run = bool(rule.get("manual_run", False))

    co2_str = f"{_fmt_num(ls.get('co2_ppm'), ' ppm', digits=0)}"
    temp_str = f"{_fmt_num(ls.get('temperature'), ' °C', digits=1)}"

    now_utc = datetime.now(timezone.utc)
    user_tz = active_tz if active_tz is not None else get_user_tz(str(dev.get("user_id") or rule.get("user_id") or ""))
    now_local = now_utc.astimezone(user_tz)
    lh_state = lookahead_by_id.get(dev_id) or {}
    win_info = resolve_effective_window(now_local, win_start, win_end, lh_state, now_utc=now_utc, manual_run=bool(rule.get("manual_run", False)))
    eff_in_window = bool(win_info.get("in_window"))
    has_window = bool(win_info.get("has_window"))
    ov_badge = _format_override_badge(win_info, user_tz)

    on_badge = '<span class="badge on">ВКЛ</span>' if is_on else '<span class="badge">ВЫКЛ</span>'
    auto_badge = '<span class="badge on">Авто CO₂: ВКЛ</span>' if auto_co2 else '<span class="badge vac">Авто CO₂: ВЫКЛ</span>'
    vac_badge = '<span class="badge vac">Отпуск: ВКЛ</span>' if vacation_mode else '<span class="badge">Отпуск</span>'
    log_badge_html, log_pop_html = _render_log_health_badge(get_daily_log_health(user_tz, device_id=dev_id), user_tz)

    telemetry_ts_str = _fmt_local_ts(ls.get("updated_at") or dev.get("updated_at"), user_tz, fmt="%d.%m %H:%M")
    status_html = (
        '<div class="dev">'
        f'<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px">{on_badge} {auto_badge} {vac_badge}{ov_badge} {log_badge_html}</div>'
        f'{log_pop_html}'
        f'<div class="meta">Скорость: <code>{html.escape(cur_speed)}</code> | Подогрев: <code>{_fmt_bool(mini_heater)}</code> | CO₂: <code>{html.escape(co2_str)}</code> | T: <code>{html.escape(temp_str)}</code> | Телеметрия: <code>{html.escape(telemetry_ts_str)}</code></div>'
        '</div>'
    )

    speed_opts = []
    for sp_val, sp_lbl in (
        ("quiet", "Тихая (quiet)"),
        ("low", "Низкая (low)"),
        ("medium", "Средняя (medium)"),
        ("high", "Высокая (high)"),
        ("turbo", "Турбо (turbo)"),
    ):
        sel = "selected" if cur_speed == sp_val else ""
        speed_opts.append(f'<option value="{sp_val}" {sel}>{sp_lbl}</option>')

    cmd_html = f"""<div class="dev">
<h2 style="margin-top:0">Оперативные команды</h2>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}">
<input type="hidden" name="action" value="control_cmd">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="btn-grid">
  <button type="submit" name="power_cmd" value="on" class="btn-neutral{' is-active' if is_on else ''}">Включить</button>
  <button type="submit" name="power_cmd" value="off" class="btn-neutral{' is-active' if not is_on else ''}">Выключить</button>
</div>
</form>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}" style="margin-top:10px" data-dirty-guard="1">
<input type="hidden" name="action" value="control_cmd">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="row">
  <div>
    <label for="ctrl_speed">Скорость (fan_speed)</label>
    <select id="ctrl_speed" name="speed_cmd">{"".join(speed_opts)}</select>
  </div>
  <div>
    <label for="ctrl_prog">Режим (program)</label>
    <select id="ctrl_prog" name="program_cmd">
      <option value="normal" {'selected' if not mini_heater else ''}>Обычный (normal)</option>
      <option value="heat" {'selected' if mini_heater else ''}>Подогрев (heat)</option>
    </select>
  </div>
</div>
<button type="submit" disabled>Применить скорость и подогрев</button>
</form>
</div>"""

    cycle_btn_html = ""
    if has_window:
        if eff_in_window:
            cycle_btn_html = '\n  <button type="submit" name="mode_cmd" value="cycle_stop" class="btn-neutral">Завершить цикл</button>'
        else:
            cycle_btn_html = '\n  <button type="submit" name="mode_cmd" value="cycle_start" class="btn-neutral">Запустить цикл</button>'

    modes_html = f"""<div class="dev">
<h2 style="margin-top:0">Режимы автоматики</h2>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}">
<input type="hidden" name="action" value="control_modes">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="btn-grid">
  <button type="submit" name="mode_cmd" value="{'vac_off' if vacation_mode else 'vac_on'}" class="btn-neutral{' is-active' if vacation_mode else ''}">Отпуск</button>{cycle_btn_html}
</div>
</form>
</div>"""

    sc = season_cfg if isinstance(season_cfg, dict) else {"mode": "auto"}
    s_mode = str(sc.get("mode") or "auto").lower()
    s_note_txt = season_note or ("Авто" if s_mode == "auto" else ("Зима" if s_mode == "winter" else "Лето"))
    season_html = f"""<div class="dev">
<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px;margin-bottom:6px;">
  <h2 style="margin:0">Глобальный сезон</h2>
  <span class="badge {'on' if s_mode != 'auto' else ''}">{html.escape(s_note_txt)}</span>
</div>
<form method="post" action="/settings?tab=control&device_id={urllib.parse.quote(dev_id)}">
<input type="hidden" name="action" value="set_season">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<div class="btn-grid-3">
  <button type="submit" name="season_mode" value="auto" class="btn-neutral{' is-active' if s_mode == 'auto' else ''}">Авто</button>
  <button type="submit" name="season_mode" value="winter" class="btn-neutral{' is-active' if s_mode == 'winter' else ''}">Зима</button>
  <button type="submit" name="season_mode" value="summer" class="btn-neutral{' is-active' if s_mode == 'summer' else ''}">Лето</button>
</div>
</form>
</div>"""
    return selector_html + status_html + cmd_html + modes_html + season_html


def _render_profiles_tab(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    user_id: str,
    req_dev_id: str,
    active_tz: ZoneInfo,
    load_profiles_fn: Any = None,
    profile_usages: dict[str, list[str]] | None = None,
) -> str:
    ordered, dev, dev_id = _select_active_device(devices, req_dev_id)
    if not dev:
        return _render_no_devices_notice()

    selector_html = _render_device_selector_form("profiles", ordered, dev_id)
    dev_name = str(dev.get("name") or dev_id).strip()
    rule = rules_by_id.get(dev_id) or {}
    cur_profile_id = str(rule.get("profile_id") or "").strip()
    profiles_loader = load_profiles_fn or load_prana_room_profiles
    profiles = profiles_loader(user_id, wait_timeout=1.5)
    dev_q = urllib.parse.quote(dev_id)

    if profiles:
        matched_prof = next((p for p in profiles if str(p.get("profile_id") or "") == cur_profile_id), None)
        is_modified = bool(matched_prof and not is_prana_rule_matching_profile(rule, matched_prof))
        opts_list = [f'<option value="" {"selected" if not matched_prof else ""}>— Не выбран —</option>']
        prof_meta: dict[str, dict[str, str]] = {"": {"desc": "", "created": "—"}}
        for p in profiles:
            pid = str(p.get("profile_id") or "")
            pname = str(p.get("profile_name") or pid)
            sel = "selected" if matched_prof and pid == cur_profile_id else ""
            opts_list.append(f'<option value="{html.escape(pid)}" {sel}>{html.escape(pname)}</option>')
            c_lbl = _fmt_local_ts(p.get("created_at") or p.get("updated_at"), active_tz)
            prof_meta[pid] = {
                "desc": str(p.get("description") or ""),
                "created": c_lbl,
            }
        opts_html = "".join(opts_list)
        active_pid = cur_profile_id if matched_prof else ""
        first_info = prof_meta.get(active_pid, {"desc": "", "created": "—"})
        meta_json = html.escape(json.dumps(prof_meta, ensure_ascii=False))
        diffs = diff_prana_rule_from_profile(rule, matched_prof) if is_modified else []
        if is_modified:
            diff_items = "".join(
                f'<li><code>{html.escape(d["field"])}</code> ({html.escape(d["label"])}): '
                f'<b>{html.escape(d["old"])}</b> &rarr; <b>{html.escape(d["new"])}</b></li>'
                for d in diffs
            )
            diff_body = f'<ul>{diff_items}</ul>' if diff_items else '<div>Параметры отличаются от сохранённого профиля.</div>'
            cnt_lbl = f" ({len(diffs)})" if diffs else ""
            diff_badge = (
                '<div style="margin-top:6px">'
                f'<button type="button" class="badge vac badge-btn" aria-expanded="false" onclick="var p=document.getElementById(\'profDiffPop\');if(!p)return;var o=p.classList.toggle(\'open\');this.setAttribute(\'aria-expanded\',o?\'true\':\'false\');">Настройки изменены вручную{cnt_lbl} &#9662;</button>'
                f'<div id="profDiffPop" class="diff-pop"><div>Отличия от профиля (<b>было</b> &rarr; <b>стало</b>):</div>{diff_body}</div>'
                '</div>'
            )
        else:
            diff_badge = ""
        apply_disabled = "disabled" if not matched_prof else ""
        apply_html = f"""<div class="card" style="margin-top:12px;">
<h2 style="margin-top:0">Применить профиль комнаты</h2>
<form method="post" action="/settings?tab=settings&section=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="control_apply_profile">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<label for="ctrl_room_profile">Выберите профиль из БД</label>
<select id="ctrl_room_profile" name="profile_id" data-profiles="{meta_json}" onchange="onProfileSelectChange(this)">
{opts_html}
</select>
{diff_badge}
<div class="meta" style="margin-top:8px">Создан: <strong id="ctrl_profile_created">{html.escape(first_info["created"])}</strong></div>
<div id="ctrl_profile_desc" class="meta" style="margin-top:4px">{html.escape(first_info["desc"])}</div>
<button id="ctrl_profile_apply_btn" type="submit" class="btn" style="margin-top:8px" {apply_disabled}>Применить профиль</button>
</form>
</div>"""
    else:
        apply_html = '<div class="card" style="margin-top:12px;"><h2 style="margin-top:0">Применить профиль комнаты</h2><div class="meta">Сохранённых профилей в БД пока нет.</div></div>'

    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))
    manual_run = bool(rule.get("manual_run", False))
    yellow_ppm = int(round(float(rule.get("yellow_ppm") if rule.get("yellow_ppm") is not None else CO2_YELLOW_PPM)))
    red_ppm = int(round(float(rule.get("red_ppm") if rule.get("red_ppm") is not None else CO2_RED_PPM)))
    black_ppm = int(round(float(rule.get("black_ppm") if rule.get("black_ppm") is not None else CO2_BLACK_PPM)))
    hyst_ppm = int(round(float(rule.get("hysteresis_ppm") if rule.get("hysteresis_ppm") is not None else CO2_HYSTERESIS_PPM)))
    auto_on = bool(rule.get("auto_co2") if rule.get("auto_co2") is not None else dev.get("auto_co2", True))
    pred_on = bool(rule.get("predictive_enabled") if rule.get("predictive_enabled") is not None else CO2_PREDICTIVE_ENABLED)
    ign_neg = bool(rule.get("ignore_negative_slope") if rule.get("ignore_negative_slope") is not None else CO2_IGNORE_NEGATIVE_SLOPE)
    win_min = int(rule.get("window_minutes") or CO2_WINDOW_MINUTES)
    la_min = int(rule.get("look_ahead_minutes") or CO2_LOOK_AHEAD_MINUTES)
    min_r2_val = float(rule.get("min_r2") if rule.get("min_r2") is not None else CO2_MIN_R2)
    min_slope_val = float(rule.get("min_slope_ppm_h") if rule.get("min_slope_ppm_h") is not None else CO2_MIN_SLOPE_PPM_H)
    min_hold_val = int(rule.get("min_hold_minutes") if rule.get("min_hold_minutes") is not None else CO2_MIN_HOLD_MINUTES)
    min_pts_val = int(rule.get("min_points") or CO2_MIN_POINTS)
    sp_g = str(rule.get("speed_green") or AUTO_SPEED_GREEN).strip()
    sp_y = str(rule.get("speed_yellow") or AUTO_SPEED_YELLOW).strip()
    sp_r = str(rule.get("speed_red") or AUTO_SPEED_RED).strip()
    sp_b = str(rule.get("speed_black") or AUTO_SPEED_BLACK).strip()

    def _sp_opts(selected: str) -> str:
        return "".join(
            f'<option value="{v}" {"selected" if selected == v else ""}>{lbl}</option>'
            for v, lbl in (
                ("quiet", "Тихая (quiet)"),
                ("low", "Низкая (low)"),
                ("medium", "Средняя (medium)"),
                ("high", "Высокая (high)"),
                ("turbo", "Турбо (turbo)"),
            )
        )

    save_html = f"""<div class="card" style="margin-top:12px;">
<h2 style="margin-top:0">Сохранить текущие настройки как профиль</h2>
<div class="meta">Будут сохранены все текущие правила контура устройства <code>{html.escape(dev_name)}</code>. Привязка текущего устройства к выбранному профилю при сохранении не меняется.</div>
<form method="post" action="/settings?tab=settings&section=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="profile_save">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<label for="prof_new_name">Название профиля</label>
<input id="prof_new_name" type="text" name="profile_name" required maxlength="80" placeholder="Например: Спальня (ночь)">
<label for="prof_new_desc">Описание</label>
<input id="prof_new_desc" type="text" name="description" maxlength="400" placeholder="Необязательно — если оставить пустым, заполнится сводкой параметров">
<button id="btn-save-profile" data-testid="btn-save-profile" type="submit" class="btn primary" style="margin-top:10px">Сохранить профиль</button>
</form>
</div>"""

    params_html = f"""<div class="card" style="margin-top:12px;">
<h2 style="margin-top:0">Параметры контура регулирования</h2>
<form method="post" action="/settings?tab=settings&section=profiles&device_id={dev_q}">
<input type="hidden" name="action" value="control_params">
<input type="hidden" name="device_id" value="{html.escape(dev_id)}">
<input type="hidden" name="has_manual_run" value="1">
<label style="display:flex;align-items:center;gap:8px;margin:8px 0 6px;font-weight:600;cursor:pointer">
  <input id="chk-manual-run" type="checkbox" name="manual_run" value="1" style="width:auto" {'checked' if manual_run else ''} onchange="onManualRunToggle(this)">
  Ручной запуск цикла (игнорировать начало окна)
</label>
<div class="row">
  <div>
    <label for="inp-win-start">Начало окна регулирования</label>
    <input id="inp-win-start" type="time" name="win_start" value="{html.escape(win_start)}" {'disabled' if manual_run else ''}>
  </div>
  <div>
    <label for="inp-win-end">Конец окна регулирования</label>
    <input id="inp-win-end" type="time" name="win_end" value="{html.escape(win_end)}">
  </div>
</div>
<div class="meta">Пустые поля = круглосуточно 24/7; поддерживается ночное окно (например, 22:00 – 10:00).</div>
<div class="row">
  <div>
    <label for="ctrl_yellow">Порог Жёлтый (ppm)</label>
    <input id="ctrl_yellow" type="number" name="yellow_ppm" min="400" max="2000" step="10" value="{yellow_ppm}">
  </div>
  <div>
    <label for="ctrl_red">Порог Красный (ppm)</label>
    <input id="ctrl_red" type="number" name="red_ppm" min="500" max="3000" step="10" value="{red_ppm}">
  </div>
</div>
<div class="row">
  <div>
    <label for="ctrl_black">Порог Чёрный (ppm)</label>
    <input id="ctrl_black" type="number" name="black_ppm" min="600" max="5000" step="10" value="{black_ppm}">
  </div>
  <div>
    <label for="ctrl_hyst">Гистерезис CO₂ (ppm)</label>
    <input id="ctrl_hyst" type="number" name="hysteresis_ppm" min="10" max="300" step="5" value="{hyst_ppm}">
  </div>
</div>
<details class="mapping-box">
  <summary>Advanced: автоматика, предиктор и скорости по зонам</summary>
  <input type="hidden" name="has_advanced" value="1">
  <div style="margin-top:8px">
    <label style="display:flex;align-items:center;gap:8px;margin:6px 0;font-weight:600;cursor:pointer">
      <input type="checkbox" name="auto_co2" value="1" style="width:auto" {'checked' if auto_on else ''}>
      Включить автоматическое регулирование по CO₂
    </label>
    <label style="display:flex;align-items:center;gap:8px;margin:6px 0;font-weight:600;cursor:pointer">
      <input type="checkbox" name="predictive_enabled" value="1" style="width:auto" {'checked' if pred_on else ''}>
      Включить OLS-предиктор роста CO₂
    </label>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_sp_green">Скорость: зелёная зона</label>
      <select id="ctrl_sp_green" name="speed_green">{_sp_opts(sp_g)}</select>
    </div>
    <div>
      <label for="ctrl_sp_yellow">Скорость: жёлтая зона</label>
      <select id="ctrl_sp_yellow" name="speed_yellow">{_sp_opts(sp_y)}</select>
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_sp_red">Скорость: красная зона</label>
      <select id="ctrl_sp_red" name="speed_red">{_sp_opts(sp_r)}</select>
    </div>
    <div>
      <label for="ctrl_sp_black">Скорость: чёрная зона</label>
      <select id="ctrl_sp_black" name="speed_black">{_sp_opts(sp_b)}</select>
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_win_min">Окно регрессии (мин)</label>
      <input id="ctrl_win_min" type="number" name="window_minutes" min="5" max="240" step="5" value="{win_min}">
    </div>
    <div>
      <label for="ctrl_la_min">Горизонт прогноза (мин)</label>
      <input id="ctrl_la_min" type="number" name="look_ahead_minutes" min="5" max="240" step="5" value="{la_min}">
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_min_r2">Мин. достоверность R²</label>
      <input id="ctrl_min_r2" type="number" name="min_r2" min="0" max="1" step="0.05" value="{min_r2_val:.2f}">
    </div>
    <div>
      <label for="ctrl_min_slope">Мин. наклон (ppm/ч)</label>
      <input id="ctrl_min_slope" type="number" name="min_slope_ppm_h" min="0" max="500" step="5" value="{min_slope_val:.1f}">
    </div>
  </div>
  <div class="row">
    <div>
      <label for="ctrl_min_hold">Удержание (мин)</label>
      <input id="ctrl_min_hold" type="number" name="min_hold_minutes" min="0" max="240" step="5" value="{min_hold_val}">
    </div>
    <div>
      <label for="ctrl_min_pts">Мин. точек OLS</label>
      <input id="ctrl_min_pts" type="number" name="min_points" min="3" max="100" step="1" value="{min_pts_val}">
    </div>
  </div>
  <div style="margin-top:6px">
    <label style="display:flex;align-items:center;gap:8px;margin:4px 0;font-weight:600;cursor:pointer">
      <input type="checkbox" name="ignore_negative_slope" value="1" style="width:auto" {'checked' if ign_neg else ''}>
      Игнорировать отрицательный наклон тренда
    </label>
  </div>
</details>
<button id="btn-save-params" data-testid="btn-save-params" type="submit" class="btn primary" style="margin-top:12px">Сохранить параметры контура</button>
</form>
</div>"""

    if profiles:
        usages_map = profile_usages if isinstance(profile_usages, dict) else {}
        if not usages_map:
            for d_item in devices:
                did_u = str(d_item.get("id") or "")
                r_u = rules_by_id.get(did_u) or {}
                pid_u = str(r_u.get("profile_id") or "").strip()
                if pid_u:
                    usages_map.setdefault(pid_u, []).append(str(d_item.get("name") or did_u))
        prof_rows: list[str] = []
        for idx, p in enumerate(profiles):
            pid = str(p.get("profile_id") or "")
            pname = str(p.get("profile_name") or pid)
            pdesc = str(p.get("description") or "")
            used_rooms = usages_map.get(pid) or []
            used_badge = (
                f' <span class="badge vac">Используется: {html.escape(", ".join(used_rooms))}</span>'
                if used_rooms
                else ""
            )
            del_prompt = (
                f"Профиль «{pname}» сейчас используется в: {', '.join(used_rooms)}. Удалить и сбросить привязку (текущие параметры комнат сохранятся)?"
                if used_rooms
                else f"Удалить профиль «{pname}»?"
            )
            ren_id = f"prof-ren-{idx}"
            desc_id = f"prof-desc-{idx}"
            prof_rows.append(
                f'<div class="prof-row">'
                f'<div class="prof-main">'
                f'<div><strong>{html.escape(pname)}</strong> <span class="meta">(<code>{html.escape(pid)}</code>)</span>{used_badge}</div>'
                f'<div class="meta">{html.escape(pdesc) if pdesc else "<em>Без описания</em>"}</div>'
                f'<div id="{ren_id}" class="prof-edit-box">'
                f'<form method="post" action="/settings?tab=settings&section=profiles&device_id={dev_q}" class="inline-form">'
                f'<input type="hidden" name="action" value="profile_rename">'
                f'<input type="hidden" name="device_id" value="{html.escape(dev_id)}">'
                f'<input type="hidden" name="profile_id" value="{html.escape(pid)}">'
                f'<input type="text" name="new_profile_name" value="{html.escape(pname)}" required maxlength="80" style="flex:1;min-width:140px;">'
                f'<button type="submit" class="btn-primary btn-sm">ОК</button>'
                f'</form></div>'
                f'<div id="{desc_id}" class="prof-edit-box">'
                f'<form method="post" action="/settings?tab=settings&section=profiles&device_id={dev_q}" class="inline-form">'
                f'<input type="hidden" name="action" value="profile_update_desc">'
                f'<input type="hidden" name="device_id" value="{html.escape(dev_id)}">'
                f'<input type="hidden" name="profile_id" value="{html.escape(pid)}">'
                f'<input type="text" name="new_profile_description" value="{html.escape(pdesc)}" maxlength="400" placeholder="Описание профиля" style="flex:1;min-width:160px;">'
                f'<button type="submit" class="btn-primary btn-sm">ОК</button>'
                f'</form></div>'
                f'</div>'
                f'<div class="prof-acts">'
                f'<button type="button" class="btn-icon" title="Переименовать" onclick="toggleProfileBox(\'{ren_id}\')">&#9998;</button>'
                f'<button type="button" class="btn-icon" title="Изменить описание" onclick="toggleProfileBox(\'{desc_id}\')">&#128196;</button>'
                f'<form method="post" action="/settings?tab=settings&section=profiles&device_id={dev_q}" style="margin:0" data-confirm-msg="{html.escape(del_prompt, quote=True)}" onsubmit="return confirmDeleteProfile(this);">'
                f'<input type="hidden" name="action" value="delete_room_profile">'
                f'<input type="hidden" name="device_id" value="{html.escape(dev_id)}">'
                f'<input type="hidden" name="profile_id" value="{html.escape(pid)}">'
                f'<button type="submit" class="btn-icon danger" data-testid="btn-del-profile-{html.escape(pid, quote=True)}" title="Удалить">&times;</button>'
                f'</form></div></div>'
            )
        manage_html = '<div class="card" style="margin-top:12px;"><h2 style="margin-top:0">Управление профилями</h2>' + "".join(prof_rows) + '</div>'
    else:
        manage_html = ""

    backup_html = f"""<div class="card" style="margin-top:12px;">
<h2 style="margin-top:0">Резервное копирование профилей</h2>
<div class="actions-row" style="margin-top:0;gap:8px">
  <a class="btn" href="/api/v1/profiles/backup?download=1">Сохранить все профили в файл</a>
  <button type="button" class="btn" onclick="var b=document.getElementById('restore-prof-box');b.style.display=(b.style.display==='none'?'block':'none');">Восстановить профили из файла</button>
</div>
<div id="restore-prof-box" style="display:none;margin-top:12px;padding:12px;background:#f6f8fa;border:1px solid #d0d7de;border-radius:8px">
  <form method="post" action="/settings?tab=settings&section=profiles&device_id={dev_q}" class="inline-form" onsubmit="return submitProfileRestore(this);">
    <input type="hidden" name="action" value="restore_profiles">
    <input type="hidden" name="device_id" value="{html.escape(dev_id)}">
    <input type="hidden" name="profiles_backup_text" value="">
    <input type="file" accept=".json,.txt" id="profile-restore-input" style="width:auto;max-width:280px">
    <button type="submit" class="btn-primary">Загрузить</button>
  </form>
  <p class="meta" style="margin-top:8px">Восстановление добавляет профили к существующим (append). При совпадении названия к нему добавляется ID профиля.</p>
</div>
</div>"""

    return selector_html + apply_html + save_html + manage_html + backup_html + params_html


_parse_hhmm_tuple = parse_hhmm_tuple


def _telemetry_dt_to_interval_date(local_dt: datetime, win_start: str, win_end: str) -> date:
    st = _parse_hhmm_tuple(win_start)
    en = _parse_hhmm_tuple(win_end)
    if st and en and st > en:
        start_t = dt_time(st[0], st[1])
        if local_dt.time() >= start_t:
            return local_dt.date() + timedelta(days=1)
    return local_dt.date()


def _interval_bounds_for_date(
    target_date: date,
    win_start: str,
    win_end: str,
    active_tz: ZoneInfo,
    manual_run: bool = False,
) -> tuple[datetime, datetime, str]:
    st = _parse_hhmm_tuple(win_start)
    en = _parse_hhmm_tuple(win_end)
    if manual_run and en:
        end_local = datetime.combine(target_date, dt_time(en[0], en[1]), tzinfo=active_tz)
        start_local = end_local - timedelta(hours=24)
    elif st and en:
        if st > en:
            start_local = datetime.combine(target_date - timedelta(days=1), dt_time(st[0], st[1]), tzinfo=active_tz)
            end_local = datetime.combine(target_date, dt_time(en[0], en[1]), tzinfo=active_tz)
        elif st < en:
            start_local = datetime.combine(target_date, dt_time(st[0], st[1]), tzinfo=active_tz)
            end_local = datetime.combine(target_date, dt_time(en[0], en[1]), tzinfo=active_tz)
        else:
            start_local = datetime.combine(target_date, dt_time(0, 0), tzinfo=active_tz)
            end_local = start_local + timedelta(days=1)
    else:
        start_local = datetime.combine(target_date, dt_time(0, 0), tzinfo=active_tz)
        end_local = start_local + timedelta(days=1)
    label = f"{start_local.strftime('%d.%m %H:%M')} - {end_local.strftime('%d.%m %H:%M')}"
    return start_local, end_local, label


def _build_available_intervals(
    min_ts: datetime | None,
    max_ts: datetime | None,
    win_start: str,
    win_end: str,
    active_tz: ZoneInfo,
    max_items: int = 7,
    manual_run: bool = False,
) -> list[dict[str, Any]]:
    if min_ts is not None and max_ts is not None:
        min_d = _telemetry_dt_to_interval_date(min_ts.astimezone(active_tz), win_start, win_end)
        max_d = _telemetry_dt_to_interval_date(max_ts.astimezone(active_tz), win_start, win_end)
        if max_d < min_d:
            max_d = min_d
    else:
        max_d = datetime.now(active_tz).date()
        min_d = max_d

    now_local = datetime.now(active_tz)
    items: list[dict[str, Any]] = [
        {
            "key": "last24h",
            "label": "Последние 24 часа",
            "win_start": now_local - timedelta(hours=24),
            "win_end": now_local,
            "plot_start": now_local - timedelta(hours=24),
            "plot_end": now_local,
            "is_rolling": True,
        }
    ]
    cur_d = max_d
    win_items = 0
    while cur_d >= min_d and win_items < max(1, int(max_items)):
        win_s, win_e, label = _interval_bounds_for_date(cur_d, win_start, win_end, active_tz, manual_run=manual_run)
        items.append({
            "key": cur_d.isoformat(),
            "label": label,
            "win_start": win_s,
            "win_end": win_e,
            "plot_start": win_s - timedelta(hours=1),
            "plot_end": win_e + timedelta(hours=1),
            "is_rolling": False,
        })
        cur_d -= timedelta(days=1)
        win_items += 1
    return items


def _svg_speed_style(spd: str) -> tuple[str, str, str]:
    if spd == "turbo":
        return "#fecaca", "#7f1d1d", "T"
    if spd == "high":
        return "#fee2e2", "#ef4444", "H"
    if spd == "medium":
        return "#fef3c7", "#f59e0b", "M"
    if spd == "quiet":
        return "#e0f2fe", "#0ea5e9", "Q"
    return "#dbeafe", "#38bdf8", "L"


def _prepare_co2_svg_points(
    points: list[dict[str, Any]],
    active_tz: ZoneInfo,
    red_ppm: float,
    black_ppm: float = 1350.0,
) -> tuple[list[tuple[datetime, float, bool, str]], float, float]:
    co2_vals: list[float] = []
    local_pts: list[tuple[datetime, float, bool, str]] = []
    for pt in points:
        raw_c = pt.get("co2_ppm")
        if raw_c is None or isinstance(raw_c, bool) or not math.isfinite(float(raw_c)) or float(raw_c) <= 0:
            continue
        c_val = float(raw_c)
        raw_ts = pt.get("ts")
        dt_utc = raw_ts if isinstance(raw_ts, datetime) else parse_utc_dt(raw_ts)
        if dt_utc is None:
            continue
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=timezone.utc)
        dt_loc = dt_utc.astimezone(active_tz)
        is_on = bool(pt.get("is_on", False))
        spd_raw = str(pt.get("applied_speed") or pt.get("target_speed") or "").strip().lower()
        co2_vals.append(c_val)
        local_pts.append((dt_loc, c_val, is_on, spd_raw))

    y_min = max(300.0, math.floor((min(co2_vals + [400.0]) - 50.0) / 100.0) * 100.0)
    y_max = math.ceil((max(co2_vals + [max(red_ppm, black_ppm) + 100.0]) + 50.0) / 100.0) * 100.0
    if y_max <= y_min:
        y_max = y_min + 400.0
    return local_pts, y_min, y_max


def _compute_co2_history_stats(
    local_pts: list[tuple[datetime, float, bool, str]],
    yellow_ppm: float,
    win_start_local: datetime | None,
    win_end_local: datetime | None,
) -> dict[str, str]:
    if win_start_local is not None and win_end_local is not None:
        stat_pts = [p for p in local_pts if win_start_local <= p[0] <= win_end_local]
        if not stat_pts:
            stat_pts = local_pts
    else:
        stat_pts = local_pts

    n_pts = len(stat_pts)
    if n_pts == 0:
        return {"minmax": "—", "green_pct": "—", "on_pct": "—", "count": "0"}
    stat_c = [c for _, c, _, _ in stat_pts]
    in_green = sum(1 for _, c_val, _, _ in stat_pts if c_val < yellow_ppm)
    on_cnt = sum(1 for _, _, is_on, _ in stat_pts if is_on)
    return {
        "minmax": f"{int(round(min(stat_c)))} / {int(round(max(stat_c)))} ppm",
        "green_pct": f"{round(100.0 * in_green / n_pts)}%",
        "on_pct": f"{round(100.0 * on_cnt / n_pts)}%",
        "count": str(n_pts),
    }


def _render_co2_history_svg(
    points: list[dict[str, Any]],
    start_local: datetime,
    end_local: datetime,
    active_tz: ZoneInfo,
    yellow_ppm: float,
    red_ppm: float,
    win_start_local: datetime | None = None,
    win_end_local: datetime | None = None,
    black_ppm: float = 1350.0,
) -> tuple[str, dict[str, str]]:
    w, h = 560.0, 215.0
    ml, mr, mt, mb = 40.0, 12.0, 14.0, 26.0
    pw, ph = w - ml - mr, h - mt - mb
    local_pts, y_min, y_max = _prepare_co2_svg_points(points, active_tz, red_ppm, black_ppm=black_ppm)
    total_sec = max(60.0, (end_local - start_local).total_seconds())

    def sx(dt_val: datetime) -> float:
        ratio = max(0.0, min(1.0, (dt_val - start_local).total_seconds() / total_sec))
        return ml + ratio * pw

    def sy(val: float) -> float:
        return mt + (1.0 - (val - y_min) / (y_max - y_min)) * ph

    svg_parts: list[str] = [
        f'<svg viewBox="0 0 {int(w)} {int(h)}" width="100%" style="display:block;height:auto" role="img" aria-label="График CO2">',
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#e1e4e8" stroke-width="1"/>',
    ]

    band_h = 6.0
    for idx, (dt_loc, _, is_on, spd) in enumerate(local_pts):
        if not is_on:
            continue
        dt_next = min(end_local, local_pts[idx + 1][0]) if idx + 1 < len(local_pts) else min(end_local, dt_loc + timedelta(minutes=10))
        x1, x2 = sx(dt_loc), sx(dt_next)
        if x2 > x1:
            bg_fill, bar_fill, _ = _svg_speed_style(spd)
            svg_parts.append(f'<rect x="{x1:.1f}" y="{mt:.1f}" width="{x2 - x1:.1f}" height="{ph:.1f}" fill="{bg_fill}" opacity="0.65"/>')
            svg_parts.append(f'<rect x="{x1:.1f}" y="{mt:.1f}" width="{x2 - x1:.1f}" height="{band_h:.1f}" fill="{bar_fill}" opacity="0.9"/>')

    y_yel, y_bot = sy(yellow_ppm), sy(y_min)
    svg_parts.append(f'<rect x="{ml:.1f}" y="{y_yel:.1f}" width="{pw:.1f}" height="{max(1.0, y_bot - y_yel):.1f}" fill="#dcfce7" opacity="0.55"/>')

    step_y = 200.0 if (y_max - y_min) <= 1200.0 else 400.0
    y_tick = y_min
    while y_tick <= y_max + 1e-6:
        yy = sy(y_tick)
        svg_parts.append(f'<line x1="{ml:.1f}" y1="{yy:.1f}" x2="{ml + pw:.1f}" y2="{yy:.1f}" stroke="#e5e8ec" stroke-width="0.8"/>')
        svg_parts.append(f'<text x="{ml - 4:.1f}" y="{yy + 3:.1f}" text-anchor="end" font-size="9.5" fill="#57606a">{int(round(y_tick))}</text>')
        y_tick += step_y

    for step_i in range(5):
        frac = step_i / 4.0
        dt_tick = start_local + timedelta(seconds=total_sec * frac)
        xx = ml + pw * frac
        svg_parts.append(f'<line x1="{xx:.1f}" y1="{mt:.1f}" x2="{xx:.1f}" y2="{mt + ph:.1f}" stroke="#eef1f4" stroke-width="0.8"/>')
        anchor = "start" if step_i == 0 else ("end" if step_i == 4 else "middle")
        svg_parts.append(f'<text x="{xx:.1f}" y="{mt + ph + 15:.1f}" text-anchor="{anchor}" font-size="9.5" fill="#57606a">{dt_tick.strftime("%H:%M")}</text>')

    for bnd_dt in (win_start_local, win_end_local):
        if bnd_dt is not None and start_local < bnd_dt < end_local:
            bx = sx(bnd_dt)
            svg_parts.append(f'<line x1="{bx:.1f}" y1="{mt:.1f}" x2="{bx:.1f}" y2="{mt + ph:.1f}" stroke="#94a3b8" stroke-width="1" stroke-dasharray="3,3"/>')

    y_red = sy(red_ppm)
    y_blk = sy(black_ppm)
    svg_parts.append(f'<line x1="{ml:.1f}" y1="{y_yel:.1f}" x2="{ml + pw:.1f}" y2="{y_yel:.1f}" stroke="#ca8a04" stroke-width="1.2" stroke-dasharray="4,3"/>')
    svg_parts.append(f'<line x1="{ml:.1f}" y1="{y_red:.1f}" x2="{ml + pw:.1f}" y2="{y_red:.1f}" stroke="#dc2626" stroke-width="1.2" stroke-dasharray="4,3"/>')
    svg_parts.append(f'<line x1="{ml:.1f}" y1="{y_blk:.1f}" x2="{ml + pw:.1f}" y2="{y_blk:.1f}" stroke="#1f2328" stroke-width="1.2" stroke-dasharray="4,3"/>')

    if local_pts:
        last_marker_x = -999.0
        prev_mode_key: tuple[bool, str] | None = None
        for dt_loc, _, is_on, spd in local_pts:
            cur_mode_key = (is_on, spd if is_on else "off")
            if prev_mode_key is not None and cur_mode_key != prev_mode_key:
                mx = sx(dt_loc)
                _, bar_fill, lbl = _svg_speed_style(spd)
                m_color = bar_fill if is_on else "#64748b"
                m_lbl = lbl if is_on else "OFF"
                svg_parts.append(f'<line x1="{mx:.1f}" y1="{mt + band_h:.1f}" x2="{mx:.1f}" y2="{mt + ph:.1f}" stroke="{m_color}" stroke-width="0.9" stroke-dasharray="2,2" opacity="0.75"/>')
                if mx - last_marker_x >= 16.0 and mx <= (ml + pw - 10.0):
                    svg_parts.append(f'<text x="{mx + 2:.1f}" y="{mt + band_h + 9:.1f}" font-size="8.5" font-weight="600" fill="{m_color}">{m_lbl}</text>')
                    last_marker_x = mx
            prev_mode_key = cur_mode_key

        poly_coords = " ".join(f"{sx(dt_loc):.1f},{sy(c_val):.1f}" for dt_loc, c_val, _, _ in local_pts)
        svg_parts.append(f'<polyline fill="none" stroke="#1d4ed8" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="{poly_coords}"/>')
        pt_r = "3.5" if len(local_pts) <= 5 else "2.2"
        for dt_loc, c_val, _, _ in local_pts:
            svg_parts.append(f'<circle cx="{sx(dt_loc):.1f}" cy="{sy(c_val):.1f}" r="{pt_r}" fill="#1d4ed8"/>')

    svg_parts.append("</svg>")
    stats = _compute_co2_history_stats(local_pts, yellow_ppm, win_start_local, win_end_local)
    return "".join(svg_parts), stats


def _render_history_tab(
    user_id: str,
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    q_params: dict[str, str],
    active_tz: ZoneInfo,
    load_bounds_fn: Any = None,
    load_range_fn: Any = None,
    preloaded_bounds: tuple[Any, Any] | None = None,
) -> str:
    ordered, selected_dev, dev_id = _select_active_device(devices, str(q_params.get("device_id") or ""))
    if not selected_dev:
        return _render_no_devices_notice()

    rule = rules_by_id.get(dev_id) or {}
    win_start = normalize_hhmm(rule.get("window_start"))
    win_end = normalize_hhmm(rule.get("window_end"))
    manual_run = bool(rule.get("manual_run", False))

    bounds_loader = load_bounds_fn or load_co2_telemetry_bounds
    range_loader = load_range_fn or load_co2_telemetry_range
    min_ts, max_ts = preloaded_bounds if preloaded_bounds is not None else bounds_loader(user_id, dev_id, wait_timeout=1.5)
    def _has_valid_co2(pts: list[dict[str, Any]]) -> bool:
        for p in pts:
            v = p.get("co2_ppm")
            if v is None or isinstance(v, bool):
                continue
            try:
                if math.isfinite(float(v)) and float(v) > 0:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    intervals = _build_available_intervals(min_ts, max_ts, win_start, win_end, active_tz, max_items=7, manual_run=manual_run)
    req_int = str(q_params.get("interval") or q_params.get("date") or "").strip()
    rolling_int = next((it for it in intervals if it.get("is_rolling")), intervals[0])
    default_win_int = next((it for it in intervals if not it.get("is_rolling")), rolling_int)

    if req_int:
        selected_int = next((it for it in intervals if it["key"] == req_int), default_win_int)
        points = range_loader(
            user_id,
            dev_id,
            selected_int["plot_start"].astimezone(timezone.utc),
            selected_int["plot_end"].astimezone(timezone.utc),
            wait_timeout=2.0,
        )
    else:
        selected_int = default_win_int
        points = range_loader(
            user_id,
            dev_id,
            selected_int["plot_start"].astimezone(timezone.utc),
            selected_int["plot_end"].astimezone(timezone.utc),
            wait_timeout=2.0,
        )
        if not _has_valid_co2(points) and selected_int["key"] != rolling_int["key"]:
            r_points = range_loader(
                user_id,
                dev_id,
                rolling_int["plot_start"].astimezone(timezone.utc),
                rolling_int["plot_end"].astimezone(timezone.utc),
                wait_timeout=2.0,
            )
            if _has_valid_co2(r_points):
                selected_int = rolling_int
                points = r_points

    win_s = selected_int["win_start"]
    win_e = selected_int["win_end"]
    plot_s = selected_int["plot_start"]
    plot_e = selected_int["plot_end"]

    try:
        yellow_ppm = float(rule.get("yellow_ppm") if rule.get("yellow_ppm") is not None else 700.0)
    except (ValueError, TypeError):
        yellow_ppm = 700.0
    try:
        red_ppm = float(rule.get("red_ppm") if rule.get("red_ppm") is not None else 1100.0)
    except (ValueError, TypeError):
        red_ppm = 1100.0
    if not math.isfinite(yellow_ppm) or yellow_ppm <= 0:
        yellow_ppm = 700.0
    if not math.isfinite(red_ppm) or red_ppm <= yellow_ppm:
        red_ppm = max(1100.0, yellow_ppm + 200.0)
    try:
        black_ppm = float(rule.get("black_ppm") if rule.get("black_ppm") is not None else CO2_BLACK_PPM)
    except (ValueError, TypeError):
        black_ppm = float(CO2_BLACK_PPM)
    if not math.isfinite(black_ppm) or black_ppm <= red_ppm:
        black_ppm = max(float(CO2_BLACK_PPM), red_ppm + 50.0)

    dev_options = []
    for d in ordered:
        did = str(d.get("id") or "").strip()
        dname = str(d.get("name") or did or "Prana").strip()
        sel = "selected" if did == dev_id else ""
        dev_options.append(f'<option value="{html.escape(did)}" {sel}>{html.escape(dname)}</option>')

    int_options = []
    for it in intervals:
        sel = "selected" if it["key"] == selected_int["key"] else ""
        int_options.append(f'<option value="{html.escape(it["key"])}" {sel}>{html.escape(it["label"])}</option>')

    filter_html = f"""<form method="get" action="/settings" class="hist-box">
<input type="hidden" name="tab" value="history">
<div style="display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap">
  <div style="flex:1;min-width:150px">
    <label for="hist_dev" style="margin-top:0">Рекуператор</label>
    <select id="hist_dev" name="device_id" onchange="this.form.submit()">{"".join(dev_options)}</select>
  </div>
  <div style="flex:1;min-width:170px">
    <label for="hist_interval" style="margin-top:0">Интервал телеметрии</label>
    <select id="hist_interval" name="interval" onchange="this.form.submit()">{"".join(int_options)}</select>
  </div>
</div>
<noscript><button type="submit" style="margin-top:8px">Показать</button></noscript>
</form>"""

    win_desc = f"вручную до {win_end}" if (manual_run and win_end) else (f"{win_start}–{win_end}" if (win_start and win_end) else "24/7")
    if selected_int.get("is_rolling"):
        sub_html = (
            f'<div class="hist-sub">Интервал: <code>{html.escape(selected_int["label"])}</code> '
            f'(скользящее окно 24 ч, пороги {int(round(yellow_ppm))} / {int(round(red_ppm))} / {int(round(black_ppm))} ppm)</div>'
        )
    else:
        sub_html = (
            f'<div class="hist-sub">Интервал: <code>{html.escape(selected_int["label"])}</code> '
            f'(масштаб ±1 ч, окно {html.escape(win_desc)}, пороги {int(round(yellow_ppm))} / {int(round(red_ppm))} / {int(round(black_ppm))} ppm)</div>'
        )

    if not _has_valid_co2(points):
        chart_html = '<div class="hist-chart-wrap"><p class="meta" style="margin:12px 4px">Нет данных телеметрии за выбранный интервал.</p></div>'
        stats = {"minmax": "—", "green_pct": "—", "on_pct": "—", "count": "0"}
    else:
        svg_html, stats = _render_co2_history_svg(
            points,
            plot_s,
            plot_e,
            active_tz,
            yellow_ppm,
            red_ppm,
            win_start_local=None if manual_run else win_s,
            win_end_local=win_e,
            black_ppm=black_ppm,
        )
        chart_html = (
            '<div class="hist-chart-wrap">'
            f'{svg_html}'
            '<div class="hist-legend">'
            '<span><i class="leg-sw" style="background:#1d4ed8"></i>CO₂ (ppm)</span>'
            '<span><i class="leg-sw" style="background:#ca8a04"></i>Жёлтый</span>'
            '<span><i class="leg-sw" style="background:#dc2626"></i>Красный</span>'
            '<span><i class="leg-sw" style="background:#1f2328"></i>Чёрный</span>'
            '<span><i class="leg-sw" style="background:#38bdf8"></i>low</span>'
            '<span><i class="leg-sw" style="background:#f59e0b"></i>medium</span>'
            '<span><i class="leg-sw" style="background:#ef4444"></i>high</span>'
            '<span><i class="leg-sw" style="background:#7f1d1d"></i>turbo</span>'
            '</div></div>'
        )

    stats_html = (
        '<div class="hist-stats">'
        f'<div class="stat-card"><div class="stat-lbl">CO₂ мин / макс</div><div class="stat-val">{html.escape(stats["minmax"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">В зелёной зоне</div><div class="stat-val">{html.escape(stats["green_pct"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">Работа ON</div><div class="stat-val">{html.escape(stats["on_pct"])}</div></div>'
        f'<div class="stat-card"><div class="stat-lbl">Точек</div><div class="stat-val">{html.escape(stats["count"])}</div></div>'
        '</div>'
    )
    return filter_html + sub_html + chart_html + stats_html


def _toast_html(kind: str, msg: str) -> str:
    k = "err" if kind == "err" else ("warn" if kind == "warn" else "ok")
    return (
        '<div class="toast-wrap" role="status" aria-live="polite">'
        f'<div class="toast {k}" data-toast-kind="{k}">'
        f'<span>{html.escape(msg)}</span>'
        '<button type="button" class="toast-close" aria-label="Закрыть">&times;</button>'
        '</div></div>'
    )


_WEATHER_CONDITIONS_RU = {
    "clear-night": "Ясно (ночь)",
    "cloudy": "Облачно",
    "exceptional": "Особые условия",
    "fog": "Туман",
    "hail": "Град",
    "lightning": "Гроза",
    "lightning-rainy": "Гроза с дождём",
    "partlycloudy": "Переменная облачность",
    "pouring": "Ливень",
    "rainy": "Дождь",
    "snowy": "Снег",
    "snowy-rainy": "Дождь со снегом",
    "sunny": "Ясно",
    "windy": "Ветрено",
    "windy-variant": "Ветрено",
}


def _render_weather_tab(
    store: Any,
    ha_catalog: dict[str, Any] | None,
    active_tz: Any = None,
) -> str:
    from local_storage import resolve_effective_season
    w_cfg = store.get_weather_config()
    s_cfg = store.get_season_config()
    now_local = datetime.now(active_tz) if active_tz is not None else datetime.now(timezone.utc)
    eff_season, season_note = resolve_effective_season(s_cfg, now_local)

    src = str(w_cfg.get("source") or "none")
    is_ignored = src == "none"
    ui_src = str(w_cfg.get("last_source") or "sensor") if is_ignored else src
    if ui_src not in ("sensor", "weather", "manual"):
        ui_src = "sensor"
    eid = str(w_cfg.get("entity_id") or "")
    manual_t = float(w_cfg.get("manual_temp_c") or 18.0)

    cat = ha_catalog if isinstance(ha_catalog, dict) else {}
    sensors = list(cat.get("temperature_sensors") or [])
    weathers = list(cat.get("weather_entities") or [])

    cur_temp: float | None = None
    weather_details_html = ""
    if not is_ignored:
        if src == "manual":
            cur_temp = manual_t
            weather_details_html = (
                '<div class="section-box" style="margin-bottom:12px;">'
                '<div class="section-title">Текущая погода (ручной ввод)</div>'
                f'<div><b>{cur_temp:.1f} °C</b></div></div>'
            )
        elif src == "sensor":
            found = next((x for x in sensors if x.get("entity_id") == eid), None)
            if found and found.get("temperature") is not None:
                cur_temp = float(found["temperature"])
                weather_details_html = (
                    '<div class="section-box" style="margin-bottom:12px;">'
                    '<div class="section-title">Текущая погода (датчик)</div>'
                    f'<div><b>{cur_temp:.1f} °C</b> (<code>{html.escape(eid)}</code>)</div></div>'
                )
            elif eid:
                weather_details_html = (
                    '<div class="section-box" style="margin-bottom:12px;">'
                    '<div class="section-title">Текущая погода</div>'
                    f'<div class="warn-txt">Датчик <code>{html.escape(eid)}</code> недоступен — погодная автоматика пропускается.</div></div>'
                )
        elif src == "weather":
            found_w = next((x for x in weathers if x.get("entity_id") == eid), None)
            if found_w and found_w.get("temperature") is not None:
                cur_temp = float(found_w["temperature"])
                cond_raw = str(found_w.get("state") or "").strip().lower()
                cond_ru = _WEATHER_CONDITIONS_RU.get(cond_raw, cond_raw or "—")
                chips = [f"<b>{cur_temp:.1f} °C</b>", html.escape(cond_ru)]
                if found_w.get("humidity") is not None:
                    chips.append(f"Влажность: {float(found_w['humidity']):.0f}%")
                if found_w.get("pressure") is not None:
                    p_u = str(found_w.get("pressure_unit") or "гПа").replace("hPa", "гПа")
                    chips.append(f"Давление: {float(found_w['pressure']):.0f} {html.escape(p_u)}")
                if found_w.get("wind_speed") is not None:
                    w_u = str(found_w.get("wind_speed_unit") or "м/с")
                    chips.append(f"Ветер: {float(found_w['wind_speed']):.1f} {html.escape(w_u)}")
                weather_details_html = (
                    '<div class="section-box" style="margin-bottom:12px;">'
                    '<div class="section-title">Текущая погода</div>'
                    f'<div>{" · ".join(chips)}</div></div>'
                )
            elif eid:
                weather_details_html = (
                    '<div class="section-box" style="margin-bottom:12px;">'
                    '<div class="section-title">Текущая погода</div>'
                    f'<div class="warn-txt">Прогноз <code>{html.escape(eid)}</code> недоступен — погодная автоматика пропускается.</div></div>'
                )

    def _build_opts(items: list[dict[str, Any]], selected_id: str, empty_lbl: str) -> str:
        opts = [f'<option value="">{html.escape(empty_lbl)}</option>']
        seen = set()
        for it in items:
            it_id = str(it.get("entity_id") or "")
            if not it_id:
                continue
            seen.add(it_id)
            t_v = it.get("temperature")
            t_sfx = f" ({float(t_v):.1f} °C)" if t_v is not None else " (н/д)"
            lbl = f"{it.get('name') or it_id} [{it_id}]{t_sfx}"
            sel = " selected" if it_id == selected_id else ""
            opts.append(f'<option value="{html.escape(it_id, quote=True)}"{sel}>{html.escape(lbl)}</option>')
        if selected_id and selected_id not in seen:
            opts.append(f'<option value="{html.escape(selected_id, quote=True)}" selected>{html.escape(selected_id)} (не найден в HA)</option>')
        return "".join(opts)

    sensor_opts = _build_opts(sensors, eid if ui_src == "sensor" else "", "— Выберите температурный датчик —")
    weather_opts = _build_opts(weathers, eid if ui_src == "weather" else "", "— Выберите встроенный прогноз HA —")

    src_opts = "".join(
        f'<option value="{k}"{" selected" if ui_src == k else ""}>{html.escape(lbl)}</option>'
        for k, lbl in (
            ("sensor", "Физический датчик (sensor.*)"),
            ("weather", "Прогноз HA (weather.*)"),
            ("manual", "Ручной ввод (°C)"),
        )
    )

    def _speed_opts(sel_val: str, items: tuple[tuple[str, str], ...]) -> str:
        return "".join(
            f'<option value="{k}"{" selected" if sel_val == k else ""}>{html.escape(lbl)}</option>'
            for k, lbl in items
        )

    min_spd_opts = _speed_opts(
        str(w_cfg.get("limit_min_speed") or "quiet"),
        (("quiet", "Тихая (quiet)"), ("low", "Низкая (low)"), ("medium", "Средняя (medium)"), ("high", "Высокая (high)")),
    )
    max_spd_opts = _speed_opts(
        str(w_cfg.get("comfort_max_speed") or "high"),
        (("low", "Низкая (low)"), ("medium", "Средняя (medium)"), ("high", "Высокая (high)"), ("turbo", "Турбо (turbo)")),
    )

    disp_sensor = "block" if ui_src == "sensor" else "none"
    disp_weather = "block" if ui_src == "weather" else "none"
    disp_manual = "block" if ui_src == "manual" else "none"
    dis_attr = " disabled" if is_ignored else ""
    dis_cls = " weather-disabled" if is_ignored else ""

    dev_ctrl_on = bool(w_cfg.get("device_ctrl_enabled", False))
    limit_on = bool(w_cfg.get("limit_enabled", False))
    comfort_on = bool(w_cfg.get("comfort_enabled", False))

    season_hint = f"Активный сезон: <b>{html.escape(season_note)}</b>."
    if eff_season is None:
        season_hint += ' <span class="warn-txt">Для сезонных правил выберите сезон вручную на вкладке «Управление» или задайте даты в «Настройках».</span>'

    return f"""
    <div class="card">
      <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
        <h2 style="margin:0">Погода</h2>
        <span class="meta" style="margin:0">{season_hint}</span>
      </div>
      {weather_details_html}
      <form method="post" action="/settings?tab=settings&section=weather">
        <input type="hidden" name="action" value="save_weather">
        <label class="chk" style="margin:0 0 12px 0;">
          <input type="checkbox" name="weather_ignore" id="chk-weather-ignore" value="1"{' checked' if is_ignored else ''} onchange="onWeatherIgnoreChange(this)">
          <span>Не учитывать</span>
        </label>
        <div id="weather-form-body" class="{dis_cls}">
          <div class="section-box" style="margin-bottom:12px;">
            <div class="section-title">Источник данных</div>
            <div class="grid2">
              <div class="field-row">
                <label for="sel-weather-source">Тип источника</label>
                <select name="weather_source" id="sel-weather-source" onchange="onWeatherSourceChange(this)"{dis_attr}>{src_opts}</select>
              </div>
              <div class="field-row" id="weather-sensor-wrap" style="display:{disp_sensor};">
                <label for="sel-weather-sensor">Сущность HA</label>
                <select name="weather_sensor_entity" id="sel-weather-sensor"{dis_attr}>{sensor_opts}</select>
              </div>
              <div class="field-row" id="weather-forecast-wrap" style="display:{disp_weather};">
                <label for="sel-weather-forecast">Сущность HA</label>
                <select name="weather_forecast_entity" id="sel-weather-forecast"{dis_attr}>{weather_opts}</select>
              </div>
              <div class="field-row" id="weather-manual-wrap" style="display:{disp_manual};">
                <label for="inp-weather-manual">Температура (°C)</label>
                <input type="number" name="weather_manual_temp_c" id="inp-weather-manual" step="0.5" min="-40" max="55" value="{float(w_cfg['manual_temp_c']):.1f}"{dis_attr}>
              </div>
            </div>
          </div>

          <div class="section-box" style="margin-bottom:12px;">
            <label class="chk" style="margin:0 0 10px 0;">
              <input type="checkbox" name="weather_device_ctrl_enabled" id="chk-weather-devctrl" value="1"{' checked' if dev_ctrl_on else ''} onchange="onWeatherBlockToggle('chk-weather-devctrl','weather-devctrl-fields')"{dis_attr}>
              <span class="section-title" style="margin:0">Управление устройством</span>
            </label>
            <div id="weather-devctrl-fields" class="grid2{' weather-disabled' if not dev_ctrl_on else ''}">
              <div class="field-row">
                <label for="inp-heater-below">Автоматическое включение догрева при температуре ниже, чем (°C)</label>
                <input type="number" id="inp-heater-below" name="weather_heater_below_c" step="0.5" min="-30" max="25" value="{float(w_cfg['heater_below_c']):.1f}"{dis_attr or (' disabled' if not dev_ctrl_on else '')}>
              </div>
              <div class="field-row">
                <label for="inp-winter-below">Автоматическое включение зимнего режима при температуре ниже, чем (°C)</label>
                <input type="number" id="inp-winter-below" name="weather_winter_below_c" step="0.5" min="-30" max="20" value="{float(w_cfg['winter_below_c']):.1f}"{dis_attr or (' disabled' if not dev_ctrl_on else '')}>
              </div>
            </div>
            <p class="hint" style="margin-bottom:0;">Отключение догрева и зимнего режима происходит с гистерезисом +2.0 °C выше порога включения.</p>
          </div>

          <div class="section-box" style="margin-bottom:12px;">
            <label class="chk" style="margin:0 0 10px 0;">
              <input type="checkbox" name="weather_limit_enabled" id="chk-weather-limit" value="1"{' checked' if limit_on else ''} onchange="onWeatherBlockToggle('chk-weather-limit','weather-limit-fields')"{dis_attr}>
              <span class="section-title" style="margin:0">Ограничение скорости</span>
            </label>
            <div id="weather-limit-fields" class="{'weather-disabled' if not limit_on else ''}">
              <div class="grid2">
                <div class="field-row">
                  <label for="inp-lim-winter">Ограничение скорости зимой при температуре ниже, чем (°C)</label>
                  <input type="number" id="inp-lim-winter" name="weather_limit_winter_below_c" step="0.5" min="-40" max="20" value="{float(w_cfg['limit_winter_below_c']):.1f}"{dis_attr or (' disabled' if not limit_on else '')}>
                </div>
                <div class="field-row">
                  <label for="inp-lim-summer">Ограничение скорости летом при температуре выше, чем (°C)</label>
                  <input type="number" id="inp-lim-summer" name="weather_limit_summer_above_c" step="0.5" min="15" max="50" value="{float(w_cfg['limit_summer_above_c']):.1f}"{dis_attr or (' disabled' if not limit_on else '')}>
                </div>
                <div class="field-row">
                  <label for="inp-lim-step">Снижать скорость на (ступеней)</label>
                  <input type="number" id="inp-lim-step" name="weather_limit_step" step="1" min="1" max="4" value="{int(w_cfg['limit_step'])}"{dis_attr or (' disabled' if not limit_on else '')}>
                </div>
                <div class="field-row">
                  <label for="sel-lim-min">Но не ниже, чем</label>
                  <select id="sel-lim-min" name="weather_limit_min_speed"{dis_attr or (' disabled' if not limit_on else '')}>{min_spd_opts}</select>
                </div>
              </div>
            </div>
            <p class="hint" style="margin-bottom:0;">При достижении критического уровня CO₂ (<code>black_ppm</code>) ограничение скорости игнорируется.</p>
          </div>

          <div class="section-box" style="margin-bottom:12px;">
            <label class="chk" style="margin:0 0 10px 0;">
              <input type="checkbox" name="weather_comfort_enabled" id="chk-weather-comfort" value="1"{' checked' if comfort_on else ''} onchange="onWeatherBlockToggle('chk-weather-comfort','weather-comfort-fields')"{dis_attr}>
              <span class="section-title" style="margin:0">Комфорт</span>
            </label>
            <div id="weather-comfort-fields" class="{'weather-disabled' if not comfort_on else ''}">
              <div class="grid2">
                <div class="field-row">
                  <label for="inp-comf-winter">Увеличивать скорость зимой при температуре выше, чем (°C)</label>
                  <input type="number" id="inp-comf-winter" name="weather_comfort_winter_above_c" step="0.5" min="-20" max="30" value="{float(w_cfg['comfort_winter_above_c']):.1f}"{dis_attr or (' disabled' if not comfort_on else '')}>
                </div>
                <div class="field-row">
                  <label for="inp-comf-summer">Увеличивать скорость летом при температуре ниже, чем (°C)</label>
                  <input type="number" id="inp-comf-summer" name="weather_comfort_summer_below_c" step="0.5" min="5" max="35" value="{float(w_cfg['comfort_summer_below_c']):.1f}"{dis_attr or (' disabled' if not comfort_on else '')}>
                </div>
                <div class="field-row">
                  <label for="inp-comf-step">Увеличивать скорость на (ступеней)</label>
                  <input type="number" id="inp-comf-step" name="weather_comfort_step" step="1" min="1" max="4" value="{int(w_cfg['comfort_step'])}"{dis_attr or (' disabled' if not comfort_on else '')}>
                </div>
                <div class="field-row">
                  <label for="sel-comf-max">Но не выше, чем</label>
                  <select id="sel-comf-max" name="weather_comfort_max_speed"{dis_attr or (' disabled' if not comfort_on else '')}>{max_spd_opts}</select>
                </div>
              </div>
            </div>
          </div>
        </div>
        <button type="submit" class="btn-primary">Сохранить настройки погоды</button>
      </form>
    </div>
    """

# BUILD_END: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/settings_ui.py | add log health badge, manual_run UI, SVG window_end, and #appConfirmModal
