from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from pathlib import Path

from neops_compose import core_settings
from neops_compose.env import Env
from neops_compose.paths import Paths
from neops_compose.ports import (
    DEFAULT_HTTP_PORT,
    DEFAULT_HTTPS_PORT,
    DEFAULT_MONITOR_PORT,
    PROXY_BIND_ADDRESS,
)
from neops_compose.routes import CORE_PREFIXES, WEB_RESERVED_PATHS
from neops_compose.scenario import BASE_FILE, OVERLAYS, OVERRIDE_FILE, Scenario
from neops_compose.urls import (
    BASE_URLS,
    LEGACY_WEB_URL,
    WEB_ALT_URLS,
    BadUrl,
    MonitorPlacement,
    PublicUrl,
    alt_entries,
    is_alt_key,
    monitor_entrypoint_wanted,
    monitor_placement,
    trusted_proxy_ips,
)

PLACEHOLDERS = {"changeme", "change_me", "unsafe", "password", "secret", "xxx"}
# Relaxes the strength rules below, never the presence ones. A local deployment wants a login
# an operator can remember; `./neops check`, install and up all warn while it is on.
DISABLE_SECURITY_CHECKS = "NEOPS_DISABLE_SECURITY_CHECKS"
BASE_SECRETS = (
    "NEOPS_CMS_DB_PASSWORD",
    "NEOPS_ENGINE_DB_PASSWORD",
    "DJANGO_SECRET_KEY",
    "NEOPS_ADMIN_PASSWORD",
)
OIDC_KEYS = (
    "NEOPS_OIDC_PROVIDER_ID",
    "NEOPS_OIDC_NAME",
    "NEOPS_OIDC_CLIENT_ID",
    "NEOPS_OIDC_DISCOVERY_URL",
)
OIDC_CLIENT_SECRET = "NEOPS_OIDC_CLIENT_SECRET"
KEYCLOAK_SECRETS = ("NEOPS_KEYCLOAK_ADMIN_PASSWORD", "NEOPS_KEYCLOAK_DB_PASSWORD")
GRAFANA_ADMIN_PASSWORD = "NEOPS_GRAFANA_ADMIN_PASSWORD"
SECRET_HINT = "run ./neops secrets, or generate one with: openssl rand -hex 32"

# Every key that is genuinely secret-shaped: an example must ship it blank, and validating an
# example means filling it with a dummy value first. Used by both the compose-config gate
# (tests/compose_config_check.py) and the example-validation tests (tests/unit/test_examples.py)
# instead of each carrying its own copy of this list. Deliberately not OIDC_KEYS wholesale: the
# provider id, name and discovery URL in that tuple are required but plain config, not secrets,
# and the shipped OIDC examples ship them filled in on purpose.
ALL_SECRET_KEYS = (
    BASE_SECRETS + KEYCLOAK_SECRETS + ("NEOPS_OIDC_CLIENT_ID", OIDC_CLIENT_SECRET, GRAFANA_ADMIN_PASSWORD)
)
GENERATED_MIN_LENGTH = 16
# The URLs that may carry a path prefix. NEOPS_CMS_URL never does (see _cms_rules).
PREFIXED_URLS = (
    "NEOPS_ENGINE_URL",
    "NEOPS_WORKFLOWS_URL",
    "NEOPS_KEYCLOAK_URL",
    "NEOPS_GRAFANA_URL",
    LEGACY_WEB_URL,
)
LOG_BACKEND = "NEOPS_LOG_BACKEND"
LOG_BACKENDS = ("victorialogs", "loki", "db")
REMOTE_LOG_BACKENDS = ("victorialogs", "loki")
LOG_RETENTION = "NEOPS_LOG_RETENTION"
# The one shape the CMS and VictoriaLogs read alike: a bare number means days to the CMS's
# retention task and months to VictoriaLogs' -retentionPeriod.
LOG_RETENTION_RE = re.compile(r"^([1-9][0-9]*)([dw])$")
MONITOR_SAME_ORIGIN_WHY = (
    " (for example /workflows): the web client treats a bare copy of its own origin as no "
    "workflow manager at all, and only relays its session to a monitor on another origin; "
    "under a path of its origin the monitor reads the session from local storage instead"
)


