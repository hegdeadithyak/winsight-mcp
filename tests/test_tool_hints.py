"""MCP tool annotations: every tool declares what it can do, and none understates it."""

import ast
from pathlib import Path

from winsight import server

SOURCE = Path(server.__file__).read_text(encoding="utf-8")


def hints(name: str) -> dict:
    """A tool's annotations as the protocol sends them (camelCase), the same under MCP SDK 1.x and 2.x."""
    return server.TOOL_HINTS[name].model_dump(by_alias=True, exclude_none=True)


def declared_tools() -> set[str]:
    """Names of the functions decorated with @mcp.tool in server.py."""
    names = set()
    for node in ast.walk(ast.parse(SOURCE)):
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
            for deco in node.decorator_list:
                target = deco.func if isinstance(deco, ast.Call) else deco
                if ast.unparse(target) == "mcp.tool":
                    names.add(node.name)
    return names


def test_every_tool_has_hints_and_uses_its_own():
    tools = declared_tools()
    assert len(tools) == 24
    assert tools == set(server.TOOL_HINTS)
    for name in tools:
        assert f'annotations=TOOL_HINTS["{name}"]' in SOURCE, f"{name} is not annotated with its own hints"


def test_tools_that_act_on_apps_are_never_marked_read_only_or_harmless():
    acting = {"act", "run", "run_route", "run_recipe", "click_at", "key", "type_text", "window", "launch"}
    for name in acting:
        h = hints(name)
        assert h["readOnlyHint"] is False and h["destructiveHint"] is True and h["openWorldHint"] is True, (
            name
        )


def test_read_only_tools_only_look():
    read_only = {n for n in server.TOOL_HINTS if hints(n)["readOnlyHint"]}
    assert read_only == {
        "list_windows",
        "snapshot",
        "find",
        "ocr",
        "read",
        "screenshot",
        "routes",
        "paths",
        "recipes",
        "map",
    }
    for name in read_only:
        h = hints(name)
        assert h["destructiveHint"] is False and h["openWorldHint"] is False, name


def test_menu_peeking_and_local_memory_are_not_read_only():
    for name in ("peek", "explore", "remember_route", "delete_recipe", "forget_map"):
        assert hints(name)["readOnlyHint"] is False, name
