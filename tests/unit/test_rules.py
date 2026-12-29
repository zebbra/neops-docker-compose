from pathlib import Path

import pytest

from neops_compose.env import Env
from neops_compose.rules import problems, warnings
from neops_compose.scenario import Scenario

GOOD = """
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml
COMPOSE_PATH_SEPARATOR=:
NEOPS_WEB_URL=https://neops.example.com
NEOPS_CMS_URL=https://cms.neops.example.com
NEOPS_ENGINE_URL=https://engine.neops.example.com
NEOPS_WORKFLOWS_URL=https://workflows.neops.example.com
NEOPS_CMS_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f6
NEOPS_ENGINE_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f7
DJANGO_SECRET_KEY=a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6
NEOPS_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f8
NEOPS_TLS_CERT_FILE=./certs/cert.pem
NEOPS_TLS_KEY_FILE=./certs/key.pem
"""


def make(tmp_repo: Path, text: str) -> tuple[Env, Scenario]:
    (tmp_repo / ".env").write_text(text)
    env = Env(tmp_repo / ".env")
    return env, Scenario.from_env(env)


def test_good_env_has_no_problems(tmp_repo):
    env, sc = make(tmp_repo, GOOD)
    assert problems(env, sc, tmp_repo) == []


def test_missing_required_key_and_placeholder_secret(tmp_repo):
    text = GOOD.replace(
        "NEOPS_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f8", "NEOPS_ADMIN_PASSWORD=changeme"
    ).replace("NEOPS_CMS_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f6\n", "")
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_CMS_DB_PASSWORD" in p for p in out)
    assert any("NEOPS_ADMIN_PASSWORD" in p and "placeholder" in p for p in out)


def test_cms_url_with_path_is_rejected(tmp_repo):
    env, sc = make(tmp_repo, GOOD.replace("https://cms.neops.example.com", "https://neops.example.com/cms"))
    assert any("NEOPS_CMS_URL" in p and "path" in p for p in problems(env, sc, tmp_repo))


def test_cms_on_web_origin_requires_shared_host_overlay(tmp_repo):
    env, sc = make(tmp_repo, GOOD.replace("https://cms.neops.example.com", "https://neops.example.com"))
    assert any("compose.traefik-shared-host.yaml" in p for p in problems(env, sc, tmp_repo))


def test_shared_host_accepts_engine_path_and_distinct_monitor_origin(tmp_repo):
    text = (
        GOOD.replace("compose.traefik.yaml:", "compose.traefik.yaml:compose.traefik-shared-host.yaml:")
        .replace("https://cms.neops.example.com", "https://neops.example.com")
        .replace("https://engine.neops.example.com", "https://neops.example.com/engine")
        .replace("https://workflows.neops.example.com", "https://neops.example.com:8443")
    )
    env, sc = make(tmp_repo, text)
    assert problems(env, sc, tmp_repo) == []


SHARED_PATHS = (
    GOOD.replace("compose.traefik.yaml:", "compose.traefik.yaml:compose.traefik-shared-host.yaml:")
    .replace("https://cms.neops.example.com", "https://neops.example.com")
    .replace("https://engine.neops.example.com", "https://neops.example.com/engine")
    .replace("https://workflows.neops.example.com", "https://neops.example.com/workflows")
)


def test_shared_host_accepts_the_monitor_under_a_path_of_the_web_origin(tmp_repo):
    env, sc = make(tmp_repo, SHARED_PATHS)
    assert problems(env, sc, tmp_repo) == []


def test_monitor_on_the_bare_web_origin_is_rejected_in_every_mode(tmp_repo):
    for text in (
        GOOD,
        SHARED_PATHS,
        GOOD.replace(
            "COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml",
            "COMPOSE_FILE=compose.yaml:compose.expose.yaml",
        ),
    ):
        env, sc = make(
            tmp_repo,
            text.replace("https://neops.example.com/workflows", "https://neops.example.com").replace(
                "https://workflows.neops.example.com", "https://neops.example.com"
            ),
        )
        out = problems(env, sc, tmp_repo)
        assert any(
            p.startswith("NEOPS_WORKFLOWS_URL shares the web client's origin and needs a path prefix")
            and "local storage" in p
            for p in out
        ), out


def test_monitor_path_in_hosts_mode_needs_the_shared_host_overlay(tmp_repo):
    env, sc = make(
        tmp_repo, GOOD.replace("https://workflows.neops.example.com", "https://neops.example.com/workflows")
    )
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_WORKFLOWS_URL" in p and "compose.traefik-shared-host.yaml" in p for p in out), out


def test_shared_host_path_form_refuses_a_monitor_port(tmp_repo):
    env, sc = make(tmp_repo, SHARED_PATHS + "NEOPS_MONITOR_PORT=8443\n")
    out = problems(env, sc, tmp_repo)
    assert out == [
        "NEOPS_MONITOR_PORT is set, but NEOPS_WORKFLOWS_URL is the web client's origin plus a path, "
        "which publishes no monitor port: remove NEOPS_MONITOR_PORT"
    ]


def test_shared_host_own_hostname_monitor_refuses_a_monitor_port(tmp_repo):
    text = SHARED_PATHS.replace("https://neops.example.com/workflows", "https://workflows.neops.example.com")
    env, sc = make(tmp_repo, text)
    assert problems(env, sc, tmp_repo) == []
    env, sc = make(tmp_repo, text + "NEOPS_MONITOR_PORT=8443\n")
    assert any(
        "a hostname of its own" in p and "remove NEOPS_MONITOR_PORT" in p for p in problems(env, sc, tmp_repo)
    )


