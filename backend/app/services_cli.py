"""List or provision services in the configured OpsGuard database."""
import argparse
import getpass
from app.accounts import audit
import json

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import inspect, select

from app.config import get_settings
from app.database import SessionLocal, initialize_database
from app.models import Service
from app.service_catalog import ServiceName
from app.service_registry import ServiceUpdate, service_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    update = commands.add_parser("set")
    update.add_argument("name")
    update.add_argument("--source-root")
    update.add_argument("--base-url")
    update.add_argument("--depends-on", nargs="*")
    slo = commands.add_parser("slo").add_subparsers(required=True).add_parser("set")
    slo.add_argument("name")
    slo.add_argument("--min-requests", type=int, default=argparse.SUPPRESS)
    for flag in ("--availability", "--latency-ms", "--latency-target"):
        slo.add_argument(flag, required=True, type=float)
    args = parser.parse_args()

    initialize_database(SessionLocal.kw["bind"])
    with SessionLocal.begin() as db:
        if args.command == "slo":
            from app.slo import configure, Targets
            try:
                result = configure(db, args.name, Targets(**vars(args)), "cli:" + getpass.getuser())
            except ValueError as error:
                parser.error(str(error))
        elif args.command == "list":
            result = []
            if inspect(db.connection()).has_table(Service.__tablename__):
                result = [service_config(row) for row in db.scalars(select(Service).order_by(Service.name))]
        else:
            try:
                name = TypeAdapter(ServiceName).validate_python(args.name)
                changes = ServiceUpdate(**{key: getattr(args, key) for key in ("source_root", "base_url", "depends_on")
                                           if getattr(args, key) is not None})
            except ValidationError:
                parser.error("Provide a valid service name and --source-root, --base-url or --depends-on")
            service = db.get(Service, name) or Service(name=name, display_name=name)
            try:
                changes.apply(service, get_settings().agent_project_root)
            except (ValueError, OSError, RuntimeError):
                parser.error("Invalid source root or dependency list")
            db.add(service)
            audit(db, "cli:" + getpass.getuser(), "service.edit", name)
            result = service_config(service)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
