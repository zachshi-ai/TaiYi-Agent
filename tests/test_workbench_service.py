"""Exercise the desktop through the same authenticated routes used by the browser."""
from __future__ import annotations

import base64
import json
import threading
import time

import pytest

from taiyi.gateway import AuthPolicy, GatewayApp, build_gateway
from taiyi.workbench import service

_PREFIX = "/v1/workbench"
_HEADERS = {"Authorization": "Bearer test-secret"}


def _gateway(directory=None):
    return GatewayApp(build_gateway(base_dir=directory), auth=AuthPolicy(("test-secret",)))


def _request(app, path, data=None, *, status=200):
    method = "GET" if data is None else "POST"
    body = "" if data is None else json.dumps(data)
    code, response = app.handle(method, _PREFIX + path, _HEADERS, body)
    assert code == status, (path, response)
    if status >= 400:
        assert response["error"]
    return response


def _file(name, text):
    return {"name": name, "data": base64.b64encode(text.encode()).decode()}


def _start(app, **payload):
    return "/runs/" + _request(app, "/runs", payload, status=202)["id"]


def _finish(app, path, expected="completed"):
    deadline = time.monotonic() + 5
    while True:
        run = _request(app, path)
        if run["state"] not in ("queued", "running"):
            assert run["state"] == expected, run
            return run
        if time.monotonic() >= deadline:
            pytest.fail(f"Task did not settle: {run}")
        time.sleep(0.01)


def _tools(run):
    return [event["tool"] for event in run["events"] if "tool" in event]


def test_auth_applies_before_dispatch_and_body_parsing():
    app = _gateway()
    for method, path in (("GET", "/info"), ("GET", "/runs"), ("POST", "/runs"),
                         ("POST", "/toggle"), ("POST", "/install"),
                         ("POST", "/runs/" + "0" * 32 + "/artifact")):
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            assert app.handle(method, _PREFIX + path, headers, "{")[0] == 401
    info = _request(app, "/info")
    assert not info["persistent"] and info["model"] is None
    assert "extract_actions" in {t["id"] for t in info["tools"] if t["enabled"]}
    assert _request(app, "/runs") == []


def test_meeting_results_survive_restart_support_followup_and_can_be_forgotten(tmp_path):
    app = _gateway(tmp_path)
    path = _start(app, mode="local", workflow="auto", prompt="整理会议并提取行动项，标注负责人、截止时间和来源。",
                  files=[_file("深圳周会.md", "# 产品周会\n- 待办：更新原型，负责人：小何，截止：周五")])
    run = _finish(app, path)
    assert _tools(run) == ["extract_actions", "outline", "save_artifact"]
    assert "小何" in run["answer"] and "周五" in run["answer"]
    assert run["files"] == ["深圳周会.md"]
    assert "更新原型" not in (tmp_path / "audit.jsonl").read_text(encoding="utf-8")

    app = _gateway(tmp_path)
    assert _request(app, "/info")["persistent"]
    assert _request(app, path) == run
    [summary] = _request(app, "/runs")
    assert summary["id"] == run["id"] and summary["state"] == "completed"
    assert not summary.keys() & {"inputs", "answer", "outputs", "events"}
    report = _request(app, path + "/artifact", {"name": "会议行动项.md"})
    assert "第 2 行" in report["content"] and "更新原型" in report["content"]
    assert run["outputs"] == [{"name": report["name"], "size": len(report["content"].encode())}]
    _request(app, path + "/artifact", {"name": "深圳周会.md"}, status=404)

    followup = _start(app, parent_id=run["id"], prompt="原型", workflow="search")
    child = _finish(app, followup)
    assert child["parent_id"] == run["id"] and "深圳周会.md:2" in child["answer"]
    _request(app, followup + "/artifact", {"name": report["name"]}, status=404)
    for task in (followup, path):
        _request(app, task + "/forget", {})
    app = _gateway(tmp_path)
    assert _request(app, "/runs") == []
    _request(app, path, status=404)
    _request(app, path + "/artifact", {"name": report["name"]}, status=404)
    _request(app, "/runs", {"parent_id": run["id"], "prompt": "提取行动项"}, status=400)


