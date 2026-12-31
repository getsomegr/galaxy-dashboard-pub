#!/usr/bin/env python3
"""Run demo unittests plus Tier 1 smoke, static, and Web Audio checks.

Usage (from the repository root):

    python tools/verify_tier1.py
    python3 tools/verify_tier1.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.tier1_smoke import DemoServer, run_browser_smoke, run_http_smoke  # noqa: E402
from tools.tier1_static import denylist_counts, load_denylist, scan_tree  # noqa: E402
from tools.tier1_webaudio import run_webaudio_check  # noqa: E402


def _run_unittest() -> tuple[str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "test_demo"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        return "CHECKED", "python -m unittest test_demo passed"
    tail = "\n".join(output.strip().splitlines()[-20:])
    return "FAILED", f"python -m unittest test_demo exited {proc.returncode}\n{tail}"


def _run_static() -> tuple[str, str]:
    user_terms = load_denylist()
    findings = scan_tree(REPO_ROOT, denylist=user_terms)
    defaults, users = denylist_counts(user_terms)
    counts = f"default patterns loaded: {defaults}; user terms loaded: {users}"
    if not findings:
        return (
            "CHECKED",
            "no external audio, external scripts, LAN IPs, private hosts, or denylist hits; "
            + counts,
        )
    lines = [item.format() for item in findings[:40]]
    more = "" if len(findings) <= 40 else f"\n... {len(findings) - 40} more"
    return "FAILED", counts + "\n" + "\n".join(lines) + more


def main() -> int:
    rows: list[tuple[str, str, str]] = []

    status, detail = _run_unittest()
    rows.append(("unittest-demo", status, detail))

    status, detail = _run_static()
    rows.append(("static-guard", status, detail))

    server: DemoServer | None = None
    http_ok = False
    try:
        server = DemoServer(REPO_ROOT)
        server.__enter__()
        http_status, http_detail = run_http_smoke(server)
        rows.append(("smoke-http", http_status, http_detail))
        http_ok = http_status == "CHECKED"
        if http_ok:
            b_status, b_detail = run_browser_smoke(server.base + "/")
            rows.append(("smoke-browser", b_status, b_detail))
        else:
            rows.append(("smoke-browser", "SKIPPED", "demo HTTP smoke check did not pass"))
    except Exception as exc:  # noqa: BLE001
        rows.append(("smoke-http", "FAILED", f"could not start demo server: {exc}"))
        rows.append(("smoke-browser", "SKIPPED", "demo server did not start"))
        http_ok = False

    if not http_ok or server is None:
        rows.append(("webaudio", "SKIPPED", "demo server smoke check did not pass"))
    else:
        try:
            w_status, w_detail = run_webaudio_check(server.base + "/", REPO_ROOT)
            rows.append(("webaudio", w_status, w_detail))
        except Exception as exc:  # noqa: BLE001
            rows.append(("webaudio", "FAILED", f"webaudio check failed: {exc}"))

    if server is not None:
        server.__exit__(None, None, None)

    print("Tier 1 verify")
    print("=============")
    failed = False
    for name, state, detail in rows:
        print(f"{state:8} {name}")
        for line in str(detail).splitlines() or [""]:
            print(f"         {line}")
        if state == "FAILED":
            failed = True
    print("-------------")
    checked = sum(1 for _, state, _ in rows if state == "CHECKED")
    skipped = sum(1 for _, state, _ in rows if state == "SKIPPED")
    failed_n = sum(1 for _, state, _ in rows if state == "FAILED")
    print(f"CHECKED {checked}  SKIPPED {skipped}  FAILED {failed_n}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
