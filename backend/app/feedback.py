"""Confirmed resolutions and the derived search and training artifacts."""

import json
import logging
from collections import Counter, defaultdict
from datetime import timedelta, timezone
from tempfile import TemporaryDirectory
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.correlation import prediction, suspects
from app.models import Incident, IncidentEvent, InvestigationFeedback
from app.redaction import redact, redaction_key
from app.root_cause import candidate_services, observation_start
from app.service_catalog import ServiceName


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    root_cause_service: ServiceName
    category: Literal[
        "config",
        "hardware",
        "database",
        "time",
        "conflict",
        "code",
        "dependency",
        "capacity",
        "network",
    ]
    resolution: str = Field(min_length=1, max_length=4000)
    prediction_rating: Literal["correct", "partly", "wrong"] | None = None
    change_cause: Literal["yes", "no", "none"]
    change_id: int | None = Field(None, gt=0, strict=True)
    notes: str = Field("", max_length=4000)
    action_items: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=10
    )


def iso(dt):
    return dt.replace(tzinfo=timezone.utc).isoformat()


def snapshot(db, row, settings):
    pred = prediction(db, row, settings.root_cause_ranker_enabled)
    changes = suspects(
        db, row, settings.change_lookback_minutes, predictions={row.id: pred}
    )
    return pred, changes


def feedback_json(f):
    return dict(
        incident_id=f.incident_id,
        resolved_at=iso(f.resolved_at),
        root_cause_service=f.root_cause_service,
        category=f.category,
        resolution=f.resolution,
        prediction_rating=f.prediction_rating,
        change_cause=f.change_cause,
        change_id=f.change_id,
        notes=f.notes,
        action_items=f.action_items,
        indexed=f.indexed,
        exported=f.exported,
    )


def save(db, row, body, settings, store):
    if db.get(InvestigationFeedback, row.id):
        raise HTTPException(409, "Feedback already recorded")
    candidates = sorted(candidate_services(db, row))
    if body.root_cause_service not in candidates:
        raise HTTPException(422, "Choose a candidate service")
    pred, changes = snapshot(db, row, settings)
    if pred and not body.prediction_rating:
        raise HTTPException(422, "Rate the prediction")
    cause = body.change_id
    if body.change_cause == "yes":
        if cause is None and len(changes) == 1:
            cause = changes[0]["id"]
        if cause not in {c["id"] for c in changes}:
            raise HTTPException(422, "Choose a suspect change")
    elif cause is not None:
        raise HTTPException(422, "Only a confirmed change can have a change ID")
    key = redaction_key(settings)

    def clean(text):
        return redact(text, key=key)

    f = InvestigationFeedback(
        incident_id=row.id,
        resolved_at=row.updated_at,
        root_cause_service=body.root_cause_service,
        category=body.category,
        resolution=clean(body.resolution),
        prediction_rating=body.prediction_rating,
        change_cause=body.change_cause,
        change_id=cause,
        notes=clean(body.notes),
        action_items=[clean(line) for line in body.action_items],
        prediction=pred,
        suspects=changes,
        candidates=candidates,
    )
    db.add(f)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Feedback could not be recorded") from None
    publish(db, row, f, settings, store)
    return f


def historical(row, f):
    from app.knowledge_documents import HistoricalIncident

    return HistoricalIncident(
        id="resolved-" + row.id,
        source="resolved_incident",
        source_ref="incident/" + row.id,
        title=row.title[:200],
        service_name=row.service_name,
        symptoms=row.error_message,
        error_type=row.error_type,
        http_status=row.http_status,
        category=f.category,
        root_cause=f"{f.root_cause_service} ({f.category})",
        resolution=f.resolution,
        severity=row.severity,
        incident_date=row.first_seen.date(),
    )


def window_query(row, candidates, start=None):
    return (
        select(IncidentEvent, Incident.service_name)
        .join(Incident, Incident.id == IncidentEvent.incident_id)
        .where(
            Incident.service_name.in_(candidates),
            IncidentEvent.timestamp.between(start or row.first_seen, row.last_seen),
        )
        .order_by(IncidentEvent.timestamp, IncidentEvent.id)
    )


