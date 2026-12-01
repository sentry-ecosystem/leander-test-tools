"""Breach an error-count monitor on the Lumon project so a Seer automation opens an investigation.

Run from a Sentry checkout with its venv, after generate_incidents.py has sent events:

    cd ../sentry && .venv/bin/python ../leander-test-tools/lumon-terminal/scripts/trigger_investigation.py

Reuses Sentry's bin/seer/trigger-metric-breach, which creates and scopes the automation, breaches
the monitor and waits for the run, but seeds the monitor here instead of from Seer's evals.
"""

import argparse
import sys
import time
from datetime import UTC, datetime
from importlib.machinery import SourceFileLoader
from pathlib import Path

# Loading the script also runs Sentry's configure().
breach = SourceFileLoader(
    "trigger_metric_breach", str(Path.cwd() / "bin" / "seer" / "trigger-metric-breach")
).load_module()

import requests  # noqa: E402

from sentry import options  # noqa: E402
from sentry.models.apitoken import ApiToken  # noqa: E402
from sentry.models.organization import Organization  # noqa: E402
from sentry.models.organizationmember import OrganizationMember  # noqa: E402
from sentry.users.models.user import User  # noqa: E402

THRESHOLD = 10
TIME_WINDOW_SECONDS = 3600
INGEST_WAIT_SECONDS = 60


class LumonBreachTrigger(breach.MetricBreachTrigger):
    def __init__(self, *, project: str, environment: str, **kwargs):
        super().__init__(**kwargs)
        object.__setattr__(self, "project", project)
        object.__setattr__(self, "environment", environment)

    def _seed(self):
        # A new monitor each run, since an already-open breach starts no new automation run.
        token = ApiToken.objects.create(
            user_id=self.user.id, scope_list=list(breach.SEED_TOKEN_SCOPES)
        )
        try:
            response = requests.post(
                f"{options.get('system.url-prefix')}/api/0/organizations/"
                f"{self.organization.slug}/projects/{self.project}/detectors/",
                headers={"Authorization": f"Bearer {token.token}"},
                json={
                    "name": f"Lumon terminal errors {datetime.now(UTC):%Y-%m-%d %H:%M:%S}",
                    "type": "metric_issue",
                    "dataSources": [
                        {
                            "queryType": 0,
                            "dataset": "events",
                            "query": "",
                            "aggregate": "count()",
                            "timeWindow": TIME_WINDOW_SECONDS,
                            "environment": self.environment,
                            "eventTypes": ["error"],
                        }
                    ],
                    "conditionGroup": {
                        "logicType": "any",
                        "conditions": [
                            {"type": "gt", "comparison": THRESHOLD, "conditionResult": 75},
                            {"type": "lte", "comparison": THRESHOLD, "conditionResult": 0},
                        ],
                    },
                    "config": {"detectionType": "static"},
                },
                timeout=30,
            )
        finally:
            token.delete()
        if not response.ok:
            sys.exit(f"> Creating the monitor failed ({response.status_code}): {response.text}")
        return breach.SeededBreach(
            detector_id=int(response.json()["id"]), open_period_start=datetime.now(UTC)
        )

    def _monitor_value(self, monitor, subscription, end):
        # Events from generate_incidents.py take a few seconds to reach Snuba.
        deadline = time.monotonic() + INGEST_WAIT_SECONDS
        while True:
            value = super()._monitor_value(monitor, subscription, datetime.now(UTC))
            if value > THRESHOLD or time.monotonic() >= deadline:
                break
            self._write(f"> {value} errors so far, waiting for more than {THRESHOLD}...")
            time.sleep(5)
        if value <= THRESHOLD:
            sys.exit(f"> Only {value} errors in the last hour. Run generate_incidents.py first.")
        return value


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--org", default="lumon-industries")
    parser.add_argument("--project", default="terminal")
    parser.add_argument("--environment", default="development")
    args = parser.parse_args()

    organization = Organization.objects.get(slug=args.org)
    owner = (
        OrganizationMember.objects.filter(
            organization=organization, role="owner", user_id__isnull=False
        )
        .order_by("id")
        .first()
    )
    if owner is None:
        sys.exit(f"> {args.org} has no owner to act as.")
    LumonBreachTrigger(
        organization=organization,
        scenario="lumon-terminal",
        seer_path=Path.cwd(),
        user=User.objects.get(id=owner.user_id),
        project=args.project,
        environment=args.environment,
    ).run()
