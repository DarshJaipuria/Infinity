"""Standalone verification suite for Infinity's unified ToolRegistry & MCP client.

Run from the Infinity-main folder:
    python test_registry.py              # verifies local tools + MCP config (skips launching MCP servers)
    python test_registry.py --with-mcp   # also attempts to connect to enabled servers in mcp_servers.json
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WITH_MCP = "--with-mcp" in sys.argv
if not WITH_MCP:
    os.environ["INFINITY_NO_MCP"] = "1"

PASS = "[PASS]"
FAIL = "[FAIL]"
WARN = "[WARN]"


def main() -> int:
    failures = 0

    def check(condition: bool, ok_msg: str, fail_msg: str) -> None:
        nonlocal failures
        if condition:
            print(f"{PASS} {ok_msg}")
        else:
            print(f"{FAIL} {fail_msg}")
            failures += 1

    print("=" * 64)
    print(" Infinity Phase 4 Verification (ToolRegistry + Plugins + MCP)")
    print("=" * 64)

    # 1. Confirm obsolete legacy files were cleaned up
    legacy_leftovers = [
        p for p in ("functions", "tools_schema", "global_tools.json", "classes.py", "utils.py")
        if (ROOT / p).exists()
    ]
    check(
        not legacy_leftovers,
        "Legacy files cleanly removed (functions/, tools_schema/, global_tools.json, classes.py, utils.py).",
        f"Legacy items still present: {', '.join(legacy_leftovers)}",
    )

    # 2. Load unified registry
    try:
        import tools
        reg = tools.registry
        reg.ensure_ready()
        check(len(reg) > 0, f"Loaded {len(reg)} tools across {len(reg.categories())} categories.", "Registry loaded 0 tools.")
    except Exception as e:
        print(f"{FAIL} Could not import tools package: {type(e).__name__}: {e}")
        return 1

    # 3. Check load errors & duplicates
    if reg.load_errors:
        for mod, err in reg.load_errors.items():
            print(f"{WARN} Module load warning: {mod} -> {err}")
    check(
        len(reg.load_errors) == 0,
        "Zero tool module load errors.",
        f"{len(reg.load_errors)} tool module(s) failed to load (see warnings above).",
    )
    check(
        len(reg.duplicates) == 0,
        "Zero duplicate tool names detected.",
        f"Duplicate tool names found: {reg.duplicates}",
    )

    # 4. Validate every auto-generated JSON schema
    invalid = reg.validate_all()
    if invalid:
        for name, probs in invalid.items():
            print(f"       invalid schema '{name}': {'; '.join(probs)}")
    check(
        not invalid,
        f"All {len(reg)} tool schemas are valid OpenAI/Ollama JSON schemas.",
        f"{len(invalid)} tool schema(s) failed validation.",
    )

    # 5. Verify skills resolve every tool they reference
    try:
        import skills
        missing_by_skill = {}
        for sname, sk in skills.SKILLS.items():
            missing = [t for t in sk.tools if reg.resolve(t) is None]
            if missing:
                missing_by_skill[sname] = missing
        check(
            not missing_by_skill,
            f"All {len(skills.SKILLS)} skills resolve 100% of their tools.",
            f"Missing tools in skills: {missing_by_skill}",
        )
    except Exception as e:
        print(f"{WARN} Could not import skills (missing optional package?): {type(e).__name__}: {e}")

    # 6. Verify core/agent.py direct tools all exist and plugins category is wired
    agent_src = (ROOT / "core" / "agent.py").read_text(encoding="utf-8")
    m = re.search(r"control_schemas\s*=\s*tools\.get_schemas\(\[(.*?)\]\)", agent_src, re.S)
    agent_tools = re.findall(r'"([^"]+)"', m.group(1)) if m else []
    missing_agent = [t for t in agent_tools if reg.resolve(t) is None]
    check(
        bool(agent_tools) and not missing_agent,
        f"All {len(agent_tools)} direct tools in core/agent.py resolve cleanly.",
        f"Missing agent direct tools: {missing_agent}",
    )
    check(
        '"plugins"' in agent_src,
        "core/agent.py exposes the 'plugins' category to the LLM.",
        "core/agent.py does not include 'plugins' category in schemas.",
    )

    # 7. Verify legacy aliases point to valid registered tools
    broken_aliases = {a: t for a, t in reg._aliases.items() if reg.resolve(t) is None}
    check(
        not broken_aliases,
        f"All {len(reg._aliases)} legacy aliases point to live tools.",
        f"Broken legacy aliases: {broken_aliases}",
    )

    # 8. Test isolated @tool schema generation, arg normalization, and safe error handling
    from core.tool_registry import ToolRegistry

    iso = ToolRegistry()

    @iso.tool(category="plugins", aliases=("sum_two",))
    def demo_add(first_number: int, second_number: int = 10) -> int:
        """Add two integers together.

        Args:
            first_number: The first number.
            second_number: Optional second number.
        """
        return first_number + second_number

    schemas = iso.get_schemas(categories=["plugins"])
    check(
        len(schemas) == 1 and schemas[0]["function"]["name"] == "demo_add",
        "Auto-generated Pydantic schema from @tool decorator works.",
        f"Unexpected isolated schema output: {schemas}",
    )
    res_ok = iso.execute("sum_two", {"firstNumber": "5", "extraUnused": "ignored"})
    check(
        res_ok == "15",
        "Alias resolution, camelCase arg normalization, and type coercion work (5 + 10 = 15).",
        f"Expected '15', got {res_ok!r}",
    )
    res_err = iso.execute("demo_add", {"first_number": "not-an-int"})
    check(
        isinstance(res_err, str) and res_err.startswith("Error:"),
        "Invalid arguments return a clean error string instead of crashing.",
        f"Unexpected validation response: {res_err!r}",
    )
    res_unk = iso.execute("demo_ad", {})
    check(
        "Did you mean: demo_add" in res_unk,
        "Unknown tool calls return helpful fuzzy suggestions.",
        f"Unexpected unknown-tool response: {res_unk!r}",
    )

    # 9. Check MCP config parsing & optional live connection
    try:
        from core import mcp_client
    except ImportError:
        print(f"{PASS} MCP is archived (core/mcp_client.py not present) - skipped cleanly.")
        mcp_client = None

    if mcp_client is not None:
        cfgs, _settings = mcp_client.load_config()
        enabled = [c.name for c in cfgs if c.enabled]
        check(
            (ROOT / "mcp_servers.json").is_file(),
            f"mcp_servers.json parsed cleanly ({len(cfgs)} server(s) defined, {len(enabled)} enabled).",
            "mcp_servers.json is missing.",
        )
        if WITH_MCP:
            if not mcp_client.MCP_AVAILABLE:
                print(f"{WARN} --with-mcp passed, but 'mcp' package is not installed (run: pip install mcp).")
            elif not enabled:
                print(f"{WARN} --with-mcp passed, but no servers are enabled in mcp_servers.json.")
            else:
                st = mcp_client.manager.start()
                print("MCP connection status:", st)
                mcp_tools = reg.get_schemas(categories=["mcp"])
                print(f"MCP tools discovered: {len(mcp_tools)}")
                ok_mcp = all(st.get(name, "").startswith("connected") for name in enabled)
                check(ok_mcp, "All enabled MCP servers connected cleanly.", f"MCP connection issues: {st}")
                mcp_client.manager.stop()

    print("-" * 64)
    if failures == 0:
        print("ALL CHECKS PASSED. Infinity is ready to run!")
        return 0
    print(f"FINISHED WITH {failures} FAILURE(S). Review the [FAIL] lines above.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
