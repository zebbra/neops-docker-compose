from __future__ import annotations

import hashlib
import json
from pathlib import Path

from neops_compose.core_settings import CORE_SETTINGS
from neops_compose.env import Env
from neops_compose.paths import Paths
from neops_compose.ports import DEFAULT_MONITOR_PORT, MONITOR_CONTAINER_PORT, proxy_port_mapping
from neops_compose.rules import DASHBOARD_EDIT, log_backend
from neops_compose.scenario import Scenario
from neops_compose.secrets import private_dir, read_keycloak_client_secret, write_secret
from neops_compose.traefik_model import build_traefik, dynamic_config, static_config
from neops_compose.urls import (
    BASE_URLS,
    LEGACY_WEB_URL,
    PublicUrl,
    alt_sites,
    monitor_entrypoint_wanted,
    public_urls,
)

KEYCLOAK_REALM = "neops"
KEYCLOAK_CLIENT_ID = "neops-auth"
KEYCLOAK_PROVIDER_ID = "keycloak"
# Core reads these with a default that only applies when the variable is ABSENT:
# an empty EMAIL_URL is an invalid email schema, not "use consolemail://".
# RATELIMIT_IP_META_KEY only means something behind a proxy that overwrites the header,
# so it stays the operator's call in .env; compose.traefik.yaml sets it for its own proxy.
OPTIONAL_CORE_KEYS = (
    "SENTRY_DSN",
    "SENTRY_ENVIRONMENT",
    "EMAIL_URL",
    "RATELIMIT_IP_META_KEY",
    *CORE_SETTINGS,
)
# Every key cms_env() can write; ./neops config refuses them, since an override would shadow them.
CMS_ENV_KEYS = (
    "DJANGO_ALLOWED_HOSTS",
    "ACCOUNT_DEFAULT_HTTP_PROTOCOL",
    "CORS_ORIGIN_ALLOW_ALL",
    "SESSION_COOKIE_SECURE",
    "CSRF_COOKIE_SECURE",
    "NEOPS_FRONTEND_CALLBACK_URLS",
    *OPTIONAL_CORE_KEYS,
)
# The compose fragment compose.traefik-shared-host.yaml extends its traefik service from.
TRAEFIK_PORTS_FRAGMENT = "traefik/ports.yaml"
GRAFANA_LOG_DATASOURCES = "grafana/log-datasources.yml"
GRAFANA_ENV = "grafana.env"
WEB_ALT_NGINX = "web-alt/nginx.conf"
# Grafana's Logs Drilldown app, which reads Loki only.
LOGS_DRILLDOWN_APP = "grafana-lokiexplore-app"


class MissingSecret(Exception):
    pass


class RenderError(Exception):
    pass


def render(env: Env, scenario: Scenario, paths: Paths) -> list[Path]:
    """Rebuild generated/ from .env, writing files in place.

    Bind-mounted files inside a running container must see updates on their existing
    inode, so files are opened and overwritten rather than the directory being wiped
    and recreated. Deterministic; removes what the scenario no longer needs.
    """
    out = paths.generated
    private_dir(out)
    written: set[Path] = set()

    def emit(rel: str, text: str, mode: int = 0o600) -> None:
        p = out / rel
        try:
            write_secret(p, text.encode(), mode=mode)
        except IsADirectoryError as exc:
            raise RenderError(
                f"{p} is a directory; docker created it because the stack was started "
                f"before ./neops render. Stop the stack and remove it: sudo rm -rf {p}"
            ) from exc
        written.add(p)

    emit("cms.env", cms_env(env, scenario))
    emit("monitor.env", monitor_env(env))
    emit("legacy-web.env", legacy_web_env(env, scenario))
    if scenario.web_alt:
        nginx = web_alt_nginx(env, scenario)
        # 0644: the web client's nginx runs as uid 101. The file holds public URLs only.
        emit(WEB_ALT_NGINX, nginx, mode=0o644)
        emit("web-alt.env", web_alt_env(nginx))
    if scenario.proxy == "traefik":
        cfg = build_traefik(env, scenario)
        emit("traefik/traefik.yml", _yaml_json(static_config(cfg)))
        emit("traefik/dynamic.yml", _yaml_json(dynamic_config(cfg)))
    if scenario.shared_host:
        emit(TRAEFIK_PORTS_FRAGMENT, _yaml_json(traefik_ports(env, scenario)))
    if scenario.keycloak:
        emit("keycloak.env", f"KC_HTTP_RELATIVE_PATH={keycloak_relative_path(env)}\n")
        # The Keycloak container (uid 1000) reads this straight off the bind mount;
        # the 0700 generated/keycloak/ still hides it from other host users.
        emit("keycloak/realm.json", json.dumps(keycloak_realm(env, paths), indent=2) + "\n", mode=0o644)
    if scenario.grafana or scenario.metrics:
        # 0644: Grafana runs as uid 472. The file names no secret: Grafana expands the
        # $NEOPS_LOG_* references from its environment, which compose.grafana.yaml sets.
        emit(GRAFANA_LOG_DATASOURCES, _yaml_json(grafana_log_datasources(env, scenario)), mode=0o644)
        emit(GRAFANA_ENV, grafana_env(env, scenario))
    if scenario.oidc:
        # 0600 is fine here: neops-core reads it running as root (no USER in its
        # Dockerfile). A non-root core image would need 0644, like realm.json above.
        emit("providers.json", json.dumps(providers(env, scenario, paths), indent=2) + "\n")
    _remove_stale(out, written)
    return sorted(written)


