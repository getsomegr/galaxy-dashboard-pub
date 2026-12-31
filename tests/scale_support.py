"""Helpers for galaxy scale tests. Fake data only; no real Docker or SSH."""

from __future__ import annotations

import json
import os
import socket
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import server

REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE_BIN = Path(__file__).resolve().parent / "fakes"
LAYOUT_HTML = REPO_ROOT / "proto" / "index.html"

MACHINE_SPECS = (
    ("aurora", "AURORA", "#5eead4", "192.0.2.11"),
    ("prism", "PRISM", "#4fc3ff", "192.0.2.12"),
    ("ember", "EMBER", "#a78bfa", "192.0.2.13"),
    ("nova", "NOVA", "#f59e0b", "192.0.2.14"),
    ("quark", "QUARK", "#f472b6", "192.0.2.15"),
    ("pixel", "PIXEL", "#34d399", "192.0.2.16"),
    ("ridge", "RIDGE", "#5eead4", "192.0.2.17"),
    ("cedar", "CEDAR", "#4fc3ff", "192.0.2.18"),
    ("maple", "MAPLE", "#a78bfa", "192.0.2.19"),
    ("orbit", "ORBIT", "#f59e0b", "192.0.2.20"),
)


def fake_containers(machine_id: str, count: int) -> list[dict[str, Any]]:
    containers = []
    for idx in range(count):
        name = f"{machine_id}-app{idx + 1:02d}"
        containers.append(
            {
                "id": f"{machine_id[:4]}{idx + 1:08d}"[:12],
                "name": name,
                "image": "fake:latest",
                "state": "running",
                "health": "healthy",
                "status": "Up 2 hours (healthy)",
                "ports": "",
                "compose_project": name,
                "compose_service": name,
                "cpu": "1.25%",
                "mem": "12MiB / 1GiB",
                "mem_perc": "1.20%",
                "net_io": "2kB / 1kB",
            }
        )
    return containers


def write_fixture_dir(
    root: Path,
    machines: list[dict[str, Any]],
    containers_for: dict[str, list[dict[str, Any]]],
    unreachable: dict[str, str] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    hosts: dict[str, str] = {}
    unreachable = unreachable or {}
    for machine in machines:
        mid = machine["id"]
        payload: dict[str, Any] = {"containers": containers_for.get(mid, [])}
        if mid in unreachable:
            payload["fail"] = unreachable[mid]
            payload["error"] = "ssh timed out" if unreachable[mid] == "timeout" else "Cannot connect to the Docker daemon"
            payload["sleep"] = 30
        (root / f"{mid}.json").write_text(json.dumps(payload), encoding="utf-8")
        host = machine.get("host") or ""
        if host:
            hosts[host] = mid
    (root / "hosts.json").write_text(json.dumps(hosts), encoding="utf-8")
    return root


def machine_config(count: int, via: str = "local") -> list[dict[str, Any]]:
    machines = []
    for idx in range(count):
        mid, label, color, host = MACHINE_SPECS[idx]
        docker: dict[str, Any]
        if via == "ssh":
            docker = {"via": "ssh", "user": "demo"}
        else:
            docker = {"via": "local", "host": f"unix:///galaxy-fake/{mid}.sock"}
        machines.append(
            {
                "id": mid,
                "label": label,
                "color": color,
                "host": host,
                "docker": docker,
            }
        )
    return machines


def install_fake_path(fixtures: Path, fake_ssh: bool = True) -> dict[str, str]:
    env = os.environ.copy()
    if fake_ssh:
        bindir = FAKE_BIN
    else:
        bindir = Path(os.environ.get("GALAXY_FAKE_DOCKER_ONLY") or "")
        if not bindir or not (bindir / "docker").exists():
            bindir = Path(fixtures) / "bin"
            bindir.mkdir(parents=True, exist_ok=True)
            docker_src = FAKE_BIN / "docker"
            docker_dst = bindir / "docker"
            if docker_dst.exists() or docker_dst.is_symlink():
                docker_dst.unlink()
            docker_dst.symlink_to(docker_src)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["GALAXY_FAKE_FIXTURES"] = str(fixtures)
    env.pop("DOCKER_HOST", None)
    return env


class SilentTcpServer:
    """Accept TCP connections and never reply. Used as a hung SSH stand-in."""

    def __init__(self, host: str = "127.0.0.1") -> None:
        self.host = host
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = int(self._sock.getsockname()[1])
        self._stop = threading.Event()
        self._conns: list[socket.socket] = []
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._conns.append(conn)

    def close(self) -> None:
        self._stop.set()
        for conn in self._conns:
            try:
                conn.close()
            except OSError:
                pass
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)


