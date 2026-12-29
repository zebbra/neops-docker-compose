import pytest

from neops_compose.core_settings import CORE_SETTINGS, cleanup_warnings, problems
from neops_compose.env import Env


def dotenv(tmp_path, text: str) -> Env:
    (tmp_path / ".env").write_text(text)
    return Env(tmp_path / ".env")


def test_unset_and_empty_settings_are_left_to_core(tmp_path):
    assert problems(dotenv(tmp_path, "".join(f"{key}=\n" for key in CORE_SETTINGS))) == []


@pytest.mark.parametrize(
    "line",
    [
        "CHECK_CLEANUP_ENABLED=True",
        "CHECK_CLEANUP_ENABLED=off",
        "FACT_CLEANUP_INTERVAL_MINUTES=60",
        "FACT_RETENTION_MAX_ENTRIES=device=50",
        "CHECK_RETENTION_MAX_ENTRIES=device=50,interface=5,device_group=5,client=0,common=10",
        "NEOPS_TASK_LOG_LEVEL=DEBUG",
        "NEOPS_LOCAL_LOGIN_RATE_LIMIT=10/m",
        "NEOPS_LOCAL_LOGIN_RATE_LIMIT=10/5m",
        "DJANGO_TIME_ZONE=Europe/Zurich",
    ],
)
def test_accepted(tmp_path, line):
    assert problems(dotenv(tmp_path, line + "\n")) == []


@pytest.mark.parametrize(
    "line",
    [
        "CHECK_CLEANUP_ENABLED=ture",
        "FACT_CLEANUP_INTERVAL_MINUTES=0",
        "FACT_CLEANUP_INTERVAL_MINUTES=1h",
        "FACT_RETENTION_MAX_ENTRIES=20",
        "FACT_RETENTION_MAX_ENTRIES=devices=20",
        "CHECK_RETENTION_MAX_ENTRIES=device=50, common=10",
        "CHECK_RETENTION_MAX_ENTRIES=device=-1",
        "NEOPS_TASK_LOG_LEVEL=WARNING",
        "DJANGO_LOG_LEVEL=info",
        "NEOPS_REFRESH_RATE_LIMIT=30",
    ],
)
def test_refused_before_it_reaches_core(tmp_path, line):
    (problem,) = problems(dotenv(tmp_path, line + "\n"))
    assert problem.startswith(line.split("=")[0] + " must be ")


def test_a_cleanup_without_the_celery_worker_warns(tmp_path):
    env = dotenv(tmp_path, "FACT_CLEANUP_ENABLED=True\nCHECK_CLEANUP_ENABLED=False\n")
    (warning,) = cleanup_warnings(env, cms_tasks=False)
    assert "FACT_CLEANUP_ENABLED" in warning and "CHECK_CLEANUP_ENABLED" not in warning
    assert cleanup_warnings(env, cms_tasks=True) == []
