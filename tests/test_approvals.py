"""Human approval & resume (M17)."""
from __future__ import annotations

import json

from taiyi.approvals import ApprovalStore
from taiyi.core.audit import AuditLog
from taiyi.gateway import GatewayApp, build_gateway
from taiyi.governance import GovernanceEngine, LocalPermitClient
from taiyi.runtime import TaskRuntime, TaskState
from taiyi.scheduler import SchedulerEngine
from taiyi.validation import ValidationEngine


def runtime():
    audit = AuditLog()
    gov = GovernanceEngine(audit_log=audit)
    sched = SchedulerEngine(LocalPermitClient(gov))
    return TaskRuntime(sched, audit_log=audit, validator=ValidationEngine(), approvals=ApprovalStore())


# --- Suspend → approve → resume to completion --------------------------------

def test_suspended_task_resumes_on_approval():
    rt = runtime()
    ctx = rt.run("帮我生成上周周报", "ops.report")  # sql allowed, notify needs review
    assert ctx.state is TaskState.NEEDS_REVIEW
    assert len(rt.approvals) == 1
    assert [s.step.tool for s in ctx.executed_steps] == ["sql:query"]

    resumed = rt.resume(ctx.approval_id, approve=True)
    assert resumed.state is TaskState.SIMULATED
    assert [s.step.tool for s in resumed.executed_steps] == ["sql:query", "notify:feishu"]
    assert resumed.contract.task_type == "weekly_report"
    assert "report_delivered" in {
        record.criterion_id for record in resumed.evidence.records
    }
    assert len(rt.approvals) == 0  # cleared


def test_rejection_marks_task_rejected():
    rt = runtime()
    ctx = rt.run("git push 到 origin main", "dev.git")
    assert ctx.state is TaskState.NEEDS_REVIEW
    resumed = rt.resume(ctx.approval_id, approve=False)
    assert resumed.state is TaskState.REJECTED
    assert "rejected by human" in resumed.final_output


def test_push_freezes_a_push_contract_and_completes_without_a_commit_criterion():
    rt = runtime()

    ctx = rt.run("git push 到 origin main", "dev.git")

    assert ctx.state is TaskState.NEEDS_REVIEW
    assert ctx.contract.task_type == "git_push"
    assert ctx.contract.parameters == {"remote": "origin", "ref": "main"}
    assert ctx.validation_checklist.task_type == "git_push"
    criterion_ids = {c.criterion_id for c in ctx.contract.acceptance_criteria}
    assert "git_push_executed" in criterion_ids
    assert "git_commit_executed" not in criterion_ids

    resumed = rt.resume(ctx.approval_id, approve=True)

    assert resumed.state is TaskState.SIMULATED
    evidence_ids = {r.criterion_id for r in resumed.evidence.records}
    assert "git_push_executed" in evidence_ids
    assert "git_commit_executed" not in evidence_ids


def test_unknown_approval_raises():
    rt = runtime()
    try:
        rt.resume("nope", approve=True)
        assert False, "expected KeyError"
    except KeyError:
        pass


# --- Gateway approval endpoints ----------------------------------------------

def test_gateway_approval_flow():
    app = GatewayApp(build_gateway())
    # Submit a task that suspends.
    status, data = app.handle("POST", "/v1/tasks", {}, json.dumps({"prompt": "帮我生成上周周报", "scenario": "ops.report"}))
    assert data["state"] == "NEEDS_REVIEW"
    approval_id = data["approval_id"]

    # It appears in the pending list.
    _, listing = app.handle("GET", "/v1/approvals", {}, "")
    assert any(p["approval_id"] == approval_id for p in listing["pending"])

    # Approve it → the mock action is honestly reported as a simulation.
    status, resolved = app.handle(
        "POST", "/v1/approvals/resolve", {}, json.dumps({"approval_id": approval_id, "decision": "approve"})
    )
    assert status == 200
    assert resolved["state"] == "SIMULATED"

    # And it is gone from the pending list.
    _, listing2 = app.handle("GET", "/v1/approvals", {}, "")
    assert listing2["pending"] == []


def test_concurrent_approval_is_consumed_once():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    rt = runtime()
    ctx = rt.run("帮我生成上周周报", "ops.report")
    approval_id = ctx.approval_id
    barrier = Barrier(8)

    def approve(_):
        barrier.wait(timeout=10)
        try:
            return rt.resume(approval_id, approve=True).state
        except KeyError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(approve, range(8)))
    assert outcomes.count(TaskState.SIMULATED) == 1
    assert outcomes.count(None) == 7
    assert [s.step.tool for s in ctx.executed_steps].count("notify:feishu") == 1
