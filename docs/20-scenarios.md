---
title: Scenarios
description: The overlay model, routing modes, TLS modes, OIDC, and the Grafana, metrics and logs overlays.
tags: [concept, reference]
---

# Scenarios

A deployment is `compose.yaml` plus the overlay files named in `COMPOSE_FILE`. `.env` selects
them; nothing else about the compose files changes between deployments.

```
COMPOSE_PATH_SEPARATOR=:
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml
```

| Overlay | File | Adds |
|---|---|---|
| external proxy | `compose.expose.yaml` | publishes each service on `127.0.0.1:<port>` for a reverse proxy you run |
| Traefik | `compose.traefik.yaml` | a bundled Traefik that terminates TLS and routes by hostname |
| shared hostname | `compose.traefik-shared-host.yaml` | routes the CMS, the engine and the monitor on the web client's own hostname instead of separate ones (needs Traefik) |
| alternative hostnames | `compose.web-alt.yaml` | a web client on each hostname of `NEOPS_WEB_ALT_URLS` too (needs the shared hostname) |
| TLS from files | `compose.tls-files.yaml` | your certificate, or a self-signed one minted by `./neops keys` (needs Traefik) |
| TLS from Let's Encrypt | `compose.tls-acme.yaml` | HTTP-01 certificates (needs Traefik) |
| OIDC | `compose.oidc.yaml` | login through an external identity provider; local password login is off by default |
| Keycloak | `compose.keycloak.yaml` | a bundled Keycloak as that identity provider (needs OIDC) |
| Grafana | `compose.grafana.yaml` | Grafana, on loopback unless routed (needed by metrics and logs) |
| metrics | `compose.metrics.yaml` | VictoriaMetrics, vmalert, per-service exporters, their Grafana datasource and dashboards (needs Grafana) |
| logs | `compose.logs.yaml` | VictoriaLogs as the log store of the engine and the CMS, and its Grafana datasource (needs Grafana) |

