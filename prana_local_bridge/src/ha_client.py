# FILE_BUILD: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/ha_client.py
import base64
import json
import math
import os
import socket
import threading
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import SANDBOX_MODE

PRESET_HA_PERCENTS: dict[str, tuple[int, int]] = {
    "quiet": (10, 10),
    "low": (20, 30),
    "medium": (50, 60),
    "high": (70, 80),
    "turbo": (90, 100),
}

HA_PRESET_TO_SPEED: dict[str, str] = {
    "night": "quiet",
    "boost": "turbo",
}


def speed_to_percents(speed: str | None) -> tuple[int, int] | None:
    key = str(speed or "").strip().lower()
    return PRESET_HA_PERCENTS.get(key)



def percent_to_speed(
    pct: Any,
    preset_mode: str | None = None,
    extract_pct: Any = None,
) -> str | None:
    preset_key = str(preset_mode or "").strip().lower()
    if preset_key in HA_PRESET_TO_SPEED:
        return HA_PRESET_TO_SPEED[preset_key]
    if pct is None or isinstance(pct, bool):
        return None
    try:
        val_s = float(pct)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val_s) or val_s <= 0.0:
        return None

    val_e: float | None = None
    if extract_pct is not None and not isinstance(extract_pct, bool):
        try:
            cand_e = float(extract_pct)
            if math.isfinite(cand_e) and cand_e > 0.0:
                val_e = cand_e
        except (TypeError, ValueError):
            val_e = None

    best_speed = "low"
    best_diff = 9999.0
    for name, (target_s, target_e) in PRESET_HA_PERCENTS.items():
        diff = abs(val_s - float(target_s))
        if val_e is not None:
            diff += abs(val_e - float(target_e))
        if diff < best_diff:
            best_diff = diff
            best_speed = name
    return best_speed


def _parse_ha_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).strip().lower()
    if not s or s in ("unavailable", "unknown", "none", "null", "nan"):
        return None
    try:
        val = float(s)
        return val if math.isfinite(val) else None
    except (TypeError, ValueError):
        return None


def _is_state_available(state_obj: dict[str, Any] | None) -> bool:
    if not isinstance(state_obj, dict):
        return False
    st = str(state_obj.get("state") or "").strip().lower()
    return st not in ("", "unavailable", "unknown")


