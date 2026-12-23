"""Infinity tools.

Every tool is registered in core/tool_registry.py (schemas are generated from type hints).
This package keeps the old API alive for the rest of the app:

    tools.tool, tools.STATE, tools.TOOLS, tools.get_schemas(...), tools.run_tool(...)

To add a tool: drop a module in this folder (or in plugins/) and decorate a function with @tool.
"""
from core.tool_registry import (   # noqa: F401  (re-exported on purpose)
    registry, tool, STATE, TOOLS, get_schemas, get_all_schemas, run_tool, execute,
)

ACTIVE_TOOLSET = None


def normalize_args(name, args):
    """Argument cleaning (aliases, camelCase, unknown keys) exactly as run_tool applies it."""
    return registry.normalize_args(name, args)


def _bootstrap():
    # Must stay at the bottom of this file: tool modules do `from . import tool, STATE`.
    import os
    import config
    try:
        from core import mcp_client
        mcp_client.install(registry, lazy=True, config_path=getattr(config, "MCP_CONFIG_PATH", None))
    except ImportError:
        pass
    except Exception as e:             # MCP is optional: never block the local tools
        registry.load_errors["mcp"] = f"{type(e).__name__}: {e}"
    plugins = getattr(config, "PLUGINS_DIR", "")
    registry.discover(__name__, extra_paths=[plugins] if plugins and os.path.isdir(plugins) else [])
    registry.apply_config({"disabled_tools": getattr(config, "DISABLED_TOOLS", []),
                           "disabled_categories": getattr(config, "DISABLED_TOOL_CATEGORIES", [])})


_bootstrap()
