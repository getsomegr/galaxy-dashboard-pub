# Security

This document describes what Galaxy Dashboard actually does on this
branch. It does not claim protections the code does not implement.

## Threat model

Galaxy is a local viewer for a homelab. A person who can reach the HTTP
port can see which machines are configured, which containers are running,
CPU and memory samples, and the last 40 log lines of a selected
container. The process that serves that page can also talk to Docker,
either on the same computer or over SSH.

The people this design assumes:

- You run it for yourself, on a machine you control.
- Other people on the same LAN or VPN might be able to open the port
  unless you keep the default loopback bind or put auth in front.
- Container logs may contain tokens, passwords, or personal data. Galaxy
  shows those logs as Docker returns them.

Galaxy is not a multi-user product, not an internet-facing service, and
not a sandbox around Docker or SSH.

## What the app does

Configured mode (`GALAXY_DEMO=0`, the `launch.py` default) reads
`config.json` and, for each machine, runs the Docker CLI.

Local discovery (`"via": "local"`) runs `docker` on the computer that
started Galaxy. If `docker.host` or `docker.socket` is set, that value is
copied into `DOCKER_HOST` for those commands.

SSH discovery (`"via": "ssh"`) runs `ssh` with `BatchMode=yes` and then
a remote `docker` command. The remote argv is built only from a fixed
subcommand list plus a validated container name.

Demo mode (`GALAXY_DEMO=1`) serves `demo/demo-data.json` only. It does
not read `config.json`, Docker, or SSH.

The UI and JSON API succeed only for `GET`. `POST`, `PUT`, `PATCH`, and
`DELETE` return 405. Other methods are unimplemented by the handler.

The Docker CLI invocations in `server.py` are:

| Intent | CLI | Where the argv is built |
| --- | --- | --- |
| List running containers | `docker ps --format json` (fallback `docker ps --format "{{json .}}"`) | `server.py:668`, format flags at `server.py:558` and `server.py:566` |
| Sample usage for those containers | `docker stats --no-stream --format json` (same fallback) | `server.py:702` |
| Inspect one container | `docker inspect <name>` | `server.py:741` |
| Sample usage for that container | `docker stats --no-stream <name> --format json` | `server.py:787` |
| Tail logs | `docker logs --tail 40 <name>` | `server.py:810` |

Local commands are `["docker", *args]` at `server.py:324`. SSH wraps the
same args at `server.py:349`. Galaxy never talks to the Docker HTTP API
itself; the Docker CLI does. Those CLI calls correspond to read
endpoints such as `GET /containers/json`, `GET /containers/{id}/json`,
`GET /containers/{id}/stats`, and `GET /containers/{id}/logs`.

No dashboard route or `server.py` / `launch.py` code path runs
`docker start`, `stop`, `restart`, `kill`, `rm`, `exec`, `pull`, `run`,
`compose up`, or any other mutating Docker command. Container names
from the URL must match `^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$`
(`server.py:35`, checked at `server.py:727`). SSH arguments are passed
through `shlex.quote` (`server.py:349`).

That is read-only **behavior of this application**. It is not a
read-only **capability** of the Docker socket or of an SSH account that
can run Docker. See below.

`docker inspect` output includes container environment variables. The
JSON API does not forward `Config.Env`. It does forward the last 40 log
lines, truncated to 16 KiB (`server.py:30`, `server.py:808-822`). Treat
log access as secret access.

## What the app does not protect against

- No authentication, sessions, API keys, or login page.
- No TLS. The server is plain HTTP (`http.server`).
- No CORS headers. Browser pages on other origins cannot read responses
  through normal CORS, but any client that can open the port can call
  the API directly.
- No CSRF tokens. The API is unauthenticated GET.
- No rate limit beyond a 5 second in-process cache (`CACHE_TTL`).
- No Host-header allowlist.
- No check that SSH private keys are mode `600`, or that `~/.ssh` is
  mode `700`.
- No pinning of SSH host keys beyond OpenSSH `StrictHostKeyChecking=accept-new`.
- No forced-command wrapper. If the remote account can run arbitrary
  Docker commands, a stolen key or a compromised Galaxy process can too.
- Demo mode uses the same unauthenticated HTTP handler as configured
  mode.

If Galaxy is compromised, or if someone else can open its port, they get
whatever Docker or SSH access that process already has.

## Docker socket reality

The optional Compose profile `socket` bind-mounts
`/var/run/docker.sock` to `/var/run/docker.sock` with `read_only: true`
(`docker-compose.yml`). Default Compose services do not mount the
socket.

A `:ro` bind mount does **not** make the Docker API read-only. It only
stops the container from replacing or deleting the socket inode. Anyone
who can open `/var/run/docker.sock` can speak the full Docker API. That
is root-equivalent control of the host: start privileged containers,
mount host paths, and read other containers' data.

This repository does **not** ship or configure a Docker socket proxy
(for example `tecnativa/docker-socket-proxy` with only selected GET
endpoints enabled). A proxy that allows only the GET endpoints Galaxy
needs is safer than handing the raw socket to the dashboard container,
because a bug or compromise in Galaxy would then be limited to those
reads. Even a GET-only proxy still exposes inspect data and logs to
whoever can reach the proxy, so it is a reduction of blast radius, not
a substitute for keeping the dashboard private.

Safer options, in order:

1. Prefer demo mode, or run Galaxy on the host with Python and a user
   that can already run `docker ps`, without putting the dashboard
   container on the socket.
2. Prefer SSH discovery to a dedicated account over mounting the local
   socket into Compose.
3. If you must use the socket profile, keep the published port on
   loopback, treat the container as root-equivalent, and consider a
   GET-only socket proxy in front of the real socket. Galaxy does not
   set that proxy up for you.

Membership in the host `docker` group is the same class of privilege as
socket access.

## SSH

Remote hosts are reached only when `config.json` sets `"via": "ssh"`.
`server.py` then runs the system `ssh` client (`server.py:326-350`):

- `BatchMode=yes` (no password or passphrase prompt)
- `ConnectTimeout` from `SSH_CONNECT_TIMEOUT` (default 3 seconds)
- `ConnectionAttempts=1`
- `StrictHostKeyChecking=accept-new` (trust on first use; a changed key
  fails later connections)
- optional `-p` from `docker.port`
- optional `-i` from `docker.key` after `~` expansion
- target `user@host` or `host`
- remote command: `docker` plus shell-quoted arguments

Keys are **not** copied into the Git tree or the image. The Dockerfile
installs `openssh-client` and copies only `server.py`, `launch.py`,
`proto/`, and `demo/demo-data.json`. For Compose SSH discovery, the
README mounts a dedicated host directory at `/home/galaxy/.ssh:ro`. That
directory is expected to contain the private key named in `docker.key`
and a `known_hosts` file. If `docker.key` is omitted, OpenSSH uses its
normal default identities and agent.

The code does not enforce key permissions. On a normal OpenSSH install
you still want:

- private key mode `600`
- `~/.ssh` mode `700`
- `known_hosts` not writable by other users

UID 10001 inside the Compose image must be able to read the mounted
key. A host file that is mode `600` and owned by your login user will
not be readable by that UID. Grant read access to UID 10001 without
making the key world-readable.

Least privilege that this app does **not** implement, and that you
should add yourself if you use SSH discovery:

- A dedicated remote user used only for Galaxy.
- That user needs to run the Docker CLI. Putting the user in the
  `docker` group is root-equivalent on that host, same as local socket
  access.
- A forced command in `authorized_keys` can restrict the key to a
  wrapper that allows only `docker ps`, `docker stats`, `docker inspect`,
  and `docker logs`. Galaxy does not install or require such a wrapper.
  Without one, the key can run whatever the remote account can run,
  because `ssh` is invoked with a remote command string and a stolen key
  is not limited to Galaxy's argv.
- Do not reuse a personal admin key.

`accept-new` will record a new host key on first connect. Confirm the
fingerprint out of band before the first Galaxy SSH, or pre-populate
`known_hosts`.

Host, user, and key values come from local `config.json`, not from HTTP
query strings. Key paths that start with `-` are rejected so they cannot
be parsed as extra `ssh` flags (`server.py:189-190`).

## Network exposure

Python defaults (`server.py:24-25`, `launch.py:59-60`):

- bind address `127.0.0.1` (`GALAXY_HOST`, or `HOST` in `server.main`)
- port `8766` (`GALAXY_PORT`, or `PORT` in `server.main`)

There is no authentication.

The container image sets `GALAXY_HOST=0.0.0.0` (`Dockerfile`) so the
process can accept published Docker ports. Compose publishes
`127.0.0.1:8766:8766` (`docker-compose.yml`). If you publish the
container port on all interfaces, or set `GALAXY_HOST=0.0.0.0` (or
`HOST=0.0.0.0`) yourself, the dashboard is reachable from the network
with no login.

Keep Galaxy on loopback, a LAN, or a VPN. Never expose it to the
internet without an auth layer or reverse proxy in front, for example
Cloudflare Access, Authelia, Authentik, or basic auth at the proxy.
Loopback bind is not a substitute for that if the host is shared or if
another local process can open `127.0.0.1:8766`.

## Config and secrets

- `config.json` is a local file in the repository root. It is listed in
  `.gitignore`. It is not part of the image build context.
- `config.example.json` is a committed template. It uses documentation
  addresses (`192.0.2.10`, `192.0.2.11`) and placeholder user `you`. Do
  not put real hosts or keys in that file.
- SSH private keys (`id_*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`),
  `known_hosts`, `.ssh/`, `.env`, and `.env.*` are gitignored on this
  branch.
- `.dockerignore` starts from `*` and only re-includes the runtime
  files, so keys and `config.json` are not copied into the image.
- The server does not read `.env` files. Ignore rules are still there so
  a local env file is not committed by accident.
- `CONFIG_PATH` can point configured mode at another file. That file is
  still a secret if it names hosts and key paths.
- Do not paste real logs, `config.json`, keys, or tokens into issues or
  chat.

`git check-ignore -v` is the check that a path is ignored. `.gitignore`
does not protect files that were already committed.

## How to report a vulnerability

Do not open a public issue for a vulnerability, and do not include real
logs, keys, hostnames, or `config.json` contents.

Contact: `SECURITY_CONTACT_PLACEHOLDER`

Replace that placeholder with the maintainer's private contact before
relying on this file for a public release. If GitHub private
vulnerability reporting is enabled on the repository, you can also use
the repository Security tab. That setting is not controlled by this
code.
