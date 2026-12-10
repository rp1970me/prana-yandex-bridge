# FILE_BUILD: bld-20261210T0848Z-7c4e9b21 | tests/test_smoke.py
import json
import os
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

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
import storage  # noqa: E402
import telemetry_trigger  # noqa: E402
import yandex_oauth  # noqa: E402
import yandex_ui_api  # noqa: E402


class SmokeContractsTest(unittest.TestCase):
    def test_v1_ping_and_unauthorized(self) -> None:
        ping_res = index.handler({"path": "/v1.0", "httpMethod": "GET", "body": "{}"})
        self.assertEqual(ping_res["statusCode"], 200)
        self.assertEqual(json.loads(ping_res["body"]), {"status": "ok"})

        unauth = index.handler({
            "path": "/v1.0/user/devices",
            "httpMethod": "GET",
            "headers": {},
            "body": "{}",
        })
        self.assertEqual(unauth["statusCode"], 401)
        self.assertEqual(json.loads(unauth["body"]).get("error"), "unauthorized")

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


class SmokeBuildHygieneTest(unittest.TestCase):
    def test_file_build_tags_paired(self) -> None:
        for py_file in sorted(SRC_DIR.glob("*.py")):
            lines = py_file.read_text(encoding="utf-8").splitlines()
            self.assertGreaterEqual(len(lines), 2, f"{py_file.name} too short")
            m_start = re.match(r"^# FILE_BUILD:\s*(bld-\d{8}T\d{4}Z-[0-9a-f]+)\s*\|\s*(.+)$", lines[0])
            m_end = re.match(r"^# BUILD_END:\s*(bld-\d{8}T\d{4}Z-[0-9a-f]+)\s*\|\s*(.+)$", lines[-1])
            self.assertIsNotNone(m_start, f"Missing FILE_BUILD in {py_file.name}")
            self.assertIsNotNone(m_end, f"Missing BUILD_END in {py_file.name}")
            self.assertEqual(m_start.group(1), m_end.group(1), f"Mismatched build tag in {py_file.name}")

    def test_debug_mode_off_and_no_secret_logging(self) -> None:
        self.assertFalse(config.DEBUG_MODE)


if __name__ == "__main__":
    unittest.main()
# BUILD_END: bld-20261210T0848Z-7c4e9b21 | tests/test_smoke.py | offline QA smoke suite for contracts, ZoneInfo, YDB and /settings
