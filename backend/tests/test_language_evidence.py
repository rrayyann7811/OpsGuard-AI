from pathlib import Path
import shutil

import pytest
from pydantic import ValidationError

from app.agent_evidence import RepositoryReader, stack_frames
from app.config import Settings
from app.evidence_export import source_path
from app.models import Incident, Service
from app.service_catalog import source_roots, source_suffixes
from test_investigations import investigation_api, start, wait

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("service,path,line,statement", [
    ("notifications", "index.js", 24, "throw new Error('Missing recipient')"),
    ("billing", "invoice.py", 24, "rate = TAX_RATES[region]"),
    ("inventory", "src/main/java/com/example/Stock.java", 23, "throw new IllegalStateException"),
    ("gateway", "internal/proxy/router.go", 23, "primary := candidates[0]"),
])
def test_registry_stack_window_in_investigation_bundle(investigation_api, service, path, line, statement):
    client, factory, worker, incident_id, project, _ = investigation_api
    root = f"apps/{service}"
    shutil.copytree(FIXTURES / service, project / root)
    with factory.begin() as db:
        db.add(Service(name=service, display_name=service, source_root=root))
        incident = db.get(Incident, incident_id)
        incident.service_name = service
        incident.stack_trace = (FIXTURES / service / "stack.txt").read_text()
    row = wait(client, start(investigation_api))
    assert row["status"] == "COMPLETED", row["error_message"]
    sources = [item for item in row["evidence"] if item["kind"] == "source"]
    assert {item["path"] for item in sources} == {f"{root}/{path}"}
    window = sources[0]
    assert window["start_line"] == line - 12
    assert window["end_line"] == len((project / root / path).read_text().splitlines())
    assert statement in window["content"].splitlines()[12]
    assert row["report"]["affected_files"][0]["evidence_id"] == window["id"]
    assert any(item.get("operation") == "status" for item in row["evidence"])


