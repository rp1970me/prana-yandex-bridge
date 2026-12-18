# FILE_BUILD: bld-20261218T1115Z-1a2b3c4d | tests/test_smoke.py
import ast
import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# Isolate from local env / filesystem during offline smoke tests
os.environ.setdefault("DEBUG", "false")
os.environ.setdefault("TZ_NAME", "Europe/Podgorica")
os.environ.setdefault("YDB_ENDPOINT", "")
os.environ.setdefault("YDB_DATABASE", "")

import automation  # noqa: E402
import config  # noqa: E402
import index  # noqa: E402
import sensors  # noqa: E402
import settings_ui  # noqa: E402
import storage  # noqa: E402
import yandex_oauth  # noqa: E402
import yandex_ui_api  # noqa: E402


class SmokeContractsTest(unittest.TestCase):
    def test_v1_ping_and_unauthorized(self) -> None:
        ping_res = index.handler({"path": "/v1.0", "httpMethod": "GET", "body": "{}"})
        self.assertEqual(ping_res["statusCode"], 200)
        self.assertEqual(json.loads(ping_res["body"]), {"status": "ok"})

        head_res = index.handler({"path": "/v1.0", "httpMethod": "HEAD", "body": "{}"})
        self.assertEqual(head_res["statusCode"], 200)
        self.assertEqual(head_res["body"], "")

        unauth = index.handler({
            "path": "/v1.0/user/devices",
            "httpMethod": "GET",
            "headers": {},
            "body": "{}",
        })
        self.assertEqual(unauth["statusCode"], 401)
        self.assertEqual(json.loads(unauth["body"]).get("error"), "unauthorized")

        unauth_proxy = index.handler({
            "path": "/v1.0/{proxy+}",
            "url": "/v1.0/user/devices",
            "pathParams": {"proxy": "user/devices"},
            "httpMethod": "GET",
            "headers": {},
            "body": "{}",
        })
        self.assertEqual(unauth_proxy["statusCode"], 401)
        self.assertEqual(json.loads(unauth_proxy["body"]).get("error"), "unauthorized")

    def test_uya_discovery_query_action_unlink(self) -> None:
        token = yandex_oauth.pack_token({"user_id": "u-smoke", "email": "u@example.com", "password": "secret"})
        headers = {"Authorization": f"Bearer {token}", "X-Request-Id": "req-1"}
        sample_cfg = {
            "email": "u@example.com",
            "password": "secret",
            "devices": [
                {
                    "id": "dev-1",
                    "name": "BEDROOM",
                    "co2_source": "tuya",
                    "sensor_id": "s-1",
                    "auto_co2": True,
                    "state": {"is_on": True, "speed": "low", "mini_heater": False, "defrost": False},
                    "last_sensor": {"co2_ppm": 650.0, "co2_level": "green", "temperature": 0.0, "humidity": 50.0},
                }
            ],
        }

        with (
            patch.object(yandex_ui_api, "load_device_configs", return_value=sample_cfg),
            patch.object(yandex_ui_api, "save_user_credentials"),
            patch.object(yandex_ui_api, "save_device_configs_async"),
            patch.object(yandex_ui_api, "save_sensor_state"),
            patch.object(yandex_ui_api, "poll_sensor_branch", return_value={"ok": False}),
            patch.object(yandex_ui_api, "apply_prana_command", return_value={"ok": True}),
            patch.object(yandex_ui_api, "append_log"),
        ):
            disc = index.handler({"path": "/v1.0/user/devices", "httpMethod": "GET", "headers": headers, "body": "{}"})
            self.assertEqual(disc["statusCode"], 200)
            disc_body = json.loads(disc["body"])
            self.assertEqual(disc_body["payload"]["user_id"], "u-smoke")
            self.assertEqual(len(disc_body["payload"]["devices"]), 1)

            qry = index.handler({
                "path": "/v1.0/user/devices/query",
                "httpMethod": "POST",
                "headers": headers,
                "body": json.dumps({"devices": [{"id": "dev-1"}]}),
            })
            self.assertEqual(qry["statusCode"], 200)
            qry_dev = json.loads(qry["body"])["payload"]["devices"][0]
            props = {p["state"]["instance"]: p["state"]["value"] for p in qry_dev["properties"]}
            # 0.0 must be preserved as valid float, not dropped as falsy
            self.assertEqual(props["temperature"], 0.0)
            self.assertEqual(props["co2_level"], 650.0)

            act = index.handler({
                "path": "/v1.0/user/devices/action",
                "httpMethod": "POST",
                "headers": headers,
                "body": json.dumps({
                    "payload": {
                        "devices": [{
                            "id": "dev-1",
                            "capabilities": [{
                                "type": "devices.capabilities.on_off",
                                "state": {"instance": "on", "value": False},
                            }],
                        }]
                    }
                }),
            })
            self.assertEqual(act["statusCode"], 200)
            act_res = json.loads(act["body"])["payload"]["devices"][0]
            self.assertEqual(act_res["capabilities"][0]["state"]["action_result"]["status"], "DONE")

            unl = index.handler({
                "path": "/v1.0/user/unlink",
                "httpMethod": "POST",
                "headers": headers,
                "body": "{}",
            })
            self.assertEqual(unl["statusCode"], 200)
            self.assertEqual(json.loads(unl["body"]).get("request_id"), "req-1")


class SmokeTypesAndStorageTest(unittest.TestCase):
    def test_none_vs_zero_and_timestamps(self) -> None:
        self.assertEqual(sensors.compute_co2_level(None), None)
        self.assertEqual(sensors.compute_co2_level(float("nan")), None)
        self.assertEqual(sensors.compute_co2_level(0.0), None)
        self.assertEqual(sensors.compute_co2_level(700.0, yellow_ppm=700.0, red_ppm=1100.0), "yellow")
        self.assertEqual(sensors.compute_co2_level(680.0, prev_level="yellow", yellow_ppm=700.0, hysteresis_ppm=50.0), "yellow")
        self.assertEqual(sensors.compute_co2_level(640.0, prev_level="yellow", yellow_ppm=700.0, hysteresis_ppm=50.0), "green")

        self.assertEqual(storage.normalize_hhmm("9:5"), "09:05")
        self.assertEqual(storage.normalize_hhmm("25:00"), "")
        self.assertEqual(storage._to_utc_iso(1765353600), "2025-12-10T08:00:00Z")
        self.assertEqual(storage._to_utc_iso(1765353600000), "2025-12-10T08:00:00Z")
        self.assertEqual(storage._yql_double(0.0), "0.0")
        self.assertEqual(storage._yql_double(float("nan")), "NULL")

    def test_ydb_cold_start_empty_tables(self) -> None:
        with patch.object(storage, "_ydb_exec", return_value=None):
            empty_cfg = storage.load_device_configs("new-user")
            self.assertEqual(empty_cfg.get("devices"), [])
            rule = storage.load_device_regulation_rule("new-user", "dev-x", device_name="ROOM", ensure_row=False)
            self.assertEqual(rule["yellow_ppm"], config.CO2_YELLOW_PPM)
            self.assertEqual(storage.load_user_timezone("new-user"), config.TZ_NAME)

    def test_all_storage_yql_queries_match_schema(self) -> None:
        schema_txt = (ROOT_DIR / "db" / "schema.yql").read_text(encoding="utf-8")
        schema_cols: dict[str, set[str]] = {}
        for m in re.finditer(
            r"CREATE\s+TABLE\s+([a-zA-Z0-9_]+)\s*\((.*?)\)\s*(?:WITH\s*\(.*?\))?\s*;",
            schema_txt,
            re.DOTALL | re.IGNORECASE,
        ):
            tname = m.group(1)
            cols = {
                ln.strip().split()[0].strip(",")
                for ln in m.group(2).splitlines()
                if ln.strip() and not ln.strip().startswith("--") and not ln.strip().upper().startswith("PRIMARY KEY")
            }
            schema_cols[tname] = cols

        self.assertGreaterEqual(len(schema_cols), 5)

        storage_txt = (SRC_DIR / "storage.py").read_text(encoding="utf-8")
        tree = ast.parse(storage_txt)

        checked_queries = 0
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            q = node.value
            q_upper = q.upper()

            for m in re.finditer(r"\bSELECT\s+(.*?)\s+FROM\s+([a-zA-Z0-9_]+)\b", q, re.DOTALL | re.IGNORECASE):
                select_part, tname = m.group(1), m.group(2)
                self.assertIn(tname, schema_cols, f"Unknown table in SELECT (line {node.lineno}): {tname}")
                checked_queries += 1
                if select_part.strip() == "*":
                    continue
                for item in select_part.split(","):
                    expr = re.sub(r"\s+AS\s+[a-zA-Z0-9_]+\s*$", "", item.strip(), flags=re.IGNORECASE).strip()
                    agg = re.match(r"^(?:MIN|MAX|COUNT|SUM|AVG)\s*\(\s*([a-zA-Z0-9_*]+)\s*\)$", expr, re.IGNORECASE)
                    col = agg.group(1) if agg else expr
                    if col == "*":
                        continue
                    self.assertIn(col, schema_cols[tname], f"SELECT column '{col}' missing in {tname} (line {node.lineno})")

            for m in re.finditer(r"\b(?:UPSERT|INSERT)\s+INTO\s+([a-zA-Z0-9_]+)\s*\((.*?)\)", q, re.DOTALL | re.IGNORECASE):
                tname, cols_part = m.group(1), m.group(2)
                self.assertIn(tname, schema_cols, f"Unknown table in UPSERT/INSERT (line {node.lineno}): {tname}")
                checked_queries += 1
                for item in cols_part.split(","):
                    col = item.strip()
                    if col:
                        self.assertIn(col, schema_cols[tname], f"UPSERT column '{col}' missing in {tname} (line {node.lineno})")

            for m in re.finditer(
                r"\bUPDATE\s+([a-zA-Z0-9_]+)\s+SET\s+(.*?)(?:\bWHERE\b|;|$)",
                q,
                re.DOTALL | re.IGNORECASE,
            ):
                tname, set_part = m.group(1), m.group(2)
                self.assertIn(tname, schema_cols, f"Unknown table in UPDATE (line {node.lineno}): {tname}")
                checked_queries += 1
                for assign in set_part.split(","):
                    if "=" not in assign:
                        continue
                    col = assign.split("=", 1)[0].strip()
                    if col:
                        self.assertIn(col, schema_cols[tname], f"UPDATE column '{col}' missing in {tname} (line {node.lineno})")

            if "ALTER TABLE" in q_upper:
                m_alt = re.search(r"ALTER\s+TABLE\s+([a-zA-Z0-9_]+)\s+ADD\s+COLUMN", q, re.IGNORECASE)
                if m_alt:
                    self.assertIn(m_alt.group(1), schema_cols, f"Unknown table in ALTER TABLE (line {node.lineno})")

        for col, _, _, _ in storage._PRANA_RULE_COMMON_FIELDS:
            self.assertIn(col, schema_cols["prana_co2_regulation_rules"])
            self.assertIn(col, schema_cols["prana_room_profiles"])
            checked_queries += 1
        self.assertGreaterEqual(checked_queries, 12)