@pytest.mark.parametrize(
    "path",
    ["/graphql", "/admin/x", "/login", "/monitor", "/auth", "/workflow-manager", "/workflow-manager/x"],
)
def test_monitor_path_must_not_collide_with_core_or_web_paths(tmp_repo, path):
    env, sc = make(tmp_repo, SHARED_PATHS.replace("/workflows", path))
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_WORKFLOWS_URL" in p and "reserved" in p for p in out), out


@pytest.mark.parametrize("path", ["/engine", "/engine/ui"])
def test_monitor_path_must_not_overlap_the_engine_prefix(tmp_repo, path):
    env, sc = make(tmp_repo, SHARED_PATHS.replace("/workflows", path))
    out = problems(env, sc, tmp_repo)
    assert out == [
        f"NEOPS_ENGINE_URL (/engine) and NEOPS_WORKFLOWS_URL ({path}) overlap on https://neops.example.com"
    ]


def test_prefixes_on_different_origins_never_overlap(tmp_repo):
    text = SHARED_PATHS.replace(
        "https://neops.example.com/workflows", "https://neops.example.com:8443/engine"
    )
    env, sc = make(tmp_repo, text + "NEOPS_MONITOR_PORT=8443\n")
    assert problems(env, sc, tmp_repo) == []


def test_engine_path_must_not_collide_with_core_or_web_paths(tmp_repo):
    env, sc = make(
        tmp_repo, GOOD.replace("https://engine.neops.example.com", "https://neops.example.com/auth")
    )
    assert any("NEOPS_ENGINE_URL" in p and "reserved" in p for p in problems(env, sc, tmp_repo))


LOGS_NEEDS_GRAFANA = "compose.logs.yaml requires compose.grafana.yaml"


@pytest.mark.parametrize(
    "compose_file,needle",
    [
        ("compose.yaml", "compose.expose.yaml or compose.traefik.yaml"),
        ("compose.yaml:compose.expose.yaml:compose.traefik.yaml", "not both"),
        ("compose.yaml:compose.expose.yaml:compose.tls-files.yaml", "compose.traefik.yaml"),
        ("compose.yaml:compose.traefik.yaml:compose.tls-files.yaml:compose.tls-acme.yaml", "one of"),
        ("compose.yaml:compose.traefik.yaml:compose.keycloak.yaml", "compose.oidc.yaml"),
        ("compose.yaml:compose.traefik.yaml:compose.nope.yaml", "does not exist"),
        ("compose.yaml:compose.traefik.yaml:compose.logs.yaml", LOGS_NEEDS_GRAFANA),
        ("compose.yaml:compose.traefik.yaml:compose.metrics.yaml:compose.logs.yaml", LOGS_NEEDS_GRAFANA),
    ],
)
def test_overlay_combination_rules(tmp_repo, compose_file, needle):
    text = GOOD.replace(
        "COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml",
        f"COMPOSE_FILE={compose_file}",
    )
    env, sc = make(tmp_repo, text)
    assert any(needle in p for p in problems(env, sc, tmp_repo)), problems(env, sc, tmp_repo)


def test_acme_requires_port_80(tmp_repo):
    text = (
        GOOD.replace("compose.tls-files.yaml", "compose.tls-acme.yaml")
        + "NEOPS_ACME_EMAIL=ops@example.com\nNEOPS_HTTP_PORT=8880\n"
    )
    env, sc = make(tmp_repo, text)
    assert any("NEOPS_HTTP_PORT" in p for p in problems(env, sc, tmp_repo))


def test_oidc_external_requires_provider_keys_but_keycloak_does_not(tmp_repo):
    base = GOOD.replace("compose.tls-files.yaml", "compose.tls-files.yaml:compose.oidc.yaml")
    env, sc = make(tmp_repo, base)
    assert any("NEOPS_OIDC_CLIENT_ID" in p for p in problems(env, sc, tmp_repo))
    kc = (
        base.replace("compose.oidc.yaml", "compose.oidc.yaml:compose.keycloak.yaml")
        + "NEOPS_KEYCLOAK_URL=https://auth.neops.example.com\nNEOPS_KEYCLOAK_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f9\nNEOPS_KEYCLOAK_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5fa\n"
    )
    env, sc = make(tmp_repo, kc)
    assert problems(env, sc, tmp_repo) == []


def test_oidc_missing_client_secret_reports_once(tmp_repo):
    text = GOOD.replace("compose.tls-files.yaml", "compose.tls-files.yaml:compose.oidc.yaml")
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert sum("NEOPS_OIDC_CLIENT_SECRET" in p for p in out) == 1


def test_cms_url_with_path_yields_exactly_one_message(tmp_repo):
    text = GOOD.replace("https://cms.neops.example.com", "https://neops.example.com/cms")
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert sum("NEOPS_CMS_URL" in p for p in out) == 1


def test_expose_overlay_allows_shared_cms_origin(tmp_repo):
    text = GOOD.replace(
        "COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml",
        "COMPOSE_FILE=compose.yaml:compose.expose.yaml",
    ).replace("https://cms.neops.example.com", "https://neops.example.com")
    env, sc = make(tmp_repo, text)
    assert problems(env, sc, tmp_repo) == []


