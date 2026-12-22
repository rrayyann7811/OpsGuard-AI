"""Operator-only registry changes shared by the CLI and local management API."""
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from app.models import Service
from app.service_catalog import ServiceName, checked_location, checked_project_root, checked_relative


class ServiceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    depends_on: list[ServiceName] = Field(default_factory=list, max_length=100)
    source_root: str | None = Field(None, min_length=1, max_length=512)
    base_url: str | None = Field(None, min_length=1, max_length=2048)

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set:
            raise ValueError("Specify source_root, base_url or depends_on")
        return self

    @field_validator("base_url")
    @classmethod
    def monitoring_url(cls, value):
        if value is None:
            return None
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.port == 0
                or parsed.username is not None or "?" in value or "#" in value or "\\" in value
                or not value.isprintable() or any(c.isspace() for c in value)):
            raise ValueError("Expected HTTP(S) without credentials, query or fragment")
        return str(HttpUrl(value)).rstrip("/")

    def apply(self, service: Service, project_root):
        if service.name in self.depends_on or len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("Invalid dependency list")
        if self.source_root is not None:
            relative = checked_relative(self.source_root)
            folder = checked_location(checked_project_root(project_root), relative)
            if not folder.is_dir():
                raise ValueError("Source root must be an existing directory")
        for field, value in self.model_dump(exclude_unset=True).items():
            setattr(service, field, value)


def service_config(service: Service):
    return {"name": service.name, "source_root": service.source_root, "base_url": service.base_url, "depends_on": service.depends_on or []}