def generated_secrets(scenario: Scenario) -> tuple[str, ...]:
    """The secrets a scenario needs that nobody else issues: `./neops secrets` mints them and
    `check` demands them. The OIDC client credentials are deliberately absent, they come from
    the identity provider."""
    keys = BASE_SECRETS
    if scenario.keycloak:
        keys += KEYCLOAK_SECRETS
    if scenario.runs_grafana:
        keys += (GRAFANA_ADMIN_PASSWORD,)
    return keys


class BadPorts(Exception):
    pass


@dataclass(frozen=True)
class _Ports:
    http: int
    https: int
    monitor: int
    monitor_declared: bool

    def public(self, scenario: Scenario) -> tuple[str, int]:
        """The one port every URL uses behind Traefik, and the .env key that sets it."""
        if scenario.tls:
            return "NEOPS_HTTPS_PORT", self.https
        return "NEOPS_HTTP_PORT", self.http


def problems(env: Env, scenario: Scenario, repo: Path) -> list[str]:
    out: list[str] = []
    out += _overlay_problems(scenario, repo)
    out += _backup_dir_problems(env, repo)
    out += _required(env, generated_secrets(scenario), secret=True, min_length=GENERATED_MIN_LENGTH)
    urls, url_problems = _parse_urls(env, BASE_URLS)
    out += url_problems
    if scenario.tls == "files" and not env.flag("NEOPS_TLS_SELF_SIGNED"):
        out += _required(env, ("NEOPS_TLS_CERT_FILE", "NEOPS_TLS_KEY_FILE"))
    if scenario.tls == "acme":
        out += _required(env, ("NEOPS_ACME_EMAIL",))
        if env.get("NEOPS_HTTP_PORT", "80") != "80":
            out.append(
                "NEOPS_HTTP_PORT must be 80 with compose.tls-acme.yaml: "
                "the HTTP-01 challenge has no other port"
            )
    out += _trusted_proxy_problems(env, scenario)
    out += _bind_address_problems(env)
    if scenario.oidc and not scenario.keycloak:
        out += _required(env, OIDC_KEYS, secret=False)
        out += _required(
            env,
            (OIDC_CLIENT_SECRET,),
            secret=True,
            hint="the client secret from your identity provider's client configuration",
        )
    if scenario.keycloak:
        kc, p = _parse_urls(env, ("NEOPS_KEYCLOAK_URL",))
        out += p
        urls.update(kc)
    if scenario.runs_grafana and env.is_set("NEOPS_GRAFANA_URL"):
        gf, p = _parse_urls(env, ("NEOPS_GRAFANA_URL",))
        out += p
        urls.update(gf)
    if scenario.cms_tasks and env.is_set(LEGACY_WEB_URL):
        legacy, p = _parse_urls(env, (LEGACY_WEB_URL,))
        out += p
        urls.update(legacy)
    if scenario.web_alt:
        alt, p = _parse_alt_urls(env)
        out += p
        urls.update(alt)
    out += _log_backend_problems(env, scenario)
    out += _log_retention_problems(env)
    out += _replica_problems(env, scenario)
    out += _fields_limit_problems(env)
    out += _sync_without_schema_problems(env)
    out += _web_client_flag_problems(env)
    out += core_settings.problems(env)
    if all(key in urls for key in BASE_URLS):
        try:
            ports = _ports(env)
        except BadPorts as exc:
            out.append(str(exc))
        else:
            out += _url_rules(urls, scenario, ports, behind_proxy=_tls_terminated_upstream(env, scenario))
    return out


