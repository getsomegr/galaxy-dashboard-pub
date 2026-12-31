"""Static checks for the optional Compose Docker socket profile."""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = ROOT / "docker-compose.yml"
SOCK = "/var/run/docker.sock"


def _compose_available() -> bool:
    return shutil.which("docker") is not None


def _compose_config(profiles=(), extra_env=None):
    env = os.environ.copy()
    env.pop("DOCKER_GID", None)
    if extra_env:
        env.update(extra_env)
    cmd = ["docker", "compose", "-f", str(COMPOSE_FILE)]
    for profile in profiles:
        cmd.extend(["--profile", profile])
    cmd.extend(["config", "--format", "json"])
    return subprocess.run(
        cmd,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _volume_targets(service: dict) -> list[str]:
    targets = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, str):
            targets.append(volume)
            continue
        source = str(volume.get("source") or "")
        target = str(volume.get("target") or "")
        targets.extend([source, target])
    return targets


def _service_mounts_socket(service: dict) -> bool:
    return any(SOCK in item for item in _volume_targets(service))


@unittest.skipUnless(_compose_available(), "docker compose is required")
class ComposeSocketProfile(unittest.TestCase):
    def test_default_config_has_no_socket_mount(self):
        proc = _compose_config()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        services = data["services"]
        self.assertIn("demo", services)
        for name, service in services.items():
            with self.subTest(service=name):
                self.assertFalse(
                    _service_mounts_socket(service),
                    f"default compose must not mount {SOCK} on {name}",
                )
                self.assertFalse(service.get("group_add"), f"{name} must not set group_add")

    def test_configured_profile_has_no_socket_mount(self):
        proc = _compose_config(profiles=("configured",))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        for name, service in data["services"].items():
            with self.subTest(service=name):
                self.assertFalse(
                    _service_mounts_socket(service),
                    f"configured profile must not mount {SOCK} on {name}",
                )

    def test_default_config_succeeds_without_docker_gid(self):
        proc = _compose_config()
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_socket_profile_includes_socket_service(self):
        proc = _compose_config(profiles=("socket",), extra_env={"DOCKER_GID": "999"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        services = json.loads(proc.stdout).get("services") or {}
        self.assertTrue(
            any(_service_mounts_socket(service) for service in services.values()),
            "socket profile must enable a service that mounts the Docker socket",
        )

    def test_socket_profile_uses_docker_gid_when_set(self):
        proc = _compose_config(profiles=("socket",), extra_env={"DOCKER_GID": "999"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        socket_services = [
            service
            for service in data["services"].values()
            if _service_mounts_socket(service)
        ]
        self.assertTrue(socket_services)
        for service in socket_services:
            self.assertIn("999", [str(item) for item in (service.get("group_add") or [])])

    def test_socket_profile_mounts_socket_and_sets_group_add(self):
        proc = _compose_config(profiles=("socket",), extra_env={"DOCKER_GID": "999"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        socket_services = [
            (name, service)
            for name, service in data["services"].items()
            if _service_mounts_socket(service)
        ]
        self.assertTrue(socket_services, "socket profile must mount the Docker socket")
        for name, service in socket_services:
            with self.subTest(service=name):
                group_add = [str(item) for item in (service.get("group_add") or [])]
                self.assertIn("999", group_add)
                volumes = service.get("volumes") or []
                sock_vols = [
                    volume
                    for volume in volumes
                    if isinstance(volume, dict)
                    and SOCK in (str(volume.get("source") or ""), str(volume.get("target") or ""))
                ]
                self.assertTrue(sock_vols, f"{name} is missing a structured socket bind")
                self.assertTrue(
                    all(volume.get("read_only") for volume in sock_vols),
                    f"{name} must mount {SOCK} read-only",
                )


if __name__ == "__main__":
    unittest.main()
