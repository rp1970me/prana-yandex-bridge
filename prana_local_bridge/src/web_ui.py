# FILE_BUILD: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/web_ui.py
import html
import json
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from typing import Any

from automation import apply_prana_command
from config import ADDON_VERSION, SANDBOX_MODE, SUPPORTED_TIMEZONES
from ha_client import DeviceGateway
from local_auth import (
    build_ha_authorize_url,
    is_request_authenticated,
    render_auth_error_page,
)
from local_storage import (
    normalize_mmdd,
    resolve_effective_season,
    resolve_instance_info,
    StateStore,
    clear_logs,
    compute_next_window_boundary_utc,
    device_row_to_ui_dict,
    get_daily_log_health,
)
from settings_ui import (
    _html_page,
    _render_control_tab,
    _load_onboarding_html,
    _render_history_tab,
    _render_profiles_tab,
    _render_timezone_select,
    _render_weather_tab,
    _select_active_device,
    _fmt_local_ts,
    _toast_html,
)
from utils import apply_ingress_prefix, extract_ingress_path, normalize_hhmm, safe_float, safe_int
from validator import validate_room_settings

_PAIR_ROLES = (
    ("supply_fan", "Приточный вентилятор (supply_fan)", "prana", ("fan",)),
    ("extract_fan", "Вытяжной вентилятор (extract_fan)", "prana", ("fan",)),
    ("heater_switch", "Мини-догрев (heater_switch)", "prana", ("switch",)),
    ("bound_switch", "Связанное управление (bound_switch)", "prana", ("switch",)),
    ("winter_switch", "Зимний режим (winter_switch)", "prana", ("switch",)),
    ("outside_temp_sensor", "Уличная температура (outside_temp_sensor)", "prana", ("sensor",)),
    ("co2_sensor", "Датчик CO2 (co2_sensor)", "sensor", ("sensor",)),
    ("temperature_sensor", "Датчик температуры (temperature_sensor)", "sensor", ("sensor",)),
    ("humidity_sensor", "Датчик влажности (humidity_sensor)", "sensor", ("sensor",)),
)


def _load_ui_context(store: StateStore) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]], Any, str]:
    rows = store.list_device_states()
    devices = [device_row_to_ui_dict(r) for r in rows]
    rules_by_id: dict[str, dict[str, Any]] = {}
    lookahead_by_id: dict[str, dict[str, Any]] = {}
    for dev in devices:
        did = str(dev["id"])
        rules_by_id[did] = store.get_or_default_rule(did, device_name=str(dev.get("name") or did), ensure_row=False)
        lookahead_by_id[did] = store.get_lookahead_state(did) or {}
    tz_name = store.get_tz_name()
    active_tz = store.get_tz()
    return devices, rules_by_id, lookahead_by_id, active_tz, tz_name




def _render_sys_log_health_badge(health: dict[str, Any], tz: Any) -> tuple[str, str]:
    status = str(health.get("status") or "healthy")
    ev = health.get("event")
    if status not in ("error", "warn") or not isinstance(ev, dict):
        return '<span class="badge on" style="margin-left:8px;">Система: ОК</span>', ""
    is_err = status == "error"
    badge_cls = "err" if is_err else "vac"
    badge_lbl = "Система: Ошибки" if is_err else "Система: Предупреждения"
    pop_cls = "diff-pop err" if is_err else "diff-pop"
    ev_name = str(ev.get("event") or "log")
    ev_lvl = str(ev.get("level") or status).upper()
    ev_ts = _fmt_local_ts(ev.get("ts"), tz)
    ev_data = ev.get("details") if isinstance(ev.get("details"), dict) else ev.get("data")
    data_line = ""
    if isinstance(ev_data, dict) and ev_data:
        data_line = f'<div>Детали: <code>{html.escape(json.dumps(ev_data, ensure_ascii=False))}</code></div>'
    badge_html = (
        f'<button type="button" class="badge {badge_cls} badge-btn{(" err" if is_err else "")}" style="margin-left:8px;" aria-expanded="false" '
        'onclick="toggleLogHealthPop(this,\'sysLogHealthPop\');">'
        f"{badge_lbl} &#9662;</button>"
    )
    pop_html = (
        f'<div id="sysLogHealthPop" class="{pop_cls}">'
        f'<div><b>Системное событие ({html.escape(ev_lvl)}):</b> <code>{html.escape(ev_name)}</code> · {html.escape(ev_ts)}</div>'
        f"{data_line}"
        "</div>"
    )
    return badge_html, pop_html


def _render_nav_header(active_tab: str, req_dev_id: str, instance_name: str = "", sys_log_badge: str = "", sys_log_pop: str = "") -> str:
    dev_q = f"&device_id={urllib.parse.quote(req_dev_id)}" if req_dev_id else ""
    tabs = [
        ("control", "Управление"),
        ("history", "История"),
        ("settings", "Настройки"),
    ]
    nav_links = []
    for key, label in tabs:
        cls = "tab active" if active_tab == key else "tab"
        pwa_hide = ' data-pwa-hide="1"' if key == "settings" else ""
        href_q = f"/settings?tab={key}" if key == "settings" else f"/settings?tab={key}{dev_q}"
        nav_links.append(f'<a class="{cls}" data-testid="nav-tab-{key}"{pwa_hide} href="{href_q}">{html.escape(label)}</a>')
    nav_links.append(f'<a class="tab" data-testid="nav-tab-help" data-pwa-hide="1" href="/settings?tab=settings&help=1{dev_q}" title="Справка">?</a>')
    ver_raw = str(ADDON_VERSION or "").strip()
    ver_base = (ver_raw if ver_raw.startswith("v") else f"v{ver_raw}") if ver_raw else ""
    ver_label = f"{ver_base} (SB)" if (ver_base and SANDBOX_MODE) else ("(SB)" if SANDBOX_MODE else ver_base)
    ver_bg = "#f59e0b" if SANDBOX_MODE else "#eef2ff"
    ver_fg = "#111" if SANDBOX_MODE else "#3730a3"
    ver_badge = (
        f'<span style="padding:2px 7px;border-radius:4px;background:{ver_bg};color:{ver_fg};font-size:11px;font-weight:600;white-space:nowrap;">{html.escape(ver_label)}</span>'
        if ver_label else ""
    )
    inst_s = str(instance_name or "").strip()
    inst_badge = (
        f'<span style="padding:2px 7px;border-radius:4px;background:#e5e7eb;color:#111;font-size:11px;font-weight:600;white-space:nowrap;">{html.escape(inst_s)}</span>'
        if inst_s else ""
    )
    tb_cls = "topbar settings-topbar" if active_tab == "settings" else "topbar"
    return (
        f'<div class="{tb_cls}">'
        f'<div class="brand" data-pwa-hide="1"><img src="/prana-192.png" alt="Prana" class="brand-ico"><span>Prana Local</span>{ver_badge}{inst_badge}{sys_log_badge}</div>'
        f'<div class="tabs">{"".join(nav_links)}</div>'
        "</div>"
        f"{sys_log_pop}"
    )


