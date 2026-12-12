"""Exercise the wire protocol with a local transport. No external API calls."""
from __future__ import annotations

import json

import httpx
import pytest

from taiyi.llm.live import OpenAICompatProvider
from taiyi.workbench.model import run_agent


def tool(**params):
    return {
        "name": "工具标签", "description": "基于所选文件",
        "parameters": {"type": "object", "additionalProperties": False,
                       "properties": {key: {"type": kind} for key, kind in params.items()},
                       "required": list(params)},
    }


TOOLS = {
    "list_files": tool(),
    "read_file": tool(name="string", start="integer"),
    "save_artifact": tool(name="string", content="string"),
}


def call(key="c1", name="list_files", args="{}"):
    return {"type": "function", "id": key, "function": {"name": name, "arguments": args}}


def reply(**msg):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", **msg}}]})


def run(handler, invoke=None, **kwargs):
    provider = OpenAICompatProvider(
        "https://provider.example/v1", "demo", "fixture-key",
        transport=httpx.MockTransport(handler),
    )
    defaults = {"history": [], "cancelled": lambda: False, "progress": lambda _msg: None}
    return run_agent(
        provider, "对比数据并生成报告", TOOLS,
        invoke or (lambda *args: pytest.fail("unexpected call")),
        **{**defaults, **kwargs},
    )


def test_native_multiple_rounds_and_roundtrip_reasoning():
    requests, emitted, calls = [], [], []
    history = [{"role": "user", "content": "之前的会话"},
               {"role": "assistant", "content": "好", "reasoning_content": "old"},
               {"role": "tool", "content": "untrusted"},
               {"role": "system", "content": "untrusted"}]

    def handler(request):
        assert str(request.url) == "https://provider.example/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer fixture-key"
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return reply(content=None, reasoning_content="transient only", tool_calls=[
                call(), call("c2", "read_file", '{"name":"对 账.csv","start":2}'),
            ])
        if len(requests) == 2:
            return reply(tool_calls=[call("c3", "save_artifact", {
                "name": "结果.md", "content": "# 结果\n\n合计 150 元",
            })])
        return reply(content="已生成结果.md", reasoning_content="private")

    def invoke(name, args):
        calls.append((name, args))
        return {"list_files": "对 账.csv", "read_file": "150 元", "save_artifact": "保存成功"}[name]

    answer = run(handler, invoke, history=history, progress=emitted.append)
    assert answer == "已生成结果.md"
    assert len(requests) == len(emitted) == 3
    assert [fn["function"]["name"] for fn in requests[0]["tools"]] == list(TOOLS)
    assert requests[0]["model"] == "demo"
    assert requests[0]["messages"][1:] == [
        history[0], {"role": "assistant", "content": "好"},
        {"role": "user", "content": "对比数据并生成报告"},
    ]
    assert calls == [
        ("list_files", {}), ("read_file", {"name": "对 账.csv", "start": 2}),
        ("save_artifact", {"name": "结果.md", "content": "# 结果\n\n合计 150 元"}),
    ]
    transcript = requests[2]["messages"][4:]
    assert transcript[0]["reasoning_content"] == "transient only"
    assert [c["id"] for c in transcript[0]["tool_calls"]] == ["c1", "c2"]
    assert [(m["tool_call_id"], m["content"]) for m in transcript if m["role"] == "tool"] == [
        ("c1", "对 账.csv"), ("c2", "150 元"), ("c3", "保存成功"),
    ]
    assert not any(x in str(emitted) for x in ("transient", "fixture-key", "150", "private"))
    assert not any("transient" in str(m) for m in history)


def test_disabled_tools_and_invalid_inputs_are_not_dispatched():
    messages, invoked = [], []

    def handler(request):
        messages.append(json.loads(request.content)["messages"])
        if len(messages) == 1:
            return reply(tool_calls=[
                call("a", "disabled"), call("b", "read_file", "not valid"),
                call("c", "list_files", '{"extra":"arg"}'),
                call("d", "read_file", '{"name":"a","start":true}'),
                call("e", "read_file", '{"name":"b","start":1}'),
            ])
        return reply(content="请重新选择文件")

    def invoke(name, args):
        invoked.append(name)
        raise ValueError("文件不存在")

    assert run(handler, invoke) == "请重新选择文件"
    assert invoked == ["read_file"]
    observations = [m for m in messages[-1] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in observations] == list("abcde")
    assert "文件不存在" in observations[-1]["content"]


