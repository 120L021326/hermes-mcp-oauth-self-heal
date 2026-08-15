"""Recover MCP OAuth providers whose AnyIO lock survived transport teardown.

Hermes keeps one OAuth provider per MCP server so token refresh state is shared
across reconnects.  MCP Python SDK 1.x can leave the provider's AnyIO lock held
when an HTTP auth generator is cancelled while it is yielding a network
request.  Reusing that provider makes every later reconnect time out.

This user plugin wraps the manager at process startup.  On the next transport
construction, a still-locked cached provider is detached from the in-memory
cache and rebuilt from the existing token storage.  No token or client file is
removed, and healthy providers retain Hermes' normal cache behaviour.
"""

from __future__ import annotations

import logging
from types import MethodType
from typing import Any, Callable


logger = logging.getLogger(__name__)

_PATCH_MARKER = "_mcp_oauth_self_heal_patch_v1"


def _provider_lock_is_held(provider: Any) -> bool:
    """Return whether *provider* exposes a currently-held OAuth context lock."""
    context = getattr(provider, "context", None)
    lock = getattr(context, "lock", None)
    locked = getattr(lock, "locked", None)
    if not callable(locked):
        return False
    try:
        return bool(locked())
    except Exception:
        logger.debug("Could not inspect MCP OAuth provider lock", exc_info=True)
        return False


def _detach_provider_preserving_tokens(
    manager: Any,
    server_name: str,
    provider: Any,
) -> bool:
    """Detach one cached provider while deliberately leaving disk state alone.

    This mirrors the cache portion of ``MCPOAuthManager.remove`` but must not
    call that method: ``remove`` also deletes the server's saved OAuth tokens.
    Return False when a future Hermes version no longer exposes the compatible
    cache shape, allowing the original provider to remain in use rather than
    risking destructive or undefined behaviour.
    """
    entries_lock = getattr(manager, "_entries_lock", None)
    entries = getattr(manager, "_entries", None)
    key_fn = getattr(manager, "_key", None)
    if entries_lock is None or not isinstance(entries, dict) or not callable(key_fn):
        logger.warning(
            "MCP OAuth self-heal is incompatible with this Hermes manager; "
            "leaving provider '%s' unchanged",
            server_name,
        )
        return False

    try:
        key = key_fn(server_name)
        with entries_lock:
            entry = entries.get(key)
            if entry is None or getattr(entry, "provider", None) is not provider:
                return False
            entry.provider = None
        return True
    except Exception:
        logger.warning(
            "MCP OAuth self-heal could not detach provider '%s'; "
            "leaving saved tokens and cache untouched",
            server_name,
            exc_info=True,
        )
        return False


def _install_patch(manager: Any) -> bool:
    """Install the idempotent manager wrapper.  Exposed for isolated tests."""
    if getattr(manager, _PATCH_MARKER, False):
        return True

    original: Callable[..., Any] | None = getattr(
        manager, "get_or_build_provider", None
    )
    if not callable(original):
        logger.warning(
            "MCP OAuth self-heal is inactive: Hermes manager has no "
            "get_or_build_provider method"
        )
        return False

    def healing_get_or_build_provider(
        self: Any,
        server_name: str,
        server_url: str,
        oauth_config: dict | None,
    ) -> Any:
        provider = original(server_name, server_url, oauth_config)
        if provider is None or not _provider_lock_is_held(provider):
            return provider

        if not _detach_provider_preserving_tokens(self, server_name, provider):
            return provider

        logger.warning(
            "MCP OAuth '%s': stale locked provider detected during reconnect; "
            "rebuilding in-memory provider while preserving saved tokens",
            server_name,
        )
        replacement = original(server_name, server_url, oauth_config)
        if replacement is provider:
            logger.error(
                "MCP OAuth '%s': provider rebuild unexpectedly reused the stale object",
                server_name,
            )
        return replacement

    try:
        manager.get_or_build_provider = MethodType(
            healing_get_or_build_provider, manager
        )
        setattr(manager, _PATCH_MARKER, True)
    except Exception:
        logger.warning(
            "MCP OAuth self-heal could not wrap the Hermes manager",
            exc_info=True,
        )
        return False

    logger.info(
        "MCP OAuth self-heal enabled: stale providers will be rebuilt without "
        "deleting saved tokens"
    )
    return True


def register(ctx: Any) -> None:
    """Hermes user-plugin entry point."""
    del ctx  # Registration itself needs no tools, hooks, or plugin-owned state.
    from tools.mcp_oauth_manager import get_manager

    _install_patch(get_manager())