def _render_ha_pair_settings_tab(
    devices: list[dict[str, Any]],
    rules_by_id: dict[str, dict[str, Any]],
    lookahead_by_id: dict[str, dict[str, Any]],
    active_tz: Any,
    tz_name: str,
    gateway: DeviceGateway,
    req_dev_id: str,
    area_filter: str = "",
    store: StateStore | None = None,
) -> str:
    ha_error = ""
    try:
        catalog = gateway.list_available_devices()
    except Exception as exc:
        catalog = {"prana_devices": [], "co2_devices": [], "areas": []}
        ha_error = f"Не удалось получить список устройств из Home Assistant: {exc}"

    prana_devs = list(catalog.get("prana_devices") or [])
    co2_devs = list(catalog.get("co2_devices") or [])
    areas = list(catalog.get("areas") or [])

    ordered, active_dev, selected_id = _select_active_device(devices, req_dev_id)

    req_clean = str(req_dev_id or "").strip()
    if req_clean == "__new__":
        view_mode = "new"
        editing_dev = None
    elif req_clean and req_clean != "__all__" and active_dev and str(active_dev.get("id") or "") == req_clean:
        view_mode = "edit"
        editing_dev = active_dev
    else:
        view_mode = "all"
        editing_dev = None

    room_opts = [
        f'<option value="__all__"{" selected" if view_mode == "all" else ""}>Все настроенные пары ({len(ordered)})</option>',
        f'<option value="__new__"{" selected" if view_mode == "new" else ""}>+ Новая пара</option>',
    ]
    for d in ordered:
        did = str(d["id"])
        sel = " selected" if view_mode == "edit" and editing_dev and did == str(editing_dev["id"]) else ""
        room_opts.append(f'<option value="{html.escape(did, quote=True)}"{sel}>{html.escape(str(d.get("name") or did))}</option>')

    err_banner = f'<div class="banner-warn">{html.escape(ha_error)}</div>' if ha_error else ""

    if view_mode == "all":
        if ordered:
            pair_rows = []
            for d in ordered:
                did = str(d["id"])
                dname = str(d.get("name") or did)
                p_name = str(d.get("prana_ha_device_name") or d.get("prana_ha_device_id") or "—")
                s_name = str(d.get("sensor_ha_device_name") or d.get("sensor_ha_device_id") or "Не привязан")
                pair_rows.append(
                    '<div class="pair-item">'
                    '<div class="pair-info">'
                    f'<div class="pair-title">{html.escape(dname)}</div>'
                    f'<div class="pair-meta">Prana: <code>{html.escape(p_name)}</code> · CO₂: <code>{html.escape(s_name)}</code></div>'
                    '</div>'
                    '<div class="pair-acts">'
                    f'<a class="btn-link" href="/settings?tab=settings&section=devices&device_id={urllib.parse.quote(did)}">Настроить</a>'
                    f'<form method="post" action="/settings?tab=settings&section=devices" style="margin:0;" onsubmit="return confirm(\'Удалить пару и её историю?\');">'
                    '<input type="hidden" name="action" value="delete_pair">'
                    f'<input type="hidden" name="device_id" value="{html.escape(did, quote=True)}">'
                    '<button type="submit" class="btn-danger btn-sm">Удалить</button>'
                    '</form>'
                    '</div>'
                    '</div>'
                )
            body_html = (
                f'<div class="pair-list">{"".join(pair_rows)}</div>'
                '<div class="actions-row">'
                '<a class="btn-primary-link" href="/settings?tab=settings&section=devices&device_id=__new__">+ Новая пара</a>'
                '</div>'
            )
        else:
            body_html = (
                '<p class="hint">Настроенных пар пока нет. Добавьте первую пару устройств Home Assistant.</p>'
                '<div class="actions-row">'
                '<a class="btn-primary-link" href="/settings?tab=settings&section=devices&device_id=__new__">+ Новая пара</a>'
                '</div>'
            )

        pair_card = f"""
        <div class="card">
          <h2>Пары: Рекуператор Prana + Датчик CO2</h2>
          {err_banner}
          <form method="get" action="/settings" style="margin-bottom:12px;">
            <input type="hidden" name="tab" value="settings"><input type="hidden" name="section" value="devices">
            <div class="field-row">
              <label>Пара для настройки</label>
              <select name="device_id" onchange="this.form.submit()">{"".join(room_opts)}</select>
            </div>
          </form>
          {body_html}
        </div>
        """
    else:
        cur_room_id = str(editing_dev["id"]) if editing_dev else ""
        cur_prana_ha_id = str(editing_dev.get("prana_ha_device_id") or "") if editing_dev else ""
        cur_sensor_ha_id = str(editing_dev.get("sensor_ha_device_id") or "") if editing_dev else ""
        cur_mapping = dict(editing_dev.get("entity_mapping") or {}) if editing_dev else {}

        linked_prana_ids = {
            str(d.get("prana_ha_device_id") or "")
            for d in devices
            if d.get("prana_ha_device_id") and str(d.get("id") or "") != cur_room_id
        }
        linked_sensor_ids = {
            str(d.get("sensor_ha_device_id") or "")
            for d in devices
            if d.get("sensor_ha_device_id") and str(d.get("id") or "") != cur_room_id
        }

        avail_prana = [d for d in prana_devs if str(d.get("ha_device_id") or "") not in linked_prana_ids]
        avail_co2 = [d for d in co2_devs if str(d.get("ha_device_id") or "") not in linked_sensor_ids]

        if area_filter == "__no_area__":
            filtered_prana = [d for d in avail_prana if not d.get("area_id")]
            filtered_co2 = [d for d in avail_co2 if not d.get("area_id")]
        elif area_filter:
            filtered_prana = [d for d in avail_prana if d.get("area_id") == area_filter]
            filtered_co2 = [d for d in avail_co2 if d.get("area_id") == area_filter]
        else:
            filtered_prana = avail_prana
            filtered_co2 = avail_co2

        area_opts = ['<option value="">Все комнаты (Area)</option>']
        area_opts.append(
            f'<option value="__no_area__"{" selected" if area_filter == "__no_area__" else ""}>Без комнаты (No area)</option>'
        )
        for a in areas:
            aid = str(a.get("area_id") or "")
            aname = str(a.get("name") or aid)
            sel = " selected" if area_filter == aid else ""
            area_opts.append(f'<option value="{html.escape(aid, quote=True)}"{sel}>{html.escape(aname)}</option>')

        prana_choices = list(filtered_prana)
        if cur_prana_ha_id and not any(d.get("ha_device_id") == cur_prana_ha_id for d in prana_choices):
            match = next((d for d in prana_devs if d.get("ha_device_id") == cur_prana_ha_id), None)
            if match:
                prana_choices.insert(0, match)

        co2_choices = list(filtered_co2)
        if cur_sensor_ha_id and not any(d.get("ha_device_id") == cur_sensor_ha_id for d in co2_choices):
            match = next((d for d in co2_devs if d.get("ha_device_id") == cur_sensor_ha_id), None)
            if match:
                co2_choices.insert(0, match)

        prana_opts = ['<option value="">— Выберите рекуператор HA —</option>']
        for d in prana_choices:
            hid = str(d.get("ha_device_id") or "")
            lbl = str(d.get("name") or hid)
            if d.get("area_name"):
                lbl = f"{lbl} ({d['area_name']})"
            sel = " selected" if hid == cur_prana_ha_id else ""
            prana_opts.append(f'<option value="{html.escape(hid, quote=True)}"{sel}>{html.escape(lbl)}</option>')

        co2_opts = ['<option value="">— Без датчика CO2 —</option>']
        for d in co2_choices:
            hid = str(d.get("ha_device_id") or "")
            lbl = str(d.get("name") or hid)
            if d.get("co2_ppm") is not None:
                lbl = f"{lbl} — {d['co2_ppm']:.0f} ppm"
            if d.get("area_name"):
                lbl = f"{lbl} ({d['area_name']})"
            sel = " selected" if hid == cur_sensor_ha_id else ""
            co2_opts.append(f'<option value="{html.escape(hid, quote=True)}"{sel}>{html.escape(lbl)}</option>')

        sel_prana_obj = next((d for d in prana_devs if d.get("ha_device_id") == cur_prana_ha_id), None)
        sel_co2_obj = next((d for d in co2_devs if d.get("ha_device_id") == cur_sensor_ha_id), None)
        needs_mapping = bool(
            (sel_prana_obj and sel_prana_obj.get("needs_mapping"))
            or (sel_co2_obj and sel_co2_obj.get("needs_mapping"))
        )
        auto_roles = gateway.resolve_pair_entities(cur_prana_ha_id, cur_sensor_ha_id, catalog=catalog)
        prana_all_ents = list((sel_prana_obj or {}).get("all_entities") or [])
        sensor_all_ents = list((sel_co2_obj or {}).get("all_entities") or [])

        role_rows_html = []
        for role_key, role_label, side, domains in _PAIR_ROLES:
            pool = prana_all_ents if side == "prana" else sensor_all_ents
            filtered_pool = [e for e in pool if not domains or e.get("domain") in domains]
            auto_eid = auto_roles.get(role_key, "")
            explicit_eid = cur_mapping.get(role_key, "")
            opts = [f'<option value="">Авто ({html.escape(auto_eid) if auto_eid else "не найден"})</option>']
            seen_eids = set()
            for ent in filtered_pool:
                eid = str(ent.get("entity_id") or "")
                seen_eids.add(eid)
                sel = " selected" if explicit_eid == eid else ""
                opts.append(f'<option value="{html.escape(eid, quote=True)}"{sel}>{html.escape(eid)} — {html.escape(str(ent.get("name") or ""))}</option>')
            if explicit_eid and explicit_eid not in seen_eids:
                opts.append(f'<option value="{html.escape(explicit_eid, quote=True)}" selected>{html.escape(explicit_eid)}</option>')
            role_rows_html.append(
                f'<div class="field-row"><label>{html.escape(role_label)}</label>'
                f'<select name="map_{html.escape(role_key, quote=True)}">{"".join(opts)}</select></div>'
            )

        mapping_open = " open" if needs_mapping else ""
        mapping_hint = (
            '<p class="hint warn-txt">У выбранного устройства обнаружены нестандартные или множественные сущности — проверьте сопоставление ролей.</p>'
            if needs_mapping
            else '<p class="hint">По умолчанию роли определяются автоматически. Раскройте при смене драйвера или нестандартных сущностях.</p>'
        )

        no_free_banner = ""
        if view_mode == "new" and not prana_choices:
            no_free_banner = '<div class="banner-warn">Свободных (несвязанных) рекуператоров Prana не найдено. Сбросьте фильтр Area или выберите существующую пару.</div>'

        delete_btn = ""
        if editing_dev:
            delete_btn = (
                f'<form method="post" action="/settings?tab=settings&section=devices" style="margin:0;" '
                f'onsubmit="return confirm(\'Удалить пару и её историю?\');">'
                f'<input type="hidden" name="action" value="delete_pair">'
                f'<input type="hidden" name="device_id" value="{html.escape(cur_room_id, quote=True)}">'
                f'<button type="submit" class="btn-danger">Удалить</button></form>'
            )

        save_disabled = " disabled" if (view_mode == "new" and not prana_choices) else ""
        pair_card = f"""
        <div class="card">
          <h2>{"Новая пара: Prana + Датчик CO2" if view_mode == "new" else "Редактирование пары: Prana + Датчик CO2"}</h2>
          {err_banner}
          {no_free_banner}
          <form method="get" action="/settings" style="margin-bottom:12px;">
            <input type="hidden" name="tab" value="settings"><input type="hidden" name="section" value="devices">
            <div class="grid2">
              <div class="field-row">
                <label>Пара для настройки</label>
                <select name="device_id" onchange="this.form.submit()">{"".join(room_opts)}</select>
              </div>
              <div class="field-row">
                <label>Фильтр по Area (HA)</label>
                <select name="area_id" onchange="this.form.submit()">{"".join(area_opts)}</select>
              </div>
            </div>
          </form>
          <form id="pair_save_form" method="post" action="/settings?tab=settings&section=devices">
            <input type="hidden" name="action" value="save_pair">
            <input type="hidden" name="device_id" value="{html.escape(cur_room_id, quote=True)}">
            <div class="grid2">
              <div class="field-row">
                <label>Устройство Prana (HA device name)</label>
                <select name="prana_ha_device_id" required>{"".join(prana_opts)}</select>
              </div>
              <div class="field-row">
                <label>Устройство CO2 / климата (HA device name)</label>
                <select name="sensor_ha_device_id">{"".join(co2_opts)}</select>
              </div>
            </div>
            <details class="mapping-box"{mapping_open}>
              <summary>Сопоставление сущностей (маппинг ролей)</summary>
              {mapping_hint}
              <div class="mapping-grid">{"".join(role_rows_html)}</div>
            </details>
          </form>
          <div class="actions-row">
            <button type="submit" form="pair_save_form" class="btn-primary"{save_disabled}>Сохранить пару</button>
            {f'<form method="post" action="/settings?tab=settings&section=devices" style="margin:0;"><input type="hidden" name="action" value="validate_room"><input type="hidden" name="device_id" value="{html.escape(cur_room_id, quote=True)}"><button type="submit" class="btn-link">Проверить настройки</button></form>' if editing_dev else ""}
            {delete_btn}
            <a class="btn-link" href="/settings?tab=settings&section=devices&device_id=__all__">К списку пар</a>
          </div>
        </div>
        """

    return pair_card


