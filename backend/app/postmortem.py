"""Deterministic draft. All operator and event text stays in literal blocks."""

from collections import Counter
from sqlalchemy import select
from app.feedback import iso, snapshot, window_query
from app.investigation_models import Investigation, InvestigationEvent
from app.models import InvestigationFeedback
from app.redaction import redact, redaction_key
from app.root_cause import candidate_services


def draft(db, row, settings):
    f = db.get(InvestigationFeedback, row.id)
    changes = f.suspects if f else snapshot(db, row, settings)[1]
    counts = Counter()
    for event, service in db.execute(
        window_query(row, f.candidates if f else candidate_services(db, row))
    ).yield_per(500):
        counts[
            service, event.evidence.get("endpoint") or "(no endpoint)"
        ] += event.evidence.get("count", 1)
    lines = [f"# Incident {row.id} — postmortem draft", ""]
    key = redaction_key(settings)

    def block(text):
        lines.extend("    " + line for line in redact(text, key=key).splitlines())
        lines.append("")

    block(row.title)
    lines.extend(
        [
            "## Timeline",
            "",
            f"- First seen {iso(row.first_seen)}",
            f"- Last seen {iso(row.last_seen)}",
            f"- Incident occurrences {row.occurrence_count}",
        ]
    )
    if f:
        lines.append(f"- Resolved {iso(f.resolved_at)}")
    lines.extend(["", "### Suspect changes", ""])
    if not changes:
        lines.extend(["No suspect changes.", ""])
    for c in changes:
        confirmed = " (confirmed)" if f and f.change_id == c["id"] else ""
        block(
            f"{c['timestamp']}  {c['service']}  {c['kind']} {c['version']}  {c['label']}{confirmed}"
        )
    lines.extend(["### Investigation steps", ""])
    steps = db.scalars(
        select(InvestigationEvent)
        .join(Investigation)
        .where(Investigation.incident_id == row.id)
        .order_by(InvestigationEvent.timestamp, InvestigationEvent.id)
    ).all()
    if not steps:
        lines.extend(["No recorded investigation steps.", ""])
    for step in steps:
        block(f"{iso(step.timestamp)}  {step.status}  {step.message}")
    lines.extend(
        [
            "## Impact",
            "",
            f"{sum(counts.values())} observed error and warning occurrences across candidate services in the incident window.",
            "These counts include concurrent incidents. User impact requires confirmation.",
            "",
        ]
    )
    for (service, endpoint), n in sorted(counts.items()):
        block(f"{service}  {endpoint}  {n}")
    lines.extend(["## Confirmed root cause", ""])
    if f:
        block(
            f"{f.root_cause_service} ({f.category})\nSuspect change caused incident: {f.change_cause}"
        )
    else:
        lines.extend(["Awaiting confirmation.", ""])
    lines.extend(["## Resolution", ""])
    block(f.resolution if f else "Awaiting resolution details.")
    if f and f.notes:
        lines.extend(["### Notes", ""])
        block(f.notes)
    lines.extend(["## Action items", ""])
    if f and f.action_items:
        for index, item in enumerate(f.action_items, 1):
            block(f"{index}. {item}")
    else:
        lines.append("- [ ] Assign owners and due dates for follow-up work.")
    return "\n".join(lines).rstrip() + "\n"
