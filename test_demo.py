"""Run from the repository root with python -m unittest -v."""

import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import launch
import server


class DemoEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).parent / "demo" / "demo-data.json"
        cls.machines = json.loads(fixture.read_text(encoding="utf-8"))["machines"]
        handler = server.make_handler(launch.DemoService(cls.machines))
        handler.log_message = lambda *args: None
        cls.http = server.ReusableThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.addClassCleanup(cls.http.server_close)
        thread = threading.Thread(target=cls.http.serve_forever, args=(0.05,))
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.http.shutdown)

    def get(self, path, status=200):
        with closing(HTTPConnection(*self.http.server_address, timeout=5)) as client:
            client.request("GET", path)
            response = client.getresponse()
            self.assertEqual(response.status, status)
            data = json.load(response)
            self.assertIs(data["ok"], status == 200)
            return data

    def test_fixture_machines(self):
        machines = self.get("/api/machines")["machines"]
        self.assertCountEqual([m["label"] for m in machines], ["AURORA", "PRISM", "EMBER"])
        self.assertCountEqual(machines, [
            dict(id=m["id"], label=m["label"], color=m["color"], via="demo")
            for m in self.machines
        ])

    def test_services_and_projects(self):
        for machine in self.machines:
            with self.subTest(machine=machine["id"]):
                data = self.get(f"/api/machine/{machine['id']}/services")
                self.assertEqual(data["machine"]["id"], machine["id"])
                self.assertEqual(data["host_stats"], machine["host_stats"])
                self.assertCountEqual(data["containers"], machine["containers"])
                projects = {c["compose_project"] or c["name"] for c in machine["containers"]}
                self.assertCountEqual([app["id"] for app in data["apps"]], projects)

    def test_container_detail_and_alias(self):
        for machine in self.machines:
            container = machine["containers"][0]
            for route in ("service", "container"):
                with self.subTest(machine=machine["id"], route=route):
                    data = self.get(f"/api/machine/{machine['id']}/{route}/{container['name']}")
                    self.assertEqual({key: data[key] for key in container}, container)

    def test_unknown_machine_returns_404(self):
        for route in ("services", "service/example", "container/example"):
            with self.subTest(route=route):
                data = self.get(f"/api/machine/unknown/{route}", 404)
                self.assertEqual(data["error"], "unknown machine")

    def test_demo_constellation_is_empty(self):
        data = self.get("/api/constellation")
        self.assertEqual(data["deps"], [])
        self.assertEqual(data["labels"], {})


class LauncherConfig(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "config.json"
        self.config.write_text("{", encoding="utf-8")
        env = patch.dict(os.environ, CONFIG_PATH=str(self.config), GALAXY_DEMO="0", clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_demo_skips_malformed_config(self):
        os.environ["GALAXY_DEMO"] = "1"
        with patch.object(server, "load_config") as load_config, \
                patch.object(server, "ReusableThreadingHTTPServer") as http, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(launch.main(), 0)
            load_config.assert_not_called()
            http.return_value.__enter__.return_value.serve_forever.assert_called_once()
            handler = http.call_args.args[1]
            self.assertIsInstance(handler.service, launch.DemoService)

    def test_configured_mode_reports_bad_config_without_starting(self):
        for content, message in [("{", "Invalid JSON"), ('{"machines": null}', "machines")]:
            with self.subTest(content=content):
                self.config.write_text(content, encoding="utf-8")
                with patch.object(server, "ReusableThreadingHTTPServer") as http, \
                        redirect_stderr(io.StringIO()) as errors:
                    self.assertEqual(launch.main(), 1)
                    http.assert_not_called()
                    self.assertIn("Configuration error:", errors.getvalue())
                    self.assertIn(message, errors.getvalue())


class ConstellationConfig(unittest.TestCase):
    def test_missing_constellation_is_empty(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "config.json"
        path.write_text('{"machines": [{"id": "workshop", "docker": {"via": "local"}}]}', encoding="utf-8")
        self.assertEqual(server.load_constellation(path), {"deps": [], "labels": {}})

    def test_valid_constellation_loads(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "config.json"
        path.write_text(
            json.dumps({
                "machines": [{"id": "workshop", "docker": {"via": "local"}}],
                "constellation": {
                    "deps": [["workshop:docs", "workshop:proxy", "proxy"]],
                    "labels": {"workshop:docs": "Docs"},
                },
            }),
            encoding="utf-8",
        )
        loaded = server.load_constellation(path)
        self.assertEqual(loaded["deps"], [["workshop:docs", "workshop:proxy", "proxy"]])
        self.assertEqual(loaded["labels"], {"workshop:docs": "Docs"})

    def test_invalid_constellation_raises(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "config.json"
        path.write_text(
            '{"machines": [{"id": "workshop", "docker": {"via": "local"}}], "constellation": []}',
            encoding="utf-8",
        )
        with self.assertRaises(server.ConfigError):
            server.load_constellation(path)
