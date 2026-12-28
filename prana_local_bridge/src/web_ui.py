# FILE_BUILD: bld-20261228T0650Z-9c4e2a1f | prana_local_bridge/src/web_ui.py
import html
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from typing import Any

from automation import apply_prana_command, resolve_start_speed_for_co2
from config import SUPPORTED_TIMEZONES
from ha_client import DeviceGateway
from local_auth import (
    build_ha_authorize_url,
    is_request_authenticated,
    render_auth_error_page,
)
from local_storage import (
    normalize_mmdd,
    resolve_effective_season,
    StateStore,
    append_log,
    compute_next_window_boundary_utc,
    device_row_to_ui_dict,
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


def _render_nav_header(active_tab: str, req_dev_id: str) -> str:
    dev_q = f"&device_id={urllib.parse.quote(req_dev_id)}" if req_dev_id else ""
    tabs = [
        ("control", "Управление"),
        ("history", "История"),
        ("weather", "Погода"),
        ("profiles", "Профили"),
        ("settings", "Настройки"),
    ]
    nav_links = []
    for key, label in tabs:
        cls = "tab active" if active_tab == key else "tab"
        pwa_hide = ' data-pwa-hide="1"' if key in ("weather", "profiles", "settings") else ""
        nav_links.append(f'<a class="{cls}"{pwa_hide} href="/settings?tab={key}{dev_q}">{html.escape(label)}</a>')
    nav_links.append(f'<a class="tab" data-pwa-hide="1" href="/settings?tab=settings&help=1{dev_q}" title="Справка">?</a>')
    return (
        '<div class="topbar">'
        '<div class="brand" data-pwa-hide="1"><img src="/prana-192.png" alt="Prana" class="brand-ico"><span>Prana Local</span></div>'
        f'<div class="tabs">{"".join(nav_links)}</div>'
        "</div>"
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
                    f'<a class="btn-link" href="/settings?tab=settings&device_id={urllib.parse.quote(did)}">Настроить</a>'
                    f'<form method="post" action="/settings?tab=settings" style="margin:0;" onsubmit="return confirm(\'Удалить пару и её историю?\');">'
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
                '<a class="btn-primary-link" href="/settings?tab=settings&device_id=__new__">+ Новая пара</a>'
                '</div>'
            )
        else:
            body_html = (
                '<p class="hint">Настроенных пар пока нет. Добавьте первую пару устройств Home Assistant.</p>'
                '<div class="actions-row">'
                '<a class="btn-primary-link" href="/settings?tab=settings&device_id=__new__">+ Новая пара</a>'
                '</div>'
            )

        pair_card = f"""
        <div class="card">
          <h2>Пары: Рекуператор Prana + Датчик CO2</h2>
          {err_banner}
          <form method="get" action="/settings" style="margin-bottom:12px;">
            <input type="hidden" name="tab" value="settings">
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
                f'<form method="post" action="/settings?tab=settings" style="margin:0;" '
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
            <input type="hidden" name="tab" value="settings">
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
          <form id="pair_save_form" method="post" action="/settings?tab=settings">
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
            {f'<form method="post" action="/settings?tab=settings" style="margin:0;"><input type="hidden" name="action" value="validate_room"><input type="hidden" name="device_id" value="{html.escape(cur_room_id, quote=True)}"><button type="submit" class="btn-link">Проверить настройки</button></form>' if editing_dev else ""}
            {delete_btn}
            <a class="btn-link" href="/settings?tab=settings&device_id=__all__">К списку пар</a>
          </div>
        </div>
        """

    tz_card = f"""
    <div class="card" style="margin-top:12px;">
      <h2>Часовой пояс</h2>
      <form method="post" action="/settings?tab=settings" class="inline-form">
        <input type="hidden" name="action" value="save_timezone">
        <input type="hidden" name="device_id" value="{html.escape(req_clean or '__all__', quote=True)}">
        <select name="tz_name" aria-label="Часовой пояс">{_render_timezone_select(tz_name)}</select>
        <button type="submit" class="btn-primary">Сохранить пояс</button>
      </form>
    </div>
    """

    s_cfg = store.get_season_config() if hasattr(store, "get_season_config") else {}
    season_dates_card = f"""
    <div class="card" style="margin-top:12px;">
      <h2>Сезон</h2>
      <form method="post" action="/settings?tab=settings">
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
    """


    backup_card = """
    <div class="card" style="margin-top:12px;">
      <h2>Резервное копирование настроек</h2>
      <div class="actions-row" style="margin-top:0;justify-content:space-between;gap:8px;flex-wrap:nowrap;">
        <a class="btn-link" style="flex:1;text-align:center;white-space:nowrap;" href="/api/v1/settings/backup?download=1">Сохранить настройки</a>
        <button type="button" class="btn-link" style="flex:1;width:auto;margin-top:0;cursor:pointer;text-align:center;white-space:nowrap;" onclick="var b=document.getElementById('restore-settings-box');b.style.display=(b.style.display==='none'?'block':'none');">Загрузить настройки</button>
        <a class="btn-link" style="flex:1;text-align:center;white-space:nowrap;" href="/api/v1/report?download=1">Отчёт телеметрии</a>
      </div>
      <div id="restore-settings-box" style="display:none;margin-top:12px;padding:12px;background:#fff8c5;border:1px solid #d4a72c;border-radius:8px;">
        <form method="post" action="/settings?tab=settings" class="inline-form" onsubmit="return submitAllSettingsRestore(this);">
          <input type="hidden" name="action" value="restore_all_settings">
          <input type="hidden" name="settings_backup_text" value="">
          <input type="file" accept=".json" id="settings-restore-input" style="width:auto;max-width:280px;">
          <button type="submit" class="btn-danger">Загрузить с перезаписью</button>
        </form>
        <p class="meta" style="margin-top:8px;color:#6f4f00;">Внимание: загрузка полностью перезапишет все текущие пары, правила и профили, а также удалит телеметрию отсутствующих в файле пар.</p>
      </div>
    </div>
    """
    return pair_card + tz_card + season_dates_card + backup_card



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
) -> dict[str, Any]:
    nav = _render_nav_header(tab, req_dev_id)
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
    if tab == "params":
        tab = "profiles"
    if tab not in ("control", "history", "weather", "profiles", "settings"):
        tab = "control"
    req_dev_id = str(query_params.get("device_id") or "").strip()
    area_filter = str(query_params.get("area_id") or "").strip()
    show_help = str(query_params.get("help") or "").strip() in ("1", "true", "yes")
    toast_msg = str(query_params.get("msg") or "").strip()
    toast_kind = str(query_params.get("kind") or "ok").strip()
    toast = _toast_html(toast_kind, toast_msg) if toast_msg else ""

    devices, rules_by_id, lookahead_by_id, active_tz, tz_name = _load_ui_context(store)
    onb_modal = _render_onboarding_modal() if (show_help or (not devices and not store.is_onboarding_dismissed())) else ""

    if tab == "profiles":
        inner = _render_profiles_tab(
            devices,
            rules_by_id,
            "local",
            req_dev_id,
            active_tz,
            load_profiles_fn=lambda _uid, **_kw: store.list_profiles(),
            profile_usages=store.get_all_profile_usages(),
        )
    elif tab == "history":
        inner = _render_history_tab(
            "local",
            devices,
            rules_by_id,
            query_params,
            active_tz,
            load_bounds_fn=lambda _uid, did, **_kw: store.load_telemetry_bounds(did),
            load_range_fn=lambda _uid, did, s, e, **_kw: store.load_telemetry_range(did, s, e),
        )
    elif tab == "weather":
        try:
            ha_catalog = gateway.list_available_devices()
        except Exception:
            ha_catalog = {"weather_entities": [], "temperature_sensors": []}
        inner = _render_weather_tab(store, ha_catalog, active_tz=active_tz)
    elif tab == "settings":
        inner = _render_ha_pair_settings_tab(
            devices, rules_by_id, lookahead_by_id, active_tz, tz_name, gateway, req_dev_id, area_filter=area_filter, store=store
        )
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

    def redir(self, loc: str, extra: dict[str, str] | None = None) -> dict[str, Any]:
        return _redirect(loc, extra_headers=extra, base_path=self.base_path)


