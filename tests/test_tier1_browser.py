"""Browser discovery, skip-on-hang, and snap-style HOME profile tests."""

import os
import stat
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.cdp import BrowserUnavailable, find_chrome, make_user_data_dir
from tools.tier1_smoke import classify_browser_failure


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


class BrowserDiscovery(unittest.TestCase):
    def test_env_override_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "my-chrome"
            _write_exec(fake, "#!/bin/sh\nexit 0\n")
            with patch.dict(os.environ, {"TIER1_BROWSER": str(fake)}):
                self.assertEqual(find_chrome(), str(fake))

    def test_missing_override_returns_none_when_no_candidates(self):
        with patch.dict(os.environ, {"TIER1_BROWSER": "/no/such/tier1-browser"}):
            with patch("tools.cdp.CHROME_CANDIDATES", ()):
                self.assertIsNone(find_chrome())


class UserDataDir(unittest.TestCase):
    def test_profile_dir_is_under_home_not_tmp(self):
        home = Path.home().resolve()
        path = make_user_data_dir()
        self.addCleanup(lambda: __import__("shutil").rmtree(path, ignore_errors=True))
        resolved = Path(path).resolve()
        self.assertTrue(
            str(resolved).startswith(str(home) + os.sep) or resolved == home,
            f"{resolved} is not under HOME {home}",
        )
        self.assertFalse(str(resolved).startswith("/tmp/"))


class BrowserSkipClassification(unittest.TestCase):
    def test_navigate_timeout_is_skip_not_fail(self):
        status, reason = classify_browser_failure(
            TimeoutError("timed out waiting for Page.navigate")
        )
        self.assertEqual(status, "SKIPPED")
        self.assertIn("Page.navigate", reason)

    def test_console_error_is_not_classified_here(self):
        status, reason = classify_browser_failure(RuntimeError("console.error: boom"))
        self.assertEqual(status, "FAILED")
        self.assertIn("boom", reason)


class HangAndSnapSim(unittest.TestCase):
    def test_hanging_browser_raises_unavailable(self):
        from tools.cdp import ChromeSession

        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "hang-chrome"
            _write_exec(
                fake,
                textwrap.dedent(
                    """\
                    #!/bin/sh
                    sleep 30
                    """
                ),
            )
            session = ChromeSession(binary=str(fake), start_timeout=1.5)
            with self.assertRaises(BrowserUnavailable) as ctx:
                session.__enter__()
            session.__exit__(None, None, None)
            self.assertIn("DevTools", str(ctx.exception))

    def test_snap_style_tmp_profile_is_unavailable_or_skipped(self):
        from tools.cdp import ChromeSession

        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "snap-chrome"
            _write_exec(
                fake,
                textwrap.dedent(
                    """\
                    #!/bin/sh
                    udd=""
                    for a in "$@"; do
                      case "$a" in
                        --user-data-dir=*) udd="${a#--user-data-dir=}" ;;
                      esac
                    done
                    case "$udd" in
                      "$HOME"/*) exec /usr/bin/google-chrome-stable "$@" ;;
                      *) echo "snap confinement: cannot write $udd" >&2; sleep 30 ;;
                    esac
                    """
                ),
            )
            # Force a /tmp profile to prove the restriction is detected.
            session = ChromeSession(
                binary=str(fake),
                start_timeout=2.0,
                user_data_dir=tempfile.mkdtemp(prefix="tier1-outside-home-"),
            )
            with self.assertRaises(BrowserUnavailable):
                session.__enter__()
            session.__exit__(None, None, None)
