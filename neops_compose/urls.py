from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum
from urllib.parse import urlsplit

from neops_compose.env import Env
from neops_compose.scenario import Scenario

# The monitor app rejects anything outside this set, and the web client writes
# these values unescaped into a JS literal: keep public URLs plain.
_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")
_PATH_RE = re.compile(r"^(/[A-Za-z0-9._~-]+)*$")
_DEFAULT_PORTS = {"http": 80, "https": 443}
TRUSTED_PROXY_IPS = "NEOPS_TRUSTED_PROXY_IPS"
BASE_URLS = ("NEOPS_WEB_URL", "NEOPS_CMS_URL", "NEOPS_ENGINE_URL", "NEOPS_WORKFLOWS_URL")
LEGACY_WEB_URL = "NEOPS_LEGACY_WEB_URL"
WEB_ALT_URLS = "NEOPS_WEB_ALT_URLS"


class BadUrl(ValueError):
    pass


@dataclass(frozen=True)
class PublicUrl:
    scheme: str
    host: str
    port: int
    path: str  # "" or "/a/b", never a trailing slash

    @classmethod
    def parse(cls, raw: str) -> PublicUrl:
        if any(c in raw for c in "\t\r\n"):
            raise BadUrl(f"{raw!r}: control characters are not allowed")
        parts = urlsplit(raw.strip())
        if parts.scheme not in _DEFAULT_PORTS:
            raise BadUrl(f"{raw!r}: scheme must be http or https")
        if parts.username or parts.password:
            raise BadUrl(f"{raw!r}: user info is not allowed")
        if parts.query or parts.fragment or raw.rstrip().endswith("?") or raw.rstrip().endswith("#"):
            raise BadUrl(f"{raw!r}: query strings and fragments are not allowed")
        host = parts.hostname or ""
        if not host or not _HOST_RE.match(host):
            raise BadUrl(f"{raw!r}: hostname is missing or contains disallowed characters")
        path = parts.path.rstrip("/")
        if path and not _PATH_RE.match(path):
            raise BadUrl(f"{raw!r}: path contains disallowed characters")
        try:
            parsed_port = parts.port
        except ValueError as exc:
            raise BadUrl(f"{raw!r}: invalid port") from exc
        port = _DEFAULT_PORTS[parts.scheme] if parsed_port is None else parsed_port
        if port == 0:
            raise BadUrl(f"{raw!r}: invalid port")
        return cls(parts.scheme, host, port, path)

    @property
    def is_default_port(self) -> bool:
        return self.port == _DEFAULT_PORTS[self.scheme]

    @property
    def origin(self) -> str:
        suffix = "" if self.is_default_port else f":{self.port}"
        return f"{self.scheme}://{self.host}{suffix}"

    def same_origin(self, other: PublicUrl) -> bool:
        return self.origin == other.origin

    def __str__(self) -> str:
        return self.origin + self.path


def public_urls(env: Env, scenario: Scenario) -> dict[str, PublicUrl]:
    """The browser-facing URLs this scenario has, which is one rule with three readers: the
    Traefik routers, doctor's probes and the hostnames the self-signed certificate covers.

    Keycloak arrives with its overlay. Grafana only when the operator also routed it: its
    overlay otherwise leaves it on loopback with no public name at all. The legacy web client
    only while the cms-tasks profile runs it and the operator named it: optional, so a .env
    from before it existed still passes check.
    """
    keys = [*BASE_URLS]
    if scenario.keycloak:
        keys.append("NEOPS_KEYCLOAK_URL")
    if scenario.runs_grafana and env.is_set("NEOPS_GRAFANA_URL"):
        keys.append("NEOPS_GRAFANA_URL")
    if scenario.cms_tasks and env.is_set(LEGACY_WEB_URL):
        keys.append(LEGACY_WEB_URL)
    urls = {key: PublicUrl.parse(env.require(key)) for key in keys}
    if scenario.web_alt:
        urls |= {key: PublicUrl.parse(raw) for key, raw in alt_entries(env).items()}
    return urls


def alt_entries(env: Env) -> dict[str, str]:
    """The comma-separated NEOPS_WEB_ALT_URLS, each entry under a key that names its position,
    so that every rule and every reader of public_urls() treats it like a URL key of its own."""
    entries = [entry.strip() for entry in env.get(WEB_ALT_URLS).split(",")]
    return {f"{WEB_ALT_URLS} #{n}": entry for n, entry in enumerate(filter(None, entries), start=1)}