The Celery worker and beat containers of core's 1.0 task path are not part of any scenario by
default: a 2.0 deployment runs its automation through the engine and the worker SDK, and the CMS
writes the search index itself without them. A deployment that still runs 1.0 tasks or
cron jobs adds `COMPOSE_PROFILES=cms-tasks` to `.env`, which starts both with the next
`./neops up`; removing the line and running `./neops down` then `./neops up` stops them again.
The profile also starts `legacy-web`, the 1.0 web client. It is reachable the way the web client
is: with `compose.expose.yaml` on its own loopback port, `NEOPS_LEGACY_WEB_PORT` (8081), and
behind the bundled Traefik on `NEOPS_LEGACY_WEB_URL` (routed, probed by `./neops doctor` and
carried by the self-signed certificate like the others). That URL is either a hostname of its
own, `https://legacy.neops.example.com`, or a path of the web client's origin,
`https://neops.example.com/legacy`, so that every Neops service shares one URL; a path works with
hostname-per-service routing and in shared-host mode alike. The container serves that path itself
(`./neops render` passes it on as `FRONTEND_BASE_PATH`), so a proxy in front must forward it
unchanged, without stripping the prefix. The path must not contain a dot, nor overlap core's
prefixes, the web client's `/auth`, `/login`, `/monitor` and `/workflow-manager`, or another
service's path. It talks to
core at `NEOPS_CMS_URL`, which is why the profile also turns on core's CORS. Behind Traefik without
`NEOPS_LEGACY_WEB_URL` it runs unrouted and `./neops check` warns.
`examples/local-legacy.env` is `examples/local.env` with that block (the 1.0 web client on
`http://localhost:8081`): a task executed from the
CMS is queued on Redis, `cms-worker` runs its provider and writes the result back, and
`cms-beat` fires the cron jobs. Without the profile such an execution stays `PENDING` forever.
On a neops-core that repairs failed search index writes with a sweep, `cms-beat` also has
`cms-worker` run that sweep every minute; without them only lock requests do, a few rows each,
and `./neops doctor` warns while writes wait for it (see
[Troubleshooting](50-troubleshooting.md#search-index-out-of-sync)).

Overlays combine freely, and `examples/` ships one complete `.env` per combination we test. Put
anything of your own in `compose.override.yaml` (gitignored) and append it to `COMPOSE_FILE`;
never edit a tracked compose file, or the next `git pull` conflicts with your change.

## Core settings of your own

The CMS reads many settings from its environment that `.env` does not carry, such as its cleanup
tasks. `./neops config` keeps them in `compose.override.yaml` for you, under `environment:` of
every service that runs the CMS's code (`cms-init`, `cms`, `cms-worker`, `cms-beat`), and adds
that file to `COMPOSE_FILE` in `.env` if it is not there yet:

```
./neops config set KEY=VALUE [KEY=VALUE ...]   # add or replace
./neops config unset KEY [KEY ...]             # remove; a service block left empty goes too
./neops config list                            # what the override sets for the CMS
```

A change takes effect with the next `./neops up`; the command restarts nothing. In compose
`environment:` beats `env_file:`, so the value reaches the CMS even though `generated/cms.env`
does not carry it. A value is passed literally: a `$` is written as `$$`, so compose does not
interpolate it.

`config set` creates the file when it is missing. Everything else in the file is kept: other services, other keys and your comments. A file
`config` cannot parse is refused and left as it is. It also refuses a key the deployment already
sets, from the compose files, `generated/cms.env` or a `.env` secret (`DATABASE_URL`,
`DJANGO_SECRET_KEY`, `FACT_CLEANUP_ENABLED`, `SENTRY_DSN`, ...), because the override would
silently shadow it; change those in `.env`. `./neops check` warns when a `compose.override.yaml`
exists that `COMPOSE_FILE` does not name, since compose then ignores it.

### Enabling the check cleanup

On a neops-core with the check cleanup task
([neops-core#2338](https://github.com/zebbra/neops-core/pull/2338)):

```
./neops config set CHECK_CLEANUP_ENABLED=True
./neops up
```

The other cleanup settings the CMS reads work the same way, for example `CHECK_CLEANUP_INTERVAL_MINUTES`,
`CHECK_RETENTION_MAX_ENTRIES`, `FACT_CLEANUP_INTERVAL_MINUTES`,
`NEOPS_EXECUTION_CLEANUP_INTERVAL_MINUTES` and `NEOPS_LOG_RETENTION_INTERVAL_MINUTES`. The
periodic ones run in `cms-beat` and `cms-worker`, so they need `COMPOSE_PROFILES=cms-tasks`
(see above).

## Editing dashboards in the web client

The web client shows dashboards read-only by default. To show its dashboard editing menu, set this
in `.env` and run `./neops up`:

```
NEOPS_WEB_DASHBOARD_EDIT=true
```

It applies to `NEOPS_WEB_URL` and to every alternative hostname. The menu appears for everyone who
logs in, but it grants nothing: the CMS saves a dashboard only for users with write permission on
the scope. Reload the page after the change.

## `./neops check` and invalid combinations

`check` (also the first step of `install` and `up`) validates the scenario before anything
starts, and names the exact problem rather than failing mid-deployment:

- `COMPOSE_FILE` must start with `compose.yaml`, and every file it names must exist and be a
  shipped overlay (a local file belongs in `compose.override.yaml` instead).
- Exactly one of the external-proxy or Traefik overlay must be present.
- At most one of the two TLS overlays, and either one requires Traefik.
- The shared-hostname overlay requires Traefik.
- The Keycloak overlay requires the OIDC overlay.
- `compose.tls-acme.yaml` requires `NEOPS_HTTP_PORT=80`: the HTTP-01 challenge has no other port.
- Every required key for the overlays you selected is set, non-blank, long enough (16 characters
  for a password) and not a placeholder like `changeme`.

## Routing modes

`.env` declares the browser-facing URL of every entry point; the CLI derives Traefik's
configuration and the CMS's allowed-hosts and CORS settings from them. Two routing shapes.

### Hostname per service (default)

```
NEOPS_WEB_URL=https://neops.example.com
NEOPS_CMS_URL=https://cms.neops.example.com
NEOPS_ENGINE_URL=https://engine.neops.example.com
NEOPS_WORKFLOWS_URL=https://workflows.neops.example.com
NEOPS_KEYCLOAK_URL=https://auth.neops.example.com      # keycloak overlay only
NEOPS_GRAFANA_URL=https://grafana.neops.example.com    # metrics overlay only
```

Every URL is its own origin, all on the same port (`NEOPS_HTTPS_PORT`, or `NEOPS_HTTP_PORT`
without TLS). No public URL carries a path unless the shared-hostname overlay is in
`COMPOSE_FILE`: a path only makes sense once you route by prefix, which is what that overlay is
for. `NEOPS_CMS_URL` is the one exception that goes further: it never carries a path in either
mode, because core cannot be served under a prefix at all (see below).

### Port per service, no proxy (local)

```
COMPOSE_FILE=compose.yaml:compose.expose.yaml
NEOPS_WEB_URL=http://localhost:8080
NEOPS_CMS_URL=http://localhost:8000
NEOPS_ENGINE_URL=http://localhost:3030
NEOPS_WORKFLOWS_URL=http://localhost:3031
```

`examples/local.env` is the external-proxy overlay with nobody in front of it: the browser talks
to each `127.0.0.1` port directly, over plain HTTP, with local password login. Each port is its
own origin, so the same-origin rules above are satisfied without any hostname. It is the
compose equivalent of the neops-lab control plane and is meant for one machine: with no proxy
to deny them, the engine's worker routes answer to every process on this host, which is why
`NEOPS_BIND_ADDRESS` must stay `127.0.0.1`: with both the engine URL and the bind address on
loopback, `./neops doctor` skips the deny probe rather than warning forever, and the moment
either leaves loopback the warning is back. Put a proxy in front and switch to
`examples/external-proxy.env` before exposing it to a network.

It also selects the [logs overlay](#logs) with Grafana, so run logs are searchable from the
first workflow on: Grafana is on `http://localhost:3000` (user `admin`, password
`NEOPS_GRAFANA_ADMIN_PASSWORD`). Grafana's first start downloads its VictoriaLogs plugin and
refuses to start without it, so it needs outbound internet from the containers; the offline
procedure is in `logs/README.md`.
`./neops install` also writes `NEOPS_LOG_BACKEND=db` into `.env`; the logs overlay overrides it,
and it is the fallback once the overlay is dropped. Drop `compose.grafana.yaml:compose.logs.yaml`
from `COMPOSE_FILE` for a lighter stack that keeps the CMS's task logs in its database instead.

### Shared hostname

```
NEOPS_WEB_URL=https://neops.example.com
NEOPS_CMS_URL=https://neops.example.com                # same origin as the web client, no path
NEOPS_ENGINE_URL=https://neops.example.com/engine
NEOPS_WORKFLOWS_URL=https://neops.example.com/workflows   # or https://neops.example.com:8443, see below
NEOPS_KEYCLOAK_URL=https://neops.example.com/sso       # any path that is not a core or web-client prefix
NEOPS_GRAFANA_URL=https://neops.example.com/grafana
```

One certificate, one DNS record, and with the monitor under a path, one port. `NEOPS_CMS_URL`
must equal `NEOPS_WEB_URL` exactly: core cannot be served under a path prefix (its static file
URLs are absolute), so instead the CMS's own URL prefixes (`/graphql`, `/graphiql`, `/admin`,
`/djstatic`, `/.well-known`, `/accounts`, the `/auth/oidc-*` routes and `/webhook`) are routed
to it on the web client's hostname, unstripped. That list lives in `neops_compose/routes.py`; a
core release that adds a new top-level URL prefix needs that file updated too.

The engine and the monitor app are routed by path prefix, which Traefik strips before the
request reaches them. The monitor is told its prefix (`MONITOR_BASE_PATH` in the generated
`generated/monitor.env`, derived from `NEOPS_WORKFLOWS_URL`) so the HTML it serves carries it.
Two shapes are valid for `NEOPS_WORKFLOWS_URL` here:

| Shape | `.env` | Publishes |
|---|---|---|
| a path of the web client's origin | `NEOPS_WORKFLOWS_URL=https://neops.example.com/workflows`, no `NEOPS_MONITOR_PORT` | nothing beyond `NEOPS_HTTPS_PORT` (`examples/traefik-shared-host-paths.env`) |
| the web hostname on its own port | `NEOPS_WORKFLOWS_URL=https://neops.example.com:8443` and `NEOPS_MONITOR_PORT=8443` | that port, as a second Traefik entrypoint (`examples/traefik-shared-host-tls-files.env`) |

Setting `NEOPS_MONITOR_PORT` with the path shape is refused: nothing would listen on it.

### Alternative hostnames

`compose.web-alt.yaml` adds any number of further hostnames, each with a web client of its own, for
example a public one behind a tunnel or an access proxy beside an internal main one
(`examples/traefik-alt-hostnames.env`):

```
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.traefik-shared-host.yaml:compose.web-alt.yaml:compose.tls-files.yaml:compose.grafana.yaml:compose.logs.yaml
NEOPS_WEB_URL=https://neops.example.com
NEOPS_WEB_ALT_URLS=https://neops.example.org,https://neops.example.net   # comma-separated, no paths
```

| Hostname | Serves |
|---|---|
| `NEOPS_WEB_URL` | everything: the web client, the Django admin, GraphiQL, webhooks, the engine, the monitor, and Grafana and the legacy web client when their URLs are paths of it |
| each of `NEOPS_WEB_ALT_URLS` | its own web client and what that calls: GraphQL, the login, the engine and the monitor |

Each web client calls only its own hostname, so its browser never needs to reach another one. A user
is the same user on all of them, but logs in on each. On an alternative hostname `/admin`,
`/grafana` and `/legacy` are not routed to their services: the web client answers them like
any other unknown page. The engine and the monitor must be paths of `NEOPS_WEB_URL`; they repeat
at the same paths. The bundled Keycloak is not supported.

With `compose.oidc.yaml`, each hostname logs in through itself. Register these URLs at the identity
provider for `NEOPS_WEB_URL` and for every entry of `NEOPS_WEB_ALT_URLS`:

```
<URL>/accounts/oidc/<NEOPS_OIDC_PROVIDER_ID>/login/callback/
<URL>/login
```

The certificate must cover every hostname. When you add one to an installation with a self-signed
certificate, run `./neops rotate tls` afterwards. Let's Encrypt validates every hostname from the
internet, so an internal one needs `compose.tls-files.yaml`.

### Behind a proxy that terminates TLS

When another proxy already terminates TLS for the hostname and forwards plain HTTP to one
port on this host, run the bundled Traefik without a TLS overlay and name that proxy in
`NEOPS_TRUSTED_PROXY_IPS` (`examples/traefik-shared-host-upstream-tls.env`):

```
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.traefik-shared-host.yaml
NEOPS_WEB_URL=https://neops.example.com                # the upstream proxy's URLs
NEOPS_HTTP_PORT=8080                                   # where the upstream proxy forwards to
NEOPS_PROXY_BIND_ADDRESS=10.0.0.5                      # bind only where the upstream proxy connects
NEOPS_TRUSTED_PROXY_IPS=10.0.0.0/24                    # the address Traefik sees it connect from
```

The URLs are then the upstream proxy's: `check` accepts `https` and any port in them, and the
monitor must sit under a path, because the upstream proxy reaches one port only. Traefik keeps
the `X-Forwarded-Proto` that proxy sends, so the CMS sees `https` and secure cookies work. It
also keeps `X-Real-IP`, which core rate-limits by, so the upstream proxy must overwrite it
with the client's address, or every client shares one limit. Bind `NEOPS_PROXY_BIND_ADDRESS`
to an address only that proxy can reach: anything else that connects can claim to be it.

Whichever mode you pick, `NEOPS_WORKFLOWS_URL` must never be the bare origin of `NEOPS_WEB_URL`.
The web client treats a workflow-manager URL equal to its own origin as "no workflow manager"
and only relays its session token to a monitor on another origin; under a path of its own
origin the monitor reads the session from the browser's local storage instead, which is why
the path shape works and the bare one does not. Paths reserved by the web client's own SPA
(`/auth`, `/login`, `/monitor`, `/workflow-manager`) can't be reused by another service, and two
services on one origin need prefixes that do not contain each other.

The web client also receives `NEOPS_ENGINE_URL` as `FRONTEND_WORKFLOW_ENGINE_URL`, the address its
own Workflow Manager route calls from the browser. It is the value `.env` already holds, so there
is nothing more to set; the web client accepts an `http` or `https` URL with or without a path,
which covers both shapes above (`https://engine.neops.example.com`,
`https://neops.example.com/engine`). With the engine on its own hostname, the browser calls it
cross-origin and the engine's CORS list, which contains `NEOPS_WEB_URL` and `NEOPS_WORKFLOWS_URL`,
already allows the web client's origin. With the engine under `/engine` on the web hostname the
calls are same-origin and no CORS entry applies. With a web client image that has the Workflow
Manager, the monitor at `NEOPS_WORKFLOWS_URL` stays signed in only under a path of `NEOPS_WEB_URL`;
on another origin (its own hostname, or the web hostname on its own port) it receives no session.

## TLS

Three modes, all requiring the Traefik overlay:

| Mode | `.env` | Notes |
|---|---|---|
| Your certificate | `compose.tls-files.yaml`, `NEOPS_TLS_CERT_FILE` / `NEOPS_TLS_KEY_FILE` | a SAN or wildcard certificate covering every hostname in use, dropped into `certs/`; one from an internal CA needs that CA trusted on this host for `doctor`, see [When this host does not trust the certificate](10-install.md#when-this-host-does-not-trust-the-certificate) |
| Self-signed | `compose.tls-files.yaml`, `NEOPS_TLS_SELF_SIGNED=true` | `./neops keys` mints a private CA and a server certificate under `data/secrets/tls/`, with a SAN for every hostname your URLs name; import `data/secrets/tls/ca.pem` into your browser, or accept the warning. `doctor` does not trust it either, so `install` and `up` exit 1 until you trust it on the host or pass `--insecure`: see [When this host does not trust the certificate](10-install.md#when-this-host-does-not-trust-the-certificate) |
| Let's Encrypt | `compose.tls-acme.yaml`, `NEOPS_ACME_EMAIL` | HTTP-01, so `NEOPS_HTTP_PORT` must be 80 and reachable from the internet on every hostname; certificates land in `data/traefik/acme/acme.json` |
| None (evaluation) | `compose.traefik.yaml` alone | plain HTTP on `NEOPS_HTTP_PORT` |

The self-signed certificate carries a SAN for every hostname derived from your URLs. If you add a
hostname later (say, turning on the metrics overlay's `NEOPS_GRAFANA_URL`) and the existing
certificate does not cover it, `./neops up` refuses to proceed until you run `./neops rotate tls`.

## OIDC

`compose.oidc.yaml` switches the CMS's auth plugin to `neops_auth_allauth` and disables local
password login, unless you [keep it](#local-login-next-to-sso). Two ways to provide the identity
provider:

### External IdP

```
NEOPS_OIDC_PROVIDER_ID=entra          # short id; becomes part of the callback URL
NEOPS_OIDC_NAME=Company SSO           # label on the login button
NEOPS_OIDC_CLIENT_ID=
NEOPS_OIDC_CLIENT_SECRET=
NEOPS_OIDC_DISCOVERY_URL=https://login.example.com/.well-known/openid-configuration
```

Register this redirect URI at the provider:

```
<NEOPS_CMS_URL>/accounts/oidc/<NEOPS_OIDC_PROVIDER_ID>/login/callback/
```

In shared-hostname mode `NEOPS_CMS_URL` is the web client's origin, so the callback lives on the
one hostname too: `examples/oidc-external-shared-host.env` is the same scenario with paths
instead of subdomains.

The legacy web client, when the `cms-tasks` profile runs it, logs in through the same redirect URI
and signs out to `<NEOPS_LEGACY_WEB_URL>/login`, which the provider must know too. When its URL is
a path of the web client's origin, this needs a neops-core and a legacy web client that tell the
two apart by path; earlier releases end in the web client instead.

Core reads roles from the ID token or the userinfo response, never the access token: out of
`resource_access.<client_id>.roles` (Keycloak's shape), or, when the token has no
`resource_access` at all, out of a top-level `roles` array (Entra app roles and most other
providers). A `resource_access` without an entry for Neops' client clears the user's roles. The
bundled Keycloak overlay configures this automatically (see below). A token that carries roles
replaces the user's Neops roles at every login, roles assigned by hand included; a token with no
role claim leaves them as they are, so a new user lands with no roles until one is
assigned by hand. A `groups` claim is not read.

Core also refuses any login whose token does not say `email_verified: true`, because a matching
email links the OIDC identity to an existing local user. A provider that never emits that claim
needs the opt-out, which means trusting the provider's email as it is:

```
NEOPS_OIDC_TRUST_EMAIL_WITHOUT_VERIFICATION=true
```

#### Microsoft Entra ID (Azure AD)

Register a web app under *Microsoft Entra ID, App registrations* with:

- Platform *Web*, redirect URIs `<NEOPS_CMS_URL>/accounts/oidc/<NEOPS_OIDC_PROVIDER_ID>/login/callback/`
  (trailing slash included) and `<NEOPS_WEB_URL>/login`. The second one is where core sends the
  browser after an Entra sign-out, and Entra only accepts a post-logout URL that is also a
  registered redirect URI.
- A client secret under *Certificates and secrets*; `NEOPS_OIDC_CLIENT_SECRET` is its value, not
  its ID, and it expires.
- The optional claim `email` on the ID token under *Token configuration*, so later logins see
  the address in the ID token too; a new user's username comes from the address in Entra's
  userinfo response.

Then in `.env`: `NEOPS_OIDC_CLIENT_ID` is the *Application (client) ID*, the discovery URL is
`https://login.microsoftonline.com/<Directory (tenant) ID>/v2.0/.well-known/openid-configuration`
(the tenant ID rather than `common`, so only your tenant signs in), and
`NEOPS_OIDC_TRUST_EMAIL_WITHOUT_VERIFICATION=true`, because Entra does not emit `email_verified`.
Entra puts app roles in a top-level `roles` claim, which core reads: define *App roles* whose
*Value* is the Neops role name, and assign them under *Enterprise apps*, *Users and groups*.
Without app roles, roles are assigned in Neops by hand. Under *Enterprise apps*, *Properties*,
set *Assignment required?* to *Yes*: it defaults to *No*, which lets every member of the tenant,
guests included, sign in and get a Neops account. Because Entra sends no `email_verified`, an
Entra login is never linked to an existing Neops user by address, so a local account whose address an Entra
user also has blocks that user's Entra login: give `NEOPS_ADMIN_EMAIL` an address no Entra user
has, such as a shared mailbox.

An app role's *Value* becomes a Neops role name, and this deployment seeds a role named
`NEOPS_ADMIN_ROLE` (`admin` by default) with full rights: never give an app role that value, and
treat whoever manages the app roles and their assignments as a Neops administrator. To take
someone's access away, deactivate the user in the CMS admin site.

The client secret expires after at most 24 months. Put the new value in
`NEOPS_OIDC_CLIENT_SECRET`, then apply it, since the CMS keeps the provider it stored at first
start:

```bash
./neops up
./neops compose -- exec cms python manage.py seed_oidc_providers --force
```

### Bundled Keycloak

```
COMPOSE_FILE=...:compose.oidc.yaml:compose.keycloak.yaml
NEOPS_KEYCLOAK_URL=https://auth.neops.example.com
NEOPS_KEYCLOAK_ADMIN_PASSWORD=
NEOPS_KEYCLOAK_DB_PASSWORD=
```

On first start, Keycloak imports a realm named `neops` with a confidential client `neops-auth`,
whose redirect URI is already set to `<NEOPS_CMS_URL>/accounts/oidc/keycloak/login/callback/` and
whose post-logout redirect is `<NEOPS_WEB_URL>/*`. The client carries a client-roles mapper that
puts `resource_access.neops-auth.roles` into the ID token and userinfo: the claim the web client
needs, already wired up. The client secret is generated by `./neops keys` and stored in
`data/secrets/keycloak-client.env`; `providers.json` (the CMS's provider seed) is rendered to
point at it automatically.

The realm import runs only on the very first start. To add users or change client settings after
that, use the Keycloak admin console at `NEOPS_KEYCLOAK_URL` (user `admin`, password
`NEOPS_KEYCLOAK_ADMIN_PASSWORD`): create a user, then assign it roles on the `neops-auth`
client. Editing the realm export in the repo has no effect on a running deployment.

### Local login next to SSO

To let users with a CMS password log in beside SSO, with either identity provider, set this in
`.env` and run `./neops up`:

```
NEOPS_LOCAL_LOGIN_ENABLED=true
```

Local logins bypass the identity provider's MFA and access policies. Give an account meant for
password login an email no SSO user has: the first SSO login that matches it by email links the
two and normally removes the password. The CMS admin site's own login does not depend on this key,
and without `compose.oidc.yaml` local login is always on.

## Grafana

`compose.grafana.yaml` adds Grafana 12 (`data/metrics/grafana`), and both the metrics and the logs
overlay require it: list it before them in `COMPOSE_FILE`. Grafana is always published on
`127.0.0.1:${NEOPS_GRAFANA_PORT:-3000}` (or `NEOPS_BIND_ADDRESS`), in every scenario, the same way
Keycloak's admin port always is. It is routed publicly on top of that, through Traefik, only when
`NEOPS_GRAFANA_URL` is set. Leave `NEOPS_GRAFANA_URL` unset to keep Grafana loopback-only. Set
`NEOPS_GRAFANA_ADMIN_PASSWORD` either way; Grafana needs it to start.

## Metrics

`compose.metrics.yaml` adds VictoriaMetrics (30-day retention, `data/metrics/victoria`), vmalert
with the rule set in `metrics/vmalert/rules`, per-service exporters (`redis`, `postgres-cms`,
`postgres-engine`, Celery, Elasticsearch), and Grafana's VictoriaMetrics datasource and dashboards
from `metrics/grafana`. An `.env` from before `compose.grafana.yaml` existed names only this file;
`./neops check` warns about it and migration `0003` adds `compose.grafana.yaml` on the next
`./neops up`. See `metrics/README.md`.

## Logs

`compose.logs.yaml` adds VictoriaLogs (`data/logs/victoria`) and points the engine and the CMS at
it, so the engine's log routes and the monitor's log panel show the lines of a workflow run, its
steps and its jobs, the CMS's included. It keeps lines for `NEOPS_LOG_RETENTION` (default `30d`,
written `<n>d` or `<n>w`). VictoriaLogs is on a network of its own that the worker never joins,
and publishes no port. Grafana gets a VictoriaLogs datasource whose plugin it downloads on its first
start, which therefore needs outbound internet. It does not require the metrics overlay. See
`logs/README.md`, which also says where to read a run's logs.

Without this overlay the engine stores no logs (its log routes answer `503`) and the CMS keeps its
task logs in its database (`NEOPS_LOG_BACKEND=db`). To use a VictoriaLogs or Loki you run yourself
instead, set `NEOPS_LOG_BACKEND` and `NEOPS_LOG_URL` (and, as needed, `NEOPS_LOG_USERNAME`,
`NEOPS_LOG_PASSWORD`, `NEOPS_LOG_TENANT`) in `.env`; it must be reachable from the engine and the CMS
and must not be reachable from the worker. With `compose.grafana.yaml`, a Loki of your own also
becomes a Grafana datasource, with Logs Drilldown; see `logs/README.md`.