def test_short_secret_is_flagged(tmp_repo):
    text = GOOD.replace("NEOPS_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f8", "NEOPS_ADMIN_PASSWORD=short1")
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_ADMIN_PASSWORD" in p and "too short" in p for p in out)


RELAXED = GOOD + "NEOPS_DISABLE_SECURITY_CHECKS=true\n"
ADMIN_WEAK = "NEOPS_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f8"


def test_weak_secrets_are_accepted_once_the_checks_are_disabled(tmp_repo):
    """examples/local.env wants a login an operator can remember. cms-init sets that password
    with set_password(), which never runs Django's validators, so `neops` genuinely works."""
    text = RELAXED.replace(ADMIN_WEAK, "NEOPS_ADMIN_PASSWORD=neops").replace(
        "NEOPS_CMS_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f6", "NEOPS_CMS_DB_PASSWORD=neops"
    )
    env, sc = make(tmp_repo, text)
    assert problems(env, sc, tmp_repo) == []


def test_weak_secrets_are_still_flagged_without_the_flag(tmp_repo):
    """The flag is the only thing standing between `neops` and a pasted example."""
    env, sc = make(tmp_repo, GOOD.replace(ADMIN_WEAK, "NEOPS_ADMIN_PASSWORD=neops"))
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_ADMIN_PASSWORD" in p and "too short" in p for p in out)


def test_disabling_the_checks_does_not_excuse_a_missing_secret(tmp_repo):
    """An absent secret is not a weak one: it reaches the container as an empty string, and
    `./neops secrets` would have filled it with a strong value instead."""
    env, sc = make(tmp_repo, RELAXED.replace("NEOPS_CMS_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f6\n", ""))
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_CMS_DB_PASSWORD" in p and "required" in p for p in out)


def test_disabling_the_checks_leaves_every_non_secret_rule_alone(tmp_repo):
    env, sc = make(
        tmp_repo, RELAXED.replace("NEOPS_CMS_URL=https://cms.neops.example.com", "NEOPS_CMS_URL=not a url")
    )
    assert any("NEOPS_CMS_URL" in p for p in problems(env, sc, tmp_repo))


def test_oidc_client_secret_from_external_idp_has_no_length_minimum(tmp_repo):
    text = (
        GOOD.replace("compose.tls-files.yaml", "compose.tls-files.yaml:compose.oidc.yaml")
        + "NEOPS_OIDC_PROVIDER_ID=entra\n"
        + "NEOPS_OIDC_NAME=Company SSO\n"
        + "NEOPS_OIDC_CLIENT_ID=abc\n"
        + "NEOPS_OIDC_DISCOVERY_URL=https://login.example.com/.well-known/openid-configuration\n"
        + "NEOPS_OIDC_CLIENT_SECRET=fourteenchars1\n"
    )
    env, sc = make(tmp_repo, text)
    assert problems(env, sc, tmp_repo) == []


KEYCLOAK_ENV = (
    GOOD.replace(
        "COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml",
        "COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml:"
        "compose.oidc.yaml:compose.keycloak.yaml",
    )
    + "NEOPS_KEYCLOAK_URL=https://auth.neops.example.com\n"
    + "NEOPS_KEYCLOAK_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f9\n"
    + "NEOPS_KEYCLOAK_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5fa\n"
)

METRICS_ENV = (
    GOOD.replace(
        "COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml",
        "COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.tls-files.yaml:compose.metrics.yaml",
    )
    + "NEOPS_GRAFANA_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5fb\n"
    + "NEOPS_GRAFANA_URL=https://grafana.neops.example.com\n"
)


@pytest.mark.parametrize("base_env", [KEYCLOAK_ENV, METRICS_ENV], ids=["keycloak", "metrics"])
@pytest.mark.parametrize(
    "bad_key,original,bad_value",
    [
        ("NEOPS_WEB_URL", "https://neops.example.com", "neops.example.com"),
        ("NEOPS_CMS_URL", "https://cms.neops.example.com", "https://cms.neops.example.com/?x=1"),
    ],
)
def test_malformed_base_url_does_not_crash_when_an_overlay_adds_a_url(
    tmp_repo, base_env, bad_key, original, bad_value
):
    text = base_env.replace(f"{bad_key}={original}", f"{bad_key}={bad_value}")
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert any(bad_key in p for p in out)


def test_traefik_with_tls_requires_https_urls(tmp_repo):
    env, sc = make(
        tmp_repo, GOOD.replace("https://engine.neops.example.com", "http://engine.neops.example.com")
    )
    assert any("NEOPS_ENGINE_URL" in p and "https" in p for p in problems(env, sc, tmp_repo))


def test_traefik_without_tls_requires_http_urls(tmp_repo):
    text = GOOD.replace(":compose.tls-files.yaml", "").replace(
        "NEOPS_TLS_CERT_FILE=./certs/cert.pem\nNEOPS_TLS_KEY_FILE=./certs/key.pem\n", ""
    )
    env, sc = make(tmp_repo, text)
    assert any("NEOPS_WEB_URL" in p and "http://" in p for p in problems(env, sc, tmp_repo))


def test_shared_host_monitor_port_must_match_monitor_port_variable(tmp_repo):
    text = (
        GOOD.replace("compose.traefik.yaml:", "compose.traefik.yaml:compose.traefik-shared-host.yaml:")
        .replace("https://cms.neops.example.com", "https://neops.example.com")
        .replace("https://workflows.neops.example.com", "https://neops.example.com:9999")
    )
    env, sc = make(tmp_repo, text)
    assert any("NEOPS_MONITOR_PORT" in p for p in problems(env, sc, tmp_repo))