def _remove_stale(out: Path, written: set[Path]) -> None:
    for p in list(out.rglob("*")):
        if p.is_file() and p not in written:
            p.unlink()
    dirs = sorted((p for p in out.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True)
    for d in dirs:
        if not any(d.iterdir()):
            d.rmdir()


def _yaml_json(doc: dict) -> str:
    # JSON is valid YAML; Traefik parses the .yml extension with a YAML reader.
    return json.dumps(doc, indent=2) + "\n"


def cms_env(env: Env, scenario: Scenario) -> str:
    web = PublicUrl.parse(env.require("NEOPS_WEB_URL"))
    cms = PublicUrl.parse(env.require("NEOPS_CMS_URL"))
    hosts = [cms.host]
    if web.host != cms.host:
        hosts.append(web.host)
    urls = public_urls(env, scenario)
    alt_origins = [site["NEOPS_WEB_URL"] for site in alt_sites(urls)]
    hosts += [origin.host for origin in alt_origins]
    hosts += ["cms", "localhost", "127.0.0.1"]
    lines = [
        "# Generated by ./neops render from .env. Do not edit.",
        f"DJANGO_ALLOWED_HOSTS={','.join(hosts)}",
        f"ACCOUNT_DEFAULT_HTTP_PROTOCOL={web.scheme}",
    ]
    # The legacy web client never shares the CMS's origin: with the cms-tasks profile it runs on
    # its own hostname or, without a proxy, its own port.
    if not web.same_origin(cms) or scenario.cms_tasks:
        lines.append("CORS_ORIGIN_ALLOW_ALL=True")
    if web.scheme == "http":
        # Core defaults both to True outside DEBUG, which makes the admin unusable over
        # plain http (evaluation scenarios only; every TLS overlay leaves these unset).
        lines.append("SESSION_COOKIE_SECURE=False")
        lines.append("CSRF_COOKIE_SECURE=False")
    # Where core may send a browser back to after an OIDC login, besides NEOPS_WEB_URL. The path of
    # the legacy web client tells it apart from the web client on the same hostname.
    frontends = [*alt_origins]
    if scenario.oidc and LEGACY_WEB_URL in urls:
        frontends.append(urls[LEGACY_WEB_URL])
    if frontends:
        callbacks = ",".join(f"{frontend}/auth/callback" for frontend in frontends)
        lines.append(f"NEOPS_FRONTEND_CALLBACK_URLS={callbacks}")
    lines += [f"{key}={env.get(key)}" for key in OPTIONAL_CORE_KEYS if env.is_set(key)]
    return "\n".join(lines) + "\n"


def monitor_env(env: Env) -> str:
    """The monitor app is published under whatever path NEOPS_WORKFLOWS_URL carries, and the
    proxy strips that prefix: MONITOR_BASE_PATH tells the app so its HTML can carry it."""
    base_path = PublicUrl.parse(env.require("NEOPS_WORKFLOWS_URL")).path
    return f"# Generated by ./neops render from .env. Do not edit.\nMONITOR_BASE_PATH={base_path}\n"


def legacy_web_env(env: Env, scenario: Scenario) -> str:
    """The legacy web client is served under the path of NEOPS_LEGACY_WEB_URL, which the proxy
    forwards unstripped: FRONTEND_BASE_PATH tells its nginx and its bundles where they live."""
    path = ""
    if scenario.cms_tasks and env.is_set(LEGACY_WEB_URL):
        path = PublicUrl.parse(env.get(LEGACY_WEB_URL)).path
    return f"# Generated by ./neops render from .env. Do not edit.\nFRONTEND_BASE_PATH={path}/\n"


def web_alt_nginx(env: Env, scenario: Scenario) -> str:
    """One server block per alternative hostname, so that each has a web client that calls only
    its own hostname: compose cannot repeat a service per entry of a list in .env.

    The image writes one injectEnv.js for all hostnames, and the monitor image one config.js; the
    blocks answer both files themselves. Everything else follows the image's own nginx.conf."""
    servers = "\n".join(
        _web_alt_server(site, env.flag(DASHBOARD_EDIT)) for site in alt_sites(public_urls(env, scenario))
    )
    return f"""# Generated by ./neops render from .env. Do not edit.
pid /tmp/nginx.pid;
events {{}}
http {{
  include mime.types;
  server_names_hash_bucket_size 512;
  gzip on;
  gzip_min_length 1000;
  gzip_types application/javascript text/css application/json text/xml application/xml text/javascript;
  root /html;
{servers}}}
"""


def _web_alt_server(site: dict[str, PublicUrl], dashboard_edit: bool) -> str:
    # PublicUrl admits no quote, `$` or backslash, so the values are safe inside nginx's quotes.
    web, cms, engine, monitor = (site[key] for key in BASE_URLS)
    inject = {
        "FRONTEND_GRAPHQL_ENDPOINT": f"{cms}/graphql",
        "FRONTEND_FILEAPI_ENDPOINT": f"{cms}/",
        "FRONTEND_WORKFLOW_MANAGER_URL": str(monitor),
        "FRONTEND_WORKFLOW_ENGINE_URL": str(engine),
        "FRONTEND_DEVMODE": "true" if dashboard_edit else "false",
    }
    config = {"apiBaseUrl": str(engine), "webclientOrigin": web.origin, "basePath": monitor.path}
    return f"""  server {{
    listen 8080;
    server_name {web.host};
    location = /assets/env/injectEnv.js {{
      add_header Cache-Control "no-store";
      return 200 'window.injectedEnv = {json.dumps(inject)};';
    }}
    location = {monitor.path}/config.js {{
      add_header Cache-Control "no-store";
      return 200 'window.__NEOPS_CONFIG__ = {json.dumps(config)};';
    }}
    location / {{
      try_files $uri $uri/index.html /index.html;
    }}
    location ~ \\.(?!html) {{
    }}
  }}
"""


def web_alt_env(nginx: str) -> str:
    """Compose recreates a container when its environment changes, not when a mounted file does."""
    digest = hashlib.sha256(nginx.encode()).hexdigest()
    return f"# Generated by ./neops render from .env. Do not edit.\nNEOPS_NGINX_CONFIG_SHA256={digest}\n"


def grafana_log_datasources(env: Env, scenario: Scenario) -> dict:
    """The datasource of the store the engine writes to, if Grafana can read it. `prune` drops
    the one a previous backend provisioned. The metrics overlay's datasource stays the default:
    Grafana refuses a second one."""
    backend = log_backend(env, scenario)
    if scenario.logs:
        datasources = [victorialogs_datasource()]
    elif backend == "loki":
        datasources = [loki_datasource(env)]
    else:
        datasources = []
    for ds in datasources:
        ds["isDefault"] = not scenario.metrics
    return {"apiVersion": 1, "prune": True, "datasources": datasources}


def victorialogs_datasource() -> dict:
    return {
        "name": "VictoriaLogs",
        "uid": "victorialogs",
        "type": "victoriametrics-logs-datasource",
        "access": "proxy",
        "url": "http://victorialogs:9428",
    }


def loki_datasource(env: Env) -> dict:
    ds: dict = {"name": "Loki", "uid": "loki", "type": "loki", "access": "proxy", "url": "$NEOPS_LOG_URL"}
    if env.is_set("NEOPS_LOG_USERNAME"):
        ds["basicAuth"] = True
        ds["basicAuthUser"] = "$NEOPS_LOG_USERNAME"
        ds.setdefault("secureJsonData", {})["basicAuthPassword"] = "$NEOPS_LOG_PASSWORD"
    if env.is_set("NEOPS_LOG_TENANT"):
        ds["jsonData"] = {"httpHeaderName1": "X-Scope-OrgID"}
        ds.setdefault("secureJsonData", {})["httpHeaderValue1"] = "$NEOPS_LOG_TENANT"
    return ds


def grafana_env(env: Env, scenario: Scenario) -> str:
    """Logs Drilldown reads Loki only: elsewhere it offers nothing but "no Loki datasource"."""
    lines = ["# Generated by ./neops render from .env. Do not edit."]
    if log_backend(env, scenario) != "loki":
        lines.append(f"GF_PLUGINS_DISABLE_PLUGINS={LOGS_DRILLDOWN_APP}")
    return "\n".join(lines) + "\n"


def traefik_ports(env: Env, scenario: Scenario) -> dict:
    """Shared-host mode publishes NEOPS_MONITOR_PORT only while the monitor is its own
    entrypoint; compose cannot make a port mapping conditional, so the overlay extends this."""
    traefik: dict = {}
    if monitor_entrypoint_wanted(public_urls(env, scenario), scenario):
        port = env.get("NEOPS_MONITOR_PORT", str(DEFAULT_MONITOR_PORT))
        traefik["ports"] = [proxy_port_mapping(env, port, MONITOR_CONTAINER_PORT)]
    return {"services": {"traefik": traefik}}


def keycloak_relative_path(env: Env) -> str:
    return PublicUrl.parse(env.require("NEOPS_KEYCLOAK_URL")).path or "/"


def _keycloak_client_secret(paths: Paths) -> str:
    secret = read_keycloak_client_secret(paths.keycloak_client_env)
    if secret is None:
        raise MissingSecret("data/secrets/keycloak-client.env is missing; run ./neops keys")
    return secret


def providers(env: Env, scenario: Scenario, paths: Paths) -> dict:
    if scenario.keycloak:
        rel = keycloak_relative_path(env).rstrip("/")
        entry = {
            "provider_id": KEYCLOAK_PROVIDER_ID,
            "name": "Keycloak",
            "client_id": KEYCLOAK_CLIENT_ID,
            "secret": _keycloak_client_secret(paths),
            "settings": {
                "server_url": f"http://keycloak:8080{rel}/realms/{KEYCLOAK_REALM}/.well-known/openid-configuration"
            },
        }
    else:
        settings: dict[str, object] = {"server_url": env.require("NEOPS_OIDC_DISCOVERY_URL")}
        if env.flag("NEOPS_OIDC_TRUST_EMAIL_WITHOUT_VERIFICATION"):
            settings["trust_email_without_verification"] = True
        entry = {
            "provider_id": env.require("NEOPS_OIDC_PROVIDER_ID"),
            "name": env.require("NEOPS_OIDC_NAME"),
            "client_id": env.require("NEOPS_OIDC_CLIENT_ID"),
            "secret": env.require("NEOPS_OIDC_CLIENT_SECRET"),
            "settings": settings,
        }
    return {"providers": [entry]}


def keycloak_realm(env: Env, paths: Paths) -> dict:
    web = PublicUrl.parse(env.require("NEOPS_WEB_URL"))
    cms = PublicUrl.parse(env.require("NEOPS_CMS_URL"))
    secret = _keycloak_client_secret(paths)
    return {
        "realm": KEYCLOAK_REALM,
        "enabled": True,
        "sslRequired": "external",
        "registrationAllowed": False,
        "clients": [
            {
                "clientId": KEYCLOAK_CLIENT_ID,
                "name": "Neops",
                "enabled": True,
                "protocol": "openid-connect",
                "publicClient": False,
                "clientAuthenticatorType": "client-secret",
                "secret": secret,
                "standardFlowEnabled": True,
                "implicitFlowEnabled": False,
                "directAccessGrantsEnabled": False,
                "serviceAccountsEnabled": False,
                "redirectUris": [f"{cms}/accounts/oidc/{KEYCLOAK_PROVIDER_ID}/login/callback/"],
                "webOrigins": [],
                "attributes": {"post.logout.redirect.uris": f"{web}/*"},
                "defaultClientScopes": ["profile", "email", "roles", "web-origins"],
                "protocolMappers": [
                    {
                        "name": "neops client roles (id+userinfo)",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-usermodel-client-role-mapper",
                        "consentRequired": False,
                        "config": {
                            "claim.name": "resource_access.${client_id}.roles",
                            "jsonType.label": "String",
                            "multivalued": "true",
                            "id.token.claim": "true",
                            "access.token.claim": "true",
                            "userinfo.token.claim": "true",
                            "usermodel.clientRoleMapping.clientId": KEYCLOAK_CLIENT_ID,
                        },
                    }
                ],
            }
        ],
    }
