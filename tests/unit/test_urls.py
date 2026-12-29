import pytest

from neops_compose.env import Env
from neops_compose.scenario import Scenario
from neops_compose.urls import BadUrl, PublicUrl, directory, format_directory
from tests.unit.conftest import REPO


def test_parse_https_default_port():
    u = PublicUrl.parse("https://cms.neops.example.com")
    assert (u.scheme, u.host, u.port, u.path) == ("https", "cms.neops.example.com", 443, "")
    assert u.origin == "https://cms.neops.example.com"
    assert str(u) == "https://cms.neops.example.com"
    assert u.is_default_port


def test_parse_with_port_and_path_normalises_trailing_slash():
    u = PublicUrl.parse("http://neops.example.com:8880/engine/")
    assert (u.port, u.path) == (8880, "/engine")
    assert u.origin == "http://neops.example.com:8880"
    assert str(u) == "http://neops.example.com:8880/engine"
    assert not u.is_default_port


@pytest.mark.parametrize(
    "raw",
    [
        "neops.example.com",  # no scheme
        "ftp://neops.example.com",  # bad scheme
        "https://user:pw@neops.example.com",  # userinfo
        "https://neops.example.com/?x=1",  # query
        "https://neops.example.com/#f",  # fragment
        "https://neops example.com",  # space
        'https://neops.example.com/a"b',  # quote (breaks the web client's injected JS)
        "https://",  # no host
    ],
)
def test_parse_rejects(raw):
    with pytest.raises(BadUrl):
        PublicUrl.parse(raw)


def test_same_origin():
    a = PublicUrl.parse("https://neops.example.com")
    b = PublicUrl.parse("https://neops.example.com/engine")
    c = PublicUrl.parse("https://neops.example.com:8443")
    assert a.same_origin(b) and not a.same_origin(c)


def test_parse_rejects_port_zero():
    with pytest.raises(BadUrl):
        PublicUrl.parse("https://x.example.com:0")


@pytest.mark.parametrize(
    "raw",
    [
        "https://neops.example.com\t/a",
        "https://neops.example.com\r",
        "https://neops.example.com\n",
    ],
)
def test_parse_rejects_control_characters(raw):
    with pytest.raises(BadUrl):
        PublicUrl.parse(raw)


def listed(tmp_path, example: str, extra: str = "") -> dict[str, str]:
    target = tmp_path / ".env"
    target.write_text((REPO / "examples" / example).read_text() + "\n" + extra)
    env = Env(target)
    return dict(directory(env, Scenario.from_env(env)))


def test_the_directory_lists_every_alternative_hostname_and_the_central_urls_once(tmp_path):
    assert listed(tmp_path, "traefik-alt-hostnames.env") == {
        "web client": "https://neops.example.com/",
        "workflows": "https://neops.example.com/workflows/",
        "cms admin": "https://neops.example.com/admin/",
        "cms graphql": "https://neops.example.com/graphql",
        "engine": "https://neops.example.com/engine",
        "grafana": "https://neops.example.com/grafana/",
        "web client (neops.example.org)": "https://neops.example.org/",
        "workflows (neops.example.org)": "https://neops.example.org/workflows/",
        "web client (neops.example.net)": "https://neops.example.net/",
        "workflows (neops.example.net)": "https://neops.example.net/workflows/",
    }


def test_the_directory_names_the_legacy_web_client_only_while_it_runs(tmp_path):
    legacy = "NEOPS_LEGACY_WEB_URL=https://neops.example.com/legacy\n"
    assert "legacy web client" not in listed(tmp_path, "traefik-alt-hostnames.env", legacy)
    running = listed(tmp_path, "traefik-alt-hostnames.env", legacy + "COMPOSE_PROFILES=cms-tasks\n")
    assert running["legacy web client"] == "https://neops.example.com/legacy/"


def test_the_directory_gives_an_unrouted_grafana_its_local_port(tmp_path):
    assert listed(tmp_path, "local.env")["grafana"].startswith("http://localhost:3000/ ")


def test_the_directory_is_printed_in_aligned_columns():
    assert format_directory([("a", "x"), ("long", "y")]) == "a     x\nlong  y"
