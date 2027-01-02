# FILE_BUILD: bld-20270102T1024Z-8a3f2d1e | tests/test_smoke.py
import base64
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
ADDON_DIR = ROOT_DIR / "prana_local_bridge"
SRC_DIR = ADDON_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

os.environ.setdefault("TZ_NAME", "Europe/Podgorica")
os.environ.setdefault("DEBUG", "false")

import automation
import config
import local_auth
import ha_client
import local_storage
import runner
import utils


def _sample_ha_registries() -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    devices = [
        {"id": "ha-dev-prana-cab", "name": "CABINET", "name_by_user": None, "area_id": "area-cab", "disabled_by": None},
        {"id": "ha-dev-air-bed", "name": "AirQuality Bedroom", "name_by_user": None, "area_id": None, "disabled_by": None},
    ]
    entities = [
        {"entity_id": "fan.cabinet_cabinet_supply_fan", "device_id": "ha-dev-prana-cab", "original_name": "Supply fan", "disabled_by": None},
        {"entity_id": "fan.cabinet_cabinet_extract_fan", "device_id": "ha-dev-prana-cab", "original_name": "Extract fan", "disabled_by": None},
        {"entity_id": "switch.cabinet_cabinet_heater", "device_id": "ha-dev-prana-cab", "original_name": "Heater", "disabled_by": None},
        {"entity_id": "switch.cabinet_cabinet_bound", "device_id": "ha-dev-prana-cab", "original_name": "Bound", "disabled_by": None},
        {"entity_id": "switch.cabinet_cabinet_winter", "device_id": "ha-dev-prana-cab", "original_name": "Winter", "disabled_by": None},
        {"entity_id": "sensor.cabinet_cabinet_outside_temperature", "device_id": "ha-dev-prana-cab", "original_name": "Outside temperature", "original_device_class": "temperature", "disabled_by": None},
        {"entity_id": "sensor.airquality_bedroom_carbon_dioxide", "device_id": "ha-dev-air-bed", "original_name": "Carbon dioxide", "original_device_class": "carbon_dioxide", "disabled_by": None},
        {"entity_id": "sensor.airquality_bedroom_temperature", "device_id": "ha-dev-air-bed", "original_name": "Temperature", "original_device_class": "temperature", "disabled_by": None},
        {"entity_id": "sensor.airquality_bedroom_humidity", "device_id": "ha-dev-air-bed", "original_name": "Humidity", "original_device_class": "humidity", "disabled_by": None},
    ]
    areas = [{"area_id": "area-cab", "name": "Cabinet"}]
    states = [
        {"entity_id": "fan.cabinet_cabinet_supply_fan", "state": "on", "attributes": {"percentage": 50, "preset_mode": None, "friendly_name": "CABINET Supply fan"}},
        {"entity_id": "fan.cabinet_cabinet_extract_fan", "state": "on", "attributes": {"percentage": 50, "preset_mode": None, "friendly_name": "CABINET Extract fan"}},
        {"entity_id": "switch.cabinet_cabinet_heater", "state": "off", "attributes": {"friendly_name": "CABINET Heater"}},
        {"entity_id": "switch.cabinet_cabinet_bound", "state": "on", "attributes": {"friendly_name": "CABINET Bound"}},
        {"entity_id": "switch.cabinet_cabinet_winter", "state": "off", "attributes": {"friendly_name": "CABINET Winter"}},
        {"entity_id": "sensor.cabinet_cabinet_outside_temperature", "state": "13.2", "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.airquality_bedroom_carbon_dioxide", "state": "620.0", "attributes": {"device_class": "carbon_dioxide", "unit_of_measurement": "ppm"}},
        {"entity_id": "sensor.airquality_bedroom_temperature", "state": "18.0", "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"}},
        {"entity_id": "sensor.airquality_bedroom_humidity", "state": "55.0", "attributes": {"device_class": "humidity", "unit_of_measurement": "%"}},
    ]
    return devices, entities, areas, states


class SmokeBuildHygieneTest(unittest.TestCase):
    def test_file_build_tags_paired(self) -> None:
        checked = 0
        targets = list((ADDON_DIR / "src").glob("*.py")) + list((ROOT_DIR / "tests").glob("*.py"))
        targets.extend([ROOT_DIR / "repository.yaml", ADDON_DIR / "config.yaml"])
        for fp in targets:
            if True:
                if fp.exists():
                    lines = fp.read_text(encoding="utf-8").splitlines()
                    if not lines:
                        continue
                    m_start = re.search(r"#\s*FILE_BUILD:\s*(bld-\d{8}T\d{4}Z-[0-9a-f]+)", lines[0])
                    m_end = re.search(r"#\s*BUILD_END:\s*(bld-\d{8}T\d{4}Z-[0-9a-f]+)", lines[-1])
                    self.assertIsNotNone(m_start, f"Missing FILE_BUILD in {fp}")
                    self.assertIsNotNone(m_end, f"Missing BUILD_END in {fp}")
                    self.assertEqual(m_start.group(1), m_end.group(1), f"Mismatched build tag in {fp}")
                    checked += 1
        self.assertGreaterEqual(checked, 7)

    def test_debug_mode_off_and_no_predictable_secret(self) -> None:
        self.assertFalse(config.DEBUG_MODE)
        self.assertEqual(config.ADDON_VERSION, "2.0.44")
        cfg_src = (SRC_DIR / "config.py").read_text(encoding="utf-8")
        self.assertNotIn("DefaultFallbackKey", cfg_src)
        self.assertNotIn("YDB_ENDPOINT", cfg_src)
        self.assertNotIn("PRANA_API_BASE", cfg_src)

    def test_cloud_artifacts_removed_and_local_ci_gate(self) -> None:
        for removed in (
            "src/index.py",
            "src/storage.py",
            "src/sensors.py",
            "src/yandex_oauth.py",
            "src/yandex_ui_api.py",
            "src/prana-api-gw.yaml",
            "db/schema.yql",
            "generate-ddl.ps1",
            ".github/workflows/smoke-qa.yml",
            ".github/workflows/rotate-tuya-project.yml",
            "scripts/rotate_tuya_project.py",
        ):
            self.assertFalse((ROOT_DIR / removed).exists(), f"Cloud artifact should be removed: {removed}")

        deploy_yml = (ROOT_DIR / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        self.assertIn("- local", deploy_yml)
        self.assertIn("unittest discover -s tests", deploy_yml)
        self.assertNotIn("yc serverless", deploy_yml)

    def test_sanitize_for_log_masks_secrets(self) -> None:
        cleaned = utils.sanitize_for_log(
            {"ha_token": "secret-tok", "settings_pin": "1234", "nested": {"password": "abc", "co2": 620}}
        )
        self.assertEqual(cleaned["ha_token"], "***")
        self.assertEqual(cleaned["settings_pin"], "***")
        self.assertEqual(cleaned["nested"]["password"], "***")
        self.assertEqual(cleaned["nested"]["co2"], 620)



    def test_black_threshold_predictive_and_hysteresis(self) -> None:
        from utils import compute_co2_level
        self.assertEqual(compute_co2_level(1349.0, prev_level="red", yellow_ppm=700.0, red_ppm=1100.0, black_ppm=1350.0, hysteresis_ppm=50.0), "red")
        self.assertEqual(compute_co2_level(1350.0, prev_level="red", yellow_ppm=700.0, red_ppm=1100.0, black_ppm=1350.0, hysteresis_ppm=50.0), "black")
        self.assertEqual(compute_co2_level(1310.0, prev_level="black", yellow_ppm=700.0, red_ppm=1100.0, black_ppm=1350.0, hysteresis_ppm=50.0), "black")
        self.assertEqual(compute_co2_level(1290.0, prev_level="black", yellow_ppm=700.0, red_ppm=1100.0, black_ppm=1350.0, hysteresis_ppm=50.0), "red")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "black.db")
            try:
                store.upsert_device_state("bedroom", {"device_name": "Спальня", "auto_co2": True, "is_on": True, "speed": "high"})
                rule = {
                    **local_storage.default_regulation_rule("bedroom", "Спальня"),
                    "predictive_enabled": True,
                    "yellow_ppm": 700.0,
                    "red_ppm": 1100.0,
                    "black_ppm": 1350.0,
                    "speed_red": "high",
                    "speed_black": "turbo",
                    "min_points": 5,
                    "min_r2": 0.5,
                    "min_slope_ppm_h": 20.0,
                    "look_ahead_minutes": 60,
                }
                store.upsert_rule("bedroom", rule)
                now = datetime.now(timezone.utc)
                for idx, val in enumerate([1120.0, 1150.0, 1180.0, 1210.0, 1240.0]):
                    store.append_telemetry_point(
                        "bedroom",
                        {"ts": (now - timedelta(minutes=25 - idx * 5)).strftime("%Y-%m-%dT%H:%M:%SZ"), "co2_ppm": val},
                    )
                res = automation._evaluate_predictive_control(
                    store=store,
                    dev_id="bedroom",
                    dev_name="Спальня",
                    cur_co2=1270.0,
                    prev_sensor_level="red",
                    cur_on=True,
                    cur_speed="high",
                    auto_enabled=True,
                    rule=rule,
                )
                self.assertEqual(res["fact_level"], "red")
                self.assertEqual(res["eff_level"], "black")
                self.assertEqual(res["target_speed"], "turbo")
                self.assertEqual(ha_client.speed_to_percents("turbo"), (90, 100))
                self.assertEqual(ha_client.percent_to_speed(90, extract_pct=100), "turbo")
                self.assertEqual(res["reason"], "predictive_boost")
            finally:
                store.close()


class SmokeLocalFoundationTest(unittest.TestCase):
    def test_sqlite_wal_crud_bounds_and_entity_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "prana_test.db"
            store = local_storage.StateStore(db_path)
            try:
                self.assertTrue(store.health_check())
                mode = store._get_conn().execute("PRAGMA journal_mode;").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")

                store.upsert_device_state(
                    "cabinet",
                    {
                        "device_name": "Кабинет",
                        "prana_ha_device_id": "ha-dev-prana-cab",
                        "prana_ha_device_name": "CABINET",
                        "sensor_ha_device_id": "ha-dev-air-bed",
                        "sensor_ha_device_name": "AirQuality Bedroom",
                        "entity_mapping": {"co2_sensor": "sensor.custom_co2"},
                        "auto_co2": True,
                        "is_on": True,
                        "speed": "medium",
                        "co2_ppm": 0.0,
                        "temperature": 0.0,
                    },
                )
                dev = store.get_device_state("cabinet")
                self.assertIsNotNone(dev)
                self.assertEqual(dev["co2_ppm"], 0.0)
                self.assertEqual(dev["temperature"], 0.0)
                self.assertEqual(dev["entity_mapping"]["co2_sensor"], "sensor.custom_co2")

                now = datetime.now(timezone.utc)
                store.append_telemetry_point(
                    "cabinet",
                    {"ts": (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"), "co2_ppm": 610.0, "is_on": True},
                )
                store.append_telemetry_point(
                    "cabinet",
                    {"ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "co2_ppm": 640.0, "is_on": True},
                )
                b_min, b_max = store.load_telemetry_bounds("cabinet")
                self.assertIsNotNone(b_min)
                self.assertIsNotNone(b_max)
                pts = store.load_recent_co2_points("cabinet", 60)
                self.assertEqual(len(pts), 2)

                prof = store.save_room_profile_from_device("cabinet", "Sleep", "Night profile")
                self.assertEqual(prof["profile_name"], "Sleep")
                applied = store.apply_room_profile("cabinet", prof["profile_id"])
                self.assertIsNotNone(applied)
            finally:
                store.close()

    def test_ha_client_catalog_mapping_override_and_commands(self) -> None:
        devs, ents, areas, states = _sample_ha_registries()
        gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
        with patch.object(gw, "fetch_registries", return_value=(devs, ents, areas)), patch.object(
            gw, "get_states", return_value=states
        ):
            cat = gw.list_available_devices()
            self.assertEqual(len(cat["prana_devices"]), 1)
            self.assertEqual(len(cat["co2_devices"]), 1)
            self.assertFalse(cat["prana_devices"][0]["needs_mapping"])
            self.assertGreaterEqual(len(cat["prana_devices"][0]["all_entities"]), 5)

            roles = gw.resolve_pair_entities(
                "ha-dev-prana-cab",
                "ha-dev-air-bed",
                catalog=cat,
                entity_mapping={"co2_sensor": "sensor.override_co2"},
            )
            self.assertEqual(roles["supply_fan"], "fan.cabinet_cabinet_supply_fan")
            self.assertEqual(roles["co2_sensor"], "sensor.override_co2")

        roles_default = gw.resolve_pair_entities("ha-dev-prana-cab", "ha-dev-air-bed", catalog=cat)
        tel = gw.read_pair_telemetry(roles_default, states_by_id={s["entity_id"]: s for s in states})
        self.assertTrue(tel["prana_available"])
        self.assertEqual(tel["speed"], "medium")
        self.assertEqual(tel["co2_ppm"], 620.0)

        calls: list[tuple[str, str, dict]] = []

        def fake_call(domain: str, service: str, data: dict):
            calls.append((domain, service, data))
            return True, {"status": 200, "resp": []}

        self.assertEqual(ha_client.percent_to_speed(20, extract_pct=30), "low")
        self.assertEqual(ha_client.percent_to_speed(50, extract_pct=60), "medium")
        self.assertEqual(ha_client.percent_to_speed(70, extract_pct=80), "high")

        with patch.object(gw, "call_service", side_effect=fake_call):
            ok, _ = gw.apply_prana_command(roles_default, is_on=True, speed="high", mini_heater=True, bound_active=True)
            self.assertTrue(ok)
            self.assertEqual(calls[0], ("switch", "turn_off", {"entity_id": "switch.cabinet_cabinet_bound"}))
            self.assertEqual(calls[1], ("fan", "turn_on", {"entity_id": "fan.cabinet_cabinet_supply_fan", "percentage": 70}))
            self.assertEqual(calls[2], ("fan", "turn_on", {"entity_id": "fan.cabinet_cabinet_extract_fan", "percentage": 80}))
            self.assertEqual(calls[3], ("switch", "turn_on", {"entity_id": "switch.cabinet_cabinet_heater"}))

            calls.clear()
            ok2, _ = gw.apply_prana_command(roles_default, is_on=True, speed="low", bound_active=False)
            self.assertTrue(ok2)
            self.assertEqual(calls[0], ("fan", "turn_on", {"entity_id": "fan.cabinet_cabinet_supply_fan", "percentage": 20}))
            self.assertEqual(calls[1], ("fan", "turn_on", {"entity_id": "fan.cabinet_cabinet_extract_fan", "percentage": 30}))


class SmokeLocalAutomationTest(unittest.TestCase):
    def test_predictive_ols_spike_smoothing_and_cron_cycle(self) -> None:
        devs, ents, areas, states = _sample_ha_registries()
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "auto.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                store.upsert_device_state(
                    "cabinet",
                    {
                        "device_name": "Кабинет",
                        "prana_ha_device_id": "ha-dev-prana-cab",
                        "sensor_ha_device_id": "ha-dev-air-bed",
                        "auto_co2": True,
                        "is_on": True,
                        "speed": "low",
                    },
                )
                store.upsert_rule(
                    "cabinet",
                    {
                        **local_storage.default_regulation_rule("cabinet", "Кабинет"),
                        "predictive_enabled": True,
                        "yellow_ppm": 700.0,
                        "red_ppm": 1300.0,
                        "min_points": 5,
                        "min_r2": 0.5,
                        "min_slope_ppm_h": 20.0,
                        "look_ahead_minutes": 60,
                    },
                )
                now = datetime.now(timezone.utc)
                for idx, val in enumerate([600.0, 620.0, 640.0, 660.0, 680.0]):
                    store.append_telemetry_point(
                        "cabinet",
                        {"ts": (now - timedelta(minutes=25 - idx * 5)).strftime("%Y-%m-%dT%H:%M:%SZ"), "co2_ppm": val},
                    )
                # Bump current CO2 in HA state to 700 (rising trend -> predicted > 700 -> yellow -> medium)
                mod_states = [dict(s) for s in states]
                for s in mod_states:
                    if s["entity_id"] == "sensor.airquality_bedroom_carbon_dioxide":
                        s["state"] = "700.0"
                    if s["entity_id"] == "fan.cabinet_cabinet_supply_fan":
                        s["attributes"] = {**s["attributes"], "percentage": 30}

                with patch.object(gw, "fetch_registries", return_value=(devs, ents, areas)), patch.object(
                    gw, "get_states", return_value=mod_states
                ), patch.object(gw, "call_service", return_value=(True, {"status": 200})):
                    res = automation.run_cron_cycle(store, gw)
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["processed"], 1)
                    self.assertEqual(res["changed"], 1)
                    updated = store.get_device_state("cabinet")
                    self.assertEqual(updated["speed"], "medium")
            finally:
                store.close()



    def test_telemetry_always_recorded_when_on_outside_window_or_manual(self) -> None:
        devs, ents, areas, states = _sample_ha_registries()
        gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "telem.db")
            try:
                store.upsert_device_state(
                    "cabinet",
                    {
                        "device_name": "Кабинет",
                        "prana_ha_device_id": "ha-dev-prana-cab",
                        "sensor_ha_device_id": "ha-dev-air-bed",
                        "auto_co2": False,
                        "is_on": True,
                        "speed": "medium",
                    },
                )
                # Set narrow 1-minute window in the past so current time is always out-of-window
                from datetime import datetime, timedelta, timezone
                now_loc = datetime.now(timezone.utc)
                past = now_loc - timedelta(hours=3)
                rule = store.get_or_default_rule("cabinet", device_name="Кабинет", ensure_row=True)
                rule["window_start"] = past.strftime("%H:%M")
                rule["window_end"] = (past + timedelta(minutes=5)).strftime("%H:%M")
                store.upsert_rule("cabinet", rule)

                with patch.object(gw, "fetch_registries", return_value=(devs, ents, areas)), patch.object(
                    gw, "get_states", return_value=states
                ):
                    res1 = automation.run_cron_cycle(store, gw)
                    self.assertTrue(res1["ok"])
                    pts1 = store.load_telemetry_range("cabinet", now_loc - timedelta(minutes=5), now_loc + timedelta(minutes=5))
                    self.assertEqual(len(pts1), 1)
                    self.assertEqual(pts1[0]["status"], "out_of_window_on")

                    # Switch to in-window (empty window) with auto_co2=False -> must record manual point
                    rule["window_start"] = ""
                    rule["window_end"] = ""
                    store.upsert_rule("cabinet", rule)
                    res2 = automation.run_cron_cycle(store, gw)
                    self.assertTrue(res2["ok"])
                    pts2 = store.load_telemetry_range("cabinet", now_loc - timedelta(minutes=5), now_loc + timedelta(minutes=5))
                    self.assertGreaterEqual(len(pts2), 1)
                    self.assertTrue(any(p["status"] == "manual" for p in pts2))

                    # Out-of-window & off -> still records telemetry when sensor present
                    off_states = [dict(s) for s in states]
                    for s in off_states:
                        if s["entity_id"] in ("fan.cabinet_cabinet_supply_fan", "fan.cabinet_cabinet_extract_fan"):
                            s["state"] = "off"
                    rule["window_start"] = past.strftime("%H:%M")
                    rule["window_end"] = (past + timedelta(minutes=5)).strftime("%H:%M")
                    store.upsert_rule("cabinet", rule)
                    store.upsert_device_state("cabinet", {"is_on": False, "auto_co2": True, "vacation_mode": False})
                    with patch.object(gw, "get_states", return_value=off_states):
                        res3 = automation.run_cron_cycle(store, gw)
                        self.assertTrue(res3["ok"])
                    pts3 = store.load_telemetry_range("cabinet", now_loc - timedelta(minutes=5), now_loc + timedelta(minutes=5))
                    self.assertTrue(any(p["status"] == "out_of_window_passive" for p in pts3))

                    # Vacation mode -> still records telemetry when sensor present
                    store.upsert_device_state("cabinet", {"vacation_mode": True})
                    with patch.object(gw, "get_states", return_value=off_states):
                        res4 = automation.run_cron_cycle(store, gw)
                        self.assertTrue(res4["ok"])
                    pts4 = store.load_telemetry_range("cabinet", now_loc - timedelta(minutes=5), now_loc + timedelta(minutes=5))
                    self.assertTrue(any(p["status"] == "vacation" for p in pts4))
            finally:
                store.close()


