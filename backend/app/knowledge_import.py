"""Local postmortem parsers. Links are attribution only and are never fetched."""
import hashlib
import re
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.knowledge_documents import HistoricalIncident, safe_document

SKIP = {"table of contents", "other lists of postmortems", "analysis", "contributors"}
CATEGORIES = {"config": "config", "hardware": "hardware", "power": "hardware",
              "conflict": "conflict", "time": "time", "database": "database",
              "code": "code", "dependenc": "dependency", "capacity": "capacity", "network": "network"}


def identifier(value):
    return "PM-" + hashlib.sha256(value.encode()).hexdigest()[:24]


def list_entries(path):
    section = ""
    for number, line in enumerate(path.read_text().splitlines(), 1):
        heading = re.match(r"^#+\s+(.+)", line)
        if heading:
            section = heading[1].strip().casefold()
            continue
        if section in SKIP:
            continue
        line = re.sub(r"^[-*+]\s+", "", line.strip())
        if not line.startswith("["):
            continue
        match = re.match(r"^\[([^\]]+)\]\((https?://[^)]+)\)\.?\s*(.*)", line)
        if not match:
            yield number, {}
            continue
        company, url, text = match.groups()
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
        category = next((v for k, v in CATEGORIES.items() if section.startswith(k)), "unknown")
        yield number, dict(id=identifier(url), title=company + " outage", service_name=company,
                           source="real", source_ref=url, url=url, category=category,
                           symptoms=text, summary=text)


def markdown(path, reference):
    body = path.read_text()
    metadata = {}
    if body.startswith("---\n"):
        header, marker, body = body[4:].partition("\n---")
        if not marker:
            raise ValueError("Unclosed front matter")
        metadata = yaml.safe_load(header) or {}
        if not isinstance(metadata, dict):
            raise ValueError("Expected front matter mapping")
    heading = re.search(r"^#\s+(.+)$", body, re.M)
    title = heading[1] if heading else path.stem
    text = body[heading.end():].strip() if heading and not body[:heading.start()].strip() else body.strip()
    return {"id": identifier(reference), "title": title, "service_name": "unknown",
            "source": "imported", "source_ref": reference, "symptoms": text,
            "summary": text or None, **metadata}


def read_import(path: Path, kind, limit):
    documents, errors, seen = [], [], set()

    def entries():
        if kind == "import-list":
            yield from list_entries(path)
            return
        files = sorted(path.rglob("*.md")) if path.is_dir() else [path]
        for number, file in enumerate(files, 1):
            try:
                yield number, markdown(file, str(file.relative_to(path)) if path.is_dir() else file.name)
            except (ValueError, yaml.YAMLError, OSError):
                yield number, {}

    for number, raw in entries():
        if len(documents) + len(errors) >= limit:
            raise ValueError("Document limit exceeded")
        try:
            doc = HistoricalIncident.model_validate(raw)
            data = safe_document(doc)
            if data["id"] != doc.id:
                data["id"] = identifier(doc.id)
            doc = HistoricalIncident.model_validate(data)
        except ValidationError as exc:
            errors.append({"entry": number, "errors": [e["type"] for e in exc.errors()]})
            continue
        if doc.id in seen:
            errors.append({"entry": number, "errors": ["duplicate_id"]})
            continue
        seen.add(doc.id)
        documents.append(doc)
    return documents, {"valid": len(documents), "invalid": len(errors), "errors": errors}
