"""Docker socket permission errors should name the fix."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import server
import setup_wizard


OLD_DOCKER = (
    "Got permission denied while trying to connect to the Docker daemon socket "
    "at unix:///var/run/docker.sock: Get http://%2Fvar%2Frun%2Fdocker.sock/v1.24/containers/json: "
    "dial unix /var/run/docker.sock: connect: permission denied"
)
NEW_DOCKER = (
    "permission denied while trying to connect to the docker API at unix:///var/run/docker.sock"
)
ROOTLESS_DOCKER = (
    "permission denied while trying to connect to the Docker daemon socket "
    "at unix:///run/user/1000/docker.sock"
)
PS_ROW = {
    "ID": "abc123def456",
    "Names": "web",
    "Image": "nginx:latest",
    "Status": "Up 1 hour",
    "State": "running",
    "Ports": "",
    "Labels": "",
}


def ssh_machine(user: str | None = "you") -> dict:
    docker = {"via": "ssh"}
    if user is not None:
        docker["user"] = user
    return {"id": "nas", "label": "NAS", "host": "nas.example", "docker": docker}


def local_machine() -> dict:
    return {"id": "workshop", "label": "WORKSHOP", "host": "", "docker": {"via": "local"}}


class ClassifierTests(unittest.TestCase):
    def test_old_and_new_and_rootless_wording(self):
        for raw in (OLD_DOCKER, NEW_DOCKER, ROOTLESS_DOCKER):
            with self.subTest(raw=raw):
                self.assertTrue(server.is_docker_socket_permission_error(raw))

    def test_ssh_and_other_failures_are_not_socket_denials(self):
        negatives = (
            "Permission denied (publickey).",
            "Permission denied (publickey,password).",
            "Warning: Identity file /tmp/missing not accessible: No such file or directory.",
            "ssh timed out",
            "ssh: connect to host nas.example port 22: Connection refused",
            "docker not found",
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?",
        )
        for raw in negatives:
            with self.subTest(raw=raw):
                self.assertFalse(server.is_docker_socket_permission_error(raw))


class MessageTests(unittest.TestCase):
    def test_ssh_explicit_user_names_the_fix(self):
        msg = setup_wizard.friendly_error("ssh", OLD_DOCKER, ssh_machine("you"))
        self.assertIn("cannot talk to Docker", msg)
        self.assertIn("sudo usermod -aG docker you", msg)
        self.assertIn("Test connection", msg)
        self.assertIn("administrator-equivalent", msg)
        self.assertNotIn("chmod 666", msg)
        self.assertNotIn("Galaxy process", msg)

    def test_ssh_alias_without_user_does_not_guess(self):
        msg = setup_wizard.friendly_error("ssh", NEW_DOCKER, ssh_machine(None))
        self.assertIn("sudo usermod -aG docker <user>", msg)
        self.assertIn("SSH alias", msg)
        self.assertNotIn("sudo usermod -aG docker you", msg)

    def test_local_docker_has_its_own_advice(self):
        msg = setup_wizard.friendly_error("local", OLD_DOCKER, local_machine())
        self.assertIn("this computer", msg)
        self.assertIn("DOCKER_GID", msg)
        self.assertNotIn("usermod", msg)
        self.assertNotIn("SSH user", msg)

    def test_dashboard_retry_wording_for_ssh(self):
        info = server.docker_permission_info(ssh_machine("ops"), surface="dashboard")
        self.assertIn("sudo usermod -aG docker ops", info["message"])
        self.assertIn("RETRY NOW", info["message"])
        self.assertEqual(info["command"], "sudo usermod -aG docker ops")

    def test_negative_setup_messages_stay_the_same(self):
        cases = (
            ("ssh", "Permission denied (publickey).", "auth"),
            ("ssh", "ssh timed out", "timed out"),
            ("ssh", "ssh: connect to host nas.example port 22: Connection refused", "unreachable"),
            ("ssh", "docker not found", "not installed"),
            ("local", "docker not found", "not installed"),
        )
        for via, raw, needle in cases:
            with self.subTest(raw=raw):
                msg = setup_wizard.friendly_error(via, raw, ssh_machine() if via == "ssh" else local_machine())
                self.assertIn(needle, msg.lower())
                self.assertNotIn("usermod", msg)
                self.assertNotIn("cannot talk to Docker", msg)


class SetupProbeTests(unittest.TestCase):
    def test_setup_ssh_user_permission_error(self):
        machine = ssh_machine("you")
        with patch.object(server, "run_docker", return_value=(False, "", OLD_DOCKER)):
            result = setup_wizard.test_connection(machine)
        self.assertFalse(result["ok"])
        self.assertIn("sudo usermod -aG docker you", result["error"])
        self.assertIn("Test connection", result["error"])

    def test_setup_keeps_publickey_message(self):
        with patch.object(server, "run_docker", return_value=(False, "", "Permission denied (publickey).")):
            result = setup_wizard.test_connection(ssh_machine("you"))
        self.assertIn("auth", result["error"].lower())
        self.assertNotIn("usermod", result["error"])


class DashboardServiceTests(unittest.TestCase):
    def test_failed_ps_translates_permission_error(self):
        machine = ssh_machine("you")
        service = server.DashboardService(machines=[machine])
        with patch.object(server, "run_docker", return_value=(False, "", NEW_DOCKER)):
            payload = service.get_services("nas")
        self.assertFalse(payload["online"])
        self.assertEqual(payload["apps"], [])
        self.assertIn("sudo usermod -aG docker you", payload["error"])
        self.assertEqual(payload["error_info"]["code"], "docker_socket_permission")
        self.assertNotIn("unix://", payload["error"])

    def test_failed_ps_keeps_timeout_and_refused_text(self):
        machine = ssh_machine("you")
        service = server.DashboardService(machines=[machine])
        for raw in ("ssh timed out", "ssh: connect to host nas.example port 22: Connection refused"):
            with self.subTest(raw=raw):
                service.cache.clear()
                with patch.object(server, "run_docker", return_value=(False, "", raw)):
                    payload = service.get_services("nas")
                self.assertEqual(payload["error"], raw)
                self.assertNotIn("error_info", payload)

    def test_partial_stats_failure_keeps_containers_and_warns(self):
        machine = ssh_machine("you")
        service = server.DashboardService(machines=[machine])
        stdout = json.dumps(PS_ROW)

        def fake_run(machine, args, **kwargs):
            cmd = args[0]
            if cmd == "ps":
                return True, stdout, ""
            if cmd == "stats":
                return False, "", OLD_DOCKER
            return True, "", ""

        with patch.object(server, "run_docker", side_effect=fake_run):
            payload = service.get_services("nas")
        self.assertTrue(payload["online"])
        self.assertEqual(len(payload["containers"]), 1)
        self.assertEqual(payload["containers"][0]["name"], "web")
        self.assertIn("sudo usermod -aG docker you", payload["warning"])
        self.assertEqual(payload["warning_info"]["code"], "docker_socket_permission")

    def test_partial_warning_clears_after_recovery(self):
        machine = ssh_machine("you")
        service = server.DashboardService(machines=[machine], cache_ttl=0.01)
        stdout = json.dumps(PS_ROW)
        state = {"deny": True}

        def fake_run(machine, args, **kwargs):
            cmd = args[0]
            if cmd == "ps":
                return True, stdout, ""
            if cmd == "stats":
                if state["deny"]:
                    return False, "", OLD_DOCKER
                return True, json.dumps({"Name": "web", "CPUPerc": "1%", "MemUsage": "1MiB / 1GiB", "MemPerc": "1%", "NetIO": "0B / 0B"}), ""
            return True, "", ""

        with patch.object(server, "run_docker", side_effect=fake_run):
            first = service.get_services("nas")
            self.assertIn("warning", first)
            state["deny"] = False
            service.cache.clear()
            second = service.get_services("nas")
        self.assertNotIn("warning", second)
        self.assertTrue(second["online"])

    def test_inspect_permission_error_is_translated(self):
        machine = ssh_machine("you")
        service = server.DashboardService(machines=[machine])
        with patch.object(server, "run_docker", return_value=(False, "", NEW_DOCKER)):
            status, payload = service.get_container_detail("nas", "web")
        self.assertEqual(status, 502)
        self.assertIn("sudo usermod -aG docker you", payload["error"])
        self.assertEqual(payload["error_info"]["code"], "docker_socket_permission")

    def test_detail_stats_or_logs_permission_keeps_inspect_and_warns(self):
        machine = ssh_machine("you")
        inspect = json.dumps(
            [{"Id": "abc123", "Name": "/web", "State": {"Status": "running"}, "Config": {}, "NetworkSettings": {}}]
        )

        def run_case(fail_cmd: str):
            service = server.DashboardService(machines=[machine])

            def fake_run(machine, args, **kwargs):
                cmd = args[0]
                if cmd == "inspect":
                    return True, inspect, ""
                if cmd == fail_cmd:
                    return False, "", OLD_DOCKER
                if cmd == "logs":
                    return True, "ready\n", ""
                return True, "", ""

            with patch.object(server, "run_docker", side_effect=fake_run):
                return service.get_container_detail("nas", "web")

        for fail_cmd in ("stats", "logs"):
            with self.subTest(fail_cmd=fail_cmd):
                status, detail = run_case(fail_cmd)
                self.assertEqual(status, 200)
                self.assertTrue(detail["ok"])
                self.assertEqual(detail["name"], "web")
                self.assertIn("sudo usermod -aG docker you", detail["warning"])

    def test_successful_logs_with_permission_text_stay_logs(self):
        machine = local_machine()
        service = server.DashboardService(machines=[machine])
        inspect = json.dumps(
            [{"Id": "abc123", "Name": "/web", "State": {"Status": "running"}, "Config": {}, "NetworkSettings": {}}]
        )
        log_line = "permission denied while talking to docker.sock from inside the app\n"

        def fake_run(machine, args, **kwargs):
            cmd = args[0]
            if cmd == "inspect":
                return True, inspect, ""
            if cmd == "logs":
                return True, log_line, ""
            return True, "", ""

        with patch.object(server, "run_docker", side_effect=fake_run):
            status, detail = service.get_container_detail("workshop", "web")
        self.assertEqual(status, 200)
        self.assertIn("permission denied while talking to docker.sock", detail["logs"])
        self.assertNotIn("warning", detail)

    def test_alias_without_user_on_dashboard(self):
        machine = ssh_machine(None)
        service = server.DashboardService(machines=[machine])
        with patch.object(server, "run_docker", return_value=(False, "", ROOTLESS_DOCKER)):
            payload = service.get_services("nas")
        self.assertIn("sudo usermod -aG docker <user>", payload["error"])
        self.assertIn("SSH alias", payload["error"])

    def test_local_dashboard_error_does_not_mention_remote_usermod(self):
        machine = local_machine()
        service = server.DashboardService(machines=[machine])
        with patch.object(server, "run_docker", return_value=(False, "", OLD_DOCKER)):
            payload = service.get_services("workshop")
        self.assertIn("this computer", payload["error"])
        self.assertNotIn("usermod", payload["error"])


class FrontendContractTests(unittest.TestCase):
    def test_dashboard_handles_permission_errors_without_unreachable_prefix(self):
        html = (server.PROTO_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("docker_socket_permission", html)
        self.assertIn("Docker permission needed — open for fix", html)
        self.assertIn("DOCKER ACCESS", html)
        self.assertIn("m.warn", html)
        self.assertIn("awarn", html)

    def test_setup_status_preserves_multiline_fix(self):
        html = (server.PROTO_DIR / "setup.html").read_text(encoding="utf-8")
        self.assertIn("white-space:pre-wrap", html.replace(" ", ""))


if __name__ == "__main__":
    unittest.main()
