"""The recipe language can only combine declared, scoped document tools."""
from copy import deepcopy

import pytest

from taiyi.workbench import recipes


def _tool(required, **properties):
    return {"parameters": {"type": "object", "properties": properties,
                           "required": required, "additionalProperties": False}}


_TEXT = {"type": "string"}
_CATALOG = {
    "read_file": _tool(["name"], name=_TEXT, limit={"type": "integer", "minimum": 1, "maximum": 4}),
    "compare_files": _tool(["left", "right"], left=_TEXT, right=_TEXT),
    "search": _tool(["query"], query=_TEXT, name=_TEXT),
    "summarize": _tool(["mode"], mode={"type": "string", "enum": ["short", "long"]}),
    "save_artifact": _tool([]),
}


@pytest.fixture
def recipe(monkeypatch):
    monkeypatch.setattr(recipes, "TOOLS", _CATALOG)
    return {
        "version": 1, "id": "minutes-1", "name": "行动项核查", "description": "查找事项，比较两个版本。",
        "steps": [
            {"tool": "search", "args": {"query": "待办 {{query}}", "name": "{{file}}"}},
            {"tool": "compare_files", "args": {"left": "{{file}}", "right": "{{other}}"}},
        ],
    }


def test_install_makes_clean_detached_copy(recipe):
    recipe["enabled"] = False
    clean = recipes.validate_recipe(recipe, _CATALOG)
    assert clean == {**recipe, "enabled": True}
    recipe["steps"][0]["args"].clear()
    assert clean["steps"][0]["args"] == {"query": "待办 {{query}}", "name": "{{file}}"}
    with pytest.raises(ValueError, match="停用"):
        recipes.run_recipe({**clean, "enabled": False}, "", [], pytest.fail)


@pytest.mark.parametrize("invalid", [
    {"version": True}, {"version": 1.0}, {"id": "a"}, {"id": "2name"}, {"id": "hello "},
    {"id": "../filename"}, {"id": "Code"}, {"id": "x" * 41}, {"id": "summarize"},
    {"id": "meeting"}, {"id": "agent"}, {"id": "outline"}, {"name": "  "},
    {"name": "x\n## heading"}, {"description": "x" * 301}, {"enabled": 1},
    {"steps": []}, {"steps": "x"}, {"steps": [{"tool": "search", "args": {"query": "a"}}] * 9},
    {"script": "do things"},
])
def test_invalid_manifest_rejected(recipe, invalid):
    with pytest.raises(ValueError):
        recipes.validate_recipe({**recipe, **invalid}, _CATALOG)


@pytest.mark.parametrize("step", [
    None, {"tool": "search"}, {"tool": "search", "args": {}, "script": "ignored?"},
    {"tool": "save_artifact", "args": {}}, {"tool": "shell:echo", "args": {}},
    {"tool": "read_file", "args": {"name": "{{file}}", "extra": 1}},
    {"tool": "read_file", "args": {"limit": 3}},
    {"tool": "read_file", "args": {"name": "{{file}}", "limit": False}},
    {"tool": "read_file", "args": {"name": "{{file}}", "limit": 5}},
    {"tool": "read_file", "args": {"name": "{{file}}", "limit": "{{query}}"}},
    {"tool": "read_file", "args": {"name": "../private"}},
    {"tool": "read_file", "args": {"name": " {{file}}"}},
    {"tool": "read_file", "args": {"name": "{{query}}"}},
    {"tool": "search", "args": {"query": ["x"]}},
    {"tool": "search", "args": {"query": "{{file.__class__}}"}},
    {"tool": "search", "args": {"query": "{{user}}"}},
    {"tool": "search", "args": {"query": "{{{query}}}"}},
    {"tool": "summarize", "args": {"mode": "anything"}},
])
def test_step_schema_and_placeholders_are_closed(recipe, step):
    with pytest.raises(ValueError):
        recipes.validate_recipe({**recipe, "steps": [step]}, _CATALOG)


def test_expands_once_preserves_results_and_writes_one_report(recipe):
    calls = []
    original = deepcopy(recipe)
    raw = "第 4 行\n```\n[x](https://example.org)"
    diff = "  旧值\n-原期限\n+新期限\n"

    def invoke(tool, args):
        calls.append((tool, args))
        return {"search": raw, "compare_files": diff, "save_artifact": "ok"}[tool]

    names = ["会议 记录.md", "修改版.md"]
    summary = recipes.run_recipe(recipe, "{{other}}", names, invoke)
    assert recipe == original
    assert calls[0] == ("search", {"query": "待办 {{other}}", "name": names[0]})
    assert calls[1] == ("compare_files", {"left": names[0], "right": names[1]})
    assert len(calls) == 3 and calls[2][0] == "save_artifact"
    report = calls[2][1]
    assert report["name"] == "minutes-1.md"
    assert f"````\n{raw}\n````" in report["content"]
    assert diff in report["content"] and all(name in report["content"] for name in names)
    assert "minutes-1.md" in summary and "新期限" in summary


@pytest.mark.parametrize("names", [[], ["one.md"], ["one.md", "../two"], ["one.md", "a\nb"]])
def test_missing_or_unsafe_file_aborts_before_first_tool_call(recipe, names):
    with pytest.raises(ValueError):
        recipes.run_recipe(recipe, "事项", names, pytest.fail)


def test_validate_expanded_enum_and_literal_file_before_dispatch(recipe):
    recipe["steps"][0]["args"]["name"] = "会议.md"
    recipe["steps"][1] = {"tool": "summarize", "args": {"mode": "{{query}}"}}
    with pytest.raises(ValueError, match="文件"):
        recipes.run_recipe(recipe, "long", ["纪要.md"], pytest.fail)
    with pytest.raises(ValueError, match="选项"):
        recipes.run_recipe(recipe, "unavailable", ["会议.md"], pytest.fail)


def test_interrupted_or_too_large_never_exports_partial_report(recipe, monkeypatch):
    calls = []

    def invoke(tool, args):
        calls.append(tool)
        if tool == "compare_files":
            raise InterruptedError
        return "测" * 200

    with pytest.raises(InterruptedError):
        recipes.run_recipe(recipe, "事项", ["a.txt", "b.txt"], invoke)
    monkeypatch.setattr(recipes, "_REPORT_LIMIT", 500)
    with pytest.raises(ValueError, match="报告"):
        recipes.run_recipe(recipe, "事项", ["a.txt", "b.txt"], invoke)
    assert calls == ["search", "compare_files", "search"]
