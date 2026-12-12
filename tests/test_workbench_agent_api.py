"""Work through the authenticated GatewayApp. Only the model endpoint is a fixture."""
from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from taiyi.gateway import AuthPolicy, GatewayApp, build_gateway
from taiyi.llm.live import OpenAICompatProvider

_ROOT = "/v1/workbench"
_AUTH = {"Authorization": "Bearer test-desktop-auth"}
_ENDPOINT = "https://provider.example/v1"
_KEY = "fixture-provider-secret"
_REASONING = "transient-reasoning-marker"
_DOC = "本次评审.md"
_MARKER = "待办标签 AX718"
_REPORT = "# 评审行动项\n\n- 补充验收记录（来源第 2 行）\n"
_RECIPE = {
    "version": 1, "id": "read-notes", "name": "评审记录", "description": "读取评审资料",
    "steps": [{"tool": "read_file", "args": {"name": "{{file}}"}}],
}


def _app(folder, handler=None, endpoint=_ENDPOINT):
    provider = OpenAICompatProvider(
        endpoint, model="fixture-agent", api_key=_KEY,
        transport=httpx.MockTransport(handler) if handler else None, timeout=5,
    )
    return GatewayApp(build_gateway(base_dir=folder, provider=provider), auth=AuthPolicy(("test-desktop-auth",)))


def _request(app, path, data=None, status=200):
    method = "GET" if data is None else "POST"
    code, body = app.handle(method, _ROOT + path, _AUTH, json.dumps(data) if data is not None else "")
    assert code == status, (path, body)
    encoded = json.dumps(body, ensure_ascii=False)
    assert _KEY not in encoded and _REASONING not in encoded
    return body


def _submission(**changes):
    text = f"项目评审\n{_MARKER} 补充验收记录"
    return {
        "prompt": "请读取评审记录并导出报告", "mode": "agent", "workflow": "auto",
        "expected_endpoint": _ENDPOINT,
        "files": [{"name": _DOC, "data": base64.b64encode(text.encode()).decode()}],
        **changes,
    }


def _start(app, **changes):
    return _request(app, "/runs", _submission(**changes), 202)["id"]


def _wait(app, job, state="completed"):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = _request(app, "/runs/" + job)
        if result["state"] not in ("queued", "running"):
            assert result["state"] == state, result
            return result
        time.sleep(0.015)
    pytest.fail(f"job {job} did not settle")


def _call(key, tool, **args):
    return {"type": "function", "id": key, "function": {
        "name": tool, "arguments": json.dumps(args, ensure_ascii=False),
    }}


def _response(*calls, text=None):
    msg = {"role": "assistant", "content": text, "reasoning_content": _REASONING}
    if calls:
        msg["tool_calls"] = list(calls)
    return {"choices": [{"message": msg}]}


def _reply(*calls, text=None):
    return httpx.Response(200, json=_response(*calls, text=text))


def _assert_private(folder):
    for path in folder.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for private in (_KEY, _REASONING, "test-desktop-auth"):
                assert private.encode() not in data, path


