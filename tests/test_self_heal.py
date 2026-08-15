from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import importlib.util


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "mcp_oauth_self_heal_under_test", PLUGIN_ROOT / "__init__.py"
)
assert SPEC is not None and SPEC.loader is not None
PLUGIN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PLUGIN)


class FakeLock:
    def __init__(self, held: bool):
        self.held = held

    def locked(self) -> bool:
        return self.held


class FakeProvider:
    def __init__(self, held: bool):
        self.context = type("Context", (), {"lock": FakeLock(held)})()


@dataclass
class FakeEntry:
    provider: FakeProvider | None
    token_sentinel: object


class FakeEntriesLock:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeManager:
    def __init__(self, provider: FakeProvider):
        self.key = ("profile-home", "dida365")
        self.entry = FakeEntry(provider=provider, token_sentinel=object())
        self._entries = {self.key: self.entry}
        self._entries_lock = FakeEntriesLock()
        self.calls = 0

    def _key(self, server_name: str):
        assert server_name == "dida365"
        return self.key

    def get_or_build_provider(self, server_name, server_url, oauth_config):
        self.calls += 1
        if self.entry.provider is None:
            self.entry.provider = FakeProvider(held=False)
        return self.entry.provider


def test_healthy_provider_keeps_normal_cache_identity():
    original = FakeProvider(held=False)
    manager = FakeManager(original)
    token_sentinel = manager.entry.token_sentinel

    assert PLUGIN._install_patch(manager) is True
    result = manager.get_or_build_provider("dida365", "https://example.test", {})

    assert result is original
    assert manager.calls == 1
    assert manager.entry.token_sentinel is token_sentinel


def test_locked_provider_is_rebuilt_without_touching_token_state():
    stale = FakeProvider(held=True)
    manager = FakeManager(stale)
    token_sentinel = manager.entry.token_sentinel

    assert PLUGIN._install_patch(manager) is True
    result = manager.get_or_build_provider("dida365", "https://example.test", {})

    assert result is not stale
    assert result.context.lock.locked() is False
    assert manager.entry.provider is result
    assert manager.calls == 2
    assert manager.entry.token_sentinel is token_sentinel


def test_patch_install_is_idempotent():
    manager = FakeManager(FakeProvider(held=True))

    assert PLUGIN._install_patch(manager) is True
    assert PLUGIN._install_patch(manager) is True
    result = manager.get_or_build_provider("dida365", "https://example.test", {})

    assert result.context.lock.locked() is False
    assert manager.calls == 2


def test_incompatible_cache_shape_fails_open_without_rebuilding():
    stale = FakeProvider(held=True)

    class FutureManager:
        def __init__(self):
            self.calls = 0

        def get_or_build_provider(self, server_name, server_url, oauth_config):
            self.calls += 1
            return stale

    manager = FutureManager()
    assert PLUGIN._install_patch(manager) is True

    assert manager.get_or_build_provider("dida365", "https://example.test", {}) is stale
    assert manager.calls == 1

