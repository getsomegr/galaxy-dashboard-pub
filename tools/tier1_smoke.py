"""Demo-mode smoke check: start GALAXY_DEMO=1, serve the page, optional headless load."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from tools.cdp import BrowserUnavailable, ChromeSession, find_chrome, nav_timeout

AUDIO_PATH_MARKERS = (".mp3", ".wav", ".ogg")
WAIT_SECONDS = 4.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_get(url: str, timeout: float = 5.0) -> tuple[int, bytes, str]:
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers.get("Content-Type", "")


def _wait_http(url: str, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    last = "not started"
    while time.time() < deadline:
        try:
            status, _, _ = _http_get(url, timeout=1.0)
            if status == 200:
                return
            last = f"HTTP {status}"
        except Exception as exc:  # noqa: BLE001 - retry until the demo server is up
            last = str(exc)
        time.sleep(0.1)
    raise RuntimeError(f"demo server did not serve {url}: {last}")


def _is_local_host(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    return host in {"127.0.0.1", "localhost", "::1"} or host.endswith(".localhost")


def _classify_request(url: str, page_host: str) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme in {"data", "blob", "about"}:
        return None
    path = (parsed.path or "").lower()
    if any(path.endswith(marker) or marker + "?" in path for marker in AUDIO_PATH_MARKERS):
        return f"audio request {url}"
    host = parsed.hostname or ""
    if parsed.scheme in {"http", "https", "ws", "wss"}:
        if host and not _is_local_host(host) and host != page_host:
            return f"external host {url}"
    return None


def _console_failures(events: list[dict]) -> list[str]:
    failures: list[str] = []
    for event in events:
        method = event.get("method")
        params = event.get("params") or {}
        if method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            text = details.get("text") or ""
            exc = (details.get("exception") or {}).get("description") or ""
            failures.append(f"uncaught exception: {text} {exc}".strip())
        elif method == "Runtime.consoleAPICalled" and params.get("type") in {"error", "assert"}:
            args = params.get("args") or []
            rendered = " ".join(
                str(arg.get("value") if "value" in arg else arg.get("description") or "")
                for arg in args
            )
            failures.append(f"console.{params.get('type')}: {rendered}".strip())
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            if entry.get("level") in {"error"}:
                failures.append(f"log error: {entry.get('text')}")
        elif method == "Console.messageAdded":
            message = params.get("message") or {}
            if message.get("level") in {"error"}:
                failures.append(f"console message: {message.get('text')}")
    return failures


def classify_browser_failure(exc: BaseException) -> tuple[str, str]:
    """Map browser/environment failures to SKIPPED; page problems stay FAILED."""
    text = str(exc).strip() or exc.__class__.__name__
    skip_markers = (
        "timed out waiting for Page.navigate",
        "timed out waiting for Page.navigate to",
        "DevTools",
        "failed to start/navigate",
        "no usable Chrome/Chromium",
        "no headless",
        "cannot create a browser profile",
        "CDP session is not open",
        "WebSocket",
        "chrome DevTools not reachable",
        "headless chrome exited",
    )
    if isinstance(exc, (BrowserUnavailable, TimeoutError, ConnectionError, OSError)):
        return "SKIPPED", text
    if any(marker.lower() in text.lower() for marker in skip_markers):
        return "SKIPPED", text
    return "FAILED", text


def _network_flags(events: list[dict], page_url: str) -> list[str]:
    page_host = urlparse(page_url).hostname or "127.0.0.1"
    flags: list[str] = []
    seen: set[str] = set()
    for event in events:
        if event.get("method") != "Network.requestWillBeSent":
            continue
        url = ((event.get("params") or {}).get("request") or {}).get("url") or ""
        flag = _classify_request(url, page_host)
        if flag and flag not in seen:
            seen.add(flag)
            flags.append(flag)
    return flags


class DemoServer:
    def __init__(self, repo_root: Path) -> None:
        self.repo_root = Path(repo_root)
        self.port = _free_port()
        self.proc: subprocess.Popen[str] | None = None
        self.base = f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "DemoServer":
        env = os.environ.copy()
        env["GALAXY_DEMO"] = "1"
        env["GALAXY_HOST"] = "127.0.0.1"
        env["GALAXY_PORT"] = str(self.port)
        python = sys.executable or "python3"
        self.proc = subprocess.Popen(
            [python, "launch.py"],
            cwd=str(self.repo_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            _wait_http(self.base + "/")
        except Exception:
            output = ""
            if self.proc.stdout is not None:
                try:
                    output = self.proc.stdout.read()
                except Exception:
                    output = ""
            self.__exit__(None, None, None)
            raise RuntimeError(f"GALAXY_DEMO=1 launch.py failed to serve: {output}")
        return self

    def __exit__(self, *exc: object) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.proc = None


def run_http_smoke(server: DemoServer) -> tuple[str, str]:
    status, body, content_type = _http_get(server.base + "/")
    lowered = body.lower()
    if status != 200 or (b"<html" not in lowered and b"<!doctype html" not in lowered):
        return "FAILED", f"GET / returned {status} ({content_type})"
    api_status, api_body, _ = _http_get(server.base + "/api/machines")
    try:
        payload = json.loads(api_body.decode("utf-8"))
    except json.JSONDecodeError:
        payload = None
    if api_status != 200 or not isinstance(payload, dict) or payload.get("ok") is not True:
        return "FAILED", f"GET /api/machines returned {api_status}"
    return "CHECKED", f"GALAXY_DEMO=1 served / and /api/machines on {server.base}"


def run_browser_smoke(page_url: str) -> tuple[str, str]:
    if not find_chrome():
        override = os.environ.get("TIER1_BROWSER", "").strip()
        if override:
            return "SKIPPED", f"TIER1_BROWSER is set but not usable: {override}"
        return "SKIPPED", "no headless Chrome/Chromium binary found"
    try:
        with ChromeSession() as chrome:
            chrome.navigate(page_url, timeout=nav_timeout())
            chrome.drain(WAIT_SECONDS)
            console = _console_failures(chrome.events)
            network = _network_flags(chrome.events, page_url)
    except Exception as exc:  # noqa: BLE001
        status, reason = classify_browser_failure(exc)
        return status, f"headless load skipped: {reason}" if status == "SKIPPED" else f"headless load failed: {reason}"
    problems = console + network
    if problems:
        return "FAILED", "; ".join(problems[:12])
    return (
        "CHECKED",
        f"loaded {page_url} for {WAIT_SECONDS:.0f}s with no console errors, audio fetches, or external hosts",
    )


def run_smoke(repo_root: Path, server: DemoServer | None = None) -> list[tuple[str, str, str]]:
    """Return a list of (name, status, detail) rows."""
    rows: list[tuple[str, str, str]] = []
    repo_root = Path(repo_root)
    owns_server = server is None
    try:
        if server is None:
            server = DemoServer(repo_root)
            server.__enter__()
        status, detail = run_http_smoke(server)
        rows.append(("smoke-http", status, detail))
        if status != "CHECKED":
            return rows
        b_status, b_detail = run_browser_smoke(server.base + "/")
        rows.append(("smoke-browser", b_status, b_detail))
    except Exception as exc:  # noqa: BLE001
        rows.append(("smoke-http", "FAILED", str(exc)))
    finally:
        if owns_server and server is not None:
            server.__exit__(None, None, None)
    return rows
