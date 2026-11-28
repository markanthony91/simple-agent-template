from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from simple_agent.services import replica_storage
from simple_agent.services.okf_store import PersistentOKFStore
from simple_agent.services.tool_registry import ToolRegistry


def test_owner_requires_distinct_service_credential(monkeypatch, tmp_path):
    from simple_agent.oss_runtime import app

    token = uuid4().hex
    api_token = uuid4().hex
    monkeypatch.setenv("RUNTIME_REPLICA_STORAGE_TOKEN", token)
    monkeypatch.setenv("OSS_RUNTIME_API_TOKEN", api_token)
    monkeypatch.setenv("TOOL_REGISTRY_ROOT", str(tmp_path))
    ToolRegistry().set_enabled("calculator", False)
    url = replica_storage.PREFIX + "registry/current"
    client = TestClient(app)
    assert client.get(url, headers={"X-Api-Key": api_token}).status_code == 401
    assert (
        client.get("/assistants/test", headers={"X-Replica-Key": token}).status_code
        == 401
    )
    assert client.post(url, headers={"X-Replica-Key": token}).status_code == 405
    response = client.get(url, headers={"X-Replica-Key": token})
    assert (
        response.status_code == 200 and response.headers["cache-control"] == "no-store"
    )
    assert response.json()["tools"]["calculator"]["enabled"] is False
    (tmp_path / "registry.json").write_text("{")
    assert client.get(url, headers={"X-Replica-Key": token}).status_code == 503
    monkeypatch.setenv("RUNTIME_REPLICA_STORAGE_TOKEN", api_token)
    assert client.get(url, headers={"X-Replica-Key": api_token}).status_code == 401
    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "true")
    assert client.get(url, headers={"X-Replica-Key": token}).status_code == 404
    assert client.post("/threads", headers={"X-Api-Key": api_token}).status_code == 404


def test_only_named_published_bundles_and_existing_fixtures(monkeypatch, tmp_path):
    for name in ("SIMULATOR_ROOT", "OKF_DATA_ROOT"):
        monkeypatch.setenv(name, str(tmp_path / name))
    store = PersistentOKFStore()
    for resource, key in [
        ("bundle", ".private"),
        ("bundle", ".."),
        ("bundle", "draft/abc"),
        ("fixture", "../escape"),
        ("fixture", "77"),
        ("misc", "any"),
    ]:
        with pytest.raises(FileNotFoundError):
            replica_storage.source(resource, key)
    assert not (tmp_path / "SIMULATOR_ROOT/portfolios/77").exists()
    (store.bundles_root / "sym").symlink_to(tmp_path)
    with pytest.raises((ValueError, FileNotFoundError)):
        replica_storage.source("bundle", "sym")


@pytest.mark.parametrize(
    "url",
    ["http://public.invalid", "https://user@example.test", "https://example.test/path"],
)
def test_untrusted_owner_configuration_fails_closed(monkeypatch, url):
    monkeypatch.setenv("RUNTIME_REPLICA_STORAGE_URL", url)
    monkeypatch.setenv("RUNTIME_REPLICA_STORAGE_TOKEN", uuid4().hex)
    with pytest.raises(ValueError, match="configuration"):
        replica_storage.read("registry", "current")


def test_wrong_snapshot_cannot_be_materialized_or_permissions_changed(
    monkeypatch, tmp_path
):
    from simple_agent.services.simulator_store import SimulatorStore

    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "true")
    monkeypatch.setattr(
        replica_storage,
        "read",
        lambda *args: {"bundle_id": "different", "files": {"index.md": "# another"}},
    )
    store = PersistentOKFStore(tmp_path / "okf")
    with pytest.raises(ValueError, match="snapshot_mismatch"):
        store.bundle_root("missing")
    assert not list(store.bundles_root.iterdir())
    with pytest.raises(PermissionError):
        SimulatorStore(tmp_path / "sim").save({})
    with pytest.raises(PermissionError):
        ToolRegistry(tmp_path / "tools").reset()


def test_concurrent_cache_miss_downloads_a_pinned_snapshot_once(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "true")
    calls = []

    def remote(kind, key):
        calls.append(key)
        return {"bundle_id": key, "files": {"index.md": "# publicado"}}

    monkeypatch.setattr(replica_storage, "read", remote)
    store = PersistentOKFStore(tmp_path)
    with ThreadPoolExecutor(max_workers=5) as pool:
        roots = list(pool.map(store.bundle_root, ["imutavel"] * 10))
    assert len(set(roots)) == 1 and calls == ["imutavel"]
    assert (roots[0] / "index.md").read_text() == "# publicado"