def _ws_read_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("WebSocket connection closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


def _ws_send_frame(sock: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
    mask_key = os.urandom(4)
    length = len(payload)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _ws_recv_frame(sock: socket.socket) -> tuple[int, bytes]:
    b1, b2 = _ws_read_exact(sock, 2)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _ws_read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _ws_read_exact(sock, 8))[0]
    mask_key = _ws_read_exact(sock, 4) if masked else b""
    payload = _ws_read_exact(sock, length) if length > 0 else b""
    if masked and mask_key:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def _ws_recv_text(sock: socket.socket) -> str:
    chunks: list[bytes] = []
    while True:
        opcode, payload = _ws_recv_frame(sock)
        if opcode == 0x8:
            raise ConnectionError("WebSocket closed by server")
        if opcode == 0x9:
            _ws_send_frame(sock, payload, opcode=0xA)
            continue
        if opcode == 0xA:
            continue
        chunks.append(payload)
        if opcode in (0x1, 0x2):
            return b"".join(chunks).decode("utf-8", errors="replace")


class DeviceGateway:
    """Thin Home Assistant REST & WebSocket adapter for Prana & CO2 device pairs."""

    def __init__(
        self,
        ha_url: str | None = None,
        ha_token: str | None = None,
        timeout: float = 10.0,
        sandbox_mode: bool | None = None,
    ) -> None:
        raw_env_url = os.environ.get("HA_URL", "").strip()
        raw_sup_tok = os.environ.get("SUPERVISOR_TOKEN", "").strip()
        default_url = raw_env_url or "http://supervisor/core"
        default_token = os.environ.get("HA_TOKEN", "").strip() or raw_sup_tok
        self._ha_url_explicit = bool((ha_url if ha_url is not None else raw_env_url).strip())
        self._has_supervisor_token = bool(raw_sup_tok)
        self.ha_url = (ha_url if ha_url is not None else default_url).rstrip("/")
        self.ha_token = ha_token if ha_token is not None else default_token
        self.timeout = float(timeout)
        self.sandbox_mode = SANDBOX_MODE if sandbox_mode is None else bool(sandbox_mode)
        self._catalog_lock = threading.Lock()
        self._catalog_cache: dict[str, Any] | None = None
        self._catalog_cache_ts: float = 0.0
        self._catalog_ttl_sec: float = 60.0

    def invalidate_catalog_cache(self) -> None:
        with self._catalog_lock:
            self._catalog_cache = None
            self._catalog_cache_ts = 0.0

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.ha_token:
            headers["Authorization"] = f"Bearer {self.ha_token}"
        return headers

    def _rest_json(
        self,
        path: str,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        url = f"{self.ha_url}{path}"
        data_bytes = (
            json.dumps(body, ensure_ascii=False).encode("utf-8")
            if body is not None
            else None
        )
        req = urllib.request.Request(
            url,
            data=data_bytes,
            headers=self._headers(),
            method=method.upper(),
        )
        try:
            eff_t = float(timeout) if timeout is not None else self.timeout
            with urllib.request.urlopen(req, timeout=eff_t) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            try:
                parsed = json.loads(raw) if raw.strip() else {"error": raw}
            except (json.JSONDecodeError, TypeError, ValueError):
                parsed = {"error": raw or str(exc)}
            return exc.code, parsed
        except Exception as exc:
            return 0, {"error": str(exc)}

    def safe_ha_target(self) -> str:
        raw = str(self.ha_url or "").strip()
        if not raw:
            return ""
        try:
            p = urllib.parse.urlparse(raw)
            if p.scheme and p.hostname:
                port_s = f":{p.port}" if p.port else ""
                path_s = p.path.rstrip("/")
                return f"{p.scheme}://{p.hostname}{port_s}{path_s}"
        except Exception:
            pass
        return raw.split("?", 1)[0]

    def ping_status(self, timeout: float = 2.5) -> dict[str, Any]:
        target = self.safe_ha_target()
        if not self._ha_url_explicit and not self._has_supervisor_token:
            return {"ha_ok": None, "ha_target": "", "ha_error": "Не настроен HA_URL"}
        eff_t = max(0.5, float(timeout))
        status, data = self._rest_json("/api/", timeout=eff_t)
        if status == 200 and isinstance(data, dict):
            return {"ha_ok": True, "ha_target": target, "ha_error": ""}
        if status in (401, 403):
            return {"ha_ok": False, "ha_target": target, "ha_error": f"HTTP {status}: проверьте HA_TOKEN"}
        if status > 0:
            return {"ha_ok": False, "ha_target": target, "ha_error": f"HTTP {status}"}
        err_raw = str((data or {}).get("error") or "").strip()
        err_low = err_raw.lower()
        if "timed out" in err_low or "timeout" in err_low:
            msg = f"Таймаут ({eff_t:g} с)"
        elif any(k in err_low for k in ("name or service not known", "temporary failure in name resolution", "nodename nor servname", "getaddrinfo")):
            host = urllib.parse.urlparse(target).hostname or target
            msg = f"DNS: не найден хост {host}"
        elif "connection refused" in err_low:
            msg = f"Соединение отклонено ({target})"
        else:
            msg = err_raw[:120] if err_raw else "Ошибка соединения"
        return {"ha_ok": False, "ha_target": target, "ha_error": msg}

    def ping(self) -> bool:
        return bool(self.ping_status(timeout=self.timeout).get("ha_ok"))

    def get_location_name(self) -> str:
        status, data = self._rest_json("/api/config")
        if status == 200 and isinstance(data, dict):
            return str(data.get("location_name") or "").strip()
        return ""

    def get_states(self) -> list[dict[str, Any]]:
        status, data = self._rest_json("/api/states")
        if status == 200 and isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        return []

    def get_state(self, entity_id: str) -> dict[str, Any] | None:
        eid = str(entity_id or "").strip()
        if not eid:
            return None
        status, data = self._rest_json(f"/api/states/{urllib.parse.quote(eid, safe='.')}")
        if status == 200 and isinstance(data, dict):
            return data
        return None

    def call_service(
        self,
        domain: str,
        service: str,
        data: dict[str, Any],
        *,
        max_attempts: int = 3,
    ) -> tuple[bool, dict[str, Any]]:
        if self.sandbox_mode:
            return True, {
                "status": 200,
                "elapsed_ms": 0.0,
                "sandbox": True,
                "resp": {"sandbox_blocked": True, "domain": domain, "service": service, "data": data},
            }
        t0 = time.monotonic()
        attempts = max(1, int(max_attempts))
        status = 0
        resp: Any = {}
        used = 0
        for attempt in range(1, attempts + 1):
            used = attempt
            status, resp = self._rest_json(
                f"/api/services/{domain}/{service}",
                method="POST",
                body=data,
            )
            if status in (200, 201):
                break
            if status != 0 and status < 500:
                break
            if attempt < attempts:
                time.sleep(0.5 * attempt)
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        ok = status in (200, 201)
        return ok, {"status": status, "elapsed_ms": elapsed_ms, "attempts": used, "resp": resp}

    def _ws_url_parts(self) -> tuple[bool, str, int, str]:
        parsed = urllib.parse.urlparse(self.ha_url)
        use_tls = parsed.scheme == "https"
        host = parsed.hostname or "localhost"
        port = parsed.port or (443 if use_tls else 80)
        base_path = parsed.path.rstrip("/")
        ws_path = f"{base_path}/api/websocket" if base_path else "/api/websocket"
        return use_tls, host, port, ws_path

    def ws_commands(self, commands: list[dict[str, Any]]) -> list[Any]:
        if not commands:
            return []
        use_tls, host, port, ws_path = self._ws_url_parts()
        raw_sock = socket.create_connection((host, port), timeout=self.timeout)
        sock: socket.socket = raw_sock
        if use_tls:
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            handshake = (
                f"GET {ws_path} HTTP/1.1\r\n"
                f"Host: {host}:{port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            )
            sock.sendall(handshake.encode("ascii"))
            resp_buf = bytearray()
            while b"\r\n\r\n" not in resp_buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("WebSocket handshake failed")
                resp_buf.extend(chunk)
            if b"101" not in bytes(resp_buf).split(b"\r\n", 1)[0]:
                raise ConnectionError("WebSocket upgrade rejected by Home Assistant")

            hello = json.loads(_ws_recv_text(sock))
            if hello.get("type") != "auth_required":
                raise RuntimeError(f"Unexpected HA WS greeting: {hello.get('type')}")

            _ws_send_frame(
                sock,
                json.dumps({"type": "auth", "access_token": self.ha_token}).encode("utf-8"),
            )
            auth_res = json.loads(_ws_recv_text(sock))
            if auth_res.get("type") != "auth_ok":
                raise PermissionError("Home Assistant WebSocket authentication failed")

            results: list[Any] = []
            for idx, cmd in enumerate(commands, start=1):
                payload = {**cmd, "id": idx}
                _ws_send_frame(sock, json.dumps(payload).encode("utf-8"))
                while True:
                    msg = json.loads(_ws_recv_text(sock))
                    if msg.get("id") == idx and msg.get("type") == "result":
                        if not msg.get("success", False):
                            err = msg.get("error") or {}
                            raise RuntimeError(f"HA WS command {cmd.get('type')} failed: {err}")
                        results.append(msg.get("result"))
                        break
            return results
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def fetch_registries(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        res = self.ws_commands(
            [
                {"type": "config/device_registry/list"},
                {"type": "config/entity_registry/list"},
                {"type": "config/area_registry/list"},
            ]
        )
        devices = [d for d in (res[0] or []) if isinstance(d, dict)]
        entities = [e for e in (res[1] or []) if isinstance(e, dict)]
        areas = [a for a in (res[2] or []) if isinstance(a, dict)]
        return devices, entities, areas

    @staticmethod
    def _summarize_entities(
        entities: list[dict[str, Any]],
        states_by_id: dict[str, dict[str, Any]],
    ) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for ent in entities:
            eid = str(ent.get("entity_id") or "")
            if not eid:
                continue
            domain = eid.split(".", 1)[0]
            st = states_by_id.get(eid) or {}
            attrs = st.get("attributes") or {}
            out.append(
                {
                    "entity_id": eid,
                    "domain": domain,
                    "device_class": str(attrs.get("device_class") or ent.get("original_device_class") or "").lower(),
                    "unit": str(attrs.get("unit_of_measurement") or ""),
                    "name": str(attrs.get("friendly_name") or ent.get("name") or ent.get("original_name") or eid),
                    "state": str(st.get("state") or ""),
                }
            )
        out.sort(key=lambda x: x["entity_id"])
        return out

    @staticmethod
    def _classify_prana_entities(
        entities: list[dict[str, Any]],
        states_by_id: dict[str, dict[str, Any]],
    ) -> dict[str, str]:
        roles: dict[str, str] = {}
        fans: list[str] = []
        for ent in entities:
            eid = str(ent.get("entity_id") or "")
            if not eid:
                continue
            domain = eid.split(".", 1)[0]
            name_hint = f"{eid} {ent.get('original_name') or ''}".lower()
            if domain == "fan":
                fans.append(eid)
                if "supply" in name_hint and "supply_fan" not in roles:
                    roles["supply_fan"] = eid
                elif "extract" in name_hint and "extract_fan" not in roles:
                    roles["extract_fan"] = eid
            elif domain == "switch":
                if "heater" in name_hint and "heater_switch" not in roles:
                    roles["heater_switch"] = eid
                elif "bound" in name_hint and "bound_switch" not in roles:
                    roles["bound_switch"] = eid
                elif "winter" in name_hint and "winter_switch" not in roles:
                    roles["winter_switch"] = eid
            elif domain == "sensor":
                attrs = (states_by_id.get(eid) or {}).get("attributes") or {}
                dclass = str(attrs.get("device_class") or ent.get("original_device_class") or "").lower()
                if dclass == "temperature" and "outside" in name_hint and "outside_temp_sensor" not in roles:
                    roles["outside_temp_sensor"] = eid
        if "supply_fan" not in roles and fans:
            roles["supply_fan"] = fans[0]
        return roles

    @staticmethod
    def _classify_climate_entities(
        entities: list[dict[str, Any]],
        states_by_id: dict[str, dict[str, Any]],
    ) -> dict[str, str]:
        roles: dict[str, str] = {}
        for ent in entities:
            eid = str(ent.get("entity_id") or "")
            if not eid.startswith("sensor."):
                continue
            attrs = (states_by_id.get(eid) or {}).get("attributes") or {}
            dclass = str(attrs.get("device_class") or ent.get("original_device_class") or "").lower()
            unit = str(attrs.get("unit_of_measurement") or "").lower()
            name_hint = f"{eid} {ent.get('original_name') or ''}".lower()
            if (dclass == "carbon_dioxide" or unit == "ppm") and "co2_sensor" not in roles:
                roles["co2_sensor"] = eid
            elif dclass == "temperature" and "outside" not in name_hint and "temperature_sensor" not in roles:
                roles["temperature_sensor"] = eid
            elif dclass == "humidity" and "humidity_sensor" not in roles:
                roles["humidity_sensor"] = eid
        return roles

    def list_available_devices(self, force_refresh: bool = False) -> dict[str, Any]:
        if not force_refresh:
            with self._catalog_lock:
                if self._catalog_cache is not None and (time.monotonic() - self._catalog_cache_ts) < self._catalog_ttl_sec:
                    return dict(self._catalog_cache)
        devices, entities, areas = self.fetch_registries()
        states_by_id = {
            str(st.get("entity_id")): st
            for st in self.get_states()
            if st.get("entity_id")
        }
        area_name_by_id = {
            str(a.get("area_id")): str(a.get("name") or "")
            for a in areas
            if a.get("area_id")
        }
        ents_by_dev: dict[str, list[dict[str, Any]]] = {}
        for ent in entities:
            if ent.get("disabled_by") is not None:
                continue
            dev_id = str(ent.get("device_id") or "")
            if dev_id:
                ents_by_dev.setdefault(dev_id, []).append(ent)

        prana_devices: list[dict[str, Any]] = []
        co2_devices: list[dict[str, Any]] = []
        used_area_ids: set[str] = set()

        for dev in devices:
            if dev.get("disabled_by") is not None:
                continue
            dev_id = str(dev.get("id") or "")
            if not dev_id:
                continue
            dev_ents = ents_by_dev.get(dev_id, [])
            if not dev_ents:
                continue
            dev_name = str(dev.get("name_by_user") or dev.get("name") or dev_id)
            area_id = str(dev.get("area_id") or "")
            area_name = area_name_by_id.get(area_id, "") if area_id else ""

            prana_roles = self._classify_prana_entities(dev_ents, states_by_id)
            if "supply_fan" in prana_roles:
                if area_id:
                    used_area_ids.add(area_id)
                all_ents = self._summarize_entities(dev_ents, states_by_id)
                fan_count = sum(1 for e in all_ents if e["domain"] == "fan")
                needs_mapping = (
                    "supply_fan" not in prana_roles
                    or (fan_count > 2)
                    or (fan_count == 2 and "extract_fan" not in prana_roles)
                )
                prana_devices.append(
                    {
                        "ha_device_id": dev_id,
                        "name": dev_name,
                        "area_id": area_id,
                        "area_name": area_name,
                        "entities": prana_roles,
                        "all_entities": all_ents,
                        "needs_mapping": needs_mapping,
                    }
                )

            climate_roles = self._classify_climate_entities(dev_ents, states_by_id)
            if "co2_sensor" in climate_roles:
                if area_id:
                    used_area_ids.add(area_id)
                co2_st = states_by_id.get(climate_roles["co2_sensor"])
                all_ents = self._summarize_entities(dev_ents, states_by_id)
                co2_count = sum(
                    1
                    for e in all_ents
                    if e["domain"] == "sensor" and (e["device_class"] == "carbon_dioxide" or e["unit"].lower() == "ppm")
                )
                temp_count = sum(
                    1
                    for e in all_ents
                    if e["domain"] == "sensor" and e["device_class"] == "temperature" and "outside" not in e["entity_id"]
                )
                needs_mapping = ("co2_sensor" not in climate_roles) or co2_count > 1 or temp_count > 1
                co2_devices.append(
                    {
                        "ha_device_id": dev_id,
                        "name": dev_name,
                        "area_id": area_id,
                        "area_name": area_name,
                        "co2_ppm": _parse_ha_float((co2_st or {}).get("state")),
                        "entities": climate_roles,
                        "all_entities": all_ents,
                        "needs_mapping": needs_mapping,
                    }
                )

        area_list = [
            {"area_id": aid, "name": area_name_by_id[aid]}
            for aid in sorted(used_area_ids, key=lambda x: area_name_by_id.get(x, ""))
            if area_name_by_id.get(aid)
        ]
        prana_devices.sort(key=lambda x: x["name"].lower())
        co2_devices.sort(key=lambda x: x["name"].lower())
        entity_cat_by_id = {
            str(ent.get("entity_id") or ""): str(ent.get("entity_category") or "").strip().lower()
            for ent in entities
            if ent.get("entity_id")
        }
        weather_entities: list[dict[str, Any]] = []
        temperature_sensors: list[dict[str, Any]] = []
        for eid, st_obj in sorted(states_by_id.items()):
            attrs = st_obj.get("attributes") if isinstance(st_obj.get("attributes"), dict) else {}
            fname = str(attrs.get("friendly_name") or eid).strip()
            st_str = str(st_obj.get("state") or "unknown").strip()
            if eid.startswith("weather."):
                avail = _is_state_available(st_obj)
                weather_entities.append(
                    {
                        "entity_id": eid,
                        "name": fname,
                        "state": st_str,
                        "temperature": _parse_ha_float(attrs.get("temperature")) if avail else None,
                        "humidity": _parse_ha_float(attrs.get("humidity")) if avail else None,
                        "pressure": _parse_ha_float(attrs.get("pressure")) if avail else None,
                        "pressure_unit": str(attrs.get("pressure_unit") or "гПа"),
                        "wind_speed": _parse_ha_float(attrs.get("wind_speed")) if avail else None,
                        "wind_speed_unit": str(attrs.get("wind_speed_unit") or "м/с"),
                    }
                )
            elif eid.startswith("sensor."):
                dclass = str(attrs.get("device_class") or "").strip().lower()
                unit = str(attrs.get("unit_of_measurement") or "").strip()
                ecat = str(attrs.get("entity_category") or entity_cat_by_id.get(eid) or "").strip().lower()
                low_eid = eid.lower()
                is_sys = any(tok in low_eid for tok in ("cpu_", "_cpu", "processor", "battery_", "_battery", "inside_"))
                unit_ok = (not unit) or (unit in ("°C", "°F", "C", "F", "K", "℃", "℉"))
                if dclass == "temperature" and unit_ok and ecat not in ("diagnostic", "config") and not is_sys:
                    avail = _is_state_available(st_obj)
                    temperature_sensors.append(
                        {
                            "entity_id": eid,
                            "name": fname,
                            "state": st_str,
                            "temperature": _parse_ha_float(st_obj.get("state")) if avail else None,
                        }
                    )

        catalog_out = {
            "prana_devices": prana_devices,
            "co2_devices": co2_devices,
            "areas": area_list,
            "weather_entities": weather_entities,
            "temperature_sensors": temperature_sensors,
        }
        with self._catalog_lock:
            self._catalog_cache = catalog_out
            self._catalog_cache_ts = time.monotonic()
        return catalog_out

    def resolve_pair_entities(
        self,
        prana_ha_device_id: str,
        sensor_ha_device_id: str = "",
        catalog: dict[str, Any] | None = None,
        entity_mapping: dict[str, str] | None = None,
    ) -> dict[str, str]:
        roles: dict[str, str] = {}
        if prana_ha_device_id or sensor_ha_device_id:
            cat = catalog if catalog is not None else self.list_available_devices()
            for dev in cat.get("prana_devices", []):
                if dev.get("ha_device_id") == prana_ha_device_id:
                    roles.update(dev.get("entities") or {})
                    break
            if sensor_ha_device_id:
                for dev in cat.get("co2_devices", []):
                    if dev.get("ha_device_id") == sensor_ha_device_id:
                        roles.update(dev.get("entities") or {})
                        break
        if isinstance(entity_mapping, dict):
            for role, eid in entity_mapping.items():
                clean_eid = str(eid or "").strip()
                if clean_eid:
                    roles[str(role)] = clean_eid
        return roles

    def read_pair_telemetry(
        self,
        pair_entities: dict[str, str],
        states_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if states_by_id is None:
            states_by_id = {
                str(st.get("entity_id")): st
                for st in self.get_states()
                if st.get("entity_id")
            }

        supply_eid = pair_entities.get("supply_fan", "")
        extract_eid = pair_entities.get("extract_fan", "")
        heater_eid = pair_entities.get("heater_switch", "")
        bound_eid = pair_entities.get("bound_switch", "")
        winter_eid = pair_entities.get("winter_switch", "")
        outside_eid = pair_entities.get("outside_temp_sensor", "")
        co2_eid = pair_entities.get("co2_sensor", "")
        temp_eid = pair_entities.get("temperature_sensor", "")
        hum_eid = pair_entities.get("humidity_sensor", "")

        supply_st = states_by_id.get(supply_eid)
        extract_st = states_by_id.get(extract_eid)
        fan_st = supply_st or extract_st

        prana_available = _is_state_available(fan_st)
        is_on: bool | None = None
        speed: str | None = None
        if prana_available and fan_st is not None:
            st_val = str(fan_st.get("state") or "").strip().lower()
            is_on = st_val == "on"
            attrs = fan_st.get("attributes") or {}
            extract_attrs = (extract_st or {}).get("attributes") or {}
            speed = percent_to_speed(
                attrs.get("percentage"),
                attrs.get("preset_mode"),
                extract_pct=extract_attrs.get("percentage"),
            )

        heater_st = states_by_id.get(heater_eid)
        bound_st = states_by_id.get(bound_eid)
        winter_st = states_by_id.get(winter_eid)

        co2_st = states_by_id.get(co2_eid)
        temp_st = states_by_id.get(temp_eid)
        hum_st = states_by_id.get(hum_eid)
        out_st = states_by_id.get(outside_eid)

        return {
            "prana_available": prana_available,
            "is_on": is_on,
            "speed": speed,
            "mini_heater": (str(heater_st.get("state")).lower() == "on") if _is_state_available(heater_st) and heater_st else None,
            "bound": (str(bound_st.get("state")).lower() == "on") if _is_state_available(bound_st) and bound_st else None,
            "winter": (str(winter_st.get("state")).lower() == "on") if _is_state_available(winter_st) and winter_st else None,
            "outside_temperature": _parse_ha_float((out_st or {}).get("state")),
            "co2_ppm": _parse_ha_float((co2_st or {}).get("state")),
            "temperature": _parse_ha_float((temp_st or {}).get("state")),
            "humidity": _parse_ha_float((hum_st or {}).get("state")),
        }

    def apply_prana_command(
        self,
        pair_entities: dict[str, str],
        is_on: bool | None = None,
        speed: str | None = None,
        mini_heater: bool | None = None,
        bound_active: bool | None = None,
        winter_mode: bool | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        supply_eid = pair_entities.get("supply_fan", "")
        extract_eid = pair_entities.get("extract_fan", "")
        heater_eid = pair_entities.get("heater_switch", "")
        winter_eid = pair_entities.get("winter_switch", "")
        bound_eid = pair_entities.get("bound_switch", "")

        fan_targets = [eid for eid in (supply_eid, extract_eid) if eid]
        if len(fan_targets) == 2 and fan_targets[0] == fan_targets[1]:
            fan_targets = [fan_targets[0]]

        actions: list[dict[str, Any]] = []
        all_ok = True

        if is_on is False:
            for eid in fan_targets:
                ok, res = self.call_service("fan", "turn_off", {"entity_id": eid})
                all_ok = all_ok and ok
                actions.append({"service": "fan.turn_off", "entity_id": eid, "ok": ok, **res})
        elif is_on is True or speed is not None:
            if bound_eid and bound_active is not False:
                b_ok, b_res = self.call_service("switch", "turn_off", {"entity_id": bound_eid})
                all_ok = all_ok and b_ok
                actions.append({"service": "switch.turn_off", "entity_id": bound_eid, "ok": b_ok, **b_res})

            percents = speed_to_percents(speed)
            if supply_eid:
                payload: dict[str, Any] = {"entity_id": supply_eid}
                if percents is not None:
                    payload["percentage"] = percents[0]
                ok, res = self.call_service("fan", "turn_on", payload)
                all_ok = all_ok and ok
                actions.append(
                    {"service": "fan.turn_on", "entity_id": supply_eid, "percentage": percents[0] if percents else None, "ok": ok, **res}
                )
            if extract_eid and extract_eid != supply_eid:
                payload_e: dict[str, Any] = {"entity_id": extract_eid}
                if percents is not None:
                    payload_e["percentage"] = percents[1]
                ok, res = self.call_service("fan", "turn_on", payload_e)
                all_ok = all_ok and ok
                actions.append(
                    {"service": "fan.turn_on", "entity_id": extract_eid, "percentage": percents[1] if percents else None, "ok": ok, **res}
                )

        if mini_heater is not None and heater_eid:
            srv = "turn_on" if mini_heater else "turn_off"
            ok, res = self.call_service("switch", srv, {"entity_id": heater_eid})
            all_ok = all_ok and ok
            actions.append({"service": f"switch.{srv}", "entity_id": heater_eid, "ok": ok, **res})

        if winter_mode is not None and winter_eid:
            srv_w = "turn_on" if winter_mode else "turn_off"
            ok, res = self.call_service("switch", srv_w, {"entity_id": winter_eid})
            all_ok = all_ok and ok
            actions.append({"service": f"switch.{srv_w}", "entity_id": winter_eid, "ok": ok, **res})

        return all_ok, {"ok": all_ok, "actions": actions}


def read_outdoor_temperature(
    states_by_id: dict[str, dict[str, Any]],
    source: str,
    entity_id: str = "",
    manual_temp_c: float | None = None,
) -> tuple[float | None, str]:
    """Returns (outdoor_temp_c, status_code). status_code: disabled|manual|manual_invalid|no_entity|unavailable|ok."""
    src = str(source or "none").strip().lower()
    if src == "none" or not src:
        return None, "disabled"
    if src == "manual":
        val = _parse_ha_float(manual_temp_c)
        if val is None:
            return None, "manual_invalid"
        return round(val, 2), "manual"
    eid = str(entity_id or "").strip()
    if not eid:
        return None, "no_entity"
    st_obj = (states_by_id or {}).get(eid)
    if not _is_state_available(st_obj):
        return None, "unavailable"
    if src == "weather":
        attrs = st_obj.get("attributes") if isinstance(st_obj.get("attributes"), dict) else {}
        val = _parse_ha_float(attrs.get("temperature"))
        if val is None:
            return None, "unavailable"
        return round(val, 2), "ok"
    if src == "sensor":
        val = _parse_ha_float(st_obj.get("state"))
        if val is None:
            return None, "unavailable"
        return round(val, 2), "ok"
    return None, "disabled"
# BUILD_END: bld-20270101T1100Z-5e8a2c1d | prana_local_bridge/src/ha_client.py | add ping_status with short timeout and safe ha_target/ha_error diagnostics