class ScaleServer:
    def __init__(
        self,
        machines: list[dict[str, Any]],
        fixtures: Path,
        cache_ttl: float = 0.05,
        cmd_timeout: float = 6.0,
        ssh_connect_timeout: int = 3,
        fake_ssh: bool = True,
    ) -> None:
        self.machines = machines
        self.fixtures = fixtures
        self.env = install_fake_path(fixtures, fake_ssh=fake_ssh)
        self._old_path = os.environ.get("PATH", "")
        self._old_fixtures = os.environ.get("GALAXY_FAKE_FIXTURES")
        os.environ["PATH"] = self.env["PATH"]
        os.environ["GALAXY_FAKE_FIXTURES"] = str(fixtures)
        service = server.DashboardService(
            machines=machines,
            cache_ttl=cache_ttl,
            cmd_timeout=cmd_timeout,
            ssh_connect_timeout=ssh_connect_timeout,
        )
        handler = server.make_handler(service)
        handler.log_message = lambda *args: None
        self.http = server.ReusableThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.http.serve_forever, args=(0.05,))
        self.thread.start()

    @property
    def address(self) -> tuple[str, int]:
        return self.http.server_address

    @property
    def base(self) -> str:
        host, port = self.address
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.http.shutdown()
        self.thread.join()
        self.http.server_close()
        os.environ["PATH"] = self._old_path
        if self._old_fixtures is None:
            os.environ.pop("GALAXY_FAKE_FIXTURES", None)
        else:
            os.environ["GALAXY_FAKE_FIXTURES"] = self._old_fixtures

    def get(self, path: str, timeout: float = 15.0) -> tuple[int, dict[str, Any], float]:
        started = time.perf_counter()
        with closing(HTTPConnection(*self.address, timeout=timeout)) as client:
            client.request("GET", path)
            response = client.getresponse()
            body = response.read()
            elapsed = time.perf_counter() - started
            data = json.loads(body.decode("utf-8"))
            return response.status, data, elapsed


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return ordered[low] * (1.0 - frac) + ordered[high] * frac


def summarize_timings(samples: list[float]) -> dict[str, float]:
    return {
        "n": float(len(samples)),
        "min_ms": min(samples) * 1000.0,
        "median_ms": statistics.median(samples) * 1000.0,
        "p95_ms": percentile(samples, 0.95) * 1000.0,
        "max_ms": max(samples) * 1000.0,
    }


def fetch_all_services(srv: ScaleServer, machine_ids: list[str], timeout: float = 20.0) -> dict[str, Any]:
    results: dict[str, Any] = {}

    def one(mid: str) -> tuple[str, int, dict[str, Any], float]:
        status, data, elapsed = srv.get(f"/api/machine/{mid}/services", timeout=timeout)
        return mid, status, data, elapsed

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, len(machine_ids))) as pool:
        futures = [pool.submit(one, mid) for mid in machine_ids]
        for fut in as_completed(futures):
            mid, status, data, elapsed = fut.result()
            results[mid] = {"status": status, "data": data, "elapsed": elapsed}
    results["_wall"] = time.perf_counter() - started
    return results