@pytest.fixture
def scoped(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    token = source_roots.set({"worker": "src"})
    try:
        yield RepositoryReader(tmp_path), root
    finally:
        source_roots.reset(token)


@pytest.mark.parametrize("name,trace", [
    ("invoice.py", 'File "billing/invoice.py", line 31'),
    ("router.go", "gateway/internal/proxy/router.go:31 +0xf4"),
    ("router.go", "internal/proxy/router.go:31 +0xf4"),
    ("invoice.py", r"C:\app\billing\invoice.py:31"),
    ("Ledger.cs", r"at Billing.Ledger.Post() in C:\app\Ledger.cs:line 31"),
    ("index.js", "(/opt/render/project/src/services/user-service/index.js:31:7)"),
    ("index.js", "at file:///opt/render/project/src/index.js:31:7"),
    ("index.js", "file:///C:/app/index.js:31:7"),
    ("Totals.kt", "at org.example.Totals.compute(Totals.kt:31)"),
    ("Ledger.cs", r"at Billing.Ledger.Post() in src\Ledger.cs:line 31"),
    ("app.cjs", "    at handle (src/app.cjs:31:8)"),
    ("app.js", "    at handle (src/app.js:31:8)"),
    ("app.mjs", "    at src/app.mjs:31:8"),
    ("app.ts", "    at src/app.ts:31:8"),
    ("ledger.rb", "from src/ledger.rb:31:in 'post'"),
])
def test_frame_precedes_fallback_file_limit(scoped, name, trace):
    reader, root = scoped
    for number in range(22):
        (root / f"0{number}.py").write_text("unused")
    (root / name).write_text("before\n" * 30 + "target\n" + "after\n" * 30)
    windows = reader.collect("worker", {"stack_trace": trace})
    assert windows[0]["path"] == f"src/{name}"
    assert (windows[0]["start_line"], windows[0]["end_line"]) == (19, 49)
    assert windows[0]["content"].splitlines()[12] == "target"
    assert len({item["path"] for item in windows}) == 20
    assert len(windows) <= 30


def test_package_disambiguates_jvm_sources(scoped):
    reader, root = scoped
    for package in ("legacy", "current"):
        (root / package).mkdir()
        (root / package / "Handler.java").write_text("code\n" * 40)
    trace = "at current.Handler.run(Handler.java:29)"
    assert reader.collect("worker", {"stack_trace": trace})[0]["path"] == "src/current/Handler.java"


@pytest.mark.parametrize("trace", [
    'File "lib/python3.12/asyncio/tasks.py", line 23',
    'File "lib/site-packages/routing.py", line 23',
    'File "src/../secret.py", line 23',
    'File "/usr/local/lib/python3.12/asyncio/tasks.py", line 23',
    'File "/app/site-packages/module.py", line 23',
    'at file:///app/node_modules/example/index.js:23:1',
    'at node:internal/process/task_queues:23:1',
    '/usr/local/go/src/fmt/print.go:23',
    '/home/app/vendor/github.com/example/router.go:23',
    'File "src/.hidden/secret.py", line 23',
    'at java.base/java.lang.Thread.run(Thread.java:23)',
    'at java.util.List.get(List.java:23)',
    'at fn (src/node_modules/dependency.js:23:1)',
    'src/vendor/org/module.go:23 +0xab',
    'GOROOT/src/runtime/panic.go:23',
    'runtime/panic.go:23',
    'at System.IO.File.Read() in src/File.cs:line 23',
    r'at Example.Run() in C:\private\vendor\File.cs:line 23',
])
def test_unsafe_or_library_frame_ignored(trace):
    assert list(stack_frames(trace)) == []


@pytest.mark.parametrize("path", [
    "../escape", "/tmp/absolute", "C:/escape", "src/../outside", "src/.private",
    "src/vendor", "src/node_modules", "src/site-packages", "src/GOROOT", "src/java.base", ".",
])
def test_registry_root_rejects_unsafe_paths(scoped, path):
    reader, _ = scoped
    token = source_roots.set({"worker": path})
    try:
        with pytest.raises(ValueError):
            reader.collect("worker", {})
        with pytest.raises(ValueError):
            source_path(f"{path}/module.py", "worker")
    finally:
        source_roots.reset(token)


def test_symlink_and_traversal_rejected_before_read(scoped, tmp_path):
    reader, root = scoped
    outside = tmp_path.parent / (tmp_path.name + "-external")
    outside.mkdir()
    secret = outside / "secret.py"
    secret.write_text("never include")
    (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "redirect.py").symlink_to(secret)
    for name in ("src/redirect.py", "src/link/secret.py", "src/../secret.py", str(secret)):
        with pytest.raises(ValueError):
            reader.read(name, "worker")
    assert reader.collect("worker", {"stack_trace": 'File "src/link/secret.py", line 1'}) == []
    token = source_roots.set({"worker": "src/link/nested"})
    try:
        with pytest.raises(ValueError, match="Symbolic"):
            reader.collect("worker", {})
    finally:
        source_roots.reset(token)


def test_configured_suffixes_apply_to_read_frames_and_export(scoped, monkeypatch):
    reader, root = scoped
    monkeypatch.setenv("AGENT_SOURCE_SUFFIXES", '[".rs"]')
    token = source_suffixes.set(Settings().agent_source_suffixes)
    try:
        (root / "worker.py").write_text("private")
        (root / "worker.rs").write_text("code\n" * 40)
        windows = reader.collect("worker", {"stack_trace": "src/worker.rs:30"})
        assert windows[0]["start_line"] == 18
        assert {item["path"] for item in windows} == {"src/worker.rs"}
        source_path("src/worker.rs", "worker")
        with pytest.raises(ValueError):
            source_path("src/worker.py", "worker")
        with pytest.raises(ValueError):
            reader.read("src/worker.py", "worker")
        with pytest.raises(ValidationError):
            Settings(agent_source_suffixes=[".*"])
    finally:
        source_suffixes.reset(token)


def test_multiple_frames_before_fallback_and_bounded_reads(scoped):
    reader, root = scoped
    for name in ("first.py", "second.py"):
        (root / name).write_text("code\n" * 80)
    (root / "large.py").write_bytes(b"a" * 65537)
    trace = 'File "first.py", line 31\nFile "second.py", line 42'
    windows = reader.collect("worker", {"stack_trace": trace})
    assert [(item["path"], item["start_line"]) for item in windows[:2]] == [
        ("src/first.py", 19), ("src/second.py", 30)]
    assert all(item["path"] != "src/large.py" for item in windows)
    with pytest.raises(ValueError):
        reader.read("src/large.py", "worker")


def test_longest_unique_suffix_is_only_a_hint(scoped):
    reader, root = scoped
    for name in ("first/current", "second/current", "legacy"):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "index.js").write_text("code\n" * 60)
    trace = "at run (file:///app/second/current/index.js:37:1)"
    window = reader.collect("worker", {"stack_trace": trace})[0]
    assert (window["path"], window["start_line"]) == ("src/second/current/index.js", 25)
    for ambiguous in ("/app/current/index.js:37", "/app/other/index.js:37"):
        assert not any(reader.candidates("worker", ambiguous).values())
    with pytest.raises(ValueError):
        reader.read("/app/second/current/index.js", "worker")