def is_alt_key(key: str) -> bool:
    return key.startswith(f"{WEB_ALT_URLS} #")


def alt_sites(urls: dict[str, PublicUrl]) -> list[dict[str, PublicUrl]]:
    """Per alternative hostname the URLs its web client calls: the paths of NEOPS_WEB_URL, on
    that hostname. Everything else (the admin, Grafana, the legacy web client) has one place."""
    return [
        {key: replace(alt, path=urls[key].path) for key in BASE_URLS}
        for name, alt in urls.items()
        if is_alt_key(name)
    ]


def directory(env: Env, scenario: Scenario) -> list[tuple[str, str]]:
    """What an operator opens in a browser, or points a client at, for `./neops urls`."""
    urls = public_urls(env, scenario)
    cms = urls["NEOPS_CMS_URL"]
    rows = [
        ("web client", f"{urls['NEOPS_WEB_URL']}/"),
        ("workflows", f"{urls['NEOPS_WORKFLOWS_URL']}/"),
        ("cms admin", f"{cms}/admin/"),
        ("cms graphql", f"{cms}/graphql"),
        ("engine", str(urls["NEOPS_ENGINE_URL"])),
    ]
    if LEGACY_WEB_URL in urls:
        rows.append(("legacy web client", f"{urls[LEGACY_WEB_URL]}/"))
    if "NEOPS_GRAFANA_URL" in urls:
        rows.append(("grafana", f"{urls['NEOPS_GRAFANA_URL']}/"))
    elif scenario.runs_grafana:
        port = env.get("NEOPS_GRAFANA_PORT", "3000")
        rows.append(("grafana", f"http://localhost:{port}/ (from this host; NEOPS_GRAFANA_URL is not set)"))
    if "NEOPS_KEYCLOAK_URL" in urls:
        rows.append(("keycloak", f"{urls['NEOPS_KEYCLOAK_URL']}/"))
    for site in alt_sites(urls):
        host = site["NEOPS_WEB_URL"].host
        rows.append((f"web client ({host})", f"{site['NEOPS_WEB_URL']}/"))
        rows.append((f"workflows ({host})", f"{site['NEOPS_WORKFLOWS_URL']}/"))
    return rows


def format_directory(rows: list[tuple[str, str]]) -> str:
    width = max(len(name) for name, _ in rows)
    return "\n".join(f"{name:<{width}}  {url}" for name, url in rows)


class MonitorPlacement(Enum):
    """Where the monitor app sits relative to the web client.

    On the web client's origin it lives under a path (MONITOR_BASE_PATH, stripped by the
    proxy); on the web hostname with another port it is shared-host mode's own entrypoint,
    published as NEOPS_MONITOR_PORT; otherwise it has a hostname of its own.
    """

    WEB_PATH = "the web client's origin plus a path"
    WEB_PORT = "the web hostname on NEOPS_MONITOR_PORT"
    OWN_HOST = "a hostname of its own"


def monitor_placement(urls: dict[str, PublicUrl]) -> MonitorPlacement:
    web, workflows = urls["NEOPS_WEB_URL"], urls["NEOPS_WORKFLOWS_URL"]
    if workflows.same_origin(web):
        return MonitorPlacement.WEB_PATH
    if workflows.host == web.host:
        return MonitorPlacement.WEB_PORT
    return MonitorPlacement.OWN_HOST


def monitor_entrypoint_wanted(urls: dict[str, PublicUrl], scenario: Scenario) -> bool:
    """Whether Traefik gets its `monitor` entrypoint and compose publishes NEOPS_MONITOR_PORT:
    one answer for the rendered static config, the compose fragment and the port preflight."""
    return scenario.shared_host and monitor_placement(urls) is MonitorPlacement.WEB_PORT


def trusted_proxy_ips(env: Env) -> tuple[str, ...]:
    """The proxies in front of the bundled Traefik whose X-Forwarded-* headers it keeps."""
    return tuple(entry.strip() for entry in env.get(TRUSTED_PROXY_IPS).split(",") if entry.strip())