class SmokeLocalWebAndRunnerTest(unittest.TestCase):
    def test_pin_auth_settings_pair_and_api_routes(self) -> None:
        devs, ents, areas, states = _sample_ha_registries()
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "web.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                with patch.object(gw, "ping", return_value=True):
                    h_res = runner.dispatch_http_request(store, gw, "GET", "/health")
                    self.assertEqual(h_res["statusCode"], 200)
                    self.assertTrue(json.loads(h_res["body"])["db_ok"])

                import local_auth
                unauth = runner.dispatch_http_request(store, gw, "GET", "/settings", client_ip="192.168.1.50")
                self.assertEqual(unauth["statusCode"], 302)
                self.assertIn("/auth/authorize?", unauth["headers"]["Location"])
                auth_hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}

                with patch.object(gw, "fetch_registries", return_value=(devs, ents, areas)), patch.object(
                    gw, "get_states", return_value=states
                ):
                    save_res = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text=(
                            "action=save_pair&device_name=Cabinet"
                            "&prana_ha_device_id=ha-dev-prana-cab"
                            "&sensor_ha_device_id=ha-dev-air-bed"
                            "&map_co2_sensor=sensor.airquality_bedroom_carbon_dioxide"
                        ),
                    )
                    self.assertEqual(save_res["statusCode"], 303)
                    rooms = store.list_device_states()
                    self.assertEqual(len(rooms), 1)
                    self.assertEqual(rooms[0]["prana_ha_device_id"], "ha-dev-prana-cab")

                    tz_res = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text="action=save_timezone&tz_name=Europe%2FMoscow",
                    )
                    self.assertEqual(tz_res["statusCode"], 303)
                    self.assertEqual(store.get_tz_name(), "Europe/Moscow")

                    store.append_telemetry_point(
                        "cabinet",
                        {
                            "ts": "2026-12-18T12:00:00Z",
                            "device_name": "Cabinet",
                            "co2_ppm": 650.0,
                            "temperature_c": 22.5,
                            "humidity_pct": 45.0,
                            "target_speed": "low",
                            "applied_speed": "low",
                            "is_on": True,
                            "mini_heater": False,
                            "defrost": False,
                            "status": "ok",
                        },
                    )
                    for tab in ("control", "history", "weather", "profiles", "settings"):
                        t_res = runner.dispatch_http_request(
                            store, gw, "GET", "/settings", query_params={"tab": tab}, headers=auth_hdrs
                        )
                        self.assertEqual(t_res["statusCode"], 200)
                        self.assertNotIn('name="action" value="logout"', t_res["body"])
                        self.assertNotIn("#0f172a", t_res["body"])
                        if tab == "settings":
                            self.assertIn('class="backup-actions-row"', t_res["body"])
                            self.assertIn('Загрузить настройки', t_res["body"])
                            self.assertIn('Выгрузить настройки', t_res["body"])
                            self.assertIn('Скачать телеметрию', t_res["body"])
                            new_res = runner.dispatch_http_request(
                                store, gw, "GET", "/settings", query_params={"tab": "settings", "device_id": "__new__"}, headers=auth_hdrs
                            )
                            self.assertEqual(new_res["statusCode"], 200)
                            self.assertIn('id="pair_save_form"', new_res["body"])
                            self.assertIn('class="actions-row"', new_res["body"])
                            self.assertNotIn('name="device_name"', new_res["body"])
                            self.assertNotIn('value="ha-dev-prana-cab"', new_res["body"])
                        if tab == "params":
                            self.assertIn('<table class="ptbl">', t_res["body"])
                        if tab == "history":
                            self.assertIn("<svg ", t_res["body"])

                    with patch.object(gw, "call_service", return_value=(True, {"status": 200, "resp": []})):
                        cron_res = runner.dispatch_http_request(
                            store, gw, "POST", "/api/v1/cron/run", headers=auth_hdrs
                        )
                    self.assertEqual(cron_res["statusCode"], 200)
                    self.assertTrue(json.loads(cron_res["body"])["ok"])

                    with patch.object(gw, "call_service", return_value=(True, {"status": 200, "resp": []})) as mock_srv:
                        cmd_res = runner.dispatch_http_request(
                            store,
                            gw,
                            "POST",
                            "/settings",
                            headers=auth_hdrs,
                            body_text="action=control_cmd&device_id=cabinet&power_cmd=on",
                        )
                        self.assertEqual(cmd_res["statusCode"], 303)
                        self.assertIn("kind=ok", cmd_res["headers"]["Location"])
                        self.assertTrue(mock_srv.called)
                        self.assertTrue(store.get_device_state("cabinet")["is_on"])

                        spd_res = runner.dispatch_http_request(
                            store,
                            gw,
                            "POST",
                            "/settings",
                            headers=auth_hdrs,
                            body_text="action=control_cmd&device_id=cabinet&speed_cmd=high&program_cmd=heat",
                        )
                        self.assertEqual(spd_res["statusCode"], 303)
                        cab_after = store.get_device_state("cabinet")
                        self.assertEqual(cab_after["speed"], "high")
                        self.assertTrue(cab_after["mini_heater"])

                        vac_res = runner.dispatch_http_request(
                            store,
                            gw,
                            "POST",
                            "/settings",
                            headers=auth_hdrs,
                            body_text="action=control_modes&device_id=cabinet&mode_cmd=vac_on",
                        )
                        self.assertEqual(vac_res["statusCode"], 303)
                        cab_vac = store.get_device_state("cabinet")
                        self.assertTrue(cab_vac["vacation_mode"])
                        self.assertFalse(cab_vac["is_on"])

                    prm_res = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text="action=control_params&device_id=cabinet&win_start=22%3A00&win_end=08%3A00&yellow_ppm=750&red_ppm=1250&hysteresis_ppm=60",
                    )
                    self.assertEqual(prm_res["statusCode"], 303)
                    cab_rule = store.get_rule("cabinet")
                    self.assertEqual(cab_rule["window_start"], "22:00")
                    self.assertEqual(cab_rule["yellow_ppm"], 750.0)
                    self.assertEqual(cab_rule["predictive_enabled"], config.CO2_PREDICTIVE_ENABLED)

                    # Out-of-window telemetry point -> history auto-falls back to last24h and renders point
                    from datetime import datetime, timezone
                    out_ts = datetime.now(timezone.utc).replace(hour=13, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
                    store.append_telemetry_point("cabinet", {"ts": out_ts, "co2_ppm": 432.0, "is_on": False})
                    hist_auto = runner.dispatch_http_request(
                        store, gw, "GET", "/settings", query_params={"tab": "history", "device_id": "cabinet"}, headers=auth_hdrs
                    )
                    self.assertEqual(hist_auto["statusCode"], 200)
                    self.assertIn("Последние 24 часа", hist_auto["body"])
                    self.assertNotIn("/api/v1/report?download=1", hist_auto["body"])
                    self.assertIn("<svg", hist_auto["body"])
                    self.assertIn('r="3.5"', hist_auto["body"])

                    api_rooms = runner.dispatch_http_request(store, gw, "GET", "/api/v1/rooms", headers=auth_hdrs)
                    self.assertEqual(api_rooms["statusCode"], 200)
                    self.assertEqual(len(json.loads(api_rooms["body"])["rooms"]), 1)

                    # Control tab renders cycle_start / cycle_stop when window is set
                    ctrl_win = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "control", "device_id": "cabinet"}, headers=auth_hdrs)
                    self.assertEqual(ctrl_win["statusCode"], 200)
                    self.assertIn('name="mode_cmd"', ctrl_win["body"])
                    self.assertTrue('value="cycle_start"' in ctrl_win["body"] or 'value="cycle_stop"' in ctrl_win["body"])

                    params_res = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "params", "device_id": "cabinet"}, headers=auth_hdrs)
                    self.assertEqual(params_res["statusCode"], 200)
                    self.assertIn("Сохранить профиль", params_res["body"])
                    self.assertIn(f"/assets/app.css?v={config.ADDON_VERSION}", params_res["body"])
                    self.assertIn(f"/assets/app.js?v={config.ADDON_VERSION}", params_res["body"])
                    css_res = runner.dispatch_http_request(store, gw, "GET", "/assets/app.css")
                    self.assertEqual(css_res["statusCode"], 200)
                    js_res = runner.dispatch_http_request(store, gw, "GET", "/assets/app.js")
                    self.assertEqual(js_res["statusCode"], 200)

                    # Profiles tab renders Advanced block and toggles auto_co2 + predictive_enabled + zone speeds
                    prof_res = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "profiles", "device_id": "cabinet"}, headers=auth_hdrs)
                    self.assertEqual(prof_res["statusCode"], 200)
                    self.assertIn("Advanced: автоматика, предиктор и скорости по зонам", prof_res["body"])
                    self.assertIn('name="auto_co2"', prof_res["body"])
                    adv_on = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text="action=control_params&device_id=cabinet&black_ppm=1380&has_advanced=1&auto_co2=1&predictive_enabled=1&speed_green=quiet&speed_yellow=low&speed_red=medium&speed_black=turbo&window_minutes=45&look_ahead_minutes=30&min_r2=0.65&min_slope_ppm_h=60&min_hold_minutes=30&min_points=6",
                    )
                    self.assertEqual(adv_on["statusCode"], 303)
                    cab_adv = store.get_rule("cabinet")
                    self.assertTrue(cab_adv["auto_co2"])
                    self.assertTrue(cab_adv["predictive_enabled"])
                    self.assertFalse(cab_adv["ignore_negative_slope"])
                    self.assertEqual(cab_adv["speed_green"], "quiet")
                    self.assertEqual(cab_adv["black_ppm"], 1380.0)
                    self.assertEqual(cab_adv["speed_black"], "turbo")
                    self.assertEqual(cab_adv["window_minutes"], 45)
                    adv_off = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text="action=control_params&device_id=cabinet&has_advanced=1&ignore_negative_slope=1",
                    )
                    self.assertEqual(adv_off["statusCode"], 303)
                    cab_adv2 = store.get_rule("cabinet")
                    self.assertFalse(cab_adv2["auto_co2"])
                    self.assertFalse(store.get_device_state("cabinet")["auto_co2"])
                    self.assertFalse(cab_adv2["predictive_enabled"])
                    self.assertTrue(cab_adv2["ignore_negative_slope"])
                    saved_prof = store.save_room_profile_from_device("cabinet", "Manual Test")
                    self.assertFalse(saved_prof["auto_co2"])
                    store.upsert_device_state("cabinet", {"auto_co2": True})
                    applied_prof = store.apply_room_profile("cabinet", saved_prof["profile_id"])
                    self.assertIsNotNone(applied_prof)
                    self.assertFalse(store.get_device_state("cabinet")["auto_co2"])

                    # Save profile and modify rule -> profiles tab must render diff popup without TypeError
                    psave = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text="action=profile_save&device_id=cabinet&profile_name=%D0%9A%D0%B0%D0%B1%D0%B8%D0%BD%D0%B5%D1%82+%D0%B1%D0%B0%D0%B7%D0%B0",
                    )
                    self.assertEqual(psave["statusCode"], 303)
                    profs = store.list_profiles()
                    self.assertTrue(len(profs) >= 1)
                    papply = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text=f"action=control_apply_profile&device_id=cabinet&profile_id={profs[0]['profile_id']}",
                    )
                    self.assertEqual(papply["statusCode"], 303)
                    pmod = runner.dispatch_http_request(
                        store,
                        gw,
                        "POST",
                        "/settings",
                        headers=auth_hdrs,
                        body_text="action=control_params&device_id=cabinet&yellow_ppm=800",
                    )
                    self.assertEqual(pmod["statusCode"], 303)
                    prof_diff_res = runner.dispatch_http_request(
                        store, gw, "GET", "/settings", query_params={"tab": "profiles", "device_id": "cabinet"}, headers=auth_hdrs
                    )
                    self.assertEqual(prof_diff_res["statusCode"], 200)
                    self.assertIn("Настройки изменены вручную (1)", prof_diff_res["body"])
                    self.assertIn("profDiffPop", prof_diff_res["body"])
                    self.assertIn("yellow_ppm", prof_diff_res["body"])

                    unauth_logs = runner.dispatch_http_request(store, gw, "GET", "/api/v1/logs")
                    self.assertEqual(unauth_logs["statusCode"], 401)
                    api_logs = runner.dispatch_http_request(store, gw, "GET", "/api/v1/logs", query_params={"tail": "20"}, headers=auth_hdrs)
                    self.assertEqual(api_logs["statusCode"], 200)
                    self.assertTrue(json.loads(api_logs["body"])["ok"])
                    dl_logs = runner.dispatch_http_request(store, gw, "GET", "/api/v1/logs", query_params={"download": "1"}, headers=auth_hdrs)
                    self.assertEqual(dl_logs["statusCode"], 200)
                    self.assertIn("prana-yandex-bridge_local_", dl_logs["headers"]["Content-Disposition"])
                    self.assertIn("_logs.jsonl", dl_logs["headers"]["Content-Disposition"])

                    unauth_rep = runner.dispatch_http_request(store, gw, "GET", "/api/v1/report")
                    self.assertEqual(unauth_rep["statusCode"], 401)
                    rep_inline = runner.dispatch_http_request(store, gw, "GET", "/api/v1/report", headers=auth_hdrs)
                    self.assertEqual(rep_inline["statusCode"], 200)
                    self.assertEqual(rep_inline["headers"]["Content-Type"], "text/plain; charset=utf-8")
                    self.assertIn("inline; filename=\"prana-yandex-bridge_local_", rep_inline["headers"]["Content-Disposition"])
                    self.assertIn("_telemetry.md\"", rep_inline["headers"]["Content-Disposition"])
                    body_md = rep_inline["body"]
                    self.assertIn("## 1. Сводка метрик", body_md)
                    self.assertIn("## 2. Настройки и параметры пар", body_md)
                    self.assertIn("## 3. Журнал событий", body_md)
                    self.assertIn("## 4. Телеметрия", body_md)
                    self.assertLess(body_md.index("## 1. Сводка метрик"), body_md.index("## 4. Телеметрия"))
                    self.assertNotIn("уставк", body_md.lower())

                    rep_dl = runner.dispatch_http_request(store, gw, "GET", "/api/v1/report", query_params={"download": "1"}, headers=auth_hdrs)
                    self.assertEqual(rep_dl["statusCode"], 200)
                    self.assertEqual(rep_dl["headers"]["Content-Type"], "text/markdown; charset=utf-8")
                    self.assertIn("attachment; filename=\"prana-yandex-bridge_local_", rep_dl["headers"]["Content-Disposition"])

                ico_res = runner.dispatch_http_request(store, gw, "GET", "/favicon.ico")
                self.assertIn(ico_res["statusCode"], (200, 404))
                if ico_res["statusCode"] == 200:
                    self.assertTrue(base64.b64decode(ico_res["body"]).startswith(b"\x00\x00\x01\x00"))
                man_res = runner.dispatch_http_request(store, gw, "GET", "/manifest.json")
                self.assertEqual(man_res["statusCode"], 200)
                self.assertEqual(json.loads(man_res["body"])["name"], "Prana Local")
            finally:
                store.close()

    def test_ingress_prefix_and_ha_addon_files(self) -> None:
        repo_yml = (ROOT_DIR / "repository.yaml").read_text(encoding="utf-8")
        self.assertIn("name:", repo_yml)
        cfg_yml = (ADDON_DIR / "config.yaml").read_text(encoding="utf-8")
        self.assertNotIn("image:", cfg_yml)
        df = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("tzdata", df)
        self.assertIn("COPY src/ /app/src/", df)
        self.assertIn("run.sh", df)
        rsh = (ADDON_DIR / "run.sh").read_text(encoding="utf-8")
        self.assertIn("/data/options.json", rsh)
        self.assertIn("/app/src/runner.py", rsh)

        # Sanitization rejects unsafe X-Ingress-Path values
        self.assertEqual(utils.extract_ingress_path({"X-Ingress-Path": "https://evil.com"}), "")
        self.assertEqual(utils.extract_ingress_path({"X-Ingress-Path": "/api/../etc"}), "")
        self.assertEqual(utils.extract_ingress_path({"x-ingress-path": "/api/hassio_ingress/tok123/"}), "/api/hassio_ingress/tok123")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "ing.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            ing_hdrs = {"X-Ingress-Path": "/api/hassio_ingress/tok123"}
            try:
                root_res = runner.dispatch_http_request(store, gw, "GET", "/", headers=ing_hdrs)
                self.assertEqual(root_res["statusCode"], 302)
                self.assertEqual(root_res["headers"]["Location"], "/api/hassio_ingress/tok123/settings")

                man_res = runner.dispatch_http_request(store, gw, "GET", "/manifest.json", headers=ing_hdrs)
                self.assertEqual(man_res["statusCode"], 200)
                man_data = json.loads(man_res["body"])
                self.assertEqual(man_data["start_url"], "/api/hassio_ingress/tok123/settings?tab=control")
                self.assertEqual(man_data["icons"][0]["src"], "/api/hassio_ingress/tok123/prana-192.png")

                unauth_res = runner.dispatch_http_request(store, gw, "GET", "/settings", headers=ing_hdrs, client_ip="172.30.32.2")
                self.assertEqual(unauth_res["statusCode"], 200)
                self.assertIn('href="/api/hassio_ingress/tok123/favicon.ico"', unauth_res["body"])

                auth_ing_hdrs = {**ing_hdrs, "Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}

                ctrl_res = runner.dispatch_http_request(
                    store, gw, "GET", "/settings", query_params={"tab": "control"}, headers=ing_hdrs, client_ip="172.30.32.2"
                )
                self.assertEqual(ctrl_res["statusCode"], 200)
                self.assertIn('href="/api/hassio_ingress/tok123/settings?tab=settings"', ctrl_res["body"])
                self.assertIn('src="/api/hassio_ingress/tok123/prana-192.png"', ctrl_res["body"])
                self.assertIn('href="/api/hassio_ingress/tok123/manifest.json"', ctrl_res["body"])
                self.assertIn(f'href="/api/hassio_ingress/tok123/assets/app.css?v={config.ADDON_VERSION}"', ctrl_res["body"])
                self.assertIn(f'src="/api/hassio_ingress/tok123/assets/app.js?v={config.ADDON_VERSION}"', ctrl_res["body"])

                tz_res = runner.dispatch_http_request(
                    store,
                    gw,
                    "POST",
                    "/settings",
                    headers=auth_ing_hdrs,
                    body_text="action=save_timezone&tz_name=Europe%2FMoscow",
                )
                self.assertEqual(tz_res["statusCode"], 303)
                self.assertTrue(tz_res["headers"]["Location"].startswith("/api/hassio_ingress/tok123/settings?"))

                set_ing = runner.dispatch_http_request(
                    store, gw, "GET", "/settings", query_params={"tab": "settings"}, headers=auth_ing_hdrs
                )
                self.assertEqual(set_ing["statusCode"], 200)
                self.assertNotIn('target="_blank"', set_ing["body"])
                self.assertIn('href="/api/hassio_ingress/tok123/api/v1/report?download=1"', set_ing["body"])

                self.assertEqual(config.TELEMETRY_TTL_DAYS, 7)
                now_utc = datetime.now(timezone.utc)
                import settings_ui
                ivs = settings_ui._build_available_intervals(now_utc - timedelta(days=15), now_utc, "22:00", "10:00", config.resolve_timezone("Europe/Podgorica"))
                self.assertEqual(len(ivs), 8)
                self.assertEqual(ivs[0]["key"], "last24h")
                self.assertEqual(ivs[0]["label"], "Последние 24 часа")
            finally:
                store.close()




class SmokeStage2StorageMigrationBackupTest(unittest.TestCase):
    def test_sqlite_migration_v0_to_v1_backup_and_idempotency(self) -> None:
        import sqlite3
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / 'legacy_prana.db'
            conn = sqlite3.connect(str(db_path))
            conn.execute('CREATE TABLE local_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)')
            conn.execute('CREATE TABLE prana_device_states (device_id TEXT PRIMARY KEY, device_name TEXT, prana_ha_device_id TEXT, prana_ha_device_name TEXT, sensor_ha_device_id TEXT, sensor_ha_device_name TEXT, auto_co2 INTEGER, vacation_mode INTEGER, mini_heater INTEGER, is_on INTEGER, speed TEXT, co2_ppm REAL, co2_level TEXT, temperature REAL, humidity REAL, last_command_at TEXT, updated_at TEXT)')
            conn.execute('CREATE TABLE prana_co2_regulation_rules (device_id TEXT PRIMARY KEY, device_name TEXT, yellow_ppm REAL, red_ppm REAL, updated_at TEXT)')
            conn.execute('CREATE TABLE prana_room_profiles (profile_id TEXT PRIMARY KEY, profile_name TEXT, yellow_ppm REAL, red_ppm REAL, updated_at TEXT)')
            conn.execute("INSERT INTO prana_device_states(device_id, device_name, is_on, speed, updated_at) VALUES ('cab', 'Кабинет', 1, 'medium', '2026-12-19T00:00:00Z')")
            conn.execute('PRAGMA user_version = 0')
            conn.commit()
            conn.close()
            store = local_storage.StateStore(db_path)
            try:
                self.assertEqual(store.get_schema_version(), local_storage.SCHEMA_VERSION)
                baks = list((Path(tmpdir) / 'backups').glob('legacy_prana_pre_v*_from_v0_*.db'))
                self.assertEqual(len(baks), 1)
                dev = store.get_device_state('cab')
                self.assertIsNotNone(dev)
                self.assertEqual(dev['speed'], 'medium')
                cols = {r[1] for r in store._get_conn().execute('PRAGMA table_info(prana_device_states)').fetchall()}
                self.assertIn('defrost', cols)
                self.assertIn('entity_mapping_json', cols)
            finally:
                store.close()
            reopened = local_storage.StateStore(db_path)
            try:
                self.assertEqual(reopened.get_schema_version(), local_storage.SCHEMA_VERSION)
                self.assertEqual(len(list((Path(tmpdir) / 'backups').glob('legacy_prana_pre_v*_from_v0_*.db'))), 1)
            finally:
                reopened.close()
            fresh = local_storage.StateStore(Path(tmpdir) / 'fresh_prana.db')
            try:
                self.assertEqual(fresh.get_schema_version(), local_storage.SCHEMA_VERSION)
                self.assertEqual(list((Path(tmpdir) / 'backups').glob('fresh_prana_pre_v*.db')), [])
            finally:
                fresh.close()

    def test_settings_and_profiles_backup_restore_and_api_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / 'backup_prana.db')
            try:
                store.set_setting('tz_name', 'Europe/Podgorica')
                store.upsert_device_state('cab', {'device_id': 'cab', 'device_name': 'Кабинет', 'is_on': True, 'speed': 'low'})
                store.upsert_rule('cab', local_storage.default_regulation_rule('cab', 'Кабинет'))
                store.upsert_profile('prof_day', {'profile_id': 'prof_day', 'profile_name': 'День', 'yellow_ppm': 700.0})
                store.append_telemetry_point('cab', {'ts': '2026-12-22T10:00:00Z', 'co2_ppm': 650.0, 'is_on': True})
                store.append_telemetry_point('orphan_dev', {'ts': '2026-12-22T10:00:00Z', 'co2_ppm': 900.0, 'is_on': False})
                store.upsert_lookahead_state('orphan_dev', {'last_target_speed': 'high'})
                from local_auth import create_session_token
                hdrs = {'Cookie': f'{config.SETTINGS_COOKIE_NAME}={create_session_token()}'}
                gw = ha_client.DeviceGateway('http://localhost:8123', 'test-token')
                r_set = runner.dispatch_http_request(store, gw, 'GET', '/api/v1/settings/backup', query_params={'download': '1'}, headers=hdrs)
                self.assertEqual(r_set['statusCode'], 200)
                self.assertEqual(json.loads(r_set['body'])['schema'], 'prana-settings-v1')
                r_prof = runner.dispatch_http_request(store, gw, 'GET', '/api/v1/profiles/backup', query_params={'download': '1'}, headers=hdrs)
                self.assertEqual(r_prof['statusCode'], 200)
                self.assertEqual(json.loads(r_prof['body'])['schema'], 'prana-profiles-v1')
                self.assertEqual(store.restore_room_profiles(r_prof['body']), 1)
                self.assertEqual(len(store.list_profiles()), 2)

                store.set_setting('tz_name', 'UTC')
                cnts = store.import_all_settings_backup(r_set['body'])
                self.assertEqual(cnts['devices'], 1)
                self.assertEqual(cnts['profiles'], 1)
                self.assertEqual(store.get_setting('tz_name'), 'Europe/Podgorica')
                self.assertEqual(len(store.list_profiles()), 1)
                t0 = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
                t1 = datetime(2026, 12, 22, 23, 59, tzinfo=timezone.utc)
                self.assertEqual(len(store.load_telemetry_range('orphan_dev', t0, t1)), 0)
                self.assertIsNone(store.get_lookahead_state('orphan_dev'))
                self.assertEqual(len(store.load_telemetry_range('cab', t0, t1)), 1)
            finally:
                store.close()

