"""Turn Loghub real-world log samples into OpsGuard v1 incident events.

Every adaptation the OpsGuard schema forces on real data is recorded in ADAPTATIONS,
so the report can say exactly which fields had to be invented.
"""
import csv
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

LEVEL_MAP = {  # raw level -> OpsGuard severity (None = not an incident)
    "ERROR": "error", "FATAL": "error", "SEVERE": "error", "FAILURE": "error", "E": "error", "error": "error",
    "WARN": "warning", "WARNING": "warning", "W": "warning",
}
# OpsGuard only accepts three hard-coded service names, so each real system is mapped onto one.
SERVICE_FOR = {
    "Apache": "user-service", "HDFS": "user-service", "OpenStack": "user-service",
    "Android": "order-service", "Hadoop": "order-service",
    "BGL": "payment-service", "Zookeeper": "payment-service",
}
ADAPTATIONS = {
    "service_name": "Real system name not allowed (enum of 3 demo services); mapped onto one of them",
    "http_status": "Infrastructure logs have no HTTP status; 500 invented for every event",
    "request_id": "No request id in the logs; random UUID invented",
    "endpoint": "No route in the logs; '/<system>' invented",
    "duration_ms": "No duration in the logs; 0 invented",
    "error_type": "No exception type in most logs; logger component used instead",
    "stack_trace": "No stack traces in these logs; null",
}


def parse_ts(system, row):
    try:
        if system == "BGL":
            return datetime.fromtimestamp(int(row["Timestamp"]), timezone.utc)
        if system == "HDFS":
            return datetime.strptime(row["Date"].zfill(6) + row["Time"].zfill(6), "%y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        if system in ("Hadoop", "Zookeeper"):
            return datetime.strptime(row["Date"] + " " + row["Time"].split(",")[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        if system == "OpenStack":
            return datetime.strptime(row["Date"] + " " + row["Time"].split(".")[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        if system == "Android":
            return datetime.strptime("2017-" + row["Date"] + " " + row["Time"].split(".")[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        if system == "Apache":
            return datetime.strptime(row["Time"], "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return None
    return None


def rows(root, system):
    path = Path(root) / system / f"{system}_2k.log_structured.csv"
    with open(path, encoding="utf-8", errors="replace", newline="") as handle:
        yield from csv.DictReader(handle)


def build(root, systems=None, all_lines=False):
    """Return a list of dicts: {'event': <OpsGuard payload>, 'label', 'system', 'source_ts', 'level'}."""
    systems = systems or list(SERVICE_FOR)
    out = []
    for system in systems:
        service = SERVICE_FOR.get(system, "user-service")
        for row in rows(root, system):
            level = row.get("Level", "")
            severity = LEVEL_MAP.get(level)
            if severity is None:
                if not all_lines:
                    continue
                severity = "warning"
            component = (row.get("Component") or system).strip() or system
            # ZooKeeper prefixes logger names with numeric connection or worker IDs.
            component = re.sub(r"^(?:[0-9]+:)+", "", component) or system
            event = {
                "event_id": str(uuid.uuid4()),
                "service_name": service,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "severity": severity,
                "error_type": component,
                "error_message": row["Content"],
                "stack_trace": None,
                "http_status": 500,
                "request_id": str(uuid.uuid4()),
                "endpoint": "/" + system.lower(),
                "duration_ms": 0,
            }
            out.append({"event": event, "label": f"{system}:{row['EventId']}", "system": system,
                        "source_ts": parse_ts(system, row), "level": level})
    return out


def build_all_lines(root):
    """Stress set: every line of all 16 Loghub samples (32k events)."""
    systems = sorted(p.name for p in Path(root).iterdir() if (p / f"{p.name}_2k.log_structured.csv").exists())
    return build(root, systems, all_lines=True)
