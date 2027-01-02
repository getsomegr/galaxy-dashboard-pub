"""Loopback setup helpers: validate machines, merge config, probe Docker."""

from __future__ import annotations

import ipaddress
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import server


class SetupError(ValueError):
    """Raised when setup input or config cannot be accepted."""


def is_loopback_client(address: str) -> bool:
    """Return True if address is an IPv4/IPv6 loopback client."""
    raw = (address or "").strip()
    if raw.startswith("::ffff:"):
        raw = raw[7:]
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def origin_allowed(origin_or_referer: str, host_header: str) -> bool:
    """Return True if Origin/Referer matches the request Host."""
    value = (origin_or_referer or "").strip()
    host = (host_header or "").strip()
    if not value or not host:
        return False
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    return parsed.netloc.lower() == host.lower()


def _check_key_path(key: str) -> str:
    expanded = os.path.expanduser(key.strip())
    path = Path(expanded)
    if not path.exists():
        raise SetupError("SSH key file not found.")
    if not path.is_file():
        raise SetupError("SSH key path is not a file.")
    if not os.access(path, os.R_OK):
        raise SetupError("SSH key file is not readable (bad permissions).")
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as exc:
        raise SetupError("SSH key file is not readable (bad permissions).") from exc
    if mode & 0o077:
        raise SetupError("SSH key file has bad permissions; use mode 600.")
    return str(path)


def validate_machine(payload: dict[str, Any], existing_ids: set[str]) -> dict[str, Any]:
    """Validate setup form fields and return a config.json machine entry."""
    if not isinstance(payload, dict):
        raise SetupError("Machine details must be a JSON object.")

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise SetupError("Machine name is required.")
    name = name.strip()
    if not server.ID_RE.match(name):
        raise SetupError(
            "Machine name must start with a letter or number and use only letters, numbers, '.', '_' or '-'."
        )
    if name in existing_ids:
        raise SetupError(f"Machine name {name!r} is already used.")

    via = payload.get("via", "local")
    if via not in ("local", "ssh"):
        raise SetupError("Connection type must be local Docker or SSH.")

    machine: dict[str, Any] = {
        "id": name,
        "label": name,
        "host": "",
        "docker": {"via": via},
    }

    if via == "local":
        return machine

    host = payload.get("host")
    if not isinstance(host, str) or not host.strip():
        raise SetupError("Host is required for SSH.")
    host = host.strip()
    if not server.HOST_RE.match(host):
        raise SetupError("Host must be a hostname or IP address without spaces or shell characters.")

    user = payload.get("user")
    if not isinstance(user, str) or not user.strip():
        raise SetupError("SSH user is required.")
    user = user.strip()
    if not server.USER_RE.match(user):
        raise SetupError("SSH user contains invalid characters.")

    key = payload.get("key")
    if not isinstance(key, str) or not key.strip():
        raise SetupError("SSH key path is required.")
    if key.strip().startswith("-"):
        raise SetupError("SSH key path must not start with '-'.")
    key_path = _check_key_path(key)

    docker_cfg: dict[str, Any] = {"via": "ssh", "user": user, "key": key_path}
    raw_port = payload.get("port")
    if raw_port is not None and str(raw_port).strip() != "":
        if isinstance(raw_port, bool):
            raise SetupError("SSH port must be a number between 1 and 65535.")
        try:
            port = int(str(raw_port).strip())
        except ValueError as exc:
            raise SetupError("SSH port must be a number between 1 and 65535.") from exc
        if port < 1 or port > 65535:
            raise SetupError("SSH port must be a number between 1 and 65535.")
        docker_cfg["port"] = port

    machine["host"] = host
    machine["docker"] = docker_cfg
    return machine


def load_raw_config(path: str | Path) -> dict[str, Any]:
    """Load config.json as a dict, or an empty skeleton if the file is missing."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        return {"machines": []}
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SetupError(f"Could not read config file: {exc}") from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SetupError(f"Invalid JSON in config file: {exc.msg}.") from exc
    if not isinstance(data, dict):
        raise SetupError("config.json must be a JSON object.")
    machines = data.get("machines")
    if machines is None:
        data["machines"] = []
    elif not isinstance(machines, list):
        raise SetupError("config.json must contain a 'machines' array.")
    return data


def existing_machine_ids(data: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for entry in data.get("machines") or []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            ids.add(entry["id"])
    return ids


def public_setup_machines(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return machine summaries for the setup page. Key paths only, never contents."""
    out: list[dict[str, Any]] = []
    for entry in data.get("machines") or []:
        if not isinstance(entry, dict):
            continue
        docker = entry.get("docker") if isinstance(entry.get("docker"), dict) else {}
        item: dict[str, Any] = {
            "id": str(entry.get("id") or ""),
            "label": str(entry.get("label") or entry.get("id") or ""),
            "via": str(docker.get("via") or "local"),
            "host": str(entry.get("host") or ""),
        }
        if docker.get("user"):
            item["user"] = str(docker.get("user"))
        if docker.get("port"):
            item["port"] = docker.get("port")
        if docker.get("key"):
            item["key"] = str(docker.get("key"))
        out.append(item)
    return out


