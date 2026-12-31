"""Minimal Chrome DevTools Protocol client using only the Python standard library."""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


CHROME_CANDIDATES = (
    "/snap/bin/chromium",
    "/snap/bin/chromium-browser",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/google-chrome",
    "/usr/local/bin/chromium",
    "/usr/local/bin/google-chrome-stable",
    "chromium",
    "chromium-browser",
    "google-chrome-stable",
    "google-chrome",
)


class BrowserUnavailable(RuntimeError):
    """The headless browser is missing or could not start/navigate."""


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def start_timeout() -> float:
    return _env_float("TIER1_BROWSER_START_TIMEOUT", 30.0)


def nav_timeout() -> float:
    return _env_float("TIER1_NAV_TIMEOUT", 45.0)


def find_chrome() -> str | None:
    override = os.environ.get("TIER1_BROWSER", "").strip()
    if override:
        path = Path(override)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        return None
    for candidate in CHROME_CANDIDATES:
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        found = _which(candidate)
        if found:
            return found
    return None


def _which(name: str) -> str | None:
    if os.path.sep in name:
        return None
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(folder) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            # Prefer the real Chrome binary over a wrapper that pins a shared profile.
            if candidate.resolve() == Path("/usr/local/bin/google-chrome"):
                stable = Path("/usr/bin/google-chrome-stable")
                if stable.is_file():
                    return str(stable)
            return str(candidate)
    return None


def make_user_data_dir(binary: str | None = None) -> str:
    """Create a profile directory under HOME so snap Chromium can write it."""
    home = Path.home()
    bases: list[Path] = []
    binary_text = binary or ""
    if "snap" in binary_text or binary_text.endswith("/chromium") or binary_text.endswith(
        "/chromium-browser"
    ):
        bases.append(home / "snap" / "chromium" / "common" / "galaxy-tier1-browser")
        bases.append(home / "snap" / "chromium" / "current" / ".galaxy-tier1-browser")
    bases.append(home / ".cache" / "galaxy-tier1-browser")
    bases.append(home / ".galaxy-tier1-browser")
    last_error = "no writable HOME profile directory"
    for base in bases:
        try:
            base.mkdir(parents=True, exist_ok=True)
            return tempfile.mkdtemp(prefix="profile-", dir=str(base))
        except OSError as exc:
            last_error = str(exc)
    raise BrowserUnavailable(
        f"cannot create a browser profile under HOME ({home}): {last_error}"
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class WebSocket:
    def __init__(self, url: str, timeout: float = 10.0) -> None:
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            header += chunk
        status = header.split(b"\r\n", 1)[0]
        if b"101" not in status:
            raise ConnectionError(f"WebSocket handshake failed: {status!r}")
        self._buffer = header.split(b"\r\n\r\n", 1)[1]

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        header = bytearray([0x81])
        mask_bit = 0x80
        n = len(payload)
        if n < 126:
            header.append(mask_bit | n)
        elif n < 65536:
            header.append(mask_bit | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(mask_bit | 127)
            header.extend(struct.pack("!Q", n))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + masked)

    def _read_exact(self, n: int) -> bytes:
        while len(self._buffer) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buffer)))
            if not chunk:
                raise ConnectionError("WebSocket closed")
            self._buffer += chunk
        out = self._buffer[:n]
        self._buffer = self._buffer[n:]
        return out

    def recv_text(self, timeout: float | None = None) -> str | None:
        if timeout is not None:
            self.sock.settimeout(timeout)
        fragments: list[bytes] = []
        opcode_msg = None
        while True:
            try:
                hdr = self._read_exact(2)
            except socket.timeout:
                return None
            fin = hdr[0] & 0x80
            opcode = hdr[0] & 0x0F
            masked = hdr[1] & 0x80
            length = hdr[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                return None
            if opcode == 0x9:
                self._send_pong(payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2, 0x0):
                if opcode != 0x0:
                    opcode_msg = opcode
                    fragments = [payload]
                else:
                    fragments.append(payload)
                if fin:
                    data = b"".join(fragments)
                    if opcode_msg == 0x1:
                        return data.decode("utf-8")
                    return data.decode("utf-8", errors="replace")
            else:
                continue

    def _send_pong(self, payload: bytes) -> None:
        header = bytearray([0x8A])
        n = len(payload)
        header.append(0x80 | n)
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + masked)


