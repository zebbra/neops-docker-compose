from __future__ import annotations

import re
from dataclasses import dataclass, replace

from neops_compose.env import Env
from neops_compose.ports import DEFAULT_HTTPS_PORT, MONITOR_CONTAINER_PORT
from neops_compose.routes import (
    CORE_DIRECTORY_PREFIXES,
    CORE_PREFIXES,
    CORE_WEB_CLIENT_PREFIXES,
    ENGINE_PUBLIC_WORKER_ROUTES,
)
from neops_compose.scenario import Scenario
from neops_compose.urls import (
    LEGACY_WEB_URL,
    PublicUrl,
    alt_sites,
    monitor_entrypoint_wanted,
    public_urls,
    trusted_proxy_ips,
)

SERVICE_URLS = {
    "web": "http://web:8080",
    "legacy-web": "http://legacy-web:8080",
    "cms": "http://cms:8000",
    "engine": "http://engine:3030",
    "monitor": "http://monitor:80",
    "keycloak": "http://keycloak:8080",
    "grafana": "http://grafana:3000",
    "web-alt": "http://web-alt:8080",
}
DENY_MIDDLEWARE = "deny-worker-api"
# TEST-NET-1: never routable, so the allow-list matches nobody and Traefik answers 403.
DENY_RANGE = "192.0.2.1/32"


@dataclass(frozen=True)
class EntryPoint:
    name: str
    address: str
    redirect_to: str | None = None


@dataclass(frozen=True)
class Router:
    name: str
    rule: str
    entrypoint: str
    service: str
    priority: int
    middlewares: tuple[str, ...] = ()
    tls: bool = False


@dataclass(frozen=True)
class TraefikConfig:
    entrypoints: tuple[EntryPoint, ...]
    routers: tuple[Router, ...]
    services: dict[str, str]
    middlewares: dict[str, dict]
    tls_mode: str | None
    acme_email: str = ""
    trusted_ips: tuple[str, ...] = ()


def _host_rule(url: PublicUrl) -> str:
    rule = f"Host(`{url.host}`)"
    if url.path:
        rule += f" && PathPrefix(`{url.path}`)"
    return rule


def worker_deny_rule(host: str, prefix: str) -> str:
    # Traefik's Path/PathPrefix are exact and case-sensitive; Express (the engine)
    # matches case-insensitively and tolerates a trailing slash. One regex covers both.
    alternation = "|".join(ENGINE_PUBLIC_WORKER_ROUTES)
    pattern = f"^{re.escape(prefix)}(?i:/({alternation})/?)$"
    return f"Host(`{host}`) && Method(`POST`) && PathRegexp(`{pattern}`)"


@dataclass(frozen=True)
class _Layout:
    """What every router needs to know beyond its own URL: which entrypoint carries it and
    whether this deployment terminates TLS at all."""

    urls: dict[str, PublicUrl]
    scenario: Scenario
    secure: bool
    monitor_entrypoint: bool

    @property
    def entrypoint(self) -> str:
        return "websecure" if self.secure else "web"

    def router(
        self,
        name: str,
        url: PublicUrl,
        service: str,
        priority: int,
        rule: str = "",
        mws: tuple = (),
        entrypoint: str = "",
    ) -> Router:
        return Router(
            name, rule or _host_rule(url), entrypoint or self.entrypoint, service, priority, mws, self.secure
        )


def _entrypoints(secure: bool, https_port: int, monitor: bool) -> list[EntryPoint]:
    # Traefik's redirection "to" field has no separate "port" sibling: reference the
    # websecure entrypoint by name at the default port, or target the port directly.
    redirect_to = "websecure" if https_port == DEFAULT_HTTPS_PORT else f":{https_port}"
    entrypoints = [EntryPoint("web", ":80", redirect_to if secure else None)]
    if secure:
        entrypoints.append(EntryPoint("websecure", ":443"))
    if monitor:
        entrypoints.append(EntryPoint("monitor", f":{MONITOR_CONTAINER_PORT}"))
    return entrypoints


def _strip_prefix(name: str, url: PublicUrl) -> tuple[dict[str, dict], tuple[str, ...]]:
    """A service published under a path prefix serves from its root: the prefix is stripped
    on the way in. Nothing to strip for a URL without a path."""
    if not url.path:
        return {}, ()
    return {f"{name}-strip": {"stripPrefix": {"prefixes": [url.path]}}}, (f"{name}-strip",)


