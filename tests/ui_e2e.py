# FILE_BUILD: bld-20261230T1325Z-e2e1c2d3 | tests/ui_e2e.py
"""Headless browser UI E2E smoke tests for Prana Local Bridge."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "prana_local_bridge" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

os.environ.setdefault("DEBUG", "false")
os.environ.setdefault("TZ_NAME", "Europe/Podgorica")

from playwright.sync_api import sync_playwright  # noqa: E402

import config  # noqa: E402
import ha_client  # noqa: E402
import local_auth  # noqa: E402
import local_storage  # noqa: E402
import runner  # noqa: E402


class _MockGateway(ha_client.DeviceGateway):
    def __init__(self) -> None:
        super().__init__(ha_url="http://ha.local:8123", ha_token="mock")

    def list_available_devices(self) -> dict[str, Any]:
        return {
            "ha_loaded": True,
            "prana_devices": [{"ha_device_id": "ha_p1", "name": "Prana Bedroom", "area_name": "Bedroom", "entities": {}, "needs_mapping": False}],
            "co2_devices": [{"ha_device_id": "ha_s1", "name": "CO2 Bedroom", "area_name": "Bedroom", "entities": {}, "needs_mapping": False}],
            "areas": [{"area_id": "bedroom", "name": "Bedroom"}],
        }

    def get_states(self) -> list[dict[str, Any]]:
        return [
            {"entity_id": "sensor.bed_co2", "state": "650", "attributes": {"device_class": "carbon_dioxide"}},
        ]


def run_e2e() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        store = local_storage.StateStore(Path(tmpdir) / "e2e.db")
        gw = _MockGateway()
        store.set_onboarding_dismissed(True)
        store.upsert_device_state("bed", {
            "device_name": "Bedroom",
            "prana_ha_device_id": "ha_p1",
            "prana_ha_device_name": "Prana Bedroom",
            "sensor_ha_device_id": "ha_s1",
            "sensor_ha_device_name": "CO2 Bedroom",
            "co2_ppm": 650.0,
            "temp_c": 21.0,
        })
        store.upsert_rule("bed", local_storage.default_regulation_rule("bed", "Bedroom"))
        cron_status: dict[str, Any] = {"last_cron_at": "2026-12-22T12:00:00Z", "last_cron_ok": True}
        if True:
            handler_cls = runner.make_http_handler(store, gw, cron_status)
            server = ThreadingHTTPServer(("localhost", 0), handler_cls)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base_url = f"http://localhost:{port}"
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    ctx = browser.new_context(permissions=["clipboard-write"])
                    ctx.add_cookies([{"name": config.SETTINGS_COOKIE_NAME, "value": local_auth.create_session_token(), "url": base_url}])
                    page = ctx.new_page()
                    page_errors: list[str] = []
                    console_errors: list[str] = []
                    bad_responses: list[str] = []
                    recent_requests: list[str] = []
                    asset_checks: dict[str, dict[str, str]] = {}
                    close_onclick = ""
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                    def _on_response(resp: Any) -> None:
                        u = resp.url
                        recent_requests.append(f"{resp.request.method} {resp.status} {u}")
                        if len(recent_requests) > 15:
                            recent_requests.pop(0)
                        if resp.status >= 400 and not u.endswith(("/favicon.ico", "/prana.ico", "/prana-192.png")):
                            bad_responses.append(f"{resp.status} {u}")
                        if "/assets/app.js" in u or "/assets/app.css" in u:
                            asset_checks[u] = {"status": str(resp.status), "cache_control": str(resp.headers.get("cache-control") or "")}

                    page.on("response", _on_response)
                    try:
                        page.goto(f"{base_url}/settings?tab=control&device_id=bed", wait_until="networkidle")
                        assert asset_checks, "No app.js/app.css requests captured"
                        for u, meta in asset_checks.items():
                            assert meta["status"] == "200", f"Bad asset status: {u} {meta}"
                            assert "v=dev" not in u, f"Unexpected v=dev in {u}"
                            assert "no-cache" in meta["cache_control"].lower(), f"Missing no-cache: {u} {meta}"
                        assert page.locator(".wrap.wrap-narrow").count() == 1, "Control tab must use wrap-narrow"
                        for tab_href in ("tab=history", "tab=settings"):
                            page.locator(f".tabs a[href*='{tab_href}']").first.click()
                            page.wait_for_load_state("networkidle")
                        assert page.locator(".wrap").count() == 1 and page.locator(".wrap.wrap-narrow").count() == 0, "Settings tab must use wide .wrap"
                        for sec in ("section=devices", "section=profiles", "section=weather", "section=system"):
                            page.locator(f"a.settings-menu-item[href*='{sec}']").first.click()
                            page.wait_for_load_state("networkidle")
                            if sec == "section=devices":
                                page.locator("a[href*='device_id=bed']").first.click()
                                page.wait_for_load_state("networkidle")
                                assert page.locator(".breadcrumbs .bc-cur").inner_text().strip() == "Bedroom"
                                page.locator(".breadcrumbs a[href*='section=devices']").first.click()
                                page.wait_for_load_state("networkidle")
                            elif sec == "section=system":
                                dl_link = page.locator("a[href*='/api/v1/logs?download=1']")
                                assert dl_link.is_visible(), "Logs download link missing"
                                dl_resp = page.request.get(f"{base_url}/api/v1/logs?download=1")
                                assert dl_resp.status == 200, f"Logs download failed: {dl_resp.status}"
                                page.locator("form button:has-text('Сгенерировать код привязки')").click()
                                page.locator("#pairCodeModal").wait_for(state="visible", timeout=3000)
                                page.locator("#copyPairCodeBtn").click()
                                page.wait_for_function(
                                    "() => (document.getElementById('copyPairCodeBtn')?.textContent || '').trim() === 'Скопировано'",
                                    timeout=3000,
                                )
                                close_onclick = page.locator("#pairCodeModal button:has-text('Закрыть')").get_attribute("onclick") or ""
                                page.locator("#pairCodeModal button:has-text('Закрыть')").click()
                                page.locator("#pairCodeModal").wait_for(state="detached", timeout=3000)
                                page.wait_for_function("() => !window.location.search.includes('pair_code=')", timeout=3000)
                            page.locator(".breadcrumbs a[href*='tab=settings']").first.click()
                            page.wait_for_load_state("networkidle")
                        assert not page_errors, f"Page errors: {page_errors}"
                        assert not console_errors, f"Console errors: {console_errors}"
                        assert not bad_responses, f"Bad HTTP responses: {bad_responses}"
                    except Exception:
                        try:
                            loc_href = page.evaluate('() => window.location.href')
                            modal_cnt = page.locator('#pairCodeModal').count()
                            body_txt = page.evaluate("() => (document.body?.innerText || '').slice(0, 400)")
                        except Exception as diag_exc:
                            loc_href, modal_cnt, body_txt = f'<eval err: {diag_exc}>', -1, ''
                        print('=== PRANA E2E FAILURE DIAGNOSTICS ===', flush=True)
                        print(f'page.url={page.url} window.location.href={loc_href} pairCodeModal_count={modal_cnt}', flush=True)
                        print(f'close_onclick={close_onclick!r}', flush=True)
                        print(f'page_errors={page_errors}', flush=True)
                        print(f'console_errors={console_errors}', flush=True)
                        print(f'bad_responses={bad_responses}', flush=True)
                        print(f'recent_requests={recent_requests}', flush=True)
                        print(f'body_snippet={body_txt!r}', flush=True)
                        raise
                    finally:
                        browser.close()
            finally:
                server.shutdown()


if __name__ == "__main__":
    run_e2e()
    print("Prana UI E2E smoke test passed.")
# BUILD_END: bld-20261230T1325Z-e2e1c2d3 | tests/ui_e2e.py | add browser diagnostics dump on E2E failure
