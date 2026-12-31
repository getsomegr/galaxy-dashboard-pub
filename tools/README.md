# Tier 1 verification

From the repository root:

```sh
python tools/verify_tier1.py
```

The command runs `python -m unittest test_demo`, a static source guard, a
`GALAXY_DEMO=1` smoke check, and a Web Audio cue check. Each row is
`CHECKED`, `SKIPPED`, or `FAILED`.

The static guard always loads generic default patterns (RFC1918, link-local
`169.254.0.0/16`, and hostnames ending in `.local`, `.lan`, `.home`,
`.internal`, `.localdomain`, or `home.arpa`). Docker names
`host.docker.internal` and `gateway.docker.internal` are allowed.

Optional personal denylist terms (none are committed):

- environment variable `TIER1_DENYLIST` (comma-separated)
- environment variable `TIER1_DENYLIST_FILE` pointing at a local file
- untracked file `tools/denylist.local`

Headless browser checks look for `TIER1_BROWSER`, then snap/apt Chromium,
then Chrome. The profile directory is created under `$HOME` so snap
confinement can write it. Startup and navigation timeouts default to 30s
and 45s and can be raised with `TIER1_BROWSER_START_TIMEOUT` and
`TIER1_NAV_TIMEOUT`. If no usable browser starts, those checks SKIP with
the reason. They FAIL only on a real page problem.

The Web Audio check looks for `tier1Sfx` (or `tier1_sfx` / `Tier1Sfx`) on
`window` or `window.__g` and skips when those cues are absent. When
`tier1Sfx.render` exists, each cue is rendered offline through that helper.
