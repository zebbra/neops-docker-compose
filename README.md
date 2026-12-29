**Old docker compose files ("Neops 1.0") can be found in the [release/1.0](https://github.com/zebbra/neops-docker-compose/tree/release/1.0) branch**

# neops-docker-compose

Production deployment of the Neops 2.0 stack with Docker Compose: neops-core (CMS), the workflow
engine, the workflow manager UI, a worker, the web client, Postgres per service, Redis and
Elasticsearch, with optional Traefik, Keycloak, Grafana, a metrics stack and a log store.

Full documentation: `docs/` (and docs.neops.io once published).

## Prerequisites

- A Linux host with Docker Engine and Compose v2 (`docker compose version` ≥ 2.24), `git`, and
  [`uv`](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`).
- `docker login quay.io` with an account that can pull the licensed Neops images.
- DNS records for the public hostnames you choose (or one record in shared-hostname mode),
  and either a certificate for them or a public host for Let's Encrypt.
- `vm.max_map_count ≥ 262144` for Elasticsearch (`./neops check` tells you the exact command).

## Install

```bash
git clone --branch develop https://github.com/zebbra/neops-docker-compose.git && cd neops-docker-compose
cp examples/traefik-tls-files.env .env      # pick the scenario that matches your setup
$EDITOR .env                                 # hostnames
./neops secrets                              # fills every blank secret
cp /path/to/cert.pem certs/cert.pem && cp /path/to/key.pem certs/key.pem   # tls-files only
./neops install
```

Neops 2.0 is installed from the `develop` branch, the repository's default branch, and every
upgrade is a `git pull` on it. `main` holds the old pre-2.0 tree: do not install from it.

`install` validates `.env`, prepares `data/`, generates keys, renders the proxy configuration,
starts the CMS, mints the engine's API key, starts everything else and runs `./neops doctor`.
Log in at `NEOPS_WEB_URL` as `NEOPS_ADMIN_USER`.

`doctor` verifies the certificate like any HTTPS client, so `install` exits 1 with
`CERTIFICATE_VERIFY_FAILED` when this host does not trust it, even though every container is
running: a self-signed certificate (`NEOPS_TLS_SELF_SIGNED=true`) or one from an internal CA. Trust
the CA on this host, or add `--insecure` to `install`, `up` and `doctor`; see
`docs/10-install.md#when-this-host-does-not-trust-the-certificate`.

## Scenarios

| Example | What you get |
|---|---|
| `examples/local.env` | one machine, no proxy, no TLS, `http://localhost:<port>` per service, logs in VictoriaLogs with Grafana (evaluation on a laptop) |
| `examples/local-legacy.env` | the same plus core's Celery worker and beat and the 1.0 web client on `http://localhost:8081` (`COMPOSE_PROFILES=cms-tasks`), for a deployment that still runs Neops tasks |
| `examples/external-proxy.env` | services on `127.0.0.1` ports for your own reverse proxy (see `docs/40-external-proxy.md`) |
| `examples/traefik-http.env` | bundled Traefik, plain HTTP (evaluation) |
| `examples/traefik-tls-files.env` | bundled Traefik, your certificate in `certs/` |
| `examples/traefik-tls-selfsigned.env` | bundled Traefik, a self-signed certificate minted by `./neops keys` |
| `examples/traefik-acme.env` | bundled Traefik, Let's Encrypt |
| `examples/traefik-shared-host-paths.env` | everything on one hostname and one port: the engine under `/engine`, the monitor under `/workflows` |
| `examples/traefik-shared-host-upstream-tls.env` | one hostname and one plain-HTTP port behind your own TLS-terminating proxy |
| `examples/traefik-alt-hostnames.env` | everything on one hostname, plus a web client on each further hostname, e.g. a public one behind a tunnel |
| `examples/traefik-shared-host-tls-files.env` | one hostname, the monitor on its own port instead of a path |
| `examples/oidc-external.env` | login through your identity provider |
| `examples/oidc-external-shared-host.env` | the same on one hostname with paths instead of subdomains |
| `examples/oidc-keycloak.env` | login through a bundled Keycloak |
| `examples/metrics.env` | + Grafana, VictoriaMetrics, exporters |
| `examples/logs.env` | + Grafana, VictoriaLogs as the log store of the engine and the CMS |
| `examples/metrics-logs.env` | + both of the above |

Overlays combine: edit `COMPOSE_FILE` in `.env`; `./neops check` tells you if a combination is invalid.

## Day 2

| Command | Purpose |
|---|---|
| `./neops up [--insecure]` | after `git pull` or an `.env` edit: migrate, render, pull, start, doctor |
| `./neops doctor [--insecure]` | health through the public URLs |
| `./neops status` | pinned vs running images, migrations |
| `./neops urls` | where the web clients, the admin, Grafana and the rest are |
| `./neops backup --keep 14` | logical dumps + `.env` + secrets + certs into the backup directory (default: `./backups`) |
| `./neops config set KEY=VALUE` | a CMS setting of your own, kept in `compose.override.yaml` (`unset`, `list`); applied by the next `up` |
| `./neops rotate <what>` | `db-password --which cms\|engine\|keycloak`, `admin-password`, `secret-key`, `jwt`, `tls`, `token`, `keycloak-client` |
| `./neops logs cms engine` | follow logs |
| `./neops down` | stop (data kept) |
| `./neops purge --confirm <data dir>` | delete the installation |

**Backup rule.** Everything the deployment needs is `.env` plus `data/` (plus `certs/` and
`cust-cert/`). A file copy of `data/` is only valid with the stack stopped; while it runs, use
`./neops backup`. Backups contain every secret: store them accordingly. `docker system prune -a --volumes`
loses nothing.

**Upgrades.** `git pull`, then `./neops up`. Downgrading the CMS is
refused; going back needs the database migrated back or a backup restored before
`./neops up --allow-downgrade` (see `docs/30-operations.md#going-back-to-an-earlier-release`).

**Secrets.** Never edit a password in `.env` by hand once installed; use `./neops rotate`. For the three
database passwords `check` notices a mismatch and names it, by connecting with the value in `.env` while
that Postgres is running; it cannot do that for a stopped service, and no other secret is checked that way.

**Local changes.** Put them in `compose.override.yaml` (gitignored) and append it to `COMPOSE_FILE`;
edited tracked files break the next `git pull`. For a CMS environment setting, `./neops config set`
does both for you (see `docs/20-scenarios.md#core-settings-of-your-own`).