def _overlay_problems(scenario: Scenario, repo: Path) -> list[str]:
    out = []
    if scenario.files[:1] != (BASE_FILE,):
        out.append(f"COMPOSE_FILE must start with {BASE_FILE}")
    for f in scenario.files:
        if not (repo / f).is_file():
            out.append(f"COMPOSE_FILE names {f}, which does not exist")
    for f in scenario.unknown_files:
        if (repo / f).is_file():
            out.append(
                f"COMPOSE_FILE names {f}, which is not a shipped overlay; "
                "local additions belong in compose.override.yaml"
            )
    if scenario.proxy is None:
        out.append("COMPOSE_FILE must include compose.expose.yaml or compose.traefik.yaml")
    if scenario.has("expose") and scenario.has("traefik"):
        out.append(
            "COMPOSE_FILE includes both compose.expose.yaml and compose.traefik.yaml: choose one, not both"
        )
    if scenario.has("tls-files") and scenario.has("tls-acme"):
        out.append("COMPOSE_FILE must include at most one of compose.tls-files.yaml / compose.tls-acme.yaml")
    for name in ("tls-files", "tls-acme", "shared-host"):
        if scenario.has(name) and not scenario.has("traefik"):
            out.append(f"{OVERLAYS[name]} requires compose.traefik.yaml")
    if scenario.web_alt and not scenario.shared_host:
        out.append(f"{OVERLAYS['web-alt']} requires compose.traefik-shared-host.yaml")
    if scenario.web_alt and scenario.keycloak:
        out.append(
            "compose.web-alt.yaml does not work with compose.keycloak.yaml: the bundled Keycloak "
            "answers on one hostname only"
        )
    if scenario.keycloak and not scenario.oidc:
        out.append("compose.keycloak.yaml requires compose.oidc.yaml")
    if scenario.logs and not scenario.grafana:
        out.append("compose.logs.yaml requires compose.grafana.yaml")
    return out


def _backup_dir_problems(env: Env, repo: Path) -> list[str]:
    """purge deletes NEOPS_DATA_DIR, and every archive inside it with it. Only an explicit key is
    checked: the default backups/ has sat beside data/ since the first release."""
    if not env.is_set("NEOPS_BACKUP_DIR"):
        return []
    paths = Paths.for_repo(repo, env)
    if paths.backups == paths.data or paths.data in paths.backups.parents:
        value = env.get("NEOPS_BACKUP_DIR")
        return [f"NEOPS_BACKUP_DIR={value} lies inside NEOPS_DATA_DIR, which purge deletes"]
    return []


def warnings(env: Env, scenario: Scenario, repo: Path) -> list[str]:
    """What check() reports and still passes: the previous release's .env, before the
    migration that brings it up to date has had its chance to run."""
    out = []
    if scenario.metrics and not scenario.grafana:
        out.append(
            "compose.metrics.yaml requires compose.grafana.yaml; migration 0003 adds it to COMPOSE_FILE"
        )
    if (repo / OVERRIDE_FILE).is_file() and OVERRIDE_FILE not in scenario.files:
        out.append(
            f"{OVERRIDE_FILE} exists but COMPOSE_FILE does not name it, so compose ignores it: "
            f"append :{OVERRIDE_FILE} to COMPOSE_FILE in .env"
        )
    if env.is_set(WEB_ALT_URLS) and not scenario.web_alt:
        out.append(
            f"{WEB_ALT_URLS} is set, but COMPOSE_FILE has no compose.web-alt.yaml, so nothing serves them: "
            "add the overlay or remove the key"
        )
    if scenario.logs and env.get(LOG_BACKEND) not in ("", "victorialogs"):
        out.append(
            f"{LOG_BACKEND}={env.get(LOG_BACKEND)} has no effect with compose.logs.yaml, which sends "
            "the logs to its VictoriaLogs: remove the key"
        )
    out += _legacy_web_warnings(env, scenario)
    out += _replica_warnings(env)
    out += core_settings.cleanup_warnings(env, scenario.cms_tasks)
    return out


REPLICA_KEYS = ("NEOPS_CMS_REPLICAS", "NEOPS_WORKER_REPLICAS", "NEOPS_CMS_WORKER_REPLICAS")
# compose.yaml raises Postgres' max_connections to 300; one cms holds about 90 idle connections.
CMS_REPLICAS_WITHIN_CONNECTIONS = 2


def _replicas(env: Env, key: str) -> int | None:
    raw = env.get(key, "1")
    return int(raw) if raw.isdigit() and int(raw) >= 1 else None


def _replica_problems(env: Env, scenario: Scenario) -> list[str]:
    out = [
        f"{key} must be a whole number of at least 1" for key in REPLICA_KEYS if _replicas(env, key) is None
    ]
    cms = _replicas(env, "NEOPS_CMS_REPLICAS")
    if cms and cms > 1 and scenario.proxy != "traefik":
        out.append(
            "NEOPS_CMS_REPLICAS above 1 needs compose.traefik.yaml: compose.expose.yaml publishes one "
            "host port, which only one cms container can bind"
        )
    return out


