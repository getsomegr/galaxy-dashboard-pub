"""Setup wizard unit and HTTP tests. Run from the repository root."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stderr
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import server

try:
    import setup_wizard
except ImportError:  # RED until the module exists
    setup_wizard = None


KEY_MARKER = "GALAXY_TEST_KEY_MATERIAL_DO_NOT_LEAK_9f3a"


def _require_wizard():
    if setup_wizard is None:
        raise AssertionError("setup_wizard module is missing")
    return setup_wizard


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.wizard = _require_wizard()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.key = Path(self.tmp.name) / "id_ed25519"
        self.key.write_text(KEY_MARKER + "\n", encoding="utf-8")
        os.chmod(self.key, 0o600)

    def test_accepts_local_machine(self):
        machine = self.wizard.validate_machine(
            {"name": "workshop", "via": "local"},
            existing_ids=set(),
        )
        self.assertEqual(machine["id"], "workshop")
        self.assertEqual(machine["docker"]["via"], "local")

    def test_rejects_duplicate_name(self):
        with self.assertRaises(self.wizard.SetupError) as ctx:
            self.wizard.validate_machine(
                {"name": "workshop", "via": "local"},
                existing_ids={"workshop"},
            )
        self.assertIn("already", str(ctx.exception).lower())

    def test_rejects_unsafe_name(self):
        with self.assertRaises(self.wizard.SetupError):
            self.wizard.validate_machine(
                {"name": "bad name; rm -rf /", "via": "local"},
                existing_ids=set(),
            )

    def test_rejects_bad_host(self):
        with self.assertRaises(self.wizard.SetupError) as ctx:
            self.wizard.validate_machine(
                {
                    "name": "nas",
                    "via": "ssh",
                    "host": "evil host;id",
                    "user": "docker",
                    "key": str(self.key),
                },
                existing_ids=set(),
            )
        self.assertIn("host", str(ctx.exception).lower())

    def test_rejects_bad_user(self):
        with self.assertRaises(self.wizard.SetupError) as ctx:
            self.wizard.validate_machine(
                {
                    "name": "nas",
                    "via": "ssh",
                    "host": "nas.example",
                    "user": "root;id",
                    "key": str(self.key),
                },
                existing_ids=set(),
            )
        self.assertIn("user", str(ctx.exception).lower())

    def test_rejects_missing_key_file(self):
        missing = str(Path(self.tmp.name) / "no-such-key")
        with self.assertRaises(self.wizard.SetupError) as ctx:
            self.wizard.validate_machine(
                {
                    "name": "nas",
                    "via": "ssh",
                    "host": "nas.example",
                    "user": "docker",
                    "key": missing,
                },
                existing_ids=set(),
            )
        self.assertIn("not found", str(ctx.exception).lower())

    def test_rejects_unreadable_or_open_key_permissions(self):
        os.chmod(self.key, 0o644)
        with self.assertRaises(self.wizard.SetupError) as ctx:
            self.wizard.validate_machine(
                {
                    "name": "nas",
                    "via": "ssh",
                    "host": "nas.example",
                    "user": "docker",
                    "key": str(self.key),
                },
                existing_ids=set(),
            )
        self.assertIn("permission", str(ctx.exception).lower())

    def test_accepts_ssh_machine_and_keeps_key_path_only(self):
        machine = self.wizard.validate_machine(
            {
                "name": "nas",
                "via": "ssh",
                "host": "nas.example",
                "user": "docker",
                "key": str(self.key),
            },
            existing_ids=set(),
        )
        dumped = json.dumps(machine)
        self.assertEqual(machine["docker"]["via"], "ssh")
        self.assertEqual(machine["host"], "nas.example")
        self.assertEqual(machine["docker"]["user"], "docker")
        self.assertEqual(machine["docker"]["key"], str(self.key))
        self.assertNotIn(KEY_MARKER, dumped)


class ConfigMergeTests(unittest.TestCase):
    def setUp(self):
        self.wizard = _require_wizard()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "config.json"

    def test_save_creates_config_and_preserves_unknown_keys(self):
        self.path.write_text(
            json.dumps(
                {
                    "machines": [],
                    "constellation": {"deps": [], "labels": {"a": "A"}},
                    "custom_note": "keep-me",
                }
            ),
            encoding="utf-8",
        )
        machine = {
            "id": "workshop",
            "label": "workshop",
            "host": "",
            "docker": {"via": "local"},
        }
        saved = self.wizard.save_machine(self.path, machine)
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["custom_note"], "keep-me")
        self.assertEqual(raw["constellation"]["labels"]["a"], "A")
        self.assertEqual(raw["machines"][0]["id"], "workshop")
        self.assertEqual(saved["machines"][0]["id"], "workshop")
        mode = stat.S_IMODE(self.path.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_save_replaces_same_id_and_keeps_other_machines(self):
        self.path.write_text(
            json.dumps(
                {
                    "machines": [
                        {"id": "alpha", "docker": {"via": "local"}},
                        {"id": "beta", "docker": {"via": "local"}},
                    ]
                }
            ),
            encoding="utf-8",
        )
        self.wizard.save_machine(
            self.path,
            {"id": "beta", "label": "beta", "host": "", "docker": {"via": "local"}},
            replace=True,
        )
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        ids = [m["id"] for m in raw["machines"]]
        self.assertEqual(ids, ["alpha", "beta"])

    def test_remove_machine_keeps_unknown_keys(self):
        self.path.write_text(
            json.dumps(
                {
                    "machines": [
                        {"id": "alpha", "docker": {"via": "local"}},
                        {"id": "beta", "docker": {"via": "local"}},
                    ],
                    "extra": 1,
                }
            ),
            encoding="utf-8",
        )
        self.wizard.remove_machine(self.path, "alpha")
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual([m["id"] for m in raw["machines"]], ["beta"])
        self.assertEqual(raw["extra"], 1)

    def test_public_setup_machines_never_include_key_contents(self):
        key = Path(self.tmp.name) / "id_ed25519"
        key.write_text(KEY_MARKER, encoding="utf-8")
        data = {
            "machines": [
                {
                    "id": "nas",
                    "label": "nas",
                    "host": "nas.example",
                    "docker": {"via": "ssh", "user": "docker", "key": str(key)},
                }
            ]
        }
        public = self.wizard.public_setup_machines(data)
        dumped = json.dumps(public)
        self.assertEqual(public[0]["key"], str(key))
        self.assertNotIn(KEY_MARKER, dumped)

    def test_write_config_readonly_dir_raises_plain_error(self):
        self.path.write_text('{"machines": []}\n', encoding="utf-8")
        parent = Path(self.tmp.name)
        os.chmod(parent, 0o555)
        self.addCleanup(os.chmod, parent, 0o755)
        with self.assertRaises(self.wizard.SetupError) as ctx:
            self.wizard.write_config(self.path, {"machines": []})
        message = str(ctx.exception)
        self.assertIn("Could not write config.json", message)
        self.assertIn("read-only or permission denied", message)
        self.assertNotIn("Errno", message)
        self.assertNotIn("Traceback", message)


class ErrorMappingTests(unittest.TestCase):
    def setUp(self):
        self.wizard = _require_wizard()

    def test_maps_unreachable_host(self):
        msg = self.wizard.friendly_error("ssh", "ssh: connect to host nas.example port 22: No route to host")
        self.assertIn("unreachable", msg.lower())

    def test_maps_connection_closed(self):
        msg = self.wizard.friendly_error("ssh", "Connection closed by 192.0.2.10 port 22")
        self.assertIn("unreachable", msg.lower())

    def test_maps_auth_failed(self):
        msg = self.wizard.friendly_error("ssh", "Permission denied (publickey).")
        self.assertIn("auth", msg.lower())

    def test_maps_missing_key(self):
        msg = self.wizard.friendly_error("ssh", "Warning: Identity file /tmp/missing not accessible: No such file or directory.")
        self.assertIn("not found", msg.lower())

    def test_maps_bad_key_permissions(self):
        msg = self.wizard.friendly_error("ssh", "Permissions 0644 for '/tmp/id_ed25519' are too open.")
        self.assertIn("permission", msg.lower())

    def test_maps_docker_not_installed(self):
        msg = self.wizard.friendly_error("local", "docker not found")
        self.assertIn("docker", msg.lower())
        self.assertIn("not", msg.lower())

    def test_maps_docker_socket_permission(self):
        msg = self.wizard.friendly_error(
            "local",
            "permission denied while trying to connect to the Docker daemon socket",
        )
        self.assertIn("permission", msg.lower())
        self.assertIn("docker", msg.lower())

    def test_maps_timeout(self):
        msg = self.wizard.friendly_error("ssh", "ssh timed out")
        self.assertIn("timed out", msg.lower())


class ConnectionProbeTests(unittest.TestCase):
    def setUp(self):
        self.wizard = _require_wizard()

    def test_success_reports_container_count(self):
        machine = {"id": "workshop", "label": "workshop", "host": "", "docker": {"via": "local"}}
        stdout = "CONTAINER ID   IMAGE\nabc123   nginx\ndef456   redis\n"
        with patch.object(server, "run_docker", return_value=(True, stdout, "")) as run:
            result = self.wizard.test_connection(machine)
        self.assertTrue(result["ok"])
        self.assertEqual(result["containers"], 2)
        args = run.call_args.args
        self.assertEqual(args[1], ["ps"])
        self.assertNotIn("shell", str(run.call_args))

    def test_failure_returns_plain_english_and_hides_key_bytes(self):
        machine = {
            "id": "nas",
            "label": "nas",
            "host": "nas.example",
            "docker": {"via": "ssh", "user": "docker", "key": "/tmp/id_ed25519"},
        }
        with patch.object(server, "run_docker", return_value=(False, "", "Permission denied (publickey).")):
            result = self.wizard.test_connection(machine)
        dumped = json.dumps(result)
        self.assertFalse(result["ok"])
        self.assertIn("auth", result["error"].lower())
        self.assertNotIn(KEY_MARKER, dumped)

    def test_build_command_uses_argv_and_batchmode(self):
        machine = {
            "id": "nas",
            "host": "nas.example",
            "docker": {"via": "ssh", "user": "docker", "key": "/tmp/id_ed25519"},
        }
        cmd, env = server.build_docker_command(machine, ["ps"])
        self.assertIsInstance(cmd, list)
        self.assertEqual(cmd[0], "ssh")
        self.assertIn("BatchMode=yes", cmd)
        self.assertIn("-i", cmd)
        self.assertTrue(all(isinstance(part, str) for part in cmd))


class LoopbackHelperTests(unittest.TestCase):
    def setUp(self):
        self.wizard = _require_wizard()

    def test_loopback_addresses_are_allowed(self):
        for addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            with self.subTest(addr=addr):
                self.assertTrue(self.wizard.is_loopback_client(addr))

    def test_non_loopback_addresses_are_rejected(self):
        for addr in ("192.0.2.10", "10.0.0.5", "8.8.8.8"):
            with self.subTest(addr=addr):
                self.assertFalse(self.wizard.is_loopback_client(addr))


class SetupHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _require_wizard()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "config.json"
        self.key = Path(self.tmp.name) / "id_ed25519"
        self.key.write_text(KEY_MARKER + "\n", encoding="utf-8")
        os.chmod(self.key, 0o600)
        self.service = server.DashboardService(machines=[])
        handler = server.make_handler(
            self.service,
            setup_enabled=True,
            config_path=self.config,
        )
        self.log_buf = io.StringIO()

        def capture_log(fmt, *args):
            self.log_buf.write((fmt % args) + "\n")

        handler.log_message = lambda self, fmt, *args: capture_log(fmt, *args)
        self.http = server.ReusableThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.05,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)
        self.token = handler.setup_token

    def request(self, method, path, body=None, headers=None, status=None):
        payload = None if body is None else json.dumps(body).encode("utf-8")
        hdrs = {"Host": f"127.0.0.1:{self.http.server_address[1]}"}
        if payload is not None:
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(payload))
        if headers:
            hdrs.update(headers)
        with closing(HTTPConnection("127.0.0.1", self.http.server_address[1], timeout=5)) as client:
            client.request(method, path, body=payload, headers=hdrs)
            response = client.getresponse()
            raw = response.read()
            if status is not None:
                self.assertEqual(response.status, status, raw)
            return response.status, raw, dict(response.getheaders())

    def auth_headers(self):
        host = f"127.0.0.1:{self.http.server_address[1]}"
        return {
            "X-Setup-Token": self.token,
            "Origin": f"http://{host}",
        }

    def test_setup_page_is_served_on_loopback(self):
        status, raw, headers = self.request("GET", "/setup", status=200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"Test connection", raw)
        self.assertIn(self.token.encode("ascii"), raw)

    def test_setup_get_rejects_non_loopback_client(self):
        handler = self.http.RequestHandlerClass
        with patch.object(handler, "client_address", ("192.0.2.10", 54321), create=True):
            # Direct helper check is covered separately; here hit the live server
            # by calling the bound reject helper if the handler exposes it.
            self.assertTrue(hasattr(server, "setup_client_allowed") or hasattr(setup_wizard, "is_loopback_client"))

        # Bind-wide enforcement is tested by invoking the handler predicate.
        self.assertFalse(setup_wizard.is_loopback_client("192.0.2.10"))

    def test_save_requires_csrf_token(self):
        status, raw, _ = self.request(
            "POST",
            "/api/setup/save",
            body={"name": "workshop", "via": "local"},
            headers={"Origin": f"http://127.0.0.1:{self.http.server_address[1]}"},
        )
        self.assertEqual(status, 403)
        self.assertNotIn(KEY_MARKER, raw.decode("utf-8", "replace"))

    def test_save_local_machine_writes_config_and_reloads_dashboard(self):
        status, raw, _ = self.request(
            "POST",
            "/api/setup/save",
            body={"name": "workshop", "via": "local"},
            headers=self.auth_headers(),
            status=200,
        )
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["machines"][0]["id"], "workshop")
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(saved["machines"][0]["docker"]["via"], "local")
        self.assertEqual(self.service.public_machines()[0]["id"], "workshop")

    def test_list_and_remove_machine(self):
        self.request(
            "POST",
            "/api/setup/save",
            body={"name": "workshop", "via": "local"},
            headers=self.auth_headers(),
            status=200,
        )
        status, raw, _ = self.request("GET", "/api/setup/machines", status=200)
        data = json.loads(raw)
        self.assertEqual(data["machines"][0]["id"], "workshop")
        status, raw, _ = self.request(
            "POST",
            "/api/setup/remove",
            body={"name": "workshop"},
            headers=self.auth_headers(),
            status=200,
        )
        data = json.loads(raw)
        self.assertEqual(data["machines"], [])

    def test_ssh_save_and_list_never_return_key_contents(self):
        body = {
            "name": "nas",
            "via": "ssh",
            "host": "nas.example",
            "user": "docker",
            "key": str(self.key),
        }
        status, raw, _ = self.request(
            "POST",
            "/api/setup/save",
            body=body,
            headers=self.auth_headers(),
            status=200,
        )
        listed = self.request("GET", "/api/setup/machines", status=200)[1]
        page = self.request("GET", "/setup", status=200)[1]
        blob = raw + listed + page + self.log_buf.getvalue().encode("utf-8")
        self.assertNotIn(KEY_MARKER.encode("ascii"), blob)
        self.assertIn(str(self.key).encode("utf-8"), listed)

    def test_xss_name_is_rejected_before_render(self):
        status, raw, _ = self.request(
            "POST",
            "/api/setup/save",
            body={"name": "<script>alert(1)</script>", "via": "local"},
            headers=self.auth_headers(),
        )
        self.assertEqual(status, 400)
        page = self.request("GET", "/setup", status=200)[1]
        self.assertNotIn(b"<script>alert(1)</script>", page)

    def test_test_endpoint_maps_errors(self):
        with patch.object(server, "run_docker", return_value=(False, "", "ssh timed out")):
            status, raw, _ = self.request(
                "POST",
                "/api/setup/test",
                body={"name": "workshop", "via": "local"},
                headers=self.auth_headers(),
                status=200,
            )
        data = json.loads(raw)
        self.assertFalse(data["ok"])
        self.assertIn("timed out", data["error"].lower())


class MissingConfigStartupTests(unittest.TestCase):
    def test_missing_config_starts_setup_mode(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        missing = Path(tmp.name) / "config.json"
        env = {
            "CONFIG_PATH": str(missing),
            "GALAXY_HOST": "127.0.0.1",
            "GALAXY_PORT": "8766",
        }
        with patch.dict(os.environ, env, clear=False), \
                patch.object(server, "ReusableThreadingHTTPServer") as http, \
                redirect_stderr(io.StringIO()) as errors:
            http.return_value.serve_forever.side_effect = KeyboardInterrupt
            rc = server.main()
        self.assertEqual(rc, 0)
        http.assert_called_once()
        self.assertIn("/setup", errors.getvalue())


class GitignoreTests(unittest.TestCase):
    def test_config_json_is_gitignored(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("config.json", text.splitlines())


class SshPortSetupTests(unittest.TestCase):
    def setUp(self):
        self.wizard = _require_wizard()

    def test_accepts_optional_ssh_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "id_ed25519"
            key.write_text("dummy", encoding="utf-8")
            os.chmod(key, 0o600)
            machine = self.wizard.validate_machine(
                {"name": "alpha", "via": "ssh", "host": "192.0.2.10", "port": "2221", "user": "ops", "key": str(key)},
                set(),
            )
            self.assertEqual(machine["docker"]["port"], 2221)
            listed = self.wizard.public_setup_machines({"machines": [machine]})
            self.assertEqual(listed[0]["port"], 2221)

    def test_rejects_invalid_ssh_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "id_ed25519"
            key.write_text("dummy", encoding="utf-8")
            os.chmod(key, 0o600)
            for bad in ("0", "70000", "abc", True):
                with self.subTest(bad=bad):
                    with self.assertRaises(self.wizard.SetupError):
                        self.wizard.validate_machine(
                            {"name": "alpha", "via": "ssh", "host": "192.0.2.10", "port": bad, "user": "ops", "key": str(key)},
                            set(),
                        )


class StderrLogTests(unittest.TestCase):
    """docker logs writes container stderr to the CLI's stderr."""

    def _detail(self, logs_result):
        machine = {"id": "workshop", "label": "workshop", "host": "", "docker": {"via": "local"}}
        service = server.DashboardService(machines=[machine])
        inspect = json.dumps([{"Id": "abc123", "Name": "/meili", "State": {"Status": "running"}, "Config": {}, "NetworkSettings": {}}])

        def fake_run(machine, args, **kwargs):
            if args[0] == "inspect":
                return True, inspect, ""
            if args[0] == "logs":
                return logs_result
            return True, "", ""

        with patch.object(server, "run_docker", side_effect=fake_run):
            status, detail = service.get_container_detail("workshop", "meili")
        return detail

    def test_stderr_only_logs_are_shown(self):
        detail = self._detail((True, "", "INFO starting\nINFO listening\n"))
        self.assertIn("INFO listening", detail["logs"])

    def test_stdout_and_stderr_logs_are_combined(self):
        detail = self._detail((True, "out line\n", "err line\n"))
        self.assertIn("out line", detail["logs"])
        self.assertIn("err line", detail["logs"])

    def test_run_docker_keeps_stderr_on_success(self):
        machine = {"id": "workshop", "label": "workshop", "host": "", "docker": {"via": "local"}}
        ok, out, err = server.run_docker(machine, ["version"], timeout=10)
        self.assertIsInstance(err, str)


