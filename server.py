#!/usr/bin/env python3
"""Generic config-driven server for Galaxy Dashboard (Python stdlib only)."""

from __future__ import annotations

import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import setup_wizard

BASE_DIR = Path(__file__).resolve().parent
PROTO_DIR = (BASE_DIR / "proto").resolve()

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_CACHE_TTL = 5.0
DEFAULT_CMD_TIMEOUT = 6.0
DEFAULT_SSH_CONNECT_TIMEOUT = 3
MAX_LOG_BYTES = 16 * 1024
MAX_SETUP_BODY = 16 * 1024

ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
HOST_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:@-]{0,253}$")
USER_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
STATIC_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._@-]*$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
HEALTH_RE = re.compile(r"\((healthy|unhealthy|health:\s*starting)\)", re.IGNORECASE)

STATIC_EXTS = {".html", ".png", ".svg", ".webp", ".ico", ".jpg", ".jpeg", ".css", ".js"}

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/svg+xml", ".svg")


class ConfigError(ValueError):
    """Raised when config.json is missing or invalid."""


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"Environment variable {name} must be a number, got {raw!r}.") from exc
    if value <= 0:
        raise ConfigError(f"Environment variable {name} must be positive, got {value}.")
    return value


def _env_int(name: str, default: int, minimum: int = 1, maximum: int = 65535) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"Environment variable {name} must be an integer, got {raw!r}.") from exc
    if value < minimum or value > maximum:
        raise ConfigError(f"Environment variable {name} must be between {minimum} and {maximum}.")
    return value


def _sanitize_error(text: str, fallback: str = "command failed") -> str:
    for line in (text or "").splitlines():
        clean = line.strip()
        if clean:
            return clean[:180]
    return fallback


DOCKER_SOCKET_PERMISSION = "docker_socket_permission"
_DOCKER_GROUP_NOTE = (
    "Membership in the docker group gives that user administrator-equivalent access to the machine."
)


def is_ssh_login_error(text: str) -> bool:
    """Return True for SSH authentication or key failures, not Docker socket denials."""
    low = (text or "").lower()
    if "permission denied (publickey" in low or "permission denied (password" in low:
        return True
    if "permission denied (keyboard-interactive" in low:
        return True
    if "identity file" in low and ("not accessible" in low or "no such file" in low):
        return True
    if "too open" in low or "unprotected private key" in low:
        return True
    if "bad permissions" in low and "key" in low:
        return True
    return False


def is_docker_socket_permission_error(text: str) -> bool:
    """Return True when Docker itself refused access to the daemon socket."""
    low = (text or "").lower()
    if not low or is_ssh_login_error(low):
        return False
    if "permission denied" not in low:
        return False
    return any(
        needle in low
        for needle in (
            "docker.sock",
            ".sock",
            "docker daemon",
            "docker api",
            "docker socket",
            "daemon socket",
        )
    ) or ("docker" in low and ("socket" in low or "daemon" in low or " api" in low))


def docker_ssh_user(machine: dict[str, Any] | None) -> str:
    """Return the configured SSH user, or '<user>' when an alias omitted it."""
    docker_cfg = (machine or {}).get("docker") if isinstance(machine, dict) else None
    if not isinstance(docker_cfg, dict):
        return "<user>"
    user = docker_cfg.get("user")
    if isinstance(user, str):
        user = user.strip()
        if user and USER_RE.match(user):
            return user
    return "<user>"


def docker_permission_info(
    machine: dict[str, Any] | None,
    *,
    surface: str = "dashboard",
) -> dict[str, str]:
    """Build the plain-English Docker socket permission fix for setup or the dashboard."""
    machine = machine if isinstance(machine, dict) else {}
    docker_cfg = machine.get("docker") if isinstance(machine.get("docker"), dict) else {}
    via = str(docker_cfg.get("via") or "local")
    label = str(machine.get("label") or machine.get("id") or "this machine")

    if via != "ssh":
        message = (
            "Permission denied on the Docker socket. Galaxy can't access Docker on this computer. "
            "Give the account running Galaxy access to Docker, then restart Galaxy. "
            "If Galaxy runs in Docker Compose, start it with the socket profile and set DOCKER_GID. "
            "Membership in the docker group gives that account administrator-equivalent access to this computer."
        )
        return {
            "code": DOCKER_SOCKET_PERMISSION,
            "message": message,
            "command": "",
            "next_step": "Restart Galaxy after the account running it can use Docker.",
        }

    user = docker_ssh_user(machine)
    command = f"sudo usermod -aG docker {user}"
    alias_note = ""
    if user == "<user>":
        alias_note = " Use the remote user defined by this SSH alias; Galaxy will not guess a username."
    if surface == "setup":
        retry = "Then click Test connection again."
    else:
        retry = "Then click RETRY NOW, or wait for Galaxy to reconnect."
    message = (
        f"Permission denied on the Docker socket. That SSH user cannot talk to Docker on {label} yet.{alias_note} "
        f"On that machine, add the SSH user to the docker group:\n\n"
        f"{command}\n\n"
        f"Log out and back in so the new group takes effect. {retry} "
        f"{_DOCKER_GROUP_NOTE}"
    )
    return {
        "code": DOCKER_SOCKET_PERMISSION,
        "message": message,
        "command": command,
        "next_step": retry,
    }


