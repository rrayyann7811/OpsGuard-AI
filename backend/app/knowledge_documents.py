"""Validated, attributed historical documents; no operational incident state is copied."""
import hashlib
import json
import re
import unicodedata
from datetime import date
from uuid import NAMESPACE_URL, uuid5
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from app.incidents import redact, Severity
from app.config import get_settings


class HistoricalIncident(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    title: str = Field(min_length=1, max_length=200)
    service_name: str = Field(min_length=1)
    symptoms: str = Field(min_length=1)
    summary: str | None = Field(None, min_length=1)
    category: Literal["config", "hardware", "database", "time", "conflict", "code",
                      "dependency", "capacity", "network", "unknown"] = "unknown"
    url: str | None = Field(None, pattern=r"^https?://[^\s]+$")
    error_type: str | None = Field(None, min_length=1, max_length=128)
    error_message: str | None = None
    root_cause: str | None = Field(None, min_length=1)
    resolution: str | None = None
    technology: list[str] = Field(default_factory=list, max_length=12)
    severity: Severity | None = None
    incident_date: date | None = None
    source_ref: str = Field(min_length=1)
    runbook: list[str] | None = Field(None, min_length=1, max_length=12)
    code_context: str | None = None
    http_status: int | None = Field(None, ge=400, le=599)
    source: Literal["synthetic", "real", "imported", "resolved_incident"]

    @model_validator(mode="after")
    def require_explanation(self):
        if not (self.root_cause or self.summary):
            raise ValueError("Provide root_cause or summary")
        return self

    @field_validator("technology", "runbook")
    @classmethod
    def bounded_items(cls, values):
        if values and any(not value.strip() or len(value) > 1000 for value in values):
            raise ValueError("List entries must be nonempty and bounded")
        return values


def normalize(text):
    return re.sub(r"[ \t]+", " ", redact(unicodedata.normalize("NFKC", text))).strip()


def safe_document(document):
    data = document.model_dump(mode="json")
    for key, value in data.items():
        if isinstance(value, str) and key not in ("severity", "incident_date"):
            data[key] = normalize(value)
        elif isinstance(value, list):
            data[key] = [normalize(item) for item in value]
    return data


def prepare(document):
    return prepare_from_data(safe_document(document))


def prepare_from_data(data):
    # Labels, provenance and URLs must not leak into retrieval features.
    parts = [data["title"], data["service_name"]]
    for field in ("symptoms", "summary", "error_type", "http_status", "error_message",
                  "root_cause", "resolution", "runbook", "technology", "code_context"):
        value = data.get(field)
        if value:
            parts.append("; ".join(value) if isinstance(value, list) else str(value))
    return "\n".join(dict.fromkeys(parts))


def document_hash(document, model_key):
    canonical = json.dumps(safe_document(document), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((model_key + canonical).encode()).hexdigest()


def point_id(document_id, chunk_index):
    return str(uuid5(NAMESPACE_URL, f"opsguard-history-v1:{document_id}:{chunk_index}"))


def load_dataset(path, limit=None):
    limit = limit or get_settings().knowledge_max_documents
    raw = json.loads(path.read_text())
    if not isinstance(raw, list) or not 1 <= len(raw) <= limit:
        raise ValueError(f"Dataset must contain 1–{limit} documents")
    documents = [HistoricalIncident.model_validate(item) for item in raw]
    if len({doc.id for doc in documents}) != len(documents):
        raise ValueError("Duplicate historical document IDs")
    return documents
