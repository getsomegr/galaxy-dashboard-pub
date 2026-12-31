"""Close remaining scale-test gaps: mobile layout and a hung host."""

from __future__ import annotations

import base64
import json
import math
import os
import time
import unittest
from pathlib import Path

from tools.cdp import BrowserUnavailable, ChromeSession, find_chrome
from tools.tier1_smoke import _console_failures

from tests.scale_support import (
    ScaleServer,
    SilentTcpServer,
    fake_containers,
    fetch_all_services,
    machine_config,
    write_fixture_dir,
)
from tests.test_scale import ScaleHarness, assert_layout_ok

ARTIFACT_DIR = Path(os.environ.get("GALAXY_TEST_ARTIFACTS", "artifacts/scale-gaps"))
MOBILE_VIEWPORTS = ((390, 844), (360, 740))
MACHINE_COUNTS = (1, 3, 10)
SUN_DIAMETER_MOBILE = 78.0 * 0.62


def _save_screenshot(chrome: ChromeSession, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    result = chrome.call("Page.captureScreenshot", {"format": "png"})
    path.write_bytes(base64.b64decode(result["data"]))


class MobileLayoutGaps(ScaleHarness):
    @classmethod
    def setUpClass(cls):
        cls.chrome_bin = find_chrome()
        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)

    def _require_browser(self):
        if not self.chrome_bin:
            self.skipTest("no headless Chrome/Chromium binary found")

    def _boot(self, chrome: ChromeSession, url: str, width: int, height: int) -> None:
        chrome.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 2,
                "mobile": True,
            },
        )
        chrome.call("Emulation.setTouchEmulationEnabled", {"enabled": True})
        chrome.navigate(url)
        chrome.drain(0.8)
        ready = chrome.evaluate(
            """
            (async () => {
              const start = Date.now();
              while (Date.now() - start < 8000) {
                if (window.__g && window.__g.MACH) return true;
                await new Promise(r => setTimeout(r, 50));
              }
              return false;
            })()
            """
        )
        self.assertTrue(ready, "dashboard boot did not expose window.__g")

    def _wait_loaded(self, chrome: ChromeSession, expected: int) -> dict:
        return chrome.evaluate(
            f"""
            (async () => {{
              const start = Date.now();
              while (Date.now() - start < 10000) {{
                const g = window.__g;
                if (g && g.MACH) {{
                  const ids = Object.keys(g.MACH);
                  const loaded = ids.filter(k => g.MACH[k].loadedOnce || g.MACH[k].st === 'err' || g.MACH[k].st === 'ok');
                  if (ids.length === {expected} && loaded.length === {expected}) {{
                    return {{ids, port: !!(g.L && g.L.port), vw: g.L && g.L.VW, vh: g.L && g.L.VH}};
                  }}
                }}
                await new Promise(r => setTimeout(r, 50));
              }}
              return {{timeout: true, ids: Object.keys((window.__g && window.__g.MACH) || {{}})}};
            }})()
            """
        )

    def _open_and_measure(self, chrome: ChromeSession, count: int) -> dict:
        chrome.evaluate("window.__g.openAll()")
        return chrome.evaluate(
            f"""
            (async () => {{
              const start = Date.now();
              while (Date.now() - start < {5000 + count * 400}) {{
                const g = window.__g;
                const ids = Object.keys(g.MACH);
                if (g.S.open && ids.length === {count} && ids.every(k => g.SYS[k] && g.SYS[k].p > 0.85)) {{
                  const sys = g.L.sys;
                  const pos = ids.map(k => ({{
                    id: k,
                    x: sys[k].x,
                    y: sys[k].y,
                    sx: g.SYS[k].sx,
                    sy: g.SYS[k].sy,
                    p: g.SYS[k].p,
                  }}));
                  return {{
                    pos,
                    vw: g.L.VW,
                    vh: g.L.VH,
                    port: g.L.port,
                    open: g.S.open,
                    iw: window.innerWidth,
                    ih: window.innerHeight,
                  }};
                }}
                await new Promise(r => setTimeout(r, 50));
              }}
              const g = window.__g;
              return {{timeout: true, open: g.S.open, p: Object.fromEntries(Object.keys(g.SYS).map(k => [k, g.SYS[k].p]))}};
            }})()
            """
        )

    def _assert_on_screen(self, layout: dict) -> None:
        vw, vh = layout["vw"], layout["vh"]
        for item in layout["pos"]:
            self.assertGreaterEqual(item["x"], 0, item)
            self.assertLessEqual(item["x"], vw, item)
            self.assertGreaterEqual(item["y"], 0, item)
            self.assertLessEqual(item["y"], vh, item)
            self.assertGreaterEqual(item["sx"], 0, item)
            self.assertLessEqual(item["sx"], vw, item)
            self.assertGreaterEqual(item["sy"], 0, item)
            self.assertLessEqual(item["sy"], vh, item)

    def _zoom_and_check_apps(self, chrome: ChromeSession, machine_id: str, expected_apps: list[str]) -> dict:
        chrome.evaluate(f"window.__g.focusSys({json.dumps(machine_id)})")
        chrome.evaluate(
            """
            (() => {
              const chip = document.getElementById('chip');
              if (chip) chip.click();
              return true;
            })()
            """
        )
        return chrome.evaluate(
            f"""
            (async () => {{
              const start = Date.now();
              while (Date.now() - start < 6000) {{
                const g = window.__g;
                const panel = document.getElementById('panel');
                const body = document.getElementById('pbody');
                const wrap = document.getElementById('pw');
                const rows = [...body.querySelectorAll('.row[data-id]')].map(r => r.dataset.id);
                const visible = panel && wrap && getComputedStyle(panel).opacity !== '0' && !panel.classList.contains('closed');
                const panelBox = panel.getBoundingClientRect();
                const sheetSettled = visible && panelBox.top < innerHeight - 40 && Number(getComputedStyle(panel).opacity) > 0.95;
                if (g.S.focus === {json.dumps(machine_id)} && g.S.level >= 2 && sheetSettled && rows.length === {len(expected_apps)}) {{
                  const rowNodes = [...body.querySelectorAll('.row[data-id]')];
                  const seen = new Set();
                  const markVisible = () => {{
                    for (const r of rowNodes) {{
                      const b = r.getBoundingClientRect();
                      if (b.height > 0 && b.bottom > 0 && b.top < innerHeight) seen.add(r.dataset.id);
                    }}
                  }};
                  body.scrollTop = 0;
                  markVisible();
                  const visibleNow = [...seen];
                  const step = Math.max(40, Math.floor(body.clientHeight / 2) || 40);
                  for (let y = 0; y <= body.scrollHeight; y += step) {{
                    body.scrollTop = y;
                    markVisible();
                  }}
                  body.scrollTop = body.scrollHeight;
                  markVisible();
                  return {{
                    focus: g.S.focus,
                    level: g.S.level,
                    rows,
                    visible,
                    overflowY: getComputedStyle(body).overflowY,
                    scrollHeight: body.scrollHeight,
                    clientHeight: body.clientHeight,
                    scrolled: body.scrollTop,
                    visibleNow,
                    visibleAfterScroll: [...seen],
                    panelTop: panelBox.top,
                    text: body.innerText,
                  }};
                }}
                await new Promise(r => setTimeout(r, 50));
              }}
              const body = document.getElementById('pbody');
              return {{
                timeout: true,
                focus: window.__g && window.__g.S.focus,
                level: window.__g && window.__g.S.level,
                rows: [...body.querySelectorAll('.row[data-id]')].map(r => r.dataset.id),
                text: body.innerText,
                panelClass: document.getElementById('panel').className,
              }};
            }})()
            """
        )

    def _run_viewport(self, width: int, height: int, count: int) -> None:
        self._require_browser()
        machines = machine_config(count, via="local")
        containers_for = {m["id"]: fake_containers(m["id"], 8) for m in machines}
        srv = self.start(machines, containers_for, cache_ttl=5.0)
        api_apps = {}
        for machine in machines:
            status, data, _ = srv.get(f"/api/machine/{machine['id']}/services")
            self.assertEqual(status, 200)
            api_apps[machine["id"]] = [app["id"] for app in data["apps"]]
        try:
            with ChromeSession() as chrome:
                self._boot(chrome, srv.base + "/", width, height)
                snapshot = self._wait_loaded(chrome, count)
                self.assertFalse(snapshot.get("timeout"), snapshot)
                self.assertTrue(snapshot.get("port"), snapshot)
                layout = self._open_and_measure(chrome, count)
                self.assertFalse(layout.get("timeout"), layout)
                self.assertTrue(layout["open"])
                self.assertTrue(layout["port"])
                self.assertEqual(layout["iw"], width)
                self.assertEqual(layout["ih"], height)
                self.assertEqual(len(layout["pos"]), count)
                positions = [{"x": p["x"], "y": p["y"]} for p in layout["pos"]]
                assert_layout_ok(self, positions, layout["vw"], layout["vh"])
                self._assert_on_screen(layout)
                if count > 1:
                    for i, a in enumerate(layout["pos"]):
                        for b in layout["pos"][i + 1 :]:
                            dist = math.hypot(a["sx"] - b["sx"], a["sy"] - b["sy"])
                            self.assertGreaterEqual(dist, SUN_DIAMETER_MOBILE * 0.7, (a, b, dist))
                shot = ARTIFACT_DIR / f"mobile-{width}x{height}-{count}m-galaxy.png"
                _save_screenshot(chrome, shot)
                first = machines[0]["id"]
                zoomed = self._zoom_and_check_apps(chrome, first, api_apps[first])
                self.assertFalse(zoomed.get("timeout"), zoomed)
                self.assertEqual(zoomed["focus"], first)
                self.assertGreaterEqual(zoomed["level"], 2)
                self.assertTrue(zoomed["visible"])
                self.assertEqual(sorted(zoomed["rows"]), sorted(api_apps[first]))
                self.assertIn(zoomed["overflowY"], {"auto", "scroll", "overlay"})
                self.assertGreater(zoomed["scrollHeight"], 0)
                self.assertTrue(zoomed["visibleNow"], zoomed)
                self.assertEqual(sorted(zoomed["visibleAfterScroll"]), sorted(api_apps[first]))
                if zoomed["scrollHeight"] > zoomed["clientHeight"] + 1:
                    self.assertGreater(zoomed["scrolled"], 0)
                chrome.evaluate("document.getElementById('pbody').scrollTop = 0")
                chrome.drain(0.2)
                zoom_shot = ARTIFACT_DIR / f"mobile-{width}x{height}-{count}m-zoom.png"
                _save_screenshot(chrome, zoom_shot)
                failures = _console_failures(chrome.events)
                self.assertEqual(failures, [])
        except BrowserUnavailable as exc:
            self.skipTest(str(exc))

    def test_mobile_390x844_one_machine(self):
        self._run_viewport(390, 844, 1)

    def test_mobile_390x844_three_machines(self):
        self._run_viewport(390, 844, 3)

    def test_mobile_390x844_ten_machines(self):
        self._run_viewport(390, 844, 10)

    def test_mobile_360x740_one_machine(self):
        self._run_viewport(360, 740, 1)

    def test_mobile_360x740_three_machines(self):
        self._run_viewport(360, 740, 3)

    def test_mobile_360x740_ten_machines(self):
        self._run_viewport(360, 740, 10)