class ChromeSession:
    def __init__(
        self,
        binary: str | None = None,
        start_timeout: float | None = None,
        user_data_dir: str | None = None,
    ) -> None:
        self.chrome = binary if binary is not None else find_chrome()
        self.start_timeout = start_timeout if start_timeout is not None else start_timeout_value()
        self.proc: subprocess.Popen[str] | None = None
        self.user_data_dir = user_data_dir
        self._owns_user_data = user_data_dir is None
        self.port = 0
        self.ws: WebSocket | None = None
        self._next_id = 0
        self.events: list[dict[str, Any]] = []
        self._stderr_path: Path | None = None
        self._stderr_file: Any = None

    def available(self) -> bool:
        return self.chrome is not None

    def __enter__(self) -> "ChromeSession":
        if not self.chrome:
            raise BrowserUnavailable("no usable Chrome/Chromium binary found")
        try:
            if self.user_data_dir is None:
                self.user_data_dir = make_user_data_dir(self.chrome)
            last_error = "browser did not start"
            for headless_flag in ("--headless=new", "--headless"):
                try:
                    self._launch(headless_flag)
                    self._wait_version()
                    ws_url = self._page_ws_url()
                    self.ws = WebSocket(ws_url, timeout=max(15.0, self.start_timeout))
                    self.call("Page.enable", timeout=self.start_timeout)
                    self.call("Runtime.enable", timeout=self.start_timeout)
                    self.call("Network.enable", timeout=self.start_timeout)
                    self.call("Log.enable", timeout=self.start_timeout)
                    try:
                        self.call("Console.enable", timeout=min(5.0, self.start_timeout))
                    except Exception:
                        # Console domain is missing on some Chromium builds.
                        pass
                    return self
                except Exception as exc:  # noqa: BLE001
                    last_error = self._format_start_error(exc)
                    self._stop_browser()
            raise BrowserUnavailable(last_error)
        except BrowserUnavailable:
            self._cleanup_profile()
            raise
        except Exception as exc:  # noqa: BLE001
            self._cleanup_profile()
            raise BrowserUnavailable(self._format_start_error(exc)) from exc

    def __exit__(self, *exc: object) -> None:
        if self.ws is not None:
            self.ws.close()
            self.ws = None
        self._stop_browser()
        self._cleanup_profile()

    def _launch(self, headless_flag: str) -> None:
        self.port = _free_port()
        stderr_dir = Path(self.user_data_dir or tempfile.gettempdir())
        self._stderr_path = stderr_dir / "chrome-stderr.log"
        self._stderr_file = open(self._stderr_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [
                self.chrome,
                headless_flag,
                "--disable-gpu",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--disable-sync",
                "--mute-audio",
                "--remote-allow-origins=*",
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={self.user_data_dir}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=self._stderr_file,
            text=True,
        )

    def _stderr_tail(self) -> str:
        if self._stderr_file is not None:
            try:
                self._stderr_file.flush()
            except OSError:
                pass
        if self._stderr_path is None or not self._stderr_path.is_file():
            return ""
        try:
            text = self._stderr_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
        lines = [line for line in text.splitlines() if line.strip()]
        return " | ".join(lines[-4:])[:400]

    def _format_start_error(self, exc: BaseException) -> str:
        detail = str(exc).strip() or exc.__class__.__name__
        tail = self._stderr_tail()
        binary = self.chrome or "browser"
        if tail:
            return f"{binary} failed to start/navigate: {detail}; stderr: {tail}"
        return f"{binary} failed to start/navigate: {detail}"

    def _stop_browser(self) -> None:
        if self.ws is not None:
            self.ws.close()
            self.ws = None
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            self.proc = None
        if self._stderr_file is not None:
            try:
                self._stderr_file.close()
            except OSError:
                pass
            self._stderr_file = None

    def _cleanup_profile(self) -> None:
        if self._owns_user_data and self.user_data_dir:
            shutil.rmtree(self.user_data_dir, ignore_errors=True)
            self.user_data_dir = None

    def _wait_version(self) -> dict[str, Any]:
        deadline = time.time() + self.start_timeout
        last_error = "chrome did not start"
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise BrowserUnavailable("headless chrome exited before DevTools came up")
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/json/version", timeout=0.5
                ) as response:
                    return json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                last_error = str(exc)
                time.sleep(0.15)
        raise BrowserUnavailable(f"chrome DevTools not reachable: {last_error}")

    def _page_ws_url(self) -> str:
        deadline = time.time() + min(12.0, self.start_timeout)
        last_error = "no page target"
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/json/list", timeout=1
                ) as response:
                    targets = json.loads(response.read().decode("utf-8"))
                for target in targets:
                    if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                        return target["webSocketDebuggerUrl"]
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                last_error = str(exc)
            time.sleep(0.1)
        raise BrowserUnavailable(f"no Chrome page target for DevTools: {last_error}")

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> Any:
        if self.ws is None:
            raise BrowserUnavailable("CDP session is not open")
        self._next_id += 1
        msg_id = self._next_id
        payload = {"id": msg_id, "method": method}
        if params:
            payload["params"] = params
        self.ws.send_text(json.dumps(payload))
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = max(0.05, deadline - time.time())
            raw = self.ws.recv_text(timeout=remaining)
            if raw is None:
                continue
            message = json.loads(raw)
            if message.get("id") == msg_id:
                if "error" in message:
                    raise RuntimeError(f"{method} failed: {message['error']}")
                return message.get("result")
            if "method" in message:
                self.events.append(message)
        raise TimeoutError(f"timed out waiting for {method}")

    def navigate(self, url: str, timeout: float | None = None) -> Any:
        try:
            return self.call(
                "Page.navigate",
                {"url": url},
                timeout=nav_timeout() if timeout is None else timeout,
            )
        except TimeoutError as exc:
            raise BrowserUnavailable(
                f"headless browser timed out waiting for Page.navigate to {url}"
            ) from exc

    def drain(self, seconds: float) -> None:
        if self.ws is None:
            return
        deadline = time.time() + seconds
        while time.time() < deadline:
            raw = self.ws.recv_text(timeout=max(0.05, deadline - time.time()))
            if raw is None:
                continue
            message = json.loads(raw)
            if "method" in message:
                self.events.append(message)

    def evaluate(self, expression: str, timeout: float = 20.0) -> Any:
        result = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
            },
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            text = details.get("text") or details.get("exception", {}).get("description")
            raise RuntimeError(f"page evaluation failed: {text}")
        return result.get("result", {}).get("value")


def start_timeout_value() -> float:
    return start_timeout()