def test_https_url_port_must_match_neops_https_port(tmp_repo):
    text = GOOD.replace("https://cms.neops.example.com", "https://cms.neops.example.com:9443")
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_CMS_URL" in p and "NEOPS_HTTPS_PORT" in p for p in out)


def test_http_url_port_must_match_neops_http_port(tmp_repo):
    text = GOOD.replace(":compose.tls-files.yaml", "").replace(
        "NEOPS_TLS_CERT_FILE=./certs/cert.pem\nNEOPS_TLS_KEY_FILE=./certs/key.pem\n", ""
    )
    text = text.replace("https://", "http://").replace(
        "http://cms.neops.example.com", "http://cms.neops.example.com:9999"
    )
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_CMS_URL" in p and "NEOPS_HTTP_PORT" in p for p in out)


def test_non_integer_port_yields_a_problem_not_a_crash(tmp_repo):
    for key in ("NEOPS_HTTP_PORT", "NEOPS_HTTPS_PORT", "NEOPS_MONITOR_PORT"):
        text = GOOD + f"{key}=notaport\n"
        env, sc = make(tmp_repo, text)
        out = problems(env, sc, tmp_repo)
        assert any("must be integers" in p for p in out), (key, out)


def test_shared_host_monitor_port_must_differ_from_https_port(tmp_repo):
    text = (
        GOOD.replace("compose.traefik.yaml:", "compose.traefik.yaml:compose.traefik-shared-host.yaml:")
        .replace("https://cms.neops.example.com", "https://neops.example.com")
        .replace("https://engine.neops.example.com", "https://neops.example.com/engine")
        .replace("https://workflows.neops.example.com", "https://neops.example.com:8443")
        + "NEOPS_MONITOR_PORT=443\n"
    )
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_MONITOR_PORT" in p and "NEOPS_HTTPS_PORT" in p for p in out)


def test_shared_host_monitor_port_must_differ_from_http_port_without_tls(tmp_repo):
    text = (
        GOOD.replace("compose.traefik.yaml:", "compose.traefik.yaml:compose.traefik-shared-host.yaml:")
        .replace(":compose.tls-files.yaml", "")
        .replace("NEOPS_TLS_CERT_FILE=./certs/cert.pem\nNEOPS_TLS_KEY_FILE=./certs/key.pem\n", "")
    )
    text = (
        text.replace("https://", "http://")
        .replace("http://cms.neops.example.com", "http://neops.example.com")
        .replace("http://engine.neops.example.com", "http://neops.example.com/engine")
        .replace("http://workflows.neops.example.com", "http://neops.example.com:8443")
        + "NEOPS_MONITOR_PORT=80\n"
    )
    env, sc = make(tmp_repo, text)
    out = problems(env, sc, tmp_repo)
    assert any("NEOPS_MONITOR_PORT" in p and "NEOPS_HTTP_PORT" in p for p in out)


UPSTREAM_TLS = """
COMPOSE_FILE=compose.yaml:compose.traefik.yaml:compose.traefik-shared-host.yaml
COMPOSE_PATH_SEPARATOR=:
NEOPS_WEB_URL=https://neops.example.com
NEOPS_CMS_URL=https://neops.example.com
NEOPS_ENGINE_URL=https://neops.example.com/engine
NEOPS_WORKFLOWS_URL=https://neops.example.com/workflows
NEOPS_HTTP_PORT=8080
NEOPS_TRUSTED_PROXY_IPS=100.111.0.0/16
NEOPS_CMS_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f6
NEOPS_ENGINE_DB_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f7
DJANGO_SECRET_KEY=a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6
NEOPS_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f8
"""


def test_upstream_proxy_may_terminate_tls_in_front_of_plain_http_traefik(tmp_repo):
    env, sc = make(tmp_repo, UPSTREAM_TLS)
    assert problems(env, sc, tmp_repo) == []


def test_without_trusted_proxies_https_still_needs_a_tls_overlay(tmp_repo):
    env, sc = make(tmp_repo, UPSTREAM_TLS.replace("NEOPS_TRUSTED_PROXY_IPS=100.111.0.0/16\n", ""))
    assert any("NEOPS_WEB_URL" in p and "http://" in p for p in problems(env, sc, tmp_repo))


def test_trusted_proxy_ips_must_be_addresses_or_cidrs(tmp_repo):
    env, sc = make(tmp_repo, UPSTREAM_TLS.replace("100.111.0.0/16", "100.111.0.0/16,proxy.example.com"))
    assert any(
        "NEOPS_TRUSTED_PROXY_IPS" in p and "proxy.example.com" in p for p in problems(env, sc, tmp_repo)
    )


def test_trusted_proxy_ips_need_the_bundled_traefik(tmp_repo):
    text = UPSTREAM_TLS.replace(
        "compose.traefik.yaml:compose.traefik-shared-host.yaml", "compose.expose.yaml"
    )
    env, sc = make(tmp_repo, text)
    assert any(
        "NEOPS_TRUSTED_PROXY_IPS" in p and "compose.traefik.yaml" in p for p in problems(env, sc, tmp_repo)
    )


