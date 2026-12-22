"""Verify an authenticated v1 write through the frontend and its durable API read."""

from datetime import datetime, timezone
import json, os
from urllib.request import Request, urlopen
from uuid import uuid4

event = dict(
    event_id=str(uuid4()),
    service_name="order-service",
    timestamp=datetime.now(timezone.utc).isoformat(),
    severity="error",
    error_type="ComposeProbe",
    error_message="Smoke verification",
    stack_trace=None,
    http_status=503,
    request_id=str(uuid4()),
    endpoint="/orders",
    duration_ms=5,
)
request = Request(
    "http://127.0.0.1:3000/api/incidents/events?wait=true",
    data=json.dumps(event).encode(),
    headers={
        "Authorization": "Bearer " + os.environ["INCIDENT_WEBHOOK_TOKEN"],
        "Content-Type": "application/json",
    },
)
with urlopen(request, timeout=15) as response:
    uid = json.load(response)["incident"]["id"]
with urlopen("http://127.0.0.1:8000/api/incidents/" + uid, timeout=10) as response:
    incident = json.load(response)["incident"]
    assert incident["id"] == uid and incident["error_type"] == "ComposeProbe"
print("Verified stored incident", uid)
