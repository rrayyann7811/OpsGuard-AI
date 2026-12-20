"""Shared seed data for the registry, v1 and stateless demo consumers."""
from contextvars import ContextVar
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal

from pydantic import Field

from app.config import get_settings

NAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,62}$"
ServiceName = Annotated[str, Field(pattern=NAME_PATTERN)]
DEMO_NAMES = ("user-service", "order-service", "payment-service")
V1Service = Literal[*DEMO_NAMES]


def demo_urls(settings):
    return {name: getattr(settings, name.replace("-service", "_service_url")) for name in DEMO_NAMES}


# Standalone offline adapters use the seeded scope. Each worker installs a
# snapshot for its own job, propagated through asyncio.to_thread.
source_roots = ContextVar("source_roots", default={name: f"services/{name}" for name in DEMO_NAMES})
source_suffixes = ContextVar("source_suffixes", default=None)
EXCLUDED_DIRS = {"node_modules", "__pycache__", "site-packages", "dist-packages",
                 "vendor", "goroot", "java.base", "venv"}


def allowed_suffixes():
    configured = source_suffixes.get()
    return get_settings().agent_source_suffixes if configured is None else configured


def checked_relative(value):
    """Validate registry, collector, Git and evidence paths before filesystem access."""
    raw = str(value)
    path = Path(raw)
    if (not path.parts or path.is_absolute() or PureWindowsPath(raw).drive
            or path.as_posix() != raw or "\\" in raw or not raw.isprintable()
            or any(part.startswith(".") or part.casefold() in EXCLUDED_DIRS for part in path.parts)
            or "/pkg/mod/" in f"/{raw.casefold()}/"):
        raise ValueError("Unsafe source path")
    return path


def checked_project_root(project_root):
    requested = Path(project_root).absolute()
    if requested.is_symlink() or requested.resolve() != requested:
        raise ValueError("Repository root must not traverse symbolic links")
    if not requested.is_dir():
        raise ValueError("Invalid project root")
    return requested


def checked_location(root, path):
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Symbolic links are not allowed")
    resolved = current.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Source path escaped project root")
    return resolved


def approved_roots(service):
    registry = source_roots.get()
    if service not in registry:
        raise ValueError("Unknown service")
    value = registry[service]
    if not value:
        return []
    path = checked_relative(value)
    if service in DEMO_NAMES and value == f"services/{service}":
        return [Path("services/shared"), Path("services/fixtures"), path]
    return [path]


def checked_source(value, service):
    path = checked_relative(value)
    if path.suffix not in allowed_suffixes() or not any(root in path.parents for root in approved_roots(service)):
        raise ValueError("Source file is not allowlisted")
    return path