def test_behind_an_upstream_proxy_the_monitor_cannot_have_its_own_port(tmp_repo):
    env, sc = make(
        tmp_repo,
        UPSTREAM_TLS.replace("https://neops.example.com/workflows", "https://neops.example.com:8443"),
    )
    assert any(
        "NEOPS_WORKFLOWS_URL" in p and "NEOPS_TRUSTED_PROXY_IPS" in p for p in problems(env, sc, tmp_repo)
    )


def test_behind_an_upstream_proxy_every_url_shares_the_web_scheme(tmp_repo):
    env, sc = make(
        tmp_repo, UPSTREAM_TLS.replace("https://neops.example.com/engine", "http://neops.example.com/engine")
    )
    assert any("NEOPS_ENGINE_URL" in p and "https://" in p for p in problems(env, sc, tmp_repo))


def test_behind_an_upstream_proxy_a_monitor_port_is_still_refused(tmp_repo):
    env, sc = make(tmp_repo, UPSTREAM_TLS + "NEOPS_MONITOR_PORT=8443\n")
    assert any("NEOPS_MONITOR_PORT" in p for p in problems(env, sc, tmp_repo))


def test_trusted_proxies_with_a_tls_overlay_keep_the_strict_url_rules(tmp_repo):
    env, sc = make(
        tmp_repo,
        GOOD.replace("https://cms.neops.example.com", "https://cms.neops.example.com:9443")
        + "NEOPS_TRUSTED_PROXY_IPS=10.0.0.0/8,fd00::/8\n",
    )
    assert any("NEOPS_CMS_URL" in p and "NEOPS_HTTPS_PORT" in p for p in problems(env, sc, tmp_repo))


@pytest.mark.parametrize(
    "bind,ok", [("100.111.140.169", True), ("::1", True), ("[::1]", False), ("wt0", False)]
)
def test_proxy_bind_address_must_be_a_plain_ip(tmp_repo, bind, ok):
    env, sc = make(tmp_repo, UPSTREAM_TLS + f"NEOPS_PROXY_BIND_ADDRESS={bind}\n")
    assert (problems(env, sc, tmp_repo) == []) is ok


GRAFANA_ENV = METRICS_ENV.replace("compose.metrics.yaml", "compose.grafana.yaml:compose.metrics.yaml")
LOGS_ENV = METRICS_ENV.replace("compose.metrics.yaml", "compose.grafana.yaml:compose.logs.yaml")


def test_the_metrics_overlay_without_grafana_warns_and_never_fails(tmp_repo):
    """The previous release's metrics .env names no compose.grafana.yaml; check() runs before
    migration 0003 adds it, so a failure here would refuse every metrics upgrade."""
    env, sc = make(tmp_repo, METRICS_ENV)
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == [
        "compose.metrics.yaml requires compose.grafana.yaml; migration 0003 adds it to COMPOSE_FILE"
    ]


@pytest.mark.parametrize("text", [GRAFANA_ENV, LOGS_ENV, GOOD], ids=["metrics", "logs", "neither"])
def test_a_complete_overlay_list_has_no_warning(tmp_repo, text):
    env, sc = make(tmp_repo, text)
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == []


def test_logs_alone_still_needs_the_grafana_admin_password(tmp_repo):
    env, sc = make(tmp_repo, LOGS_ENV.replace("NEOPS_GRAFANA_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5fb\n", ""))
    assert any("NEOPS_GRAFANA_ADMIN_PASSWORD is required" in p for p in problems(env, sc, tmp_repo))


def test_logs_alone_validates_the_grafana_url(tmp_repo):
    env, sc = make(
        tmp_repo,
        LOGS_ENV.replace("https://grafana.neops.example.com", "https://grafana.neops.example.com/?x"),
    )
    assert any("NEOPS_GRAFANA_URL" in p for p in problems(env, sc, tmp_repo))


@pytest.mark.parametrize("value", ["30d", "2w", "365d"])
def test_log_retention_with_a_unit_is_accepted(tmp_repo, value):
    env, sc = make(tmp_repo, GOOD + f"NEOPS_LOG_RETENTION={value}\n")
    assert problems(env, sc, tmp_repo) == []


@pytest.mark.parametrize("value", ["30", "0d", "1y", "12h", "30 d", "1M"])
def test_log_retention_without_a_day_or_week_unit_fails(tmp_repo, value):
    """A bare integer means days to core and months to VictoriaLogs, so neither is guessed."""
    env, sc = make(tmp_repo, GOOD + f"NEOPS_LOG_RETENTION={value}\n")
    assert any(p.startswith("NEOPS_LOG_RETENTION") for p in problems(env, sc, tmp_repo))


@pytest.mark.parametrize(
    "extra",
    ["NEOPS_LOG_BACKEND=db\n", "NEOPS_LOG_BACKEND=loki\nNEOPS_LOG_URL=http://loki.example.com:3100\n"],
)
def test_a_log_backend_of_your_own_is_accepted(tmp_repo, extra):
    env, sc = make(tmp_repo, GOOD + extra)
    assert problems(env, sc, tmp_repo) == []


def test_an_unknown_log_backend_fails(tmp_repo):
    env, sc = make(tmp_repo, GOOD + "NEOPS_LOG_BACKEND=elastic\n")
    assert any(p.startswith("NEOPS_LOG_BACKEND=elastic") for p in problems(env, sc, tmp_repo))