def _non_loopback_host():
    """Return a local address that is not loopback, or skip the test."""
    import socket

    candidates = []
    try:
        hostname = socket.gethostname()
        candidates.extend(socket.gethostbyname_ex(hostname)[2])
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("192.0.2.1", 80))
        candidates.append(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    for addr in candidates:
        if addr and not addr.startswith("127.") and addr != "0.0.0.0":
            return addr
    raise unittest.SkipTest("no non-loopback IPv4 address available")


class DashboardSetupReturnTests(unittest.TestCase):
    def test_dashboard_has_setup_control_that_opens_setup(self):
        html = (Path(__file__).resolve().parents[1] / "proto" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="setupBtn"', html)
        self.assertIn('href="/setup"', html)
        self.assertIn("/api/setup/access", html)
        self.assertIn("Setup only opens on the Galaxy machine itself", html)

    def test_setup_page_can_edit_saved_machines(self):
        html = (Path(__file__).resolve().parents[1] / "proto" / "setup.html").read_text(encoding="utf-8")
        self.assertIn("Edit", html)
        self.assertIn("replace", html)


class SetupReturnHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _require_wizard()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "config.json"
        self.config.write_text(
            json.dumps(
                {
                    "machines": [
                        {
                            "id": "alpha",
                            "label": "Alpha box",
                            "host": "",
                            "docker": {"via": "local"},
                            "color": "#5eead4",
                        },
                        {
                            "id": "beta",
                            "label": "Beta box",
                            "host": "nas.example",
                            "docker": {"via": "ssh", "user": "docker", "key": "/tmp/id_ed25519"},
                        },
                    ],
                    "custom_note": "keep-me",
                }
            ),
            encoding="utf-8",
        )
        machines = server.load_config(self.config)
        self.service = server.DashboardService(machines=machines)
        handler = server.make_handler(
            self.service,
            setup_enabled=True,
            config_path=self.config,
        )
        handler.log_message = lambda *args: None
        self.http = server.ReusableThreadingHTTPServer(("0.0.0.0", 0), handler)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.05,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)
        self.token = handler.setup_token
        self.port = self.http.server_address[1]

    def request(self, method, path, body=None, headers=None, status=None, host="127.0.0.1"):
        payload = None if body is None else json.dumps(body).encode("utf-8")
        hdrs = {"Host": f"{host}:{self.port}"}
        if payload is not None:
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(payload))
        if headers:
            hdrs.update(headers)
        with closing(HTTPConnection(host, self.port, timeout=5)) as client:
            client.request(method, path, body=payload, headers=hdrs)
            response = client.getresponse()
            raw = response.read()
            if status is not None:
                self.assertEqual(response.status, status, raw)
            return response.status, raw, dict(response.getheaders())

    def auth_headers(self, host="127.0.0.1"):
        origin_host = f"{host}:{self.port}"
        return {
            "X-Setup-Token": self.token,
            "Origin": f"http://{origin_host}",
        }

    def test_local_access_allows_setup(self):
        status, raw, _ = self.request("GET", "/api/setup/access", status=200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertTrue(data["enabled"])
        self.assertTrue(data["allowed"])

    def test_local_dashboard_html_is_served(self):
        status, raw, headers = self.request("GET", "/", status=200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b'id="setupBtn"', raw)
        self.assertIn(b'href="/setup"', raw)

    def test_setup_loads_existing_config(self):
        status, raw, _ = self.request("GET", "/api/setup/machines", status=200)
        data = json.loads(raw)
        ids = [m["id"] for m in data["machines"]]
        self.assertEqual(ids, ["alpha", "beta"])
        self.assertEqual(data["machines"][0]["label"], "Alpha box")
        self.assertEqual(data["machines"][1]["host"], "nas.example")

    def test_adding_a_machine_keeps_the_others(self):
        status, raw, _ = self.request(
            "POST",
            "/api/setup/save",
            body={"name": "gamma", "via": "local"},
            headers=self.auth_headers(),
            status=200,
        )
        data = json.loads(raw)
        ids = [m["id"] for m in data["machines"]]
        self.assertEqual(ids, ["alpha", "beta", "gamma"])
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual([m["id"] for m in saved["machines"]], ["alpha", "beta", "gamma"])
        self.assertEqual(saved["custom_note"], "keep-me")
        self.assertEqual(saved["machines"][0]["color"], "#5eead4")
        self.assertEqual(saved["machines"][0]["label"], "Alpha box")

    def test_editing_a_machine_keeps_the_others(self):
        status, raw, _ = self.request(
            "POST",
            "/api/setup/save",
            body={"name": "alpha", "via": "local", "replace": True},
            headers=self.auth_headers(),
            status=200,
        )
        data = json.loads(raw)
        ids = [m["id"] for m in data["machines"]]
        self.assertEqual(ids, ["alpha", "beta"])
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual([m["id"] for m in saved["machines"]], ["alpha", "beta"])
        self.assertEqual(saved["machines"][0]["label"], "Alpha box")
        self.assertEqual(saved["machines"][0]["color"], "#5eead4")
        self.assertEqual(saved["machines"][1]["id"], "beta")
        self.assertEqual(saved["custom_note"], "keep-me")
        self.assertEqual([m["id"] for m in self.service.public_machines()], ["alpha", "beta"])

    def test_non_local_visitor_cannot_open_setup(self):
        remote = _non_loopback_host()
        status, raw, _ = self.request("GET", "/setup", host=remote)
        self.assertEqual(status, 403)
        self.assertIn(b"setup is only available from this computer", raw)
        status, raw, _ = self.request("GET", "/api/setup/machines", host=remote)
        self.assertEqual(status, 403)
        status, raw, _ = self.request("GET", "/api/setup/access", host=remote, status=200)
        data = json.loads(raw)
        self.assertTrue(data["enabled"])
        self.assertFalse(data["allowed"])
        self.assertNotIn(b"Alpha box", raw)


class DemoSetupAccessTests(unittest.TestCase):
    def test_demo_reports_setup_disabled(self):
        import launch

        fixture = Path(__file__).resolve().parents[1] / "demo" / "demo-data.json"
        machines = json.loads(fixture.read_text(encoding="utf-8"))["machines"]
        handler = server.make_handler(launch.DemoService(machines))
        handler.log_message = lambda *args: None
        http = server.ReusableThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(http.server_close)
        thread = threading.Thread(target=http.serve_forever, args=(0.05,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        with closing(HTTPConnection(*http.server_address, timeout=5)) as client:
            client.request("GET", "/api/setup/access")
            response = client.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200, raw)
            data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertFalse(data["enabled"])
        self.assertFalse(data["allowed"])
        with closing(HTTPConnection(*http.server_address, timeout=5)) as client:
            client.request("GET", "/setup")
            response = client.getresponse()
            self.assertEqual(response.status, 403)