class HangingHostGaps(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fix = Path(self.tmp.name)
        self.hang = SilentTcpServer()
        self.addCleanup(self.hang.close)

    def test_hung_ssh_host_does_not_block_healthy_machines(self):
        machines = [
            {
                "id": "aurora",
                "label": "AURORA",
                "color": "#5eead4",
                "host": "192.0.2.11",
                "docker": {"via": "local", "host": "unix:///galaxy-fake/aurora.sock"},
            },
            {
                "id": "prism",
                "label": "PRISM",
                "color": "#4fc3ff",
                "host": "192.0.2.12",
                "docker": {"via": "local", "host": "unix:///galaxy-fake/prism.sock"},
            },
            {
                "id": "ember",
                "label": "EMBER",
                "color": "#a78bfa",
                "host": "127.0.0.1",
                "docker": {"via": "ssh", "user": "demo", "port": self.hang.port},
            },
        ]
        containers_for = {
            "aurora": fake_containers("aurora", 2),
            "prism": fake_containers("prism", 2),
            "ember": fake_containers("ember", 2),
        }
        write_fixture_dir(self.fix, machines, containers_for)
        cmd_timeout = 6.0
        ssh_connect_timeout = 3
        srv = ScaleServer(
            machines,
            self.fix,
            cache_ttl=0.01,
            cmd_timeout=cmd_timeout,
            ssh_connect_timeout=ssh_connect_timeout,
            fake_ssh=False,
        )
        self.addCleanup(srv.close)

        status, payload, machines_elapsed = srv.get("/api/machines")
        self.assertEqual(status, 200)
        self.assertEqual([m["id"] for m in payload["machines"]], ["aurora", "prism", "ember"])

        started = time.perf_counter()
        discovered = fetch_all_services(
            srv,
            ["aurora", "prism", "ember"],
            timeout=cmd_timeout + ssh_connect_timeout + 4,
        )
        wall = time.perf_counter() - started

        for mid in ("aurora", "prism"):
            item = discovered[mid]
            self.assertEqual(item["status"], 200)
            self.assertTrue(item["data"]["ok"])
            self.assertTrue(item["data"]["online"])
            self.assertEqual(len(item["data"]["containers"]), 2)
            self.assertLess(
                item["elapsed"],
                2.0,
                f"{mid} was blocked by the hung host: {item['elapsed']:.2f}s",
            )

        dead = discovered["ember"]
        self.assertEqual(dead["status"], 200)
        self.assertTrue(dead["data"]["ok"])
        self.assertFalse(dead["data"]["online"])
        self.assertEqual(dead["data"]["containers"], [])
        error = str(dead["data"].get("error") or "")
        self.assertTrue(error.strip())
        self.assertRegex(error, r"(?i)tim(e|ed) out|offline|failed|refused|reset|closed")
        self.assertLess(
            dead["elapsed"],
            cmd_timeout + 2.0,
            f"hung host exceeded production timeout: {dead['elapsed']:.2f}s",
        )
        self.assertLess(
            wall,
            cmd_timeout + 2.5,
            f"hung host stalled discovery: wall {wall:.2f}s timeout {cmd_timeout}s",
        )

        # Repeat healthy endpoints while the hung host is in flight.
        time.sleep(0.05)
        hung_started = time.perf_counter()
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=3) as pool:
            hung_fut = pool.submit(srv.get, "/api/machine/ember/services", cmd_timeout + 4)
            live_aurora = pool.submit(srv.get, "/api/machine/aurora/services", 5)
            live_prism = pool.submit(srv.get, "/api/machine/prism/services", 5)
            a_status, a_data, a_elapsed = live_aurora.result()
            p_status, p_data, p_elapsed = live_prism.result()
            d_status, d_data, d_elapsed = hung_fut.result()
        hung_wall = time.perf_counter() - hung_started

        self.assertEqual(a_status, 200)
        self.assertTrue(a_data["online"])
        self.assertLess(a_elapsed, 2.0)
        self.assertEqual(p_status, 200)
        self.assertTrue(p_data["online"])
        self.assertLess(p_elapsed, 2.0)
        self.assertEqual(d_status, 200)
        self.assertFalse(d_data["online"])
        self.assertLess(d_elapsed, cmd_timeout + 2.0)
        self.assertLess(hung_wall, cmd_timeout + 2.5)

        report = {
            "timeouts": {
                "cmd_timeout_s": cmd_timeout,
                "ssh_connect_timeout_s": ssh_connect_timeout,
                "stats_timeout_cap_s": 4.0,
            },
            "machines_ms": machines_elapsed * 1000.0,
            "parallel_wall_ms": wall * 1000.0,
            "aurora_ms": discovered["aurora"]["elapsed"] * 1000.0,
            "prism_ms": discovered["prism"]["elapsed"] * 1000.0,
            "ember_ms": discovered["ember"]["elapsed"] * 1000.0,
            "ember_error": error,
            "overlap_wall_ms": hung_wall * 1000.0,
            "overlap_aurora_ms": a_elapsed * 1000.0,
            "overlap_prism_ms": p_elapsed * 1000.0,
            "overlap_ember_ms": d_elapsed * 1000.0,
        }
        print("SCALE_GAP_TIMING hanging-host " + json.dumps(report, sort_keys=True), flush=True)


if __name__ == "__main__":
    unittest.main()