def test_a_log_store_of_your_own_needs_its_url(tmp_repo):
    """The engine refuses to boot on a remote backend without a URL; say so before it starts."""
    env, sc = make(tmp_repo, GOOD + "NEOPS_LOG_BACKEND=victorialogs\n")
    assert any(p.startswith("NEOPS_LOG_URL is required") for p in problems(env, sc, tmp_repo))


def test_the_logs_overlay_brings_its_own_store_url(tmp_repo):
    env, sc = make(tmp_repo, LOGS_ENV + "NEOPS_LOG_BACKEND=victorialogs\n")
    assert problems(env, sc, tmp_repo) == []


def test_an_override_file_left_out_of_compose_file_warns(tmp_repo):
    (tmp_repo / "compose.override.yaml").write_text("services: {}\n")
    env, sc = make(tmp_repo, GOOD)
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == [
        "compose.override.yaml exists but COMPOSE_FILE does not name it, so compose ignores it: "
        "append :compose.override.yaml to COMPOSE_FILE in .env"
    ]


def test_a_listed_override_file_does_not_warn(tmp_repo):
    (tmp_repo / "compose.override.yaml").write_text("services: {}\n")
    env, sc = make(tmp_repo, GOOD.replace("tls-files.yaml\n", "tls-files.yaml:compose.override.yaml\n", 1))
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == []


LEGACY_PROFILE = "COMPOSE_PROFILES=cms-tasks\n"
LEGACY_URL = "NEOPS_LEGACY_WEB_URL=https://legacy.neops.example.com\n"


def test_the_legacy_web_client_on_its_own_hostname_passes(tmp_repo):
    env, sc = make(tmp_repo, GOOD + LEGACY_PROFILE + LEGACY_URL)
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == []


@pytest.mark.parametrize(
    ("url", "needle"),
    [
        ("https://neops.example.com", "NEOPS_LEGACY_WEB_URL shares the web client's origin and needs a path"),
        ("https://cms.neops.example.com", "NEOPS_LEGACY_WEB_URL shares its origin with NEOPS_CMS_URL"),
        ("https://cms.neops.example.com/legacy", "NEOPS_LEGACY_WEB_URL shares its origin with NEOPS_CMS_URL"),
        ("https://neops.example.com/admin", "NEOPS_LEGACY_WEB_URL path /admin is reserved"),
        ("https://neops.example.com/login", "NEOPS_LEGACY_WEB_URL path /login is reserved"),
        ("https://neops.example.com/v1.0", "NEOPS_LEGACY_WEB_URL path /v1.0 must not contain a dot"),
        ("http://legacy.neops.example.com", "NEOPS_LEGACY_WEB_URL must use https://"),
        ("https://legacy.neops.example.com:8444", "NEOPS_LEGACY_WEB_URL must use port NEOPS_HTTPS_PORT"),
        ("not a url", "NEOPS_LEGACY_WEB_URL"),
    ],
)
def test_the_legacy_web_client_needs_an_origin_or_a_path_of_its_own(tmp_repo, url, needle):
    env, sc = make(tmp_repo, GOOD + LEGACY_PROFILE + f"NEOPS_LEGACY_WEB_URL={url}\n")
    found = problems(env, sc, tmp_repo)
    assert any(needle in p for p in found), found


@pytest.mark.parametrize(
    "url",
    [
        "https://legacy.neops.example.com/legacy",
        "https://neops.example.com/legacy",
        "https://neops.example.com/neops/v1",
    ],
)
def test_the_legacy_web_client_may_have_a_path_with_hostname_per_service_routing(tmp_repo, url):
    """It serves its path itself, so unlike the stripped services it needs no shared-host mode."""
    env, sc = make(tmp_repo, GOOD + LEGACY_PROFILE + f"NEOPS_LEGACY_WEB_URL={url}\n")
    assert problems(env, sc, tmp_repo) == []


SHARED_HOST = (
    GOOD.replace("compose.traefik.yaml", "compose.traefik.yaml:compose.traefik-shared-host.yaml")
    .replace("https://cms.neops.example.com", "https://neops.example.com")
    .replace("https://engine.neops.example.com", "https://neops.example.com/engine")
    .replace("https://workflows.neops.example.com", "https://neops.example.com/workflows")
)


def test_the_legacy_web_client_shares_the_one_url_in_shared_host_mode_under_a_path(tmp_repo):
    for url in ("https://legacy.neops.example.com", "https://neops.example.com/legacy"):
        env, sc = make(tmp_repo, SHARED_HOST + LEGACY_PROFILE + f"NEOPS_LEGACY_WEB_URL={url}\n")
        assert problems(env, sc, tmp_repo) == [], url


@pytest.mark.parametrize(
    ("url", "needle"),
    [
        ("https://neops.example.com", "shares the web client's origin and needs a path"),
        ("https://neops.example.com/workflows", "NEOPS_WORKFLOWS_URL (/workflows) and NEOPS_LEGACY_WEB_URL"),
        ("https://neops.example.com/engine/legacy", "NEOPS_ENGINE_URL (/engine) and NEOPS_LEGACY_WEB_URL"),
        ("https://neops.example.com/graphql", "path /graphql is reserved"),
    ],
)
def test_the_legacy_web_path_must_not_collide_in_shared_host_mode(tmp_repo, url, needle):
    env, sc = make(tmp_repo, SHARED_HOST + LEGACY_PROFILE + f"NEOPS_LEGACY_WEB_URL={url}\n")
    found = problems(env, sc, tmp_repo)
    assert any(needle in p for p in found), found