def _replica_warnings(env: Env) -> list[str]:
    cms = _replicas(env, "NEOPS_CMS_REPLICAS")
    if cms and cms > CMS_REPLICAS_WITHIN_CONNECTIONS:
        return [
            f"NEOPS_CMS_REPLICAS={cms}: each cms holds about 90 Postgres connections and postgres-cms "
            "allows 300 in all, so requests may fail with 'too many clients'"
        ]
    return []


FIELDS_LIMIT = "ELASTICSEARCH_DSL_INDEX_FIELDS_LIMIT"


def _fields_limit_problems(env: Env) -> list[str]:
    # Core parses it with env.int at import, so a bad value would crash cms-init, not this check.
    raw = env.get(FIELDS_LIMIT, "10000")
    if raw.isdigit() and int(raw) >= 1:
        return []
    return [f"{FIELDS_LIMIT} must be a whole number of at least 1 (default 10000)"]


SYNC_WITHOUT_SCHEMA = "NEOPS_ELASTIC_SYNC_WITHOUT_SCHEMA"


def _sync_without_schema_problems(env: Env) -> list[str]:
    raw = env.get(SYNC_WITHOUT_SCHEMA, "True").strip().lower()
    if not raw or raw in core_settings.BOOL_SPELLINGS:
        return []
    return [f"{SYNC_WITHOUT_SCHEMA} must be True or False (default True)"]


DASHBOARD_EDIT = "NEOPS_WEB_DASHBOARD_EDIT"
# The web clients get the raw value and read every spelling not listed here as off.
_WEB_CLIENT_FLAGS = {
    DASHBOARD_EDIT: {"true", "True", "TRUE", "1", "false", "False", "FALSE", "0"},
    "NEOPS_LEGACY_WEB_DISABLE_MAP": {"true", "false"},
}


def _web_client_flag_problems(env: Env) -> list[str]:
    return [
        f"{key} must be true or false (default false)"
        for key, spellings in _WEB_CLIENT_FLAGS.items()
        if env.is_set(key) and env.get(key) not in spellings
    ]


def _legacy_web_warnings(env: Env, scenario: Scenario) -> list[str]:
    """Warnings, not problems: a cms-tasks .env from before the legacy web client existed has no
    NEOPS_LEGACY_WEB_URL, and an upgrade must not stop on it."""
    if not scenario.cms_tasks:
        if env.is_set(LEGACY_WEB_URL):
            return [
                f"{LEGACY_WEB_URL} is set, but COMPOSE_PROFILES has no cms-tasks, "
                "so nothing serves it: add the profile or remove the key"
            ]
        return []
    if scenario.proxy == "traefik" and not env.is_set(LEGACY_WEB_URL):
        return [
            "the cms-tasks profile runs the legacy web client, but Traefik routes it only once "
            f"{LEGACY_WEB_URL} names its own hostname"
        ]
    return []


def log_backend(env: Env, scenario: Scenario) -> str:
    """The store the engine writes to: compose.logs.yaml sets its own, else .env names it."""
    if scenario.logs:
        return "victorialogs"
    return env.get(LOG_BACKEND) or "db"


def writes_to_log_store(env: Env, scenario: Scenario) -> bool:
    """The engine pushes its lines to a queryable store: the bundled one or the operator's own."""
    return log_backend(env, scenario) in REMOTE_LOG_BACKENDS


def _log_backend_problems(env: Env, scenario: Scenario) -> list[str]:
    """compose.logs.yaml sets the backend and its URL itself; without it they are the
    operator's own store, which the engine refuses to start without a URL for."""
    backend = env.get(LOG_BACKEND)
    if backend and backend not in LOG_BACKENDS:
        return [f"{LOG_BACKEND}={backend} must be one of {', '.join(LOG_BACKENDS)}"]
    if scenario.logs or backend not in REMOTE_LOG_BACKENDS or env.is_set("NEOPS_LOG_URL"):
        return []
    return [f"NEOPS_LOG_URL is required with {LOG_BACKEND}={backend} (the base URL of your log store)"]


def _log_retention_problems(env: Env) -> list[str]:
    value = env.get(LOG_RETENTION)
    if not value or LOG_RETENTION_RE.match(value):
        return []
    return [
        f"{LOG_RETENTION}={value} must be a number of days or weeks with its unit, for example 30d "
        "or 4w: a bare number means days to the CMS and months to VictoriaLogs"
    ]