def export_case(db, row, f, root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = root / row.id
    if dest.exists():
        if dest.is_symlink() or not all(
            (dest / name).is_file()
            for name in (
                "events.jsonl",
                "labels.json",
                "metrics.jsonl",
                "incidents.jsonl",
            )
        ):
            raise ValueError("Incomplete feedback directory")
        return
    labels = dict(
        run_id=row.id,
        source="feedback",
        scenario="resolved_incident",
        category=f.category,
        root_cause_service=f.root_cause_service,
        root_cause_component=f.root_cause_service,
        fault_start=iso(row.first_seen),
        fault_end=iso(max(f.resolved_at, row.last_seen + timedelta(microseconds=1))),
        seed=0,
        notes=f.notes,
    )
    with TemporaryDirectory(dir=root, prefix=".staging-") as temp:
        path = Path(temp)
        ids = set()
        with (path / "events.jsonl").open("w") as stream:
            for e, service in db.execute(
                window_query(row, f.candidates, observation_start(row))
            ).yield_per(500):
                ids.add(e.incident_id)
                item = {
                    c.name: getattr(e, c.key)
                    for c in IncidentEvent.__table__.columns
                    if c.name != "metadata"
                }
                item.update(
                    timestamp=iso(e.timestamp),
                    metadata=e.evidence,
                    service_name=service,
                )
                print(json.dumps(item), file=stream)
        with (path / "incidents.jsonl").open("w") as stream:
            for i in db.scalars(
                select(Incident).where(Incident.id.in_(ids)).order_by(Incident.id)
            ):
                print(
                    json.dumps(
                        {c.name: getattr(i, c.key) for c in Incident.__table__.columns},
                        default=iso,
                    ),
                    file=stream,
                )
        from app.metrics import read

        with (path / "metrics.jsonl").open("w") as stream:
            for metric in read(db, f.candidates, observation_start(row), row.last_seen):
                print(json.dumps(metric), file=stream)
        (path / "candidates.json").write_text(json.dumps(f.candidates))
        (path / "labels.json").write_text(json.dumps(labels, indent=2) + "\n")
        path.rename(dest)


def publish(db, row, f, settings, store):
    # The DB is authoritative. Retry missing outputs without another resolution.
    if not f.exported:
        try:
            export_case(db, row, f, settings.feedback_path)
            f.exported = True
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Feedback export pending (%s)", type(exc).__name__
            )
    if not f.indexed:
        try:
            store.index([historical(row, f)])
            f.indexed = True
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Feedback indexing pending (%s)", type(exc).__name__
            )
    db.commit()


def summary(db):
    days = defaultdict(Counter)
    for f in db.scalars(select(InvestigationFeedback)):
        counts = days[f.resolved_at.date().isoformat()]
        counts["feedback"] += 1
        if f.prediction_rating:
            counts[f.prediction_rating] += 1
        if f.prediction and f.prediction["services"]:
            counts["predictions"] += 1
            counts["hits"] += int(
                f.prediction["services"][0]["service_name"] == f.root_cause_service
            )
        if f.change_cause != "none":
            likely = [c["id"] for c in f.suspects if c["label"] == "likely"]
            counts["likely"] += len(likely)
            counts["confirmed"] += int(f.change_id in likely)

    def stats(counts):
        out = {
            key: counts[key]
            for key in (
                "feedback",
                "correct",
                "partly",
                "wrong",
                "hits",
                "predictions",
                "likely",
                "confirmed",
            )
        }
        out["accuracy"] = (
            counts["hits"] / counts["predictions"] if counts["predictions"] else None
        )
        out["confirmation_rate"] = (
            counts["confirmed"] / counts["likely"] if counts["likely"] else None
        )
        return out

    return dict(
        total=stats(sum(days.values(), Counter())),
        days=[dict(date=day, **stats(days[day])) for day in sorted(days)],
    )
