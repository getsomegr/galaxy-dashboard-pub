"""Static guard for dashboard source: audio files, external scripts, LAN IPs, denylist."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

SKIP_DIR_NAMES = {".git", "tools", "tests", "__pycache__", "node_modules"}
TEXT_SUFFIXES = {
    ".html",
    ".htm",
    ".js",
    ".css",
    ".json",
    ".py",
    ".md",
    ".svg",
    ".yml",
    ".yaml",
    ".txt",
    ".toml",
    ".example",
}
AUDIO_SUFFIXES = {".mp3", ".wav", ".ogg"}

AUDIO_EXT_RE = re.compile(r"""(?i)(?<![A-Za-z0-9_])[\w./:@%+\-]*\.(?:mp3|wav|ogg)(?:\b|$|[?"'#)\s])""")
NEW_AUDIO_RE = re.compile(
    r"""new\s+Audio\s*\(\s*(?:['"`][^'"`]+['"`]|[^)]*(?:https?:)?//)""",
    re.IGNORECASE,
)
SCRIPT_SRC_RE = re.compile(
    r"""<script\b[^>]*\bsrc\s*=\s*['"]([^'"]+)['"]""",
    re.IGNORECASE,
)
LAN_IP_RE = re.compile(
    r"""(?<![0-9.])(?:"""
    r"""192\.168\.\d{1,3}\.\d{1,3}|"""
    r"""10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"""
    r"""172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"""
    r""")(?![0-9.])"""
)
LINK_LOCAL_RE = re.compile(r"""(?<![0-9.])169\.254\.\d{1,3}\.\d{1,3}(?![0-9.])""")
PRIVATE_HOST_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_$.])((?:[A-Za-z0-9-]+\.)+(?:local|lan|home|internal|localdomain)|(?:[A-Za-z0-9-]+\.)+home\.arpa)(?=:\d|/|['"\s,;\]}>]|$)"""
)
ALLOWED_PRIVATE_HOSTS = {
    "host.docker.internal",
    "gateway.docker.internal",
}
DEFAULT_PATTERN_NAMES = (
    "rfc1918-ipv4",
    "link-local-ipv4",
    "hostname-.local",
    "hostname-.lan",
    "hostname-.home",
    "hostname-.internal",
    "hostname-.localdomain",
    "hostname-home.arpa",
)
EXTERNAL_SRC_RE = re.compile(r"""^(?:https?:)?//""", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    kind: str
    path: str
    line: int
    detail: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"{self.kind}: {loc}: {self.detail}"


def load_user_denylist(
    *,
    env_value: str | None = None,
    file_path: Path | None = None,
    extra: list[str] | None = None,
) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        term = raw.strip()
        if not term or term.startswith("#"):
            return
        key = term.lower()
        if key not in seen:
            seen.add(key)
            terms.append(term)

    if extra:
        for item in extra:
            add(item)
    raw_env = os.environ.get("TIER1_DENYLIST", "") if env_value is None else env_value
    for part in re.split(r"[,;\n]", raw_env or ""):
        add(part)
    path = file_path
    if path is None:
        env_file = os.environ.get("TIER1_DENYLIST_FILE", "").strip()
        if env_file:
            path = Path(env_file)
        else:
            default_local = Path(__file__).resolve().parent / "denylist.local"
            if default_local.is_file():
                path = default_local
    if path is not None and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            add(line)
    return terms


def load_denylist(
    *,
    env_value: str | None = None,
    file_path: Path | None = None,
    extra: list[str] | None = None,
) -> list[str]:
    """Return user-supplied denylist terms. Default generic patterns are separate."""
    return load_user_denylist(env_value=env_value, file_path=file_path, extra=extra)


def denylist_counts(user_terms: list[str] | None = None) -> tuple[int, int]:
    terms = load_user_denylist() if user_terms is None else user_terms
    return len(DEFAULT_PATTERN_NAMES), len(terms)


def _iter_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIR_NAMES]
        for name in filenames:
            yield Path(dirpath) / name


def _rel(root: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def scan_tree(
    root: Path,
    *,
    denylist: list[str] | None = None,
    denylist_env: str | None = None,
    denylist_file: Path | None = None,
) -> list[Finding]:
    root = Path(root)
    terms = denylist if denylist is not None else load_denylist(
        env_value=denylist_env if denylist_env is not None else "",
        file_path=denylist_file,
        extra=[],
    )
    if denylist is None and denylist_env is None and denylist_file is None:
        terms = load_denylist()
    findings: list[Finding] = []
    for path in _iter_files(root):
        rel = _rel(root, path)
        suffix = path.suffix.lower()
        if suffix in AUDIO_SUFFIXES:
            findings.append(Finding("audio-file", rel, 0, path.name))
            continue
        if suffix not in TEXT_SUFFIXES and path.name not in {"Dockerfile", "dockerfile"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if AUDIO_EXT_RE.search(line):
                findings.append(Finding("audio-file", rel, lineno, line.strip()[:160]))
            if NEW_AUDIO_RE.search(line):
                findings.append(Finding("audio-constructor", rel, lineno, line.strip()[:160]))
            for match in SCRIPT_SRC_RE.finditer(line):
                src = match.group(1).strip()
                if EXTERNAL_SRC_RE.search(src):
                    findings.append(Finding("external-script", rel, lineno, src))
            for match in LAN_IP_RE.finditer(line):
                findings.append(Finding("lan-ip", rel, lineno, match.group(0)))
            for match in LINK_LOCAL_RE.finditer(line):
                findings.append(Finding("link-local", rel, lineno, match.group(0)))
            for match in PRIVATE_HOST_RE.finditer(line):
                host = match.group(1)
                if host.lower() not in ALLOWED_PRIVATE_HOSTS:
                    findings.append(Finding("private-host", rel, lineno, host))
            lowered = line.lower()
            for term in terms:
                if term.lower() in lowered:
                    findings.append(Finding("denylist", rel, lineno, term))
    return findings
