# FILE_BUILD: bld-20261218T1415Z-be21d3f4 | src/web_ui.py
import html
import json
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Any

from automation import apply_prana_command
from config import SUPPORTED_TIMEZONES
from ha_client import DeviceGateway
from local_auth import (
    build_auth_cookie_header,
    create_session_token,
    is_request_authenticated,
    render_pin_login_page,
    verify_pin,
)
from local_storage import (
    read_recent_logs,
    StateStore,
    compute_next_window_boundary_utc,
    device_row_to_ui_dict,
)
from settings_ui import (
    _html_page,
    _render_control_tab,
    _render_device_params_tables,
    _render_history_tab,
    _render_profiles_tab,
    _render_timezone_select,
    _select_active_device,
    _toast_html,
)
from utils import apply_ingress_prefix, extract_ingress_path, normalize_hhmm, safe_float, safe_int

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
        ("profiles", "Профили"),
        ("params", "Параметры"),
        ("history", "История"),
    ]
    nav_links = []
    for key, label in tabs:
        cls = "tab active" if active_tab == key else "tab"
        nav_links.append(f'<a class="{cls}" href="/settings?tab={key}{dev_q}">{html.escape(label)}</a>')
    gear_cls = "tab active" if active_tab == "settings" else "tab"
    nav_links.append(f'<a class="{gear_cls}" href="/settings?tab=settings{dev_q}" title="Настройки">&#9881;</a>')
    return (
        '<div class="topbar">'
        '<div class="brand"><img src="/prana-192.png" alt="Prana" class="brand-ico"><span>Prana Local</span></div>'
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

    recent_logs = list(reversed(read_recent_logs(tail=50)))
    if recent_logs:
        log_lines: list[str] = []
        for entry in recent_logs:
            ts = html.escape(str(entry.get("ts") or ""))
            lvl = html.escape(str(entry.get("level") or "info").upper())
            ev = html.escape(str(entry.get("event") or ""))
            det = html.escape(json.dumps(entry.get("details") or {}, ensure_ascii=False))
            log_lines.append(f"[{ts}] {lvl} {ev} {det}")
        logs_body = f'<pre class="log-box">{"\n".join(log_lines)}</pre>'
    else:
        logs_body = '<p class="hint">Записей в журнале пока нет.</p>'

    logs_card = f"""
    <div class="card" style="margin-top:12px;">
      <h2>Журнал событий (логи)</h2>
      <div class="actions-row" style="margin-top:0;margin-bottom:8px;">
        <a class="btn-primary-link" href="/api/v1/logs?download=1" download="prana.jsonl">Скачать prana.jsonl</a>
        <a class="btn-link" href="/settings?tab=settings&device_id={html.escape(req_clean or '__all__', quote=True)}">Обновить логи</a>
      </div>
      {logs_body}
    </div>
    """

    return pair_card + tz_card + logs_card


def _wrap_local_page(
    tab: str,
    devices: list[dict[str, Any]],
    req_dev_id: str,
    inner_html: str,
    toast_html: str = "",
    extra_headers: dict[str, str] | None = None,
    base_path: str = "",
) -> dict[str, Any]:
    nav = _render_nav_header(tab, req_dev_id)
    extra_css = """
    <style>
      .topbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px;}
      .brand{display:flex;align-items:center;gap:8px;font-weight:700;font-size:17px;color:#1f2328;}
      .brand-ico{width:24px;height:24px;border-radius:6px;}
      .tabs{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0;border-bottom:0;padding-bottom:0;}
      .btn-primary{padding:8px 14px;border-radius:8px;border:0;background:#1f6feb;color:#fff;font-weight:600;cursor:pointer;font-size:13.5px;width:auto;margin-top:0;}
      .btn-danger{padding:8px 14px;border-radius:8px;border:0;background:#cf222e;color:#fff;font-weight:600;cursor:pointer;font-size:13.5px;width:auto;margin-top:0;}
      .inline-form{display:flex;flex-wrap:wrap;gap:8px;align-items:center;}
      .actions-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:12px;}
      .pair-list{display:flex;flex-direction:column;gap:8px;}
      .pair-item{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;border:1px solid #d0d7de;border-radius:8px;background:#f6f8fa;}
      .pair-info{min-width:0;flex:1;}
      .pair-title{font-size:14px;font-weight:700;color:#1f2328;}
      .pair-meta{font-size:12px;color:#57606a;margin-top:2px;word-break:break-word;}
      .pair-acts{display:flex;gap:6px;align-items:center;flex-shrink:0;}
      .btn-link{display:inline-block;padding:7px 11px;border-radius:8px;border:1px solid #d0d7de;background:#ffffff;color:#1f2328;text-decoration:none;font-size:12.5px;font-weight:600;}
      .btn-primary-link{display:inline-block;padding:8px 14px;border-radius:8px;border:0;background:#1f6feb;color:#fff;text-decoration:none;font-size:13.5px;font-weight:600;}
      .btn-sm{padding:7px 11px;font-size:12.5px;}
      .inline-form select{width:auto;flex:1;min-width:180px;}
      .grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;align-items:end;}
      .field-row{display:flex;flex-direction:column;gap:4px;min-width:0;}
      .field-row label{font-size:12px;font-weight:600;color:#24292f;margin:0;}
      .field-row input,.field-row select{width:100%;max-width:100%;box-sizing:border-box;padding:7px 9px;border-radius:8px;border:1px solid #d0d7de;background:#ffffff;color:#1f2328;font-size:13px;}
      .mapping-box{margin-top:12px;padding:10px 12px;border:1px solid #d0d7de;border-radius:10px;background:#f6f8fa;}
      .mapping-box summary{cursor:pointer;font-size:13px;font-weight:600;color:#1f2328;}
      .mapping-grid{display:grid;grid-template-columns:1fr;gap:7px;margin-top:8px;}
      .mapping-box .field-row label{font-size:11.5px;color:#57606a;font-weight:600;}
      .mapping-box .field-row select{font-size:11.5px;padding:5px 8px;background:#ffffff;color:#1f2328;}
      .hint{font-size:11.5px;color:#57606a;margin:6px 0;}
      .warn-txt{color:#9a6700;font-weight:600;}
      .banner-warn{padding:10px 12px;border-radius:8px;background:#fff8c5;border:1px solid #d4a72c;color:#6e4900;margin-bottom:12px;font-size:12.5px;}
      .log-box{max-height:320px;overflow:auto;padding:10px;border-radius:8px;background:#0d1117;color:#c9d1d9;font-size:11.5px;line-height:1.45;margin:0;white-space:pre-wrap;word-break:break-word;}
    </style>
    """
    res = _html_page("Prana Local", extra_css + toast_html + nav + inner_html, extra_headers=extra_headers)
    if base_path and isinstance(res.get("body"), str):
        res["body"] = apply_ingress_prefix(res["body"], base_path)
    return res


def handle_settings_get(
    store: StateStore,
    gateway: DeviceGateway,
    query_params: dict[str, str],
    headers: dict[str, str],
) -> dict[str, Any]:
    base_path = extract_ingress_path(headers)
    if not is_request_authenticated(headers):
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "text/html; charset=utf-8"},
            "body": render_pin_login_page(base_path=base_path),
        }

    tab = str(query_params.get("tab") or "control").strip().lower()
    if tab not in ("control", "profiles", "params", "history", "settings"):
        tab = "control"
    req_dev_id = str(query_params.get("device_id") or "").strip()
    area_filter = str(query_params.get("area_id") or "").strip()
    toast_msg = str(query_params.get("msg") or "").strip()
    toast_kind = str(query_params.get("kind") or "ok").strip()
    toast = _toast_html(toast_kind, toast_msg) if toast_msg else ""

    devices, rules_by_id, lookahead_by_id, active_tz, tz_name = _load_ui_context(store)

    if tab == "profiles":
        inner = _render_profiles_tab(
            devices,
            rules_by_id,
            "local",
            req_dev_id,
            active_tz,
            load_profiles_fn=lambda _uid, **_kw: store.list_profiles(),
        )
    elif tab == "params":
        inner = _render_device_params_tables(devices, rules_by_id, lookahead_by_id, active_tz, req_dev_id)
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
    elif tab == "settings":
        inner = _render_ha_pair_settings_tab(
            devices, rules_by_id, lookahead_by_id, active_tz, tz_name, gateway, req_dev_id, area_filter=area_filter
        )
    else:
        inner = _render_control_tab(devices, rules_by_id, lookahead_by_id, req_dev_id, active_tz=active_tz)

    return _wrap_local_page(tab, devices, req_dev_id, inner, toast_html=toast, base_path=base_path)