def _post_dismiss_onboarding(ctx: _PostCtx) -> dict[str, Any]:
    ctx.store.set_onboarding_dismissed(True)
    return ctx.redir("/settings?tab=settings")


def _post_save_timezone(ctx: _PostCtx) -> dict[str, Any]:
    tz_val = str(ctx.form.get("tz_name") or "").strip()
    if tz_val in SUPPORTED_TIMEZONES:
        ctx.store.set_tz_name(tz_val)
        return ctx.redir(f"/settings?tab=settings&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Часовой пояс сохранён')}")
    return ctx.redir(f"/settings?tab=settings&kind=err&msg={urllib.parse.quote('Некорректный часовой пояс')}")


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
    return ctx.redir(f"/settings?tab=settings&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Пара устройств сохранена')}")


def _post_delete_pair(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=settings")
    ctx.store.delete_device_state(ctx.dev_id)
    return ctx.redir(f"/settings?tab=settings&kind=ok&msg={urllib.parse.quote('Комната удалена')}")


def _post_validate_room(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=settings&kind=err&msg=" + urllib.parse.quote("Выберите комнату"))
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
        ov_mode = "force_in" if mode_cmd == "cycle_start" else "force_out"
        target_b = "end" if mode_cmd == "cycle_start" else "start"
        rule = ctx.store.get_or_default_rule(ctx.dev_id, ensure_row=False)
        now_local = datetime.now(ctx.store.get_tz())
        lh = ctx.store.get_lookahead_state(ctx.dev_id) or {}
        until_dt = compute_next_window_boundary_utc(
            now_local, str(rule.get("window_start") or ""), str(rule.get("window_end") or ""), target_boundary=target_b
        )
        ctx.store.upsert_lookahead_state(
            ctx.dev_id,
            {
                **lh,
                "window_override_mode": ov_mode,
                "window_override_until": until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if until_dt else None,
            },
        )
        until_iso = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if until_dt else None
        start_speed: str | None = None
        if mode_cmd == "cycle_start" and not bool(dev_row.get("is_on")):
            start_speed = resolve_start_speed_for_co2(
                rule,
                dev_row.get("co2_ppm"),
                prev_level=dev_row.get("co2_level"),
            )
            apply_prana_command(ctx.store, ctx.gateway, ctx.dev_id, is_on=True, speed=start_speed, manual=False)
        elif mode_cmd == "cycle_stop" and bool(dev_row.get("is_on")):
            apply_prana_command(ctx.store, ctx.gateway, ctx.dev_id, is_on=False, manual=False)
        log_payload: dict[str, Any] = {
            "device_id": ctx.dev_id,
            "action": mode_cmd,
            "mode": ov_mode,
            "until": until_iso,
        }
        if start_speed is not None:
            log_payload["speed"] = start_speed
        append_log("prana_window_override", log_payload)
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
        until_iso = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if until_dt else None
        ctx.store.upsert_lookahead_state(
            ctx.dev_id,
            {
                **lh,
                "window_override_mode": mode,
                "window_override_until": until_iso,
            },
        )
        append_log("prana_window_override", {"device_id": ctx.dev_id, "action": "window_override", "mode": mode, "until": until_iso})
    else:
        ctx.store.upsert_lookahead_state(ctx.dev_id, {**lh, "window_override_mode": "", "window_override_until": None})
        append_log("prana_window_override", {"device_id": ctx.dev_id, "action": "window_override", "mode": "clear", "until": None})
    return ctx.redir(f"/settings?tab=control&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Режим окна обновлён')}")


def _post_control_params(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=profiles")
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
    ws_raw = ctx.form.get("win_start") if "win_start" in ctx.form else ctx.form.get("window_start")
    we_raw = ctx.form.get("win_end") if "win_end" in ctx.form else ctx.form.get("window_end")
    cur_rule["window_start"] = normalize_hhmm(ws_raw)
    cur_rule["window_end"] = normalize_hhmm(we_raw)
    ctx.store.upsert_rule(ctx.dev_id, cur_rule)
    if cur_rule.get("auto_co2") is not None:
        ctx.store.upsert_device_state(ctx.dev_id, {"auto_co2": bool(cur_rule["auto_co2"])})
    return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Правила сохранены')}")


def _post_apply_profile(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    if ctx.dev_id and pid and ctx.store.apply_room_profile(ctx.dev_id, pid) is not None:
        return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль применён')}")
    return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профиль не найден')}")


def _post_save_profile(ctx: _PostCtx) -> dict[str, Any]:
    if not ctx.dev_id:
        return ctx.redir("/settings?tab=profiles")
    pname = str(ctx.form.get("profile_name") or "").strip()
    pdesc = str(ctx.form.get("description") or "").strip()
    pid = str(ctx.form.get("profile_id") or "").strip()
    if not pname:
        return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Укажите имя профиля')}")
    ctx.store.save_room_profile_from_device(ctx.dev_id, pname, description=pdesc, profile_id=pid)
    return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль сохранён')}")


def _post_profile_rename(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    new_name = str(ctx.form.get("new_profile_name") or "").strip()
    if not pid or not new_name:
        return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Укажите профиль и новое имя')}")
    if ctx.store.find_profile_by_name(new_name, exclude_id=pid) is not None:
        return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote(f'Профиль с именем «{new_name}» уже существует')}")
    if ctx.store.rename_room_profile(pid, new_name):
        return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль переименован')}")
    return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профиль не найден')}")


def _post_profile_update_desc(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    new_desc = str(ctx.form.get("new_profile_description") or "").strip()
    if pid and ctx.store.update_room_profile_description(pid, new_desc):
        return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote('Описание профиля обновлено')}")
    return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профиль не найден')}")


def _post_restore_profiles(ctx: _PostCtx) -> dict[str, Any]:
    raw = str(ctx.form.get("profiles_backup_text") or "").strip()
    cnt = ctx.store.restore_room_profiles(raw)
    if cnt > 0:
        return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote(f'Дозаписано профилей: {cnt}')}")
    return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=err&msg={urllib.parse.quote('Профили для импорта не найдены')}")


def _post_delete_profile(ctx: _PostCtx) -> dict[str, Any]:
    pid = str(ctx.form.get("profile_id") or "").strip()
    msg_txt = "Профиль удалён"
    if pid:
        deleted, detached = ctx.store.delete_profile_with_report(pid)
        if deleted and detached:
            msg_txt = f"Профиль удалён (отвязан от: {', '.join(detached)})"
    return ctx.redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(ctx.dev_id)}&kind=ok&msg={urllib.parse.quote(msg_txt)}")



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
                return ctx.redir(f"/settings?tab=settings&kind=err&msg={urllib.parse.quote('Неверный формат даты (ожидается ММ-ДД, например 10-15)')}")
            parsed[k] = nm
        else:
            parsed[k] = ""
    ctx.store.set_season_config(parsed)
    dev_q = f"&device_id={urllib.parse.quote(ctx.dev_id)}" if ctx.dev_id else ""
    return ctx.redir(f"/settings?tab=settings{dev_q}&kind=ok&msg={urllib.parse.quote('Сезонные диапазоны дат сохранены')}")


def _post_save_weather(ctx: _PostCtx) -> dict[str, Any]:
    cur = ctx.store.get_weather_config()
    ignore = str(ctx.form.get("weather_ignore") or "").strip().lower() in ("1", "true", "on")
    if ignore:
        ctx.store.set_weather_config({**cur, "source": "none"})
        return ctx.redir(f"/settings?tab=weather&kind=ok&msg={urllib.parse.quote('Настройки погоды сохранены (учёт отключён)')}")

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
        return ctx.redir(f"/settings?tab=weather&kind=warn&msg={urllib.parse.quote('Настройки сохранены, но сущность HA не выбрана')}")
    return ctx.redir(f"/settings?tab=weather&kind=ok&msg={urllib.parse.quote('Настройки погоды сохранены')}")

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
    form = {k: v[0] if v else "" for k, v in urllib.parse.parse_qs(body_text or "", keep_blank_values=True).items()}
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
    )
    handler = _POST_HANDLERS.get(action)
    if handler is not None:
        return handler(ctx)
    return ctx.redir(f"/settings?tab={urllib.parse.quote(tab)}&device_id={urllib.parse.quote(dev_id)}")
# BUILD_END: bld-20261228T0650Z-9c4e2a1f | prana_local_bridge/src/web_ui.py | align settings buttons, log window override, and use CO2 start speed