def _render_breadcrumbs(items: list[tuple[str, str]]) -> str:
    parts = []
    for idx, (lbl, href) in enumerate(items):
        if idx > 0:
            parts.append('<span class="bc-sep">/</span>')
        if href:
            parts.append(f'<a href="{html.escape(href, quote=True)}">{html.escape(lbl)}</a>')
        else:
            parts.append(f'<span class="bc-cur">{html.escape(lbl)}</span>')
    return f'<nav class="breadcrumbs" aria-label="Навигация">{"".join(parts)}</nav>'


def _render_settings_hub() -> str:
    menu_items = [
        (
            "devices",
            "Устройства и пары Prana",
            "Подключение рекуператоров Prana и датчиков CO₂ из Home Assistant, сопоставление сущностей.",
        ),
        (
            "profiles",
            "Профили регулирования",
            "Параметры предиктивного управления CO₂, временные окна, пресеты и их резервные копии.",
        ),
        (
            "weather",
            "Погода",
            "Источник уличной температуры, пороги догревателя, зимнего режима и ограничения скоростей.",
        ),
        (
            "system",
            "Система и сезон",
            "Часовой пояс, имя инстанса, календарные границы зимы и лета и администрирование.",
        ),
    ]
    links_html = "".join(
        f'<a class="settings-menu-item" data-testid="settings-sec-{html.escape(sec, quote=True)}" href="/settings?tab=settings&section={html.escape(sec, quote=True)}">'
        f'<div><div class="settings-menu-title">{html.escape(title)}</div>'
        f'<div class="settings-menu-desc">{html.escape(desc)}</div></div>'
        f'<span class="settings-menu-arrow">&rarr;</span>'
        f"</a>"
        for sec, title, desc in menu_items
    )
    ico_up = '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M2.75 14A1.75 1.75 0 0 1 1 12.25v-2.5a.75.75 0 0 1 1.5 0v2.5c0 .138.112.25.25.25h10.5a.25.25 0 0 0 .25-.25v-2.5a.75.75 0 0 1 1.5 0v2.5A1.75 1.75 0 0 1 13.25 14Z"/><path d="M11.78 4.72a.749.749 0 1 1-1.06 1.06L8.75 3.811V9.5a.75.75 0 0 1-1.5 0V3.811L5.28 5.78a.749.749 0 1 1-1.06-1.06l3.25-3.25a.749.749 0 0 1 1.06 0l3.25 3.25Z"/></svg>'
    ico_dn = '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M2.75 14A1.75 1.75 0 0 1 1 12.25v-2.5a.75.75 0 0 1 1.5 0v2.5c0 .138.112.25.25.25h10.5a.25.25 0 0 0 .25-.25v-2.5a.75.75 0 0 1 1.5 0v2.5A1.75 1.75 0 0 1 13.25 14Z"/><path d="M7.25 7.689V2a.75.75 0 0 1 1.5 0v5.689l1.97-1.969a.749.749 0 1 1 1.06 1.06l-3.25 3.25a.749.749 0 0 1-1.06 0L4.22 6.78a.749.749 0 1 1 1.06-1.06l1.97 1.969Z"/></svg>'
    return f"""
    <div class="card">
      <h2>Настройки</h2>
      <p class="hint" style="margin-bottom:12px;">Выберите раздел конфигурации Prana Local.</p>
      <div class="settings-menu">{links_html}</div>
    </div>

    <div class="card" style="margin-top:12px;">
      <h2>Резервное копирование и отчёт</h2>
      <div class="backup-actions-row">
        <button type="button" class="btn muted-btn" onclick="var b=document.getElementById('restore-settings-box');b.style.display=(b.style.display==='none'?'block':'none');">{ico_up}<span>Загрузить настройки</span></button>
        <a class="btn muted-btn" href="/api/v1/settings/backup?download=1">{ico_dn}<span>Выгрузить настройки</span></a>
        <a class="btn muted-btn" href="/api/v1/report?download=1">{ico_dn}<span>Скачать телеметрию</span></a>
      </div>
      <div id="restore-settings-box" style="display:none;margin-top:12px;padding:12px;background:#fff8c5;border:1px solid #d4a72c;border-radius:8px;">
        <form method="post" action="/settings?tab=settings" class="inline-row" onsubmit="return submitAllSettingsRestore(this);">
          <input type="hidden" name="action" value="restore_all_settings">
          <input type="hidden" name="settings_backup_text" value="">
          <input type="file" accept=".json" id="settings-restore-input" style="width:auto;max-width:280px;">
          <button type="submit" class="btn-danger">Загрузить с перезаписью</button>
        </form>
        <p class="hint" style="margin-top:8px;color:#6f4f00;">Внимание: загрузка полностью перезапишет все текущие пары, правила и профили, а также удалит телеметрию отсутствующих в файле пар.</p>
      </div>
    </div>
    """


def _render_controllers_card(store: StateStore, active_tz: Any) -> str:
    ctrls = store.list_trusted_controllers()
    ctrl_blocks: list[str] = []
    for c in ctrls:
        kid = str(c.get("kid") or "")
        kid_q = html.escape(kid, quote=True)
        lbl = html.escape(str(c.get("label") or "Контроллер"))
        ctrl_ip = html.escape(str(c.get("controller_ip") or "—"))
        auth_dt = html.escape(_fmt_local_ts(c.get("created_at"), active_tz))
        cidrs = c.get("allowed_cidrs") or []
        cidr_rows = []
        for item in cidrs:
            c_val = str(item.get("cidr") or "")
            c_on = bool(item.get("enabled", False))
            c_esc = html.escape(c_val, quote=True)
            auto_kid = str(item.get("auto_kid") or "").strip()
            auto_tag = f' <span class="hint" style="font-size:11px;">(авто · <code>{html.escape(auto_kid)}</code>)</span>' if auto_kid else ""
            cidr_rows.append(
                f"""<div class="inline-row" style="gap:8px;margin-top:6px;flex-wrap:wrap;align-items:center;">
                  <label class="cidr-chk-lbl">
                    <input type="checkbox" name="cidr_enabled" value="{c_esc}" {"checked" if c_on else ""}>
                    <code>{html.escape(c_val)}</code>{auto_tag}
                  </label>
                  <button type="submit" name="del_cidr" value="{c_esc}" class="btn sm">Удалить</button>
                </div>"""
            )
        cidr_list_html = "".join(cidr_rows) if cidr_rows else '<p class="hint">Нет добавленных CIDR-блоков (доступ закрыт).</p>'
        ctrl_blocks.append(
            f"""<div style="border:1px solid #d0d7de;border-radius:8px;padding:10px;margin-top:10px;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
                <div><strong>{lbl}</strong> <code>{html.escape(kid)}</code> <span class="hint" style="font-size:12px;">· IP: <code>{ctrl_ip}</code> · авторизован: {auth_dt}</span></div>
                <form method="post" action="/settings?tab=settings&section=system" style="margin:0;">
                  <input type="hidden" name="action" value="revoke_controller">
                  <input type="hidden" name="kid" value="{kid_q}">
                  <button type="submit" class="btn danger sm">Отозвать</button>
                </form>
              </div>
              <form method="post" action="/settings?tab=settings&section=system" style="margin-top:8px;">
                <input type="hidden" name="action" value="save_controller_cidrs">
                <input type="hidden" name="kid" value="{kid_q}">
                <div style="font-size:12px;font-weight:600;">Доверенные сети (allowed_cidrs):</div>
                {cidr_list_html}
                <div class="inline-row" style="margin-top:8px;gap:8px;flex-wrap:wrap;">
                  <input type="text" name="new_cidr" placeholder="например 172.18.0.0/16" style="width:auto;min-width:190px;margin-top:0;">
                  <button type="submit" class="btn primary sm">Сохранить сети</button>
                </div>
              </form>
            </div>"""
        )
    ctrls_html = "".join(ctrl_blocks) if ctrl_blocks else '<p class="hint" style="margin-top:8px;">Привязанных контроллеров пока нет.</p>'
    return f"""
    <div class="card" style="margin-top:12px;">
      <h2>Администрирование</h2>
      <div class="inline-row" style="margin-top:10px;gap:8px;flex-wrap:wrap;">
        <form method="post" action="/settings?tab=settings&section=system" style="margin:0;">
          <input type="hidden" name="action" value="gen_pair_code">
          <button type="submit" class="btn primary">Сгенерировать код привязки (2 мин)</button>
        </form>
        <a class="btn muted-btn" href="/api/v1/logs?download=1">Скачать журнал (.jsonl)</a>
        <form method="post" action="/settings?tab=settings&section=system" style="margin:0;" onsubmit="return confirm('Очистить журнал событий и сбросить статус ошибок за сутки?');">
          <input type="hidden" name="action" value="clear_logs">
          <button type="submit" class="btn muted-btn">Очистить журнал</button>
        </form>
      </div>
      {ctrls_html}
    </div>
    """