def test_a_cms_tasks_env_without_the_legacy_url_upgrades_with_a_warning_only(tmp_repo):
    """The previous release's cms-tasks .env has no NEOPS_LEGACY_WEB_URL: check must pass."""
    env, sc = make(tmp_repo, GOOD + LEGACY_PROFILE)
    assert problems(env, sc, tmp_repo) == []
    assert any("NEOPS_LEGACY_WEB_URL" in w for w in warnings(env, sc, tmp_repo))


def test_the_legacy_url_without_the_profile_is_a_warning(tmp_repo):
    env, sc = make(tmp_repo, GOOD + LEGACY_URL)
    assert problems(env, sc, tmp_repo) == []
    assert any("no cms-tasks" in w for w in warnings(env, sc, tmp_repo))


def test_expose_mode_needs_no_legacy_url(tmp_repo):
    expose = GOOD.replace("compose.traefik.yaml:compose.tls-files.yaml", "compose.expose.yaml")
    env, sc = make(tmp_repo, expose + LEGACY_PROFILE)
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == []


@pytest.mark.parametrize("key", ["NEOPS_CMS_REPLICAS", "NEOPS_WORKER_REPLICAS", "NEOPS_CMS_WORKER_REPLICAS"])
@pytest.mark.parametrize("value", ["0", "-1", "two", "1.5"])
def test_replicas_must_be_a_whole_number_of_at_least_one(tmp_repo, key, value):
    env, sc = make(tmp_repo, GOOD + f"{key}={value}\n")
    assert f"{key} must be a whole number of at least 1" in problems(env, sc, tmp_repo)


def test_replicas_default_to_one_and_scale_behind_traefik(tmp_repo):
    env, sc = make(
        tmp_repo, GOOD + "NEOPS_CMS_REPLICAS=\nNEOPS_WORKER_REPLICAS=3\nNEOPS_CMS_WORKER_REPLICAS=4\n"
    )
    assert problems(env, sc, tmp_repo) == []
    env, sc = make(tmp_repo, GOOD + "NEOPS_CMS_REPLICAS=2\n")
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == []


def test_more_than_one_cms_needs_traefik(tmp_repo):
    expose = GOOD.replace("compose.traefik.yaml:compose.tls-files.yaml", "compose.expose.yaml")
    env, sc = make(tmp_repo, expose + "NEOPS_CMS_REPLICAS=2\n")
    assert any(
        "NEOPS_CMS_REPLICAS above 1 needs compose.traefik.yaml" in p for p in problems(env, sc, tmp_repo)
    )
    env, sc = make(tmp_repo, expose + "NEOPS_WORKER_REPLICAS=2\nNEOPS_CMS_WORKER_REPLICAS=2\n")
    assert problems(env, sc, tmp_repo) == []


def test_three_cms_replicas_warn_about_postgres_connections(tmp_repo):
    env, sc = make(tmp_repo, GOOD + "NEOPS_CMS_REPLICAS=3\n")
    assert problems(env, sc, tmp_repo) == []
    assert any("too many clients" in w for w in warnings(env, sc, tmp_repo))


@pytest.mark.parametrize("value", ["0", "-1", "lots", "1e4"])
def test_fields_limit_must_be_a_whole_number(tmp_repo, value):
    env, sc = make(tmp_repo, GOOD + f"ELASTICSEARCH_DSL_INDEX_FIELDS_LIMIT={value}\n")
    assert any("ELASTICSEARCH_DSL_INDEX_FIELDS_LIMIT must be" in p for p in problems(env, sc, tmp_repo))


@pytest.mark.parametrize("value", ["", "10000", "30000"])
def test_fields_limit_defaults_and_accepts_a_count(tmp_repo, value):
    env, sc = make(tmp_repo, GOOD + f"ELASTICSEARCH_DSL_INDEX_FIELDS_LIMIT={value}\n")
    assert problems(env, sc, tmp_repo) == []


@pytest.mark.parametrize("value", ["Flase", "maybe", "2"])
def test_sync_without_schema_must_be_a_boolean(tmp_repo, value):
    env, sc = make(tmp_repo, GOOD + f"NEOPS_ELASTIC_SYNC_WITHOUT_SCHEMA={value}\n")
    assert any("NEOPS_ELASTIC_SYNC_WITHOUT_SCHEMA must be" in p for p in problems(env, sc, tmp_repo))


@pytest.mark.parametrize("value", ["", "True", "False", "false", "0", "yes"])
def test_sync_without_schema_accepts_booleans(tmp_repo, value):
    env, sc = make(tmp_repo, GOOD + f"NEOPS_ELASTIC_SYNC_WITHOUT_SCHEMA={value}\n")
    assert problems(env, sc, tmp_repo) == []


@pytest.mark.parametrize("value", ["yes", "on", "ture", "tRUE"])
def test_dashboard_edit_refuses_a_spelling_the_web_client_reads_as_off(tmp_repo, value):
    env, sc = make(tmp_repo, GOOD + f"NEOPS_WEB_DASHBOARD_EDIT={value}\n")
    assert any("NEOPS_WEB_DASHBOARD_EDIT must be" in p for p in problems(env, sc, tmp_repo))


@pytest.mark.parametrize("value", ["", "true", "True", "TRUE", "1", "false", "0"])
def test_dashboard_edit_accepts_the_spellings_of_the_web_client(tmp_repo, value):
    env, sc = make(tmp_repo, GOOD + f"NEOPS_WEB_DASHBOARD_EDIT={value}\n")
    assert problems(env, sc, tmp_repo) == []


