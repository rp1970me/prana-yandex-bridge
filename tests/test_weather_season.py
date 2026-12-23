# FILE_BUILD: bld-20261223T1545Z-6f2a8c1e | tests/test_weather_season.py
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "prana_local_bridge" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

os.environ.setdefault("TZ_NAME", "Europe/Podgorica")
os.environ.setdefault("DEBUG", "false")

import automation
import config
import ha_client
import local_auth
import local_storage
import runner


class PranaWeatherSeasonTests(unittest.TestCase):
    def _make_gw(self, fake_states: dict[str, dict]) -> ha_client.DeviceGateway:
        gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
        gw.get_states = lambda: list(fake_states.values())
        gw.list_available_devices = lambda: {
            "prana_devices": [],
            "co2_devices": [],
            "areas": [],
            "weather_entities": [],
            "temperature_sensors": [
                {"entity_id": "sensor.outdoor_ok", "name": "Outdoor", "state": "10.0", "temperature": 10.0}
            ],
        }

        def _fake_call(domain: str, service: str, payload: dict):
            eid = payload.get("entity_id", "")
            if domain == "switch" and eid in fake_states:
                fake_states[eid]["state"] = "on" if service == "turn_on" else "off"
            elif domain == "fan" and eid in fake_states and service == "turn_on" and "percentage" in payload:
                fake_states[eid]["state"] = "on"
                fake_states[eid]["attributes"]["percentage"] = payload["percentage"]
            elif domain == "fan" and eid in fake_states and service == "turn_off":
                fake_states[eid]["state"] = "off"
            return True, {"status": 200, "elapsed_ms": 5.0}

        gw.call_service = _fake_call
        return gw

    def _seed_room(self, store: local_storage.StateStore) -> None:
        store.upsert_device_state(
            "cab",
            {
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
            },
        )
        store.upsert_rule(
            "cab",
            {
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
            },
        )

    def test_season_mmdd_boundaries_and_auto_fallback(self) -> None:
        sc = {
            "mode": "auto",
            "winter_start": "10-15",
            "winter_end": "04-14",
            "summer_start": "04-15",
            "summer_end": "10-14",
        }
        for mm, dd, exp in (
            (10, 14, "summer"),
            (10, 15, "winter"),
            (12, 31, "winter"),
            (1, 1, "winter"),
            (4, 14, "winter"),
            (4, 15, "summer"),
        ):
            eff, _ = local_storage.resolve_effective_season(sc, datetime(2026, mm, dd, 12, 0, tzinfo=timezone.utc))
            self.assertEqual(eff, exp, f"Failed for {mm:02d}-{dd:02d}")

        eff_manual_w, _ = local_storage.resolve_effective_season({**sc, "mode": "winter"}, datetime(2026, 7, 15, tzinfo=timezone.utc))
        self.assertEqual(eff_manual_w, "winter")
        eff_manual_s, _ = local_storage.resolve_effective_season({**sc, "mode": "summer"}, datetime(2026, 1, 15, tzinfo=timezone.utc))
        self.assertEqual(eff_manual_s, "summer")

        eff_empty, note_empty = local_storage.resolve_effective_season({"mode": "auto"}, datetime(2026, 1, 15, tzinfo=timezone.utc))
        self.assertIsNone(eff_empty)
        self.assertIn("не заданы", note_empty)

    def test_heater_and_winter_hysteresis_2c(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = local_storage.StateStore(Path(tmp) / "hyst.db")
            fake_states = {
                "fan.cab_supply": {"entity_id": "fan.cab_supply", "state": "on", "attributes": {"percentage": 20}},
                "fan.cab_extract": {"entity_id": "fan.cab_extract", "state": "on", "attributes": {"percentage": 30}},
                "switch.cab_heater": {"entity_id": "switch.cab_heater", "state": "off"},
                "switch.cab_winter": {"entity_id": "switch.cab_winter", "state": "off"},
                "switch.cab_bound": {"entity_id": "switch.cab_bound", "state": "off"},
                "sensor.cab_co2": {"entity_id": "sensor.cab_co2", "state": "550"},
                "sensor.cab_temp": {"entity_id": "sensor.cab_temp", "state": "22.0"},
                "sensor.outdoor_ok": {"entity_id": "sensor.outdoor_ok", "state": "-1.0", "attributes": {"device_class": "temperature"}},
            }
            gw = self._make_gw(fake_states)
            try:
                self._seed_room(store)
                store.set_season_config({"mode": "auto"})  # empty dates -> speed mods skipped, device_ctrl still works
                store.set_weather_config({
                    "source": "sensor",
                    "entity_id": "sensor.outdoor_ok",
                    "device_ctrl_enabled": True,
                    "heater_below_c": 5.0,
                    "winter_below_c": 0.0,
                })

                # -1.0 C -> both heater and winter turn ON
                automation.run_cron_cycle(store, gw)
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "on")
                self.assertEqual(fake_states["switch.cab_winter"]["state"], "on")

                # 1.0 C -> deadband for winter [0.0, 2.0) -> winter stays ON, heater stays ON
                fake_states["sensor.outdoor_ok"]["state"] = "1.0"
                automation.run_cron_cycle(store, gw)
                self.assertEqual(fake_states["switch.cab_winter"]["state"], "on")
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "on")

                # 2.0 C -> winter >= 0.0 + 2.0 turns OFF; heater in deadband [5.0, 7.0) at 6.0 stays ON
                fake_states["sensor.outdoor_ok"]["state"] = "2.0"
                automation.run_cron_cycle(store, gw)
                self.assertEqual(fake_states["switch.cab_winter"]["state"], "off")
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "on")

                fake_states["sensor.outdoor_ok"]["state"] = "6.0"
                automation.run_cron_cycle(store, gw)
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "on")

                # 7.0 C -> heater >= 5.0 + 2.0 turns OFF
                fake_states["sensor.outdoor_ok"]["state"] = "7.0"
                automation.run_cron_cycle(store, gw)
                self.assertEqual(fake_states["switch.cab_heater"]["state"], "off")
            finally:
                store.close()

    def test_summer_limit_comfort_conflict_and_black_override(self) -> None:
        rule = {
            **local_storage.default_regulation_rule("cab", "Кабинет"),
            "speed_black": "turbo",
        }
        # Summer + heat: high -> medium (step=1, min=low)
        spd, rsn = automation._apply_weather_speed_adjustments(
            "high",
            "red",
            "red",
            rule,
            {"limit_enabled": True, "limit_summer_above_c": 28.0, "limit_step": 1, "limit_min_speed": "low"},
            32.0,
            "summer",
        )
        self.assertEqual((spd, rsn), ("medium", "weather_limit"))

        # Summer + cool: low -> high (step=2, max=high)
        spd2, rsn2 = automation._apply_weather_speed_adjustments(
            "low",
            "green",
            "green",
            rule,
            {"comfort_enabled": True, "comfort_summer_below_c": 20.0, "comfort_step": 2, "comfort_max_speed": "high"},
            16.0,
            "summer",
        )
        self.assertEqual((spd2, rsn2), ("high", "weather_comfort"))

        # Conflict: both limit and comfort match -> limit wins
        spd3, rsn3 = automation._apply_weather_speed_adjustments(
            "medium",
            "yellow",
            "yellow",
            rule,
            {
                "limit_enabled": True,
                "limit_summer_above_c": 20.0,
                "limit_step": 1,
                "limit_min_speed": "quiet",
                "comfort_enabled": True,
                "comfort_summer_below_c": 25.0,
                "comfort_step": 1,
                "comfort_max_speed": "high",
            },
            22.0,
            "summer",
        )
        self.assertEqual((spd3, rsn3), ("low", "weather_limit"))

        # Black level breaks all limits
        spd4, rsn4 = automation._apply_weather_speed_adjustments(
            "high",
            "black",
            "black",
            rule,
            {"limit_enabled": True, "limit_summer_above_c": 28.0, "limit_step": 2, "limit_min_speed": "quiet"},
            35.0,
            "summer",
        )
        self.assertEqual((spd4, rsn4), ("turbo", "black_override"))

    def test_sensor_filter_weather_ignore_preserve_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = local_storage.StateStore(Path(tmp) / "flt.db")
            gw = ha_client.DeviceGateway(ha_url="http://ha.local:8123", ha_token="tok")
            auth_hdrs = {"Cookie": f"{config.SETTINGS_COOKIE_NAME}={local_auth.create_session_token()}"}
            try:
                gw.fetch_registries = lambda: ([], [], [])
                gw.get_states = lambda: [
                    {
                        "entity_id": "sensor.outdoor_ok",
                        "state": "11.5",
                        "attributes": {"device_class": "temperature", "unit_of_measurement": "°C", "friendly_name": "Street"},
                    },
                    {
                        "entity_id": "sensor.cpu_temperature",
                        "state": "52.0",
                        "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
                    },
                    {
                        "entity_id": "sensor.diag_temp",
                        "state": "38.0",
                        "attributes": {"device_class": "temperature", "unit_of_measurement": "°C", "entity_category": "diagnostic"},
                    },
                    {
                        "entity_id": "sensor.prana_inside_temperature",
                        "state": "22.0",
                        "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
                    },
                    {
                        "entity_id": "sensor.bad_unit_temperature",
                        "state": "15.0",
                        "attributes": {"device_class": "temperature", "unit_of_measurement": "%"},
                    },
                ]
                cat = gw.list_available_devices()
                ids = [x["entity_id"] for x in cat["temperature_sensors"]]
                self.assertEqual(ids, ["sensor.outdoor_ok"])

                # Save weather settings, then toggle weather_ignore=1 -> preserves last_source, entity_id, thresholds
                r1 = runner.dispatch_http_request(
                    store,
                    gw,
                    "POST",
                    "/settings",
                    headers=auth_hdrs,
                    body_text=(
                        "action=save_weather&weather_source=sensor&weather_sensor_entity=sensor.outdoor_ok"
                        "&weather_device_ctrl_enabled=1&weather_heater_below_c=4.5&weather_winter_below_c=-1.5"
                        "&weather_limit_enabled=1&weather_limit_winter_below_c=-7.0&weather_limit_summer_above_c=30.0"
                        "&weather_limit_step=2&weather_limit_min_speed=low"
                        "&weather_comfort_enabled=1&weather_comfort_winter_above_c=6.0&weather_comfort_summer_below_c=19.0"
                        "&weather_comfort_step=1&weather_comfort_max_speed=high"
                    ),
                )
                self.assertEqual(r1["statusCode"], 303)

                r2 = runner.dispatch_http_request(
                    store,
                    gw,
                    "POST",
                    "/settings",
                    headers=auth_hdrs,
                    body_text="action=save_weather&weather_ignore=1",
                )
                self.assertEqual(r2["statusCode"], 303)
                w_ign = store.get_weather_config()
                self.assertEqual(w_ign["source"], "none")
                self.assertEqual(w_ign["last_source"], "sensor")
                self.assertEqual(w_ign["entity_id"], "sensor.outdoor_ok")
                self.assertEqual(w_ign["heater_below_c"], 4.5)
                self.assertEqual(w_ign["limit_min_speed"], "low")

                # Backup & restore preserves season and weather configs
                store.set_season_config({
                    "mode": "winter",
                    "winter_start": "10-15",
                    "winter_end": "04-14",
                    "summer_start": "04-15",
                    "summer_end": "10-14",
                })
                bkp = store.export_all_settings_backup()
                store.set_season_config({"mode": "auto", "winter_start": "", "winter_end": "", "summer_start": "", "summer_end": ""})
                store.set_weather_config({"source": "none", "entity_id": "", "heater_below_c": 1.0})
                store.import_all_settings_backup(bkp)
                sc_rest = store.get_season_config()
                wc_rest = store.get_weather_config()
                self.assertEqual(sc_rest["mode"], "winter")
                self.assertEqual(sc_rest["winter_start"], "10-15")
                self.assertEqual(wc_rest["entity_id"], "sensor.outdoor_ok")
                self.assertEqual(wc_rest["heater_below_c"], 4.5)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
# BUILD_END: bld-20261223T1545Z-6f2a8c1e | tests/test_weather_season.py | dense weather, hysteresis, season boundaries, sensor filter, and backup tests