def _render_ha_status_card(gateway: DeviceGateway) -> str:
    ha_ok: bool | None = False
    ha_target = ""
    ha_error = ""
    try:
        ping_fn = getattr(gateway, "ping", None)
        default_ping = getattr(DeviceGateway, "ping", None)
        if ping_fn is not None and getattr(ping_fn, "__func__", None) is not default_ping:
            ha_ok = bool(ping_fn())
            ha_target = gateway.safe_ha_target() if hasattr(gateway, "safe_ha_target") else ""
        elif hasattr(gateway, "ping_status"):
            pst = gateway.ping_status(timeout=2.5)
            ha_ok = pst.get("ha_ok")
            ha_target = str(pst.get("ha_target") or "")
            ha_error = str(pst.get("ha_error") or "")
        else:
            ha_ok = bool(gateway.ping())
    except Exception as exc:
        ha_ok = False
        ha_error = str(exc)[:120]
    if ha_ok is True:
        st_badge = '<span class="badge on">Подключён</span>'
    elif ha_ok is None:
        st_badge = '<span class="badge">Не настроен</span>'
    else:
        st_badge = '<span class="badge err">Нет связи</span>'
    details_html = ""
    if ha_ok is not True:
        tgt_html = f'<div class="meta" style="margin-top:6px;">Адрес HA: <code>{html.escape(ha_target)}</code></div>' if ha_target else ""
        err_html = f'<div class="meta" style="margin-top:4px;color:#a40e26;">Причина: <code>{html.escape(ha_error)}</code></div>' if ha_error else ""
        details_html = tgt_html + err_html
    return f"""
    <div class="card" style="margin-top:12px;">
      <h2>Связь с Home Assistant</h2>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13px;"><span>API HA:</span> {st_badge}</div>
      {details_html}
    </div>
    """


def _render_system_section(store: StateStore, gateway: DeviceGateway, active_tz: Any, tz_name: str, req_clean: str) -> str:
    inst_info = resolve_instance_info(store, gateway, fetch_ha=False)
    inst_ph = html.escape(inst_info["default_name"], quote=True)
    inst_val = html.escape(inst_info["override_name"], quote=True)
    s_cfg = store.get_season_config() if hasattr(store, "get_season_config") else {}
    ha_card_html = _render_ha_status_card(gateway)
    return f"""
    <div class="card">
      <h2>Общие настройки</h2>
      <form method="post" action="/settings?tab=settings&section=system" class="inline-row">
        <input type="hidden" name="action" value="save_timezone">
        <input type="hidden" name="device_id" value="{html.escape(req_clean or '__all__', quote=True)}">
        <span class="inline-lbl">Часовой пояс:</span>
        <select name="tz_name" aria-label="Часовой пояс" style="width:auto;min-width:200px;">{_render_timezone_select(tz_name)}</select>
        <button type="submit" class="btn-primary">Сохранить</button>
      </form>
      <form method="post" action="/settings?tab=settings&section=system" class="inline-row" style="margin-top:10px;">
        <input type="hidden" name="action" value="save_instance_name">
        <span class="inline-lbl">Имя инстанса:</span>
        <input type="text" name="instance_name" aria-label="Имя инстанса" value="{inst_val}" placeholder="{inst_ph}" maxlength="64" style="width:auto;min-width:220px;">
        <button type="submit" class="btn-primary">Сохранить</button>
      </form>
      <p class="hint" style="margin-top:6px;">По умолчанию: <code>{html.escape(inst_info['default_name'])}</code>. Очистите поле и сохраните, чтобы вернуться к значению по умолчанию.</p>
    </div>

    <div class="card" style="margin-top:12px;">
      <h2>Сезон</h2>
      <form method="post" action="/settings?tab=settings&section=system">
        <input type="hidden" name="action" value="save_season_dates">
        <input type="hidden" name="device_id" value="{html.escape(req_clean or '__all__', quote=True)}">
        <div class="season-rows">
          <div class="season-row">
            <span class="season-lbl">Зима</span>
            <input type="text" id="inp-ws" name="winter_start" aria-label="Зима с" placeholder="ММ-ДД" value="{html.escape(str(s_cfg.get('winter_start') or ''), quote=True)}">
            <input type="text" id="inp-we" name="winter_end" aria-label="Зима по" placeholder="ММ-ДД" value="{html.escape(str(s_cfg.get('winter_end') or ''), quote=True)}">
          </div>
          <div class="season-row">
            <span class="season-lbl">Лето</span>
            <input type="text" id="inp-ss" name="summer_start" aria-label="Лето с" placeholder="ММ-ДД" value="{html.escape(str(s_cfg.get('summer_start') or ''), quote=True)}">
            <input type="text" id="inp-se" name="summer_end" aria-label="Лето по" placeholder="ММ-ДД" value="{html.escape(str(s_cfg.get('summer_end') or ''), quote=True)}">
          </div>
        </div>
        <div class="actions-row">
          <button type="submit" class="btn-primary">Сохранить</button>
        </div>
      </form>
    </div>

    {ha_card_html}
    {_render_controllers_card(store, active_tz)}
    """


def _wrap_local_page(
    tab: str,
    devices: list[dict[str, Any]],
    req_dev_id: str,
    inner_html: str,
    toast_html: str = "",
    extra_headers: dict[str, str] | None = None,
    base_path: str = "",
    onboarding_modal_html: str = "",
    last_cron_at: str = "",
    instance_name: str = "",
    active_tz: Any = None,
) -> dict[str, Any]:
    eff_tz = active_tz if active_tz is not None else timezone.utc
    sys_badge, sys_pop = _render_sys_log_health_badge(get_daily_log_health(eff_tz, scope="global"), eff_tz)
    nav = _render_nav_header(tab, req_dev_id, instance_name=instance_name, sys_log_badge=sys_badge, sys_log_pop=sys_pop)
    res = _html_page(
        "Prana Local",
        toast_html + nav + inner_html,
        extra_headers=extra_headers,
        onboarding_modal_html=onboarding_modal_html,
        active_tab=tab,
        last_cron_at=last_cron_at,
    )
    if base_path and isinstance(res.get("body"), str):
        res["body"] = apply_ingress_prefix(res["body"], base_path)
    return res


def _render_pair_code_modal(code: str) -> str:
    esc_code = html.escape(code, quote=True)
    copy_js = (
        "var inp=document.getElementById('pairCodeInput'),btn=this;"
        "if(inp){inp.focus();inp.select();}"
        "var ok=function(){btn.textContent='Скопировано';};"
        "if(navigator.clipboard&&navigator.clipboard.writeText){"
        "navigator.clipboard.writeText(inp?inp.value:'').then(ok,function(){try{document.execCommand('copy');ok();}catch(e){}});"
        "}else{try{document.execCommand('copy');ok();}catch(e){}}"
    )
    close_js = (
        "try{var u=new window.URL(window.location.href);if(u.searchParams.has('pair_code')){u.searchParams.delete('pair_code');window.history.replaceState({},'',u.pathname+u.search);}}catch(e){console.error('pairCodeModal close_js error:',e);}"
        "var m=document.getElementById('pairCodeModal');if(m&&m.parentNode)m.parentNode.removeChild(m);"
    )
    return f"""<div id="pairCodeModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-label="Одноразовый код привязки">
  <div class="modal-box">
    <h2 style="margin-top:0">Одноразовый код привязки</h2>
    <p class="hint" style="margin-top:0;">Скопируйте код и вставьте его в суперадминке. Код одноразовый и действует 2 минуты.</p>
    <div class="inline-row" style="margin:12px 0;gap:8px;align-items:center;">
      <input id="pairCodeInput" type="text" readonly value="{esc_code}" onclick="this.select();" style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:18px;font-weight:700;letter-spacing:0.06em;text-align:center;flex:1;min-width:0;">
      <button type="button" id="copyPairCodeBtn" class="btn-primary" style="width:auto;margin-top:0;white-space:nowrap;" onclick="{html.escape(copy_js, quote=True)}">Скопировать</button>
    </div>
    <div style="margin-top:12px;text-align:right;">
      <button type="button" class="btn muted-btn" onclick="{html.escape(close_js, quote=True)}">Закрыть</button>
    </div>
  </div>
</div>"""


