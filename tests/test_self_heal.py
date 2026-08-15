from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "mcp_oauth_self_heal_under_test", PLUGIN_ROOT / "__init__.py"
)
assert SPEC is not None and SPEC.loader is not None
PLUGIN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PLUGIN)


class FakeLock:
    def __init__(self, held: bool, *, inspection_error: bool = False):
        self.held = held
        self.inspection_error = inspection_error

    def locked(self) -> bool:
        if self.inspection_error:
            raise RuntimeError("inspection failed")
        return self.held


class FakeProvider:
    def __init__(self, held: bool, *, inspection_error: bool = False):
        lock = FakeLock(held, inspection_error=inspection_error)
        self.context = type("Context", (), {"lock": lock})()


class FakeManager:
    """Public-shape manager double; intentionally exposes no private cache fields."""

    def __init__(
        self,
        provider: FakeProvider,
        *,
        token_file: Path | None = None,
        evict_error: bool = False,
    ) -> None:
        self.provider = provider
        self.token_file = token_file
        self.evict_error = evict_error
        self.calls = 0
        self.evictions = 0
        self.remove_calls = 0

    def get_or_build_provider(
        self,
        server_name: str,
        server_url: str,
        oauth_config: dict[str, Any] | None,
    ) -> FakeProvider:
        del server_url, oauth_config
        assert server_name == "dida365"
        self.calls += 1
        if self.provider is None:
            self.provider = FakeProvider(held=False)
        return self.provider

    def evict(self, server_name: str) -> None:
        assert server_name == "dida365"
        self.evictions += 1
        if self.evict_error:
            raise RuntimeError("eviction failed")
        self.provider = None

    def remove(self, server_name: str) -> None:
        self.remove_calls += 1
        raise AssertionError(f"destructive remove called for {server_name}")


def _call(manager: Any) -> Any:
    return manager.get_or_build_provider(
        "dida365", "https://example.test/mcp", {"timeout": 30}
    )


def test_healthy_provider_keeps_normal_cache_identity() -> None:
    original = FakeProvider(held=False)
    manager = FakeManager(original)

    assert PLUGIN._install_patch(manager) is True
    result = _call(manager)

    assert result is original
    assert manager.calls == 1
    assert manager.evictions == 0
    assert manager.remove_calls == 0


def test_locked_provider_is_evicted_and_rebuilt() -> None:
    stale = FakeProvider(held=True)
    manager = FakeManager(stale)

    assert PLUGIN._install_patch(manager) is True
    result = _call(manager)

    assert result is not stale
    assert result.context.lock.locked() is False
    assert manager.calls == 2
    assert manager.evictions == 1
    assert manager.remove_calls == 0


def test_token_file_is_byte_and_timestamp_identical_after_rebuild(
    tmp_path: Path,
) -> None:
    token_file = tmp_path / "mcp-tokens" / "dida365.json"
    token_file.parent.mkdir()
    token_file.write_bytes(b'{"access_token":"sentinel","refresh_token":"keep"}')
    os.utime(token_file, ns=(1_700_000_000_000_000_000,) * 2)
    before_bytes = token_file.read_bytes()
    before_stat = token_file.stat()
    manager = FakeManager(FakeProvider(held=True), token_file=token_file)

    assert PLUGIN._install_patch(manager) is True
    result = _call(manager)

    after_stat = token_file.stat()
    assert result.context.lock.locked() is False
    assert token_file.read_bytes() == before_bytes
    assert after_stat.st_mtime_ns == before_stat.st_mtime_ns
    assert after_stat.st_size == before_stat.st_size
    assert manager.remove_calls == 0


def test_patch_install_is_idempotent() -> None:
    manager = FakeManager(FakeProvider(held=True))

    assert PLUGIN._install_patch(manager) is True
    wrapped = manager.get_or_build_provider
    assert PLUGIN._install_patch(manager) is True
    assert manager.get_or_build_provider == wrapped

    result = _call(manager)
    assert result.context.lock.locked() is False
    assert manager.calls == 2
    assert manager.evictions == 1


def test_missing_public_evict_disables_plugin_without_wrapping() -> None:
    stale = FakeProvider(held=True)

    class OldManager:
        def __init__(self) -> None:
            self.calls = 0

        def get_or_build_provider(self, server_name, server_url, oauth_config):
            del server_name, server_url, oauth_config
            self.calls += 1
            return stale

    manager = OldManager()
    original = manager.get_or_build_provider

    assert PLUGIN._install_patch(manager) is False
    assert manager.get_or_build_provider == original
    assert _call(manager) is stale
    assert manager.calls == 1


def test_evict_failure_returns_original_provider_without_rebuild() -> None:
    stale = FakeProvider(held=True)
    manager = FakeManager(stale, evict_error=True)

    assert PLUGIN._install_patch(manager) is True
    assert _call(manager) is stale
    assert manager.calls == 1
    assert manager.evictions == 1
    assert manager.remove_calls == 0


def test_lock_inspection_failure_fails_open() -> None:
    original = FakeProvider(held=True, inspection_error=True)
    manager = FakeManager(original)

    assert PLUGIN._install_patch(manager) is True
    assert _call(manager) is original
    assert manager.calls == 1
    assert manager.evictions == 0


def test_real_hermes_manager_evict_rebuilds_and_preserves_token_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager_module = pytest.importorskip("tools.mcp_oauth_manager")
    constants_module = pytest.importorskip("hermes_constants")
    monkeypatch.setattr(constants_module, "get_hermes_home", lambda: tmp_path)

    token_file = tmp_path / "mcp-tokens" / "dida365.json"
    token_file.parent.mkdir()
    token_file.write_bytes(b'{"access_token":"sentinel","refresh_token":"keep"}')
    os.utime(token_file, ns=(1_700_000_000_000_000_000,) * 2)
    before = (token_file.read_bytes(), token_file.stat().st_mtime_ns)

    stale = FakeProvider(held=True)
    healthy = FakeProvider(held=False)
    providers = iter((stale, healthy))
    manager = manager_module.MCPOAuthManager()
    monkeypatch.setattr(
        manager,
        "_build_provider",
        lambda server_name, entry: next(providers),
    )

    first = manager.get_or_build_provider(
        "dida365", "https://example.test/mcp", {"timeout": 30}
    )
    assert first is stale
    assert PLUGIN._install_patch(manager) is True

    replacement = _call(manager)

    assert replacement is healthy
    assert replacement.context.lock.locked() is False
    assert (token_file.read_bytes(), token_file.stat().st_mtime_ns) == before
