"""Recover MCP OAuth providers whose AnyIO lock survived transport teardown.

Hermes keeps one OAuth provider per MCP server so token refresh state is shared
across reconnects.  MCP Python SDK 1.x can leave the provider's AnyIO lock held
when an HTTP auth generator is cancelled while it is yielding a network
request.  Reusing that provider makes every later reconnect time out.

This user plugin wraps the manager at process startup.  On the next transport
construction, a still-locked cached provider is evicted through Hermes'
public, token-preserving cache API and rebuilt from existing token storage.
No token or client file is removed, and healthy providers retain Hermes'
normal cache behaviour.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from types import MethodType
from typing import Any

logger = logging.getLogger(__name__)

_PATCH_MARKER = "_mcp_oauth_self_heal_patch_v2"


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

    evict: Callable[..., Any] | None = getattr(manager, "evict", None)
    if not callable(evict):
        logger.warning(
            "MCP OAuth self-heal is inactive: this Hermes version has no "
            "token-preserving MCPOAuthManager.evict method"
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

        try:
            evict(server_name)
        except Exception:
            logger.warning(
                "MCP OAuth self-heal could not evict stale provider '%s'; "
                "leaving saved tokens untouched",
                server_name,
                exc_info=True,
            )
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