def _render_onboarding_modal() -> str:
    onb_body = _load_onboarding_html()
    return f"""<div class="modal-backdrop">
  <div class="modal-box">
    <h2 style="margin-top:0">Памятка Prana Local Bridge</h2>
    <div class="modal-scroll">{onb_body}</div>
    <form method="post" action="/settings?tab=settings" style="margin-top:12px;text-align:right">
      <input type="hidden" name="action" value="dismiss_onboarding">
      <button type="submit" class="btn-primary">ОК</button>
    </form>
  </div>
</div>"""


def handle_settings_get(
    store: StateStore,
    gateway: DeviceGateway,
    query_params: dict[str, str],
    headers: dict[str, str],
    cron_status: dict[str, Any] | None = None,
    client_ip: str = "",
) -> dict[str, Any]:
    base_path = extract_ingress_path(headers)
    if not is_request_authenticated(headers, client_ip=client_ip):
        qs_pairs = [(k, v) for k, v in query_params.items() if k]
        next_url = "/settings" + (("?" + urllib.parse.urlencode(qs_pairs)) if qs_pairs else "")
        return {
            "statusCode": 302,
            "headers": {"Location": build_ha_authorize_url(headers, next_url=next_url), "Content-Type": "text/plain; charset=utf-8"},
            "body": "",
        }

    tab = str(query_params.get("tab") or "control").strip().lower()
    section = str(query_params.get("section") or "").strip().lower()
    if tab in ("params", "profiles"):
        tab = "settings"
        section = section or "profiles"
    elif tab == "weather":
        tab = "settings"
        section = section or "weather"
    if tab not in ("control", "history", "settings"):
        tab = "control"
    req_dev_id = str(query_params.get("device_id") or "").strip()
    area_filter = str(query_params.get("area_id") or "").strip()
    if tab == "settings" and not section and (req_dev_id in ("__new__", "__all__") or area_filter):
        section = "devices"
    show_help = str(query_params.get("help") or "").strip() in ("1", "true", "yes")
    toast_msg = str(query_params.get("msg") or "").strip()
    toast_kind = str(query_params.get("kind") or "ok").strip()
    toast = _toast_html(toast_kind, toast_msg) if toast_msg else ""

    devices, rules_by_id, lookahead_by_id, active_tz, tz_name = _load_ui_context(store)
    inst_name = resolve_instance_info(store, gateway, fetch_ha=False)["instance_name"]
    pair_code_val = str(query_params.get("pair_code") or "").strip()
    onb_modal = _render_onboarding_modal() if (show_help or (not devices and not store.is_onboarding_dismissed())) else ""
    if pair_code_val and not onb_modal:
        onb_modal = _render_pair_code_modal(pair_code_val)

    if tab == "history":
        inner = _render_history_tab(
            "local",
            devices,
            rules_by_id,
            query_params,
            active_tz,
            load_bounds_fn=lambda _uid, did, **_kw: store.load_telemetry_bounds(did),
            load_range_fn=lambda _uid, did, s, e, **_kw: store.load_telemetry_range(did, s, e),
        )
    elif tab == "settings":
        if section == "devices":
            if req_dev_id == "__new__":
                bc = _render_breadcrumbs([
                    ("Настройки", "/settings?tab=settings"),
                    ("Устройства и пары Prana", "/settings?tab=settings&section=devices&device_id=__all__"),
                    ("Новая пара", ""),
                ])
            elif req_dev_id and req_dev_id != "__all__":
                matched_d = next((d for d in devices if str(d.get("id") or "") == req_dev_id), None)
                if matched_d:
                    bc = _render_breadcrumbs([
                        ("Настройки", "/settings?tab=settings"),
                        ("Устройства и пары Prana", "/settings?tab=settings&section=devices&device_id=__all__"),
                        (str(matched_d.get("name") or req_dev_id), ""),
                    ])
                else:
                    bc = _render_breadcrumbs([("Настройки", "/settings?tab=settings"), ("Устройства и пары Prana", "")])
            else:
                bc = _render_breadcrumbs([("Настройки", "/settings?tab=settings"), ("Устройства и пары Prana", "")])
            inner = bc + _render_ha_pair_settings_tab(
                devices, rules_by_id, lookahead_by_id, active_tz, tz_name, gateway, req_dev_id, area_filter=area_filter, store=store
            )
        elif section == "profiles":
            bc = _render_breadcrumbs([("Настройки", "/settings?tab=settings"), ("Профили регулирования", "")])
            inner = bc + _render_profiles_tab(
                devices,
                rules_by_id,
                "local",
                req_dev_id,
                active_tz,
                load_profiles_fn=lambda _uid, **_kw: store.list_profiles(),
                profile_usages=store.get_all_profile_usages(),
            )
        elif section == "weather":
            bc = _render_breadcrumbs([("Настройки", "/settings?tab=settings"), ("Погода", "")])
            try:
                ha_catalog = gateway.list_available_devices()
            except Exception:
                ha_catalog = {"weather_entities": [], "temperature_sensors": []}
            inner = bc + _render_weather_tab(store, ha_catalog, active_tz=active_tz)
        elif section == "system":
            bc = _render_breadcrumbs([("Настройки", "/settings?tab=settings"), ("Система и сезон", "")])
            inner = bc + _render_system_section(store, gateway, active_tz, tz_name, req_dev_id)
        else:
            inner = _render_settings_hub()
    else:
        sc = store.get_season_config()
        _, s_note = resolve_effective_season(sc, datetime.now(active_tz))
        inner = _render_control_tab(
            devices, rules_by_id, lookahead_by_id, req_dev_id, active_tz=active_tz, season_cfg=sc, season_note=s_note
        )

    return _wrap_local_page(
        tab,
        devices,
        req_dev_id,
        inner,
        toast_html=toast,
        base_path=base_path,
        onboarding_modal_html=onb_modal,
        last_cron_at=str((cron_status or {}).get("last_cron_at") or ""),
        instance_name=inst_name,
        active_tz=active_tz,
    )


def _redirect(location: str, extra_headers: dict[str, str] | None = None, base_path: str = "") -> dict[str, Any]:
    loc = str(location or "/settings")
    bp = str(base_path or "").strip().rstrip("/")
    if bp and loc.startswith("/") and not (loc == bp or loc.startswith(bp + "/")):
        loc = bp + loc
    return {"statusCode": 303, "headers": {"Location": loc, **(extra_headers or {})}, "body": ""}


@dataclass
class _PostCtx:
    store: StateStore
    gateway: DeviceGateway
    form: dict[str, str]
    query_params: dict[str, str]
    headers: dict[str, str]
    base_path: str
    tab: str
    dev_id: str
    form_multi: dict[str, list[str]] | None = None

    def redir(self, loc: str, extra: dict[str, str] | None = None) -> dict[str, Any]:
        return _redirect(loc, extra_headers=extra, base_path=self.base_path)


def _post_dismiss_onboarding(ctx: _PostCtx) -> dict[str, Any]:
    ctx.store.set_onboarding_dismissed(True)
    return ctx.redir("/settings?tab=settings")


def _post_save_timezone(ctx: _PostCtx) -> dict[str, Any]:
    tz_val = str(ctx.form.get("tz_name") or "").strip()
    if tz_val in SUPPORTED_TIMEZONES:
        ctx.store.set_tz_name(tz_val)
        return ctx.redir(f"/settings?tab=settings&section=system&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Часовой пояс сохранён')}")
    return ctx.redir(f"/settings?tab=settings&section=system&kind=err&msg={urllib.parse.quote('Некорректный часовой пояс')}")