class SmokeAutomationAndTimezoneTest(unittest.TestCase):
    def test_midnight_window_and_zoneinfo_isolation(self) -> None:
        rule = {"window_start": "22:00", "window_end": "10:00"}
        tz_pod = config.resolve_timezone("Europe/Podgorica")
        tz_msk = config.resolve_timezone("Europe/Moscow")

        # 2026-12-10 08:30 UTC -> 09:30 CET (inside 22:00-10:00), 11:30 MSK (outside 22:00-10:00)
        utc_dt = datetime(2026, 12, 10, 8, 30, tzinfo=timezone.utc)
        self.assertTrue(automation._is_in_regulation_window(rule, utc_dt.astimezone(tz_pod)))
        self.assertFalse(automation._is_in_regulation_window(rule, utc_dt.astimezone(tz_msk)))

    def test_cron_device_isolation(self) -> None:
        cfg_a = {
            "email": "a@example.com",
            "password": "p",
            "devices": [
                {
                    "id": "dev-1",
                    "name": "CABINET",
                    "co2_source": "none",
                    "auto_co2": False,
                    "state": {"is_on": False, "speed": "low"},
                    "last_sensor": {},
                },
                {
                    "id": "dev-2",
                    "name": "BEDROOM",
                    "co2_source": "tuya",
                    "sensor_id": "s-2",
                    "auto_co2": True,
                    "state": {"is_on": True, "speed": "low"},
                    "last_sensor": {"co2_level": "green"},
                },
            ],
        }
        rule_open = storage.default_regulation_rule("u-iso", "dev-1", "CABINET")
        with (
            patch.object(automation, "list_all_user_configs", return_value=[("u-iso", cfg_a)]),
            patch.object(automation, "get_user_tz", return_value=config.resolve_timezone("Europe/Podgorica")),
            patch.object(automation, "load_device_regulation_rule", return_value=rule_open),
            patch.object(automation, "poll_sensor_branch", return_value={"ok": True, "co2_ppm": 820.0, "co2_level": "yellow", "temperature": 20.0, "humidity": 50.0}),
            patch.object(automation, "load_lookahead_state", return_value={}),
            patch.object(automation, "load_recent_co2_points", return_value=[]),
            patch.object(automation, "save_lookahead_state"),
            patch.object(automation, "save_sensor_state"),
            patch.object(automation, "apply_prana_command", return_value={"ok": True}) as mock_cmd,
            patch.object(automation, "append_analytics_row"),
            patch.object(automation, "append_log"),
        ):
            res = automation.run_cron_automation()
            self.assertEqual(res["processed"], 2)
            self.assertEqual(res["changed"], 1)
            mock_cmd.assert_called_once()
            self.assertEqual(mock_cmd.call_args.args[3]["id"], "dev-2")


class SmokeSettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        yandex_oauth._SETTINGS_TABLE_CACHE.clear()

    def test_settings_render_and_save_timezone(self) -> None:
        anon_res = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": {}})
        self.assertEqual(anon_res["statusCode"], 200)
        self.assertIn('value="login"', anon_res["body"])

        cookie = yandex_oauth.pack_token({"user_id": "u-set", "email": "u@example.com", "password": "secret"})
        cfg = {
            "email": "u@example.com",
            "password": "secret",
            "devices": [{
                "id": "dev-1",
                "name": "BEDROOM",
                "co2_source": "tuya",
                "sensor_id": "s-1",
                "auto_co2": True,
                "state": {"is_on": True, "speed": "low"},
                "last_sensor": {},
            }],
        }
        rule = storage.default_regulation_rule("u-set", "dev-1", "BEDROOM")

        with (
            patch.object(yandex_oauth, "save_user_credentials", return_value=True),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "update_device_configs_atomic", return_value=(cfg, True)),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value=rule),
            patch.object(yandex_oauth, "save_device_regulation_rule", return_value=True),
            patch.object(yandex_oauth, "list_tuya_co2_sensors", return_value=[{"id": "s-1", "name": "Sensor 1"}]),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=config.resolve_timezone("Europe/Podgorica")),
            patch.object(yandex_oauth, "save_user_timezone", return_value=True) as mock_save_tz,
            patch.object(yandex_oauth, "append_log"),
        ):
            post_res = yandex_oauth.handle_settings({
                "httpMethod": "POST",
                "headers": {"Cookie": f"prana_settings_auth={cookie}"},
                "body": "action=save&src_0=tuya&sensor_0=s-1&auto_0=1&win_start_0=22%3A00&win_end_0=10%3A00&tz_name=Europe%2FBerlin",
            })
            self.assertEqual(post_res["statusCode"], 200)
            mock_save_tz.assert_called_once_with("u-set", "Europe/Berlin", wait_timeout=2.0)
            self.assertIn('name="tz_name"', post_res["body"])
            self.assertIn("Europe/Podgorica", post_res["body"])

    def test_settings_params_and_history_tabs(self) -> None:
        cookie = yandex_oauth.pack_token({"user_id": "u-set", "email": "u@example.com", "password": "secret"})
        headers = {"Cookie": f"prana_settings_auth={cookie}"}
        cfg = {
            "email": "u@example.com",
            "password": "secret",
            "devices": [{
                "id": "dev-bed",
                "name": "BEDROOM",
                "co2_source": "tuya",
                "sensor_id": "s-1",
                "auto_co2": True,
                "state": {"is_on": True, "speed": "medium", "mini_heater": False},
                "last_sensor": {"co2_ppm": 760.0, "co2_level": "yellow", "temperature": 19.5, "humidity": 48.0},
            }],
        }
        rule = {
            **storage.default_regulation_rule("u-set", "dev-bed", "BEDROOM"),
            "yellow_ppm": 700.0,
            "red_ppm": 1100.0,
            "window_start": "22:00",
            "window_end": "10:00",
        }
        lh = {
            "hold_until": "2026-12-10T08:30:00Z",
            "last_predictive_at": "2026-12-10T08:00:00Z",
            "last_slope_ppm_h": 85.4,
            "last_r2": 0.87,
            "last_predicted_co2": 845.0,
            "last_eff_co2": 845.0,
            "last_target_speed": "medium",
        }
        min_ts = datetime(2026, 12, 9, 21, 5, tzinfo=timezone.utc)
        max_ts = datetime(2026, 12, 10, 8, 55, tzinfo=timezone.utc)
        pts = [
            {"ts": datetime(2026, 12, 9, 21, 30, tzinfo=timezone.utc), "co2_ppm": 620.0, "is_on": True},
            {"ts": datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc), "co2_ppm": 780.0, "is_on": True},
            {"ts": datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc), "co2_ppm": 650.0, "is_on": False},
        ]

        with (
            patch.object(yandex_oauth, "save_user_credentials", return_value=True),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value=rule),
            patch.object(yandex_oauth, "load_lookahead_state", return_value=lh),
            patch.object(yandex_oauth, "load_co2_telemetry_bounds", return_value=(min_ts, max_ts)),
            patch.object(yandex_oauth, "load_co2_telemetry_range", return_value=pts),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "fetch_prana_devices", side_effect=AssertionError("Should not call Prana")),
            patch.object(yandex_oauth, "list_tuya_co2_sensors", side_effect=AssertionError("Should not call Tuya")),
        ):
            res_p = yandex_oauth.handle_settings({
                "httpMethod": "GET",
                "headers": headers,
                "queryStringParameters": {"tab": "params"},
            })
            self.assertEqual(res_p["statusCode"], 200)
            self.assertIn("BEDROOM", res_p["body"])
            self.assertIn("last_slope_ppm_h", res_p["body"])
            self.assertIn("+85.4 ppm/ч", res_p["body"])
            self.assertIn("845 ppm", res_p["body"])

            res_h = yandex_oauth.handle_settings({
                "httpMethod": "GET",
                "headers": headers,
                "queryStringParameters": {"tab": "history"},
            })
            self.assertEqual(res_h["statusCode"], 200)
            body_h = res_h["body"]
            self.assertIn('name="device_id"', body_h)
            self.assertIn('name="interval"', body_h)
            self.assertIn("09.12 22:00 - 10.12 10:00", body_h)
            self.assertIn("21:00", body_h)
            self.assertIn("11:00", body_h)
            self.assertIn("<svg ", body_h)
            self.assertIn("<polyline ", body_h)
            self.assertIn("620 / 780 ppm", body_h)
            self.assertIn("В зелёной зоне", body_h)
            self.assertIn("Работа ON", body_h)


