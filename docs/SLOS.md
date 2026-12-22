# Service objectives and outages

On a full deployment, register a service first. From backend run

```sh
python -m app.services_cli slo set payment-service --availability 99.9 --latency-ms 500 --latency-target 99
```

Admins can also use **Overview → Error budgets → Edit SLO** or
`PUT /api/slos/{name}` with the session CSRF header and
`{"availability":99.9,"latency_ms":500,"latency_target":99}`.
Both writes record actor, service and action `slo.set`. Targets are percentages
strictly between 0 and 100. The p95 threshold must be positive.

Viewers can read `GET /api/slos`. Each registered service has targets or
null. Configured services have availability and latency signals. Each
reports percentage remaining over available data in the last seven days
(negative means overspent) and a rates array in the response's windows order.
Changing targets reinterprets retained data. Missing samples are null.
Availability counts all requests except 5xx as successes. Latency weights
each nonempty complete ten-second window equally and requires p95 strictly
below the threshold. Missing counts or percentiles exclude that observation
from the corresponding signal.

Every 30 seconds the backend evaluates each objective. Burn is observed
bad fraction divided by allowed bad fraction. Configure
`SLO_WINDOWS=[3600,300,21600,1800]` in seconds. Both rates in the first
pair must exceed 14.4 or both in the second must exceed 6. Each window
requires the service minimum or `SLO_MIN_REQUESTS` (default 100).
Set a positive integer with `--min-requests`, the editor or the PUT field
`min_requests`. Omitting it preserves the override. Send null to restore
the global minimum. Partial history qualifies once
traffic suffices. An episode stays firing while either eligible pair exceeds
80% of its opening threshold. When neither does, including when traffic
ages out, a recovery timer starts. The episode resolves after
`SLO_RESOLVE_HOLD_SECONDS` (default 300, zero for immediate resolution)
at the next evaluation. A renewed burn above the hysteresis threshold
resets the timer. Recovery start times persist across restarts. The next evaluation resumes persisted
episodes after restart. There is no backfill of pages during downtime.

Viewers can read `GET /api/outages` or open **Overview → Outages**.
Incident detail includes nullable `outage_id`. Members are ordered by UTC
start and show the latest status. An outage opens only when a service
has a firing burn alert and a directly connected service has an incident
or another firing alert. Either direction of `depends_on` qualifies.
Services without SLOs can join an outage but cannot start one. Admins
can follow **Set SLOs** on the outages page to configure targets.

Incidents can precede the alert. Until the group qualifies they keep a
null outage ID and produce no outage notifications. An unassigned alert
that has resolved by the grouping tick cannot open an outage, even if
a neighbour arrives within the original window. Alert notifications
continue independently. After opening, the outage can acquire affected
neighbours while open, even if the alert clears. Closed outages cannot
acquire new members.

Every 30 seconds, only unassigned starts in the last
`OUTAGE_WINDOW_SECONDS` (default 120, inclusive) qualify for grouping and
incident scoring. Each additional service must directly neighbour an
affected service in the outage. In A → B → C, A and C stay separate until
B is affected too. The entire span from earliest to latest start must fit
the window. Assigned members continue to propagate status after it expires.
Existing outage history is retained. The first available incident prediction
at assignment supplies the probable origin. Without one, prefer the first
affected dependency, then the earliest member. An outage closes when
all members resolve.

Viewers can poll `GET /api/slos/status` for `open_alerts` and `open_outages`
counts. The application and Compose default to `SLO_OUTAGE_ALERTS_ONLY=false`.
Only the [isolated trial](../deploy/otel-demo/README.md) opts in. With this
switch enabled, resolving all linked alerts closes the outage even when
a linked incident remains open. The incident itself stays open.

Each open, update or resolve appends a snapshot in `notifications_outbox`
in the same transaction. Columns include sequential id, UTC created, kind
(alert or outage), entity_id, action, JSON payload with state, and nullable
sent_at. No external delivery runs. Alert rates change independently of
outage membership and status.