def _required(
    env: Env,
    keys: tuple[str, ...],
    secret: bool = False,
    min_length: int | None = None,
    hint: str = SECRET_HINT,
) -> list[str]:
    """NEOPS_DISABLE_SECURITY_CHECKS drops the strength rules, never the presence ones: an unset
    secret reaches a container empty, while `./neops secrets` would have filled it properly."""
    relax = secret and env.flag(DISABLE_SECURITY_CHECKS)
    out = []
    for key in keys:
        if not env.is_set(key):
            out.append(f"{key} is required" + (f" ({hint})" if secret else ""))
            continue
        if not secret or relax:
            continue
        value = env.get(key).strip()
        if value.lower() in PLACEHOLDERS:
            out.append(f"{key} is a placeholder value ({hint})")
        elif min_length is not None and len(value) < min_length:
            out.append(f"{key} is too short (min {min_length}) ({hint})")
    return out


def _parse_urls(env: Env, keys: tuple[str, ...]) -> tuple[dict[str, PublicUrl], list[str]]:
    urls: dict[str, PublicUrl] = {}
    out: list[str] = []
    for key in keys:
        if not env.is_set(key):
            out.append(f"{key} is required (the browser-facing URL)")
            continue
        try:
            urls[key] = PublicUrl.parse(env.get(key))
        except BadUrl as exc:
            out.append(f"{key}: {exc}")
    return urls, out


def _parse_alt_urls(env: Env) -> tuple[dict[str, PublicUrl], list[str]]:
    entries = alt_entries(env)
    if not entries:
        return {}, [f"{WEB_ALT_URLS} is required with compose.web-alt.yaml (comma-separated URLs)"]
    urls: dict[str, PublicUrl] = {}
    out: list[str] = []
    for key, raw in entries.items():
        try:
            urls[key] = PublicUrl.parse(raw)
        except BadUrl as exc:
            out.append(f"{key}: {exc}")
    return urls, out


def _ports(env: Env) -> _Ports:
    try:
        return _Ports(
            http=int(env.get("NEOPS_HTTP_PORT", str(DEFAULT_HTTP_PORT))),
            https=int(env.get("NEOPS_HTTPS_PORT", str(DEFAULT_HTTPS_PORT))),
            monitor=int(env.get("NEOPS_MONITOR_PORT", str(DEFAULT_MONITOR_PORT))),
            monitor_declared=env.is_set("NEOPS_MONITOR_PORT"),
        )
    except ValueError:
        raise BadPorts("NEOPS_HTTP_PORT, NEOPS_HTTPS_PORT and NEOPS_MONITOR_PORT must be integers") from None


def _trusted_proxy_problems(env: Env, scenario: Scenario) -> list[str]:
    entries = trusted_proxy_ips(env)
    if not entries:
        return []
    if scenario.proxy != "traefik":
        return [
            "NEOPS_TRUSTED_PROXY_IPS configures the bundled Traefik: "
            "it needs compose.traefik.yaml in COMPOSE_FILE"
        ]
    bad = [e for e in entries if not _is_network(e)]
    if bad:
        return [f"NEOPS_TRUSTED_PROXY_IPS: {', '.join(bad)} is not an IP address or CIDR range"]
    return []


def _bind_address_problems(env: Env) -> list[str]:
    bind = env.get(PROXY_BIND_ADDRESS)
    try:
        if bind:
            ipaddress.ip_address(bind)
    except ValueError:
        return [f"{PROXY_BIND_ADDRESS}: {bind} is not an IP address (IPv6 without brackets)"]
    return []


def _is_network(entry: str) -> bool:
    try:
        ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return False
    return True


def _tls_terminated_upstream(env: Env, scenario: Scenario) -> bool:
    """Without a TLS overlay, trusted proxies mean the public URLs are the upstream proxy's: it
    may terminate TLS and listen on any port while it forwards plain HTTP to NEOPS_HTTP_PORT."""
    return bool(trusted_proxy_ips(env)) and not scenario.tls


def _url_rules(
    urls: dict[str, PublicUrl], scenario: Scenario, ports: _Ports, behind_proxy: bool
) -> list[str]:
    out = _cms_rules(urls, scenario) + _path_rules(urls, scenario) + _web_alt_rules(urls)
    if behind_proxy:
        return out + _upstream_proxy_rules(urls, scenario, ports)
    return out + _traefik_rules(urls, scenario, ports)


