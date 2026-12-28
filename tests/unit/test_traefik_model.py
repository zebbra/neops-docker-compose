# tests/unit/test_traefik_model.py
import re

from neops_compose.env import Env
from neops_compose.scenario import Scenario
from neops_compose.traefik_model import CMS_SLASH_MIDDLEWARE, build_traefik, static_config, worker_deny_rule

HOSTS = """
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml
NEOPS_WEB_URL=https://neops.example.com
NEOPS_CMS_URL=https://cms.neops.example.com
NEOPS_ENGINE_URL=https://engine.neops.example.com
NEOPS_WORKFLOWS_URL=https://workflows.neops.example.com
NEOPS_KEYCLOAK_URL=https://auth.neops.example.com
"""
SHARED = """
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.traefik-shared-host.yaml:compose.tls-acme.yaml:compose.oidc.yaml:compose.keycloak.yaml
NEOPS_WEB_URL=https://neops.example.com
NEOPS_CMS_URL=https://neops.example.com
NEOPS_ENGINE_URL=https://neops.example.com/engine
NEOPS_WORKFLOWS_URL=https://neops.example.com:8443
NEOPS_KEYCLOAK_URL=https://neops.example.com/sso
NEOPS_ACME_EMAIL=ops@example.com
"""


def cfg(tmp_path, text):
    (tmp_path / ".env").write_text(text)
    env = Env(tmp_path / ".env")
    return build_traefik(env, Scenario.from_env(env))


def by_name(cfg):
    return {r.name: r for r in cfg.routers}


def test_hosts_mode_routers_and_tls_files(tmp_path):
    c = cfg(tmp_path, HOSTS)
    r = by_name(c)
    assert (
        r["web"].rule == "Host(`neops.example.com`)" and r["web"].entrypoint == "websecure" and r["web"].tls
    )
    assert r["cms"].rule == "Host(`cms.neops.example.com`)" and r["cms"].service == "cms"
    assert r["engine"].middlewares == () and r["engine"].service == "engine"
    assert "keycloak" not in r  # no keycloak overlay in HOSTS
    assert r["engine-deny-worker-api"].priority > r["engine"].priority
    assert r["engine-deny-worker-api"].rule.startswith(
        "Host(`engine.neops.example.com`) && Method(`POST`) && PathRegexp(`^(?i:/("
    )
    assert "blackboard/job(/.*)?" in r["engine-deny-worker-api"].rule
    assert r["engine-deny-worker-api"].middlewares == ("deny-worker-api",)
    assert c.middlewares["deny-worker-api"] == {"ipAllowList": {"sourceRange": ["192.0.2.1/32"]}}
    assert [e.name for e in c.entrypoints] == ["web", "websecure"]
    assert c.entrypoints[0].redirect_to == "websecure"
    assert c.tls_mode == "files" and c.services["monitor"] == "http://monitor:80"


def test_shared_host_mode(tmp_path):
    c = cfg(tmp_path, SHARED)
    r = by_name(c)
    cms_routers = [x for x in c.routers if x.service == "cms"]
    assert len(cms_routers) == 10
    assert all(x.rule.startswith("Host(`neops.example.com`) && PathPrefix(`/") for x in cms_routers)
    assert all(x.priority > r["web"].priority for x in cms_routers)
    assert r["engine"].rule == "Host(`neops.example.com`) && PathPrefix(`/engine`)"
    assert r["engine"].middlewares == ("engine-strip",)
    assert c.middlewares["engine-strip"] == {"stripPrefix": {"prefixes": ["/engine"]}}
    assert r["engine-deny-worker-api"].rule.startswith(
        "Host(`neops.example.com`) && Method(`POST`) && PathRegexp(`^/engine(?i:/("
    )
    assert "workers/[^/]+/(ping|unregister|logs)" in r["engine-deny-worker-api"].rule
    assert r["monitor"].entrypoint == "monitor" and r["monitor"].rule == "Host(`neops.example.com`)"
    assert r["keycloak"].middlewares == () and r["keycloak"].rule.endswith("PathPrefix(`/sso`)")
    assert [e.name for e in c.entrypoints] == ["web", "websecure", "monitor"]
    assert c.tls_mode == "acme" and c.acme_email == "ops@example.com"