CMS_SLASH_MIDDLEWARE = "cms-slash"


def cms_slash_middleware(scheme: str) -> dict[str, dict]:
    """Redirect the bare directory prefixes of core to their slashed form (neops-core #2276).
    redirectRegex sees the whole URL, so the host is captured and kept. The scheme is the public
    one: Traefik builds that URL from its own TLS state, which says http when TLS ends upstream."""
    alternation = "|".join(re.escape(p.lstrip("/")) for p in CORE_DIRECTORY_PREFIXES)
    return {
        CMS_SLASH_MIDDLEWARE: {
            "redirectRegex": {
                "regex": f"^https?://([^/]+/(?:{alternation}))$",
                "replacement": f"{scheme}://${{1}}/",
                "permanent": True,
            }
        }
    }


def _cms_routers(layout: _Layout, prefixes: tuple[str, ...] = CORE_PREFIXES) -> list[Router]:
    """Shared-hostname mode has no hostname of its own for the CMS, so it claims core's
    prefixes on the web client's host, at a priority that beats the web router."""
    cms = layout.urls["NEOPS_CMS_URL"]
    mws = (CMS_SLASH_MIDDLEWARE,)
    if not layout.scenario.shared_host:
        return [layout.router("cms", cms, "cms", 10, mws=mws)]
    host = layout.urls["NEOPS_WEB_URL"].host
    return [
        layout.router(
            f"cms-{prefix.strip('/').replace('/', '-').replace('.', '')}",
            cms,
            "cms",
            100,
            rule=f"Host(`{host}`) && PathPrefix(`{prefix}`)",
            mws=mws,
        )
        for prefix in prefixes
    ]


def _engine_routers(layout: _Layout) -> tuple[list[Router], dict[str, dict]]:
    """Two routers for one service: the ordinary one, and a higher-priority one whose only
    job is to answer 403 on the worker routes, which must never be reachable from outside."""
    engine = layout.urls["NEOPS_ENGINE_URL"]
    middlewares, engine_mws = _strip_prefix("engine", engine)
    middlewares[DENY_MIDDLEWARE] = {"ipAllowList": {"sourceRange": [DENY_RANGE]}}
    return [
        layout.router("engine", engine, "engine", 10, mws=engine_mws),
        layout.router(
            "engine-deny-worker-api",
            engine,
            "engine",
            1000,
            rule=worker_deny_rule(engine.host, engine.path),
            mws=(DENY_MIDDLEWARE,),
        ),
    ], middlewares


def _monitor_router(layout: _Layout) -> tuple[Router, dict[str, dict]]:
    """On its own entrypoint the monitor owns the whole port; under a path of the web
    client's origin it is routed like the engine, prefix stripped, above the web catch-all."""
    monitor = layout.urls["NEOPS_WORKFLOWS_URL"]
    middlewares, mws = _strip_prefix("monitor", monitor)
    entrypoint = "monitor" if layout.monitor_entrypoint else ""
    return layout.router("monitor", monitor, "monitor", 10, mws=mws, entrypoint=entrypoint), middlewares


def _core_routers(layout: _Layout) -> tuple[list[Router], dict[str, dict]]:
    """The four services every scenario has."""
    engine, middlewares = _engine_routers(layout)
    monitor, monitor_middlewares = _monitor_router(layout)
    middlewares.update(monitor_middlewares)
    middlewares.update(cms_slash_middleware(layout.urls["NEOPS_CMS_URL"].scheme))
    return [
        layout.router("web", layout.urls["NEOPS_WEB_URL"], "web", 1),
        *_cms_routers(layout),
        *engine,
        monitor,
    ], middlewares


def _service_routers(layout: _Layout) -> list[Router]:
    """The optional services, routed only when their overlay or profile put a public URL in
    .env. The legacy web client at the root owns its whole origin, like the web client: a
    catch-all. Under a path it serves that path itself (FRONTEND_BASE_PATH), so nothing is
    stripped, and it sits above the web catch-all it may share an origin with."""
    legacy = layout.urls.get(LEGACY_WEB_URL)
    wanted = (
        ("NEOPS_KEYCLOAK_URL", "keycloak", 10),
        ("NEOPS_GRAFANA_URL", "grafana", 10),
        (LEGACY_WEB_URL, "legacy-web", 10 if legacy and legacy.path else 1),
    )
    return [
        layout.router(service, layout.urls[key], service, priority)
        for key, service, priority in wanted
        if key in layout.urls
    ]