def explain_docker_error(
    machine: dict[str, Any] | None,
    raw: str,
    *,
    surface: str = "dashboard",
) -> tuple[str, dict[str, str] | None]:
    """Translate Docker socket permission errors; leave every other error unchanged."""
    if is_docker_socket_permission_error(raw):
        info = docker_permission_info(machine, surface=surface)
        return info["message"], info
    return raw, None


def load_config(path: str | Path) -> list[dict[str, Any]]:
    """Load and validate config.json machine entries."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise ConfigError(
            f"Config file not found: {cfg_path}. Copy config.example.json to config.json and edit it."
        )
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Could not read config file {cfg_path}: {exc}") from exc

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {cfg_path}: {exc.msg} (line {exc.lineno}).") from exc

    if not isinstance(data, dict):
        raise ConfigError("config.json must be a JSON object with a 'machines' list.")

    raw_machines = data.get("machines")
    if not isinstance(raw_machines, list):
        raise ConfigError("config.json must contain a 'machines' array.")

    seen_ids: set[str] = set()
    machines: list[dict[str, Any]] = []

    for idx, entry in enumerate(raw_machines):
        prefix = f"machines[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{prefix} must be a JSON object.")

        mid = entry.get("id")
        if not isinstance(mid, str) or not ID_RE.match(mid):
            raise ConfigError(
                f"{prefix}.id must match {ID_RE.pattern!r} (alphanumeric, '.', '_', '-')."
            )
        if mid in seen_ids:
            raise ConfigError(f"Duplicate machine id: {mid!r}.")
        seen_ids.add(mid)

        label = entry.get("label")
        if label is None or (isinstance(label, str) and not label.strip()):
            label = mid.upper()
        elif not isinstance(label, str):
            raise ConfigError(f"{prefix}.label must be a string.")
        else:
            label = label.strip()[:64]

        color = entry.get("color")
        if color is not None:
            if not isinstance(color, str) or not HEX_COLOR_RE.match(color.strip()):
                raise ConfigError(f"{prefix}.color must be a 6-digit hex color like '#5eead4'.")
            color = color.strip()

        timeout = entry.get("timeout")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
                raise ConfigError(f"{prefix}.timeout must be a positive number.")
            timeout = float(timeout)

        docker_cfg = entry.get("docker")
        if docker_cfg is None:
            docker_cfg = {"via": "local"}
        elif not isinstance(docker_cfg, dict):
            raise ConfigError(f"{prefix}.docker must be a JSON object.")

        via = docker_cfg.get("via", "local")
        if via not in ("ssh", "local"):
            raise ConfigError(f"{prefix}.docker.via must be 'ssh' or 'local', got {via!r}.")

        host = entry.get("host")
        if host is not None and not isinstance(host, str):
            raise ConfigError(f"{prefix}.host must be a string.")
        host = host.strip() if isinstance(host, str) else ""

        normalized_docker: dict[str, Any] = {"via": via}

        if via == "ssh":
            if not host or not HOST_RE.match(host):
                raise ConfigError(
                    f"{prefix}.host is required for ssh and must be a valid hostname or IP."
                )
            user = docker_cfg.get("user")
            if user is not None:
                if not isinstance(user, str):
                    raise ConfigError(f"{prefix}.docker.user must be a string.")
                user = user.strip()
                if user and not USER_RE.match(user):
                    raise ConfigError(f"{prefix}.docker.user contains invalid characters.")
                if user:
                    normalized_docker["user"] = user

            port = docker_cfg.get("port")
            if port is not None:
                if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
                    raise ConfigError(f"{prefix}.docker.port must be an integer between 1 and 65535.")
                normalized_docker["port"] = port

            key = docker_cfg.get("key")
            if key is not None:
                if not isinstance(key, str):
                    raise ConfigError(f"{prefix}.docker.key must be a string.")
                key = key.strip()
                if key:
                    if key.startswith("-"):
                        raise ConfigError(f"{prefix}.docker.key must not start with '-'.")
                    normalized_docker["key"] = os.path.expanduser(key)
        else:
            socket_or_host = docker_cfg.get("host") or docker_cfg.get("socket")
            if socket_or_host is not None:
                if not isinstance(socket_or_host, str):
                    raise ConfigError(f"{prefix}.docker.socket/host must be a string.")
                socket_or_host = socket_or_host.strip()
                if socket_or_host:
                    normalized_docker["host"] = socket_or_host

        machine: dict[str, Any] = {
            "id": mid,
            "label": label,
            "host": host,
            "docker": normalized_docker,
        }
        if color is not None:
            machine["color"] = color
        if timeout is not None:
            machine["timeout"] = timeout
        machines.append(machine)

    return machines


def parse_constellation(raw: Any) -> dict[str, Any]:
    """Validate an optional constellation map from local config."""
    if raw is None:
        return {"deps": [], "labels": {}}
    if not isinstance(raw, dict):
        raise ConfigError("constellation must be a JSON object.")

    deps_raw = raw.get("deps", [])
    if not isinstance(deps_raw, list):
        raise ConfigError("constellation.deps must be an array.")
    deps: list[list[str]] = []
    for idx, entry in enumerate(deps_raw):
        prefix = f"constellation.deps[{idx}]"
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            raise ConfigError(f"{prefix} must be [from_id, to_id] or [from_id, to_id, reason].")
        src, dst = entry[0], entry[1]
        if not isinstance(src, str) or not src.strip() or not isinstance(dst, str) or not dst.strip():
            raise ConfigError(f"{prefix} ids must be non-empty strings.")
        reason = entry[2] if len(entry) > 2 else ""
        if reason is None:
            reason = ""
        if not isinstance(reason, str):
            raise ConfigError(f"{prefix} reason must be a string.")
        deps.append([src.strip(), dst.strip(), reason.strip()])

    labels_raw = raw.get("labels", {})
    if labels_raw is None:
        labels_raw = {}
    if not isinstance(labels_raw, dict):
        raise ConfigError("constellation.labels must be a JSON object.")
    labels: dict[str, str] = {}
    for key, value in labels_raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ConfigError("constellation.labels keys must be non-empty strings.")
        if not isinstance(value, str):
            raise ConfigError(f"constellation.labels[{key!r}] must be a string.")
        labels[key.strip()] = value.strip()[:64]

    return {"deps": deps, "labels": labels}


def load_constellation(path: str | Path) -> dict[str, Any]:
    """Load the optional constellation map from config.json. Missing key is empty."""
    cfg_path = Path(path)
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Could not read config file {cfg_path}: {exc}") from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {cfg_path}: {exc.msg} (line {exc.lineno}).") from exc
    if not isinstance(data, dict):
        raise ConfigError("config.json must be a JSON object with a 'machines' list.")
    return parse_constellation(data.get("constellation"))


def resolve_static_path(request_path: str, proto_dir: Path = PROTO_DIR) -> Path | None:
    """Resolve an allowlisted static path inside proto/, or return None."""
    if "\x00" in request_path:
        return None
    base = proto_dir.resolve()

    if request_path in ("/", "/index.html"):
        candidate = base / "index.html"
    elif request_path == "/icons-hero.png":
        candidate = base / "icons-hero.png"
    elif request_path.startswith("/assets/"):
        name = request_path[len("/assets/") :]
        if "/" in name or "\\" in name or not STATIC_NAME_RE.match(name):
            return None
        candidate = base / "assets" / name
    elif request_path.startswith("/icons/"):
        name = request_path[len("/icons/") :]
        if "/" in name or "\\" in name or not STATIC_NAME_RE.match(name):
            return None
        candidate = base / "icons" / name
    else:
        return None

    if candidate.suffix.lower() not in STATIC_EXTS:
        return None

    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None

    if not resolved.is_relative_to(base) or not resolved.is_file():
        return None
    return resolved


def build_docker_command(
    machine: dict[str, Any],
    args: list[str],
    ssh_connect_timeout: int = DEFAULT_SSH_CONNECT_TIMEOUT,
) -> tuple[list[str], dict[str, str] | None]:
    """Build subprocess argv and optional env for local or SSH docker execution."""
    docker_cfg = machine["docker"]
    via = docker_cfg["via"]

    if via == "local":
        env = None
        docker_host = docker_cfg.get("host")
        if docker_host:
            env = os.environ.copy()
            env["DOCKER_HOST"] = docker_host
        return ["docker", *args], env

    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={ssh_connect_timeout}",
        "-o",
        "ConnectionAttempts=1",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ServerAliveInterval=3",
        "-o",
        "ServerAliveCountMax=1",
    ]
    if "port" in docker_cfg:
        cmd.extend(["-p", str(docker_cfg["port"])])
    if "key" in docker_cfg:
        cmd.extend(["-i", docker_cfg["key"]])

    user = docker_cfg.get("user")
    host = machine["host"]
    target = f"{user}@{host}" if user else host
    remote_cmd = "docker " + " ".join(shlex.quote(a) for a in args)
    cmd.extend([target, remote_cmd])
    return cmd, None


def run_docker(
    machine: dict[str, Any],
    args: list[str],
    timeout: float | None = None,
    default_timeout: float = DEFAULT_CMD_TIMEOUT,
    ssh_connect_timeout: int = DEFAULT_SSH_CONNECT_TIMEOUT,
) -> tuple[bool, str, str]:
    """Execute a docker CLI command and return (ok, stdout, error_message)."""
    via = machine["docker"]["via"]
    effective_timeout = timeout if timeout is not None else machine.get("timeout", default_timeout)
    cmd, env = build_docker_command(machine, args, ssh_connect_timeout=ssh_connect_timeout)
    binary = cmd[0]

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=effective_timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        label = "ssh timed out" if via == "ssh" else "command timed out"
        return False, "", label
    except FileNotFoundError:
        return False, "", f"{binary} not found"
    except OSError as exc:
        return False, "", _sanitize_error(str(exc), f"{binary} failed")

    if proc.returncode != 0:
        err = _sanitize_error(proc.stderr or proc.stdout, f"{binary} exited with status {proc.returncode}")
        return False, proc.stdout or "", err

    # On success the third value carries stderr. `docker logs` writes the
    # container's stderr there, and many images log only to stderr.
    return True, proc.stdout or "", proc.stderr or ""


def parse_json_lines(stdout: str) -> list[dict[str, Any]]:
    """Parse Docker JSON output (either NDJSON lines or a JSON array)."""
    text = (stdout or "").strip()
    if not text:
        return []
    if text.startswith("["):
        parsed = json.loads(text)
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []
    items: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        if isinstance(item, dict):
            items.append(item)
    return items


def parse_labels(labels_raw: Any) -> dict[str, str]:
    """Parse Docker's comma-separated label string (or dict) into a mapping."""
    if isinstance(labels_raw, dict):
        return {str(k): str(v) for k, v in labels_raw.items()}
    labels: dict[str, str] = {}
    if not isinstance(labels_raw, str) or not labels_raw.strip():
        return labels
    for part in labels_raw.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        labels[k.strip()] = v.strip()
    return labels


