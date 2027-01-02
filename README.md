# Galaxy Dashboard

![Galaxy Dashboard](docs/media/hero.png)

![Demo walkthrough](docs/media/demo.gif)

[Watch the demo with sound](docs/media/demo.mp4) (73 seconds).

Galaxy Dashboard is a homelab board that auto-detects every running Docker container on the machines you give it access to, with no app lists.

- Add a machine once. New containers show up on their own. You never keep a list of apps.
- Containers that share a Compose project are grouped. A standalone container still appears by itself.
- Open a machine, then a project, to see health, CPU, memory, and recent logs.

## Try it in 60 seconds

This demo needs no config. It uses fictional machines only: AURORA, PRISM, and EMBER.

```sh
git clone https://github.com/getsomegr/galaxy-dashboard-pub.git
cd galaxy-dashboard-pub
docker compose up --build demo
```

Open [http://localhost:8766](http://localhost:8766). Click the black hole to open the galaxy. You should see those three machines, nine projects, and fifteen containers.

A short look around: select PRISM, then immich, then switch between its four containers. CPU, memory, and logs should follow the selection.

Stop with Ctrl+C, then run `docker compose down`.

No Docker Compose? Python 3.10 or newer can run the same demo with no extra packages:

```sh
GALAXY_DEMO=1 python3 launch.py
```

Then open the same URL.

## Real setup

Point Galaxy at machines you control. Discovery talks to Docker in one of two ways: locally on this computer, or over SSH.

You need Python 3.10 or newer for this path. The account that starts Galaxy must be able to run `docker ps`. For SSH machines, the SSH client must be installed here, and the remote account must be able to run Docker with a key that works without a password prompt.

Start configured mode from the repository root. No config file is needed to get started:

```sh
GALAXY_DEMO=0 python3 launch.py
```

On the **same computer running Galaxy**, open [http://127.0.0.1:8766/setup](http://127.0.0.1:8766/setup).

1. Add a machine or choose local Docker.
2. Test the connection.
3. Save the machine. The wizard writes `config.json` for you (mode `600`) and applies the configuration.
4. Open [http://127.0.0.1:8766](http://127.0.0.1:8766) and click the black hole. Running containers on each reachable machine should appear.

Setup is localhost-only and works with the Python launch, not Docker Compose (Compose bridges requests through a non-loopback IP and mounts `config.json` read-only). If a forwarded connection appears non-local to Galaxy and receives a 403, the safety check is working as intended. Use the setup page directly on the computer running Galaxy rather than weakening the restriction. Key contents are never shown.

If `config.json` is missing, configured mode starts with zero machines so you can add them in the wizard. If an existing file is unreadable, malformed, or has an invalid machine entry, startup prints a configuration error.

### Advanced: edit the configuration by hand

Copy the example config and edit the copy. `config.json` is gitignored.

```sh
test -f config.json || cp config.example.json config.json
```

Give each machine a unique `id`. A local-only config can be this small:

```json
{"machines": [{"id": "workshop", "docker": {"via": "local"}}]}
```

To add a machine reached over SSH, set `host` to a name or address you control, such as `my-server`:

```json
{
  "machines": [
    {"id": "workshop", "docker": {"via": "local"}},
    {
      "id": "nas",
      "host": "my-server",
      "docker": {"via": "ssh", "user": "you", "key": "~/.ssh/id_ed25519"}
    }
  ]
}
```

An SSH alias from `~/.ssh/config` that already defines its own user, key, and ProxyCommand works as `host` with no `docker.key`.

The remote SSH user needs Docker socket access, for example membership in the `docker` group. Without it, the machine shows offline with a `permission denied ... docker.sock` error.

Do not run `config.example.json` unchanged. It points at documentation addresses and a placeholder SSH user.

Once you've saved the config, start the Python server with the command above and open the dashboard. See [Compose with a real config](#compose-with-a-real-config) for the advanced containerized setup.

## Safety

Galaxy needs permission to talk to Docker on each machine you configure, either through the local Docker socket or through SSH that can run Docker there. The dashboard only reads: it lists running containers, reads stats, inspects a selected container, and fetches recent logs. It does not start, stop, or change containers. The web UI has no login of its own, and anyone who can open it can read those logs. Keep it on localhost or behind your own access control. Do not expose it to the internet. Full policy: [SECURITY.md](SECURITY.md).

## Configuration reference

Configured mode reads `config.json` in the repository root. Demo mode ignores that file.

Each entry in `machines` needs a unique `id` (letters, digits, `.`, `_`, `-`). Optional fields:

| Field | Meaning |
| --- | --- |
| `label` | Display name. Defaults to the id in uppercase. |
| `color` | Six-digit hex color, such as `#5eead4`. |
| `timeout` | Seconds to wait on Docker commands for that machine. |
| `host` | Required when `docker.via` is `ssh`. Hostname or address. |
| `docker.via` | `local` or `ssh`. Defaults to `local`. |
| `docker.user` | SSH user. |
| `docker.port` | SSH port, 1 to 65535. |
| `docker.key` | Path to the SSH private key. |
| `docker.host` or `docker.socket` | Optional `DOCKER_HOST` for local discovery. |

Optional `constellation` draws dependency lines between apps:

```json
"constellation": {
  "deps": [["workshop:docs", "workshop:proxy", "proxy"]],
  "labels": {"workshop:docs": "Docs"}
}
```

Environment variables:

| Variable | Default | Used by |
| --- | --- | --- |
| `GALAXY_DEMO` | `0` | `launch.py`. `1` serves the demo fixture. Other values fail at startup. |
| `GALAXY_HOST` | `127.0.0.1` | Demo and configured mode. Configured mode also accepts `HOST`. |
| `GALAXY_PORT` | `8766` | Demo and configured mode. Configured mode also accepts `PORT`. |
| `CONFIG_PATH` | `config.json` next to `server.py` | Configured mode only. |
| `CACHE_TTL` | `5` | Seconds to reuse a Docker query. |
| `CMD_TIMEOUT` | `6` | Default Docker command timeout, in seconds. |
| `SSH_CONNECT_TIMEOUT` | `3` | SSH connect timeout, 1 to 60 seconds. |

### Compose with a real config

The `dashboard` service is behind the `configured` profile. It mounts `config.json` read-only. The container user is UID 10001, so that file must be readable by others, for example mode `644`. A `600` file owned by your login user — including one written by `/setup` — fails with permission denied (`chmod 644 config.json` first). If `config.json` is missing, Compose fails before startup. Use the Python launch above for `/setup`, not Compose.

Compose defaults to SSH discovery. The Compose file does not mount SSH keys. Put the needed private key and a `known_hosts` file in a dedicated directory outside the checkout. Name the key to match `docker.key` in `config.json`. Inside the container, `~` is `/home/galaxy`. UID 10001 must be able to read the private key.

```sh
export SSH_DIR="$HOME/galaxy-ssh"
docker compose build dashboard
docker compose run --rm --service-ports \
  -v "${SSH_DIR:?Set SSH_DIR to the dedicated SSH directory}:/home/galaxy/.ssh:ro" dashboard
```

Compose publishes port 8766 only on loopback (`127.0.0.1`).

#### SSH files and aliases under Compose

The container runs as UID 10001, and OpenSSH refuses a config or key that it cannot read safely. Prepare the dedicated directory for that user:

- Make the directory, the `config` file, the private key, and `known_hosts` owned by UID 10001, for example `sudo chown -R 10001:10001 "$SSH_DIR"`. If they stay owned by your login user, SSH stops with `Bad owner or permissions on /home/galaxy/.ssh/config`.
- Use mode `700` for the directory and `600` for the files. Do not mount your own `~/.ssh` directly: it is normally mode `700` and owned by you, so UID 10001 cannot read it. Galaxy then reports the machine as unreachable, often as `ssh timed out`, because the alias is never read.
- If `host` in `config.json` is an SSH alias, copy your SSH `config` into the directory. The alias supplies the user, key, and any `ProxyCommand`, so `docker.key` can be left out. Include every file the alias names, such as the `UserKnownHostsFile`.
- If the alias uses a `ProxyCommand`, that program is not in the image. Mount it, and anything it runs, at the same absolute path inside the container, and make each one executable by UID 10001. If the proxy reads a credentials file, mount that file too and make it readable by UID 10001, for example with `sudo setfacl -m u:10001:r <file>`. Otherwise SSH fails with `not found` or `Permission denied` for the proxy program.
- The container needs outbound network access to reach the remote host. If SSH stops at `Connection timed out during banner exchange`, check that the Compose network can reach the internet.

To discover local containers from Compose, use the opt-in `socket` profile. Point `config.json` at the local engine, for example `{"machines": [{"id": "workshop", "docker": {"via": "local"}}]}`. Then:

```sh
DOCKER_GID=$(stat -c %g /var/run/docker.sock) \
  docker compose --profile socket up -d dashboard-socket
```

That profile mounts `/var/run/docker.sock` read-only and adds `DOCKER_GID` so UID 10001 can read the socket. Leave the profile unset unless you intend to grant that access.

## How discovery works

On each configured machine, Galaxy runs `docker ps` without `-a`. Only running containers are listed. Stopped containers stay hidden.

It groups rows by the `com.docker.compose.project` label. If that label is missing, the container is its own group. Optional display names or icons are not required.

When you open a container, Galaxy runs `docker inspect`, `docker stats --no-stream`, and `docker logs --tail 40`. Results are cached for a few seconds (`CACHE_TTL`, default 5). The page polls about every 6 seconds.

Local discovery runs the Docker CLI on this computer. SSH discovery runs the same Docker commands on the remote host with `BatchMode=yes`, so a missing key or host prompt fails instead of hanging.

## Architecture

- `launch.py` chooses demo mode or configured discovery.
- `server.py` serves the board and a read-only JSON API. Python standard library only.
- `proto/index.html`, `proto/assets/`, and `proto/icons/` are the frontend.
- `demo/demo-data.json` is the fictional snapshot used when `GALAXY_DEMO=1`.
- `config.example.json` shows the SSH config format.
- `Dockerfile` builds a small image with Python, the Docker CLI, and an SSH client.

HTTP API, all GET:

- `/api/machines` lists configured or demo machines.
- `/api/constellation` returns optional dependency lines.
- `/api/machine/<id>/services` lists that machine's running containers and groups.
- `/api/machine/<id>/service/<name>` (or `/container/<name>`) returns detail, stats, and logs.

See the [demo contract](demo/README.md) for fixture details.

## Troubleshooting

**The page loads but the galaxy is empty.** Click the black hole. The first screen is a starfield with that hint.

**Configured mode exits immediately.** Read the `Configuration error:` line. Copy `config.example.json` to `config.json` and fix the named field.

**A machine shows as unreachable.** For local discovery, confirm `docker ps` works as the same user that started Galaxy. For SSH, confirm the key works with `ssh -o BatchMode=yes` and that the remote user can run Docker.

**Compose says permission denied on `config.json`.** Make the file readable by UID 10001, for example `chmod 644 config.json`.

**Port 8766 is already in use.** Stop the other Galaxy process, or set `GALAXY_PORT` (and `PORT` in configured mode).

**Demo data instead of your machines.** Unset `GALAXY_DEMO` or set it to `0`. Demo mode never reads `config.json`.

**`docker compose up` starts only the demo.** That is the default. Name `dashboard` or `dashboard-socket` when you want a real config. The socket service also needs `--profile socket`.

## Contributing

Start with the demo above. Read [CONTRIBUTING.md](CONTRIBUTING.md) before you open a change. Use fictional machine names. Keep real logs, addresses, configs, and keys out of issues and pull requests.

See [ROADMAP.md](ROADMAP.md) for work toward the first release.

## License

MIT. See [LICENSE](LICENSE).
