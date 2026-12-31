"""Detect and, when present, render Tier 1 Web Audio cues offline."""

from __future__ import annotations

import re
from pathlib import Path

from tools.cdp import BrowserUnavailable, ChromeSession, find_chrome, nav_timeout
from tools.tier1_smoke import classify_browser_failure

CUE_RE = re.compile(r"\b(?:tier1Sfx|tier1_sfx|Tier1Sfx|tier1SFX)\b")
SOURCE_SUFFIXES = {".html", ".js", ".css"}


def find_cue_markers(root: Path) -> list[str]:
    root = Path(root)
    hits: list[str] = []
    proto = root / "proto"
    search_roots = [proto] if proto.is_dir() else [root]
    for folder in search_roots:
        for path in folder.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if CUE_RE.search(text):
                hits.append(str(path.relative_to(root)))
    return hits


def run_webaudio_check(page_url: str, repo_root: Path) -> tuple[str, str]:
    markers = find_cue_markers(repo_root)
    if not markers:
        return "SKIPPED", "no tier1Sfx (or similar) cue markers in dashboard source"
    if not find_chrome():
        return "SKIPPED", "tier1 cues exist but no headless browser is available"
    harness = (Path(__file__).resolve().parent / "webaudio_harness.js").read_text(encoding="utf-8")
    try:
        with ChromeSession() as chrome:
            chrome.navigate(page_url, timeout=nav_timeout())
            chrome.drain(2.0)
            result = chrome.evaluate(harness, timeout=45.0)
    except Exception as exc:  # noqa: BLE001
        status, reason = classify_browser_failure(exc)
        if status == "SKIPPED":
            return "SKIPPED", f"browser could not load the demo page: {reason}"
        return "FAILED", f"webaudio page check failed: {reason}"
    if not isinstance(result, dict):
        return "FAILED", f"unexpected harness result: {result!r}"
    status = result.get("status")
    if status == "missing":
        return "FAILED", "cue markers found in source but tier1Sfx is missing at runtime (checked window.tier1Sfx and window.__g.tier1Sfx)"
    if status == "empty":
        return "FAILED", "tier1Sfx exists but exposes no callable cues"
    cues = result.get("cues") or []
    failures = [cue for cue in cues if not cue.get("ok")]
    if failures:
        details = []
        for cue in failures:
            if cue.get("error"):
                details.append(f"{cue.get('name')}: {cue['error']}")
            elif cue.get("silent"):
                details.append(f"{cue.get('name')}: silent (peak={cue.get('peak')})")
            elif cue.get("clipped"):
                details.append(f"{cue.get('name')}: clipped (peak={cue.get('peak')})")
            else:
                details.append(f"{cue.get('name')}: failed")
        return "FAILED", "; ".join(details)
    names = ", ".join(cue.get("name", "?") for cue in cues)
    return "CHECKED", f"rendered {len(cues)} cue(s): {names}"