def parse_health(status_str: str) -> str:
    """Extract normalized health status from docker ps Status text."""
    match = HEALTH_RE.search(status_str or "")
    if not match:
        return ""
    val = match.group(1).lower()
    if "starting" in val:
        return "starting"
    return val


def format_inspect_ports(ports_obj: Any) -> str:
    """Format NetworkSettings.Ports from docker inspect into a docker-ps-like string."""
    if not isinstance(ports_obj, dict):
        return ""
    parts: list[str] = []
    for container_port, bindings in ports_obj.items():
        if isinstance(bindings, list) and bindings:
            for b in bindings:
                if not isinstance(b, dict):
                    continue
                host_ip = str(b.get("HostIp") or "").strip()
                host_port = str(b.get("HostPort") or "").strip()
                if not host_port:
                    continue
                if host_ip:
                    if ":" in host_ip and not host_ip.startswith("["):
                        parts.append(f"[{host_ip}]:{host_port}->{container_port}")
                    else:
                        parts.append(f"{host_ip}:{host_port}->{container_port}")
                else:
                    parts.append(f"0.0.0.0:{host_port}->{container_port}")
        else:
            parts.append(str(container_port))
    return ", ".join(parts)


def group_containers_by_compose(containers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group normalized running containers by Compose project (or container name)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    project_for_group: dict[str, str] = {}

    for c in containers:
        project = c.get("compose_project") or ""
        group_id = project if project else c["name"]
        groups.setdefault(group_id, []).append(c)
        if project:
            project_for_group[group_id] = project

    apps: list[dict[str, Any]] = []
    for group_id, members in groups.items():
        sorted_members = sorted(members, key=lambda m: m["name"].lower())
        primary = sorted_members[0]["name"]
        found = False
        for m in sorted_members:
            if m.get("compose_service") == group_id or m["name"] == group_id:
                primary = m["name"]
                found = True
                break
        if not found:
            for m in sorted_members:
                if "->" in (m.get("ports") or ""):
                    primary = m["name"]
                    break
        apps.append(
            {
                "id": group_id,
                "label": group_id,
                "compose_project": project_for_group.get(group_id, ""),
                "primary": primary,
                "members": sorted_members,
            }
        )

    apps.sort(key=lambda a: a["id"].lower())
    return apps


def normalize_ps_row(row: dict[str, Any]) -> dict[str, Any]:
    """Normalize a docker ps --format json row into a member dict."""
    labels = parse_labels(row.get("Labels"))
    name = str(row.get("Names") or row.get("Name") or row.get("ID") or "").strip().lstrip("/")
    status = str(row.get("Status") or "").strip()
    state = str(row.get("State") or "").strip()
    return {
        "id": str(row.get("ID") or "").strip(),
        "name": name,
        "image": str(row.get("Image") or "").strip(),
        "state": state,
        "status": status,
        "health": parse_health(status),
        "ports": str(row.get("Ports") or "").strip(),
        "compose_project": labels.get("com.docker.compose.project", ""),
        "compose_service": labels.get("com.docker.compose.service", ""),
    }


def _merge_stats(containers: list[dict[str, Any]], stats_rows: list[dict[str, Any]]) -> None:
    by_name: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    for c in containers:
        if c["name"]:
            by_name[c["name"]] = c
        if c["id"]:
            by_id[c["id"]] = c
            by_id[c["id"][:12]] = c

    for st in stats_rows:
        st_name = str(st.get("Name") or "").strip().lstrip("/")
        st_id = str(st.get("ID") or st.get("Container") or "").strip()
        target = by_name.get(st_name) or by_id.get(st_id) or by_id.get(st_id[:12])
        if target is None:
            continue
        if st.get("CPUPerc") is not None:
            target["cpu"] = str(st["CPUPerc"]).strip()
        if st.get("MemUsage") is not None:
            target["mem"] = str(st["MemUsage"]).strip()
        if st.get("MemPerc") is not None:
            target["mem_perc"] = str(st["MemPerc"]).strip()
        if st.get("NetIO") is not None:
            target["net_io"] = str(st["NetIO"]).strip()


def _run_json_docker(
    machine: dict[str, Any],
    base_args: list[str],
    timeout: float | None,
    default_timeout: float,
    ssh_connect_timeout: int,
) -> tuple[bool, str, str]:
    ok, stdout, err = run_docker(
        machine,
        [*base_args, "--format", "json"],
        timeout=timeout,
        default_timeout=default_timeout,
        ssh_connect_timeout=ssh_connect_timeout,
    )
    if not ok and ("unknown flag" in err.lower() or "template parsing" in err.lower() or "invalid format" in err.lower()):
        ok, stdout, err = run_docker(
            machine,
            [*base_args, "--format", "{{json .}}"],
            timeout=timeout,
            default_timeout=default_timeout,
            ssh_connect_timeout=ssh_connect_timeout,
        )
    return ok, stdout, err


class TTLCache:
    """Thread-safe TTL cache with per-key locks to prevent stampedes."""

    def __init__(self, ttl: float) -> None:
        self.ttl = ttl
        self._store: dict[str, tuple[float, Any]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._meta_lock = threading.Lock()

    def _key_lock(self, key: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    def get_or_compute(self, key: str, fn: Any) -> tuple[Any, bool]:
        now = time.monotonic()
        with self._meta_lock:
            hit = self._store.get(key)
            if hit is not None and (now - hit[0]) < self.ttl:
                return hit[1], True

        lock = self._key_lock(key)
        with lock:
            now = time.monotonic()
            with self._meta_lock:
                hit = self._store.get(key)
                if hit is not None and (now - hit[0]) < self.ttl:
                    return hit[1], True
            value = fn()
            with self._meta_lock:
                self._store[key] = (time.monotonic(), value)
            return value, False

    def clear(self) -> None:
        with self._meta_lock:
            self._store.clear()


class DashboardService:
    """Coordinates machine configuration, caching, and Docker queries."""

    def __init__(
        self,
        machines: list[dict[str, Any]],
        cache_ttl: float = DEFAULT_CACHE_TTL,
        cmd_timeout: float = DEFAULT_CMD_TIMEOUT,
        ssh_connect_timeout: int = DEFAULT_SSH_CONNECT_TIMEOUT,
        constellation: dict[str, Any] | None = None,
    ) -> None:
        self.machines = machines
        self.machine_map = {m["id"]: m for m in machines}
        self.cache = TTLCache(cache_ttl)
        self.cmd_timeout = cmd_timeout
        self.ssh_connect_timeout = ssh_connect_timeout
        parsed = parse_constellation(constellation) if constellation is not None else {
            "deps": [],
            "labels": {},
        }
        self.constellation = parsed
        self._machines_lock = threading.Lock()

    def replace_machines(
        self,
        machines: list[dict[str, Any]],
        constellation: dict[str, Any] | None = None,
    ) -> None:
        with self._machines_lock:
            self.machines = machines
            self.machine_map = {m["id"]: m for m in machines}
            if constellation is not None:
                self.constellation = parse_constellation(constellation)
        self.cache.clear()

    def get_constellation(self) -> dict[str, Any]:
        return {
            "deps": [list(item) for item in self.constellation["deps"]],
            "labels": dict(self.constellation["labels"]),
        }

    def public_machines(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with self._machines_lock:
            machines = list(self.machines)
        for m in machines:
            item: dict[str, Any] = {
                "id": m["id"],
                "label": m["label"],
                "via": m["docker"]["via"],
            }
            if "color" in m:
                item["color"] = m["color"]
            out.append(item)
        return out

    def get_services(self, machine_id: str) -> dict[str, Any] | None:
        with self._machines_lock:
            machine = self.machine_map.get(machine_id)
        if machine is None:
            return None
        payload, cached = self.cache.get_or_compute(
            f"services:{machine_id}",
            lambda: self._fetch_services(machine),
        )
        result = dict(payload)
        result["cached"] = cached
        return result

    def _fetch_services(self, machine: dict[str, Any]) -> dict[str, Any]:
        meta = {"id": machine["id"], "label": machine["label"]}
        ok, stdout, err = _run_json_docker(
            machine,
            ["ps"],
            timeout=None,
            default_timeout=self.cmd_timeout,
            ssh_connect_timeout=self.ssh_connect_timeout,
        )
        if not ok:
            error, info = explain_docker_error(machine, err)
            payload = {
                "ok": True,
                "online": False,
                "machine": meta,
                "apps": [],
                "containers": [],
                "error": error,
                "ts": time.time(),
            }
            if info:
                payload["error_info"] = info
            return payload

        try:
            rows = parse_json_lines(stdout)
        except json.JSONDecodeError as exc:
            return {
                "ok": True,
                "online": False,
                "machine": meta,
                "apps": [],
                "containers": [],
                "error": f"invalid docker ps output: {exc.msg}",
                "ts": time.time(),
            }

        containers = [normalize_ps_row(r) for r in rows]
        warning = ""
        warning_info: dict[str, str] | None = None
        if containers:
            stats_timeout = min(machine.get("timeout", self.cmd_timeout), 4.0)
            s_ok, s_out, s_err = _run_json_docker(
                machine,
                ["stats", "--no-stream"],
                timeout=stats_timeout,
                default_timeout=self.cmd_timeout,
                ssh_connect_timeout=self.ssh_connect_timeout,
            )
            if s_ok:
                try:
                    _merge_stats(containers, parse_json_lines(s_out))
                except json.JSONDecodeError:
                    pass
            elif is_docker_socket_permission_error(s_err):
                warning, warning_info = explain_docker_error(machine, s_err)

        apps = group_containers_by_compose(containers)
        payload = {
            "ok": True,
            "online": True,
            "machine": meta,
            "apps": apps,
            "containers": containers,
            "ts": time.time(),
        }
        if warning:
            payload["warning"] = warning
            if warning_info:
                payload["warning_info"] = warning_info
        return payload

    def get_container_detail(self, machine_id: str, name: str) -> tuple[int, dict[str, Any]]:
        with self._machines_lock:
            machine = self.machine_map.get(machine_id)
        if machine is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown machine"}
        if not CONTAINER_NAME_RE.match(name):
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid container name"}

        (status, payload), cached = self.cache.get_or_compute(
            f"detail:{machine_id}:{name}",
            lambda: self._fetch_container_detail(machine, name),
        )
        result = dict(payload)
        result["cached"] = cached
        return status, result

    def _fetch_container_detail(self, machine: dict[str, Any], name: str) -> tuple[int, dict[str, Any]]:
        ok, stdout, err = run_docker(
            machine,
            ["inspect", name],
            default_timeout=self.cmd_timeout,
            ssh_connect_timeout=self.ssh_connect_timeout,
        )
        if not ok:
            low = err.lower()
            if "no such object" in low or "no such container" in low:
                return HTTPStatus.NOT_FOUND, {"ok": False, "error": "container not found"}
            error, info = explain_docker_error(machine, err)
            payload: dict[str, Any] = {"ok": False, "error": error}
            if info:
                payload["error_info"] = info
            return HTTPStatus.BAD_GATEWAY, payload

        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return HTTPStatus.BAD_GATEWAY, {"ok": False, "error": "invalid docker inspect output"}

        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "container not found"}

        info = data[0]
        state_obj = info.get("State") if isinstance(info.get("State"), dict) else {}
        config_obj = info.get("Config") if isinstance(info.get("Config"), dict) else {}
        net_obj = info.get("NetworkSettings") if isinstance(info.get("NetworkSettings"), dict) else {}
        health_obj = state_obj.get("Health") if isinstance(state_obj.get("Health"), dict) else {}

        state = str(state_obj.get("Status") or "").strip()
        health = str(health_obj.get("Status") or "").strip().lower()
        status_text = f"{state} ({health})" if (state and health) else state

        detail: dict[str, Any] = {
            "ok": True,
            "id": str(info.get("Id") or "")[:12],
            "name": str(info.get("Name") or name).lstrip("/"),
            "image": str(config_obj.get("Image") or "").strip(),
            "state": state,
            "health": health,
            "status": status_text,
            "started_at": str(state_obj.get("StartedAt") or ""),
            "restart_count": info.get("RestartCount", 0),
            "ports": format_inspect_ports(net_obj.get("Ports")),
            "logs": "",
            "ts": time.time(),
        }

        stats_timeout = min(machine.get("timeout", self.cmd_timeout), 4.0)
        s_ok, s_out, s_err = _run_json_docker(
            machine,
            ["stats", "--no-stream", name],
            timeout=stats_timeout,
            default_timeout=self.cmd_timeout,
            ssh_connect_timeout=self.ssh_connect_timeout,
        )
        if s_ok:
            try:
                rows = parse_json_lines(s_out)
                if rows:
                    st = rows[0]
                    if st.get("CPUPerc") is not None:
                        detail["cpu"] = str(st["CPUPerc"]).strip()
                    if st.get("MemUsage") is not None:
                        detail["mem"] = str(st["MemUsage"]).strip()
                    if st.get("MemPerc") is not None:
                        detail["mem_perc"] = str(st["MemPerc"]).strip()
                    if st.get("NetIO") is not None:
                        detail["net_io"] = str(st["NetIO"]).strip()
            except json.JSONDecodeError:
                pass
        elif is_docker_socket_permission_error(s_err):
            warning, warning_info = explain_docker_error(machine, s_err)
            detail["warning"] = warning
            if warning_info:
                detail["warning_info"] = warning_info

        l_ok, l_out, l_err = run_docker(
            machine,
            ["logs", "--tail", "40", name],
            timeout=stats_timeout,
            default_timeout=self.cmd_timeout,
            ssh_connect_timeout=self.ssh_connect_timeout,
        )
        if l_ok:
            logs_raw = l_out
            if l_err:
                if logs_raw and not logs_raw.endswith("\n"):
                    logs_raw += "\n"
                logs_raw += l_err
            encoded = logs_raw.encode("utf-8", errors="replace")
            if len(encoded) > MAX_LOG_BYTES:
                encoded = encoded[-MAX_LOG_BYTES:]
            detail["logs"] = encoded.decode("utf-8", errors="replace")
        elif is_docker_socket_permission_error(l_err) and "warning" not in detail:
            warning, warning_info = explain_docker_error(machine, l_err)
            detail["warning"] = warning
            if warning_info:
                detail["warning_info"] = warning_info

        return HTTPStatus.OK, detail


class DashboardHandler(BaseHTTPRequestHandler):
    """HTTP handler serving allowlisted proto/ assets and read-only JSON API."""

    service: DashboardService
    proto_dir: Path = PROTO_DIR
    setup_enabled: bool = False
    config_path: Path = DEFAULT_CONFIG_PATH
    setup_token: str = ""

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[galaxy] {self.address_string()} - {format % args}\n")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        err = message or HTTPStatus(code).phrase.lower()
        self._send_json(code, {"ok": False, "error": err})

    def _client_ip(self) -> str:
        host = self.client_address[0] if self.client_address else ""
        return str(host)

    def _setup_allowed(self) -> bool:
        if not self.setup_enabled:
            return False
        return setup_wizard.is_loopback_client(self._client_ip())

    def _reject_setup(self) -> None:
        self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "setup is only available from this computer"})

    def _read_json_body(self) -> dict[str, Any] | None:
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid content length"})
            return None
        if length < 0 or length > MAX_SETUP_BODY:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "request body too large"})
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid JSON"})
            return None
        if not isinstance(data, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON object required"})
            return None
        return data

    def _csrf_ok(self) -> bool:
        token = self.headers.get("X-Setup-Token", "")
        if (
            not self.setup_token
            or len(token) != len(self.setup_token)
            or not hmac.compare_digest(token, self.setup_token)
        ):
            return False
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        referer = self.headers.get("Referer")
        if origin:
            return setup_wizard.origin_allowed(origin, host)
        if referer:
            return setup_wizard.origin_allowed(referer, host)
        return True

    def _reload_from_config(self) -> None:
        path = Path(self.config_path)
        if not path.exists():
            machines: list[dict[str, Any]] = []
            constellation: dict[str, Any] = {"deps": [], "labels": {}}
        else:
            machines = load_config(path)
            constellation = load_constellation(path)
        replace = getattr(self.service, "replace_machines", None)
        if callable(replace):
            replace(machines, constellation)

    def _setup_machines_payload(self) -> dict[str, Any]:
        data = setup_wizard.load_raw_config(self.config_path)
        return {"ok": True, "machines": setup_wizard.public_setup_machines(data)}

    def _handle_setup_get(self, path: str) -> bool:
        if path not in ("/setup", "/setup.html", "/api/setup/machines"):
            return False
        if not self._setup_allowed():
            self._reject_setup()
            return True
        if path == "/api/setup/machines":
            try:
                self._send_json(HTTPStatus.OK, self._setup_machines_payload())
            except setup_wizard.SetupError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return True
        self._send_setup_page()
        return True

    def _send_setup_page(self) -> None:
        page = self.proto_dir / "setup.html"
        try:
            text = page.read_text(encoding="utf-8")
        except OSError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return
        token = html.escape(self.setup_token, quote=True)
        body = text.replace("__SETUP_TOKEN__", token).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _handle_setup_post(self, path: str) -> bool:
        if path not in ("/api/setup/test", "/api/setup/save", "/api/setup/remove"):
            return False
        if not self._setup_allowed():
            self._reject_setup()
            return True
        if not self._csrf_ok():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "setup request rejected"})
            return True
        payload = self._read_json_body()
        if payload is None:
            return True
        try:
            if path == "/api/setup/remove":
                name = payload.get("name")
                data = setup_wizard.remove_machine(self.config_path, name if isinstance(name, str) else "")
                self._reload_from_config()
                self._send_json(HTTPStatus.OK, {"ok": True, "machines": setup_wizard.public_setup_machines(data)})
                return True

            raw = setup_wizard.load_raw_config(self.config_path)
            machine = setup_wizard.validate_machine(payload, setup_wizard.existing_machine_ids(raw) if path == "/api/setup/save" else set())
            if path == "/api/setup/test":
                result = setup_wizard.test_connection(machine)
                self._send_json(HTTPStatus.OK, result)
                return True

            data = setup_wizard.save_machine(self.config_path, machine)
            self._reload_from_config()
            self._send_json(HTTPStatus.OK, {"ok": True, "machines": setup_wizard.public_setup_machines(data)})
            return True
        except setup_wizard.SetupError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return True
        except ConfigError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return True

    def _handle_non_get(self) -> None:
        self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"ok": False, "error": "method not allowed"})

    def do_POST(self) -> None:
        try:
            parsed = urlsplit(self.path)
            if self._handle_setup_post(parsed.path):
                return
            self._handle_non_get()
        except Exception:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": "internal server error"},
            )

    do_PUT = _handle_non_get
    do_DELETE = _handle_non_get
    do_PATCH = _handle_non_get

    def do_GET(self) -> None:
        try:
            parsed = urlsplit(self.path)
            path = parsed.path

            if self._handle_setup_get(path):
                return

            if path == "/api/machines":
                machines = self.service.public_machines()
                payload = {
                    "ok": True,
                    "ts": time.time(),
                    "machines": machines,
                }
                if not machines:
                    payload["message"] = "No machines are configured."
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/constellation":
                getter = getattr(self.service, "get_constellation", None)
                payload = getter() if callable(getter) else {"deps": [], "labels": {}}
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "ts": time.time(),
                        "deps": payload.get("deps", []),
                        "labels": payload.get("labels", {}),
                    },
                )
                return

            if path.startswith("/api/"):
                self._handle_api(path)
                return

            self._handle_static(path)
        except Exception:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": "internal server error"},
            )

    def _handle_api(self, path: str) -> None:
        parts = [unquote(p) for p in path.split("/") if p]
        # /api/machine/<id>/services
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "machine" and parts[3] == "services":
            machine_id = parts[2]
            if not ID_RE.match(machine_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid machine id"})
                return
            payload = self.service.get_services(machine_id)
            if payload is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown machine"})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        # /api/machine/<id>/service/<name> or /api/machine/<id>/container/<name>
        if (
            len(parts) == 5
            and parts[0] == "api"
            and parts[1] == "machine"
            and parts[3] in ("service", "container")
        ):
            machine_id, name = parts[2], parts[4]
            if not ID_RE.match(machine_id):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid machine id"})
                return
            status, payload = self.service.get_container_detail(machine_id, name)
            self._send_json(status, payload)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def _handle_static(self, path: str) -> None:
        resolved = resolve_static_path(path, self.proto_dir)
        if resolved is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return

        try:
            body = resolved.read_bytes()
        except OSError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return

        content_type, _ = mimetypes.guess_type(str(resolved))
        if not content_type:
            content_type = "application/octet-stream"
        if resolved.suffix.lower() == ".html":
            content_type = "text/html; charset=utf-8"

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header(
            "Cache-Control",
            "no-store" if resolved.suffix.lower() == ".html" else "public, max-age=300",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


def make_handler(
    service: DashboardService,
    proto_dir: Path = PROTO_DIR,
    setup_enabled: bool = False,
    config_path: str | Path | None = None,
    setup_token: str | None = None,
) -> type[DashboardHandler]:
    class BoundHandler(DashboardHandler):
        pass

    BoundHandler.service = service
    BoundHandler.proto_dir = proto_dir
    BoundHandler.setup_enabled = setup_enabled
    BoundHandler.config_path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    BoundHandler.setup_token = setup_token or (secrets.token_urlsafe(32) if setup_enabled else "")
    return BoundHandler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    try:
        host = os.environ.get("HOST") or os.environ.get("GALAXY_HOST") or DEFAULT_HOST
        port = _env_int("PORT", _env_int("GALAXY_PORT", DEFAULT_PORT))
        config_path = os.environ.get("CONFIG_PATH") or str(DEFAULT_CONFIG_PATH)
        cache_ttl = _env_float("CACHE_TTL", DEFAULT_CACHE_TTL)
        cmd_timeout = _env_float("CMD_TIMEOUT", DEFAULT_CMD_TIMEOUT)
        ssh_connect_timeout = _env_int("SSH_CONNECT_TIMEOUT", DEFAULT_SSH_CONNECT_TIMEOUT, minimum=1, maximum=60)
        cfg = Path(config_path)
        if cfg.exists():
            machines = load_config(config_path)
            constellation = load_constellation(config_path)
        else:
            machines = []
            constellation = {"deps": [], "labels": {}}
    except ConfigError as exc:
        sys.stderr.write(f"Configuration error: {exc}\n")
        return 1

    service = DashboardService(
        machines=machines,
        cache_ttl=cache_ttl,
        cmd_timeout=cmd_timeout,
        ssh_connect_timeout=ssh_connect_timeout,
        constellation=constellation,
    )
    handler = make_handler(service, setup_enabled=True, config_path=config_path)
    server = ReusableThreadingHTTPServer((host, port), handler)
    sys.stderr.write(
        f"Galaxy Dashboard listening on http://{host}:{port} ({len(machines)} machine(s) configured)\n"
    )
    sys.stderr.write(f"Setup page (this computer only): http://127.0.0.1:{port}/setup\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