def _upstream_proxy_rules(urls: dict[str, PublicUrl], scenario: Scenario, ports: _Ports) -> list[str]:
    """Scheme and port are the upstream proxy's, but the browser still needs one scheme
    throughout, and Traefik still publishes NEOPS_HTTP_PORT only."""
    web_scheme = urls["NEOPS_WEB_URL"].scheme
    out = [
        f"{key} must use {web_scheme}:// like NEOPS_WEB_URL"
        for key, u in urls.items()
        if u.scheme != web_scheme
    ]
    if monitor_entrypoint_wanted(urls, scenario):
        out.append(
            "NEOPS_WORKFLOWS_URL must be a path of NEOPS_WEB_URL or its own hostname with "
            "NEOPS_TRUSTED_PROXY_IPS: the upstream proxy forwards to NEOPS_HTTP_PORT only"
        )
    elif ports.monitor_declared:
        out.append(
            "NEOPS_MONITOR_PORT is set, but nothing publishes it behind NEOPS_TRUSTED_PROXY_IPS: remove it"
        )
    return out


def _cms_rules(urls: dict[str, PublicUrl], scenario: Scenario) -> list[str]:
    web, cms = urls["NEOPS_WEB_URL"], urls["NEOPS_CMS_URL"]
    if cms.path:
        return [
            "NEOPS_CMS_URL must not have a path: core cannot be served under a prefix "
            "(use the shared-host overlay with the web origin instead)"
        ]
    out = []
    if cms.same_origin(web) and not scenario.shared_host and scenario.proxy == "traefik":
        out.append(
            "NEOPS_CMS_URL shares the web client's origin, which needs "
            "compose.traefik-shared-host.yaml in COMPOSE_FILE"
        )
    if not cms.same_origin(web) and scenario.shared_host:
        out.append(
            "compose.traefik-shared-host.yaml is in COMPOSE_FILE but "
            "NEOPS_CMS_URL is not the web client's origin"
        )
    return out


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _path_rules(urls: dict[str, PublicUrl], scenario: Scenario) -> list[str]:
    web = urls["NEOPS_WEB_URL"]
    out = []
    reserved = CORE_PREFIXES + WEB_RESERVED_PATHS
    for key in PREFIXED_URLS:
        u = urls.get(key)
        if u is None:
            continue
        if u.path and any(_under(u.path, r) for r in reserved):
            out.append(f"{key} path {u.path} is reserved by core or the web client")
        if u.same_origin(web) and not u.path:
            why = MONITOR_SAME_ORIGIN_WHY if key == "NEOPS_WORKFLOWS_URL" else ""
            out.append(f"{key} shares the web client's origin and needs a path prefix{why}")
    out += _prefix_collisions(urls)
    out += _legacy_web_rules(urls)
    if scenario.proxy == "traefik" and not scenario.shared_host:
        for key, u in urls.items():
            if key in ("NEOPS_CMS_URL", LEGACY_WEB_URL):
                continue
            if u.path:
                out.append(
                    f"{key} has a path but hostname-per-service routing is selected; "
                    "paths need compose.traefik-shared-host.yaml"
                )
    return out


def _web_alt_rules(urls: dict[str, PublicUrl]) -> list[str]:
    """An alternative hostname carries its web client alone and repeats the paths that calls, so
    it is a bare origin no other URL uses, and the engine and the monitor must be such paths."""
    alts = {key: u for key, u in urls.items() if is_alt_key(key)}
    if not alts:
        return []
    out = [f"{key} must not have a path: a web client owns the hostname" for key, u in alts.items() if u.path]
    others = {key: u for key, u in urls.items() if key not in alts}
    for key, alt in alts.items():
        out += [f"{key} must use another hostname than {k}" for k, u in others.items() if u.host == alt.host]
        others[key] = alt
    out += [
        f"{key} must be a path of NEOPS_WEB_URL with compose.web-alt.yaml, "
        f"which serves the same path on every hostname of {WEB_ALT_URLS}"
        for key in ("NEOPS_ENGINE_URL", "NEOPS_WORKFLOWS_URL")
        if not urls[key].same_origin(urls["NEOPS_WEB_URL"])
    ]
    return out