@pytest.mark.parametrize(("value", "ok"), [("true", True), ("false", True), ("True", False), ("1", False)])
def test_disable_map_accepts_only_what_the_legacy_web_client_compares_with(tmp_repo, value, ok):
    env, sc = make(tmp_repo, GOOD + f"NEOPS_LEGACY_WEB_DISABLE_MAP={value}\n")
    assert (problems(env, sc, tmp_repo) == []) is ok


def alt_hosts(alts: str) -> str:
    """The shared-host .env with the monitor under a path, plus alternative hostnames."""
    return (
        UPSTREAM_TLS.replace(
            "shared-host.yaml", "shared-host.yaml:compose.web-alt.yaml:compose.tls-files.yaml"
        )
        .replace("NEOPS_HTTP_PORT=8080\n", "NEOPS_TLS_SELF_SIGNED=true\n")
        .replace("NEOPS_TRUSTED_PROXY_IPS=100.111.0.0/16\n", alts and f"NEOPS_WEB_ALT_URLS={alts}\n")
    )


ORG, NET = "https://neops.example.org", "https://neops.example.net"


@pytest.mark.parametrize("alts", [ORG, f"{ORG},{NET}", f" {ORG}/ , {NET},"])
def test_any_number_of_alternative_hostnames_is_accepted(tmp_repo, alts):
    env, sc = make(tmp_repo, alt_hosts(alts))
    assert problems(env, sc, tmp_repo) == []
    assert warnings(env, sc, tmp_repo) == []


@pytest.mark.parametrize(
    "alts, message",
    [
        ("", "NEOPS_WEB_ALT_URLS is required"),
        (f"{ORG},neops.example.net", "NEOPS_WEB_ALT_URLS #2: "),
        (f"{ORG},{NET}/neops", "NEOPS_WEB_ALT_URLS #2 must not have a path"),
        ("https://neops.example.com", "NEOPS_WEB_ALT_URLS #1 must use another hostname than NEOPS_WEB_URL"),
        (f"{ORG},{ORG}", "NEOPS_WEB_ALT_URLS #2 must use another hostname than NEOPS_WEB_ALT_URLS #1"),
        ("http://neops.example.org", "NEOPS_WEB_ALT_URLS #1 must use https://"),
        (f"{ORG}:8444", "NEOPS_WEB_ALT_URLS #1 must use port NEOPS_HTTPS_PORT"),
    ],
)
def test_alternative_hostnames_that_cannot_work_are_refused(tmp_repo, alts, message):
    env, sc = make(tmp_repo, alt_hosts(alts))
    assert any(message in p for p in problems(env, sc, tmp_repo)), problems(env, sc, tmp_repo)


def test_alternative_hostnames_need_paths_they_can_repeat(tmp_repo):
    text = alt_hosts(ORG).replace("https://neops.example.com/engine", "https://engine.neops.example.com")
    env, sc = make(tmp_repo, text)
    assert any("NEOPS_ENGINE_URL must be a path of NEOPS_WEB_URL" in p for p in problems(env, sc, tmp_repo))


def test_grafana_does_not_live_on_an_alternative_hostname(tmp_repo):
    text = alt_hosts(ORG).replace("compose.tls-files.yaml", "compose.tls-files.yaml:compose.grafana.yaml")
    text += f"NEOPS_GRAFANA_ADMIN_PASSWORD=a1b2c3d4e5f6a1b2c3d4e5f9\nNEOPS_GRAFANA_URL={ORG}/grafana\n"
    env, sc = make(tmp_repo, text)
    assert problems(env, sc, tmp_repo) == [
        "NEOPS_WEB_ALT_URLS #1 must use another hostname than NEOPS_GRAFANA_URL"
    ]


def test_the_alternative_hostname_overlay_names_what_it_needs(tmp_repo):
    text = alt_hosts(ORG)
    env, sc = make(tmp_repo, text.replace("compose.traefik-shared-host.yaml:", ""))
    assert any("compose.web-alt.yaml requires" in p for p in problems(env, sc, tmp_repo))
    env, sc = make(
        tmp_repo, text.replace("compose.web-alt.yaml", "compose.web-alt.yaml:compose.keycloak.yaml")
    )
    assert any("compose.web-alt.yaml does not work with" in p for p in problems(env, sc, tmp_repo))


def test_alternative_hostnames_without_their_overlay_warn(tmp_repo):
    env, sc = make(tmp_repo, alt_hosts(ORG).replace("compose.web-alt.yaml:", ""))
    assert problems(env, sc, tmp_repo) == []
    assert any("NEOPS_WEB_ALT_URLS is set" in w for w in warnings(env, sc, tmp_repo))


@pytest.mark.parametrize(
    "backend, warned", [("db", True), ("loki", True), ("victorialogs", False), ("", False)]
)
def test_a_log_backend_the_logs_overlay_overrides_warns(tmp_repo, backend, warned):
    text = GOOD.replace("compose.yaml", "compose.yaml:compose.grafana.yaml:compose.logs.yaml", 1)
    env, sc = make(tmp_repo, f"{text}NEOPS_LOG_BACKEND={backend}\n")
    assert sc.logs
    assert any("has no effect with compose.logs.yaml" in w for w in warnings(env, sc, tmp_repo)) is warned
