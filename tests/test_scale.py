"""Scale tests for 0-10 fake machines. Run from the repo root."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tools.cdp import BrowserUnavailable, ChromeSession, find_chrome
from tools.tier1_smoke import _console_failures

from tests.scale_support import (
    LAYOUT_HTML,
    MACHINE_SPECS,
    ScaleServer,
    fake_containers,
    fetch_all_services,
    machine_config,
    summarize_timings,
    write_fixture_dir,
)

TIMINGS: dict[str, dict] = {}
N_REQUESTS = 11
SUN_DIAMETER = 78.0


def _extract_layout_fn() -> str:
    html = LAYOUT_HTML.read_text(encoding="utf-8")
    match = re.search(r"function layoutMachinePos\(n,cx,cy,rx,ry,port\)\{.*?\n\}", html, re.S)
    if not match:
        raise AssertionError("layoutMachinePos was not found in proto/index.html")
    return "const TAU=Math.PI*2;\n" + match.group(0)


def layout_positions(n: int, port: bool, cx: float, cy: float, rx: float, ry: float) -> list[dict]:
    script = (
        _extract_layout_fn()
        + f"\nconsole.log(JSON.stringify(layoutMachinePos({n},{cx},{cy},{rx},{ry},{str(port).lower()})));\n"
    )
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or "node layout evaluation failed")
    return json.loads(proc.stdout)


def assert_layout_ok(test: unittest.TestCase, positions: list[dict], width: float, height: float) -> None:
    test.assertEqual(len(positions), len({(round(p["x"], 3), round(p["y"], 3)) for p in positions}))
    for pos in positions:
        test.assertGreaterEqual(pos["x"], 0)
        test.assertLessEqual(pos["x"], width)
        test.assertGreaterEqual(pos["y"], 0)
        test.assertLessEqual(pos["y"], height)
    for i, a in enumerate(positions):
        for b in positions[i + 1 :]:
            dist = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
            test.assertGreater(dist, 1.0, "machine positions overlap")
            test.assertGreaterEqual(
                dist,
                SUN_DIAMETER * 0.55,
                f"machines too close: {dist:.1f}px",
            )


def record_timing(name: str, payload: dict) -> None:
    TIMINGS[name] = payload
    print(f"SCALE_TIMING {name} {json.dumps(payload, sort_keys=True)}", flush=True)


class ScaleHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fix = Path(self.tmp.name)

    def start(self, machines, containers_for, unreachable=None, **kwargs) -> ScaleServer:
        write_fixture_dir(self.fix, machines, containers_for, unreachable=unreachable)
        srv = ScaleServer(machines, self.fix, **kwargs)
        self.addCleanup(srv.close)
        return srv

    def time_endpoint(self, srv: ScaleServer, path: str, n: int = N_REQUESTS) -> dict:
        samples = []
        last = None
        for _ in range(n):
            status, data, elapsed = srv.get(path)
            self.assertEqual(status, 200)
            self.assertTrue(data.get("ok"))
            samples.append(elapsed)
            last = data
        summary = summarize_timings(samples)
        summary["path"] = path
        return summary, last


class DiscoveryScale(ScaleHarness):
    def _discover(self, count: int, containers_each: int = 2):
        machines = machine_config(count, via="local")
        containers_for = {m["id"]: fake_containers(m["id"], containers_each) for m in machines}
        srv = self.start(machines, containers_for, cache_ttl=5.0)
        status, payload, elapsed = srv.get("/api/machines")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual([m["id"] for m in payload["machines"]], [m["id"] for m in machines])
        discovered = fetch_all_services(srv, [m["id"] for m in machines])
        for machine in machines:
            item = discovered[machine["id"]]
            self.assertEqual(item["status"], 200)
            data = item["data"]
            self.assertTrue(data["ok"])
            self.assertTrue(data["online"])
            self.assertEqual(len(data["containers"]), containers_each)
            self.assertEqual(len(data["apps"]), containers_each)
            names = {c["name"] for c in data["containers"]}
            self.assertEqual(names, {c["name"] for c in containers_for[machine["id"]]})
        machines_timing, _ = self.time_endpoint(srv, "/api/machines")
        service_timings = {}
        for machine in machines:
            summary, _ = self.time_endpoint(srv, f"/api/machine/{machine['id']}/services")
            service_timings[machine["id"]] = summary
        record_timing(
            f"{count}-machines",
            {
                "machines_first_ms": elapsed * 1000.0,
                "machines": machines_timing,
                "services": service_timings,
                "discover_wall_ms": discovered["_wall"] * 1000.0,
            },
        )
        return srv, machines

    def test_one_machine_discovery(self):
        self._discover(1)

    def test_three_machines_discovery(self):
        self._discover(3)

    def test_ten_machines_discovery(self):
        self._discover(10)

    def test_zero_machines_api(self):
        srv = self.start([], {})
        status, payload, elapsed = srv.get("/api/machines")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["machines"], [])
        self.assertRegex(str(payload.get("message") or ""), r"(?i)no machines")
        timing, _ = self.time_endpoint(srv, "/api/machines")
        record_timing("0-machines", {"machines_first_ms": elapsed * 1000.0, "machines": timing})

    def test_one_machine_fifty_containers(self):
        machines = machine_config(1, via="local")
        containers_for = {"aurora": fake_containers("aurora", 50)}
        srv = self.start(machines, containers_for, cache_ttl=5.0)
        status, payload, _ = srv.get("/api/machines")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["machines"]), 1)
        status, data, elapsed = srv.get("/api/machine/aurora/services")
        self.assertEqual(status, 200)
        self.assertTrue(data["online"])
        self.assertEqual(len(data["containers"]), 50)
        self.assertEqual(len(data["apps"]), 50)
        machines_timing, _ = self.time_endpoint(srv, "/api/machines")
        services_timing, _ = self.time_endpoint(srv, "/api/machine/aurora/services")
        record_timing(
            "1-machine-50-containers",
            {
                "services_first_ms": elapsed * 1000.0,
                "machines": machines_timing,
                "services": services_timing,
            },
        )

    def test_unreachable_machine_does_not_hide_others(self):
        machines = machine_config(3, via="ssh")
        containers_for = {m["id"]: fake_containers(m["id"], 2) for m in machines}
        cmd_timeout = 1.2
        srv = self.start(
            machines,
            containers_for,
            unreachable={"ember": "timeout"},
            cmd_timeout=cmd_timeout,
            cache_ttl=0.01,
        )
        status, payload, _ = srv.get("/api/machines")
        self.assertEqual(status, 200)
        self.assertEqual([m["id"] for m in payload["machines"]], ["aurora", "prism", "ember"])

        started = time.perf_counter()
        discovered = fetch_all_services(srv, ["aurora", "prism", "ember"], timeout=cmd_timeout + 4)
        wall = time.perf_counter() - started

        for mid in ("aurora", "prism"):
            data = discovered[mid]["data"]
            self.assertEqual(discovered[mid]["status"], 200)
            self.assertTrue(data["online"])
            self.assertEqual(len(data["containers"]), 2)

        dead = discovered["ember"]["data"]
        self.assertEqual(discovered["ember"]["status"], 200)
        self.assertTrue(dead["ok"])
        self.assertFalse(dead["online"])
        self.assertEqual(dead["containers"], [])
        self.assertTrue(str(dead.get("error") or "").strip())
        self.assertLess(
            wall,
            cmd_timeout * 2.4,
            f"dead host stalled discovery: wall {wall:.2f}s timeout {cmd_timeout}s",
        )

        machines_timing, _ = self.time_endpoint(srv, "/api/machines")
        live_timing, _ = self.time_endpoint(srv, "/api/machine/aurora/services")
        dead_samples = []
        for _ in range(3):
            # expire cache
            time.sleep(0.02)
            status, data, elapsed = srv.get("/api/machine/ember/services", timeout=cmd_timeout + 4)
            self.assertEqual(status, 200)
            self.assertFalse(data["online"])
            dead_samples.append(elapsed)
        record_timing(
            "unreachable-ember",
            {
                "timeouts": {
                    "cmd_timeout_s": cmd_timeout,
                    "default_cmd_timeout_s": 6.0,
                    "default_ssh_connect_timeout_s": 3,
                    "stats_timeout_cap_s": 4.0,
                },
                "parallel_wall_ms": wall * 1000.0,
                "machines": machines_timing,
                "live_services": live_timing,
                "dead_services": summarize_timings(dead_samples),
            },
        )


class LayoutScale(unittest.TestCase):
    def test_layout_one_three_ten_landscape(self):
        for n in (1, 3, 10):
            with self.subTest(n=n):
                pos = layout_positions(n, False, 525, 480, 295, 230)
                self.assertEqual(len(pos), n)
                assert_layout_ok(self, pos, 1600, 900)

    def test_layout_one_three_ten_portrait(self):
        for n in (1, 3, 10):
            with self.subTest(n=n):
                pos = layout_positions(n, True, 260, 400, 134, 200)
                self.assertEqual(len(pos), n)
                assert_layout_ok(self, pos, 520, 900)

    def test_layout_zero_is_empty(self):
        self.assertEqual(layout_positions(0, False, 525, 480, 295, 230), [])


class BrowserScale(ScaleHarness):
    @classmethod
    def setUpClass(cls):
        cls.chrome_bin = find_chrome()

    def _require_browser(self):
        if not self.chrome_bin:
            self.skipTest("no headless Chrome/Chromium binary found")

    def _open_galaxy(self, chrome: ChromeSession, url: str) -> None:
        chrome.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1600, "height": 900, "deviceScaleFactor": 1, "mobile": False},
        )
        chrome.navigate(url)
        chrome.drain(1.0)
        ready = chrome.evaluate(
            """
            (async () => {
              const start = Date.now();
              while (Date.now() - start < 8000) {
                if (window.__g && Array.isArray(window.__g.S ? Object.keys(window.__g.MACH) : null)) {
                  return true;
                }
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
                    return {{
                      ids,
                      states: Object.fromEntries(ids.map(k => [k, {{st: g.MACH[k].st, err: g.MACH[k].err, apps: g.MACH[k].order.length}}])),
                      sys: g.L && g.L.sys,
                      errors: [...(window.__frames ? [] : [])],
                    }};
                  }}
                }}
                await new Promise(r => setTimeout(r, 50));
              }}
              const g = window.__g || {{}};
              return {{timeout: true, ids: Object.keys(g.MACH || {{}}), mach: g.MACH}};
            }})()
            """
        )

    def _ui_scenario(self, count: int, containers_each: int = 2):
        self._require_browser()
        machines = machine_config(count, via="local")
        containers_for = {m["id"]: fake_containers(m["id"], containers_each) for m in machines}
        srv = self.start(machines, containers_for, cache_ttl=5.0)
        try:
            with ChromeSession() as chrome:
                self._open_galaxy(chrome, srv.base + "/")
                snapshot = self._wait_loaded(chrome, count)
                self.assertFalse(snapshot.get("timeout"), snapshot)
                self.assertEqual(sorted(snapshot["ids"]), sorted(m["id"] for m in machines))
                chrome.evaluate("window.__g.openAll()")
                layout = chrome.evaluate(
                    f"""
                    (async () => {{
                      const start = Date.now();
                      while (Date.now() - start < {4000 + count * 400}) {{
                        const g = window.__g;
                        const ids = Object.keys(g.MACH);
                        if (g.S.open && ids.length === {count} && ids.every(k => g.SYS[k] && g.SYS[k].p > 0.85)) {{
                          const sys = g.L.sys;
                          const pos = ids.map(k => ({{id: k, x: sys[k].x, y: sys[k].y, sx: g.SYS[k].sx, sy: g.SYS[k].sy, p: g.SYS[k].p}}));
                          return {{pos, vw: g.L.VW, vh: g.L.VH, open: g.S.open, level: g.S.level}};
                        }}
                        await new Promise(r => setTimeout(r, 50));
                      }}
                      const g = window.__g;
                      return {{timeout: true, open: g.S.open, p: Object.fromEntries(Object.keys(g.SYS).map(k => [k, g.SYS[k].p]))}};
                    }})()
                    """
                )
                self.assertFalse(layout.get("timeout"), layout)
                self.assertTrue(layout["open"])
                self.assertEqual(len(layout["pos"]), count)
                positions = [{"x": p["x"], "y": p["y"]} for p in layout["pos"]]
                assert_layout_ok(self, positions, layout["vw"], layout["vh"])
                for item in layout["pos"]:
                    self.assertGreater(item["p"], 0.5, item)

                first = machines[0]["id"]
                chrome.evaluate(f"window.__g.focusSys({json.dumps(first)})")
                chrome.drain(1.0)
                zoomed = chrome.evaluate(
                    f"""
                    (() => {{
                      const g = window.__g;
                      const panel = document.getElementById('pbody');
                      const rows = [...panel.querySelectorAll('.row[data-id]')].map(r => r.dataset.id);
                      return {{
                        focus: g.S.focus,
                        level: g.S.level,
                        apps: g.MACH[{json.dumps(first)}].order.map(a => a.id),
                        rows,
                        text: panel.innerText,
                      }};
                    }})()
                    """
                )
                self.assertEqual(zoomed["focus"], first)
                self.assertGreaterEqual(zoomed["level"], 2)
                self.assertEqual(len(zoomed["apps"]), containers_each)
                self.assertEqual(sorted(zoomed["rows"]), sorted(zoomed["apps"]))
                failures = _console_failures(chrome.events)
                self.assertEqual(failures, [])
        except BrowserUnavailable as exc:
            self.skipTest(str(exc))

    def test_ui_one_machine(self):
        self._ui_scenario(1)

    def test_ui_three_machines(self):
        self._ui_scenario(3)

    def test_ui_ten_machines(self):
        self._ui_scenario(10)

    def test_ui_zero_machines_plain_message(self):
        self._require_browser()
        srv = self.start([], {})
        try:
            with ChromeSession() as chrome:
                self._open_galaxy(chrome, srv.base + "/")
                chrome.evaluate("window.__g.openAll()")
                chrome.drain(0.8)
                status, payload, _ = srv.get("/api/machines")
                self.assertEqual(status, 200)
                self.assertEqual(payload["machines"], [])
                text = chrome.evaluate("document.getElementById('pbody').innerText")
                self.assertRegex(text, r"(?i)no machines")
                failures = _console_failures(chrome.events)
                self.assertEqual(failures, [])
        except BrowserUnavailable as exc:
            self.skipTest(str(exc))

    def test_ui_fifty_containers_app_list(self):
        self._ui_scenario(1, containers_each=50)
        # usability: panel lists every app; layout already checked in _ui_scenario

    def test_ui_unreachable_shows_plain_error(self):
        self._require_browser()
        machines = machine_config(3, via="ssh")
        containers_for = {m["id"]: fake_containers(m["id"], 2) for m in machines}
        srv = self.start(
            machines,
            containers_for,
            unreachable={"ember": "error"},
            cmd_timeout=2.0,
        )
        try:
            with ChromeSession() as chrome:
                self._open_galaxy(chrome, srv.base + "/")
                snapshot = self._wait_loaded(chrome, 3)
                self.assertFalse(snapshot.get("timeout"), snapshot)
                self.assertEqual(snapshot["states"]["aurora"]["st"], "ok")
                self.assertEqual(snapshot["states"]["prism"]["st"], "ok")
                self.assertEqual(snapshot["states"]["ember"]["st"], "err")
                chrome.evaluate("window.__g.openAll()")
                chrome.evaluate("window.__g.focusSys('ember')")
                chrome.drain(0.8)
                text = chrome.evaluate("document.getElementById('pbody').innerText")
                self.assertRegex(text, r"(?i)unreachable")
                self.assertTrue(snapshot["states"]["ember"]["err"])
                failures = _console_failures(chrome.events)
                self.assertEqual(failures, [])
        except BrowserUnavailable as exc:
            self.skipTest(str(exc))


if __name__ == "__main__":
    unittest.main()
