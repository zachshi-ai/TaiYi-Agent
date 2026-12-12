"""Only an unconsumed approval may resume, and only in its original profile."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from taiyi.gateway import build_gateway
from taiyi.llm import LLMResponse, ScriptedProvider, ToolCall
from taiyi.runtime import RunPhase, TaskState
from taiyi.runtime.recovery import claim_pending
from taiyi.tools import SandboxExecutor


@pytest.mark.parametrize("decision", [True, False])
def test_simultaneous_decisions_across_two_gateways(tmp_path, decision):
    first = build_gateway(base_dir=tmp_path)
    task = first.submit("帮我生成上周周报", scenario="ops.report")
    second = build_gateway(base_dir=tmp_path)
    gate = Barrier(2)

    def resolve(gateway):
        gate.wait(timeout=10)
        try:
            return gateway.resume(task.approval_id, approve=decision).state
        except KeyError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(resolve, [first, second]))
    assert outcomes.count(None) == 1
    assert outcomes.count(TaskState.SIMULATED if decision else TaskState.REJECTED) == 1
    restarted = build_gateway(base_dir=tmp_path)
    assert len(restarted.approvals) == 0
    on_disk = restarted.runtime.run_store.load(task.task_id)["context"]
    assert on_disk["phase"] == RunPhase.SETTLED.value
    assert on_disk["executed_action_count"] == (2 if decision else 1)
    assert restarted.runtime.audit.verify()[0]
    records = restarted.iteration.store.records
    assert len(records) == 1 and records[0].state == on_disk["state"]


def test_crash_after_claim_does_not_replay_effect(tmp_path):
    gw = build_gateway(base_dir=tmp_path)
    task = gw.submit("git push origin main", scenario="dev.git")
    assert claim_pending(gw.approvals, gw.runtime.run_store, task.approval_id)
    restarted = build_gateway(base_dir=tmp_path)
    assert not restarted.approvals.get(task.approval_id)
    with pytest.raises(KeyError):
        restarted.resume(task.approval_id, approve=True)


def test_never_resume_mock_task_with_real_executor(tmp_path):
    gw = build_gateway(base_dir=tmp_path)
    task = gw.submit("git push origin main", scenario="dev.git")
    real = build_gateway(base_dir=tmp_path, executor=SandboxExecutor(tmp_path / "work"))
    assert not real.approvals.get(task.approval_id)
    original = build_gateway(base_dir=tmp_path)
    assert original.approvals.get(task.approval_id)


def test_never_redirect_pending_push_to_another_workspace(tmp_path):
    def open_at(directory):
        return build_gateway(base_dir=tmp_path, executor=SandboxExecutor(tmp_path / directory))

    held = open_at("original").submit("git push origin main", scenario="dev.git")
    assert held.state is TaskState.NEEDS_REVIEW
    assert not open_at("other").approvals.get(held.approval_id)
    original = open_at("original")
    assert original.resume(held.approval_id, approve=False).state is TaskState.REJECTED
    assert not open_at("original").approvals.get(held.approval_id)


def test_do_not_transfer_agent_history_to_a_different_provider_url(tmp_path):
    def open_at(url):
        provider = ScriptedProvider([LLMResponse(tool_calls=[
            ToolCall("shell:git push", ["origin", "main"]),
        ])])
        provider.base_url = url
        return build_gateway(base_dir=tmp_path, provider=provider, mode="agent")

    held = open_at("https://old.example/v1").submit("git push origin main", scenario="dev.git")
    assert not open_at("https://new.example/v1").approvals.get(held.approval_id)
    assert open_at("https://old.example/v1").approvals.get(held.approval_id)


def test_repeated_action_in_one_task_needs_a_new_decision(tmp_path):
    push = LLMResponse(tool_calls=[ToolCall("shell:git push", ["origin", "main"])])
    gw = build_gateway(base_dir=tmp_path, provider=ScriptedProvider([push, push]), mode="agent")
    held = gw.submit("git push origin main", scenario="dev.git")
    original = held.approval_id
    again = gw.resume(original, approve=True)
    assert again.state is TaskState.NEEDS_REVIEW
    assert again.approval_id != original
    card = gw.approvals.get(again.approval_id).summary()
    assert card["total_steps"] is None
    assert card["args"] == ["origin", "main"] and card["execution_environment"] == "mock"
    assert not card["recovered"] and card["prompt"] == "git push origin main"
    with pytest.raises(KeyError):
        gw.resume(original, approve=True)
    assert gw.resume(again.approval_id, approve=False).state is TaskState.REJECTED
