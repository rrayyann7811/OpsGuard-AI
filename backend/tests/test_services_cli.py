import json
import sys

import pytest

from app import services_cli
from app.models import Service
from test_incidents import api, HEADERS


@pytest.fixture
def registry(api, tmp_path, monkeypatch, capsys):
    client, factory, settings = api
    settings.agent_project_root = str(tmp_path)
    (tmp_path / "apps/billing").mkdir(parents=True)
    (tmp_path / "apps/billing/worker.py").write_text("pass")
    (tmp_path / "linked").symlink_to(tmp_path / "apps", target_is_directory=True)
    (tmp_path / "escape").symlink_to(tmp_path.parent, target_is_directory=True)
    monkeypatch.setattr(services_cli, "SessionLocal", factory)
    monkeypatch.setattr(services_cli, "get_settings", lambda: settings)

    def cli(*args):
        monkeypatch.setattr(sys, "argv", ["services_cli", *args])
        services_cli.main()
        return json.loads(capsys.readouterr().out)

    return client, factory, settings, cli


def test_cli_provision_and_management_updates(registry):
    client, factory, settings, cli = registry
    row = cli("set", "billing", "--source-root", "apps/billing")
    assert row == {"name": "billing", "base_url": None, "source_root": "apps/billing", "depends_on": []}
    row = cli("set", "billing", "--base-url", "http://localhost:9001/")
    assert row["source_root"] == "apps/billing"
    assert row["base_url"] == "http://localhost:9001"
    assert row in cli("list")
    endpoint = "/api/services/billing"
    settings.incident_management_token = "separate-management-token"
    auth = {"Authorization": "Bearer separate-management-token"}
    data = {"base_url": "https://billing.example.org/api"}
    for headers in ({}, HEADERS):
        assert client.patch(endpoint, json=data, headers=headers).status_code == 401
    settings.enable_incident_management = False
    assert client.patch(endpoint, json=data, headers=auth).status_code == 403
    settings.enable_incident_management = True
    assert client.patch("/api/services/unknown", json=data, headers=auth).status_code == 404
    assert client.patch(endpoint, json=data, headers=auth).json()["service"] == {**row, **data}
    result = client.patch(endpoint, json={"source_root": "apps"}, headers=auth).json()["service"]
    assert result["source_root"] == "apps" and result["base_url"] == data["base_url"]
    assert result in cli("list")
    public = client.get("/api/services").text
    assert "source_root" not in public and "base_url" not in public
    assert client.patch(endpoint, json={"source_root": None, "base_url": None}, headers=auth).status_code == 200
    with factory() as db:
        service = db.get(Service, "billing")
        assert service.source_root is None and service.base_url is None


@pytest.mark.parametrize("root", [
    "apps/../apps", "apps/.hidden", "linked/billing", "escape", "missing",
    "apps/billing/worker.py", "/tmp", "C:/apps", ".", "apps//billing",
])
def test_both_interfaces_reject_unsafe_roots_atomically(registry, root):
    client, _, _, cli = registry
    original = cli("set", "billing", "--source-root", "apps/billing")
    with pytest.raises(SystemExit) as error:
        cli("set", "billing", "--source-root", root)
    assert error.value.code == 2
    response = client.patch("/api/services/billing", headers=HEADERS,
                            json={"source_root": root, "base_url": "https://example.org"})
    assert response.status_code == 422
    assert original in cli("list")


@pytest.mark.parametrize("url", [
    "file:///etc/hosts", "https://user:secret@example.com", "http://example.com?x=1",
    "http://example.com#fragment", "http://localhost:99999", "https://", "not a URL",
])
def test_reject_invalid_monitoring_urls(registry, url):
    client, _, _, cli = registry
    with pytest.raises(SystemExit):
        cli("set", "billing", "--base-url", url)
    response = client.patch("/api/services/user-service", json={"base_url": url}, headers=HEADERS)
    assert response.status_code == 422 and url not in response.text


def test_require_valid_name_and_explicit_settings(registry):
    client, _, _, cli = registry
    with pytest.raises(SystemExit):
        cli("set", "billing")
    with pytest.raises(SystemExit):
        cli("set", "../outside", "--source-root", "apps")
    for body in ({}, {"name": "other"}):
        assert client.patch("/api/services/user-service", json=body, headers=HEADERS).status_code == 422


def test_dependencies(registry):
    client, _, _, cli = registry
    assert cli("set", "billing", "--depends-on", "cart", "db")["depends_on"] == ["cart", "db"]
    assert cli("set", "billing", "--base-url", "https://example.org")["depends_on"] == ["cart", "db"]
    for invalid in [["billing"], ["cart", "cart"], ["../db"]]:
        assert client.patch("/api/services/billing", headers=HEADERS, json={"depends_on": invalid}).status_code == 422
    assert cli("set", "billing", "--depends-on")["depends_on"] == []