def _redirect(location: str, extra_headers: dict[str, str] | None = None, base_path: str = "") -> dict[str, Any]:
    loc = str(location or "/settings")
    bp = str(base_path or "").strip().rstrip("/")
    if bp and loc.startswith("/") and not (loc == bp or loc.startswith(bp + "/")):
        loc = f"{bp}{loc}"
    hdrs = {"Location": loc, "Content-Type": "text/plain; charset=utf-8"}
    if extra_headers:
        hdrs.update(extra_headers)
    return {"statusCode": 303, "headers": hdrs, "body": ""}


def handle_settings_post(
    store: StateStore,
    gateway: DeviceGateway,
    body_text: str,
    query_params: dict[str, str],
    headers: dict[str, str],
) -> dict[str, Any]:
    base_path = extract_ingress_path(headers)
    def _redir(loc: str, extra: dict[str, str] | None = None) -> dict[str, Any]:
        return _redirect(loc, extra_headers=extra, base_path=base_path)
    form = {k: v[0] if v else "" for k, v in urllib.parse.parse_qs(body_text or "", keep_blank_values=True).items()}
    action = str(form.get("action") or "").strip()

    if action == "pin_login":
        pin_val = str(form.get("pin") or "")
        next_url = str(form.get("next") or "/settings")
        if not next_url.startswith("/"):
            next_url = "/settings"
        if verify_pin(pin_val):
            tok = create_session_token()
            return _redir(next_url, {"Set-Cookie": build_auth_cookie_header(tok)})
        return {
            "statusCode": 401,
            "headers": {"Content-Type": "text/html; charset=utf-8"},
            "body": render_pin_login_page(error_msg="Неверный PIN-код", next_url=next_url, base_path=base_path),
        }

    if not is_request_authenticated(headers):
        return {
            "statusCode": 401,
            "headers": {"Content-Type": "text/html; charset=utf-8"},
            "body": render_pin_login_page(error_msg="Требуется авторизация", base_path=base_path),
        }

    tab = str(query_params.get("tab") or form.get("tab") or "control").strip().lower()
    dev_id = str(form.get("device_id") or query_params.get("device_id") or "").strip()

    if action == "save_timezone":
        tz_val = str(form.get("tz_name") or "").strip()
        if tz_val in SUPPORTED_TIMEZONES:
            store.set_tz_name(tz_val)
            return _redir(f"/settings?tab=settings&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Часовой пояс сохранён')}")
        return _redir(f"/settings?tab=settings&kind=err&msg={urllib.parse.quote('Некорректный часовой пояс')}")

    if action == "save_pair":
        prana_ha_id = str(form.get("prana_ha_device_id") or "").strip()
        sensor_ha_id = str(form.get("sensor_ha_device_id") or "").strip()
        room_name = str(form.get("device_name") or "").strip()
        try:
            catalog = gateway.list_available_devices()
        except Exception:
            catalog = {"prana_devices": [], "co2_devices": [], "areas": []}

        prana_obj = next((d for d in catalog.get("prana_devices", []) if d.get("ha_device_id") == prana_ha_id), None)
        co2_obj = next((d for d in catalog.get("co2_devices", []) if d.get("ha_device_id") == sensor_ha_id), None)
        prana_ha_name = str((prana_obj or {}).get("name") or prana_ha_id)
        sensor_ha_name = str((co2_obj or {}).get("name") or sensor_ha_id)
        prana_area_name = str((prana_obj or {}).get("area_name") or "").strip()
        eff_name = room_name or prana_area_name or prana_ha_name or "Prana Room"

        if not dev_id:
            slug = re.sub(r"[^a-z0-9_-]+", "_", eff_name.lower()).strip("_")
            base_id = slug or f"room_{int(datetime.now(timezone.utc).timestamp())}"
            cand = base_id
            idx = 2
            while store.get_device_state(cand) is not None:
                cand = f"{base_id}_{idx}"
                idx += 1
            dev_id = cand

        entity_mapping: dict[str, str] = {}
        for role_key, _, _, _ in _PAIR_ROLES:
            val = str(form.get(f"map_{role_key}") or "").strip()
            if val:
                entity_mapping[role_key] = val

        store.upsert_device_state(
            dev_id,
            {
                "device_name": eff_name,
                "prana_ha_device_id": prana_ha_id,
                "prana_ha_device_name": prana_ha_name,
                "sensor_ha_device_id": sensor_ha_id,
                "sensor_ha_device_name": sensor_ha_name,
                "entity_mapping": entity_mapping,
                "auto_co2": True if store.get_device_state(dev_id) is None else store.get_device_state(dev_id).get("auto_co2", True),
            },
        )
        store.get_or_default_rule(dev_id, device_name=eff_name, ensure_row=True)
        return _redir(f"/settings?tab=settings&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Пара устройств сохранена')}")

    if action == "delete_pair" and dev_id:
        store.delete_device_state(dev_id)
        return _redir(f"/settings?tab=settings&kind=ok&msg={urllib.parse.quote('Комната удалена')}")

    if action == "control_cmd" and dev_id:
        dev_row = store.get_device_state(dev_id)
        if dev_row is None:
            return _redir("/settings?tab=control&kind=err&msg=Комната%20не%20найдена")
        power_raw = str(form.get("power_cmd") or form.get("is_on") or "").strip().lower()
        is_on_val: bool | None = (
            True if power_raw in ("1", "true", "on")
            else (False if power_raw in ("0", "false", "off") else None)
        )
        speed_val = str(form.get("speed_cmd") or form.get("speed") or "").strip() or None
        prog_raw = str(form.get("program_cmd") or "").strip().lower()
        if prog_raw == "heat":
            heater_val: bool | None = True
        elif prog_raw == "normal":
            heater_val = False
        else:
            heater_raw = str(form.get("mini_heater") or "").strip().lower()
            heater_val = (
                True if heater_raw in ("1", "true", "on")
                else (False if heater_raw in ("0", "false", "off") else None)
            )
        auto_raw = str(form.get("auto_co2") or "").strip().lower()
        vac_raw = str(form.get("vacation_mode") or "").strip().lower()

        patch: dict[str, Any] = {}
        if auto_raw in ("1", "true", "on", "0", "false", "off"):
            patch["auto_co2"] = auto_raw in ("1", "true", "on")
        if vac_raw in ("1", "true", "on", "0", "false", "off"):
            patch["vacation_mode"] = vac_raw in ("1", "true", "on")
        if patch:
            store.upsert_device_state(dev_id, patch)

        if is_on_val is not None or speed_val is not None or heater_val is not None:
            res = apply_prana_command(store, gateway, dev_id, is_on=is_on_val, speed=speed_val, mini_heater=heater_val, manual=True)
            if not res.get("ok"):
                return _redir(f"/settings?tab=control&device_id={urllib.parse.quote(dev_id)}&kind=err&msg={urllib.parse.quote('Ошибка отправки команды в HA')}")
        return _redir(f"/settings?tab=control&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Команда применена')}")

    if action == "control_modes" and dev_id:
        dev_row = store.get_device_state(dev_id)
        if dev_row is None:
            return _redir("/settings?tab=control&kind=err&msg=Комната%20не%20найдена")
        mode_cmd = str(form.get("mode_cmd") or "").strip().lower()
        if mode_cmd in ("vac_on", "vac_off"):
            vac_next = mode_cmd == "vac_on"
            store.upsert_device_state(dev_id, {"vacation_mode": vac_next})
            if vac_next and bool(dev_row.get("is_on")):
                apply_prana_command(store, gateway, dev_id, is_on=False, manual=False)
            msg_txt = "Режим отпуска включён" if vac_next else "Режим отпуска выключен"
            return _redir(f"/settings?tab=control&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote(msg_txt)}")
        if mode_cmd in ("cycle_start", "cycle_stop"):
            ov_mode = "force_in" if mode_cmd == "cycle_start" else "force_out"
            target_b = "end" if mode_cmd == "cycle_start" else "start"
            rule = store.get_or_default_rule(dev_id, ensure_row=False)
            now_local = datetime.now(store.get_tz())
            lh = store.get_lookahead_state(dev_id) or {}
            until_dt = compute_next_window_boundary_utc(
                now_local, str(rule.get("window_start") or ""), str(rule.get("window_end") or ""), target_boundary=target_b
            )
            store.upsert_lookahead_state(
                dev_id,
                {
                    **lh,
                    "window_override_mode": ov_mode,
                    "window_override_until": until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if until_dt else None,
                },
            )
            if mode_cmd == "cycle_start" and not bool(dev_row.get("is_on")):
                apply_prana_command(store, gateway, dev_id, is_on=True, speed="quiet", manual=False)
            elif mode_cmd == "cycle_stop" and bool(dev_row.get("is_on")):
                apply_prana_command(store, gateway, dev_id, is_on=False, manual=False)
            msg_txt = "Цикл запущен досрочно" if mode_cmd == "cycle_start" else "Цикл завершён досрочно"
            return _redir(f"/settings?tab=control&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote(msg_txt)}")
        return _redir(f"/settings?tab=control&device_id={urllib.parse.quote(dev_id)}")

    if action == "window_override" and dev_id:
        mode = str(form.get("override_mode") or "").strip().lower()
        rule = store.get_or_default_rule(dev_id, ensure_row=False)
        now_local = datetime.now(store.get_tz())
        lh = store.get_lookahead_state(dev_id) or {}
        if mode in ("force_in", "force_out"):
            target_b = "start" if mode == "force_out" else "end"
            until_dt = compute_next_window_boundary_utc(
                now_local, str(rule.get("window_start") or ""), str(rule.get("window_end") or ""), target_boundary=target_b
            )
            store.upsert_lookahead_state(
                dev_id,
                {
                    **lh,
                    "window_override_mode": mode,
                    "window_override_until": until_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if until_dt else None,
                },
            )
        else:
            store.upsert_lookahead_state(dev_id, {**lh, "window_override_mode": "", "window_override_until": None})
        return _redir(f"/settings?tab=control&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Режим окна обновлён')}")

    if action in ("save_device_rules", "control_params") and dev_id:
        cur_rule = store.get_or_default_rule(dev_id, ensure_row=False)
        cur_rule["yellow_ppm"] = safe_float(form.get("yellow_ppm"), cur_rule["yellow_ppm"])
        cur_rule["red_ppm"] = safe_float(form.get("red_ppm"), cur_rule["red_ppm"])
        cur_rule["hysteresis_ppm"] = safe_float(form.get("hysteresis_ppm"), cur_rule["hysteresis_ppm"])
        cur_rule["window_minutes"] = max(5, safe_int(form.get("window_minutes"), cur_rule["window_minutes"]))
        cur_rule["look_ahead_minutes"] = max(5, safe_int(form.get("look_ahead_minutes"), cur_rule["look_ahead_minutes"]))
        cur_rule["min_r2"] = max(0.0, min(1.0, safe_float(form.get("min_r2"), cur_rule["min_r2"])))
        cur_rule["min_slope_ppm_h"] = max(0.0, safe_float(form.get("min_slope_ppm_h"), cur_rule["min_slope_ppm_h"]))
        cur_rule["min_hold_minutes"] = max(0, safe_int(form.get("min_hold_minutes"), cur_rule["min_hold_minutes"]))
        cur_rule["min_points"] = max(3, safe_int(form.get("min_points"), cur_rule["min_points"]))
        if "predictive_enabled" in form:
            cur_rule["predictive_enabled"] = str(form.get("predictive_enabled") or "").lower() in ("1", "true", "on")
        if "ignore_negative_slope" in form:
            cur_rule["ignore_negative_slope"] = str(form.get("ignore_negative_slope") or "").lower() in ("1", "true", "on")
        for sk in ("speed_green", "speed_yellow", "speed_red"):
            sv = str(form.get(sk) or "").strip()
            if sv:
                cur_rule[sk] = sv
        ws_raw = form.get("win_start") if "win_start" in form else form.get("window_start")
        we_raw = form.get("win_end") if "win_end" in form else form.get("window_end")
        cur_rule["window_start"] = normalize_hhmm(ws_raw)
        cur_rule["window_end"] = normalize_hhmm(we_raw)
        store.upsert_rule(dev_id, cur_rule)
        return _redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Правила сохранены')}")

    if action in ("apply_room_profile", "control_apply_profile") and dev_id:
        pid = str(form.get("profile_id") or "").strip()
        if pid and store.apply_room_profile(dev_id, pid) is not None:
            return _redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль применён')}")
        return _redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(dev_id)}&kind=err&msg={urllib.parse.quote('Профиль не найден')}")

    if action in ("save_room_profile", "profile_save") and dev_id:
        pname = str(form.get("profile_name") or "").strip()
        pdesc = str(form.get("description") or "").strip()
        pid = str(form.get("profile_id") or "").strip()
        if not pname:
            return _redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(dev_id)}&kind=err&msg={urllib.parse.quote('Укажите имя профиля')}")
        store.save_room_profile_from_device(dev_id, pname, description=pdesc, profile_id=pid)
        return _redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль сохранён')}")

    if action == "delete_room_profile":
        pid = str(form.get("profile_id") or "").strip()
        if pid:
            store.delete_profile(pid)
        return _redir(f"/settings?tab=profiles&device_id={urllib.parse.quote(dev_id)}&kind=ok&msg={urllib.parse.quote('Профиль удалён')}")

    return _redir(f"/settings?tab={urllib.parse.quote(tab)}&device_id={urllib.parse.quote(dev_id)}")
# BUILD_END: bld-20261218T1415Z-be21d3f4 | src/web_ui.py | add logs viewer and prana.jsonl download card in settings tab
