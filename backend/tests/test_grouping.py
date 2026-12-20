import hashlib
import json
from unittest.mock import Mock, patch

import pytest
from drain3 import TemplateMiner
from drain3.file_persistence import FilePersistence
from drain3.template_miner_config import TemplateMinerConfig
from fastapi.testclient import TestClient

from app.config import Settings
from app.grouping import Grouping, mask
from app.main import app


def event(message):
    return {"service_name": "worker", "error_type": "log", "error_message": message}


@pytest.mark.parametrize("host", [
    "t12.baidu.com:80", "proxy.cse.cuhk.edu.hk:5070", "www.google.com", "db.internal:123",
    "localhost:3001", "10.1.2.3:123", "[2001:db8::1]:443", "A-B.Example.CO.UK",
])
def test_endpoint_mask(host):
    assert mask(f"({host}) unavailable") == "(<host>) unavailable"


@pytest.mark.parametrize("suffix", "com net org edu gov io co uk de cn hk jp in".split())
def test_domains(suffix):
    assert mask(f"api.example.{suffix}, retry") == "<host>, retry"


@pytest.mark.parametrize("name", [
    "org.apache.hadoop.mapreduce.Job", "com.example.Foo$Bar", "java.io.IOException",
    "org.example.net.http.Client", "my_package.submodule.Handler",
])
def test_packages_are_not_hosts(name):
    assert mask(name) == name.casefold()


def test_executables_and_hosts_group():
    assert mask(r"C:\bin\worker.EXE") == "<exe>"
    grouping = Grouping()
    a = grouping.group(event("one.example.net:80 failed in browser1.exe"))
    b = grouping.group(event("two.example.com:443 failed in worker.exe"))
    assert a == b
    assert a[1] == "<host> failed in <exe>"


@pytest.mark.parametrize("reset", ["delete", "truncate"])
def test_new_epoch_after_state_loss(tmp_path, reset):
    first = Grouping(tmp_path).group(event("disk failed"))[0]
    assert Grouping(tmp_path).group(event("disk failed"))[0] == first
    path = tmp_path / "worker.drain"
    if reset == "delete":
        path.unlink()
    else:
        path.write_bytes(b"")
    second = Grouping(tmp_path).group(event("queue overflow"))[0]
    assert first != second
    assert Grouping(tmp_path).group(event("queue overflow"))[0] == second


def test_pre_epoch_file_preserves_signature_after_update(tmp_path):
    file = FilePersistence(tmp_path / "worker.drain")
    miner = TemplateMiner(file, TemplateMinerConfig())
    cluster = miner.add_log_message("disk failed")["cluster_id"]
    prior = hashlib.sha256(json.dumps(["worker", "log", cluster, "", ""]).encode()).hexdigest()
    grouping = Grouping(tmp_path)
    assert grouping.group(event("disk failed"))[0] == prior
    grouping.group(event("another distinct message"))
    assert Grouping(tmp_path).group(event("disk failed"))[0] == prior


def test_template_non_sqlite_requires_directory_before_database_access():
    engine = Mock()
    engine.dialect.name = "postgresql"
    settings = Settings(grouping_mode="template", template_state_path=None)
    with patch("app.main.engine", engine), patch("app.main.settings", settings):
        with pytest.raises(RuntimeError, match="TEMPLATE_STATE_PATH"):
            with TestClient(app):
                pass
    engine.connect.assert_not_called()


def test_stack_locations_are_not_endpoints():
    assert mask("org.example.Job.run:123") == "org.example.job.run:<num>"
    assert mask("worker.py:42") == "worker.py:<num>"
    assert mask("com.example.Client:42") == "com.example.client:<num>"


def test_versioned_acronyms_keep_their_name():
    assert mask("TLS12") == "tls <num>"
    assert mask("TLS13") != mask("HTTPS")


def test_failed_snapshot_does_not_publish_a_transient_cluster(tmp_path):
    grouping = Grouping(tmp_path)
    with patch("app.grouping.AtomicFile.save_state", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            grouping.group(event("failed write"))
    result = grouping.group(event("failed write"))
    assert Grouping(tmp_path).group(event("failed write")) == result


@pytest.mark.parametrize("word,number", [("status", 500), ("retry", 3), ("worker", 3)])
def test_numeric_field(word, number):
    assert mask(f"{word}:{number}") == f"{word}:<num>"


@pytest.mark.parametrize("root", "com org net io java javax kotlin android scala".split())
def test_package_root(root):
    assert mask(f"{root}.google.common.io") == f"{root}.google.common.io"
    assert mask(f"{root}.example.app") == f"{root}.example.app"
    assert mask(f"{root}.example.app:42") == f"{root}.example.app:<num>"
