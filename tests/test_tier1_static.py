"""Unit tests for the Tier 1 static guard. Run from the repo root."""

import os
import tempfile
import unittest
from pathlib import Path

from tools.tier1_static import scan_tree


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class StaticGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        _write(self.root, "proto/index.html", "<html><script>console.log('ok')</script></html>\n")

    def scan(self, **kwargs):
        return scan_tree(self.root, **kwargs)

    def test_clean_tree_passes(self):
        findings = self.scan()
        self.assertEqual(findings, [])

    def test_css_waves_is_not_an_audio_file(self):
        _write(
            self.root,
            "proto/index.html",
            "#departureSound.muted .waves{display:none}\n",
        )
        self.assertEqual(self.scan(), [])

    def test_audio_extension_url_fails(self):
        _write(self.root, "proto/index.html", "const u = 'click.mp3';\n")
        kinds = {item.kind for item in self.scan()}
        self.assertIn("audio-file", kinds)

    def test_committed_audio_file_fails(self):
        (self.root / "proto" / "click.wav").write_bytes(b"RIFF")
        kinds = {item.kind for item in self.scan()}
        self.assertIn("audio-file", kinds)

    def test_new_audio_with_url_fails(self):
        _write(self.root, "proto/app.js", "const a = new Audio('https://cdn.example/sfx');\n")
        kinds = {item.kind for item in self.scan()}
        self.assertIn("audio-constructor", kinds)

    def test_external_script_src_fails(self):
        _write(
            self.root,
            "proto/index.html",
            '<script src="https://cdn.example/app.js"></script>\n',
        )
        kinds = {item.kind for item in self.scan()}
        self.assertIn("external-script", kinds)

    def test_relative_script_src_passes(self):
        _write(self.root, "proto/index.html", '<script src="app.js"></script>\n')
        _write(self.root, "proto/app.js", "console.log(1)\n")
        self.assertEqual(self.scan(), [])

    def test_private_lan_ips_fail(self):
        _write(
            self.root,
            "proto/index.html",
            "hosts = ['192.168.0.10', '10.1.2.3', '172.16.0.9', '172.31.255.1']\n",
        )
        kinds = {item.kind for item in self.scan()}
        self.assertEqual(kinds, {"lan-ip"})
        self.assertGreaterEqual(len(self.scan()), 4)

    def test_documentation_and_loopback_ips_pass(self):
        _write(
            self.root,
            "config.example.json",
            '{"host": "192.0.2.10", "bind": "127.0.0.1", "any": "0.0.0.0"}\n',
        )
        self.assertEqual(self.scan(), [])

    def test_empty_denylist_does_not_flag_terms(self):
        _write(self.root, "proto/index.html", "label = 'example-host'\n")
        self.assertEqual(self.scan(denylist=[]), [])

    def test_denylist_term_fails(self):
        _write(self.root, "proto/index.html", "label = 'example-host'\n")
        findings = self.scan(denylist=["example-host"])
        self.assertEqual([item.kind for item in findings], ["denylist"])

    def test_denylist_from_env_and_local_file(self):
        _write(self.root, "proto/index.html", "a='alpha-term' b='bravo-term'\n")
        local = self.root / "denylist.local"
        local.write_text("bravo-term\n", encoding="utf-8")
        findings = self.scan(
            denylist_env="alpha-term",
            denylist_file=local,
        )
        terms = sorted(item.detail for item in findings)
        self.assertEqual(terms, ["alpha-term", "bravo-term"])

    def test_default_generic_patterns_flag_private_hosts(self):
        _write(
            self.root,
            "proto/index.html",
            "hosts = ['printer.local', 'nas.lan', 'box.home', 'svc.lab.internal',"
            " 'gw.localdomain', '169.254.10.20']\n",
        )
        findings = self.scan()
        details = {item.detail.lower() for item in findings}
        for needle in (
            "printer.local",
            "nas.lan",
            "box.home",
            "svc.lab.internal",
            "gw.localdomain",
            "169.254.10.20",
        ):
            self.assertTrue(
                any(needle in item for item in details),
                f"expected default pattern hit for {needle}, got {details}",
            )

    def test_default_patterns_ignore_js_and_css_false_positives(self):
        _write(
            self.root,
            "proto/index.html",
            "try{localStorage.getItem('x')}catch{}\n"
            ".local{display:none}\n"
            "const loc=meta.local&&/^https?:/i.test(meta.local)?meta.local:'';\n"
            "ORBIT_GLYPHS['home-assistant']=1;\n",
        )
        self.assertEqual(self.scan(), [])

    def test_docker_internal_hostname_is_allowed(self):
        _write(
            self.root,
            "proto/index.html",
            "UPSTREAM_BASE_URL = host.docker.internal:9999\n",
        )
        self.assertEqual(self.scan(), [])

    def test_denylist_counts_report_defaults_and_user_terms(self):
        from tools.tier1_static import denylist_counts

        defaults, user = denylist_counts(user_terms=["example-host"])
        self.assertGreater(defaults, 0)
        self.assertEqual(user, 1)


class CueDetection(unittest.TestCase):
    def test_detects_tier1_sfx_identifier(self):
        from tools.tier1_webaudio import find_cue_markers

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proto = root / "proto"
            proto.mkdir()
            (proto / "index.html").write_text("const tier1Sfx = {};\n", encoding="utf-8")
            self.assertTrue(find_cue_markers(root))

    def test_repo_cue_markers_match_source(self):
        from tools.tier1_webaudio import find_cue_markers

        repo = Path(__file__).resolve().parents[1]
        proto = repo / "proto" / "index.html"
        text = proto.read_text(encoding="utf-8") if proto.is_file() else ""
        markers = find_cue_markers(repo)
        if "tier1Sfx" in text or "tier1_sfx" in text or "Tier1Sfx" in text:
            self.assertTrue(markers)
        else:
            self.assertEqual(markers, [])


if __name__ == "__main__":
    unittest.main()