def test_restart_marks_unfinished_job_interrupted_without_retry(tmp_path, monkeypatch):
    # Simulate process exit between persisting the submission and the worker starting.
    with monkeypatch.context() as patch:
        patch.setattr(service.Workbench, "_work", lambda *args: None)
        app = _gateway(tmp_path)
        path = _start(app, workflow="outline", files=[_file("计划.md", "# 部署")])
        assert _request(app, path)["state"] == "queued"

    restarted = _gateway(tmp_path)
    run = _finish(restarted, path, "interrupted")
    assert run["error"] and not run["outputs"] and not run["events"]
    [summary] = _request(restarted, "/runs")
    assert summary["id"] == run["id"] and summary["state"] == "interrupted"


def test_table_results_are_consistent_and_failed_jobs_keep_no_partial_outputs():
    app = _gateway()
    table = _file("费用.csv", "部门,金额\n客服,12.5\n 客服,12.5\n研发,2\n客服,7.5\n")
    prompt = "清洗表格并按部门汇总金额，导出明细和分析报告。"
    path = _start(app, prompt=prompt, files=[table])
    run = _finish(app, path)
    assert _tools(run) == ["csv_profile", "csv_clean", "save_artifact", "save_artifact"]
    report = _request(app, path + "/artifact", {"name": "数据分析.md"})
    assert "客服 | 2 | 0 | 20" in report["content"] and "客服 | 2 | 0 | 20" in run["answer"]
    rows = _request(app, path + "/artifact", {"name": "清洗结果-01.csv"})
    assert rows["content"].splitlines() == ["部门,金额", "客服,12.5", "研发,2", "客服,7.5"]

    # The final report collides with an input after the CSV has already been generated.
    path = _start(app, prompt=prompt, files=[table, _file("数据分析.md", "原文件")])
    failed = _finish(app, path, "failed")
    assert failed["error"] and not failed["outputs"] and not failed["answer"]
    _request(app, path + "/artifact", {"name": rows["name"]}, status=404)


def test_recipe_install_toggle_dependencies_execute_uninstall(tmp_path):
    app = _gateway(tmp_path)
    recipe = {
        "version": 1, "id": "find-topic", "name": "查找议题", "description": "检索关键词并附上提纲",
        "steps": [{"tool": "search", "args": {"name": "{{file}}", "query": "{{query}}"}},
                  {"tool": "outline", "args": {"name": "{{file}}"}}],
    }
    payload = dict(workflow=recipe["id"], prompt="上线", files=[_file("计划.md", "# 产品\n周二上线")])
    _request(app, "/install", {"recipe": {**recipe, "steps": [{"tool": "shell", "args": {}}]}}, status=400)
    info = _request(app, "/install", {"recipe": recipe})
    assert info["recipes"] == [dict(recipe, enabled=True)]
    _request(app, "/install", {"recipe": recipe}, status=400)
    _request(app, "/toggle", {"id": recipe["id"], "enabled": False})
    app = _gateway(tmp_path)
    assert not _request(app, "/info")["recipes"][0]["enabled"]
    _request(app, "/runs", payload, status=400)
    _request(app, "/toggle", {"id": recipe["id"], "enabled": True})
    _request(app, "/toggle", {"id": "search", "enabled": False})
    app = _gateway(tmp_path)
    tools = {tool["id"]: tool["enabled"] for tool in _request(app, "/info")["tools"]}
    assert not tools["search"]
    for workflow in ("search", recipe["id"]):
        path = _start(app, **{**payload, "workflow": workflow})
        failed = _finish(app, path, "failed")
        assert failed["error"] and not failed["outputs"] and "search" not in _tools(failed)

    _request(app, "/toggle", {"id": "search", "enabled": True})
    path = _start(app, **payload)
    run = _finish(app, path)
    assert _tools(run) == [recipe["id"], "search", "outline", "save_artifact"]
    report = _request(app, path + "/artifact", {"name": "find-topic.md"})
    assert "计划.md:2" in report["content"] and "周二上线" in report["content"]
    assert not _request(app, "/uninstall", {"id": recipe["id"]})["recipes"]
    _request(_gateway(tmp_path), "/runs", payload, status=400)


def test_cancel_blocks_further_steps_and_active_jobs_cannot_be_forgotten(monkeypatch):
    app = _gateway()
    started, release = threading.Event(), threading.Event()
    execute = service.execute

    def wait_at_first_tool(tool, args, files):
        started.set()
        assert release.wait(5)
        return execute(tool, args, files)

    monkeypatch.setattr(service, "execute", wait_at_first_tool)
    path = _start(app, workflow="meeting", files=[_file("会议.md", "待办：复核")])
    try:
        assert started.wait(5)
        _request(app, path + "/forget", {}, status=400)
        _request(app, "/runs", {"parent_id": _request(app, path)["id"], "prompt": "提取行动项"}, status=400)
        _request(app, path + "/cancel", {})
    finally:
        release.set()
    result = _finish(app, path, "cancelled")
    assert _tools(result) == ["extract_actions"]
    assert not result["answer"] and not result["outputs"]
    _request(app, path + "/forget", {})


