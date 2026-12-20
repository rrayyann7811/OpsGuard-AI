import json
import sys
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.knowledge_cli import main
from app.knowledge_documents import HistoricalIncident, load_dataset, prepare
from app.knowledge_import import read_import
from app.retrieval_metrics import calibrate, metrics


def test_real_schema_and_limit(tmp_path):
    row = dict(id="x" * 64, source="resolved_incident", title="Incident", source_ref="ref",
               symptoms="failed", root_cause="overload", service_name="Company A")
    doc = HistoricalIncident(**row)
    assert doc.http_status is None and "None" not in prepare(doc)
    for update in ({"id": "-1"}, {"id": "a" * 65}, {"symptoms": " "}, {"root_cause": None},
                   {"category": "invalid"}, {"source": "fake"}):
        with pytest.raises(ValidationError):
            HistoricalIncident(**{**row, **update})
    path = tmp_path / "data.json"
    path.write_text(json.dumps([row, {**row, "id": "b"}]))
    assert Settings(_env_file=None).knowledge_max_documents == 50000
    with pytest.raises(ValueError, match="Dataset"):
        load_dataset(path, limit=1)


def test_markdown_directory_validation_and_redaction(tmp_path):
    (tmp_path / "one.md").write_text("# Outage\nContact user@example.org")
    (tmp_path / "two.md").write_text(
        "---\nid: pm.2\nservice_name: admin@example.org\ncategory: code\n"
        "technology: ['192.0.2.12']\n---\n# Failure\npassword=hidden")
    docs, report = read_import(tmp_path, "import-markdown", 2)
    assert report["valid"] == 2 and not report["errors"]
    assert docs[0].source == "imported" and docs[1].id == "pm.2"
    assert docs[1].category == "code" and "code" not in prepare(docs[1])
    assert "<email:" in docs[1].service_name and "<ip:" in docs[1].technology[0]
    assert "hidden" not in str(docs) and "example.org" not in str(docs)
    with pytest.raises(ValueError, match="limit"):
        read_import(tmp_path, "import-markdown", 1)


@pytest.mark.parametrize("kind", ["import-markdown", "import-list"])
def test_cli_dry_run_validation_and_apply(kind, tmp_path, monkeypatch, capsys):
    path = tmp_path / "test.md"
    text = ("## Hardware/Power Failures\n[Example](https://example.org). failed at 10.0.0.1"
            if kind == "import-list" else "# Example\nfailed at 10.0.0.1")
    path.write_text(text)
    monkeypatch.setattr(sys, "argv", ["cli", kind, str(path), "--dry-run"])
    with patch("app.knowledge_cli.KnowledgeStore") as store:
        main()
        store.assert_not_called()
        assert json.loads(capsys.readouterr().out)["valid"] == 1
        sys.argv.pop()
        store.return_value.index.return_value = {"indexed": 1}
        main()
        doc = store.return_value.index.call_args.args[0][0]
        assert "<ip:" in doc.symptoms
        if kind == "import-list":
            assert doc.category == "hardware" and doc.source == "real"
        path.write_text(text + "\n" + text if kind == "import-list" else "---\nid: bad/id\n---\nsecret")
        with pytest.raises(SystemExit):
            main()
        assert store.return_value.index.call_count == 1
        assert "secret" not in capsys.readouterr().out


def test_calibration_includes_empty_slots_and_negatives():
    rows = [({"a", "b"}, [(.9, "a"), (.6, "b"), (.5, "c")]), (set(), [(.4, "c")])]
    result = calibrate(rows)
    assert result["suggested_threshold"] == .6
    assert result["precision_at_3"] == 2 / 3
    assert result["recall_at_3"] == result["no_match_accuracy"] == 1
    assert metrics(rows, .7)["recall_at_3"] == .5
