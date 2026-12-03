# FILE_BUILD: bld-20261201T1423Z-9b4e1c73
import json
from typing import Any

from automation import run_cron_automation
from telemetry_trigger import run_telemetry_poll_trigger
from yandex_oauth import (
    handle_oauth_authorize,
    handle_oauth_authorize_post,
    handle_oauth_token,
    handle_settings,
    unpack_token,
)
from yandex_ui_api import handle_action, handle_discovery, handle_query, handle_unlink


def _extract_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _resolve_trigger(event: dict[str, Any], body_data: dict[str, Any]) -> str:
    for src in (body_data, event):
        if isinstance(src, dict):
            val = str(src.get("trigger") or src.get("request_type") or "").strip().lower()
            if val in ("cron", "telemetry"):
                return val

    messages = event.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            m = _extract_dict(msg)
            if not m:
                continue
            details = _extract_dict(m.get("details"))
            meta = _extract_dict(m.get("event_metadata"))
            event_type = str(meta.get("event_type") or "")

            for candidate_raw in (details.get("payload"), m.get("payload"), m.get("body")):
                nested = _extract_dict(candidate_raw)
                val = str(nested.get("trigger") or nested.get("request_type") or "").strip().lower()
                if val in ("cron", "telemetry"):
                    return val

            if (
                "timer_message" in details
                or event_type.endswith("TimerTrigger")
                or event_type.endswith("TimerMessage")
            ):
                return "cron"

    return ""


def _extract_bearer_token(event: dict[str, Any]) -> str:
    headers = event.get("headers") or {}
    if not isinstance(headers, dict):
        return ""
    low = {str(k).lower(): v for k, v in headers.items()}
    auth = str(low.get("authorization") or "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return auth.strip()


def _parse_json_body(event: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    body_raw = event.get("body")
    if body_raw is None or body_raw == "":
        return dict(event), True
    if isinstance(body_raw, dict):
        return body_raw, True
    if isinstance(body_raw, str):
        if not body_raw.strip():
            return dict(event), True
        try:
            parsed = json.loads(body_raw)
            return (parsed if isinstance(parsed, dict) else {}), True
        except Exception:
            return None, False
    return dict(event), True


def _format_response(data: dict[str, Any], raw_mode: bool, status_code: int = 200) -> dict[str, Any]:
    if raw_mode:
        return data
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(data, ensure_ascii=False),
    }


def _dispatch_smart_home_request(
    req_type: str,
    event: dict[str, Any],
    payload: dict[str, Any],
    context: Any = None,
    raw_mode: bool = False,
) -> dict[str, Any]:
    token = _extract_bearer_token(event)
    if not token and isinstance(payload, dict):
        p_headers = payload.get("headers") or {}
        if isinstance(p_headers, dict):
            auth = str(p_headers.get("authorization") or p_headers.get("Authorization") or "")
            token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth.strip()

    req_headers = {
        str(k).lower(): v
        for k, v in ((event.get("headers") or {}) if isinstance(event.get("headers"), dict) else {}).items()
    }
    if isinstance(payload.get("headers"), dict):
        for k, v in payload["headers"].items():
            req_headers.setdefault(str(k).lower(), v)
    request_id = str(
        req_headers.get("x-request-id") or req_headers.get("request_id") or payload.get("request_id") or ""
    )

    session = unpack_token(token)
    if not session or not session.get("user_id"):
        return _format_response(
            {"request_id": request_id, "error": "unauthorized"},
            raw_mode=raw_mode,
            status_code=401,
        )

    user_id = str(session["user_id"])

    if req_type == "discovery":
        res = handle_discovery(user_id=user_id, request_id=request_id, session=session)
        return _format_response(res, raw_mode=raw_mode, status_code=200)

    if req_type == "query":
        res = handle_query(user_id=user_id, request_id=request_id, payload=payload, session=session)
        return _format_response(res, raw_mode=raw_mode, status_code=200)

    if req_type == "action":
        res = handle_action(user_id=user_id, request_id=request_id, payload=payload, session=session)
        return _format_response(res, raw_mode=raw_mode, status_code=200)

    if req_type == "unlink":
        res = handle_unlink(user_id=user_id, request_id=request_id)
        return _format_response(res, raw_mode=raw_mode, status_code=200)

    return _format_response({"request_id": request_id, "error": "not_found"}, raw_mode=raw_mode, status_code=404)


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {
            "statusCode": 400,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"error": "invalid_event"}),
        }

    path = str(event.get("path") or event.get("url") or "/")
    method = str(event.get("httpMethod") or "GET").upper()

    if path.startswith("/settings"):
        return handle_settings(event)

    if path.startswith("/oauth/authorize"):
        if method == "POST":
            return handle_oauth_authorize_post(event)
        return handle_oauth_authorize(event)

    if path.startswith("/oauth/token"):
        return handle_oauth_token(event)

    parsed_body, body_ok = _parse_json_body(event)
    if not body_ok or parsed_body is None:
        return {
            "statusCode": 400,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"error": "invalid_json"}),
        }

    trig = _resolve_trigger(event, parsed_body)
    if trig == "cron":
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(run_cron_automation(), ensure_ascii=False),
        }
    if trig == "telemetry":
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(run_telemetry_poll_trigger(), ensure_ascii=False),
        }

    if path == "/v1.0" and method == "GET":
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"status": "ok"}),
        }

    req_type = str(event.get("request_type") or parsed_body.get("request_type") or "").strip().lower()
    if req_type in ("discovery", "query", "action", "unlink"):
        return _dispatch_smart_home_request(req_type, event, parsed_body, context, raw_mode=True)

    if path.startswith("/v1.0/"):
        if path.endswith("/user/devices") and method == "GET":
            return _dispatch_smart_home_request("discovery", event, parsed_body, context, raw_mode=False)
        if path.endswith("/user/devices/query") and method == "POST":
            return _dispatch_smart_home_request("query", event, parsed_body, context, raw_mode=False)
        if path.endswith("/user/devices/action") and method == "POST":
            return _dispatch_smart_home_request("action", event, parsed_body, context, raw_mode=False)
        if path.endswith("/user/unlink") and method == "POST":
            return _dispatch_smart_home_request("unlink", event, parsed_body, context, raw_mode=False)

    return {
        "statusCode": 404,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"error": "not_found"}),
    }
# BUILD_END: bld-20261201T1423Z-9b4e1c73 | route HTML/OAuth endpoints before JSON body parsing