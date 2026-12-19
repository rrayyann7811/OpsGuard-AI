"""Shared seed data for the registry, v1 and stateless demo consumers."""
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

NAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,62}$"
ServiceName = Annotated[str, Field(pattern=NAME_PATTERN)]
DEMO_NAMES = ("user-service", "order-service", "payment-service")
V1Service = Literal[*DEMO_NAMES]


def demo_urls(settings):
    return {name: getattr(settings, name.replace("-service", "_service_url")) for name in DEMO_NAMES}


# Standalone offline adapters use the seeded scope. Each worker installs a
# snapshot for its own job, propagated through asyncio.to_thread.
source_roots = ContextVar("source_roots", default={name: f"services/{name}" for name in DEMO_NAMES})


def approved_roots(service):
    registry = source_roots.get()
    if service not in registry:
        raise ValueError("Unknown service")
    value = registry[service]
    if not value:
        return []
    path = Path(value)
    if (len(path.parts) < 2 or path.parts[0] != "services" or path.as_posix() != value
            or "\\" in value or any(p.startswith(".") or p in ("node_modules", "__pycache__") for p in path.parts)):
        raise ValueError("Unsafe service root")
    return [Path("services/shared"), Path("services/fixtures"), path]