def test_invalid_inputs_do_not_create_jobs_or_leak_capacity():
    app = _gateway()
    for body in ("[1]", "{", "true"):
        assert app.handle("POST", _PREFIX + "/runs", _HEADERS, body)[0] == 400
    for payload in (
        {}, {"prompt": 42}, {"prompt": "a" * 24001}, {"workflow": ["table"]},
        {"mode": "unknown"}, {"mode": "agent", "prompt": "整理会议"},
        {"parent_id": "../bad"}, {"files": "a.md"}, {"files": [{}]},
        {"files": [{"name": "a.md", "data": "!!"}]}, {"files": [_file("../a.md", "a")]},
        {"files": [_file("a.txt", "a\x01")]}, {"files": [_file("a.txt", "a"), _file("A.txt", "b")]},
        {"files": [_file(str(i) + ".txt", "a") for i in range(9)]},
    ):
        _request(app, "/runs", payload, status=400)
    _request(app, "/toggle", {"id": "search", "enabled": "false"}, status=400)
    _request(app, "/toggle", {"id": "missing", "enabled": True}, status=400)
    _request(app, "/uninstall", {"id": "missing"}, status=400)
    _request(app, "/runs/" + "1" * 32, status=404)
    assert _request(app, "/runs") == []
    path = _start(app, workflow="outline", files=[_file("a.md", "# 概览")])
    assert "概览" in _finish(app, path)["answer"]


def test_recipe_cannot_bypass_a_governance_rule_for_an_enabled_tool(tmp_path):
    (tmp_path / "search.yaml").write_text("""
id: workspace.search.deny
domain: business
severity: red_line
scenario: workbench
applies_to: ["workbench:search"]
trigger: pre_execution
check: {type: deterministic, match: tool_only}
on_fail: {action: block, message: Search is restricted.}
precedence: 90
owner: workspace
""", encoding="utf-8")
    app = GatewayApp(build_gateway(extra_rules_dirs=(str(tmp_path),)), auth=AuthPolicy(("test-secret",)))
    info = _request(app, "/install", {"recipe": {
        "version": 1, "id": "check-plan", "name": "核查计划", "description": "查找项目的上线日期",
        "steps": [{"tool": "search", "args": {"query": "上线"}}],
    }})
    assert "search" in {t["id"] for t in info["tools"] if t["enabled"]}
    path = _start(app, workflow="check-plan", files=[_file("计划.md", "周五上线")])
    run = _finish(app, path, "failed")
    assert "规则" in run["error"] and _tools(run) == ["check-plan"]
    assert not run["outputs"] and not run["answer"]


def test_follow_up_replaces_the_same_file_but_rejects_case_collisions():
    app = _gateway()
    path = _start(app, workflow="outline", files=[_file("plan.md", "# Monday")])
    parent = _finish(app, path)
    _request(app, "/runs", {"parent_id": parent["id"], "workflow": "outline",
                            "files": [_file("PLAN.md", "# Friday")]}, status=400)
    child = _start(app, parent_id=parent["id"], workflow="outline", files=[_file("plan.md", "# Friday")])
    assert "Friday" in _finish(app, child)["answer"]
    assert "Monday" in _finish(app, path)["answer"]


def test_download_as_office_is_read_only_and_scoped_to_existing_outputs(tmp_path):
    from taiyi.workbench.documents import extract
    app = _gateway(tmp_path)
    path = _start(app, workflow="table", files=[_file("people.csv", "员工,编号\n王琳,0023\n王琳,0023\n")])
    run = _finish(app, path)
    _request(app, path + "/office", {"name": "people.csv"}, status=404)
    for source, target in [("清洗结果-01.csv", "清洗结果-01.xlsx"), ("数据分析.md", "数据分析.docx")]:
        office = _request(app, path + "/office", {"name": source})
        assert office["name"] == target
        _, text = extract(target, base64.b64decode(office["data"], validate=True))
        assert "员工" in text
        if target.endswith("xlsx"):
            assert text.count("0023") == 1
    assert _request(app, path) == run
    _request(app, path + "/forget", {})
    _request(app, path + "/office", {"name": "数据分析.md"}, status=404)
