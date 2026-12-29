"""Remove the NEOPS_LOG_BACKEND=db that migration 0003 wrote beside compose.logs.yaml.

The overlay sets victorialogs itself and wins, so the key had no effect there and only misread as
"logs go to the database". Without the overlay the key is the operator's choice and stays.
"""

DESCRIPTION = "remove the ineffective NEOPS_LOG_BACKEND=db beside compose.logs.yaml"
IDEMPOTENT = True

LOG_BACKEND = "NEOPS_LOG_BACKEND"


def apply(ctx) -> None:
    from neops_compose.scenario import Scenario

    if Scenario.from_env(ctx.env).logs and ctx.env.get(LOG_BACKEND) == "db":
        ctx.env.unset(LOG_BACKEND)
        ctx.log(f"{LOG_BACKEND}=db removed: compose.logs.yaml sends the logs to VictoriaLogs")