def test_http_only_uses_web_entrypoint_without_tls(tmp_path):
    text = HOSTS.replace(":compose.tls-files.yaml", "").replace("https://", "http://")
    c = cfg(tmp_path, text)
    assert all(x.entrypoint == "web" and not x.tls for x in c.routers)
    assert [e.name for e in c.entrypoints] == ["web"] and c.entrypoints[0].redirect_to is None


def test_model_is_deterministic(tmp_path):
    assert cfg(tmp_path, SHARED) == cfg(tmp_path, SHARED)


def _pattern(rule: str) -> str:
    return rule.split("PathRegexp(`", 1)[1].rsplit("`)", 1)[0]


def test_worker_deny_rule_is_case_insensitive_and_slash_tolerant():
    rule = worker_deny_rule("engine.example.com", "")
    pattern = re.compile(_pattern(rule))
    for path in (
        "/workers/register/",
        "/Workers/Register",
        "/blackboard/job/result",
        "/blackboard/job/logs",
        "/workers/w-1/logs",
        "/Workers/W-1/Logs/",
    ):
        assert pattern.match(path), path
    for path in ("/workers/cleanup", "/workers", "/blackboard/jobs", "/function-blocks", "/workers/w-1/jobs"):
        assert not pattern.match(path), path


def test_worker_deny_rule_honours_the_engine_path_prefix():
    rule = worker_deny_rule("neops.example.com", "/engine")
    pattern = re.compile(_pattern(rule))
    assert pattern.match("/engine/workers/abc/ping/")
    assert not pattern.match("/workers/register")


SHARED_PATHS = SHARED.replace("https://neops.example.com:8443", "https://neops.example.com/workflows")


def test_shared_host_monitor_under_a_path_rides_the_public_entrypoint(tmp_path):
    """The path form has no monitor entrypoint at all: the monitor is routed like the engine,
    prefix stripped, above the web client's catch-all."""
    c = cfg(tmp_path, SHARED_PATHS)
    r = by_name(c)
    assert r["monitor"].rule == "Host(`neops.example.com`) && PathPrefix(`/workflows`)"
    assert r["monitor"].entrypoint == "websecure" and r["monitor"].tls
    assert r["monitor"].priority > r["web"].priority
    assert r["monitor"].middlewares == ("monitor-strip",)
    assert c.middlewares["monitor-strip"] == {"stripPrefix": {"prefixes": ["/workflows"]}}
    assert [e.name for e in c.entrypoints] == ["web", "websecure"]
    assert c.services["monitor"] == "http://monitor:80"


def test_shared_host_monitor_on_its_own_hostname_has_no_monitor_entrypoint(tmp_path):
    c = cfg(tmp_path, SHARED.replace("https://neops.example.com:8443", "https://workflows.neops.example.com"))
    r = by_name(c)
    assert (
        r["monitor"].rule == "Host(`workflows.neops.example.com`)" and r["monitor"].entrypoint == "websecure"
    )
    assert r["monitor"].middlewares == ()
    assert [e.name for e in c.entrypoints] == ["web", "websecure"]


SHARED_NO_TLS = """
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.traefik-shared-host.yaml
NEOPS_WEB_URL=http://neops.example.com
NEOPS_CMS_URL=http://neops.example.com
NEOPS_ENGINE_URL=http://neops.example.com/engine
NEOPS_WORKFLOWS_URL=http://neops.example.com:8443
"""


def test_shared_host_without_tls_has_no_tls_routers(tmp_path):
    c = cfg(tmp_path, SHARED_NO_TLS)
    assert all(not x.tls for x in c.routers)
    r = by_name(c)
    assert r["monitor"].entrypoint == "monitor"


def test_https_redirect_targets_the_websecure_entrypoint_at_the_default_port(tmp_path):
    c = cfg(tmp_path, HOSTS)
    static = static_config(c)
    entry = static["entryPoints"]["web"]["http"]["redirections"]["entryPoint"]
    assert entry["to"] == "websecure" and "port" not in entry


