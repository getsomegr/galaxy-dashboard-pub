# Setup wizard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:test-driven-development. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve a loopback-only `/setup` page that adds, tests, saves, and removes Galaxy machines.

**Architecture:** `setup_wizard.py` owns validation, merge/write, `docker ps` probes, and error mapping. `server.py` exposes loopback routes and reloads machines after writes. `proto/setup.html` is the form.

**Tech Stack:** Python 3.10+ stdlib, existing `server.py` Docker/SSH helpers, static HTML.

## Global Constraints

- Argv lists only; never `shell=True` or string-built shell commands.
- Never read, print, log, or return SSH key contents; path only.
- Setup routes loopback-only.
- Keep existing `config.json` fields; merge unknown keys.
- `config.json` gitignored; write mode `0600`.
- No real hostnames, IPs, or secrets in commits.
- README diff limited to a new Setup section.

---

### Task 1: Validation and config merge

**Files:**
- Create: `setup_wizard.py`
- Test: `tests/test_setup.py`

**Interfaces:**
- Produces: `validate_machine(payload, existing_ids) -> dict`, `load_raw_config(path) -> dict`, `save_machine(path, machine) -> dict`, `remove_machine(path, machine_id) -> dict`, `public_setup_machines(data) -> list`

- [ ] Write failing tests for unique safe names, host/user format, key path checks, merge, `0600` write, remove.
- [ ] Run `python3 -m unittest tests.test_setup -v` and confirm FAIL.
- [ ] Implement the functions.
- [ ] Re-run tests and confirm PASS.
- [ ] Commit.

### Task 2: Connection test and error mapping

**Files:**
- Modify: `setup_wizard.py`
- Test: `tests/test_setup.py`

**Interfaces:**
- Consumes: validated machine dict compatible with `server.run_docker`.
- Produces: `test_connection(machine) -> dict`, `friendly_error(via, raw) -> str`

- [ ] Write failing tests for success count, mapped errors, argv-only execution, key marker absent from results.
- [ ] Confirm FAIL, implement, confirm PASS, commit.

### Task 3: HTTP routes, loopback, CSRF, missing config

**Files:**
- Modify: `server.py`, `launch.py` if needed, `Dockerfile`, `.dockerignore`
- Create: `proto/setup.html`
- Test: `tests/test_setup.py`, `test_demo.py` if startup behavior changes

- [ ] Write failing HTTP tests for loopback reject, CSRF, save/list/remove, HTML escape, key marker absent from responses and logs.
- [ ] Confirm FAIL, implement routes and page, confirm PASS, commit.

### Task 4: Docs and verification

**Files:**
- Modify: `README.md` (Setup section only)

- [ ] Add Setup section.
- [ ] Run full unittest suite.
- [ ] VM: Docker dummies, local setup, SSH localhost, failure cases, non-loopback reject, gitignore, cleanup.
- [ ] Commit.