def _post_save_pair(ctx: _PostCtx) -> dict[str, Any]:
    prana_ha_id = str(ctx.form.get("prana_ha_device_id") or "").strip()
    sensor_ha_id = str(ctx.form.get("sensor_ha_device_id") or "").strip()
    room_name = str(ctx.form.get("device_name") or "").strip()
    try:
        catalog = ctx.gateway.list_available_devices()
    except Exception:
        catalog = {"prana_devices": [], "co2_devices": [], "areas": []}

    prana_obj = next((d for d in catalog.get("prana_devices", []) if d.get("ha_device_id") == prana_ha_id), None)
    co2_obj = next((d for d in catalog.get("co2_devices", []) if d.get("ha_device_id") == sensor_ha_id), None)
    prana_ha_name = str((prana_obj or {}).get("name") or prana_ha_id)
    sensor_ha_name = str((co2_obj or {}).get("name") or sensor_ha_id)
    prana_area_name = str((prana_obj or {}).get("area_name") or "").strip()
    eff_name = room_name or prana_area_name or prana_ha_name or "Prana Room"

    dev_id = ctx.dev_id
    if not dev_id:
        slug = re.sub(r"[^a-z0-9_-]+", "_", eff_name.lower()).strip("_")
        base_id = slug or f"room_{int(datetime.now(timezone.utc).timestamp())}"
        cand = base_id
        idx = 2
        while ctx.store.get_device_state(cand) is not None:
            cand = f"{base_id}_{idx}"
            idx += 1
        dev_id = cand

    entity_mapping: dict[str, str] = {}
    for role_key, _, _, _ in _PAIR_ROLES:
        val = str(ctx.form.get(f"map_{role_key}") or "").strip()
        if val:
            entity_mapping[role_key] = val

    existing_dev = ctx.store.get_device_state(dev_id)
    ctx.store.upsert_device_state(
        dev_id,
        {
            "device_name": eff_name,
            "prana_ha_device_id": prana_ha_id,
            "prana_ha_device_name": prana_ha_name,
            "sensor_ha_device_id": sensor_ha_id,
            "sensor_ha_device_name": sensor_ha_name,
            "entity_mapping": entity_mapping,
            "auto_co2": True if existing_dev is None else existing_dev.get("auto_co2", True),
        },
    )
    ctx.store.get_or_default_rule(dev_id, device_name=eff_name, ensure_row=True)
    return ctx.redir(f"/settings?tab=settings&section=devices&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Пара устройств сохранена')}")


