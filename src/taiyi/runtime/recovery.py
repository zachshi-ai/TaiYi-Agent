"""Recover only human decisions, never blindly repeat an interrupted effect."""
from __future__ import annotations

import hashlib
import json

from taiyi.approvals import ApprovalStore, PendingApproval
from taiyi.core.locking import locked_path
from taiyi.runtime.persistence import (
    RunStore,
    agent_continuation,
    continuation_steps,
    deserialize_messages,
    restore_context,
    workflow_continuation,
)
from taiyi.runtime.protocol import CheckpointIncompatibleError, RunPhase
from taiyi.runtime.state import TaskState


def recovery_profile(executor, provider_router, policy) -> str:
    """Pin execution and conversation destinations without storing credentials."""
    provider = provider_router.select(policy).provider if provider_router else None
    fields = [
        type(executor).__module__, type(executor).__qualname__,
        str(getattr(executor, "sandbox", "")), getattr(executor, "backend", None),
        getattr(executor, "environment", "custom"),
        type(provider).__module__, type(provider).__qualname__,
        getattr(provider, "name", None), getattr(provider, "model", None),
        getattr(provider, "base_url", None),
    ]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def _waiting(snapshot: dict, mode: str) -> bool:
    return (
        snapshot.get("runtime_mode") == mode
        and snapshot.get("phase") == RunPhase.WAITING_APPROVAL.value
        and snapshot.get("state") == TaskState.NEEDS_REVIEW.value
    )


def _restore(snapshot, continuation, *, validator, value_stream, executor, provider_router):
    ctx = restore_context(snapshot, validator=validator, value_stream=value_stream)
    if ctx.recovery_profile != recovery_profile(executor, provider_router, ctx.policy):
        raise CheckpointIncompatibleError("execution profile changed since checkpoint")
    if not ctx.approval_id or ctx.approval_id != continuation.get("approval_id"):
        raise CheckpointIncompatibleError("approval id differs from checkpoint context")
    index = continuation["held_index"]
    if type(index) is not int or index < 0 or index != len(ctx.step_results) - 1:
        raise CheckpointIncompatibleError("invalid approval step index")
    held = ctx.step_results[index]
    if held.executed or held.verdict != "NEEDS_REVIEW":
        raise CheckpointIncompatibleError("step is not awaiting approval")
    steps, messages = [], None
    if ctx.runtime_mode == "workflow":
        steps = continuation_steps(continuation)
        if ctx.plan is None or ctx.plan.steps != steps or steps[index] != held.step:
            raise CheckpointIncompatibleError("held step differs from frozen plan")
    else:
        messages = deserialize_messages(continuation.get("messages", []))
        if not messages:
            raise CheckpointIncompatibleError("agent continuation has no conversation")
    return PendingApproval(
        approval_id=ctx.approval_id, task_id=ctx.task_id, tool=held.step.tool,
        reason=held.reason, scenario=ctx.scenario, ctx=ctx, held_index=index,
        steps=steps, messages=messages,
    )


def recover_approvals(
    store: RunStore, approvals: ApprovalStore | None, audit, *, mode: str,
    validator, value_stream, executor, provider_router,
) -> int:
    if approvals is None or not store.persistent:
        return 0
    recovered = 0
    for checkpoint in store.iter_checkpoints():
        snapshot = checkpoint["context"]
        task_id = snapshot.get("task_id")
        if checkpoint.get("_load_error"):
            audit.append("run_recovery_failed", task_id=task_id, error=checkpoint["_load_error"])
            continue
        if not _waiting(snapshot, mode):
            continue
        try:
            # A decision could have been made since the directory scan.
            with locked_path(store.base_dir / "approvals"):
                latest = store.load(task_id)
                if latest is None or not _waiting(latest["context"], mode):
                    continue
                continuation = latest.get("continuation") or {}
                if continuation.get("kind") != mode + "_approval":
                    raise CheckpointIncompatibleError("unexpected approval type")
                pending = _restore(
                    latest["context"], continuation, validator=validator,
                    value_stream=value_stream, executor=executor, provider_router=provider_router,
                )
                if approvals.get(pending.approval_id) is not None:
                    continue
                ctx = pending.ctx
                ctx.attempt_id += 1
                store.record(
                    ctx, RunPhase.WAITING_APPROVAL, "run_recovered",
                    continuation=continuation, previous_attempt=ctx.attempt_id - 1,
                )
                approvals.add(pending)
                recovered += 1
        except (CheckpointIncompatibleError, AttributeError, KeyError, IndexError,
                TypeError, ValueError, OverflowError, OSError) as exc:
            reason = str(exc) if isinstance(exc, CheckpointIncompatibleError) else type(exc).__name__
            audit.append("run_recovery_failed", task_id=task_id, error=reason)
    return recovered


def claim_pending(approvals: ApprovalStore, store: RunStore, approval_id: str) -> PendingApproval | None:
    """Persist the claim before any side effect, even across two local processes.

    A crash after the claim deliberately requires reconciliation. It must not
    silently requeue an action that may already have reached another system.
    """
    pending = approvals.claim(approval_id)
    if pending is None or not store.persistent:
        return pending
    ctx = pending.ctx
    with locked_path(store.base_dir / "approvals"):
        latest = store.load(pending.task_id)
        snapshot = latest["context"] if latest else {}
        expected = (
            workflow_continuation(approval_id, pending.held_index, pending.steps)
            if ctx.runtime_mode == "workflow"
            else agent_continuation(approval_id, pending.held_index, pending.messages)
        )
        if (
            not _waiting(snapshot, ctx.runtime_mode)
            or snapshot.get("approval_id") != approval_id
            or snapshot.get("recovery_profile") != ctx.recovery_profile
            or latest.get("continuation") != expected
            or snapshot["step_results"][-1] != ctx.step_results[-1].to_dict()
        ):
            return None
        ctx.attempt_id = snapshot["attempt_id"]
        ctx.checkpoint_revision = snapshot["checkpoint_revision"]
        store.record(ctx, RunPhase.RECOVERING, "approval_claimed", approval_id=approval_id)
    return pending