def test_origin_unavailable_does_not_enable_tools_from_local_defaults(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "true")

    def offline(*args):
        raise OSError("origin_offline")

    monkeypatch.setattr(replica_storage, "read", offline)
    with pytest.raises(OSError, match="origin_offline"):
        ToolRegistry(tmp_path).enabled_names()


def test_pollers_share_outage_sample_and_recover_after_one_second(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    clock = [0.0]
    calls = []
    monkeypatch.setattr(replica_storage.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(replica_storage, "_next_probe", float("-inf"))
    monkeypatch.setattr(replica_storage, "_origin_ready", False)

    def sometimes_available(*_):
        calls.append(1)
        if len(calls) == 1:
            raise OSError

    monkeypatch.setattr(replica_storage, "read", sometimes_available)

    def poll(_):
        with pytest.raises(OSError, match="unavailable"):
            replica_storage.check_origin()

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(poll, range(20)))
    assert len(calls) == 1
    clock[0] = 1
    replica_storage.check_origin()
    assert len(calls) == 2


def test_historical_markdown_is_copied_byte_for_byte(monkeypatch, tmp_path):
    source = PersistentOKFStore(tmp_path / "owner")
    monkeypatch.setenv("OKF_DATA_ROOT", str(source.root))
    original = source.bundles_root / "v1"
    original.mkdir()
    (original / "index.md").write_bytes(b"# old\r\n\r\n")
    (original / "empty.md").write_bytes(b"")
    payload = replica_storage.source("bundle", "v1")
    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "true")
    monkeypatch.setattr(replica_storage, "read", lambda *args: payload)
    copy = PersistentOKFStore(tmp_path / "reader").bundle_root("v1")
    assert (copy / "index.md").read_bytes() == (original / "index.md").read_bytes()
    assert (copy / "empty.md").read_bytes() == b""


def test_private_transport_bounds_payload_and_rejects_redirects(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    seen = []
    token = uuid4().hex

    class Resource(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            seen.append((self.path, self.headers.get("X-Replica-Key")))
            key = self.path.rsplit("/", 1)[-1]
            status = {"missing": 404, "unavailable": 503, "redirect": 302}.get(key, 200)
            self.send_response(status)
            if key == "redirect":
                self.send_header("Location", "/should-never-be-followed")
            self.end_headers()
            self.wfile.write(
                {
                    "large": b" " * 262145,
                    "invalid": b"[]",
                    "current": b'{"tools":{}}',
                }.get(key, b"{}")
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Resource) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setenv(
            "RUNTIME_REPLICA_STORAGE_URL", f"http://127.0.0.1:{server.server_port}"
        )
        monkeypatch.setenv("RUNTIME_REPLICA_STORAGE_TOKEN", token)
        try:
            assert replica_storage.read("registry", "current") == {"tools": {}}
            for key, expected in [
                ("missing", FileNotFoundError),
                ("unavailable", OSError),
                ("redirect", OSError),
                ("large", ValueError),
                ("invalid", ValueError),
            ]:
                with pytest.raises(expected):
                    replica_storage.read("registry", key)
        finally:
            server.shutdown()
    assert len(seen) == 6 and all(
        path.startswith(replica_storage.PREFIX) and value == token
        for path, value in seen
    )


def test_existing_fixtures_are_read_from_the_requested_portfolio(monkeypatch, tmp_path):
    from simple_agent.services.simulator_store import SimulatorStore, DEFAULT_FIXTURE

    monkeypatch.setenv("SIMULATOR_ROOT", str(tmp_path))
    SimulatorStore().save({**DEFAULT_FIXTURE, "customer_id": "DEFAULT"})
    SimulatorStore.for_portfolio(7).save(
        {**DEFAULT_FIXTURE, "customer_id": "SCOPE-SEVEN"}
    )
    assert replica_storage.source("fixture", "7")["customer_id"] == "SCOPE-SEVEN"
    assert replica_storage.source("fixture", "default")["customer_id"] == "DEFAULT"
    assert "eligibility" not in replica_storage.source("fixture", "7")