class SmokeBuildHygieneTest(unittest.TestCase):
    def setUp(self) -> None:
        yandex_oauth._SETTINGS_TABLE_CACHE.clear()

    def test_file_build_tags_paired(self) -> None:
        checked = 0
        for folder in ("src", "tests", "db"):
            p_dir = ROOT_DIR / folder
            if not p_dir.exists():
                continue
            for fp in p_dir.iterdir():
                if fp.suffix in (".py", ".yaml", ".yql"):
                    lines = fp.read_text(encoding="utf-8").splitlines()
                    if not lines:
                        continue
                    m_start = re.search(r"(?:#|--)\s*FILE_BUILD:\s*(bld-\d{8}T\d{4}Z-[0-9a-f]+)", lines[0])
                    m_end = re.search(r"(?:#|--)\s*BUILD_END:\s*(bld-\d{8}T\d{4}Z-[0-9a-f]+)", lines[-1])
                    self.assertIsNotNone(m_start, f"Missing FILE_BUILD in {fp}")
                    self.assertIsNotNone(m_end, f"Missing BUILD_END in {fp}")
                    self.assertEqual(m_start.group(1), m_end.group(1), f"Mismatched build tag in {fp}")
                    checked += 1
        ps1_lines = (ROOT_DIR / "dump-state.ps1").read_text(encoding="utf-8").splitlines()
        self.assertIn("FILE_BUILD:", ps1_lines[0])
        self.assertIn("BUILD_END:", ps1_lines[-1])
        self.assertGreaterEqual(checked, 9)

    def test_debug_mode_off_and_ps1_tz_default(self) -> None:
        self.assertFalse(config.DEBUG_MODE)
        ps1 = (ROOT_DIR / "dump-state.ps1").read_text(encoding="utf-8")
        self.assertIn("[int]$TzOffsetHours = 1,", ps1)



    def test_manual_command_05s_delays_auto_on_and_hold(self) -> None:
        dev_off = {
            "id": "prana-1",
            "name": "Living",
            "state": {"is_on": False, "speed": "medium", "mini_heater": True, "defrost": False},
        }
        sent_buttons = []
        sleep_calls = []
        saved_lh = []

        def fake_btn(email, password, dev_id, btn):
            sent_buttons.append(btn)
            return True, {"button": btn, "status": 200}

        with (
            patch.object(automation, "send_prana_button_with_diag", side_effect=fake_btn),
            patch.object(automation.time, "sleep", side_effect=lambda sec: sleep_calls.append(sec)),
            patch.object(automation, "save_applied_state"),
            patch.object(automation, "load_device_regulation_rule", return_value={"min_hold_minutes": 30}),
            patch.object(automation, "load_lookahead_state", return_value={}),
            patch.object(automation, "save_lookahead_state", side_effect=lambda u, d, s: saved_lh.append(dict(s))),
            patch.object(automation, "append_log"),
        ):
            # is_on=None with mini_heater=True when DB says OFF -> must turn ON and send button 5, using 0.2s delays
            res = automation.apply_prana_command(
                "u-1", "a@b.c", "pw", dev_off, is_on=None, speed="medium", mini_heater=True, manual=True
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["state"]["is_on"])
            self.assertEqual(sent_buttons, [45, 36, 5])
            self.assertTrue(all(abs(s - 0.2) < 1e-6 for s in sleep_calls))
            self.assertEqual(len(sleep_calls), 2)
            self.assertEqual(len(saved_lh), 1)
            self.assertEqual(saved_lh[0]["last_target_speed"], "manual:medium")

        # Verify _evaluate_predictive_control respects manual_hold_blocked
        now_utc = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        rule = {
            "predictive_enabled": False,
            "yellow_ppm": 700.0,
            "red_ppm": 1100.0,
            "hysteresis_ppm": 50.0,
            "speed_green": "quiet",
            "speed_yellow": "low",
            "speed_red": "medium",
            "min_hold_minutes": 30,
        }
        lh_manual = {
            "hold_until": (now_utc + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_target_speed": "manual:quiet",
        }
        class _FakePredDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return now_utc if tz else now_utc.replace(tzinfo=None)
        with patch.object(automation, "datetime", _FakePredDT), patch.object(automation, "load_lookahead_state", return_value=lh_manual), patch.object(automation, "save_lookahead_state"):
            pred = automation._evaluate_predictive_control(
                user_id="u-1",
                dev_id="prana-1",
                dev_name="Living",
                cur_co2=1200.0,
                prev_sensor_level="red",
                cur_on=True,
                cur_speed="quiet",
                auto_enabled=True,
                rule=rule,
            )
            self.assertEqual(pred["target_speed"], "quiet")
            self.assertTrue(pred["hold_blocked"])
            self.assertEqual(pred["reason"], "manual_hold_blocked")

    def test_cron_passive_outside_window_and_vacation(self) -> None:
        cfg_passive = {
            "email": "a@b.c",
            "password": "pw",
            "devices": [{
                "id": "p-1",
                "name": "Living",
                "co2_source": "internal",
                "auto_co2": True,
                "vacation_mode": False,
                "state": {"is_on": True, "speed": "low", "mini_heater": False, "defrost": False},
            }],
        }
        rule = {"window_start": "08:00", "window_end": "22:00", "min_hold_minutes": 30}

        class _FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                # 07:30 local -> outside window and outside [22:00; 22:30) close grace -> passive
                return datetime(2026, 12, 10, 7, 30, tzinfo=tz)

        with (
            patch.object(automation, "datetime", _FakeDT),
            patch.object(automation, "list_all_user_configs", return_value=[("u-1", cfg_passive)]),
            patch.object(automation, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(automation, "load_device_regulation_rule", return_value=rule),
            patch.object(automation, "load_lookahead_state", return_value={}),
            patch.object(automation, "save_lookahead_state"),
            patch.object(automation, "apply_prana_command", side_effect=AssertionError("Must be passive at 07:30")),
            patch.object(automation, "append_log"),
        ):
            res = automation.run_cron_automation()
            self.assertEqual(res["skipped_window"], 1)

        # At 22:10 local -> inside [22:00; 22:30) close grace -> one-time OFF
        class _FakeCloseDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 10, 22, 10, tzinfo=tz)

        cmds = []
        with (
            patch.object(automation, "datetime", _FakeCloseDT),
            patch.object(automation, "list_all_user_configs", return_value=[("u-1", cfg_passive)]),
            patch.object(automation, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(automation, "load_device_regulation_rule", return_value=rule),
            patch.object(automation, "load_lookahead_state", return_value={}),
            patch.object(automation, "save_lookahead_state"),
            patch.object(automation, "apply_prana_command", side_effect=lambda *a, **kw: cmds.append(kw) or {"ok": True}),
            patch.object(automation, "append_log"),
        ):
            res2 = automation.run_cron_automation()
            self.assertEqual(res2["changed"], 1)
            self.assertEqual(cmds[0]["is_on"], False)

    def test_pwa_layout_3_tabs_no_autorotate_and_chart_zoom(self) -> None:
        cookie = yandex_oauth.pack_token({"user_id": "u-pwa", "email": "u@example.com", "password": "secret"})
        headers = {"Cookie": f"prana_settings_auth={cookie}"}
        with (
            patch.object(yandex_oauth, "save_user_credentials", side_effect=AssertionError("Should not write creds on GET")),
            patch.object(yandex_oauth, "load_device_configs", return_value={"email": "u@example.com", "password": "secret", "devices": []}),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
        ):
            res = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "control"}})
        self.assertEqual(res["statusCode"], 200)
        body = res["body"]
        self.assertIn("body.is-pwa", body)
        self.assertIn("histZoomOverlay", body)
        self.assertIn('id="navSpinner"', body)
        self.assertIn("sp.classList.add('show');},180)", body)
        self.assertIn("window.addEventListener('pageshow',stopSpin)", body)
        self.assertEqual(res["headers"].get("Cache-Control"), "no-store")
        self.assertIn("nav.type==='back_forward'", body)
        self.assertIn("if(e.persisted)clearToasts()", body)
        self.assertNotIn("screen.orientation", body)
        self.assertNotIn("pwa-history", body)
        self.assertIn('class="logout-form"', body)
        self.assertIn('class="tab" data-pwa-hide="1" href="/settings?tab=params', body)
        self.assertIn('class="tab" data-pwa-hide="1" href="/settings?tab=profiles', body)
        self.assertNotIn('data-pwa-hide="1" href="/settings?tab=history', body)
        with (
            patch.object(yandex_oauth, "load_device_configs", return_value={"email": "u@example.com", "password": "secret", "devices": []}),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
        ):
            for hidden_tab in ("params", "profiles"):
                t_res = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": hidden_tab}})
                self.assertEqual(t_res["statusCode"], 200)
                self.assertIn('class="tab active"', t_res["body"])
        yandex_oauth._TUYA_SENSORS_CACHE["items"] = None
        yandex_oauth._TUYA_SENSORS_CACHE["ts"] = 0.0
        with (
            patch.object(yandex_oauth, "list_tuya_co2_sensors", return_value=[{"id": "s1", "name": "S1"}]) as mock_tuya,
            patch.object(yandex_oauth, "load_device_configs", return_value={"email": "u@example.com", "password": "secret", "devices": []}),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
        ):
            yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "settings"}})
            yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "settings"}})
            self.assertEqual(mock_tuya.call_count, 1)
            yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "settings", "refresh": "1"}})
            self.assertEqual(mock_tuya.call_count, 2)


    def test_settings_table_cache_and_invalidation(self) -> None:
        cookie = yandex_oauth.pack_token({"user_id": "u-cache", "email": "u@example.com", "password": "secret"})
        headers = {"Cookie": f"prana_settings_auth={cookie}"}
        cfg_val = {"email": "u@example.com", "password": "secret", "devices": [{"id": "d1", "name": "D1", "co2_source": "none", "sensor_id": ""}]}
        with (
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg_val) as m_cfg,
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value={"device_id": "d1"}) as m_rule,
            patch.object(yandex_oauth, "load_lookahead_state", return_value={}) as m_lh,
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
        ):
            r1 = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "control"}})
            r2 = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "control"}})
            self.assertEqual(r1["statusCode"], 200)
            self.assertEqual(r2["statusCode"], 200)
            self.assertEqual(m_cfg.call_count, 1)
            self.assertEqual(m_rule.call_count, 1)
            self.assertEqual(m_lh.call_count, 1)
            r3 = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "control", "refresh": "1"}})
            self.assertEqual(r3["statusCode"], 200)
            self.assertEqual(m_cfg.call_count, 2)
            self.assertEqual(m_rule.call_count, 2)

    def test_pwa_manifest_control_tab_and_empty_guard(self) -> None:
        m_res = yandex_oauth.handle_settings({"httpMethod": "GET", "queryStringParameters": {"manifest": "1"}})
        self.assertEqual(m_res["statusCode"], 200)
        self.assertEqual(json.loads(m_res["body"])["start_url"], "/settings?tab=control")

        cookie_token = yandex_oauth.pack_token({"user_id": "prana-empty", "email": "u@e.c", "password": "p", "ts": 1700000000})
        headers = {"Cookie": f"prana_settings_auth={cookie_token}"}
        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value={"devices": []}),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "load_device_regulation_rule", side_effect=AssertionError("Should not query rule")),
            patch.object(yandex_oauth, "load_co2_telemetry_bounds", side_effect=AssertionError("Should not query bounds")),
        ):
            for tab in ("control", "params", "history"):
                res = yandex_oauth.handle_settings({
                    "httpMethod": "GET",
                    "headers": headers,
                    "queryStringParameters": {"tab": tab},
                })
                self.assertEqual(res["statusCode"], 200)
                self.assertIn("Устройства ещё не привязаны", res["body"])

    def test_control_tab_state_highlights_and_dirty_guard(self) -> None:
        cookie_token = yandex_oauth.pack_token({"user_id": "prana-u", "email": "u@e.c", "password": "p", "ts": 1700000000})
        headers = {"Cookie": f"prana_settings_auth={cookie_token}"}
        cfg = {
            "devices": [{
                "id": "p-1",
                "name": "Спальня",
                "auto_co2": False,
                "vacation_mode": True,
                "state": {"is_on": True, "speed": "high", "mini_heater": True},
                "last_sensor": {"co2_ppm": 650, "temperature": 19.0},
            }]
        }
        rule = {"window_start": "21:00", "window_end": "10:00", "yellow_ppm": 700, "red_ppm": 1100, "hysteresis_ppm": 50}
        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value=rule),
            patch.object(yandex_oauth, "load_lookahead_state", return_value={}),
        ):
            res = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "control"}})
            self.assertEqual(res["statusCode"], 200)
            body = res["body"]
            self.assertIn('<button type="submit" name="power_cmd" value="on" class="btn-neutral is-active">Включить</button>', body)
            self.assertIn('<button type="submit" name="power_cmd" value="off" class="btn-neutral">Выключить</button>', body)
            self.assertIn('<option value="high" selected>', body)
            self.assertIn('<option value="heat" selected>', body)
            self.assertIn('data-dirty-guard="1"', body)
            self.assertIn('<button type="submit" disabled>Применить скорость и подогрев</button>', body)
            self.assertNotIn("Пауза авто", body)
            self.assertNotIn('value="pause"', body)
            self.assertNotIn('value="resume"', body)
            self.assertIn('<button type="submit" name="mode_cmd" value="vac_off" class="btn-neutral is-active">Отпуск</button>', body)
            self.assertNotIn("Отпуск (Vacation)", body)
            self.assertNotIn("Завершить цикл сейчас", body)
            self.assertNotIn("Начать цикл сейчас", body)
            self.assertTrue(
                'class="btn-neutral">Запустить цикл</button>\n</div>' in body
                or 'class="btn-neutral">Завершить цикл</button>\n</div>' in body
            )
            self.assertNotIn("control_params", body)
            self.assertIn("tab=profiles", body)

            res_pause = yandex_oauth.handle_settings({
                "httpMethod": "POST",
                "headers": headers,
                "queryStringParameters": {"tab": "control"},
                "body": "action=control_modes&device_id=p-1&mode_cmd=pause",
            })
            self.assertEqual(res_pause["statusCode"], 200)
            self.assertIn("Неизвестная команда режима: pause.", res_pause["body"])

    def test_top_toast_notifications_and_error_diagnostics(self) -> None:
        cookie_token = yandex_oauth.pack_token({"user_id": "prana-u1", "email": "u@e.c", "password": "p", "ts": 1700000000})
        headers = {"Cookie": f"prana_settings_auth={cookie_token}"}
        cfg = {
            "user_id": "prana-u1",
            "email": "u@e.c",
            "password": "p",
            "devices": [{"id": "d-1", "name": "Спальня", "auto_co2": True, "vacation_mode": False, "state": {"is_on": True, "speed": "low", "mini_heater": False}, "last_sensor": {}}],
        }
        err_res = {"ok": False, "state": {}, "steps": [{"button": 36, "ok": False, "status": 502, "error": "bad gateway"}]}
        ok_res = {"ok": True, "state": {"is_on": True, "speed": "medium"}, "steps": [{"button": 45, "ok": True, "status": 200}]}

        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value={"yellow_ppm": 700, "red_ppm": 1100, "hysteresis_ppm": 50}),
            patch.object(yandex_oauth, "load_lookahead_state", return_value={}),
            patch.object(yandex_oauth, "apply_prana_command", return_value=err_res),
        ):
            r_err = yandex_oauth.handle_settings({
                "httpMethod": "POST",
                "headers": headers,
                "body": "action=control_cmd&device_id=d-1&speed_cmd=medium",
            })
            self.assertEqual(r_err["statusCode"], 200)
            self.assertIn('class="toast err" data-toast-kind="err"', r_err["body"])
            self.assertIn("кнопка 36, HTTP 502, bad gateway", r_err["body"])
            self.assertIn("setTimeout(dismiss,3500)", r_err["body"])

        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value={"yellow_ppm": 700, "red_ppm": 1100, "hysteresis_ppm": 50}),
            patch.object(yandex_oauth, "load_lookahead_state", return_value={}),
            patch.object(yandex_oauth, "apply_prana_command", return_value=ok_res),
        ):
            r_ok = yandex_oauth.handle_settings({
                "httpMethod": "POST",
                "headers": headers,
                "body": "action=control_cmd&device_id=d-1&speed_cmd=medium",
            })
            self.assertIn('class="toast ok" data-toast-kind="ok"', r_ok["body"])
            self.assertIn("Команда выполнена.", r_ok["body"])


