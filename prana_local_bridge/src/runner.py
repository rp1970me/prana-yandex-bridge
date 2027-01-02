# FILE_BUILD: bld-20270102T1024Z-8a3f2d1e | prana_local_bridge/src/runner.py
import base64
import json
import argparse
import os
import signal
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from automation import apply_prana_command, run_cron_cycle
from config import ADDON_VERSION, CRON_INTERVAL_SEC, LOCAL_DB_PATH, LOCAL_HTTP_HOST, LOCAL_HTTP_PORT, SANDBOX_MODE
from ha_client import DeviceGateway, read_outdoor_temperature
from local_auth import (
    extract_controller_token,
    parse_ed25519_pubkey,
    verify_controller_request,
    build_app_origin,
    build_auth_cookie_header,
    build_ha_authorize_url,
    create_session_token,
    exchange_ha_auth_code,
    is_request_authenticated,
    render_auth_error_page,
    resolve_ha_public_base,
    verify_oauth_state,
)
from local_storage import (
    StateStore,
    append_log,
    clear_logs,
    device_row_to_ui_dict,
    get_daily_log_health,
    read_raw_log_text,
    read_recent_logs,
    resolve_host_id,
    resolve_instance_info,
    resolve_instance_uuid,
    resolve_effective_window,
    resolve_runtime_mode,
)
from report import build_logs_filename, build_markdown_report, build_report_filename
from utils import extract_ingress_path, normalize_hhmm, parse_utc_dt
from web_ui import handle_settings_get, handle_settings_post

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
PROCESS_STARTED_MONO = time.monotonic()

_LISTEN_PORTS_CACHE: dict[str, Any] = {"ts": 0.0, "ports": None}


