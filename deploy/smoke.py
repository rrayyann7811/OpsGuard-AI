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
from http.cookiejar import CookieJar
from urllib.request import build_opener, HTTPCookieProcessor
from urllib.error import HTTPError

origin = os.getenv("SMOKE_ORIGIN", "https://localhost")
browser = build_opener(HTTPCookieProcessor(CookieJar()))
url = origin + "/api/incidents/" + uid
try:
    browser.open(url, timeout=10)
except HTTPError as exc:
    assert exc.code == 401
else:
    raise AssertionError("Anonymous incident read")


def action(name, body, token):
    req = Request(
        origin + "/api/auth/" + name,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "X-CSRF-Token": token,
            "X-Forwarded-For": "192.0.2.99",
        },
    )
    with browser.open(req, timeout=10) as response:
        return json.load(response)


session = action(
    "login",
    dict(email="smoke@example.org", password=os.environ["SMOKE_PASSWORD"]),
    "login",
)
with browser.open(url, timeout=10) as response:
    incident = json.load(response)["incident"]
    assert incident["id"] == uid and incident["error_type"] == "ComposeProbe"
action("logout", {}, session["csrf"])
print("Verified stored incident", uid)