def write_config(path: str | Path, data: dict[str, Any]) -> None:
    """Write config.json with mode 0600, replacing the previous file atomically."""
    cfg_path = Path(path)
    payload = json.dumps(data, indent=2) + "\n"
    tmp_name: str | None = None
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=str(cfg_path.parent))
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, cfg_path)
        os.chmod(cfg_path, 0o600)
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise SetupError(
            "Could not write config.json (read-only or permission denied). "
            "If running under Docker Compose, run GALAXY_DEMO=0 python3 launch.py on the host to use /setup, or edit config.json directly."
        ) from exc
    except Exception:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def save_machine(path: str | Path, machine: dict[str, Any], replace: bool = False) -> dict[str, Any]:
    """Insert or replace a machine and preserve unknown config keys."""
    data = load_raw_config(path)
    machines = list(data.get("machines") or [])
    mid = machine["id"]
    found = False
    updated: list[Any] = []
    for entry in machines:
        if isinstance(entry, dict) and entry.get("id") == mid:
            if not replace:
                raise SetupError(f"Machine name {mid!r} is already used.")
            updated.append(machine)
            found = True
        else:
            updated.append(entry)
    if not found:
        updated.append(machine)
    data["machines"] = updated
    write_config(path, data)
    return data


def remove_machine(path: str | Path, machine_id: str) -> dict[str, Any]:
    """Remove a machine by id and preserve unknown config keys."""
    if not isinstance(machine_id, str) or not server.ID_RE.match(machine_id):
        raise SetupError("Machine name is invalid.")
    data = load_raw_config(path)
    machines = list(data.get("machines") or [])
    kept = [entry for entry in machines if not (isinstance(entry, dict) and entry.get("id") == machine_id)]
    if len(kept) == len(machines):
        raise SetupError("Machine not found.")
    data["machines"] = kept
    write_config(path, data)
    return data


def count_containers(stdout: str) -> int:
    """Count running containers from `docker ps` text output."""
    lines = [line for line in (stdout or "").splitlines() if line.strip()]
    if not lines:
        return 0
    first = lines[0].upper()
    if "CONTAINER" in first and "IMAGE" in first:
        return max(0, len(lines) - 1)
    return len(lines)


def friendly_error(via: str, raw: str, machine: dict[str, Any] | None = None) -> str:
    """Map Docker/SSH failures to a short plain-English sentence."""
    text = (raw or "").strip()
    low = text.lower()

    if "timed out" in low or "timeout" in low:
        return "The connection timed out. Check the host, SSH, and that Docker is responding."
    if "identity file" in low and ("not accessible" in low or "no such file" in low):
        return "SSH key file not found."
    if "no such file" in low and "key" in low:
        return "SSH key file not found."
    if "too open" in low or "unprotected private key" in low or "bad permissions" in low:
        return "SSH key file has bad permissions; use mode 600."
    if "permission denied (publickey" in low or "permission denied (publickey,password" in low:
        return "SSH authentication failed. Check the user and key path."
    if server.is_docker_socket_permission_error(text) or (
        via == "local" and "permission denied" in low
    ):
        probe = machine if isinstance(machine, dict) else {"docker": {"via": via}}
        if "docker" not in probe or not isinstance(probe.get("docker"), dict):
            probe = {**probe, "docker": {"via": via}}
        elif probe["docker"].get("via") not in ("local", "ssh"):
            probe = {**probe, "docker": {**probe["docker"], "via": via}}
        return server.docker_permission_info(probe, surface="setup")["message"]
    if "permission denied" in low and via == "ssh" and "docker" not in low:
        return "SSH authentication failed. Check the user and key path."
    if "docker not found" in low or "docker: not found" in low or (
        "not found" in low and "docker" in low
    ):
        where = "on this computer" if via == "local" else "on the remote machine"
        return f"Docker is not installed {where}."
    if any(
        needle in low
        for needle in (
            "no route to host",
            "network is unreachable",
            "connection refused",
            "could not resolve",
            "name or service not known",
            "nodename nor servname",
            "connection timed out",
            "host is unreachable",
            "connection closed",
            "connection reset",
            "connection timed out",
        )
    ):
        return "Host unreachable. Check the hostname or address and that SSH is running."
    if "ssh not found" in low:
        return "The SSH client is not installed on this computer."
    if text:
        return f"Connection failed: {text[:180]}"
    return "Connection failed."


def test_connection(machine: dict[str, Any]) -> dict[str, Any]:
    """Run `docker ps` locally or over SSH and return a setup-friendly result."""
    via = machine.get("docker", {}).get("via", "local")
    ok, stdout, err = server.run_docker(machine, ["ps"])
    if not ok:
        return {"ok": False, "error": friendly_error(via, err, machine), "containers": 0}
    return {
        "ok": True,
        "containers": count_containers(stdout),
        "message": f"Connected. {count_containers(stdout)} running container(s).",
    }