def resolve_listen_ports(*, force_refresh: bool = False) -> list[str]:
    base_port = int(LOCAL_HTTP_PORT)
    out = [str(base_port)]
    sup_token = os.environ.get("SUPERVISOR_TOKEN", "").strip()
    if not sup_token:
        return out
    now_m = time.monotonic()
    if not force_refresh and _LISTEN_PORTS_CACHE["ports"] is not None and (now_m - float(_LISTEN_PORTS_CACHE["ts"])) < 60.0:
        return list(_LISTEN_PORTS_CACHE["ports"])
    try:
        import urllib.request
        req = urllib.request.Request(
            "http://supervisor/addons/self/info",
            headers={"Authorization": f"Bearer {sup_token}", "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        data = parsed.get("data") if isinstance(parsed, dict) and isinstance(parsed.get("data"), dict) else parsed
        net = data.get("network") if isinstance(data, dict) else None
        if isinstance(net, dict):
            key = f"{base_port}/tcp"
            ext_val = net.get(key)
            if ext_val is None:
                for k, v in net.items():
                    if str(k).split("/")[0].strip() == str(base_port) and v is not None:
                        ext_val = v
                        break
            if ext_val is not None:
                try:
                    ext_int = int(ext_val)
                    if 1 <= ext_int <= 65535:
                        mapping = f"{base_port}:{ext_int}"
                        if mapping not in out:
                            out.append(mapping)
                except (TypeError, ValueError):
                    pass
    except Exception as exc:
        append_log("resolve_listen_ports_error", {"error": str(exc)}, level="debug")
    _LISTEN_PORTS_CACHE["ts"] = now_m
    _LISTEN_PORTS_CACHE["ports"] = list(out)
    return out

def _compute_health_status(store: StateStore, db_ok: Any, cs: dict[str, Any]) -> tuple[str, str]:
    db_is_ok = bool(db_ok.get("ok")) if isinstance(db_ok, dict) else bool(db_ok)
    reasons: list[str] = []
    state = "healthy"
    if not db_is_ok:
        state = "error"
        reasons.append("Ошибка БД (db_ok=false)")
    if cs.get("last_cron_ok") is False:
        state = "error"
        reasons.append("Последний цикл cron завершился с ошибкой")
    try:
        log_h = get_daily_log_health(store.get_tz())
        l_st = str(log_h.get("status") or "healthy").lower()
        ev = log_h.get("event") if isinstance(log_h.get("event"), dict) else None
        if l_st == "error":
            state = "error"
            ev_name = str((ev or {}).get("event") or "log_error")
            reasons.append(f"Ошибка в логе за сутки: {ev_name}")
        elif l_st == "warn" and state != "error":
            state = "warn"
            ev_name = str((ev or {}).get("event") or "log_warn")
            reasons.append(f"Предупреждение в логе за сутки: {ev_name}")
    except Exception as exc:
        append_log("daily_log_health_error", {"error": str(exc)}, level="debug")
    return state, "; ".join(reasons)


def _build_manifest_json(base_path: str = "") -> str:
    bp = str(base_path or "").strip().rstrip("/")
    return json.dumps(
        {
            "name": "Prana Local",
            "short_name": "Prana",
            "start_url": f"{bp}/settings?tab=control",
            "display": "standalone",
            "background_color": "#f7f8fa",
            "theme_color": "#1f6feb",
            "icons": [
                {"src": f"{bp}/prana-192.png", "sizes": "192x192", "type": "image/png"},
                {"src": f"{bp}/prana-512.png", "sizes": "512x512", "type": "image/png"},
            ],
        },
        ensure_ascii=False,
    )

_SW_JS = (
    "self.addEventListener('install', () => self.skipWaiting());\n"
    "self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));\n"
)


def _json_response(data: Any, status_code: int = 200) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "body": json.dumps(data, ensure_ascii=False),
    }


def _asset_response(filename: str, content_type: str, cache_control: str = "public, max-age=86400") -> dict[str, Any]:
    fp = ASSETS_DIR / filename
    if not fp.exists():
        return {"statusCode": 404, "headers": {"Content-Type": "text/plain"}, "body": "Not found"}
    raw = fp.read_bytes()
    return {
        "statusCode": 200,
        "headers": {"Content-Type": content_type, "Cache-Control": cache_control},
        "body": base64.b64encode(raw).decode("ascii"),
        "isBase64Encoded": True,
    }


def dispatch_http_request(
    store: StateStore,
    gateway: DeviceGateway,
    method: str,
    path: str,
    query_params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    body_text: str = "",
    cron_status: dict[str, Any] | None = None,
    client_ip: str = "",
) -> dict[str, Any]:
    m = str(method or "GET").upper()
    clean_path = "/" + str(path or "/").strip().lstrip("/")
    q = query_params or {}
    hdrs = headers or {}
    base_path = extract_ingress_path(hdrs)

    if clean_path == "/":
        return {
            "statusCode": 302,
            "headers": {"Location": f"{base_path}/settings", "Content-Type": "text/plain; charset=utf-8"},
            "body": "",
        }

    if clean_path == "/health":
        db_ok = store.health_check()
        db_is_ok = bool(db_ok.get("ok")) if isinstance(db_ok, dict) else bool(db_ok)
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
        rooms_cnt = len(store.list_device_states())
        cs = cron_status or {}
        inst_uuid = resolve_instance_uuid(str(store.db_path))
        host_id = resolve_host_id(str(store.db_path))
        inst_info = resolve_instance_info(store, gateway, fetch_ha=bool(ha_ok))
        h_state, h_reason = _compute_health_status(store, db_ok, cs)
        return _json_response(
            {
                "ok": db_is_ok,
                "db_ok": db_ok,
                "ha_ok": ha_ok,
                "ha_target": ha_target,
                "ha_error": ha_error,
                "service_type": "prana",
                "appliance_type": "recuperator",
                "version": ADDON_VERSION,
                "uptime_sec": int(max(0.0, time.monotonic() - PROCESS_STARTED_MONO)),
                "instance_uuid": inst_uuid,
                "host_id": host_id,
                "runtime_mode": resolve_runtime_mode(),
                "listen_ports": resolve_listen_ports(),
                "instance_name": inst_info["instance_name"],
                "ha_location_name": inst_info["ha_location_name"],
                "sandbox": bool(getattr(gateway, "sandbox_mode", SANDBOX_MODE)),
                "health_state": h_state,
                "health_reason": h_reason,
                "rooms": rooms_cnt,
                "last_cron_at": cs.get("last_cron_at"),
                "last_cron_ok": cs.get("last_cron_ok"),
            },
            status_code=200 if db_is_ok else 503,
        )

    if clean_path == "/manifest.json":
        return {"statusCode": 200, "headers": {"Content-Type": "application/manifest+json; charset=utf-8"}, "body": _build_manifest_json(base_path)}
    if clean_path == "/sw.js":
        return {"statusCode": 200, "headers": {"Content-Type": "application/javascript; charset=utf-8"}, "body": _SW_JS}
    if clean_path in ("/favicon.ico", "/prana.ico"):
        return _asset_response("prana.ico", "image/x-icon")
    if clean_path == "/prana-192.png":
        return _asset_response("prana-192.png", "image/png")
    if clean_path == "/prana-512.png":
        return _asset_response("prana-512.png", "image/png")
    if clean_path == "/assets/app.css":
        return _asset_response("app.css", "text/css; charset=utf-8", cache_control="no-cache")
    if clean_path == "/assets/app.js":
        return _asset_response("app.js", "application/javascript; charset=utf-8", cache_control="no-cache")

    if clean_path == "/auth/callback" and m == "GET":
        code = str(q.get("code") or "").strip()
        state = str(q.get("state") or "").strip()
        st_data = verify_oauth_state(state)
        if not code or st_data is None:
            login_url = build_ha_authorize_url(hdrs, next_url="/settings")
            return {
                "statusCode": 401,
                "headers": {"Content-Type": "text/html; charset=utf-8"},
                "body": render_auth_error_page("Некорректный или устаревший ответ авторизации Home Assistant.", login_url=login_url, base_path=base_path),
            }
        client_id = f"{build_app_origin(hdrs)}/"
        if not exchange_ha_auth_code(code, client_id, ha_base_url=getattr(gateway, "ha_url", ""), fallback_base_url=resolve_ha_public_base(hdrs)):
            login_url = build_ha_authorize_url(hdrs, next_url=str(st_data.get("next") or "/settings"))
            return {
                "statusCode": 401,
                "headers": {"Content-Type": "text/html; charset=utf-8"},
                "body": render_auth_error_page("Home Assistant отклонил код авторизации.", login_url=login_url, base_path=base_path),
            }
        next_url = str(st_data.get("next") or "/settings")
        return {
            "statusCode": 302,
            "headers": {
                "Location": f"{base_path}{next_url}",
                "Set-Cookie": build_auth_cookie_header(create_session_token()),
                "Content-Type": "text/plain; charset=utf-8",
            },
            "body": "",
        }

    if clean_path == "/auth/handoff" and m == "GET":
        ticket = str(q.get("ticket") or "").strip()
        consumed = store.consume_handoff_ticket(ticket)
        if not consumed:
            return {
                "statusCode": 401,
                "headers": {"Content-Type": "text/html; charset=utf-8"},
                "body": render_auth_error_page("Одноразовая ссылка входа недействительна или истекла.", login_url=f"{base_path}/settings", base_path=base_path),
            }
        return {
            "statusCode": 302,
            "headers": {
                "Location": f"{base_path}/settings",
                "Set-Cookie": build_auth_cookie_header(create_session_token()),
                "Content-Type": "text/plain; charset=utf-8",
            },
            "body": "",
        }

    if clean_path == "/settings":
        if m == "POST":
            return handle_settings_post(store, gateway, body_text, q, hdrs, client_ip=client_ip)
        return handle_settings_get(store, gateway, q, hdrs, cron_status=cron_status, client_ip=client_ip)

    if clean_path.startswith("/api/v1/"):
        inst_uuid = resolve_instance_uuid(str(store.db_path))
        if clean_path == "/api/v1/auth/pair" and m == "POST":
            try:
                payload = json.loads(body_text) if body_text.strip() else {}
            except (json.JSONDecodeError, TypeError, ValueError):
                return _json_response({"ok": False, "error": "invalid_json"}, status_code=400)
            if not isinstance(payload, dict):
                return _json_response({"ok": False, "error": "invalid_json"}, status_code=400)
            ok_code, code_err = store.verify_and_consume_pair_code(str(payload.get("code") or ""))
            if not ok_code:
                append_log("controller_pair_failed", {"reason": code_err, "client_ip": client_ip}, level="warn")
                return _json_response({"ok": False, "error": code_err}, status_code=403)
            kid = str(payload.get("kid") or "").strip()
            pub_b64 = str(payload.get("pubkey_b64") or "").strip()
            label = str(payload.get("label") or "Climate Superadmin").strip()
            try:
                parse_ed25519_pubkey(pub_b64)
            except Exception as exc:
                return _json_response({"ok": False, "error": f"invalid_pubkey: {exc}"}, status_code=400)
            ctrl = store.upsert_trusted_controller(
                kid=kid,
                pubkey_b64=pub_b64,
                allowed_cidrs=payload.get("allowed_cidrs"),
                label=label,
                controller_ip=client_ip,
            )
            append_log("controller_paired", {"kid": kid, "label": label, "client_ip": client_ip})
            return _json_response(
                {
                    "ok": True,
                    "instance_uuid": inst_uuid,
                    "host_id": resolve_host_id(str(store.db_path)),
                    "runtime_mode": resolve_runtime_mode(),
                    "controller": ctrl,
                }
            )

        if clean_path == "/api/v1/auth/handoff" and m == "POST":
            ok_ctrl, reason, meta = verify_controller_request(store, hdrs, client_ip, inst_uuid)
            ctrl_meta = meta
            if not ok_ctrl:
                append_log("controller_auth_failed", {"path": clean_path, "reason": reason, "client_ip": client_ip, **(meta or {})}, level="warn")
                sc = 403 if reason == "ip_not_allowed" else 401
                return _json_response({"ok": False, "error": reason}, status_code=sc)
            ticket = store.create_handoff_ticket(str((meta or {}).get("kid") or ""), ttl_sec=30)
            return _json_response({"ok": True, "ticket": ticket, "ttl_sec": 30, "instance_uuid": inst_uuid})

        ctrl_token = extract_controller_token(hdrs)
        ctrl_meta: dict[str, Any] | None = None
        if ctrl_token:
            if clean_path not in ("/api/v1/settings/backup", "/api/v1/settings/restore", "/api/v1/logs", "/api/v1/rooms", "/api/v1/report"):
                return _json_response({"ok": False, "error": "forbidden_endpoint_for_controller"}, status_code=403)
            ok_ctrl, reason, meta = verify_controller_request(store, hdrs, client_ip, inst_uuid)
            if not ok_ctrl:
                append_log("controller_auth_failed", {"path": clean_path, "reason": reason, "client_ip": client_ip, **(meta or {})}, level="warn")
                sc = 403 if reason == "ip_not_allowed" else 401
                return _json_response({"ok": False, "error": reason}, status_code=sc)
        elif not is_request_authenticated(hdrs, client_ip=client_ip):
            return _json_response({"ok": False, "error": "unauthorized"}, status_code=401)
        if clean_path == "/api/v1/rooms" and m == "GET":
            tz = store.get_tz()
            now_utc = datetime.now(timezone.utc)
            rooms = []
            for r in store.list_device_states():
                d = device_row_to_ui_dict(r)
                did = str(r.get("device_id") or d.get("device_id") or d.get("id") or "").strip()
                dname = str(r.get("device_name") or d.get("name") or did)
                lh = store.get_lookahead_state(did) or {}
                rule = store.get_or_default_rule(did, device_name=dname, ensure_row=False)
                win_info = resolve_effective_window(
                    now_utc.astimezone(tz),
                    normalize_hhmm(rule.get("window_start")),
                    normalize_hhmm(rule.get("window_end")),
                    lh,
                    now_utc=now_utc,
                    manual_run=bool(rule.get("manual_run", False)),
                )
                ov_label = ""
                if win_info.get("override_active") and win_info.get("override_until"):
                    ov_dt = parse_utc_dt(win_info["override_until"])
                    ov_hhmm = ov_dt.astimezone(tz).strftime("%H:%M") if ov_dt else ""
                    if ov_hhmm:
                        ov_prefix = "Досрочный старт до" if win_info.get("override_mode") == "force_in" else "Досрочный стоп до"
                        ov_label = f"{ov_prefix} {ov_hhmm}"
                em = d.get("entity_mapping") if isinstance(d.get("entity_mapping"), dict) else {}
                d["lookahead_state"] = {
                    "last_target_speed": lh.get("last_target_speed"),
                    "hold_until": lh.get("hold_until"),
                    "pending_window_off": bool(lh.get("pending_window_off", False)),
                    "last_eff_co2": lh.get("last_eff_co2"),
                    "last_slope_ppm_h": lh.get("last_slope_ppm_h"),
                    "last_predicted_co2": lh.get("last_predicted_co2"),
                    "window_end_reached_at": lh.get("window_end_reached_at"),
                    "window_exit_handled_at": lh.get("window_exit_handled_at"),
                    "window_exit_status": str(lh.get("window_exit_status") or ""),
                }
                d["rule"] = {
                    "window_start": str(rule.get("window_start") or ""),
                    "window_end": str(rule.get("window_end") or ""),
                    "manual_run": bool(rule.get("manual_run", False)),
                    "auto_co2": bool(rule.get("auto_co2", True)),
                    "predictive_enabled": bool(rule.get("predictive_enabled", True)),
                    "yellow_ppm": rule.get("yellow_ppm"),
                    "red_ppm": rule.get("red_ppm"),
                    "black_ppm": rule.get("black_ppm"),
                    "hysteresis_ppm": rule.get("hysteresis_ppm"),
                }
                d["override_label"] = ov_label
                d["log_health"] = get_daily_log_health(tz, device_id=did)
                d["components"] = {
                    "supply_fan": str(em.get("supply_fan") or ""),
                    "extract_fan": str(em.get("extract_fan") or ""),
                    "co2_sensor": str(em.get("co2_sensor") or ""),
                    "temperature_sensor": str(em.get("temperature_sensor") or ""),
                    "humidity_sensor": str(em.get("humidity_sensor") or ""),
                    "heater_switch": str(em.get("heater_switch") or ""),
                    "winter_switch": str(em.get("winter_switch") or ""),
                    "defrost_switch": str(em.get("defrost_switch") or ""),
                    "bound_switch": str(em.get("bound_switch") or ""),
                }
                rooms.append(d)
            w_cfg = store.get_weather_config()
            w_src = str(w_cfg.get("source") or "none").strip().lower()
            weather_info = None
            if w_src != "none":
                w_eid = str(w_cfg.get("entity_id") or "").strip()
                states_by_id: dict[str, dict[str, Any]] = {}
                if w_src in ("sensor", "weather") and w_eid:
                    try:
                        st_list = gateway.get_states() or []
                        states_by_id = {str(s.get("entity_id") or ""): s for s in st_list if isinstance(s, dict) and s.get("entity_id")}
                    except Exception as exc:
                        append_log("rooms_weather_fetch_failed", {"error": str(exc)}, level="debug")
                        states_by_id = {}
                out_t, _w_st_code = read_outdoor_temperature(states_by_id, w_src, w_eid, w_cfg.get("manual_temp_c"))
                w_state = ""
                if w_src == "weather" and w_eid and w_eid in states_by_id:
                    w_state = str(states_by_id[w_eid].get("state") or "").strip()
                weather_info = {
                    "source": w_src,
                    "entity_id": w_eid,
                    "outdoor_temp_c": out_t,
                    "weather_state": w_state,
                }
            return _json_response({"ok": True, "rooms": rooms, "rooms_catalog": [], "room_sensors": [], "weather": weather_info})
        if clean_path == "/api/v1/ha/devices" and m == "GET":
            try:
                cat = gateway.list_available_devices()
                return _json_response({"ok": True, **cat})
            except Exception as exc:
                return _json_response({"ok": False, "error": str(exc)}, status_code=502)
        if clean_path.startswith("/api/v1/rooms/") and clean_path.endswith("/command") and m == "POST":
            parts = clean_path.split("/")
            room_id = parts[4] if len(parts) >= 6 else ""
            try:
                payload = json.loads(body_text) if body_text.strip() else {}
            except (json.JSONDecodeError, TypeError, ValueError):
                return _json_response({"ok": False, "error": "invalid_json"}, status_code=400)
            if not isinstance(payload, dict):
                return _json_response({"ok": False, "error": "invalid_json"}, status_code=400)
            res = apply_prana_command(
                store,
                gateway,
                room_id,
                is_on=payload.get("is_on"),
                speed=payload.get("speed"),
                mini_heater=payload.get("mini_heater"),
                defrost=payload.get("defrost"),
                manual=True,
            )
            return _json_response(res, status_code=200 if res.get("ok") else 400)
        if clean_path == "/api/v1/settings/backup" and m == "GET":
            dl = str(q.get("download") or "").strip().lower()
            bkp_json = store.export_all_settings_backup()
            hdrs_out = {"Content-Type": "application/json; charset=utf-8"}
            if dl in ("1", "true", "yes"):
                hdrs_out["Content-Disposition"] = 'attachment; filename="prana_settings_backup.json"'
            return {"statusCode": 200, "headers": hdrs_out, "body": bkp_json}
        if clean_path == "/api/v1/settings/restore" and m == "POST":
            preserve = str(q.get("preserve_instance_name") or "1").strip().lower() not in ("0", "false", "no")
            try:
                counts = store.import_all_settings_backup(body_text, preserve_instance_name=preserve)
            except ValueError as exc:
                return _json_response({"ok": False, "error": str(exc)}, status_code=400)
            append_log(
                "settings_restored_api",
                {"counts": counts, "preserve_instance_name": preserve, "kid": (ctrl_meta or {}).get("kid", "")},
            )
            return _json_response({"ok": True, "counts": counts})
        if clean_path == "/api/v1/profiles/backup" and m == "GET":
            dl = str(q.get("download") or "").strip().lower()
            bkp_json = store.export_room_profiles_backup()
            hdrs_out = {"Content-Type": "application/json; charset=utf-8"}
            if dl in ("1", "true", "yes"):
                hdrs_out["Content-Disposition"] = 'attachment; filename="prana_profiles_backup.json"'
            return {"statusCode": 200, "headers": hdrs_out, "body": bkp_json}
        if clean_path == "/api/v1/cron/run" and m == "POST":
            res = run_cron_cycle(store, gateway)
            if cron_status is not None:
                cron_status["last_cron_at"] = res.get("ts")
                cron_status["last_cron_ok"] = bool(res.get("ok"))
            return _json_response(res, status_code=200 if res.get("ok") else 500)
        if clean_path == "/api/v1/report" and m == "GET":
            dl = str(q.get("download") or "").strip().lower()
            try:
                hours_n = int(q.get("hours") or 24)
            except (TypeError, ValueError):
                hours_n = 24
            try:
                tail_n = int(q.get("tail") or 200)
            except (TypeError, ValueError):
                tail_n = 200
            fname = build_report_filename(store)
            inst_name = resolve_instance_info(store, gateway, fetch_ha=False)["instance_name"]
            md_body = build_markdown_report(store, hours=hours_n, log_tail=tail_n, instance_name=inst_name)
            if dl in ("1", "true", "yes"):
                return {
                    "statusCode": 200,
                    "headers": {
                        "Content-Type": "text/markdown; charset=utf-8",
                        "Content-Disposition": f'attachment; filename="{fname}"',
                    },
                    "body": md_body,
                }
            return {
                "statusCode": 200,
                "headers": {
                    "Content-Type": "text/plain; charset=utf-8",
                    "Content-Disposition": f'inline; filename="{fname}"',
                },
                "body": md_body,
            }
        if clean_path == "/api/v1/logs" and m == "GET":
            dl = str(q.get("download") or "").strip().lower()
            if dl in ("1", "true", "yes"):
                return {
                    "statusCode": 200,
                    "headers": {
                        "Content-Type": "application/x-ndjson; charset=utf-8",
                        "Content-Disposition": f'attachment; filename="{build_logs_filename(store)}"',
                    },
                    "body": read_raw_log_text(),
                }
            try:
                tail_n = int(q.get("tail") or 200)
            except (TypeError, ValueError):
                tail_n = 200
            level_f = str(q.get("level") or "").strip()
            dev_f = str(q.get("device_id") or "").strip()
            since_f = str(q.get("since") or "").strip()
            entries = read_recent_logs(tail=tail_n, level=level_f, device_id=dev_f, since=since_f)
            return _json_response({"ok": True, "count": len(entries), "entries": entries})
        if clean_path == "/api/v1/logs/clear" and m == "POST":
            removed = clear_logs()
            return _json_response({"ok": True, "removed": removed})
        return _json_response({"ok": False, "error": "not_found"}, status_code=404)

    return {"statusCode": 404, "headers": {"Content-Type": "text/plain; charset=utf-8"}, "body": "Not found"}


_IGNORED_SOCKET_ERRORS = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        _, exc, _ = sys.exc_info()
        if isinstance(exc, _IGNORED_SOCKET_ERRORS):
            return
        super().handle_error(request, client_address)


def make_http_handler(
    store: StateStore,
    gateway: DeviceGateway,
    cron_status: dict[str, Any],
) -> type[BaseHTTPRequestHandler]:
    class LocalRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _handle(self, method: str) -> None:
            parsed = urllib.parse.urlparse(self.path)
            q_raw = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            q_params = {k: v[0] if v else "" for k, v in q_raw.items()}
            hdrs = {k: v for k, v in self.headers.items()}
            content_len = int(self.headers.get("Content-Length", "0") or "0")
            body_text = ""
            if content_len > 0:
                body_text = self.rfile.read(content_len).decode("utf-8", errors="replace")

            try:
                try:
                    res = dispatch_http_request(
                        store=store,
                        gateway=gateway,
                        method=method,
                        path=parsed.path,
                        query_params=q_params,
                        headers=hdrs,
                        body_text=body_text,
                        cron_status=cron_status,
                        client_ip=str(self.client_address[0] or "") if self.client_address else "",
                    )
                except Exception as exc:
                    append_log(
                        "http_dispatch_error",
                        {"method": method, "path": parsed.path, "error": str(exc)},
                        level="error",
                    )
                    res = {
                        "statusCode": 500,
                        "headers": {"Content-Type": "text/plain; charset=utf-8"},
                        "body": "Internal Server Error",
                    }
                status = int(res.get("statusCode", 200))
                self.send_response(status)
                for hk, hv in (res.get("headers") or {}).items():
                    self.send_header(str(hk), str(hv))
                self.end_headers()
                body = res.get("body", "")
                try:
                    if res.get("isBase64Encoded"):
                        self.wfile.write(base64.b64decode(body))
                    elif isinstance(body, bytes):
                        self.wfile.write(body)
                    else:
                        self.wfile.write(str(body).encode("utf-8"))
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    return
            finally:
                store.close_thread_connection()

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    return LocalRequestHandler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Prana Local Runner")
    parser.add_argument("--once", action="store_true", help="Run a single cron cycle and exit")
    args = parser.parse_args(argv)

    store = StateStore(LOCAL_DB_PATH)
    gateway = DeviceGateway()
    if args.once:
        try:
            res = run_cron_cycle(store, gateway)
            print(json.dumps(res, ensure_ascii=False))
        finally:
            store.close()
        return
    cron_status: dict[str, Any] = {"last_cron_at": None, "last_cron_ok": None}
    cron_lock = threading.Lock()
    stop_event = threading.Event()

    def _cron_loop() -> None:
        while not stop_event.is_set():
            with cron_lock:
                try:
                    res = run_cron_cycle(store, gateway)
                    cron_status["last_cron_at"] = res.get("ts")
                    cron_status["last_cron_ok"] = bool(res.get("ok"))
                except Exception as exc:
                    cron_status["last_cron_ok"] = False
                    append_log("cron_loop_error", {"error": str(exc)}, level="error")
                finally:
                    store.close_thread_connection()
            stop_event.wait(CRON_INTERVAL_SEC)

    cron_thread = threading.Thread(target=_cron_loop, name="prana-cron", daemon=True)
    cron_thread.start()

    handler_cls = make_http_handler(store, gateway, cron_status)
    server = _QuietThreadingHTTPServer((LOCAL_HTTP_HOST, LOCAL_HTTP_PORT), handler_cls)

    def _shutdown(_signum: int, _frame: Any) -> None:
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    append_log("prana_local_started", {"host": LOCAL_HTTP_HOST, "port": LOCAL_HTTP_PORT, "cron_sec": CRON_INTERVAL_SEC, "sandbox": bool(gateway.sandbox_mode)})
    try:
        server.serve_forever()
    finally:
        stop_event.set()
        server.server_close()
        cron_thread.join(timeout=15.0)
        store.close()
        append_log("prana_local_stopped", {})


if __name__ == "__main__":
    main()
# BUILD_END: bld-20270102T1024Z-8a3f2d1e | prana_local_bridge/src/runner.py | include weather and temp/hum sensors in GET /api/v1/rooms
