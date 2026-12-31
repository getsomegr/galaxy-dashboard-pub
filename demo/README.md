# Demo mode

Follow the [demo quickstart](../README.md#preview-the-demo) for Docker
Compose, a POSIX shell or PowerShell. Open `http://localhost:8766`. Click
the black hole to open the galaxy. Select PRISM, then immich, and switch
between its four containers to see individual CPU, memory and log samples.

## Server contract

`launch.py` selects the data source before loading any machine configuration.
`GALAXY_DEMO=1` reads only `demo/demo-data.json` for machine data. It skips
`config.json`, Docker and SSH, even for unknown IDs. A missing or malformed
fixture stops startup. With the variable unset or set to `0`, the launcher
delegates to `server.main()`. Other values fail at startup.

The fixture contains a `machines` array. Each machine has a unique `id`,
a display `label`, a hex `color`, numeric `host_stats` and a flat
`containers` array. Each container has a unique name within its machine.
The snapshot is fixed across polls. Percentages, memory usage and cumulative
network counters use Docker-style strings. Ports describe internal listeners
only. All logs and identifiers are synthetic.

The demo uses the same HTTP handler as configured discovery.

- `GET /api/machines` lists IDs, labels, colors and `via: "demo"`.
- `GET /api/constellation` returns empty `deps` and `labels` in demo mode.
  The page draws the fictional demo map instead.
- `GET /api/machine/<id>/services` returns the machine summary, host stats,
  containers and apps. The server groups containers by `compose_project`
  and chooses the primary member using the same rules as Docker discovery.
- `GET /api/machine/<id>/service/<name>` and the `container` alias return
  the matching container with stats and logs. Unknown machines and
  containers return HTTP 404.