import urllib.parse


class SmokeStage3UiAssetsValidatorTest(unittest.TestCase):
    def test_onboarding_profile_mgmt_and_validator(self) -> None:
        from validator import validate_room_settings
        import local_auth
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "stage3.db")
            devices, entities, areas, states = _sample_ha_registries()

            class _Gw:
                def list_available_devices(self):
                    return {"prana_devices": [{"ha_device_id": "ha-dev-prana-cab", "name": "CABINET", "area_name": "Cabinet"}], "co2_devices": [{"ha_device_id": "ha-dev-air-bed", "name": "AirQuality Bedroom"}], "areas": areas}
                def resolve_pair_entities(self, *_a, **_kw):
                    return {}
                def get_state(self, eid):
                    return next((s for s in states if s["entity_id"] == eid), None)

            gw = _Gw()
            tok = local_auth.create_session_token()
            hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={tok}"}

            # 1. Onboarding modal when empty -> dismiss -> help=1 reopens
            r_empty = runner.dispatch_http_request(store, gw, "GET", "/settings", headers=hdrs)
            self.assertEqual(r_empty["statusCode"], 200)
            self.assertIn("Быстрый старт", r_empty["body"])
            r_dis = runner.dispatch_http_request(store, gw, "POST", "/settings", query_params={"tab": "settings"}, headers=hdrs, body_text="action=dismiss_onboarding")
            self.assertEqual(r_dis["statusCode"], 303)
            r_after = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings"}, headers=hdrs)
            self.assertNotIn("Быстрый старт", r_after["body"])
            r_help = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings", "help": "1"}, headers=hdrs)
            self.assertIn("Быстрый старт", r_help["body"])

            # 2. Validator: invalid thresholds fail, valid pass
            store.upsert_device_state("cab", {
                "device_name": "Кабинет",
                "entity_mapping": {"supply_fan": "fan.cabinet_cabinet_supply_fan", "co2_sensor": "sensor.airquality_bedroom_carbon_dioxide"},
                "auto_co2": True,
            })
            store.upsert_rule("cab", {**local_storage.default_regulation_rule("cab", "Кабинет"), "yellow_ppm": 900.0, "red_ppm": 800.0, "black_ppm": 1000.0})
            v_bad = validate_room_settings(store, gw, "cab")
            self.assertFalse(v_bad["ok"])
            self.assertTrue(any("порогов" in e for e in v_bad["errors"]))

            store.upsert_rule("cab", {**local_storage.default_regulation_rule("cab", "Кабинет"), "yellow_ppm": 700.0, "red_ppm": 1200.0, "black_ppm": 1350.0})
            v_ok = validate_room_settings(store, gw, "cab")
            self.assertTrue(v_ok["ok"])

            r_val = runner.dispatch_http_request(store, gw, "POST", "/settings", query_params={"tab": "settings"}, headers=hdrs, body_text="action=validate_room&device_id=cab")
            self.assertEqual(r_val["statusCode"], 200)
            self.assertIn("Диагностика пройдена успешно", r_val["body"])

            # 3. Profile rename, update_desc, restore_profiles
            store.save_room_profile_from_device("cab", "Базовый", description="Старое", profile_id="p_base")
            runner.dispatch_http_request(store, gw, "POST", "/settings", headers=hdrs, body_text="action=profile_rename&device_id=cab&profile_id=p_base&new_profile_name=%D0%9D%D0%BE%D0%B2%D1%8B%D0%B9")
            self.assertEqual(store.get_profile("p_base")["profile_name"], "Новый")
            runner.dispatch_http_request(store, gw, "POST", "/settings", headers=hdrs, body_text="action=profile_update_desc&device_id=cab&profile_id=p_base&new_profile_description=%D0%9D%D0%BE%D0%B2%D0%BE%D0%B5")
            self.assertEqual(store.get_profile("p_base")["description"], "Новое")
            bkp_prof = store.export_room_profiles_backup()
            runner.dispatch_http_request(store, gw, "POST", "/settings", headers=hdrs, body_text=f"action=restore_profiles&device_id=cab&profiles_backup_text={urllib.parse.quote(bkp_prof)}")
            self.assertEqual(len(store.list_profiles()), 2)

            # 4. File-picker backup restore UI & JS (no textarea)
            r_sett_ui = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings"}, headers=hdrs)
            self.assertIn("settings-restore-input", r_sett_ui["body"])
            self.assertIn("submitAllSettingsRestore", r_sett_ui["body"])
            self.assertNotIn("settings_bkp_txt", r_sett_ui["body"])
            r_prof_ui = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "profiles", "device_id": "cab"}, headers=hdrs)
            self.assertIn("profile-restore-input", r_prof_ui["body"])
            self.assertIn("submitProfileRestore", r_prof_ui["body"])
            self.assertNotIn("restore_prof_txt", r_prof_ui["body"])
            r_js_bkp = runner.dispatch_http_request(store, gw, "GET", "/assets/app.js", headers=hdrs)
            js_bkp_txt = base64.b64decode(r_js_bkp["body"]).decode("utf-8") if r_js_bkp.get("isBase64Encoded") else str(r_js_bkp["body"])
            self.assertIn("submitAllSettingsRestore", js_bkp_txt)
            self.assertIn("submitProfileRestore", js_bkp_txt)
            store.close()



