"""Re-redact historical incident data without logging payloads."""
import argparse

from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal
from app.incidents import clean_attribute
from app.models import Incident, IncidentEvent
from app.redaction import redact, redaction_key


def clean(value, key, name=""):
    if isinstance(value, dict):
        return {redact(k, key=key): clean(v, key, k) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(item, key, name) for item in value]
    if name == "endpoint" and isinstance(value, str):
        value = value.split("?", 1)[0].split("#", 1)[0]
    return clean_attribute(name, value, key)


def backfill(factory, key, apply):
    for model, fields in (
        (Incident, ("error_message", "stack_trace", "endpoint")),
        (IncidentEvent, ("message", "evidence")),
    ):
        scanned = changed = 0
        cursor = None
        while True:
            with factory() as db:
                query = select(model).order_by(model.id).limit(500)
                if cursor is not None:
                    query = query.where(model.id > cursor)
                rows = db.scalars(query).all()
                if not rows:
                    break
                cursor = rows[-1].id
                scanned += len(rows)
                for row in rows:
                    updates = {}
                    for field in fields:
                        original = getattr(row, field)
                        cleaned = clean(original, key, field)
                        if cleaned != original:
                            updates[field] = cleaned
                    if updates:
                        changed += 1
                        if apply:
                            for field, value in updates.items():
                                setattr(row, field, value)
                if apply:
                    db.commit()
        print(f"{model.__tablename__} scanned={scanned} changed={changed}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        backfill(SessionLocal, redaction_key(get_settings()), args.apply)
    except Exception:
        # SQLAlchemy exceptions can include bound values.
        raise SystemExit("Backfill failed. Earlier committed batches may remain.") from None


if __name__ == "__main__":
    main()