class SmokeSettingsAvailabilityAndModeChartTest(unittest.TestCase):
    def setUp(self) -> None:
        yandex_oauth._SETTINGS_TABLE_CACHE.clear()

    def test_settings_endpoint_availability(self) -> None:
        # 1. API Gateway spec defines GET and POST /settings
        gw_txt = (SRC_DIR / "prana-api-gw.yaml").read_text(encoding="utf-8")
        self.assertIn("/settings:", gw_txt)

        # 2. Unauthenticated GET /settings via index.handler returns 200 login form
        res_login = index.handler({"httpMethod": "GET", "path": "/settings"})
        self.assertEqual(res_login["statusCode"], 200)
        self.assertIn("text/html", res_login["headers"]["Content-Type"])
        self.assertIn("Вход в настройки Prana", res_login["body"])

        # 3. Manifest via index.handler returns 200 application/manifest+json
        res_manifest = index.handler({
            "httpMethod": "GET",
            "path": "/settings",
            "queryStringParameters": {"manifest": "1"},
        })
        self.assertEqual(res_manifest["statusCode"], 200)
        self.assertIn("application/manifest+json", res_manifest["headers"]["Content-Type"])

        # 4. Authenticated GET /settings via index.handler returns 200 settings page
        cookie_token = yandex_oauth.pack_token({"user_id": "prana-avail", "email": "u@e.c", "password": "p", "ts": 1700000000})
        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value={"devices": []}),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
        ):
            res_auth = index.handler({
                "httpMethod": "GET",
                "path": "/settings",
                "headers": {"Cookie": f"prana_settings_auth={cookie_token}"},
            })
            self.assertEqual(res_auth["statusCode"], 200)
            self.assertIn("Настройки", res_auth["body"])

    def test_history_svg_speed_mode_markers(self) -> None:
        tz = ZoneInfo("Europe/Podgorica")
        t0 = datetime(2026, 12, 12, 1, 0, tzinfo=tz)
        pts = [
            {"ts": t0, "co2_ppm": 620.0, "is_on": True, "applied_speed": "low"},
            {"ts": t0 + timedelta(hours=1), "co2_ppm": 760.0, "is_on": True, "applied_speed": "medium"},
            {"ts": t0 + timedelta(hours=2), "co2_ppm": 1120.0, "is_on": True, "applied_speed": "high"},
            {"ts": t0 + timedelta(hours=3), "co2_ppm": 980.0, "is_on": False, "applied_speed": "high"},
        ]
        svg_html, stats = settings_ui._render_co2_history_svg(
            pts,
            t0 - timedelta(minutes=30),
            t0 + timedelta(hours=4),
            tz,
            750.0,
            1100.0,
        )
        self.assertIn("#38bdf8", svg_html)
        self.assertIn("#f59e0b", svg_html)
        self.assertIn("#ef4444", svg_html)
        self.assertIn(">M<", svg_html)
        self.assertIn(">H<", svg_html)
        self.assertIn(">OFF<", svg_html)
        self.assertEqual(stats["count"], "4")

    def test_save_applied_state_uses_point_update(self) -> None:
        exec_calls: list[tuple[str, dict]] = []

        def fake_exec(q, params=None, **kw):
            exec_calls.append((q, dict(params or {})))
            return [type("R", (), {"rows": []})()]

        with (
            patch.object(storage, "_ensure_device_states_auto_co2"),
            patch.object(storage, "_ydb_exec", side_effect=fake_exec),
            patch.object(storage, "update_device_configs_atomic", side_effect=AssertionError("Must not call full UPSERT")),
        ):
            res = storage.save_applied_state("u-1", "d-1", {"is_on": True, "speed": "high"}, mark_command=True)
            self.assertTrue(res["ok"])
            self.assertEqual(len(exec_calls), 1)
            q_txt, q_params = exec_calls[0]
            self.assertIn("UPDATE prana_device_states", q_txt)
            self.assertEqual(q_params["$speed"], "high")
            self.assertEqual(q_params["$is_on"], True)
            self.assertIsNotNone(q_params["$last_command_at"])



    def test_pwa_ico_icon_and_install_ui(self) -> None:
        import base64
        m_res = yandex_oauth.handle_settings({"httpMethod": "GET", "queryStringParameters": {"manifest": "1"}})
        self.assertEqual(m_res["statusCode"], 200)
        manifest = json.loads(m_res["body"])
        self.assertEqual(manifest["icons"][0]["src"], "/settings?icon=192")
        self.assertEqual(manifest["icons"][0]["type"], "image/png")
        self.assertEqual(manifest["icons"][1]["src"], "/settings?icon=512")
        self.assertEqual(manifest["icons"][1]["type"], "image/png")

        ico_res = yandex_oauth.handle_settings({"httpMethod": "GET", "queryStringParameters": {"icon": "ico"}})
        self.assertEqual(ico_res["statusCode"], 200)
        self.assertEqual(ico_res["headers"]["Content-Type"], "image/x-icon")
        self.assertTrue(base64.b64decode(ico_res["body"]).startswith(b"\x00\x00\x01\x00"))

        for icon_param in ("192", "512"):
            i_res = yandex_oauth.handle_settings({"httpMethod": "GET", "queryStringParameters": {"icon": icon_param}})
            self.assertEqual(i_res["statusCode"], 200)
            self.assertEqual(i_res["headers"]["Content-Type"], "image/png")
            self.assertTrue(i_res.get("isBase64Encoded"))
            self.assertTrue(base64.b64decode(i_res["body"]).startswith(b"\x89PNG"))

        page_res = yandex_oauth.handle_settings({"httpMethod": "GET", "queryStringParameters": {}})
        self.assertEqual(page_res["statusCode"], 200)
        self.assertIn('id="pwaInstallBtn"', page_res["body"])
        self.assertIn("beforeinstallprompt", page_res["body"])
        self.assertIn('id="pwaIosHint"', page_res["body"])
        self.assertIn('/settings?icon=ico', page_res["body"])

    def test_prana_window_override_lifecycle(self) -> None:
        tz = timezone(timedelta(hours=1))
        now_local = datetime(2026, 12, 13, 20, 15, tzinfo=tz)
        end_utc = storage.compute_next_window_boundary_utc(now_local, "22:00", "10:00", "end")
        self.assertIsNotNone(end_utc)
        self.assertEqual(end_utc.astimezone(tz).hour, 10)
        info_in = storage.resolve_effective_window(
            now_local,
            "22:00",
            "10:00",
            {"window_override_mode": "force_in", "window_override_until": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")},
            now_utc=now_local.astimezone(timezone.utc),
        )
        self.assertTrue(info_in["in_window"])
        self.assertTrue(info_in["override_active"])

        morning_local = datetime(2026, 12, 13, 8, 30, tzinfo=tz)
        start_utc = storage.compute_next_window_boundary_utc(morning_local, "22:00", "10:00", "start")
        self.assertIsNotNone(start_utc)
        self.assertEqual(start_utc.astimezone(tz).hour, 22)
        info_out = storage.resolve_effective_window(
            morning_local,
            "22:00",
            "10:00",
            {"window_override_mode": "force_out", "window_override_until": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ")},
            now_utc=morning_local.astimezone(timezone.utc),
        )
        self.assertFalse(info_out["in_window"])
        self.assertTrue(info_out["override_active"])


    def test_prana_room_profiles_schema_and_apply(self) -> None:
        schema_text = (ROOT_DIR / "db" / "schema.yql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE prana_room_profiles", schema_text)
        self.assertIn("profile_id Utf8", schema_text)
        self.assertIn("created_at Timestamp", schema_text)

        sample_prof = [{
            "user_id": "prana-u",
            "profile_id": "bedroom",
            "profile_name": "Спальня",
            "description": "22:00–10:00",
            "predictive_enabled": True,
            "yellow_ppm": 750.0,
            "red_ppm": 1100.0,
            "hysteresis_ppm": 50.0,
            "window_minutes": 60,
            "look_ahead_minutes": 60,
            "min_r2": 0.6,
            "min_slope_ppm_h": 30.0,
            "min_hold_minutes": 30,
            "min_points": 10,
            "ignore_negative_slope": True,
            "speed_green": "low",
            "speed_yellow": "medium",
            "speed_red": "high",
            "window_start": "22:00",
            "window_end": "10:00",
            "created_at": "2026-12-14T06:00:00Z",
            "updated_at": "2026-12-14T06:00:00Z",
        }]

        captured_calls = []
        def _fake_ydb_exec(q, params=None, wait_timeout=1.5, read_only=False):
            captured_calls.append((q, dict(params or {})))
            return []

        cfg = {"devices": [{"id": "p-1", "name": "BEDROOM", "auto_co2": True, "state": {"is_on": True, "speed": "low"}, "last_sensor": {}}]}
        rule_matched = dict(sample_prof[0])
        rule_matched["device_id"] = "p-1"
        rule_matched["device_name"] = "BEDROOM"

        with (
            patch.object(storage, "load_device_configs", return_value=cfg),
            patch.object(storage, "load_device_regulation_rule", return_value=dict(rule_matched)),
            patch.object(storage, "_ensure_regulation_tables"),
            patch.object(storage, "_ydb_exec", side_effect=_fake_ydb_exec),
            patch.object(storage, "append_log"),
        ):
            ok_s, lbl_s, pid_s = storage.save_prana_room_profile("prana-u", "p-1", "Мой профиль", "")
        self.assertTrue(ok_s)
        self.assertEqual(lbl_s, "Мой профиль")
        self.assertTrue(len(pid_s) >= 32)
        self.assertIn("UPSERT INTO prana_room_profiles", captured_calls[0][0])

        cookie_token = yandex_oauth.pack_token({"user_id": "prana-u", "email": "u@e.c", "password": "p", "ts": 1700000000})
        headers = {"Cookie": f"prana_settings_auth={cookie_token}"}
        rule_modified = dict(rule_matched, red_ppm=1200.0)
        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value=rule_modified),
            patch.object(yandex_oauth, "load_prana_room_profiles", return_value=sample_prof),
        ):
            prof_res = yandex_oauth.handle_settings({"httpMethod": "GET", "headers": headers, "queryStringParameters": {"tab": "profiles"}})
        self.assertEqual(prof_res["statusCode"], 200)
        self.assertIn("control_apply_profile", prof_res["body"])
        self.assertIn("profile_save", prof_res["body"])
        self.assertIn("control_params", prof_res["body"])
        self.assertIn('<option value="bedroom" selected>Спальня</option>', prof_res["body"])
        self.assertIn("Настройки изменены вручную", prof_res["body"])
        self.assertIn("profDiffPop", prof_res["body"])
        self.assertIn("red_ppm", prof_res["body"])
        self.assertIn("1200", prof_res["body"])

        # POST cycle_start must not raise NameError for save_lookahead_state
        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value=rule_matched),
            patch.object(yandex_oauth, "load_lookahead_state", return_value={}),
            patch.object(yandex_oauth, "save_lookahead_state", return_value=True) as mock_save_lh,
            patch.object(yandex_oauth, "append_log"),
        ):
            cyc_res = yandex_oauth.handle_settings({
                "httpMethod": "POST",
                "headers": headers,
                "body": "action=control_modes&device_id=p-1&mode_cmd=cycle_start",
            })
        self.assertEqual(cyc_res["statusCode"], 200)
        mock_save_lh.assert_called_once()

    def test_in_window_auto_on_quiet_and_spike_smoothing(self) -> None:
        t0 = datetime(2026, 12, 14, 4, 48, tzinfo=timezone.utc)
        pts = [
            (t0, 1540.0),
            (t0 + timedelta(minutes=3), 1535.0),
            (t0 + timedelta(minutes=6), 1695.0),
            (t0 + timedelta(minutes=9), 1500.0),
            (t0 + timedelta(minutes=12), 1495.0),
        ]
        sm = automation._smooth_co2_points(pts, smooth_points=3)
        self.assertEqual(sm[2][1], 1535.0)

        spike_last = pts[:2] + [(t0 + timedelta(minutes=6), 1695.0)]
        sm_last = automation._smooth_co2_points(spike_last, smooth_points=3)
        self.assertEqual(sm_last[-1][1], 1540.0)

        cfg = {
            "email": "u@e.c",
            "password": "p",
            "devices": [{
                "id": "p-1",
                "name": "BEDROOM",
                "co2_source": "tuya",
                "sensor_id": "s-1",
                "auto_co2": True,
                "vacation_mode": False,
                "state": {"is_on": False, "speed": "low", "mini_heater": False, "defrost": False},
                "last_sensor": {},
            }],
        }
        rule = {
            "yellow_ppm": 750.0,
            "red_ppm": 1100.0,
            "hysteresis_ppm": 50.0,
            "window_start": "",
            "window_end": "",
            "min_hold_minutes": 30,
        }
        cmds = []
        analytics = []
        with (
            patch.object(automation, "list_all_user_configs", return_value=[("prana-u", cfg)]),
            patch.object(automation, "load_device_regulation_rule", return_value=rule),
            patch.object(automation, "load_lookahead_state", return_value={}),
            patch.object(automation, "poll_sensor_branch", return_value={"ok": True, "co2_ppm": 900.0, "temperature": 19.0, "humidity": 45.0}),
            patch.object(automation, "save_sensor_state"),
            patch.object(automation, "apply_prana_command", side_effect=lambda u, e, p, d, is_on=True, speed=None: cmds.append((is_on, speed)) or {"ok": True}),
            patch.object(automation, "append_analytics_row", side_effect=lambda u, r: analytics.append(r)),
            patch.object(automation, "append_log"),
        ):
            res = automation.run_cron_automation()
        self.assertEqual(res["changed"], 1)
        self.assertEqual(cmds, [(True, "quiet")])
        self.assertEqual(len(analytics), 1)
        self.assertEqual(analytics[0]["applied_speed"], "quiet")
        self.assertEqual(analytics[0]["status"], "auto_on")


    def test_hygiene_warn_logs_and_form_validation(self) -> None:
        ddl_txt = (ROOT_DIR / "generate-ddl.ps1").read_text(encoding="utf-8")
        self.assertIn('"prana_room_profiles"', ddl_txt)
        sync_txt = (ROOT_DIR / ".github" / "workflows" / "sync-notebook-snapshot.yml").read_text(encoding="utf-8")
        self.assertIn('bld-\\d{8}T\\d{4}Z-[0-9a-f]+', sync_txt)

        warns = []
        storage._USER_TZ_CACHE.clear()
        with patch.object(storage, "_ydb_exec", side_effect=RuntimeError("ydb down")), \
             patch.object(storage, "append_log", side_effect=lambda u, ev, d=None, level="info": warns.append((ev, level))):
            self.assertEqual(storage.load_user_timezone("u-err"), config.TZ_NAME)
            self.assertEqual(storage.load_user_credentials("u-err"), (config.PRANA_EMAIL, config.PRANA_PASSWORD))
            self.assertEqual(storage._load_all_credentials(), {})
        self.assertTrue(any(ev == "ydb_timezone_read_error" and lvl == "warn" for ev, lvl in warns))
        self.assertTrue(any(ev == "ydb_credentials_read_error" and lvl == "warn" for ev, lvl in warns))
        self.assertTrue(any(ev == "ydb_all_credentials_read_error" and lvl == "warn" for ev, lvl in warns))

        cookie_token = yandex_oauth.pack_token({"user_id": "prana-u", "email": "u@e.c", "password": "p", "ts": 1700000000})
        headers = {"Cookie": f"prana_settings_auth={cookie_token}"}
        cfg = {"devices": [{"id": "p-1", "name": "BEDROOM", "auto_co2": True, "state": {"is_on": True, "speed": "low"}, "last_sensor": {}}]}
        with patch.object(yandex_oauth, "save_user_credentials"), \
             patch.object(yandex_oauth, "load_device_configs", return_value=cfg), \
             patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"), \
             patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")), \
             patch.object(yandex_oauth, "load_device_regulation_rule", return_value={"yellow_ppm": 700, "red_ppm": 1100, "hysteresis_ppm": 50}), \
             patch.object(yandex_oauth, "save_device_regulation_rule") as mock_save_rule:
            bad_win = yandex_oauth.handle_settings({
                "httpMethod": "POST",
                "headers": headers,
                "body": "action=control_params&device_id=p-1&win_start=22%3A00&win_end=&yellow_ppm=700&red_ppm=1100&hysteresis_ppm=50",
            })
        self.assertEqual(bad_win["statusCode"], 200)
        self.assertIn('data-toast-kind="err"', bad_win["body"])
        self.assertIn("обе границы окна", bad_win["body"])
        mock_save_rule.assert_not_called()

    def test_settings_endpoint_and_all_tabs_availability(self) -> None:
        cookie_token = yandex_oauth.pack_token({"user_id": "prana-tabs", "email": "u@e.c", "password": "p", "ts": 1700000000})
        headers = {"Cookie": f"prana_settings_auth={cookie_token}"}
        cfg = {
            "email": "u@e.c",
            "password": "p",
            "devices": [{
                "id": "p-1",
                "name": "BEDROOM",
                "co2_source": "tuya",
                "sensor_id": "s-1",
                "auto_co2": True,
                "vacation_mode": False,
                "state": {"is_on": True, "speed": "low", "mini_heater": False},
                "last_sensor": {"co2_ppm": 650.0, "co2_level": "green", "temperature": 20.0, "humidity": 48.0},
            }],
        }
        rule = {
            **storage.default_regulation_rule("prana-tabs", "p-1", "BEDROOM"),
            "window_start": "22:00",
            "window_end": "10:00",
        }
        min_ts = datetime(2026, 12, 13, 21, 0, tzinfo=timezone.utc)
        max_ts = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)
        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "list_tuya_co2_sensors", return_value=[]),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value=rule),
            patch.object(yandex_oauth, "load_lookahead_state", return_value={}),
            patch.object(yandex_oauth, "load_prana_room_profiles", return_value=[]),
            patch.object(yandex_oauth, "load_co2_telemetry_bounds", return_value=(min_ts, max_ts)),
            patch.object(yandex_oauth, "load_co2_telemetry_range", return_value=[]),
        ):
            for tab, marker in (
                ("settings", "Сохранить настройки"),
                ("control", "Оперативные команды (УДЯ)"),
                ("profiles", "Параметры контура регулирования"),
                ("params", "co2_regulation_rules"),
                ("history", "hist-chart-wrap"),
            ):
                res = index.handler({
                    "httpMethod": "GET",
                    "path": "/settings",
                    "headers": headers,
                    "queryStringParameters": {"tab": tab},
                })
                self.assertEqual(res["statusCode"], 200, f"tab={tab}")
                self.assertIn(marker, res["body"], f"tab={tab}")


    def test_tuya_sensors_openapi_v2_only(self) -> None:
        sensors_src = (SRC_DIR / "sensors.py").read_text(encoding="utf-8")
        self.assertNotIn("/v1.0/iot-", sensors_src)

        called_paths: list[str] = []

        def fake_tuya_list(path_with_query: str, method: str = "GET", body=None):
            called_paths.append(path_with_query)
            if "last_id=" not in path_with_query:
                return {
                    "success": True,
                    "result": [
                        {"id": "d1", "category": "co2bj", "name": "Sensor 1"},
                        {"id": "d2", "category": "wnykq", "name": "IR Hub"},
                    ],
                }
            return {
                "success": True,
                "result": [
                    {"id": "d3", "category": "qt", "custom_name": "Bedroom CO2"},
                ],
            }

        with (
            patch.object(sensors, "TUYA_CLIENT_ID", "cid"),
            patch.object(sensors, "TUYA_SECRET", "csec"),
            patch.object(sensors, "tuya_request", side_effect=fake_tuya_list),
        ):
            found = sensors.list_tuya_co2_sensors(page_size=2, max_pages=5)
        self.assertEqual(found, [
            {"id": "d1", "name": "Sensor 1"},
            {"id": "d3", "name": "Bedroom CO2"},
        ])
        self.assertTrue(all(p.startswith("/v2.0/cloud/thing/device?") for p in called_paths))

        def fake_tuya_props(path_with_query: str, method: str = "GET", body=None):
            called_paths.append(path_with_query)
            return {
                "success": True,
                "result": {
                    "properties": [
                        {"code": "temp_calibration", "value": 99},
                        {"code": "co2_alarm", "value": 2000},
                        {"code": "co2_value", "value": 815},
                        {"code": "temp_current", "value": 0.0},
                        {"code": "humidity_value", "value": 475},
                        {"code": "bad_bool", "value": True},
                    ]
                },
            }

        called_paths.clear()
        with patch.object(sensors, "tuya_request", side_effect=fake_tuya_props):
            reading = sensors.fetch_tuya_sensor_reading("d3")
        self.assertEqual(called_paths, ["/v2.0/cloud/thing/d3/shadow/properties"])
        self.assertEqual(reading, {"co2_ppm": 815.0, "temperature": 0.0, "humidity": 47.5})

        with patch.object(sensors, "tuya_request", return_value={"success": False, "code": 500}):
            self.assertEqual(sensors.fetch_tuya_sensor_reading("d3"), {})


    def test_device_offline_diagnostic_and_control_telemetry_ts(self) -> None:
        import settings_ui
        calls: list[str] = []

        def fake_prana_req(path: str, email: str, password: str, method: str = "GET", body: dict | None = None):
            calls.append(path)
            return 0, {"error": "The read operation timed out"}

        with patch.object(sensors, "prana_request", side_effect=fake_prana_req):
            ok_btn, diag = sensors.send_prana_button_with_diag("u@e.c", "p", "dev-1", 10)
        self.assertFalse(ok_btn)
        self.assertEqual(len(calls), 1)
        self.assertTrue(diag.get("offline_or_timeout"))
        self.assertEqual(diag.get("status"), 0)
        self.assertIn("timed out", str(diag.get("error") or ""))

        logs: list[tuple[str, str, dict]] = []
        dev_cfg = {"id": "dev-1", "name": "CABINET", "state": {"is_on": True, "speed": "quiet", "mini_heater": False}}
        with (
            patch.object(automation, "send_prana_button_with_diag", return_value=(False, diag)),
            patch.object(automation, "append_log", side_effect=lambda u, ev, d=None, level="info": logs.append((ev, level, d or {}))),
        ):
            cmd_res = automation.apply_prana_command("u-1", "u@e.c", "p", dev_cfg, is_on=False)
        self.assertFalse(cmd_res["ok"])
        self.assertTrue(any(ev == "prana_device_offline" and lvl == "warn" and d.get("device_name") == "CABINET" for ev, lvl, d in logs))
        self.assertTrue(any(ev == "prana_command_failed" and lvl == "error" for ev, lvl, _ in logs))

        err_msg = yandex_oauth._format_prana_cmd_error(cmd_res)
        self.assertIn("кнопка 10", err_msg)
        self.assertIn("офлайн", err_msg)
        self.assertIn("timed out", err_msg)

        cookie_token = yandex_oauth.pack_token({"user_id": "u-ctrl", "email": "u@e.c", "password": "p", "ts": 1700000000})
        cfg = {
            "devices": [{
                "id": "dev-1",
                "name": "CABINET",
                "auto_co2": True,
                "vacation_mode": False,
                "updated_at": "2026-12-14T08:45:10Z",
                "state": {"is_on": True, "speed": "quiet", "mini_heater": False},
                "last_sensor": {"co2_ppm": None, "temperature": 11.25, "updated_at": "2026-12-14T08:45:10Z"},
            }],
        }
        with (
            patch.object(yandex_oauth, "save_user_credentials"),
            patch.object(yandex_oauth, "load_device_configs", return_value=cfg),
            patch.object(yandex_oauth, "get_user_tz_name", return_value="Europe/Podgorica"),
            patch.object(yandex_oauth, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(settings_ui, "get_user_tz", return_value=ZoneInfo("Europe/Podgorica")),
            patch.object(yandex_oauth, "load_device_regulation_rule", return_value=storage.default_regulation_rule("u-ctrl", "dev-1", "CABINET")),
            patch.object(yandex_oauth, "load_lookahead_state", return_value={}),
        ):
            res_ctrl = index.handler({
                "httpMethod": "GET",
                "path": "/settings",
                "headers": {"Cookie": f"prana_settings_auth={cookie_token}"},
                "queryStringParameters": {"tab": "control"},
            })
        self.assertEqual(res_ctrl["statusCode"], 200)
        self.assertIn("Телеметрия: <code>14.12 09:45</code>", res_ctrl["body"])


    def test_base_secrets_cache_and_prana_migration_schema(self) -> None:
        schema_txt = (ROOT_DIR / "db" / "schema.yql").read_text(encoding="utf-8")
        for tbl in (
            "base_secrets",
            "prana_device_states",
            "prana_telemetry_points",
            "prana_co2_regulation_rules",
            "prana_co2_lookahead_state",
            "prana_room_profiles",
        ):
            self.assertIn(f"CREATE TABLE {tbl}", schema_txt)
        self.assertNotIn("user_credentials", schema_txt)
        self.assertNotIn("device_states_backup", schema_txt)

        sync_txt = (ROOT_DIR / ".github" / "workflows" / "sync-notebook-snapshot.yml").read_text(encoding="utf-8")
        self.assertIn("prana_release_snapshot_${BRANCH_SAFE}.md", sync_txt)
        self.assertIn("prana-release-snapshot-${BRANCH_SAFE}", sync_txt)

        dump_txt = (ROOT_DIR / "dump-state.ps1").read_text(encoding="utf-8")
        self.assertIn("FROM prana_device_states", dump_txt)
        self.assertIn("FROM prana_telemetry_points", dump_txt)
        self.assertIn("ydb_prana_telemetry_points_", dump_txt)
        self.assertIn("[string]$Branch", dump_txt)
        self.assertIn("${Day}_${BranchSafe}", dump_txt)

        # Verify base_secrets caching and get_secret in sensors/oauth
        storage._SECRETS_CACHE.clear()
        storage._SECRETS_INIT_DONE = False
        storage._SECRETS_CACHE_TS = 0.0
        fake_rows = [
            {"scope": "tuya", "secret_key": "client_id", "secret_value": "cid-ydb"},
            {"scope": "tuya", "secret_key": "client_secret", "secret_value": "sec-ydb"},
            {"scope": "tuya", "secret_key": "api_base", "secret_value": "https://openapi.tuyaeu.com"},
            {"scope": "prana", "secret_key": "api_base", "secret_value": "https://iot.sensesaytech.com"},
            {"scope": "prana", "secret_key": "token_secret_key", "secret_value": "ydb-token-key"},
            {"scope": "prana", "secret_key": "tz_name", "secret_value": "Europe/Podgorica"},
        ]
        calls = {"n": 0}

        def fake_exec(q, params=None, wait_timeout=1.5, read_only=False):
            calls["n"] += 1
            return [type("R", (), {"rows": fake_rows})()]

        with patch.object(storage, "_ydb_exec", side_effect=fake_exec), patch.object(storage, "append_log"):
            self.assertEqual(storage.get_secret("tuya", "client_id"), "cid-ydb")
            self.assertEqual(storage.get_secret("prana", "token_secret_key"), "ydb-token-key")
            self.assertEqual(sensors._tuya_creds(), ("https://openapi.tuyaeu.com", "cid-ydb", "sec-ydb"))
            self.assertEqual(yandex_oauth._token_key(), b"ydb-token-key")
            # Second read must hit in-memory 300s cache
            self.assertEqual(calls["n"], 1)

    def test_sanitize_for_log_masks_secrets(self) -> None:
        raw = {
            "password": "my-secret-password",
            "nested": {"tuya_secret": "abc123", "token": "jwt-xyz", "ok_field": 42},
            "items": [{"authorization": "Bearer 12345"}],
        }
        cleaned = storage.sanitize_for_log(raw)
        self.assertEqual(cleaned["password"], "***")
        self.assertEqual(cleaned["nested"]["tuya_secret"], "***")
        self.assertEqual(cleaned["nested"]["token"], "***")
        self.assertEqual(cleaned["nested"]["ok_field"], 42)
        self.assertEqual(cleaned["items"][0]["authorization"], "***")


    def test_out_of_window_tuya_passive_poll_throttled_10m(self) -> None:
        now_utc = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)

        class _FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return now_utc.replace(tzinfo=None)
                return now_utc.astimezone(tz)

        rule = {"window_start": "22:00", "window_end": "08:00", "min_hold_minutes": 30, "yellow_ppm": 800, "red_ppm": 1000, "hysteresis_ppm": 50}
        dev_recent = {
            "id": "p-tuya",
            "name": "Спальня",
            "co2_source": "tuya",
            "sensor_id": "tuya-s1",
            "auto_co2": True,
            "vacation_mode": False,
            "state": {"is_on": False, "speed": "quiet", "mini_heater": False, "defrost": False},
            "last_sensor": {"updated_at": "2026-12-14T11:55:00Z", "co2_ppm": 550.0, "co2_level": "green"},
        }
        with (
            patch.object(automation, "datetime", _FakeDT),
            patch.object(automation, "list_all_user_configs", return_value=[("u-1", {"email": "a@b.c", "password": "pw", "devices": [dev_recent]})]),
            patch.object(automation, "get_user_tz", return_value=ZoneInfo("UTC")),
            patch.object(automation, "load_device_regulation_rule", return_value=rule),
            patch.object(automation, "load_lookahead_state", return_value={"last_target_speed": "__OUT_OF_WINDOW__"}),
            patch.object(automation, "save_lookahead_state"),
            patch.object(automation, "poll_sensor_branch", side_effect=AssertionError("Must skip poll within 10m")),
            patch.object(automation, "apply_prana_command", side_effect=AssertionError("Must stay passive")),
            patch.object(automation, "append_log"),
        ):
            res_skip = automation.run_cron_automation()
            self.assertEqual(res_skip["skipped_window"], 1)

        dev_stale = {
            **dev_recent,
            "last_sensor": {"updated_at": "2026-12-14T11:50:00Z", "co2_ppm": 550.0, "co2_level": "green"},
        }
        saved_sensors = []
        analytics_rows = []
        with (
            patch.object(automation, "datetime", _FakeDT),
            patch.object(automation, "list_all_user_configs", return_value=[("u-1", {"email": "a@b.c", "password": "pw", "devices": [dev_stale]})]),
            patch.object(automation, "get_user_tz", return_value=ZoneInfo("UTC")),
            patch.object(automation, "load_device_regulation_rule", return_value=rule),
            patch.object(automation, "load_lookahead_state", return_value={"last_target_speed": "__OUT_OF_WINDOW__"}),
            patch.object(automation, "save_lookahead_state"),
            patch.object(automation, "poll_sensor_branch", return_value={"ok": True, "co2_ppm": 560.0, "co2_level": "green", "temperature": 19.0, "humidity": 48.0}) as mock_poll,
            patch.object(automation, "save_sensor_state", side_effect=lambda u, d, r, prev_sensor=None: saved_sensors.append((u, d, r, prev_sensor)) or {}),
            patch.object(automation, "append_analytics_row", side_effect=lambda u, row: analytics_rows.append(row)),
            patch.object(automation, "apply_prana_command", side_effect=AssertionError("Must stay passive")),
            patch.object(automation, "append_log"),
        ):
            res_poll = automation.run_cron_automation()
            self.assertEqual(res_poll["skipped_window"], 1)
            mock_poll.assert_called_once()
            self.assertEqual(len(saved_sensors), 1)
            self.assertIsNone(saved_sensors[0][3])
            self.assertEqual(analytics_rows[0]["status"], "out_of_window_passive")

    def test_telemetry_trigger_removed_and_optimistic_uya_flags(self) -> None:
        self.assertFalse((SRC_DIR / "telemetry_trigger.py").exists())
        idx_src = (SRC_DIR / "index.py").read_text(encoding="utf-8")
        cfg_src = (SRC_DIR / "config.py").read_text(encoding="utf-8")
        self.assertNotIn("telemetry_trigger", idx_src)
        self.assertFalse(hasattr(config, "TELEMETRY_COOLDOWN_SEC"))
        self.assertNotIn("TELEMETRY_COOLDOWN_SEC =", cfg_src)

        res_trig = index.handler({"trigger": "telemetry"}, None)
        self.assertEqual(res_trig["statusCode"], 404)

        dev_state = {"is_on": False, "speed": "quiet", "mini_heater": False, "defrost": False}
        cfg = {
            "email": "u@example.com",
            "password": "pw",
            "devices": [{"id": "prana-1", "name": "Спальня", "co2_source": "none", "state": dev_state}],
        }

        def fake_save_applied(uid, did, patch, mark_command=False, wait_timeout=2.0):
            dev_state.update(patch)
            return {"ok": True}

        action_payload = {
            "payload": {
                "devices": [{
                    "id": "prana-1",
                    "capabilities": [
                        {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": True}},
                        {"type": "devices.capabilities.mode", "state": {"instance": "fan_speed", "value": "medium"}},
                        {"type": "devices.capabilities.mode", "state": {"instance": "program", "value": "heat"}},
                    ],
                }]
            }
        }
        with (
            patch.object(yandex_ui_api, "load_device_configs", return_value=cfg),
            patch.object(automation, "send_prana_button_with_diag", return_value=(True, {"button": 1, "status": 200})),
            patch.object(automation, "save_applied_state", side_effect=fake_save_applied),
            patch.object(automation, "load_device_regulation_rule", return_value={"min_hold_minutes": 30}),
            patch.object(automation, "load_lookahead_state", return_value={}),
            patch.object(automation, "save_lookahead_state"),
            patch.object(automation, "append_log"),
            patch.object(sensors, "fetch_prana_telemetry_with_diag", side_effect=AssertionError("Must not poll telemetry on action")),
        ):
            act_res = yandex_ui_api.handle_action("u-1", "req-act", action_payload)
            self.assertEqual(act_res["payload"]["devices"][0]["capabilities"][0]["state"]["action_result"]["status"], "DONE")

            q_res = yandex_ui_api.handle_query("u-1", "req-qry", {"payload": {"devices": [{"id": "prana-1"}]}})
            caps = {c["state"]["instance"]: c["state"]["value"] for c in q_res["payload"]["devices"][0]["capabilities"]}
            self.assertTrue(caps["on"])
            self.assertEqual(caps["fan_speed"], "medium")
            self.assertEqual(caps["program"], "heat")

    def test_local_branch_cloud_workflows_removed(self) -> None:
        self.assertFalse((ROOT_DIR / ".github" / "workflows" / "smoke-qa.yml").exists())
        self.assertFalse((ROOT_DIR / ".github" / "workflows" / "rotate-tuya-project.yml").exists())
        self.assertFalse((ROOT_DIR / "scripts" / "rotate_tuya_project.py").exists())

    def test_config_no_predictable_secret_and_deploy_smoke_gate(self) -> None:
        cfg_src = (SRC_DIR / "config.py").read_text(encoding="utf-8")
        self.assertNotIn("DefaultFallbackKey", cfg_src)
        self.assertEqual(config.CO2_SPIKE_DELTA_PPM, 100.0)
        self.assertEqual(config.CO2_FRESHNESS_CUTOFF_SEC, 5.0)

        with patch.object(yandex_oauth, "get_secret", return_value=""), patch.object(yandex_oauth, "SECRET_KEY", ""):
            tok = yandex_oauth.pack_token({"user_id": "u-eph", "ts": 1700000000})
            unpacked = yandex_oauth.unpack_token(tok)
            self.assertEqual(unpacked["user_id"], "u-eph")

        html_out = settings_ui._render_device_params_tables(
            devices=[{"id": "d1", "name": "Room", "state": {}, "last_sensor": {}}],
            rules_by_id={},
            lookahead_by_id={},
            active_tz=ZoneInfo("Europe/Podgorica"),
            req_dev_id="d1",
        )
        self.assertIn(f"{int(config.CO2_YELLOW_PPM)} / {int(config.CO2_RED_PPM)} ppm", html_out)
        self.assertIn(f"{config.AUTO_SPEED_GREEN} / {config.AUTO_SPEED_YELLOW} / {config.AUTO_SPEED_RED}", html_out)

        deploy_yml = (ROOT_DIR / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        self.assertIn("- local", deploy_yml)
        self.assertIn("tests/**", deploy_yml)
        self.assertIn("py_compile", deploy_yml)
        self.assertIn("unittest discover -s tests", deploy_yml)
        self.assertNotIn("yc serverless", deploy_yml)
        self.assertNotIn("Live API Gateway", deploy_yml)
        self.assertIn("co2bj", config.TUYA_CO2_SENSOR_CATEGORIES)
        self.assertEqual(config.SETTINGS_COOKIE_NAME, "prana_settings_auth")


class SmokeLocalFoundationTest(unittest.TestCase):
    def test_local_storage_sqlite_wal_and_crud(self) -> None:
        import tempfile
        import local_storage

        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = Path(tmpdir) / "prana_test.db"
            store = local_storage.StateStore(db_file)
            try:
                hc = store.health_check()
                self.assertTrue(hc["ok"])
                self.assertEqual(hc["journal_mode"].lower(), "wal")

                store.set_setting("tz_name", "Europe/Podgorica")
                self.assertEqual(store.get_setting("tz_name"), "Europe/Podgorica")
                self.assertEqual(store.get_setting("missing", "def"), "def")

                store.upsert_device_state(
                    "cabinet",
                    {
                        "device_name": "Кабинет",
                        "prana_ha_device_id": "ha-dev-cab",
                        "prana_ha_device_name": "CABINET",
                        "sensor_ha_device_id": "ha-dev-air",
                        "sensor_ha_device_name": "AirQuality Bedroom",
                        "auto_co2": True,
                        "is_on": True,
                        "speed": "medium",
                        "co2_ppm": 0.0,
                        "temperature": 0.0,
                        "humidity": None,
                    },
                )
                st = store.get_device_state("cabinet")
                self.assertIsNotNone(st)
                self.assertEqual(st["co2_ppm"], 0.0)
                self.assertEqual(st["temperature"], 0.0)
                self.assertIsNone(st["humidity"])
                self.assertEqual(st["prana_ha_device_name"], "CABINET")
                self.assertEqual(len(store.list_device_states()), 1)

                store.upsert_rule("cabinet", {"device_name": "Кабинет", "yellow_ppm": 700.0, "predictive_enabled": True})
                rule = store.get_rule("cabinet")
                self.assertEqual(rule["yellow_ppm"], 700.0)
                self.assertTrue(rule["predictive_enabled"])

                store.upsert_lookahead_state("cabinet", {"last_slope_ppm_h": 0.0, "window_override_mode": "force_in"})
                lh = store.get_lookahead_state("cabinet")
                self.assertEqual(lh["last_slope_ppm_h"], 0.0)
                self.assertEqual(lh["window_override_mode"], "force_in")

                store.upsert_profile("bedroom_night", {"profile_name": "Спальня ночь", "red_ppm": 1200.0})
                self.assertEqual(len(store.list_profiles()), 1)
                self.assertTrue(store.delete_profile("bedroom_night"))

                store.append_telemetry_point(
                    "cabinet",
                    {"ts": "2026-12-18T10:00:00Z", "co2_ppm": 0.0, "temperature_c": 21.5, "is_on": True},
                    ttl_days=30,
                )
                pts = store.load_telemetry_range("cabinet", "2026-12-18T09:00:00Z", "2026-12-18T11:00:00Z")
                self.assertEqual(len(pts), 1)
                self.assertEqual(pts[0]["co2_ppm"], 0.0)
                self.assertEqual(store.prune_expired_telemetry("2027-02-01T00:00:00Z"), 1)
                self.assertTrue(store.delete_device_state("cabinet"))
            finally:
                store.close()

    def test_ha_client_device_registry_pair_and_commands(self) -> None:
        import ha_client

        gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok-secret")
        devices = [
            {"id": "dev-prana-1", "name": "CABINET", "area_id": "area-cab", "disabled_by": None},
            {"id": "dev-air-1", "name": "AirQuality Bedroom", "area_id": None, "disabled_by": None},
        ]
        entities = [
            {"entity_id": "fan.cabinet_cabinet_supply_fan", "device_id": "dev-prana-1", "original_name": "Supply fan", "disabled_by": None},
            {"entity_id": "fan.cabinet_cabinet_extract_fan", "device_id": "dev-prana-1", "original_name": "Extract fan", "disabled_by": None},
            {"entity_id": "switch.cabinet_cabinet_heater", "device_id": "dev-prana-1", "original_name": "Heater", "disabled_by": None},
            {"entity_id": "switch.cabinet_cabinet_bound", "device_id": "dev-prana-1", "original_name": "Bound", "disabled_by": None},
            {"entity_id": "sensor.cabinet_cabinet_outside_temperature", "device_id": "dev-prana-1", "original_name": "Outside temperature", "original_device_class": "temperature", "disabled_by": None},
            {"entity_id": "sensor.airquality_bedroom_carbon_dioxide", "device_id": "dev-air-1", "original_device_class": "carbon_dioxide", "disabled_by": None},
            {"entity_id": "sensor.airquality_bedroom_temperature", "device_id": "dev-air-1", "original_device_class": "temperature", "disabled_by": None},
            {"entity_id": "sensor.airquality_bedroom_humidity", "device_id": "dev-air-1", "original_device_class": "humidity", "disabled_by": None},
        ]
        areas = [{"area_id": "area-cab", "name": "Cabinet"}]
        states = [
            {"entity_id": "fan.cabinet_cabinet_supply_fan", "state": "on", "attributes": {"percentage": 50}},
            {"entity_id": "switch.cabinet_cabinet_heater", "state": "off", "attributes": {}},
            {"entity_id": "switch.cabinet_cabinet_bound", "state": "on", "attributes": {}},
            {"entity_id": "sensor.cabinet_cabinet_outside_temperature", "state": "0.0", "attributes": {"device_class": "temperature"}},
            {"entity_id": "sensor.airquality_bedroom_carbon_dioxide", "state": "620.0", "attributes": {"device_class": "carbon_dioxide", "unit_of_measurement": "ppm"}},
            {"entity_id": "sensor.airquality_bedroom_temperature", "state": "unavailable", "attributes": {"device_class": "temperature"}},
            {"entity_id": "sensor.airquality_bedroom_humidity", "state": "55.0", "attributes": {"device_class": "humidity"}},
        ]

        with patch.object(gw, "fetch_registries", return_value=(devices, entities, areas)), patch.object(
            gw, "get_states", return_value=states
        ):
            cat = gw.list_available_devices()
            self.assertEqual(len(cat["prana_devices"]), 1)
            self.assertEqual(cat["prana_devices"][0]["name"], "CABINET")
            self.assertEqual(len(cat["co2_devices"]), 1)
            self.assertEqual(cat["co2_devices"][0]["name"], "AirQuality Bedroom")
            self.assertEqual(cat["co2_devices"][0]["area_name"], "")

            pair = gw.resolve_pair_entities("dev-prana-1", "dev-air-1", catalog=cat)
            self.assertEqual(pair["supply_fan"], "fan.cabinet_cabinet_supply_fan")
            self.assertEqual(pair["co2_sensor"], "sensor.airquality_bedroom_carbon_dioxide")

            tel = gw.read_pair_telemetry(pair, states_by_id={s["entity_id"]: s for s in states})
            self.assertTrue(tel["prana_available"])
            self.assertTrue(tel["is_on"])
            self.assertEqual(tel["speed"], "medium")
            self.assertEqual(tel["co2_ppm"], 620.0)
            self.assertEqual(tel["outside_temperature"], 0.0)
            self.assertIsNone(tel["temperature"])
            self.assertEqual(tel["humidity"], 55.0)

        with patch.object(gw, "call_service", return_value=(True, {"status": 200, "resp": []})) as mock_srv:
            ok, _ = gw.apply_prana_command(pair, is_on=True, speed="high", mini_heater=True, bound_active=True)
            self.assertTrue(ok)
            self.assertEqual(mock_srv.call_count, 2)
            mock_srv.assert_any_call("fan", "turn_on", {"entity_id": "fan.cabinet_cabinet_supply_fan", "percentage": 70})
            mock_srv.assert_any_call("switch", "turn_on", {"entity_id": "switch.cabinet_cabinet_heater"})

if __name__ == "__main__":
    unittest.main()
# BUILD_END: bld-20261218T1115Z-1a2b3c4d | tests/test_smoke.py | add Step 1 local_storage SQLite WAL and ha_client DeviceGateway smoke tests