def _alt_routers(layout: _Layout, n: int) -> list[Router]:
    """One alternative hostname: its web client and what that calls, the engine's worker API deny
    included. The paths are NEOPS_WEB_URL's, so the middlewares are too. The monitor is the same
    container for every hostname; only its config.js differs, and web-alt answers that one."""
    engine, _ = _engine_routers(layout)
    monitor, _ = _monitor_router(layout)
    config = replace(layout.urls["NEOPS_WORKFLOWS_URL"], path="")
    path = f"{layout.urls['NEOPS_WORKFLOWS_URL'].path}/config.js"
    routers = [
        layout.router("web", layout.urls["NEOPS_WEB_URL"], "web-alt", 1),
        *_cms_routers(layout, CORE_WEB_CLIENT_PREFIXES),
        *engine,
        monitor,
        layout.router(
            "monitor-config", config, "web-alt", 100, rule=f"{_host_rule(config)} && Path(`{path}`)"
        ),
    ]
    return [replace(r, name=f"{r.name}-alt-{n}") for r in routers]


def build_traefik(env: Env, scenario: Scenario) -> TraefikConfig:
    tls = scenario.tls
    urls = public_urls(env, scenario)
    layout = _Layout(
        urls=urls,
        scenario=scenario,
        secure=tls is not None,
        monitor_entrypoint=monitor_entrypoint_wanted(urls, scenario),
    )
    routers, middlewares = _core_routers(layout)
    routers += _service_routers(layout)
    for n, site in enumerate(alt_sites(urls), start=1):
        routers += _alt_routers(replace(layout, urls=site), n)
    https_port = int(env.get("NEOPS_HTTPS_PORT", str(DEFAULT_HTTPS_PORT)))
    return TraefikConfig(
        entrypoints=tuple(_entrypoints(layout.secure, https_port, layout.monitor_entrypoint)),
        routers=tuple(routers),
        services={name: SERVICE_URLS[name] for name in sorted({r.service for r in routers})},
        middlewares=dict(sorted(middlewares.items())),
        tls_mode=tls,
        acme_email=env.get("NEOPS_ACME_EMAIL") if tls == "acme" else "",
        trusted_ips=trusted_proxy_ips(env),
    )


def static_config(cfg: TraefikConfig) -> dict:
    eps: dict[str, dict] = {}
    for ep in cfg.entrypoints:
        entry: dict = {"address": ep.address}
        if ep.redirect_to:
            entry["http"] = {"redirections": {"entryPoint": {"to": ep.redirect_to, "scheme": "https"}}}
        if cfg.trusted_ips:
            entry["forwardedHeaders"] = {"trustedIPs": list(cfg.trusted_ips)}
        eps[ep.name] = entry
    out: dict = {
        "entryPoints": eps,
        "providers": {"file": {"filename": "/etc/traefik/dynamic.yml", "watch": True}},
        "api": {"dashboard": False},
        "accessLog": {},
        "log": {"level": "INFO"},
    }
    if cfg.tls_mode == "acme":
        out["certificatesResolvers"] = {
            "letsencrypt": {
                "acme": {
                    "email": cfg.acme_email,
                    "storage": "/acme/acme.json",
                    "httpChallenge": {"entryPoint": "web"},
                }
            }
        }
    return out


def dynamic_config(cfg: TraefikConfig) -> dict:
    routers: dict[str, dict] = {}
    for r in cfg.routers:
        entry: dict = {
            "rule": r.rule,
            "entryPoints": [r.entrypoint],
            "service": r.service,
            "priority": r.priority,
        }
        if r.middlewares:
            entry["middlewares"] = list(r.middlewares)
        if r.tls:
            entry["tls"] = {"certResolver": "letsencrypt"} if cfg.tls_mode == "acme" else {}
        routers[r.name] = entry
    services = {name: {"loadBalancer": {"servers": [{"url": url}]}} for name, url in cfg.services.items()}
    out: dict = {
        "http": {
            "routers": routers,
            "services": services,
            "middlewares": cfg.middlewares,
        }
    }
    if cfg.tls_mode == "files":
        cert = {"certFile": "/etc/traefik/certs/cert.pem", "keyFile": "/etc/traefik/certs/key.pem"}
        out["tls"] = {"certificates": [cert], "stores": {"default": {"defaultCertificate": cert}}}
    return out
