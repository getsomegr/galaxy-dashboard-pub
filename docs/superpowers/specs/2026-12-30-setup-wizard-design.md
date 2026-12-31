# Setup wizard design

Date: 2026-12-30
Branch: `fam/c-setup`
Base: `15777e5`

## Goal

A homelabber can open a page served by Galaxy itself, add machines one at a
time, test Docker access, and save `config.json` without hand-editing JSON.

## Approaches considered

1. **Served `/setup` page (chosen).** Same process as the dashboard. Works
   with the existing stdlib HTTP server. First-run can start with no
   `config.json`.
2. **Separate setup server on another port.** Extra process and docs; easy
   to forget. Rejected.
3. **CLI-only wizard.** User asked for a served page unless a page is
   impractical. A page is practical.

## UX

Single page at `http://127.0.0.1:8766/setup`:

- Left/top: saved machines with Remove.
- Form: machine name; connection type radios **Local Docker** or **SSH**.
- SSH fields: host, SSH user, SSH key path.
- **Test connection** runs `docker ps` and reports success plus container
  count, or a plain-English error.
- **Save machine** validates, merges into `config.json`, refreshes the list.
- Link to the dashboard. After save, discovery uses the new list without a
  restart.

If `config.json` is missing, configured mode still starts, with zero
machines, and logs that `/setup` is available. Malformed JSON still fails
startup.

## Architecture

- `setup_wizard.py`: validation, config merge/write, connection test, error
  mapping, loopback/CSRF helpers. Never opens a private key file.
- `server.py`: `/setup` and `/api/setup/*`; reload machines after save.
- `proto/setup.html`: form UI. Render machine names with `textContent`.
- `launch.py`: unchanged entry; `server.main()` handles missing config.

Machine JSON stays the existing shape:

```json
{"id": "workshop", "label": "workshop", "docker": {"via": "local"}}
```

```json
{"id": "nas", "label": "nas", "host": "nas.example", "docker": {"via": "ssh", "user": "docker", "key": "/home/you/.ssh/id_ed25519"}}
```

Unknown top-level keys (including `constellation`) are preserved.

## Security

- `/setup` and `/api/setup/*` accept only loopback clients (`127.0.0.1`,
  `::1`, IPv4-mapped loopback), even if the process binds wider.
- POST requires a per-process CSRF token (`X-Setup-Token`) and a same-origin
  `Origin` or `Referer` when those headers are present.
- Commands use argv lists. No `shell=True`.
- Key path is stored; key bytes are never read, logged, or returned.
- `config.json` stays gitignored and is written mode `0600`.

## Testing

Unit tests for validation, merge/write, loopback, CSRF, error mapping, and
key-content secrecy. Existing tests stay green. Manual VM checks: local
Docker, SSH to localhost, failure cases, non-loopback reject.
