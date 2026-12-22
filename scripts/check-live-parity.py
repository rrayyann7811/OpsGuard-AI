"""Compare offline RCA to the incident API predictor on isolated full-case timelines."""

import argparse, json, sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from sqlalchemy.orm import Session
from app.database import Base, build_engine
from app.models import Incident, IncidentEvent, Service
from app.metrics import store
from app.root_cause import incident_prediction, load_bundle, predict
from app.observations import detect, load, observations


def utc(value):
    at = datetime.fromisoformat(value)
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def replay(events, metrics):
    # Fixture loader preserves historical rate estimates and already-redacted events.
    engine = build_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            times = [utc(r["timestamp"]) for r in events + metrics]
            services = sorted({r["service_name"] for r in events + metrics})
            incidents = {}
            for service in services:
                db.add(Service(name=service, display_name=service))
                row = Incident(
                    service_name=service,
                    title="Replay",
                    severity="high",
                    error_signature=service,
                    error_type="Replay",
                    error_message="Replay",
                    first_seen=min(times),
                    last_seen=max(times),
                    occurrence_count=1,
                )
                db.add(row)
                incidents[service] = row
            db.flush()
            for event in events:
                db.add(
                    IncidentEvent(
                        incident_id=incidents[event["service_name"]].id,
                        event_id=event.get("event_id") or str(uuid4()),
                        timestamp=utc(event["timestamp"]),
                        error_type=event["error_type"],
                        message=event["message"],
                        http_status=event.get("http_status"),
                        evidence=event["metadata"],
                    )
                )
            store(db, metrics)
            db.commit()
            result = incident_prediction(db, incidents[events[0]["service_name"]])
            if result:
                result.pop("label")
                assert result.pop("evidence") == "events_and_metrics"
            return result
    finally:
        engine.dispose()


def main(reference=None):
    from training.anomaly.data import cases
    from training.ranker.train import faults
    from app.observations import index

    frozen = (
        dict(json.loads(line) for line in reference.read_text().splitlines())
        if reference
        else {}
    )
    train = faults("train")
    search, index_store = index(train)
    bundle = load_bundle()
    differences = 0
    try:
        for part in ("test", "test_b"):
            matches = total = hits = faults_seen = abstentions = 0
            for path, label in cases(part):
                events, metrics = load(path)
                start = detect(events, metrics)
                expected = None
                if start is not None:
                    labels = [
                        train[i][1] for i in search(events, metrics, neighbors=True)
                    ]
                    expected = predict(
                        bundle,
                        observations(
                            events, metrics, start, labels, bundle["kinds"], path
                        ),
                    )
                actual = replay(events, metrics)
                total += 1
                if expected == actual and (
                    not reference or frozen[path.name] == actual
                ):
                    matches += 1
                else:
                    differences += 1
                    print(
                        path.name,
                        "offline",
                        expected,
                        "live",
                        actual,
                        "frozen",
                        frozen.get(path.name),
                        flush=True,
                    )
                abstentions += actual is None
                if label["scenario"] != "baseline":
                    faults_seen += 1
                    hits += int(
                        bool(actual)
                        and actual["services"][0]["service_name"]
                        == label["root_cause_service"]
                    )
            print(
                part,
                matches,
                total,
                "matches",
                hits,
                faults_seen,
                "top1",
                abstentions,
                "abstentions",
                flush=True,
            )
    finally:
        index_store.close()
    return int(bool(differences))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", type=Path)
    sys.exit(main(**vars(parser.parse_args())))
