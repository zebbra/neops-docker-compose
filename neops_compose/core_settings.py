"""Core settings an operator may put in .env that no compose file names.

render.py writes the ones that are set to generated/cms.env. One that is unset is left out rather
than written empty, so core applies its own default and no copy of that default lives here.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from neops_compose.env import Env

# What django-environ's env.bool knows. It reads every other spelling as False, so a typo would
# silently switch a setting off.
BOOL_SPELLINGS = frozenset({"true", "on", "ok", "y", "yes", "1", "false", "off", "no", "n", "0"})
ENTITY_TYPES = ("device", "interface", "device_group", "client", "common")
_LIMITS_RE = re.compile(rf"(?:{'|'.join(ENTITY_TYPES)})=[0-9]+")
_RATE_RE = re.compile(r"[0-9]+/[0-9]*[smhd]")

# Each returns what the value must be, or "" when core accepts it.
Rule = Callable[[str], str]


def _text(_: str) -> str:
    return ""


def _bool(raw: str) -> str:
    return "" if raw.lower() in BOOL_SPELLINGS else "True or False"


def _count(raw: str) -> str:
    return "" if re.fullmatch(r"[0-9]+", raw) and int(raw) >= 1 else "a whole number of at least 1"


def _limits(raw: str) -> str:
    if all(_LIMITS_RE.fullmatch(entry) for entry in raw.split(",")):
        return ""
    return f"TYPE=COUNT pairs without spaces, such as device=50,common=10; types: {', '.join(ENTITY_TYPES)}"


def _rate(raw: str) -> str:
    return "" if _RATE_RE.fullmatch(raw) else "COUNT/PERIOD, such as 5/m (s, m, h or d)"


def _one_of(*choices: str) -> Rule:
    return lambda raw: "" if raw in choices else f"one of {', '.join(choices)}"


CORE_SETTINGS: dict[str, Rule] = {
    # Cleanup and retention. The switches missing here (FACT_CLEANUP_ENABLED,
    # NEOPS_EXECUTION_CLEANUP_ENABLED, NEOPS_LOG_RETENTION_ENABLED, NEOPS_LOG_RETENTION) are in
    # compose.yaml.
    "FACT_CLEANUP_INTERVAL_MINUTES": _count,
    "FACT_RETENTION_MAX_ENTRIES": _limits,
    "NEOPS_FACT_PURGE_ENABLED": _bool,
    "CHECK_CLEANUP_ENABLED": _bool,
    "CHECK_CLEANUP_INTERVAL_MINUTES": _count,
    "CHECK_RETENTION_MAX_ENTRIES": _limits,
    "NEOPS_LOG_RETENTION_INTERVAL_MINUTES": _count,
    "NEOPS_LOG_RETENTION_BATCH_SIZE": _count,
    "NEOPS_EXECUTION_CLEANUP_INTERVAL_MINUTES": _count,
    "NEOPS_EXECUTION_CLEANUP_AUTO_FIX": _bool,
    "NEOPS_EXECUTION_CLEANUP_INCLUDE_REDELIVERED": _bool,
    "NEOPS_EXECUTION_CLEANUP_VERBOSE": _bool,
    # Tasks and API
    "NEOPS_TASK_LOG_LEVEL": _one_of("DEBUG", "INFO"),
    "NEOPS_TASK_PARALLEL": _bool,
    "NEOPS_TASK_PARALLEL_NUM_WORKER": _count,
    "NEOPS_LOCK_MAX_QUERY_RESULTS": _count,
    "NEOPS_LIMIT_PAGE_SIZE": _bool,
    # Sessions and logins
    "NEOPS_JWT_ACCESS_LIFETIME_MINUTES": _count,
    "NEOPS_JWT_REFRESH_LIFETIME_DAYS": _count,
    "NEOPS_LOCAL_LOGIN_RATE_LIMIT": _rate,
    "NEOPS_REFRESH_RATE_LIMIT": _rate,
    "NEOPS_LOGOUT_RATE_LIMIT": _rate,
    # General
    "DJANGO_TIME_ZONE": _text,
    "DJANGO_LOG_LEVEL": _one_of("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
    "EMAIL_USE_TLS": _bool,
    "NETBOX_HOST": _text,
    "NETBOX_API_KEY": _text,
}

CLEANUP_SWITCHES = (
    "FACT_CLEANUP_ENABLED",
    "CHECK_CLEANUP_ENABLED",
    "NEOPS_EXECUTION_CLEANUP_ENABLED",
    "NEOPS_LOG_RETENTION_ENABLED",
)


def problems(env: Env) -> list[str]:
    out = []
    for key, rule in CORE_SETTINGS.items():
        expected = rule(env.get(key)) if env.is_set(key) else ""
        if expected:
            out.append(f"{key} must be {expected}")
    return out


def cleanup_warnings(env: Env, cms_tasks: bool) -> list[str]:
    on = [key for key in CLEANUP_SWITCHES if env.flag(key)]
    if cms_tasks or not on:
        return []
    return [
        f"{', '.join(on)}: nothing runs this cleanup without cms-beat and cms-worker, "
        "add COMPOSE_PROFILES=cms-tasks"
    ]