def test_https_redirect_targets_a_non_default_port_directly(tmp_path):
    c = cfg(tmp_path, HOSTS + "NEOPS_HTTPS_PORT=8443\n")
    static = static_config(c)
    entry = static["entryPoints"]["web"]["http"]["redirections"]["entryPoint"]
    assert entry["to"] == ":8443" and "port" not in entry


def test_every_cms_router_redirects_the_bare_directory_prefixes(tmp_path):
    """Core answers `/admin` (no slash) with a 500 (neops-core #2276), so the proxy issues the
    slash redirect Django would have; the regex sees the whole URL and keeps scheme and host."""
    for text in (HOSTS, SHARED):
        c = cfg(tmp_path, text)
        cms_routers = [r for r in c.routers if r.service == "cms"]
        assert cms_routers and all(CMS_SLASH_MIDDLEWARE in r.middlewares for r in cms_routers)
        assert all(CMS_SLASH_MIDDLEWARE not in r.middlewares for r in c.routers if r.service != "cms")
    redirect = c.middlewares[CMS_SLASH_MIDDLEWARE]["redirectRegex"]
    assert redirect["replacement"] == "https://${1}/" and redirect["permanent"] is True
    pattern = re.compile(redirect["regex"])
    for url in ("https://neops.example.com/admin", "https://cms.neops.example.com:8443/accounts"):
        assert pattern.sub(r"https://\1/", url) == url + "/", url
    for url in (
        "https://neops.example.com/admin/",
        "https://neops.example.com/admin/login/",
        "https://neops.example.com/administrator",
        "https://neops.example.com/graphql",
    ):
        assert pattern.search(url) is None, url


def test_trusted_proxy_ips_are_trusted_on_every_entrypoint(tmp_path):
    text = SHARED + "NEOPS_TRUSTED_PROXY_IPS=100.111.0.0/16, 10.0.0.1\n"
    eps = static_config(cfg(tmp_path, text))["entryPoints"]
    assert set(eps) == {"web", "websecure", "monitor"}
    assert all(
        ep["forwardedHeaders"] == {"trustedIPs": ["100.111.0.0/16", "10.0.0.1"]} for ep in eps.values()
    )


def test_without_trusted_proxy_ips_forwarded_headers_are_left_at_traefiks_default(tmp_path):
    eps = static_config(cfg(tmp_path, SHARED))["entryPoints"]
    assert all("forwardedHeaders" not in ep for ep in eps.values())


def test_slash_redirect_keeps_https_when_tls_ends_upstream(tmp_path):
    """Traefik hands redirectRegex an http:// URL here, whatever X-Forwarded-Proto says."""
    text = SHARED.replace(":compose.tls-acme.yaml", "") + "NEOPS_TRUSTED_PROXY_IPS=100.111.0.0/16\n"
    redirect = cfg(tmp_path, text).middlewares[CMS_SLASH_MIDDLEWARE]["redirectRegex"]
    seen_by_traefik = "http://neops.example.com/admin"
    location = re.sub(redirect["regex"], redirect["replacement"].replace("${1}", r"\1"), seen_by_traefik)
    assert location == "https://neops.example.com/admin/"


def test_slash_redirect_stays_http_on_a_plain_http_deployment(tmp_path):
    text = HOSTS.replace(":compose.tls-files.yaml", "").replace("https://", "http://")
    redirect = cfg(tmp_path, text).middlewares[CMS_SLASH_MIDDLEWARE]["redirectRegex"]
    assert redirect["replacement"] == "http://${1}/"


LEGACY = "COMPOSE_PROFILES=cms-tasks\nNEOPS_LEGACY_WEB_URL=https://legacy.neops.example.com\n"


def test_the_legacy_web_client_owns_its_hostname_like_the_web_client(tmp_path):
    for text in (HOSTS, SHARED):
        c = cfg(tmp_path, text + LEGACY)
        legacy = by_name(c)["legacy-web"]
        assert legacy.rule == "Host(`legacy.neops.example.com`)"
        assert (legacy.priority, legacy.tls, legacy.middlewares) == (1, True, ())
        assert c.services["legacy-web"] == "http://legacy-web:8080"