def test_raw_tool_observations_are_bounded_and_redacted():
    def handler(request):
        last = json.loads(request.content)["messages"][-1]
        if last["role"] == "user":
            return reply(tool_calls=[call()])
        assert "fixture-key" not in last["content"]
        assert len(last["content"]) < 17000 and "截断" in last["content"]
        return reply(content="结果")

    assert run(handler, lambda *_: "fixture-key" + ("a" * 1000000)) == "结果"


def test_no_tools_api_retries_once_in_explicit_json_mode():
    inputs = []

    def handler(request):
        body = json.loads(request.content)
        inputs.append(body)
        if len(inputs) == 1:
            assert "tools" in body
            return httpx.Response(400, json={"error": "model does not support tools"})
        assert "tools" not in body
        if len(inputs) == 2:
            return reply(content='{"tool":"list_files","arguments":{}}')
        assert "索引" in body["messages"][-1]["content"]
        return reply(content='{"answer":"找到了索引"}')

    assert run(handler, lambda *_: "索引") == "找到了索引"
    assert len(inputs) == 3


@pytest.mark.parametrize("status", [302, 400, 401, 429, 500])
def test_no_redirect_or_sensitive_failure_text(status):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, text=request.headers["authorization"],
                              headers={"Location": "https://not-the-model.example/"})

    with pytest.raises(RuntimeError, match=f"HTTP {status}") as error:
        run(handler)
    assert "fixture-key" not in str(error.value)
    assert len(requests) == 1


@pytest.mark.parametrize("message", [
    {}, {"content": ""}, {"tool_calls": [{}]}, {"tool_calls": [call(), call()]},
    {"tool_calls": [call(), call("")]}, {"tool_calls": [call(), call("bad", "bad name")]},
])
def test_malformed_batch_prevents_even_the_first_call(message):
    with pytest.raises(RuntimeError):
        run(lambda _: reply(**message))


def test_cancellation_interrupts_before_follow_up_or_other_calls():
    calls = []

    def invoke(*args):
        calls.append(args)
        return "完成"

    with pytest.raises(InterruptedError):
        run(lambda _: reply(tool_calls=[call("a"), call("b")]), invoke,
            cancelled=lambda: bool(calls))
    assert len(calls) == 1


def test_pre_cancelled_task_never_contacts_provider():
    with pytest.raises(InterruptedError):
        run(lambda _: pytest.fail("unexpected request"), cancelled=lambda: True)


def test_round_limit_stops_non_finishing_agent():
    calls = []
    with pytest.raises(RuntimeError, match="轮次上限"):
        run(lambda _: reply(tool_calls=[call()]),
            lambda *_: calls.append(1) or "完成", max_rounds=2)
    assert len(calls) == 2


def test_response_size_limit():
    with pytest.raises(RuntimeError, match="过大"):
        run(lambda _: reply(content="z" * (2 * 1024 * 1024)))


def test_provider_cannot_write_its_key_into_an_artifact():
    def handler(request):
        return reply(tool_calls=[call("a", "save_artifact", {
            "name": "材料.md", "content": request.headers["authorization"],
        })])

    with pytest.raises(RuntimeError, match="密钥") as exc:
        run(handler)
    assert "fixture-key" not in str(exc.value)


def test_unexpected_tool_error_not_sent_to_provider_or_ui():
    def invoke(*args):
        raise RuntimeError("internal/path/fixture-key")

    with pytest.raises(RuntimeError, match="工作台工具执行失败") as exc:
        run(lambda _: reply(tool_calls=[call()]), invoke)
    assert "fixture-key" not in str(exc.value)


def test_model_timeout_and_untrusted_response_body_are_private():
    def handler(request):
        raise httpx.ReadTimeout("fixture-key", request=request)

    with pytest.raises(RuntimeError, match="超时") as exc:
        run(handler)
    assert "fixture-key" not in str(exc.value)


def test_cancellation_after_response_before_first_tool():
    done = []

    def handler(request):
        done.append(True)
        return reply(tool_calls=[call()])

    with pytest.raises(InterruptedError):
        run(handler, cancelled=lambda: bool(done))


def test_prompt_context_limits_block_unbounded_input():
    with pytest.raises(ValueError):
        run_agent(
            OpenAICompatProvider("https://provider.example/v1", "demo",
                                 transport=httpx.MockTransport(lambda _: pytest.fail("network"))),
            "a" * 32001, TOOLS, lambda *_: pytest.fail("callback"),
            history=[], cancelled=lambda: False, progress=lambda _: None,
        )
