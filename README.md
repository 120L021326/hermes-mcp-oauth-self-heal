# Hermes MCP OAuth Self-Heal

Temporary compatibility plugin for Hermes Agent OAuth-backed HTTP MCP servers
that become permanently unavailable after an AnyIO auth-flow lock is left held
during transport teardown.

The plugin detects a held OAuth provider lock when Hermes next constructs a
transport, calls the public token-preserving `MCPOAuthManager.evict()` cache
API, and lets Hermes rebuild the provider from its existing on-disk OAuth
state. It never calls `MCPOAuthManager.remove()` and does not delete token or
client files.

## Status

`v1.0.0` is the stable interim compatibility release for Hermes Agent 0.20.1.
Remove it after upgrading to the first Hermes Agent release that includes the
upstream lifecycle fix linked below.

This is an interim workaround until
[NousResearch/hermes-agent#84963](https://github.com/NousResearch/hermes-agent/pull/84963)
is merged and included in a Hermes Agent release. It is not a replacement for
the upstream lifecycle fix.

Minimum validated Hermes version: **0.20.1**. Older versions without the public
`MCPOAuthManager.evict()` method are left unchanged and the plugin logs that it
is inactive.

## Install

```shell
hermes plugins install 120L021326/hermes-mcp-oauth-self-heal --enable
```

Restart every running Hermes gateway process after installing or updating the
plugin. A successful startup includes:

```text
MCP OAuth self-heal enabled: stale providers will be rebuilt without deleting saved tokens
```

When recovery is needed, the plugin emits:

```text
stale locked provider detected during reconnect; rebuilding in-memory provider while preserving saved tokens
```

## Remove after the upstream release

Once a Hermes release containing #84963 is installed, first disable the plugin
and observe the native implementation before uninstalling it:

```shell
hermes plugins disable mcp-oauth-self-heal
hermes plugins remove mcp-oauth-self-heal
```

## Security and compatibility

- The plugin runs in-process, like every native Hermes plugin.
- It registers no tools, commands, hooks, capabilities, or environment values.
- It uses only `get_or_build_provider()` and `evict()` on the OAuth manager.
- It fails open when lock state cannot be inspected or eviction fails.
- It never falls back to Hermes private cache fields.

## Development

Run the checks with the Python environment used by Hermes:

```shell
python -m pytest -q
ruff check .
python -m py_compile __init__.py tests/test_self_heal.py
hermes plugins doctor --ci .
```

## License

MIT