def _legacy_web_rules(urls: dict[str, PublicUrl]) -> list[str]:
    """The legacy web client is served under its URL's path, unstripped (FRONTEND_BASE_PATH).
    At the root it owns its origin outright; under a path it may share the web client's
    origin, where the web catch-all and core's prefixes leave room, but no other origin a
    service owns whole. The shared-web-origin-without-path case is _path_rules' message."""
    legacy = urls.get(LEGACY_WEB_URL)
    if legacy is None:
        return []
    web = urls["NEOPS_WEB_URL"]
    if not legacy.path:
        if legacy.same_origin(web):
            return []
        return [
            f"{LEGACY_WEB_URL} shares its origin with {key}: give the legacy web client a hostname "
            "of its own, or a path of NEOPS_WEB_URL"
            for key, u in urls.items()
            if key != LEGACY_WEB_URL and u.same_origin(legacy)
        ]
    out = []
    if "." in legacy.path:
        # The image's nginx treats any URL with a dot as a static file, and its entrypoint
        # refuses such a FRONTEND_BASE_PATH.
        out.append(f"{LEGACY_WEB_URL} path {legacy.path} must not contain a dot")
    if not legacy.same_origin(web):
        out += [
            f"{LEGACY_WEB_URL} shares its origin with {key}, which owns all of it: "
            "use a path of NEOPS_WEB_URL or a hostname of its own"
            for key, u in urls.items()
            if key != LEGACY_WEB_URL and u.same_origin(legacy) and not u.path
        ]
    return out


def _prefix_collisions(urls: dict[str, PublicUrl]) -> list[str]:
    """Two services on one origin need prefixes that neither contains the other's, or the
    router with the longer rule takes the other one's requests."""
    prefixed = [(key, urls[key]) for key in PREFIXED_URLS if key in urls and urls[key].path]
    out = []
    for i, (a_key, a) in enumerate(prefixed):
        for b_key, b in prefixed[i + 1 :]:
            if a.same_origin(b) and (_under(a.path, b.path) or _under(b.path, a.path)):
                out.append(f"{a_key} ({a.path}) and {b_key} ({b.path}) overlap on {a.origin}")
    return out


def _traefik_rules(urls: dict[str, PublicUrl], scenario: Scenario, ports: _Ports) -> list[str]:
    out: list[str] = []
    if scenario.proxy != "traefik":
        return out
    expected_scheme = "https" if scenario.tls else "http"
    for key, u in urls.items():
        if u.scheme != expected_scheme:
            out.append(
                f"{key} must use {expected_scheme}:// with this COMPOSE_FILE "
                f"(TLS overlay {'present' if scenario.tls else 'absent'})"
            )
    port_key, expected_port = ports.public(scenario)
    own_entrypoint = monitor_entrypoint_wanted(urls, scenario)
    for key, u in urls.items():
        if key == "NEOPS_WORKFLOWS_URL" and own_entrypoint:
            continue
        if u.port != expected_port:
            out.append(f"{key} must use port {port_key} ({expected_port})")
    if scenario.shared_host:
        out += _monitor_port_rules(urls, scenario, ports)
    return out


def _monitor_port_rules(urls: dict[str, PublicUrl], scenario: Scenario, ports: _Ports) -> list[str]:
    """Shared-host mode: the monitor on the web hostname is either its own entrypoint on
    NEOPS_MONITOR_PORT or a path on the web client's origin, which publishes no port."""
    placement = monitor_placement(urls)
    port_key, public = ports.public(scenario)
    if placement is MonitorPlacement.WEB_PORT:
        if ports.monitor == public:
            return [
                f"NEOPS_MONITOR_PORT must differ from {port_key} in shared-host mode "
                f"({ports.monitor}): otherwise Traefik cannot tell the monitor URL apart "
                "from the other shared-host routes on the same port"
            ]
        if urls["NEOPS_WORKFLOWS_URL"].port != ports.monitor:
            return [
                "NEOPS_WORKFLOWS_URL on the web hostname must use port NEOPS_MONITOR_PORT "
                f"({ports.monitor}), or be the web client's origin plus a path"
            ]
    elif ports.monitor_declared:
        return [
            f"NEOPS_MONITOR_PORT is set, but NEOPS_WORKFLOWS_URL is {placement.value}, "
            "which publishes no monitor port: remove NEOPS_MONITOR_PORT"
        ]
    return []