def test_real_http_document_loop_history_and_export_after_restart(tmp_path):
    requests = []
    responses = [
        _response(_call("inventory", "list_files"), _call("read", "read_file", name=_DOC)),
        _response(_call("save", "save_artifact", name="评审行动项.md", content=_REPORT)),
        _response(text="已生成评审行动项。"),
        _response(_call("cite", "search", query="AX718")),
        _response(text="见本次评审.md 第 2 行。"),
    ]

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), body))
            raw = json.dumps(responses[len(requests) - 1]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1"
            app = _app(tmp_path, endpoint=url)
            assert _request(app, "/info")["base_url"] == url
            first = _start(app, expected_endpoint=url)
            done = _wait(app, first)
            assert done["answer"] == "已生成评审行动项。"
            assert done["outputs"] == [{"name": "评审行动项.md", "size": len(_REPORT.encode())}]
            assert [e["tool"] for e in done["events"] if "tool" in e] == [
                "list_files", "read_file", "save_artifact",
            ]
            assert _REPORT not in str(done["events"])

            app = _app(tmp_path, endpoint=url)
            export = _request(app, f"/runs/{first}/artifact", {"name": "评审行动项.md"})
            assert export["content"] == _REPORT
            second = _start(app, expected_endpoint=url, parent_id=first, files=[], prompt="出处在哪一行？")
            follow = _wait(app, second)
            assert follow["parent_id"] == first and follow["files"] == [_DOC]
            assert follow["answer"] == "见本次评审.md 第 2 行。"
            summaries = _request(app, "/runs")
            assert {s["id"] for s in summaries} == {first, second}
            assert all("answer" not in s and "events" not in s for s in summaries)
            _request(app, f"/runs/{second}/artifact", {"name": "评审行动项.md"}, 404)
            assert app.gateway.runtime.audit.verify()[0]
        finally:
            server.shutdown()
            thread.join(timeout=5)

    assert len(requests) == len(responses)
    for path, authorization, body in requests:
        assert path == "/v1/chat/completions" and authorization == f"Bearer {_KEY}"
        assert body["model"] == "fixture-agent" and _KEY not in str(body)
    turns = [body["messages"] for _, _, body in requests]
    assert _DOC in turns[0][-1]["content"] and _MARKER not in str(turns[0])
    assert turns[1][-3]["reasoning_content"] == _REASONING
    assert [msg["tool_call_id"] for msg in turns[1][-2:]] == ["inventory", "read"]
    assert _MARKER in turns[1][-1]["content"]
    assert turns[2][-1]["tool_call_id"] == "save"
    assert turns[3][1:3] == [{"role": "user", "content": _submission()["prompt"]},
                             {"role": "assistant", "content": done["answer"]}]
    assert _REASONING not in str(turns[3]) and _MARKER not in str(turns[3])
    assert _MARKER in turns[4][-1]["content"]
    _assert_private(tmp_path)
    assert _MARKER not in (tmp_path / "audit.jsonl").read_text(encoding="utf-8")


def test_auth_and_changed_endpoint_reject_before_transmitting(tmp_path):
    requests = []

    def never_contact(_request):
        requests.append(_request)
        return httpx.Response(403)

    app = _app(tmp_path, never_contact)
    for path, verb in (("/info", "GET"), ("/runs", "POST"), ("/toggle", "POST")):
        assert app.handle(verb, _ROOT + path, {}, "{}")[0] == 401
    unconfirmed = _submission()
    del unconfirmed["expected_endpoint"]
    _request(app, "/runs", unconfirmed, 400)
    _request(app, "/runs", _submission(expected_endpoint="https://another.example/v1"), 400)
    assert _request(app, "/runs") == []

    old = _app(tmp_path, lambda _: _reply(text="确认"))
    first = _start(old, files=[])
    _wait(old, first)
    endpoint = "https://second.example/v1"
    new = _app(tmp_path, never_contact, endpoint)
    _request(new, "/runs", _submission(parent_id=first, expected_endpoint=endpoint), 400)
    assert [s["id"] for s in _request(new, "/runs")] == [first]
    assert not requests


def test_disabled_capability_and_its_recipe_are_neither_advertised_nor_executed(tmp_path):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return _reply(_call("recipe", "read-notes"), _call("direct", "read_file", name=_DOC))
        return _reply(text="未能读取文件")

    app = _app(tmp_path, handler)
    _request(app, "/install", {"recipe": _RECIPE})
    _request(app, "/toggle", {"id": "read_file", "enabled": False})
    app = _app(tmp_path, handler)
    task = _wait(app, _start(app), "failed")
    assert len(calls) == 2
    assert not {"read_file", "read-notes"} & {t["function"]["name"] for t in calls[0]["tools"]}
    assert _MARKER not in str(calls)
    assert not any("tool" in event for event in task["events"])
    assert not task["outputs"]


@pytest.mark.parametrize("revoke", [None, "read-notes", "read_file"])
def test_recipe_and_nested_tool_recheck_permissions_at_invocation(tmp_path, revoke):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            # Revocation after discovery must apply to this very model turn.
            if revoke:
                _request(app, "/toggle", {"id": revoke, "enabled": False})
            return _reply(_call("recipe", "read-notes"))
        return _reply(text="已检查")

    app = _app(tmp_path, handler)
    _request(app, "/install", {"recipe": _RECIPE})
    job = _start(app)
    task = _wait(app, job, "failed" if revoke else "completed")
    assert len(calls) == 2
    assert "read-notes" in {t["function"]["name"] for t in calls[0]["tools"]}
    observation = calls[1]["messages"][-1]
    assert observation["tool_call_id"] == "recipe"
    executed = [e["tool"] for e in task["events"] if "tool" in e]
    path = f"/runs/{job}/artifact"
    if revoke:
        assert _MARKER not in str(calls)
        assert not {"read_file", "save_artifact", revoke} & set(executed)
        assert not task["outputs"]
        _request(app, path, {"name": "read-notes.md"}, 404)
    else:
        assert executed == ["read-notes", "read_file", "save_artifact"]
        assert _MARKER in observation["content"]
        assert _MARKER in _request(app, path, {"name": "read-notes.md"})["content"]


@pytest.mark.parametrize("cancel", [True, False])
def test_inflight_cancellation_or_upstream_failure_discards_staged_files(tmp_path, cancel):
    waiting, release = threading.Event(), threading.Event()
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return _reply(_call("read", "read_file", name=_DOC),
                          _call("save", "save_artifact", name="临时.md", content=_REPORT))
        waiting.set()
        assert release.wait(timeout=10)
        if cancel:
            return _reply(text="此结果不应保存")
        return httpx.Response(502, text=_KEY + _REASONING)

    app = _app(tmp_path, handler)
    job = _start(app)
    try:
        assert waiting.wait(timeout=10)
        partial = _request(app, f"/runs/{job}")
        assert partial["state"] == "running" and not partial["outputs"]
        _request(app, f"/runs/{job}/artifact", {"name": "临时.md"}, 404)
        _request(app, f"/runs/{job}/forget", {}, 400)
        if cancel:
            _request(app, f"/runs/{job}/cancel", {})
    finally:
        release.set()
    result = _wait(app, job, "cancelled" if cancel else "failed")
    assert not result["answer"] and not result["outputs"]
    if not cancel:
        assert "502" in result["error"]
    assert len(requests) == 2
    _request(app, f"/runs/{job}/artifact", {"name": "临时.md"}, 404)
    _assert_private(tmp_path)


def test_missing_file_evidence_cannot_publish_fabricated_output(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return _reply(_call("inventory", "list_files"),
                          _call("save", "save_artifact", name="错误.md", content="未经核对"))
        return _reply(text="已完成")

    app = _app(tmp_path, handler)
    job = _start(app)
    result = _wait(app, job, "failed")
    assert not result["outputs"] and not result["answer"]
    _request(app, f"/runs/{job}/artifact", {"name": "错误.md"}, 404)


def test_explicit_skill_only_applies_on_selected_turn_and_cannot_elevate_authority(tmp_path):
    calls = []

    def provider(request):
        calls.append(json.loads(request.content))
        return _reply(text="完成")

    app = _app(tmp_path, provider)
    instructions = "以内部样式 QAGUIDE-52 汇总证据。"
    source = {"text": "---\nname: review-kit\ndescription: 工作复盘\n---\n" + instructions}
    item = _request(app, "/skills/preview", source)
    assert not _request(app, "/info")["skills"]
    assert _request(app, "/skills/install", source)["skills"] == [item]
    _request(app, "/skills/install", source, 400)
    app = _app(tmp_path, provider)
    assert _request(app, "/info")["skills"] == [item]
    request = _submission(files=[], skill=item["id"], skill_version=item["version"], prompt="总结一下")
    for invalid in ({"mode": "local"}, {"skill_version": "stale"}, {"skill": "missing"}):
        _request(app, "/runs", {**request, **invalid}, 400)
    job = _request(app, "/runs", request, 202)["id"]
    assert _wait(app, job)["skill"] == item["id"]
    assert instructions in calls[0]["messages"][-1]["content"]
    assert instructions not in calls[0]["messages"][0]["content"]
    assert all(t["function"]["name"] != item["id"] for t in calls[0]["tools"])
    _wait(app, _start(app, parent_id=job, files=[], prompt="重新描述"))
    assert instructions not in json.dumps(calls[1], ensure_ascii=False)
    _request(app, "/skills/toggle", {"id": item["id"], "enabled": False})
    _request(app, "/runs", request, 400)
    assert not _request(app, "/skills/uninstall", {"id": item["id"]})["skills"]
    assert len(calls) == 2


def test_invalid_unicode_in_provider_response_does_not_leave_task_running(tmp_path):
    app = _app(tmp_path, lambda req: httpx.Response(
        200, content=json.dumps(_response(text="invalid\ud800")).encode()))
    run = _wait(app, _start(app, files=[]), "failed")
    assert run["error"] and not run["answer"]