class SmokeStage4AutomationPinTest(unittest.TestCase):
    def test_pin_disabled_schema_v2_and_pending_window_off(self) -> None:
        import sqlite3
        import local_auth
        from storage_schema import SCHEMA_VERSION

        self.assertEqual(SCHEMA_VERSION, 6)

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Test v1 -> v2 migration adds pending_window_off & device_unavailable_since
            v1_db = Path(tmpdir) / "v1_prana.db"
            conn = sqlite3.connect(str(v1_db))
            conn.executescript(
                '''
                CREATE TABLE local_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
                CREATE TABLE prana_device_states (device_id TEXT PRIMARY KEY, device_name TEXT, updated_at TEXT);
                CREATE TABLE prana_telemetry_points (device_id TEXT NOT NULL, ts TEXT NOT NULL, expires_at TEXT, PRIMARY KEY (device_id, ts));
                CREATE TABLE prana_co2_regulation_rules (device_id TEXT PRIMARY KEY, device_name TEXT, updated_at TEXT);
                CREATE TABLE prana_co2_lookahead_state (
                    device_id TEXT PRIMARY KEY,
                    hold_until TEXT,
                    window_reset_at TEXT,
                    last_predictive_at TEXT,
                    last_slope_ppm_h REAL,
                    last_r2 REAL,
                    last_predicted_co2 REAL,
                    last_eff_co2 REAL,
                    last_target_speed TEXT,
                    window_override_mode TEXT,
                    window_override_until TEXT,
                    updated_at TEXT
                );
                CREATE TABLE prana_room_profiles (profile_id TEXT PRIMARY KEY, profile_name TEXT, updated_at TEXT);
                PRAGMA user_version = 1;
                '''
            )
            conn.commit()
            conn.close()

            mig = local_storage.StateStore(str(v1_db))
            try:
                self.assertEqual(mig.get_schema_version(), 6)
                cols = {r[1] for r in mig._get_conn().execute("PRAGMA table_info(prana_co2_lookahead_state)").fetchall()}
                self.assertIn("pending_window_off", cols)
                self.assertIn("device_unavailable_since", cols)
            finally:
                mig.close()

            # 2. Test out-of-window pending_window_off on device outage and recovery
            store = local_storage.StateStore(Path(tmpdir) / "auto_s4.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                store.upsert_device_state(
                    "cab",
                    {
                        "device_name": "Кабинет",
                        "is_on": True,
                        "speed": "low",
                        "auto_co2": True,
                        "entity_mapping": {
                            "supply_fan": "fan.cab_supply",
                            "extract_fan": "fan.cab_extract",
                            "co2_sensor": "sensor.cab_co2",
                        },
                    },
                )
                store.upsert_rule(
                    "cab",
                    {
                        **local_storage.default_regulation_rule("cab", "Кабинет"),
                        "window_start": "22:00",
                        "window_end": "10:00",
                        "min_hold_minutes": 30,
                    },
                )
                dev_row = store.get_device_state("cab")
                tz = config.resolve_timezone("Europe/Podgorica")
                now_utc = datetime(2026, 12, 22, 9, 5, 0, tzinfo=timezone.utc)  # 10:05 local (close_grace)
                now_local = now_utc.astimezone(tz)

                # Device unavailable during window close grace -> deferred
                unavail_states = {
                    "fan.cab_supply": {"entity_id": "fan.cab_supply", "state": "unavailable", "attributes": {}},
                    "fan.cab_extract": {"entity_id": "fan.cab_extract", "state": "unavailable", "attributes": {}},
                    "sensor.cab_co2": {"entity_id": "sensor.cab_co2", "state": "650.0", "attributes": {}},
                }
                with patch.object(gw, "call_service") as mock_call:
                    automation._process_cron_device(store, gw, dev_row, now_local, now_utc, unavail_states, None)
                    mock_call.assert_not_called()

                lh1 = store.get_lookahead_state("cab")
                self.assertTrue(lh1["pending_window_off"])
                self.assertIsNotNone(lh1["device_unavailable_since"])

                # Device recovers 40 min later (even outside close_grace) -> immediate forced OFF
                avail_states = {
                    "fan.cab_supply": {"entity_id": "fan.cab_supply", "state": "on", "attributes": {"percentage": 20}},
                    "fan.cab_extract": {"entity_id": "fan.cab_extract", "state": "on", "attributes": {"percentage": 30}},
                    "sensor.cab_co2": {"entity_id": "sensor.cab_co2", "state": "640.0", "attributes": {}},
                }
                with patch.object(gw, "call_service", return_value=(True, {"status": 200, "elapsed_ms": 5.0})) as mock_call2:
                    automation._process_cron_device(
                        store, gw, store.get_device_state("cab"),
                        now_local + timedelta(minutes=40), now_utc + timedelta(minutes=40),
                        avail_states, None,
                    )
                    self.assertGreaterEqual(mock_call2.call_count, 1)

                lh2 = store.get_lookahead_state("cab")
                self.assertFalse(lh2["pending_window_off"])
                self.assertIsNone(lh2["device_unavailable_since"])
            finally:
                store.close()

    def test_profile_delete_clears_rule_ref_and_rename_checks_uniqueness(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "prof_ref.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                store.upsert_device_state("bed", {"device_name": "Спальня", "is_on": True})
                p_night = store.save_room_profile_from_device("bed", "Ночь", profile_id="p_night")
                self.assertIn("CO₂:", p_night["description"])
                self.assertIn("Скорости:", p_night["description"])
                p_day = store.save_room_profile_from_device("bed", "День", description="Ручное описание", profile_id="p_day")
                self.assertEqual(p_day["description"], "Ручное описание")
                store.apply_room_profile("bed", "p_night")
                self.assertEqual(store.get_rule("bed")["profile_id"], "p_night")
                self.assertEqual(store.list_profile_usage("p_night"), ["Спальня"])

                # Duplicate rename blocked (case-insensitive)
                auth_hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}
                r_dup = runner.dispatch_http_request(
                    store, gw, "POST", "/settings",
                    headers=auth_hdrs,
                    body_text="action=profile_rename&device_id=bed&profile_id=p_night&new_profile_name=%D0%B4%D0%B5%D0%BD%D1%8C",
                )
                self.assertEqual(r_dup["statusCode"], 303)
                self.assertIn("kind=err", r_dup["headers"]["Location"])
                self.assertEqual(store.get_profile("p_night")["profile_name"], "Ночь")

                # Delete active profile clears rule.profile_id and reports detached room
                r_ui = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "profiles", "device_id": "bed"}, headers=auth_hdrs)
                self.assertIn("Используется: Спальня", r_ui["body"])

                r_del = runner.dispatch_http_request(
                    store, gw, "POST", "/settings",
                    headers=auth_hdrs,
                    body_text="action=delete_room_profile&device_id=bed&profile_id=p_night",
                )
                self.assertEqual(r_del["statusCode"], 303)
                self.assertIn("%D0%A1%D0%BF%D0%B0%D0%BB%D1%8C%D0%BD%D1%8F", r_del["headers"]["Location"])
                self.assertIsNone(store.get_profile("p_night"))
                self.assertEqual(store.get_rule("bed")["profile_id"], "")
            finally:
                store.close()



    def test_log_rotation_and_debug_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir) / "logs"
            with patch.object(local_storage, "LOCAL_LOG_DIR", log_dir), \
                 patch.object(local_storage, "DEBUG_MODE", False), \
                 patch.object(local_storage, "_DEFAULT_LOG_MAX_BYTES", 120):
                local_storage.append_log("dbg_skip", {"k": 1}, level="debug")
                self.assertFalse((log_dir / "prana.jsonl").exists())
                local_storage.append_log("evt_one", {"msg": "a" * 80})
                local_storage.append_log("evt_two", {"msg": "b" * 80})
                self.assertTrue((log_dir / "prana.jsonl").exists())
                self.assertTrue((log_dir / "prana.jsonl.1").exists())

    def test_v219_asset_version_fallback_and_no_cache_headers(self) -> None:
        df = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY config.yaml /app/config.yaml", df)
        with patch.object(Path, "read_text", side_effect=OSError("missing config.yaml")):
            v = config._load_addon_version()
        self.assertTrue(v.startswith("h-"), f"Unexpected fallback version: {v}")
        self.assertNotEqual(v, "dev")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "assets_hdr.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                r_js = runner.dispatch_http_request(store, gw, "GET", "/assets/app.js")
                r_css = runner.dispatch_http_request(store, gw, "GET", "/assets/app.css")
                self.assertEqual(r_js["statusCode"], 200)
                self.assertEqual(r_css["statusCode"], 200)
                self.assertEqual(r_js["headers"].get("Cache-Control"), "no-cache")
                self.assertEqual(r_css["headers"].get("Cache-Control"), "no-cache")
            finally:
                store.close()



    def test_v220_html_js_cross_check_and_cron_refresh(self) -> None:
        import re as _re
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            store = local_storage.StateStore(Path(tmp) / "test_v220.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            gw.list_available_devices = lambda: {"ha_loaded": True, "pranas": [], "sensors": [], "areas": []}
            store.upsert_device_state("cab", {
                "device_name": "Cabinet",
                "prana_ha_device_id": "ha_p_cab",
                "prana_ha_device_name": "Prana Cabinet",
                "sensor_ha_device_id": "ha_s_cab",
                "sensor_ha_device_name": "CO2 Cabinet",
            })
            store.upsert_rule("cab", local_storage.default_regulation_rule("cab", "Cabinet"))

            pages: dict[str, str] = {}
            for tab in ("control", "history", "profiles", "settings"):
                res = runner.dispatch_http_request(
                    store,
                    gw,
                    "GET",
                    "/settings",
                    query_params={"tab": tab, "device_id": "cab"},
                    headers={"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"},
                    cron_status={"last_cron_at": "2026-12-22T14:00:00Z", "last_cron_ok": True},
                )
                self.assertEqual(res["statusCode"], 200)
                pages[tab] = res["body"]

        self.assertIn('data-active-tab="control"', pages["control"])
        self.assertIn('data-active-tab="history"', pages["history"])
        self.assertIn('data-last-cron-at="2026-12-22T14:00:00Z"', pages["control"])
        self.assertIn('data-cron-interval="', pages["history"])

        src_dir = Path(__file__).resolve().parents[1] / "prana_local_bridge" / "src"
        js_txt = (src_dir / "assets" / "app.js").read_text(encoding="utf-8")
        js_funcs = set(_re.findall(r"(?m)^(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", js_txt))

        all_html = "\n".join(pages.values())
        dom_methods = {"if", "return", "function", "document", "getElementById", "Boolean", "String", "submit", "click", "focus", "select", "confirm", "alert"}
        called_funcs: set[str] = set()
        for attr in ("onclick", "onchange", "onsubmit"):
            for m in _re.finditer(rf'{attr}="([^"]*)"', all_html):
                for fm in _re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(", m.group(1)):
                    fn = fm.group(1)
                    if fn not in dom_methods:
                        called_funcs.add(fn)
        self.assertEqual(sorted(called_funcs - js_funcs), [], f"Missing JS handlers: {sorted(called_funcs - js_funcs)}")


    def test_v222_ha_auth_ingress_oauth_and_report_moved(self) -> None:
        from urllib.parse import parse_qs, urlparse
        with tempfile.TemporaryDirectory() as tmp:
            store = local_storage.StateStore(Path(tmp) / "test_v222.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                # 1. External IP without cookie -> 302 to HA /auth/authorize
                r_ext = runner.dispatch_http_request(
                    store, gw, "GET", "/settings",
                    query_params={"tab": "control"},
                    headers={"Host": "prana.example.com", "X-Forwarded-Proto": "https"},
                    client_ip="192.168.1.50",
                )
                self.assertEqual(r_ext["statusCode"], 302)
                loc = r_ext["headers"]["Location"]
                qs = parse_qs(urlparse(loc).query)
                self.assertEqual(qs["client_id"][0], "https://prana.example.com/")
                self.assertEqual(qs["redirect_uri"][0], "https://prana.example.com/auth/callback")
                state = qs["state"][0]

                # 2. Spoofed Ingress from external IP -> blocked
                r_spoof = runner.dispatch_http_request(
                    store, gw, "GET", "/api/v1/rooms",
                    headers={"X-Ingress-Path": "/api/hassio_ingress/fake", "X-Remote-User-Id": "admin"},
                    client_ip="192.168.1.50",
                )
                self.assertEqual(r_spoof["statusCode"], 401)

                # 3. Trusted Ingress IP (172.30.32.2) -> allowed
                r_ing = runner.dispatch_http_request(
                    store, gw, "GET", "/api/v1/rooms",
                    headers={"X-Ingress-Path": "/api/hassio_ingress/tok123", "X-Remote-User-Id": "u1"},
                    client_ip="172.30.32.2",
                )
                self.assertEqual(r_ing["statusCode"], 200)

                # 4. OAuth callback sets HttpOnly cookie
                with patch("runner.exchange_ha_auth_code", return_value=True) as ex_mock:
                    r_cb = runner.dispatch_http_request(
                        store, gw, "GET", "/auth/callback",
                        query_params={"code": "ha_code_456", "state": state},
                        headers={"Host": "prana.example.com", "X-Forwarded-Proto": "https"},
                        client_ip="192.168.1.50",
                    )
                    self.assertEqual(r_cb["statusCode"], 302)
                    self.assertEqual(r_cb["headers"]["Location"], "/settings?tab=control")
                    self.assertIn("HttpOnly", r_cb["headers"]["Set-Cookie"])
                    ex_mock.assert_called_once()

                css_txt = (ADDON_DIR / "src" / "assets" / "app.css").read_text(encoding="utf-8")
                self.assertIn("@media (max-width: 768px)", css_txt)
            finally:
                store.close()



    def test_v223_season_and_weather_automation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = local_storage.StateStore(Path(tmp) / "test_v223.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            auth_hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}
            try:
                fake_states = {
                    "fan.cab_supply": {"entity_id": "fan.cab_supply", "state": "on", "attributes": {"percentage": 20}},
                    "fan.cab_extract": {"entity_id": "fan.cab_extract", "state": "on", "attributes": {"percentage": 30}},
                    "switch.cab_heater": {"entity_id": "switch.cab_heater", "state": "off"},
                    "switch.cab_winter": {"entity_id": "switch.cab_winter", "state": "off"},
                    "switch.cab_bound": {"entity_id": "switch.cab_bound", "state": "off"},
                    "sensor.cab_co2": {"entity_id": "sensor.cab_co2", "state": "850"},
                    "sensor.cab_temp": {"entity_id": "sensor.cab_temp", "state": "22.5"},
                    "sensor.outdoor_aqara": {
                        "entity_id": "sensor.outdoor_aqara",
                        "state": "3.0",
                        "attributes": {"device_class": "temperature", "friendly_name": "Aqara Outdoor"},
                    },
                    "weather.forecast_home": {
                        "entity_id": "weather.forecast_home",
                        "state": "partlycloudy",
                        "attributes": {"temperature": 3.5, "humidity": 65, "pressure": 1012, "wind_speed": 4.2, "friendly_name": "Home Weather"},
                    },
                }
                gw.get_states = lambda: list(fake_states.values())
                gw.list_available_devices = lambda: {
                    "prana_devices": [],
                    "co2_devices": [],
                    "areas": [],
                    "weather_entities": [
                        {"entity_id": "weather.forecast_home", "name": "Home Weather", "state": "partlycloudy", "temperature": 3.5, "humidity": 65, "pressure": 1012, "pressure_unit": "гПа", "wind_speed": 4.2, "wind_speed_unit": "м/с"}
                    ],
                    "temperature_sensors": [
                        {"entity_id": "sensor.outdoor_aqara", "name": "Aqara Outdoor", "state": "3.0", "temperature": 3.0}
                    ],
                }
                calls: list[tuple[str, str, dict]] = []
                def _fake_call(domain: str, service: str, payload: dict):
                    calls.append((domain, service, dict(payload)))
                    eid = payload.get("entity_id", "")
                    if domain == "switch" and eid in fake_states:
                        fake_states[eid]["state"] = "on" if service == "turn_on" else "off"
                    elif domain == "fan" and eid in fake_states and service == "turn_on" and "percentage" in payload:
                        fake_states[eid]["attributes"]["percentage"] = payload["percentage"]
                    return True, {"status": 200, "elapsed_ms": 5.0}
                gw.call_service = _fake_call

                store.upsert_device_state("cab", {
                    "device_name": "Кабинет",
                    "is_on": True,
                    "speed": "low",
                    "mini_heater": False,
                    "auto_co2": True,
                    "entity_mapping": {
                        "supply_fan": "fan.cab_supply",
                        "extract_fan": "fan.cab_extract",
                        "heater_switch": "switch.cab_heater",
                        "winter_switch": "switch.cab_winter",
                        "bound_switch": "switch.cab_bound",
                        "co2_sensor": "sensor.cab_co2",
                        "temperature_sensor": "sensor.cab_temp",
                    },
                })
                store.upsert_rule("cab", {
                    **local_storage.default_regulation_rule("cab", "Кабинет"),
                    "window_start": "00:00",
                    "window_end": "00:00",
                    "yellow_ppm": 700.0,
                    "red_ppm": 1200.0,
                    "black_ppm": 1350.0,
                    "min_hold_minutes": 0,
                    "speed_green": "low",
                    "speed_yellow": "medium",
                    "speed_red": "high",
                    "speed_black": "turbo",
                })

                # 1. Switch to Auto with empty dates -> warn toast
                r_auto_empty = runner.dispatch_http_request(
                    store, gw, "POST", "/settings",
                    headers=auth_hdrs,
                    body_text="action=set_season&device_id=cab&season_mode=auto",
                )
                self.assertEqual(r_auto_empty["statusCode"], 303)
                self.assertIn("kind=warn", r_auto_empty["headers"]["Location"])

                # 2. Save season date ranges in Settings
                r_dates = runner.dispatch_http_request(
                    store, gw, "POST", "/settings",
                    headers=auth_hdrs,
                    body_text="action=save_season_dates&device_id=cab&winter_start=10-15&winter_end=04-14&summer_start=04-15&summer_end=10-14",
                )
                self.assertEqual(r_dates["statusCode"], 303)
                self.assertIn("kind=ok", r_dates["headers"]["Location"])
                sc = store.get_season_config()
                self.assertEqual(local_storage.resolve_effective_season(sc, datetime(2026, 12, 23, tzinfo=timezone.utc))[0], "winter")
                self.assertEqual(local_storage.resolve_effective_season(sc, datetime(2026, 7, 15, tzinfo=timezone.utc))[0], "summer")

                # 3. Weather tab order and rendering
                r_w = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "weather", "device_id": "cab"}, headers=auth_hdrs)
                self.assertEqual(r_w["statusCode"], 200)
                body_w = r_w["body"]
                self.assertIn('Погода', body_w)
                self.assertIn("Управление устройством", body_w)
                self.assertIn("Ограничение скорости", body_w)
                self.assertIn("Комфорт", body_w)

                # 4. Save weather config with weather.forecast_home
                r_ws = runner.dispatch_http_request(
                    store, gw, "POST", "/settings",
                    headers=auth_hdrs,
                    body_text=(
                        "action=save_weather&weather_source=weather&weather_forecast_entity=weather.forecast_home"
                        "&weather_device_ctrl_enabled=1&weather_heater_below_c=5.0&weather_winter_below_c=2.0"
                        "&weather_limit_enabled=1&weather_limit_winter_below_c=-5.0&weather_limit_summer_above_c=28.0&weather_limit_step=1&weather_limit_min_speed=quiet"
                        "&weather_comfort_enabled=1&weather_comfort_winter_above_c=2.0&weather_comfort_summer_below_c=20.0&weather_comfort_step=1&weather_comfort_max_speed=high"
                    ),
                )
                self.assertEqual(r_ws["statusCode"], 303)
                self.assertIn("kind=ok", r_ws["headers"]["Location"])

                # Render weather tab again -> shows current conditions
                r_w2 = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "weather"}, headers=auth_hdrs)
                self.assertIn("3.5 °C", r_w2["body"])
                self.assertIn("Переменная облачность", r_w2["body"])
                self.assertIn("Влажность: 65%", r_w2["body"])

                # 5. Ignore checkbox disables active source without erasing entity_id
                runner.dispatch_http_request(store, gw, "POST", "/settings", headers=auth_hdrs, body_text="action=save_weather&weather_ignore=1")
                w_ign = store.get_weather_config()
                self.assertEqual(w_ign["source"], "none")
                self.assertEqual(w_ign["entity_id"], "weather.forecast_home")

                # Restore source for cron automation tests
                store.set_weather_config({**w_ign, "source": "sensor", "entity_id": "sensor.outdoor_aqara"})
                store.set_season_config({"mode": "winter"})

                # 6. Cron: outdoor 3.0 < heater_below_c(5.0), >= winter_below_c(2.0); comfort > 2.0 -> medium +1 = high
                calls.clear()
                now_w = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
                automation.run_cron_cycle(store, gw, now_utc=now_w)
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "on")
                self.assertEqual(fake_states["switch.cab_winter"]["state"], "off")
                self.assertEqual(fake_states["fan.cab_supply"]["attributes"]["percentage"], 70)  # high

                # 7. Hysteresis: outdoor rises to 6.0 (between 5.0 and 7.0) -> heater stays ON; at 7.5 -> turns OFF
                fake_states["sensor.outdoor_aqara"]["state"] = "6.0"
                automation.run_cron_cycle(store, gw, now_utc=now_w + timedelta(minutes=5))
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "on")
                fake_states["sensor.outdoor_aqara"]["state"] = "7.5"
                automation.run_cron_cycle(store, gw, now_utc=now_w + timedelta(minutes=10))
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "off")

                # 8. Cold winter (-10.0 < -5.0): yellow zone (medium) limited -1 -> low (20%)
                fake_states["sensor.outdoor_aqara"]["state"] = "-10.0"
                automation.run_cron_cycle(store, gw, now_utc=now_w + timedelta(minutes=45))
                self.assertEqual(fake_states["switch.cab_winter"]["state"], "on")
                self.assertEqual(fake_states["fan.cab_supply"]["attributes"]["percentage"], 20)  # low

                # 9. Black CO2 (>= 1350) overrides speed limit -> turbo (90%)
                fake_states["sensor.cab_co2"]["state"] = "1400"
                automation.run_cron_cycle(store, gw, now_utc=now_w + timedelta(minutes=80))
                self.assertEqual(fake_states["fan.cab_supply"]["attributes"]["percentage"], 90)  # turbo

                # 10. Backup & restore preserves season and weather settings
                bkp = store.export_all_settings_backup()
                store.set_season_config({"mode": "summer", "winter_start": "", "winter_end": "", "summer_start": "", "summer_end": ""})
                store.set_weather_config({"source": "none", "entity_id": ""})
                store.import_all_settings_backup(bkp)
                self.assertEqual(store.get_season_config()["mode"], "winter")
                self.assertEqual(store.get_weather_config()["source"], "sensor")
                self.assertEqual(store.get_weather_config()["entity_id"], "sensor.outdoor_aqara")
            finally:
                store.close()

    def test_v229_backup_buttons_single_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "v229.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            ing_hdrs = {"X-Ingress-Path": "/api/hassio_ingress/tok1", "X-Remote-User-Id": "admin"}
            try:
                store.set_onboarding_dismissed(True)
                r_hub = runner.dispatch_http_request(
                    store, gw, "GET", "/settings", query_params={"tab": "settings"}, headers=ing_hdrs, client_ip="172.30.32.2"
                )
                self.assertEqual(r_hub["statusCode"], 200)
                body = r_hub["body"]
                self.assertIn('class="backup-actions-row"', body)
                self.assertIn("Загрузить настройки", body)
                self.assertIn("Выгрузить настройки", body)
                self.assertIn("Скачать телеметрию", body)
                self.assertIn("<svg", body)
                css_txt = (SRC_DIR / "assets" / "app.css").read_text(encoding="utf-8")
                self.assertIn(".backup-actions-row", css_txt)
                self.assertIn("flex-wrap:nowrap", css_txt)
            finally:
                store.close()



    def test_v230_log_health_filtered_logs_ed25519_and_sandbox(self) -> None:
        import base64
        import time
        import json
        import tempfile
        import time
        import urllib.parse
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization

        def _b64u(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

        def _sign_token(priv: Ed25519PrivateKey, kid: str, aud: str, jti: str, ttl: int = 30) -> str:
            now_t = int(time.time())
            h = _b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": kid}, separators=(",", ":")).encode("utf-8"))
            p = _b64u(json.dumps({"iat": now_t, "exp": now_t + ttl, "aud": aud, "jti": jti}, separators=(",", ":")).encode("utf-8"))
            sig = _b64u(priv.sign(f"{h}.{p}".encode("ascii")))
            return f"{h}.{p}.{sig}"

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "prana_v230.db"
            log_dir = Path(tmpdir) / "logs"
            store = local_storage.StateStore(db_path)
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok", sandbox_mode=False)
            ing_hdrs = {"X-Ingress-Path": "/api/hassio_ingress/tok1", "X-Remote-User-Id": "admin"}
            try:
                with patch.object(local_storage, "LOCAL_LOG_DIR", log_dir):
                    store.set_setting("instance_name", "Prana-Test-30")
                    store.set_onboarding_dismissed(True)

                    # 1. Clean /health -> healthy
                    h0 = runner.dispatch_http_request(store, gw, "GET", "/health")
                    self.assertEqual(h0["statusCode"], 200)
                    d0 = json.loads(h0["body"])
                    self.assertEqual(d0["service_type"], "prana")
                    self.assertEqual(d0["version"], "2.0.44")
                    self.assertEqual(d0["health_state"], "healthy")
                    self.assertEqual(d0["instance_name"], "Prana-Test-30")

                    # 2. log_health.json tracks warn & error + /health reflects health_state
                    local_storage.append_log("evt_ok", {"device_id": "cab"}, level="info")
                    local_storage.append_log("evt_warn_cab", {"device_id": "cab"}, level="warn")
                    h1 = json.loads(runner.dispatch_http_request(store, gw, "GET", "/health")["body"])
                    self.assertEqual(h1["health_state"], "warn")
                    self.assertIn("evt_warn_cab", h1["health_reason"])

                    local_storage.append_log("evt_err_bed", {"device_id": "bed"}, level="error")
                    self.assertTrue((log_dir / "log_health.json").is_file())
                    h2 = json.loads(runner.dispatch_http_request(store, gw, "GET", "/health")["body"])
                    self.assertEqual(h2["health_state"], "error")
                    self.assertIn("evt_err_bed", h2["health_reason"])

                    # 3. Filtered /api/v1/logs (level, device_id, since)
                    r_err = runner.dispatch_http_request(
                        store, gw, "GET", "/api/v1/logs",
                        query_params={"level": "error"},
                        headers=ing_hdrs, client_ip="172.30.32.2",
                    )
                    self.assertEqual(r_err["statusCode"], 200)
                    err_entries = json.loads(r_err["body"])["entries"]
                    self.assertEqual(len(err_entries), 1)
                    self.assertEqual(err_entries[0]["event"], "evt_err_bed")

                    r_cab = runner.dispatch_http_request(
                        store, gw, "GET", "/api/v1/logs",
                        query_params={"device_id": "cab"},
                        headers=ing_hdrs, client_ip="172.30.32.2",
                    )
                    cab_events = [e["event"] for e in json.loads(r_cab["body"])["entries"]]
                    self.assertEqual(cab_events, ["evt_ok", "evt_warn_cab"])

                    r_since = runner.dispatch_http_request(
                        store, gw, "GET", "/api/v1/logs",
                        query_params={"since": "2099-01-01T00:00:00Z"},
                        headers=ing_hdrs, client_ip="172.30.32.2",
                    )
                    self.assertEqual(json.loads(r_since["body"])["count"], 0)

                    # 4. Pair controller & Ed25519 + handoff + restore(preserve_instance_name=1)
                    df_txt = (ROOT_DIR / "prana_local_bridge" / "Dockerfile").read_text(encoding="utf-8")
                    self.assertIn("pip install --no-cache-dir cryptography", df_txt)
                    self.assertNotIn("py3-cryptography", df_txt)

                    r_gen = runner.dispatch_http_request(
                        store, gw, "POST", "/settings",
                        query_params={"tab": "settings", "section": "system"},
                        headers=ing_hdrs, body_text="action=gen_pair_code", client_ip="172.30.32.2",
                    )
                    self.assertEqual(r_gen["statusCode"], 303)
                    gen_qs = urllib.parse.parse_qs(urllib.parse.urlparse(r_gen["headers"]["Location"]).query)
                    self.assertNotIn("msg", gen_qs)
                    pair_code = gen_qs["pair_code"][0].strip()

                    r_modal = runner.dispatch_http_request(
                        store, gw, "GET", "/settings",
                        query_params={"tab": "settings", "section": "system", "pair_code": pair_code},
                        headers=ing_hdrs, client_ip="172.30.32.2",
                    )
                    self.assertEqual(r_modal["statusCode"], 200)
                    self.assertIn('id="pairCodeModal"', r_modal["body"])
                    self.assertIn('id="pairCodeInput"', r_modal["body"])
                    self.assertIn('id="copyPairCodeBtn"', r_modal["body"])
                    self.assertIn(pair_code, r_modal["body"])
                    self.assertNotIn('class="toast-wrap"', r_modal["body"])
                    priv = Ed25519PrivateKey.generate()
                    pub_raw = priv.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
                    kid = "sa-v230"
                    r_pair = runner.dispatch_http_request(
                        store, gw, "POST", "/api/v1/auth/pair",
                        body_text=json.dumps({
                            "code": pair_code, "kid": kid, "pubkey_b64": _b64u(pub_raw),
                            "allowed_cidrs": [{"cidr": "172.18.0.0/16", "enabled": True}],
                        }),
                        client_ip="172.18.0.9",
                    )
                    self.assertEqual(r_pair["statusCode"], 200)
                    inst_uuid = json.loads(r_pair["body"])["instance_uuid"]

                    tok1 = _sign_token(priv, kid, inst_uuid, "jti-30-1")
                    r_bkp = runner.dispatch_http_request(
                        store, gw, "GET", "/api/v1/settings/backup",
                        headers={"Authorization": f"Bearer {tok1}"}, client_ip="172.18.0.9",
                    )
                    self.assertEqual(r_bkp["statusCode"], 200)
                    bkp_data = json.loads(r_bkp["body"])
                    bkp_data["local_settings"]["instance_name"] = "Source-Name"
                    tok2 = _sign_token(priv, kid, inst_uuid, "jti-30-2")
                    r_rst = runner.dispatch_http_request(
                        store, gw, "POST", "/api/v1/settings/restore",
                        query_params={"preserve_instance_name": "1"},
                        headers={"Authorization": f"Bearer {tok2}"},
                        body_text=json.dumps(bkp_data),
                        client_ip="172.18.0.9",
                    )
                    self.assertEqual(r_rst["statusCode"], 200)
                    self.assertEqual(store.get_setting("instance_name"), "Prana-Test-30")

                    # 5. SANDBOX_MODE blocks call_service & retry works in live mode
                    gw_sb = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok", sandbox_mode=True)
                    ok_sb, meta_sb = gw_sb.call_service("fan", "turn_on", {"entity_id": "fan.p1"})
                    self.assertTrue(ok_sb)
                    self.assertTrue(meta_sb["resp"]["sandbox_blocked"])

                    calls = []
                    def _fake_rest(path, method="GET", body=None):
                        calls.append(path)
                        return (502, {}) if len(calls) < 2 else (200, {"ok": True})

                    with patch.object(gw, "_rest_json", side_effect=_fake_rest), patch("ha_client.time.sleep"):
                        ok_live, meta_live = gw.call_service("fan", "turn_on", {"entity_id": "fan.p1"})
                    self.assertTrue(ok_live)
                    self.assertEqual(meta_live["attempts"], 2)

                    # 6. Report includes instance_name
                    r_rep = runner.dispatch_http_request(
                        store, gw, "GET", "/api/v1/report", headers=ing_hdrs, client_ip="172.30.32.2"
                    )
                    self.assertIn("- **Инстанс:** Prana-Test-30", r_rep["body"])
            finally:
                store.close()


    def test_v232_pair_codes_schema_v4_migration_and_http_500(self) -> None:
        import http.client
        import sqlite3
        import threading
        from http.server import ThreadingHTTPServer

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Legacy v3 DB with auth_pair_codes missing 'used'/'code' columns
            db_path = Path(tmpdir) / "legacy_v3.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE local_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
                CREATE TABLE prana_device_states (device_id TEXT PRIMARY KEY, device_name TEXT, updated_at TEXT);
                CREATE TABLE prana_telemetry_points (device_id TEXT NOT NULL, ts TEXT NOT NULL, expires_at TEXT, PRIMARY KEY (device_id, ts));
                CREATE TABLE prana_co2_regulation_rules (device_id TEXT PRIMARY KEY, device_name TEXT, updated_at TEXT);
                CREATE TABLE prana_co2_lookahead_state (device_id TEXT PRIMARY KEY, pending_window_off INTEGER DEFAULT 0, device_unavailable_since TEXT, updated_at TEXT);
                CREATE TABLE prana_room_profiles (profile_id TEXT PRIMARY KEY, profile_name TEXT, updated_at TEXT);
                CREATE TABLE trusted_controllers (kid TEXT PRIMARY KEY, pubkey_b64 TEXT NOT NULL, allowed_cidrs_json TEXT NOT NULL, label TEXT, controller_ip TEXT, expires_at TEXT, created_at TEXT NOT NULL);
                CREATE TABLE auth_jti_replay (jti TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
                CREATE TABLE auth_handoff_tickets (ticket TEXT PRIMARY KEY, kid TEXT NOT NULL, expires_at INTEGER NOT NULL);
                CREATE TABLE auth_pair_codes (code_hash TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
                PRAGMA user_version = 3;
                """
            )
            conn.commit()
            conn.close()

            store = local_storage.StateStore(db_path)
            try:
                self.assertEqual(store.get_schema_version(), local_storage.SCHEMA_VERSION)
                cols = {r[1] for r in store._get_conn().execute("PRAGMA table_info(auth_pair_codes)").fetchall()}
                self.assertEqual(cols, {"code", "expires_at", "used"})
                code, _exp = store.create_pair_code(ttl_sec=120)
                self.assertTrue(len(code) >= 6)
                ok_c, err_c = store.verify_and_consume_pair_code(code)
                self.assertTrue(ok_c, err_c)
            finally:
                store.close()

            # 2. HTTP handler returns 500 instead of dropping socket on unhandled dispatch exception
            store2 = local_storage.StateStore(Path(tmpdir) / "http500.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            handler_cls = runner.make_http_handler(store2, gw, {"last_cron_at": None, "last_cron_ok": None})
            srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with patch.object(runner, "dispatch_http_request", side_effect=RuntimeError("boom")):
                    hc = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
                    hc.request("GET", "/health")
                    resp = hc.getresponse()
                    self.assertEqual(resp.status, 500)
                    hc.close()
            finally:
                srv.shutdown()
                srv.server_close()
                store2.close()


    def test_v233_handoff_tickets_schema_v5_and_clear_logs(self) -> None:
        import sqlite3
        with tempfile.TemporaryDirectory() as tmpdir:
            v4_db = Path(tmpdir) / "legacy_v4.db"
            conn = sqlite3.connect(str(v4_db))
            conn.executescript(
                '''
                CREATE TABLE local_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
                CREATE TABLE prana_device_states (device_id TEXT PRIMARY KEY, device_name TEXT, updated_at TEXT);
                CREATE TABLE prana_telemetry_points (device_id TEXT NOT NULL, ts TEXT NOT NULL, expires_at TEXT, PRIMARY KEY (device_id, ts));
                CREATE TABLE prana_co2_regulation_rules (device_id TEXT PRIMARY KEY, device_name TEXT, updated_at TEXT);
                CREATE TABLE prana_co2_lookahead_state (device_id TEXT PRIMARY KEY, pending_window_off INTEGER NOT NULL DEFAULT 0, device_unavailable_since TEXT, updated_at TEXT);
                CREATE TABLE prana_room_profiles (profile_id TEXT PRIMARY KEY, profile_name TEXT, updated_at TEXT);
                CREATE TABLE trusted_controllers (kid TEXT PRIMARY KEY, pubkey_b64 TEXT NOT NULL, allowed_cidrs_json TEXT NOT NULL, label TEXT, controller_ip TEXT, expires_at TEXT, created_at TEXT NOT NULL);
                CREATE TABLE auth_jti_replay (jti TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
                CREATE TABLE auth_handoff_tickets (ticket_hash TEXT PRIMARY KEY, kid TEXT NOT NULL, expires_at INTEGER NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE auth_pair_codes (code TEXT PRIMARY KEY, expires_at INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
                PRAGMA user_version = 4;
                '''
            )
            conn.commit()
            conn.close()

            store = local_storage.StateStore(str(v4_db))
            try:
                self.assertEqual(store.get_schema_version(), 6)
                ht_cols = {r[1] for r in store._get_conn().execute("PRAGMA table_info(auth_handoff_tickets)").fetchall()}
                self.assertIn("ticket", ht_cols)
                tkt = store.create_handoff_ticket("sa-kid", ttl_sec=30)
                self.assertEqual(store.consume_handoff_ticket(tkt), "sa-kid")
                self.assertIsNone(store.consume_handoff_ticket(tkt))

                log_dir = Path(tmpdir) / "logs"
                with patch.object(local_storage, "LOCAL_LOG_DIR", log_dir):
                    local_storage.append_log("http_dispatch_error", {"error": "boom"}, level="error")
                    tz = store.get_tz()
                    self.assertEqual(local_storage.get_daily_log_health(tz)["status"], "error")
                    gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
                    ing_hdrs = {"X-Ingress-Path": "/api/hassio_ingress/tok1", "X-Remote-User-Id": "admin"}
                    r_clr = runner.dispatch_http_request(
                        store, gw, "POST", "/settings",
                        query_params={"tab": "settings", "section": "system"},
                        headers=ing_hdrs, body_text="action=clear_logs", client_ip="172.30.32.2",
                    )
                    self.assertEqual(r_clr["statusCode"], 303)
                    self.assertEqual(local_storage.get_daily_log_health(tz)["status"], "healthy")
                    self.assertEqual(local_storage.read_raw_log_text(), "")
            finally:
                store.close()


    def test_v234_auto_kid_cidr_on_pair_and_multi_controller(self) -> None:
        import base64
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        def _b64u(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

        def _sign_token(priv_k: Ed25519PrivateKey, kid_v: str, aud: str, jti: str) -> str:
            import time as _t
            now_i = int(_t.time())
            h_s = _b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": kid_v}, separators=(",", ":")).encode("utf-8"))
            p_s = _b64u(json.dumps({"aud": aud, "iat": now_i, "exp": now_i + 60, "jti": jti}, separators=(",", ":")).encode("utf-8"))
            s_s = _b64u(priv_k.sign(f"{h_s}.{p_s}".encode("ascii")))
            return f"{h_s}.{p_s}.{s_s}"

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "prana_v234.db"
            store = local_storage.StateStore(db_path)
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok", sandbox_mode=True)
            try:
                ing_hdrs = {"X-Ingress-Path": "/api/hassio_ingress/tok"}

                def _pair_from(ip: str, kid: str) -> tuple[Ed25519PrivateKey, str]:
                    r_gen = runner.dispatch_http_request(
                        store, gw, "POST", "/settings",
                        query_params={"tab": "settings", "section": "system"},
                        headers=ing_hdrs, body_text="action=gen_pair_code", client_ip="172.30.32.2",
                    )
                    code = urllib.parse.parse_qs(urllib.parse.urlparse(r_gen["headers"]["Location"]).query)["pair_code"][0]
                    priv = Ed25519PrivateKey.generate()
                    pub_raw = priv.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
                    r_p = runner.dispatch_http_request(
                        store, gw, "POST", "/api/v1/auth/pair",
                        body_text=json.dumps({
                            "code": code, "kid": kid, "pubkey_b64": _b64u(pub_raw),
                            "allowed_cidrs": [{"cidr": "192.168.1.0/24", "enabled": False}],
                        }),
                        client_ip=ip,
                    )
                    self.assertEqual(r_p["statusCode"], 200)
                    return priv, json.loads(r_p["body"])["instance_uuid"]

                priv1, inst_uuid = _pair_from("172.19.0.1", "sa-one")
                priv2, _ = _pair_from("10.8.0.5", "sa-two")

                c1 = store.get_trusted_controller("sa-one")
                self.assertTrue(any(x["cidr"] == "172.19.0.1/32" and x["enabled"] and x.get("auto_kid") == "sa-one" for x in c1["allowed_cidrs"]))
                c2 = store.get_trusted_controller("sa-two")
                self.assertTrue(any(x["cidr"] == "10.8.0.5/32" and x["enabled"] and x.get("auto_kid") == "sa-two" for x in c2["allowed_cidrs"]))

                # Handoff works from 172.19.0.1 for sa-one
                tok1 = _sign_token(priv1, "sa-one", inst_uuid, "jti-234-1")
                r_ho1 = runner.dispatch_http_request(
                    store, gw, "POST", "/api/v1/auth/handoff",
                    headers={"Authorization": f"Bearer {tok1}"}, client_ip="172.19.0.1",
                )
                self.assertEqual(r_ho1["statusCode"], 200)

                # UI shows kid and (авто · kid)
                r_sys = runner.dispatch_http_request(
                    store, gw, "GET", "/settings",
                    query_params={"tab": "settings", "section": "system"},
                    headers=ing_hdrs, client_ip="172.30.32.2",
                )
                self.assertIn("sa-one", r_sys["body"])
                self.assertIn("(авто · <code>sa-one</code>)", r_sys["body"])

                # Revoking sa-one leaves sa-two intact
                runner.dispatch_http_request(
                    store, gw, "POST", "/settings",
                    query_params={"tab": "settings", "section": "system"},
                    headers=ing_hdrs, body_text="action=revoke_controller&kid=sa-one", client_ip="172.30.32.2",
                )
                self.assertIsNone(store.get_trusted_controller("sa-one"))
                self.assertIsNotNone(store.get_trusted_controller("sa-two"))
                tok2 = _sign_token(priv2, "sa-two", inst_uuid, "jti-234-2")
                r_ho2 = runner.dispatch_http_request(
                    store, gw, "POST", "/api/v1/auth/handoff",
                    headers={"Authorization": f"Bearer {tok2}"}, client_ip="10.8.0.5",
                )
                self.assertEqual(r_ho2["statusCode"], 200)
            finally:
                store.close()


    def test_v235_controller_can_download_report(self) -> None:
        import base64
        import time as _t
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        def _b64u(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "prana_v235.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok", sandbox_mode=True)
            try:
                priv = Ed25519PrivateKey.generate()
                pub_raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
                code, _ = store.create_pair_code(ttl_sec=120)
                p_res = runner.dispatch_http_request(
                    store, gw, "POST", "/api/v1/auth/pair",
                    body_text=json.dumps({"code": code, "kid": "sa-rep", "pubkey_b64": _b64u(pub_raw), "allowed_cidrs": []}),
                    client_ip="172.19.0.1",
                )
                self.assertEqual(p_res["statusCode"], 200)
                inst_uuid = json.loads(p_res["body"])["instance_uuid"]
                now_i = int(_t.time())
                hb = _b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": "sa-rep"}).encode("utf-8"))
                pb = _b64u(json.dumps({"iat": now_i, "exp": now_i + 60, "aud": inst_uuid, "jti": "jti-rep-1"}).encode("utf-8"))
                tok = f"{hb}.{pb}.{_b64u(priv.sign(f'{hb}.{pb}'.encode('ascii')))}"

                rep = runner.dispatch_http_request(
                    store, gw, "GET", "/api/v1/report",
                    query_params={"download": "1", "hours": "24"},
                    headers={"Authorization": f"Bearer {tok}"},
                    client_ip="172.19.0.1",
                )
                self.assertEqual(rep["statusCode"], 200)
                self.assertIn("text/markdown", rep["headers"].get("Content-Type", ""))
                self.assertIn("attachment; filename=", rep["headers"].get("Content-Disposition", ""))
                self.assertIn("prana-yandex-bridge", rep["body"])
            finally:
                store.close()


    def test_v236_layout_wrap_and_logs_download_button(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "prana_v236.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok", sandbox_mode=True)
            try:
                hdrs = {"X-Ingress-Path": "/api/hassio_ingress/tok"}
                r_ctrl = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "control"}, headers=hdrs, client_ip="172.30.32.2")
                self.assertEqual(r_ctrl["statusCode"], 200)
                self.assertIn('class="wrap wrap-narrow"', r_ctrl["body"])

                r_sys = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings", "section": "system"}, headers=hdrs, client_ip="172.30.32.2")
                self.assertEqual(r_sys["statusCode"], 200)
                self.assertIn('class="wrap"', r_sys["body"])
                self.assertNotIn('class="wrap wrap-narrow"', r_sys["body"])
                self.assertIn('/api/v1/logs?download=1', r_sys["body"])
                self.assertIn("Скачать журнал (.jsonl)", r_sys["body"])
            finally:
                store.close()



    def test_v237_settings_no_double_card_compact_buttons_and_breadcrumbs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "prana_v237.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok", sandbox_mode=True)
            try:
                hdrs = {"X-Ingress-Path": "/api/hassio_ingress/tok", "X-Remote-User-Id": "admin"}
                cat_mock = {
                    "prana_devices": [{"ha_device_id": "ha-p1", "name": "Кабинет Prana", "area_id": "a1", "area_name": "Кабинет", "all_entities": []}],
                    "co2_devices": [],
                    "areas": [],
                    "weather_entities": [],
                    "temperature_sensors": [],
                }
                with patch.object(gw, "list_available_devices", return_value=cat_mock):
                    r_save = runner.dispatch_http_request(
                        store, gw, "POST", "/settings",
                        query_params={"tab": "settings", "section": "devices"},
                        headers=hdrs,
                        body_text="action=save_pair&prana_ha_device_id=ha-p1",
                        client_ip="172.30.32.2",
                    )
                    self.assertEqual(r_save["statusCode"], 303)
                    dev_id = store.list_device_states()[0]["device_id"]

                    r_hub = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings"}, headers=hdrs, client_ip="172.30.32.2")
                    self.assertEqual(r_hub["statusCode"], 200)
                    self.assertIn('class="topbar settings-topbar"', r_hub["body"])
                    self.assertNotIn('<div class="wrap"><div class="card"><div id="pwaInstallWrap"', r_hub["body"])
                    self.assertEqual(r_hub["body"].count("viewBox=\"0 0 16 16\""), 3)

                    r_prof = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings", "section": "profiles"}, headers=hdrs, client_ip="172.30.32.2")
                    self.assertEqual(r_prof["statusCode"], 200)
                    self.assertIn('class="btn primary" style="margin-top:10px">Сохранить профиль</button>', r_prof["body"])
                    self.assertIn('class="btn primary" style="margin-top:12px">Сохранить параметры контура</button>', r_prof["body"])

                    r_new = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings", "section": "devices", "device_id": "__new__"}, headers=hdrs, client_ip="172.30.32.2")
                    self.assertEqual(r_new["statusCode"], 200)
                    self.assertIn('<span class="bc-cur">Новая пара</span>', r_new["body"])

                    r_dev = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings", "section": "devices", "device_id": dev_id}, headers=hdrs, client_ip="172.30.32.2")
                    self.assertEqual(r_dev["statusCode"], 200)
                    self.assertIn('<span class="bc-cur">Кабинет</span>', r_dev["body"])
            finally:
                store.close()


    def test_v238_import_validation_rejects_dangling_refs_and_foreign_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "prana_v238.db")
            try:
                fk_rows = store._get_conn().execute("PRAGMA foreign_key_list(prana_co2_regulation_rules)").fetchall()
                self.assertTrue(any(r["table"] == "prana_room_profiles" for r in fk_rows))
                bad_bkp = json.dumps({
                    "schema": "prana-settings-v1",
                    "local_settings": {},
                    "devices": [{"device_id": "room_1", "device_name": "Room 1"}],
                    "room_profiles": [],
                    "regulation_rules": [{"device_id": "room_1", "profile_id": "missing_prof"}],
                })
                with self.assertRaises(ValueError):
                    store.import_all_settings_backup(bad_bkp)
            finally:
                store.close()



    def test_v239_manual_run_migration_svg_and_selector_contracts(self) -> None:
        import sqlite3
        from zoneinfo import ZoneInfo

        with tempfile.TemporaryDirectory() as tmpdir:
            db_v5 = Path(tmpdir) / "legacy_v5.db"
            c5 = sqlite3.connect(str(db_v5))
            c5.executescript(
                """
                CREATE TABLE local_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
                CREATE TABLE prana_device_states (
                    device_id TEXT PRIMARY KEY, device_name TEXT,
                    prana_ha_device_id TEXT, prana_ha_device_name TEXT,
                    sensor_ha_device_id TEXT, sensor_ha_device_name TEXT,
                    auto_co2 INTEGER, vacation_mode INTEGER, mini_heater INTEGER,
                    is_on INTEGER, speed TEXT, co2_ppm REAL, co2_level TEXT,
                    temperature REAL, humidity REAL, defrost INTEGER,
                    entity_mapping_json TEXT, last_command_at TEXT, updated_at TEXT
                );
                CREATE TABLE prana_room_profiles (
                    profile_id TEXT PRIMARY KEY, profile_name TEXT, description TEXT,
                    auto_co2 INTEGER, predictive_enabled INTEGER,
                    yellow_ppm REAL, red_ppm REAL, black_ppm REAL, hysteresis_ppm REAL,
                    window_minutes INTEGER, look_ahead_minutes INTEGER,
                    min_r2 REAL, min_slope_ppm_h REAL, min_hold_minutes INTEGER,
                    min_points INTEGER, ignore_negative_slope INTEGER,
                    speed_green TEXT, speed_yellow TEXT, speed_red TEXT, speed_black TEXT,
                    window_start TEXT, window_end TEXT, created_at TEXT, updated_at TEXT
                );
                CREATE TABLE prana_co2_regulation_rules (
                    device_id TEXT PRIMARY KEY, device_name TEXT, profile_id TEXT,
                    auto_co2 INTEGER, predictive_enabled INTEGER,
                    yellow_ppm REAL, red_ppm REAL, black_ppm REAL, hysteresis_ppm REAL,
                    window_minutes INTEGER, look_ahead_minutes INTEGER,
                    min_r2 REAL, min_slope_ppm_h REAL, min_hold_minutes INTEGER,
                    min_points INTEGER, ignore_negative_slope INTEGER,
                    speed_green TEXT, speed_yellow TEXT, speed_red TEXT, speed_black TEXT,
                    window_start TEXT, window_end TEXT, updated_at TEXT
                );
                CREATE TABLE prana_co2_lookahead_state (
                    device_id TEXT PRIMARY KEY, hold_until TEXT, window_reset_at TEXT,
                    last_predictive_at TEXT, last_slope_ppm_h REAL, last_r2 REAL,
                    last_predicted_co2 REAL, last_eff_co2 REAL, last_target_speed TEXT,
                    window_override_mode TEXT, window_override_until TEXT,
                    pending_window_off INTEGER NOT NULL DEFAULT 0,
                    device_unavailable_since TEXT, updated_at TEXT
                );
                CREATE TABLE prana_telemetry_points (
                    device_id TEXT NOT NULL, ts TEXT NOT NULL, device_name TEXT,
                    co2_ppm REAL, temperature_c REAL, humidity_pct REAL,
                    target_speed TEXT, applied_speed TEXT, is_on INTEGER,
                    mini_heater INTEGER, defrost INTEGER, status TEXT, expires_at TEXT,
                    PRIMARY KEY (device_id, ts)
                );
                CREATE TABLE trusted_controllers (
                    kid TEXT PRIMARY KEY, pubkey_b64 TEXT NOT NULL, allowed_cidrs_json TEXT NOT NULL,
                    label TEXT, controller_ip TEXT, expires_at TEXT, created_at TEXT NOT NULL
                );
                CREATE TABLE auth_jti_replay (jti TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
                CREATE TABLE auth_handoff_tickets (ticket TEXT PRIMARY KEY, kid TEXT NOT NULL, expires_at INTEGER NOT NULL);
                CREATE TABLE auth_pair_codes (code TEXT PRIMARY KEY, expires_at INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
                PRAGMA user_version = 5;
                """
            )
            c5.commit()
            c5.close()

            store = local_storage.StateStore(db_v5)
            try:
                self.assertEqual(store.get_schema_version(), 6)
                r_cols = {r[1] for r in store._get_conn().execute("PRAGMA table_info(prana_co2_regulation_rules)").fetchall()}
                p_cols = {r[1] for r in store._get_conn().execute("PRAGMA table_info(prana_room_profiles)").fetchall()}
                self.assertIn("manual_run", r_cols)
                self.assertIn("manual_run", p_cols)

                class _FakeGateway(ha_client.DeviceGateway):
                    def __init__(self) -> None:
                        super().__init__(ha_url="http://ha.local:8123", ha_token="tok")
                        self.states: list[dict] = []
                    def get_states(self) -> list[dict]:
                        return list(self.states)
                    def call_service(self, domain: str, service: str, data: dict | None = None):
                        return True, {"ok": True, "status": 200}
                    def ping_status(self, timeout: float = 2.5) -> dict:
                        return {"ha_ok": True, "ha_target": "http://ha.local:8123", "ha_error": ""}
                gw = _FakeGateway()
                hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}
                store.upsert_device_state("bed", {
                    "device_name": "Спальня",
                    "entity_mapping": {"supply_fan": "fan.bed_supply", "extract_fan": "fan.bed_extract", "co2_sensor": "sensor.bed_co2"},
                    "is_on": False,
                    "speed": "low",
                    "auto_co2": True,
                })
                store.upsert_rule("bed", {
                    **local_storage.default_regulation_rule("bed", "Спальня"),
                    "window_start": "22:00",
                    "window_end": "10:00",
                    "manual_run": True,
                })

                # 1. manual_run blocks auto-start even inside 22:00-10:00
                tz = ZoneInfo("Europe/Podgorica")
                now_in = datetime(2027, 1, 1, 23, 0, tzinfo=tz)
                win_info = local_storage.resolve_effective_window(now_in, "22:00", "10:00", {}, now_utc=now_in.astimezone(timezone.utc), manual_run=True)
                self.assertFalse(win_info["in_window"])
                self.assertTrue(win_info["has_window"])

                # 2. cycle_start activates force_in, cycle_stop clears override and turns OFF
                r_cs = runner.dispatch_http_request(
                    store, gw, "POST", "/settings", headers=hdrs,
                    body_text="action=control_modes&device_id=bed&mode_cmd=cycle_start",
                )
                self.assertEqual(r_cs["statusCode"], 303)
                lh_cs = store.get_lookahead_state("bed") or {}
                self.assertEqual(lh_cs.get("window_override_mode"), "force_in")
                store.upsert_device_state("bed", {"is_on": True})
                r_ce = runner.dispatch_http_request(
                    store, gw, "POST", "/settings", headers=hdrs,
                    body_text="action=control_modes&device_id=bed&mode_cmd=cycle_stop",
                )
                self.assertEqual(r_ce["statusCode"], 303)
                lh_ce = store.get_lookahead_state("bed") or {}
                self.assertEqual(lh_ce.get("window_override_mode") or "", "")
                self.assertIsNone(lh_ce.get("window_override_until"))
                self.assertFalse(store.get_device_state("bed")["is_on"])

                # 3. Forced OFF at window_end even when already __OUT_OF_WINDOW__ and turned on manually
                store.upsert_device_state("bed", {"is_on": True})
                store.upsert_lookahead_state("bed", {"last_target_speed": "__OUT_OF_WINDOW__", "pending_window_off": False})
                gw.states = [
                    {"entity_id": "fan.bed_supply", "state": "on", "attributes": {"percentage": 20}},
                    {"entity_id": "fan.bed_extract", "state": "on", "attributes": {"percentage": 30}},
                    {"entity_id": "sensor.bed_co2", "state": "650", "attributes": {"device_class": "carbon_dioxide"}},
                ]
                now_grace = datetime(2027, 1, 1, 10, 5, tzinfo=tz).astimezone(timezone.utc)
                cron_res = automation.run_cron_cycle(store, gw, now_utc=now_grace)
                self.assertEqual(cron_res["changed"], 1)
                self.assertFalse(store.get_device_state("bed")["is_on"])

                # 4. History SVG renders window_end marker in manual_run mode
                pts_ts = datetime(2027, 1, 1, 6, 0, tzinfo=tz).astimezone(timezone.utc)
                store.append_telemetry_point("bed", {
                    "ts": pts_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "co2_ppm": 680.0,
                    "is_on": True,
                    "applied_speed": "low",
                    "status": "ok",
                })
                r_hist = runner.dispatch_http_request(
                    store, gw, "GET", "/settings",
                    query_params={"tab": "history", "device_id": "bed", "interval": "2027-01-01"},
                    headers=hdrs,
                )
                self.assertEqual(r_hist["statusCode"], 200)
                self.assertIn("вручную до 10:00", r_hist["body"])
                self.assertIn('stroke-dasharray="3,3"', r_hist["body"])

                # 5. UI selector contracts for ui_e2e
                r_ctrl = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "control", "device_id": "bed"}, headers=hdrs)
                for tid in ("nav-tab-control", "nav-tab-history", "nav-tab-settings", "nav-tab-help", "appConfirmModal"):
                    self.assertIn(tid, r_ctrl["body"])
                r_hub = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings"}, headers=hdrs)
                for sec_id in ("settings-sec-devices", "settings-sec-profiles", "settings-sec-weather", "settings-sec-system"):
                    self.assertIn(sec_id, r_hub["body"])
                r_prof = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "settings", "section": "profiles", "device_id": "bed"}, headers=hdrs)
                for el_id in ('id="chk-manual-run"', 'id="inp-win-start"', 'id="btn-save-profile"', 'id="btn-save-params"'):
                    self.assertIn(el_id, r_prof["body"])
            finally:
                store.close()

    def test_v239_log_health_isolation_by_device_room_and_global(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_dir = Path(tmpdir) / "logs"
            store = local_storage.StateStore(Path(tmpdir) / "prana_lh.db")
            try:
                class _FakeGateway(ha_client.DeviceGateway):
                    def __init__(self) -> None:
                        super().__init__(ha_url="http://ha.local:8123", ha_token="tok")
                        self.states: list[dict] = []
                    def get_states(self) -> list[dict]:
                        return list(self.states)
                    def call_service(self, domain: str, service: str, data: dict | None = None):
                        return True, {"ok": True, "status": 200}
                    def ping_status(self, timeout: float = 2.5) -> dict:
                        return {"ha_ok": True, "ha_target": "http://ha.local:8123", "ha_error": ""}
                gw = _FakeGateway()
                hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}
                store.upsert_device_state("bed", {"device_name": "Спальня"})
                store.upsert_device_state("cab", {"device_name": "Кабинет"})
                with patch.object(local_storage, "LOCAL_LOG_DIR", str(log_dir)):
                    local_storage.append_log("prana_warn_bed", {"device_id": "bed"}, level="warn")
                    r_bed = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "control", "device_id": "bed"}, headers=hdrs)
                    r_cab = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "control", "device_id": "cab"}, headers=hdrs)
                    self.assertIn("Лог: Предупреждения", r_bed["body"])
                    self.assertIn("prana_warn_bed", r_bed["body"])
                    self.assertIn('<span class="badge on">ОК</span>', r_cab["body"])
                    self.assertNotIn("prana_warn_bed", r_cab["body"])

                    # Global error affects ONLY header system badge, NOT device badge
                    local_storage.append_log("cron_loop_error", {"error": "db_locked"}, level="error")
                    r_cab2 = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "control", "device_id": "cab"}, headers=hdrs)
                    self.assertIn("Система: Ошибки", r_cab2["body"])
                    self.assertIn('id="sysLogHealthPop"', r_cab2["body"])
                    self.assertIn("cron_loop_error", r_cab2["body"])
                    self.assertIn('<span class="badge on">ОК</span>', r_cab2["body"])
                    self.assertNotIn("Лог: Ошибки", r_cab2["body"])
            finally:
                store.close()

    def test_v239_ha_ping_status_health_and_system_ui(self) -> None:
        import socket
        import urllib.error

        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "prana_ha.db")
            try:
                hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}
                # 1. Standalone without HA_URL/SUPERVISOR_TOKEN -> ha_ok: None
                with patch.dict(os.environ, {"HA_URL": "", "SUPERVISOR_TOKEN": ""}, clear=False):
                    gw_none = ha_client.DeviceGateway(ha_token="tok")
                    pst_none = gw_none.ping_status(timeout=1.0)
                    self.assertIsNone(pst_none["ha_ok"])
                    self.assertEqual(pst_none["ha_error"], "Не настроен HA_URL")

                # 2. HTTP 401 -> concise token hint
                gw_401 = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="bad")
                with patch.object(gw_401, "_rest_json", return_value=(401, {"message": "Unauthorized"})):
                    r_h = runner.dispatch_http_request(store, gw_401, "GET", "/health")
                    self.assertEqual(r_h["statusCode"], 200)
                    d_h = json.loads(r_h["body"])
                    self.assertFalse(d_h["ha_ok"])
                    self.assertEqual(d_h["ha_target"], "http://ha.local:8123")
                    self.assertIn("401", d_h["ha_error"])

                    r_sys = runner.dispatch_http_request(store, gw_401, "GET", "/settings", query_params={"tab": "settings", "section": "system"}, headers=hdrs)
                    self.assertEqual(r_sys["statusCode"], 200)
                    self.assertIn("Связь с Home Assistant", r_sys["body"])
                    self.assertIn("API HA:", r_sys["body"])
                    self.assertIn("Нет связи", r_sys["body"])
                    self.assertIn("http://ha.local:8123", r_sys["body"])

                # 2b. When HA is ok, supervisor/core URL is hidden behind API HA: Подключён
                gw_ok = ha_client.DeviceGateway(ha_url="http://supervisor/core", ha_token="ok")
                with patch.object(gw_ok, "ping_status", return_value={"ha_ok": True, "ha_target": "http://supervisor/core", "ha_error": ""}):
                    r_sys_ok = runner.dispatch_http_request(store, gw_ok, "GET", "/settings", query_params={"tab": "settings", "section": "system"}, headers=hdrs)
                    self.assertEqual(r_sys_ok["statusCode"], 200)
                    self.assertIn("API HA:", r_sys_ok["body"])
                    self.assertIn("Подключён", r_sys_ok["body"])
                    self.assertNotIn("http://supervisor/core", r_sys_ok["body"])

                # 3. DNS error -> DNS hint
                gw_dns = ha_client.DeviceGateway(ha_url="http://ha:8123", ha_token="tok")
                with patch.object(gw_dns, "_rest_json", return_value=(0, {"error": "[Errno -2] Name or service not known"})):
                    pst_dns = gw_dns.ping_status(timeout=1.0)
                    self.assertFalse(pst_dns["ha_ok"])
                    self.assertIn("DNS:", pst_dns["ha_error"])
            finally:
                store.close()



    def test_v241_reliable_window_exit_and_sandbox_header_badge(self) -> None:
        import web_ui
        from zoneinfo import ZoneInfo

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_p = Path(tmpdir)
            store = local_storage.StateStore(tmp_p / "prana_exit.db")
            log_dir = tmp_p / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            devs, ents, areas, states = _sample_ha_registries()
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                store.upsert_device_state("bed", {
                    "device_name": "Спальня",
                    "is_on": True,
                    "speed": "medium",
                    "entity_mapping": {
                        "supply_fan": "fan.bed_supply",
                        "extract_fan": "fan.bed_extract",
                        "co2_sensor": "sensor.bed_co2",
                    },
                })
                rule = store.get_or_default_rule("bed", ensure_row=True)
                rule.update({"auto_co2": True, "window_start": "22:00", "window_end": "10:00", "min_hold_minutes": 30})
                store.upsert_rule("bed", rule)
                store.upsert_lookahead_state("bed", {"last_target_speed": "medium", "pending_window_off": False})

                bed_states = [
                    {"entity_id": "fan.bed_supply", "state": "on", "attributes": {"percentage": 50}},
                    {"entity_id": "fan.bed_extract", "state": "on", "attributes": {"percentage": 60}},
                    {"entity_id": "sensor.bed_co2", "state": "650", "attributes": {"unit_of_measurement": "ppm"}},
                ]
                tz = ZoneInfo("Europe/Podgorica")
                late_utc = datetime(2027, 1, 2, 11, 30, tzinfo=tz).astimezone(timezone.utc)

                with patch.object(local_storage, "LOCAL_LOG_DIR", str(log_dir)), patch.object(
                    gw, "fetch_registries", return_value=(devs, ents, areas)
                ), patch.object(gw, "get_states", return_value=bed_states), patch.object(
                    gw, "call_service", return_value=(True, {"ok": True, "status": 200})
                ) as m_call:
                    res1 = automation.run_cron_cycle(store, gw, now_utc=late_utc)
                    self.assertTrue(res1["ok"])
                    self.assertGreaterEqual(m_call.call_count, 1)

                    lh1 = store.get_lookahead_state("bed")
                    self.assertEqual(lh1.get("last_target_speed"), "__OUT_OF_WINDOW__")
                    self.assertTrue(bool(lh1.get("window_end_reached_at")))
                    self.assertTrue(bool(lh1.get("window_exit_handled_at")))
                    self.assertEqual(lh1.get("window_exit_status"), "missed_grace")

                    logs = local_storage.read_recent_logs(tail=50)
                    ev_r = [l for l in logs if l.get("event") == "window_end_reached"]
                    ev_h = [l for l in logs if l.get("event") == "window_exit_handled"]
                    self.assertEqual(len(ev_r), 1)
                    self.assertTrue((ev_r[0].get("details") or {}).get("missed_grace"))
                    self.assertEqual(len(ev_h), 1)
                    self.assertEqual((ev_h[0].get("details") or {}).get("status"), "missed_grace")

                    # Daytime manual ON when already __OUT_OF_WINDOW__ and exit handled -> stays passive
                    m_call.reset_mock()
                    day_utc = datetime(2027, 1, 2, 13, 0, tzinfo=tz).astimezone(timezone.utc)
                    res2 = automation.run_cron_cycle(store, gw, now_utc=day_utc)
                    self.assertTrue(res2["ok"])
                    m_call.assert_not_called()

                    # Entering active window clears markers
                    in_utc = datetime(2027, 1, 2, 22, 5, tzinfo=tz).astimezone(timezone.utc)
                    res3 = automation.run_cron_cycle(store, gw, now_utc=in_utc)
                    self.assertTrue(res3["ok"])
                    lh3 = store.get_lookahead_state("bed")
                    self.assertIsNone(lh3.get("window_end_reached_at"))
                    self.assertIsNone(lh3.get("window_exit_handled_at"))
                    self.assertEqual(lh3.get("window_exit_status"), "")

                hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}
                with patch.object(web_ui, "SANDBOX_MODE", True):
                    r_sb = runner.dispatch_http_request(store, gw, "GET", "/settings", query_params={"tab": "control"}, headers=hdrs)
                self.assertEqual(r_sb["statusCode"], 200)
                self.assertIn("(SB)", r_sb["body"])
                self.assertIn("background:#f59e0b", r_sb["body"])
                self.assertNotIn(">SANDBOX<", r_sb["body"])

                css_txt = (ADDON_DIR / "src" / "assets" / "app.css").read_text(encoding="utf-8")
                self.assertIn(".brand{display:flex;flex-wrap:wrap;", css_txt)
                self.assertIn("white-space:nowrap", css_txt)
            finally:
                store.close()


    def test_v242_api_rooms_includes_lookahead_and_rule(self) -> None:
        import base64
        import time as _t
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        def _b64u(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

        with tempfile.TemporaryDirectory() as tmpdir:
            store = local_storage.StateStore(Path(tmpdir) / "rooms_v242.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            try:
                store.upsert_device_state("bed", {"device_name": "Спальня", "is_on": True, "speed": "medium", "co2_ppm": 710.0})
                store.upsert_rule("bed", {**local_storage.default_regulation_rule("bed", "Спальня"), "window_start": "22:00", "window_end": "10:00"})
                store.upsert_lookahead_state("bed", {"last_target_speed": "medium", "last_eff_co2": 735.0})
                priv = Ed25519PrivateKey.generate()
                pub_b64 = _b64u(priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
                store.upsert_trusted_controller(kid="kid-v242", pubkey_b64=pub_b64, allowed_cidrs=["127.0.0.1/32"], label="SA")
                inst_uuid = local_storage.resolve_instance_uuid(str(store.db_path))
                hdr = _b64u(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": "kid-v242"}).encode("utf-8"))
                pld = _b64u(json.dumps({"iss": "climate-superadmin", "aud": inst_uuid, "iat": int(_t.time()), "exp": int(_t.time()) + 60, "jti": "jti-v242"}).encode("utf-8"))
                sig = _b64u(priv.sign(f"{hdr}.{pld}".encode("ascii")))
                res = runner.dispatch_http_request(
                    store, gw, "GET", "/api/v1/rooms",
                    headers={"Authorization": f"Bearer {hdr}.{pld}.{sig}"},
                    client_ip="127.0.0.1",
                )
                self.assertEqual(res["statusCode"], 200)
                data = json.loads(res["body"])
                self.assertTrue(data["ok"])
                self.assertEqual(len(data["rooms"]), 1)
                self.assertEqual(data["rooms"][0]["lookahead_state"]["last_target_speed"], "medium")
                self.assertEqual(data["rooms"][0]["rule"]["window_end"], "10:00")
                self.assertIn("log_health", data["rooms"][0])
                self.assertIn("components", data["rooms"][0])
                self.assertEqual(data["rooms_catalog"], [])
                self.assertEqual(data["room_sensors"], [])
                self.assertIsNone(data["weather"])
                store.set_weather_config({"source": "manual", "manual_temp_c": -2.5})
                pld2 = _b64u(json.dumps({"iss": "climate-superadmin", "aud": inst_uuid, "iat": int(_t.time()), "exp": int(_t.time()) + 60, "jti": "jti-v244-w"}).encode("utf-8"))
                sig2 = _b64u(priv.sign(f"{hdr}.{pld2}".encode("ascii")))
                res_w = runner.dispatch_http_request(
                    store, gw, "GET", "/api/v1/rooms",
                    headers={"Authorization": f"Bearer {hdr}.{pld2}.{sig2}"},
                    client_ip="127.0.0.1",
                )
                self.assertEqual(res_w["statusCode"], 200)
                dw = json.loads(res_w["body"])
                self.assertEqual(dw["weather"]["source"], "manual")
                self.assertEqual(dw["weather"]["outdoor_temp_c"], -2.5)
            finally:
                store.close()

if __name__ == "__main__":
    unittest.main()
# BUILD_END: bld-20270102T1024Z-8a3f2d1e | tests/test_smoke.py | bump expected version to 2.0.44 and verify weather in /api/v1/rooms