def _post_delete_pair(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=settings&section=devices")
    ctx.store.delete_device_state(ctx.dev_id)
    return ctx.redir(f"/settings?tab=settings&section=devices&kind=ok&msg={urllib.parse.quote('Комната удалена')}")


def _post_validate_room(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=settings&section=devices&kind=err&msg=" + urllib.parse.quote("Выберите комнату"))
    res = validate_room_settings(ctx.store, ctx.gateway, ctx.dev_id)
    devices, rules_by_id, lookahead_by_id, active_tz, tz_name = _load_ui_context(ctx.store)
    inner_settings = _render_ha_pair_settings_tab(
        devices, rules_by_id, lookahead_by_id, active_tz, tz_name, ctx.gateway, ctx.dev_id, store=ctx.store
    )
    cls = "val-box ok" if res["ok"] else "val-box err"
    title = "Диагностика пройдена успешно" if res["ok"] else "Обнаружены ошибки конфигурации"
    parts = [f'<div class="{cls}"><strong>{html.escape(title)}</strong>']
    for lbl, key in (("Ошибки", "errors"), ("Предупреждения", "warnings"), ("Состояние", "info")):
        items = res.get(key) or []
        if items:
            li_html = "".join(f"<li>{html.escape(str(x))}</li>" for x in items)
            parts.append(f"<div style='margin-top:6px'><b>{lbl}:</b><ul>{li_html}</ul></div>")
    parts.append("</div>")
    return _wrap_local_page(
        "settings",
        devices,
        ctx.dev_id,
        "".join(parts) + inner_settings,
        base_path=ctx.base_path,
    )


def _post_restore_all_settings(ctx: _PostCtx) -> dict[str, Any]:
    raw = str(ctx.form.get("settings_backup_text") or "").strip()
    try:
        cnts = ctx.store.import_all_settings_backup(raw)
        msg = f"Восстановлено: комнат {cnts['devices']}, правил {cnts['rules']}, профилей {cnts['profiles']}"
        return ctx.redir(f"/settings?tab=settings&kind=ok&msg={urllib.parse.quote(msg)}")
    except ValueError as exc:
        return ctx.redir(f"/settings?tab=settings&kind=err&msg={urllib.parse.quote(str(exc))}")


def _post_control_cmd(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=control&kind=err&msg=" + urllib.parse.quote("Выберите комнату"))
    dev_row = ctx.store.get_device_state(ctx.dev_id)
    if dev_row is None:
        return ctx.redir("/settings?tab=control&kind=err&msg=Комната%20не%20найдена")
    power_raw = str(ctx.form.get("power_cmd") or ctx.form.get("is_on") or "").strip().lower()
    is_on_val: bool | None = (
        True if power_raw in ("1", "true", "on")
        else (False if power_raw in ("0", "false", "off") else None)
    )
    speed_val = str(ctx.form.get("speed_cmd") or ctx.form.get("speed") or "").strip() or None
    prog_raw = str(ctx.form.get("program_cmd") or "").strip().lower()
    if prog_raw == "heat":
        heater_val: bool | None = True
    elif prog_raw == "normal":
        heater_val = False
    else:
        heater_raw = str(ctx.form.get("mini_heater") or "").strip().lower()
        heater_val = (
            True if heater_raw in ("1", "true", "on")
            else (False if heater_raw in ("0", "false", "off") else None)
        )
    auto_raw = str(ctx.form.get("auto_co2") or "").strip().lower()
    vac_raw = str(ctx.form.get("vacation_mode") or "").strip().lower()

    patch: dict[str, Any] = {}
    if auto_raw in ("1", "true", "on", "0", "false", "off"):
        patch["auto_co2"] = auto_raw in ("1", "true", "on")
    if vac_raw in ("1", "true", "on", "0", "false", "off"):
        patch["vacation_mode"] = vac_raw in ("1", "true", "on")
    if patch:
        ctx.store.upsert_device_state(ctx.dev_id, patch)

    if is_on_val is not None or speed_val is not None or heater_val is not None:
        res = apply_prana_command(
            ctx.store, ctx.gateway, ctx.dev_id, is_on=is_on_val, speed=speed_val, mini_heater=heater_val, manual=True
        )
        if not res.get("ok"):
            return ctx.redir(f"/settings?tab=control&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Ошибка отправки команды в HA')}")
    return ctx.redir(f"/settings?tab=control&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Команда применена')}")


def _post_control_modes(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=control&kind=err&msg=" + urllib.parse.quote("Выберите комнату"))
    dev_row = ctx.store.get_device_state(ctx.dev_id)
    if dev_row is None:
        return ctx.redir("/settings?tab=control&kind=err&msg=Комната%20не%20найдена")
    mode_cmd = str(ctx.form.get("mode_cmd") or "").strip().lower()
    if mode_cmd in ("vac_on", "vac_off"):
        vac_next = mode_cmd == "vac_on"
        ctx.store.upsert_device_state(ctx.dev_id, {"vacation_mode": vac_next})
        if vac_next and bool(dev_row.get("is_on")):
            apply_prana_command(ctx.store, ctx.gateway, ctx.dev_id, is_on=False, manual=False)
        msg_txt = "Режим отпуска включён" if vac_next else "Режим отпуска выключен"
        return ctx.redir(f"/settings?tab=control&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote(msg_txt)}")
    if mode_cmd in ("cycle_start", "cycle_stop"):
        rule = ctx.store.get_or_default_rule(ctx.dev_id, ensure_row=False)
        manual_run = bool(rule.get("manual_run", False))
        now_local = datetime.now(ctx.store.get_tz())
        lh = ctx.store.get_lookahead_state(ctx.dev_id) or {}
        if manual_run and mode_cmd == "cycle_stop":
            ctx.store.upsert_lookahead_state(
                ctx.dev_id,
                {
                    **lh,
                    "window_override_mode": "",
                    "window_override_until": None,
                },
            )
        else:
            ov_mode = "force_in" if mode_cmd == "cycle_start" else "force_out"
            target_b = "end" if mode_cmd == "cycle_start" else "start"
            until_dt = compute_next_window_boundary_utc(
                now_local,
                str(rule.get("window_start") or ""),
                str(rule.get("window_end") or ""),
                target_boundary=target_b,
                manual_run=manual_run,
            )
            ctx.store.upsert_lookahead_state(
                ctx.dev_id,
                {
                    **lh,
                    "window_override_mode": ov_mode,
                    "window_override_until": until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if until_dt else None,
                },
            )
        if mode_cmd == "cycle_start" and not bool(dev_row.get("is_on")):
            apply_prana_command(ctx.store, ctx.gateway, ctx.dev_id, is_on=True, speed="quiet", manual=False)
        elif mode_cmd == "cycle_stop" and bool(dev_row.get("is_on")):
            apply_prana_command(ctx.store, ctx.gateway, ctx.dev_id, is_on=False, manual=False)
        msg_txt = "Цикл запущен досрочно" if mode_cmd == "cycle_start" else "Цикл завершён досрочно"
        return ctx.redir(f"/settings?tab=control&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote(msg_txt)}")
    return ctx.redir(f"/settings?tab=control&device_id={urllib.parse.quote(ctx.dev_id)}")


def _post_window_override(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=control")
    mode = str(ctx.form.get("override_mode") or "").strip().lower()
    rule = ctx.store.get_or_default_rule(ctx.dev_id, ensure_row=False)
    now_local = datetime.now(ctx.store.get_tz())
    lh = ctx.store.get_lookahead_state(ctx.dev_id) or {}
    if mode in ("force_in", "force_out"):
        target_b = "start" if mode == "force_out" else "end"
        until_dt = compute_next_window_boundary_utc(
            now_local, str(rule.get("window_start") or ""), str(rule.get("window_end") or ""), target_boundary=target_b
        )
        ctx.store.upsert_lookahead_state(
            ctx.dev_id,
            {
                **lh,
                "window_override_mode": mode,
                "window_override_until": until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if until_dt else None,
            },
        )
    else:
        ctx.store.upsert_lookahead_state(ctx.dev_id, {**lh, "window_override_mode": "", "window_override_until": None})
    return ctx.redir(f"/settings?tab=control&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Режим окна обновлён')}")


def _post_control_params(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=settings&section=profiles")
    cur_rule = ctx.store.get_or_default_rule(ctx.dev_id, ensure_row=False)
    cur_rule["yellow_ppm"] = safe_float(ctx.form.get("yellow_ppm"), cur_rule["yellow_ppm"])
    cur_rule["red_ppm"] = safe_float(ctx.form.get("red_ppm"), cur_rule["red_ppm"])
    cur_rule["black_ppm"] = max(cur_rule["red_ppm"] + 10.0, safe_float(ctx.form.get("black_ppm"), cur_rule.get("black_ppm", 1350.0)))
    cur_rule["hysteresis_ppm"] = safe_float(ctx.form.get("hysteresis_ppm"), cur_rule["hysteresis_ppm"])
    cur_rule["window_minutes"] = max(5, safe_int(ctx.form.get("window_minutes"), cur_rule["window_minutes"]))
    cur_rule["look_ahead_minutes"] = max(5, safe_int(ctx.form.get("look_ahead_minutes"), cur_rule["look_ahead_minutes"]))
    cur_rule["min_r2"] = max(0.0, min(1.0, safe_float(ctx.form.get("min_r2"), cur_rule["min_r2"])))
    cur_rule["min_slope_ppm_h"] = max(0.0, safe_float(ctx.form.get("min_slope_ppm_h"), cur_rule["min_slope_ppm_h"]))
    cur_rule["min_hold_minutes"] = max(0, safe_int(ctx.form.get("min_hold_minutes"), cur_rule["min_hold_minutes"]))
    cur_rule["min_points"] = max(3, safe_int(ctx.form.get("min_points"), cur_rule["min_points"]))
    if ctx.form.get("has_advanced") == "1":
        cur_rule["auto_co2"] = str(ctx.form.get("auto_co2") or "").lower() in ("1", "true", "on")
        cur_rule["predictive_enabled"] = str(ctx.form.get("predictive_enabled") or "").lower() in ("1", "true", "on")
        cur_rule["ignore_negative_slope"] = str(ctx.form.get("ignore_negative_slope") or "").lower() in ("1", "true", "on")
    else:
        for flag_k in ("auto_co2", "predictive_enabled", "ignore_negative_slope"):
            if flag_k in ctx.form:
                cur_rule[flag_k] = str(ctx.form.get(flag_k) or "").lower() in ("1", "true", "on")
    for sk in ("speed_green", "speed_yellow", "speed_red", "speed_black"):
        sv = str(ctx.form.get(sk) or "").strip()
        if sv:
            cur_rule[sk] = sv
    if ctx.form.get("has_manual_run") == "1":
        cur_rule["manual_run"] = str(ctx.form.get("manual_run") or "").lower() in ("1", "true", "on")
    elif "manual_run" in ctx.form:
        cur_rule["manual_run"] = str(ctx.form.get("manual_run") or "").lower() in ("1", "true", "on")
    has_ws = ("win_start" in ctx.form) or ("window_start" in ctx.form)
    if not (cur_rule.get("manual_run") and not has_ws):
        ws_raw = ctx.form.get("win_start") if "win_start" in ctx.form else ctx.form.get("window_start")
        cur_rule["window_start"] = normalize_hhmm(ws_raw)
    we_raw = ctx.form.get("win_end") if "win_end" in ctx.form else ctx.form.get("window_end")
    cur_rule["window_end"] = normalize_hhmm(we_raw)
    ctx.store.upsert_rule(ctx.dev_id, cur_rule)
    if cur_rule.get("auto_co2") is not None:
        ctx.store.upsert_device_state(ctx.dev_id, {"auto_co2": bool(cur_rule["auto_co2"])})
    return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Правила сохранены')}")


def _post_apply_profile(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    if ctx.dev_id and pid and ctx.store.apply_room_profile(ctx.dev_id, pid) is not None:
        return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль применён')}")
    return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профиль не найден')}")


def _post_save_profile(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=settings&section=profiles")
    pname = str(ctx.form.get("profile_name") or "").strip()
    pdesc = str(ctx.form.get("description") or "").strip()
    pid = str(ctx.form.get("profile_id") or "").strip()
    if not pname:
        return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Укажите имя профиля')}")
    ctx.store.save_room_profile_from_device(ctx.dev_id, pname, description=pdesc, profile_id=pid)
    return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль сохранён')}")


def _post_profile_rename(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    new_name = str(ctx.form.get("new_profile_name") or "").strip()
    if not pid or not new_name:
        return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Укажите профиль и новое имя')}")
    if ctx.store.find_profile_by_name(new_name, exclude_id=pid) is not None:
        return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote(f'Профиль с именем «{new_name}» уже существует')}")
    if ctx.store.rename_room_profile(pid, new_name):
        return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль переименован')}")
    return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профиль не найден')}")


def _post_profile_update_desc(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    new_desc = str(ctx.form.get("new_profile_description") or "").strip()
    if pid and ctx.store.update_room_profile_description(pid, new_desc):
        return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Описание профиля обновлено')}")
    return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профиль не найден')}")


def _post_restore_profiles(ctx: _PostCtx) -> dict[str, Any]:
    raw = str(ctx.form.get("profiles_backup_text") or "").strip()
    cnt = ctx.store.restore_room_profiles(raw)
    if cnt > 0:
        return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote(f'Дозаписано профилей: {cnt}')}")
    return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профили для импорта не найдены')}")


def _post_delete_profile(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    msg_txt = "Профиль удалён"
    if pid:
        deleted, detached = ctx.store.delete_profile_with_report(pid)
        if deleted and detached:
            msg_txt = f"Профиль удалён (отвязан от: {', '.join(detached)})"
    return ctx.redir(f"/settings?tab=settings&section=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote(msg_txt)}")



def _post_set_season(ctx: _PostCtx) -> dict[str, Any]:
    mode = str(ctx.form.get("season_mode") or "auto").strip().lower()
    if mode not in ("auto", "winter", "summer"):
        mode = "auto"
    saved = ctx.store.set_season_config({"mode": mode})
    dev_q = f"&device_id={urllib.parse.quote(ctx.dev_id)}" if ctx.dev_id else ""
    if mode == "auto":
        has_w = bool(saved.get("winter_start") and saved.get("winter_end"))
        has_s = bool(saved.get("summer_start") and saved.get("summer_end"))
        if not has_w and not has_s:
            msg = "Режим «Авто» включён, но диапазоны дат не заданы в Настройках — сезонные правила погоды не активны"
            return ctx.redir(f"/settings?tab=control{dev_q}&kind=warn&msg={urllib.parse.quote(msg)}")
        msg = "Глобальный сезон: Авто"
    elif mode == "winter":
        msg = "Глобальный сезон: Зима"
    else:
        msg = "Глобальный сезон: Лето"
    return ctx.redir(f"/settings?tab=control{dev_q}&kind=ok&msg={urllib.parse.quote(msg)}")


def _post_save_season_dates(ctx: _PostCtx) -> dict[str, Any]:
    raw_fields = {
        "winter_start": str(ctx.form.get("winter_start") or "").strip(),
        "winter_end": str(ctx.form.get("winter_end") or "").strip(),
        "summer_start": str(ctx.form.get("summer_start") or "").strip(),
        "summer_end": str(ctx.form.get("summer_end") or "").strip(),
    }
    parsed = {}
    for k, v in raw_fields.items():
        if v:
            nm = normalize_mmdd(v)
            if not nm:
                return ctx.redir(f"/settings?tab=settings&section=system&kind=err&msg={urllib.parse.quote('Неверный формат даты (ожидается ММ-ДД, например 10-15)')}")
            parsed[k] = nm
        else:
            parsed[k] = ""
    ctx.store.set_season_config(parsed)
    dev_q = f"&device_id={urllib.parse.quote(ctx.dev_id)}" if ctx.dev_id else ""
    return ctx.redir(f"/settings?tab=settings&section=system{dev_q}&kind=ok&msg={urllib.parse.quote('Сезонные диапазоны дат сохранены')}")


def _post_save_weather(ctx: _PostCtx) -> dict[str, Any]:
    cur = ctx.store.get_weather_config()
    ignore = str(ctx.form.get("weather_ignore") or "").strip().lower() in ("1", "true", "on")
    if ignore:
        ctx.store.set_weather_config({**cur, "source": "none"})
        return ctx.redir(f"/settings?tab=settings&section=weather&kind=ok&msg={urllib.parse.quote('Настройки погоды сохранены (учёт отключён)')}")

    src = str(ctx.form.get("weather_source") or cur.get("last_source") or "sensor").strip().lower()
    if src not in ("sensor", "weather", "manual"):
        src = "sensor"
    if src == "sensor":
        eid = str(ctx.form.get("weather_sensor_entity") or "").strip()
    elif src == "weather":
        eid = str(ctx.form.get("weather_forecast_entity") or "").strip()
    else:
        eid = str(cur.get("entity_id") or "").strip()

    saved = ctx.store.set_weather_config(
        {
            "source": src,
            "last_source": src,
            "entity_id": eid,
            "manual_temp_c": safe_float(ctx.form.get("weather_manual_temp_c"), float(cur["manual_temp_c"])),
            "device_ctrl_enabled": str(ctx.form.get("weather_device_ctrl_enabled") or "").lower() in ("1", "true", "on"),
            "heater_below_c": safe_float(ctx.form.get("weather_heater_below_c"), float(cur["heater_below_c"])),
            "winter_below_c": safe_float(ctx.form.get("weather_winter_below_c"), float(cur["winter_below_c"])),
            "limit_enabled": str(ctx.form.get("weather_limit_enabled") or "").lower() in ("1", "true", "on"),
            "limit_winter_below_c": safe_float(ctx.form.get("weather_limit_winter_below_c"), float(cur["limit_winter_below_c"])),
            "limit_summer_above_c": safe_float(ctx.form.get("weather_limit_summer_above_c"), float(cur["limit_summer_above_c"])),
            "limit_step": safe_int(ctx.form.get("weather_limit_step"), int(cur["limit_step"])),
            "limit_min_speed": str(ctx.form.get("weather_limit_min_speed") or cur["limit_min_speed"]).strip().lower(),
            "comfort_enabled": str(ctx.form.get("weather_comfort_enabled") or "").lower() in ("1", "true", "on"),
            "comfort_winter_above_c": safe_float(ctx.form.get("weather_comfort_winter_above_c"), float(cur["comfort_winter_above_c"])),
            "comfort_summer_below_c": safe_float(ctx.form.get("weather_comfort_summer_below_c"), float(cur["comfort_summer_below_c"])),
            "comfort_step": safe_int(ctx.form.get("weather_comfort_step"), int(cur["comfort_step"])),
            "comfort_max_speed": str(ctx.form.get("weather_comfort_max_speed") or cur["comfort_max_speed"]).strip().lower(),
        }
    )
    if saved["source"] in ("sensor", "weather") and not saved["entity_id"]:
        return ctx.redir(f"/settings?tab=settings&section=weather&kind=warn&msg={urllib.parse.quote('Настройки сохранены, но сущность HA не выбрана')}")
    return ctx.redir(f"/settings?tab=settings&section=weather&kind=ok&msg={urllib.parse.quote('Настройки погоды сохранены')}")


def _post_save_instance_name(ctx: _PostCtx) -> dict[str, Any]:
    cand = str(ctx.form.get("instance_name") or "").strip()[:64]
    ctx.store.set_setting("instance_name", cand)
    if cand:
        return ctx.redir(f"/settings?tab=settings&section=system&kind=ok&msg={urllib.parse.quote(f'Имя инстанса сохранено: {cand}')}")
    return ctx.redir(f"/settings?tab=settings&section=system&kind=ok&msg={urllib.parse.quote('Имя инстанса сброшено на значение по умолчанию')}")


def _post_gen_pair_code(ctx: _PostCtx) -> dict[str, Any]:
    code, _exp = ctx.store.create_pair_code(ttl_sec=120)
    return ctx.redir(f"/settings?tab=settings&section=system&pair_code={urllib.parse.quote(code)}")


def _post_clear_logs(ctx: _PostCtx) -> dict[str, Any]:
    clear_logs()
    return ctx.redir(f"/settings?tab=settings&section=system&kind=ok&msg={urllib.parse.quote('Журнал очищен')}")


def _post_revoke_controller(ctx: _PostCtx) -> dict[str, Any]:
    kid = str(ctx.form.get("kid") or "").strip()
    if ctx.store.delete_trusted_controller(kid):
        return ctx.redir(f"/settings?tab=settings&section=system&kind=ok&msg={urllib.parse.quote(f'Контроллер {kid} отозван.')}")
    return ctx.redir(f"/settings?tab=settings&section=system&kind=err&msg={urllib.parse.quote(f'Контроллер {kid} не найден.')}")


def _post_save_controller_cidrs(ctx: _PostCtx) -> dict[str, Any]:
    import ipaddress
    kid = str(ctx.form.get("kid") or "").strip()
    ctrl = ctx.store.get_trusted_controller(kid)
    if not ctrl:
        return ctx.redir(f"/settings?tab=settings&section=system&kind=err&msg={urllib.parse.quote(f'Контроллер {kid} не найден.')}")
    del_cidr = str(ctx.form.get("del_cidr") or "").strip()
    raw_en_list = ctx.form_multi.get("cidr_enabled") if getattr(ctx, "form_multi", None) else None
    if raw_en_list is not None:
        enabled_vals = {str(x).strip() for x in raw_en_list if str(x).strip()}
    else:
        raw_en = ctx.form.get("cidr_enabled")
        enabled_vals = {str(raw_en).strip()} if raw_en else set()
    updated: list[dict[str, Any]] = []
    for item in ctrl.get("allowed_cidrs") or []:
        c_str = str(item.get("cidr") or "").strip()
        if not c_str or (del_cidr and c_str == del_cidr):
            continue
        entry_u: dict[str, Any] = {"cidr": c_str, "enabled": c_str in enabled_vals}
        if item.get("auto_kid"):
            entry_u["auto_kid"] = str(item["auto_kid"]).strip()
        updated.append(entry_u)
    new_cidr = str(ctx.form.get("new_cidr") or "").strip()
    if new_cidr:
        try:
            norm = str(ipaddress.ip_network(new_cidr, strict=False))
            if not any(x["cidr"] == norm for x in updated):
                updated.append({"cidr": norm, "enabled": True})
        except ValueError:
            return ctx.redir(f"/settings?tab=settings&section=system&kind=err&msg={urllib.parse.quote(f'Некорректный CIDR: {new_cidr}')}")
    ctx.store.update_controller_cidrs(kid, updated)
    return ctx.redir(f"/settings?tab=settings&section=system&kind=ok&msg={urllib.parse.quote('Доверенные сети контроллера обновлены.')}")


_POST_HANDLERS: dict[str, Callable[[_PostCtx], dict[str, Any]]] = {
    "dismiss_onboarding": _post_dismiss_onboarding,
    "save_timezone": _post_save_timezone,
    "set_season": _post_set_season,
    "save_season_dates": _post_save_season_dates,
    "save_weather": _post_save_weather,
    "save_pair": _post_save_pair,
    "delete_pair": _post_delete_pair,
    "validate_room": _post_validate_room,
    "restore_all_settings": _post_restore_all_settings,
    "control_cmd": _post_control_cmd,
    "control_modes": _post_control_modes,
    "window_override": _post_window_override,
    "save_device_rules": _post_control_params,
    "control_params": _post_control_params,
    "apply_room_profile": _post_apply_profile,
    "control_apply_profile": _post_apply_profile,
    "save_room_profile": _post_save_profile,
    "profile_save": _post_save_profile,
    "profile_rename": _post_profile_rename,
    "profile_update_desc": _post_profile_update_desc,
    "restore_profiles": _post_restore_profiles,
    "delete_room_profile": _post_delete_profile,
    "save_instance_name": _post_save_instance_name,
    "gen_pair_code": _post_gen_pair_code,
    "clear_logs": _post_clear_logs,
    "revoke_controller": _post_revoke_controller,
    "save_controller_cidrs": _post_save_controller_cidrs,
}


def handle_settings_post(
    store: StateStore,
    gateway: DeviceGateway,
    body_text: str,
    query_params: dict[str, str],
    headers: dict[str, str],
    client_ip: str = "",
) -> dict[str, Any]:
    base_path = extract_ingress_path(headers)
    form_multi = urllib.parse.parse_qs(body_text or "", keep_blank_values=True)
    form = {k: v[0] if v else "" for k, v in form_multi.items()}
    action = str(form.get("action") or "").strip()

    if not is_request_authenticated(headers, client_ip=client_ip):
        login_url = build_ha_authorize_url(headers, next_url="/settings")
        return {
            "statusCode": 401,
            "headers": {"Content-Type": "text/html; charset=utf-8"},
            "body": render_auth_error_page("Требуется авторизация через Home Assistant.", login_url=login_url, base_path=base_path),
        }

    tab = str(query_params.get("tab") or form.get("tab") or "control").strip().lower()
    dev_id = str(form.get("device_id") or query_params.get("device_id") or "").strip()
    ctx = _PostCtx(
        store=store,
        gateway=gateway,
        form=form,
        query_params=query_params,
        headers=headers,
        base_path=base_path,
        tab=tab,
        dev_id=dev_id,
        form_multi=form_multi,
    )
    handler = _POST_HANDLERS.get(action)
    if handler is not None:
        return handler(ctx)
    return ctx.redir(f"/settings?tab={urllib.parse.quote(tab)}&device_id={urllib.parse.quote(dev_id)}")
# BUILD_END: bld-20270102T0656Z-7d3e1a5c | prana_local_bridge/src/web_ui.py | merge sandbox indicator into orange (SB) version badge and prevent header wrapping glitches