def test_the_legacy_web_client_under_a_path_beats_the_web_catch_all_and_keeps_its_prefix(tmp_path):
    for text in (HOSTS, SHARED):
        c = cfg(
            tmp_path,
            text + "COMPOSE_PROFILES=cms-tasks\nNEOPS_LEGACY_WEB_URL=https://neops.example.com/legacy\n",
        )
        legacy, web = by_name(c)["legacy-web"], by_name(c)["web"]
        assert legacy.rule == "Host(`neops.example.com`) && PathPrefix(`/legacy`)"
        assert (legacy.priority, legacy.middlewares) == (10, ())
        assert legacy.priority > web.priority
        assert not any("legacy" in name for name in c.middlewares)


def test_the_legacy_web_client_is_routed_only_with_its_profile_and_its_url(tmp_path):
    without_profile = cfg(tmp_path, HOSTS + "NEOPS_LEGACY_WEB_URL=https://legacy.neops.example.com\n")
    without_url = cfg(tmp_path, HOSTS + "COMPOSE_PROFILES=cms-tasks\n")
    for c in (without_profile, without_url):
        assert "legacy-web" not in by_name(c)
        assert "legacy-web" not in c.services


TWO_HOSTS = """
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.traefik-shared-host.yaml:compose.web-alt.yaml:compose.tls-files.yaml:compose.grafana.yaml
NEOPS_WEB_URL=https://neops.example.com
NEOPS_CMS_URL=https://neops.example.com
NEOPS_ENGINE_URL=https://neops.example.com/engine
NEOPS_WORKFLOWS_URL=https://neops.example.com/workflows
NEOPS_GRAFANA_URL=https://neops.example.com/grafana
NEOPS_WEB_ALT_URL=https://internal.neops.example.com
COMPOSE_PROFILES=cms-tasks
NEOPS_LEGACY_WEB_URL=https://neops.example.com/legacy
"""


def test_the_second_hostname_repeats_every_route_with_its_own_web_clients(tmp_path):
    c = cfg(tmp_path, TWO_HOSTS)
    routers = by_name(c)
    own = {name for name in routers if not name.endswith("-alt")} - {"grafana"}
    assert {name for name in routers if name.endswith("-alt")} == {f"{name}-alt" for name in own}
    for name in own:
        first, second = routers[name], routers[f"{name}-alt"]
        assert second.rule == first.rule.replace("`neops.example.com`", "`internal.neops.example.com`")
        assert (second.priority, second.middlewares, second.tls) == (
            first.priority,
            first.middlewares,
            first.tls,
        )
    services = {name: routers[f"{name}-alt"].service for name in ("web", "monitor", "legacy-web", "engine")}
    assert services == {
        "web": "web-alt",
        "monitor": "monitor-alt",
        "legacy-web": "legacy-web-alt",
        "engine": "engine",
    }
    assert c.services["web-alt"] == "http://web-alt:8080"


def test_the_worker_api_is_denied_on_the_second_hostname_too(tmp_path):
    deny = by_name(cfg(tmp_path, TWO_HOSTS))["engine-deny-worker-api-alt"]
    assert deny.rule == worker_deny_rule("internal.neops.example.com", "/engine")
    assert deny.middlewares == ("deny-worker-api",)


def test_a_legacy_web_client_on_its_own_hostname_is_not_repeated(tmp_path):
    text = TWO_HOSTS.replace("https://neops.example.com/legacy", "https://legacy.neops.example.com")
    assert "legacy-web-alt" not in by_name(cfg(tmp_path, text))


def test_grafana_on_the_second_hostname_is_routed_there_only(tmp_path):
    text = TWO_HOSTS.replace(
        "https://neops.example.com/grafana", "https://internal.neops.example.com/grafana"
    )
    routers = by_name(cfg(tmp_path, text))
    assert routers["grafana"].rule == "Host(`internal.neops.example.com`) && PathPrefix(`/grafana`)"
    assert routers["grafana"].priority > routers["web-alt"].priority
    assert "grafana-alt" not in routers
