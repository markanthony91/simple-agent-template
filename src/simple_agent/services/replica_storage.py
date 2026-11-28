"""Private, read-only access from execution replicas to the Runtime volume owner."""

import hmac
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


PREFIX = "/internal/replica-storage/"
KEY = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,119}")
FIXTURE = re.compile(r"[1-9][0-9]{0,17}")


def worker_only():
    return os.getenv("OSS_RUNTIME_WORKER_ONLY") == "true"


def valid_token(supplied):
    expected = os.getenv("RUNTIME_REPLICA_STORAGE_TOKEN", "")
    return (
        len(expected) >= 32
        and expected != os.getenv("OSS_RUNTIME_API_TOKEN")
        and hmac.compare_digest(expected.encode(), supplied.encode())
    )


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read(resource, key):
    base = os.environ.get("RUNTIME_REPLICA_STORAGE_URL", "").rstrip("/")
    url = urlsplit(base)
    token = os.getenv("RUNTIME_REPLICA_STORAGE_TOKEN", "")
    if (
        not valid_token(token)
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.path
        or url.query
        or url.fragment
        or not (
            url.scheme == "https"
            or (
                url.scheme == "http"
                and (
                    url.hostname in {"127.0.0.1", "::1", "localhost"}
                    or url.hostname.endswith(".railway.internal")
                )
            )
        )
        or resource not in {"bundle", "active", "registry", "fixture"}
        or not KEY.fullmatch(key)
    ):
        raise ValueError("invalid_replica_storage_configuration")
    req = Request(
        base + PREFIX + resource + "/" + key, headers={"X-Replica-Key": token}
    )
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(
            req, timeout=8
        ) as response:
            limit = 64 * 1024 * 1024 if resource == "bundle" else 256 * 1024
            payload = response.read(limit + 1)
            if len(payload) > limit:
                raise ValueError("replica_storage_size_limit")
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError("invalid_replica_storage_response")
            return data
    except HTTPError as exc:
        if exc.code == 404:
            raise FileNotFoundError("replica_storage_item_missing") from None
        raise OSError("replica_storage_unavailable") from None


_health_lock = threading.Lock()
_next_probe = float("-inf")
_origin_ready = False


def check_origin():
    # All local workers share one positive or negative sample per second.
    global _next_probe, _origin_ready
    with _health_lock:
        if time.monotonic() >= _next_probe:
            try:
                read("registry", "current")
                _origin_ready = True
            except (OSError, ValueError):
                _origin_ready = False
            _next_probe = time.monotonic() + 1
        if not _origin_ready:
            raise OSError("replica_storage_unavailable")


def source(resource, key):
    from simple_agent.services.okf_store import PersistentOKFStore
    from simple_agent.services.simulator_store import SimulatorStore

    if worker_only() or not KEY.fullmatch(key):
        raise FileNotFoundError
    if resource == "bundle":
        store = PersistentOKFStore()
        root = store.bundle_root(key)
        if root.name != key or (store.bundles_root / key).is_symlink():
            raise ValueError("invalid_snapshot")
        return {
            "bundle_id": key,
            "files": store._normalize_files(
                store._root_files(root, preserve_bytes=True), published_copy=True
            ),
        }
    if resource == "active" and key == "current":
        return PersistentOKFStore().active_metadata()
    if resource == "fixture":
        root = Path(os.getenv("SIMULATOR_ROOT", "/data/simulator")).resolve()
        if key == "default":
            folder = root
        elif FIXTURE.fullmatch(key):
            folder = root / "portfolios" / key
        else:
            raise FileNotFoundError
        fixture = folder / "customer.json"
        if fixture.resolve() != fixture or not fixture.is_file():
            raise FileNotFoundError
        return SimulatorStore(
            folder, create_default=False, policy_only=key not in {"default", "1"}
        ).load()
    if resource == "registry" and key == "current":
        path = (
            Path(os.getenv("TOOL_REGISTRY_ROOT", "/data/tools")).resolve()
            / "registry.json"
        )
        if path.is_symlink():
            raise ValueError("invalid_registry")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("tools"), dict):
            raise ValueError("invalid_registry")
        return payload
    raise FileNotFoundError
