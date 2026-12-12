"""Append-only run events and atomic task checkpoints.

The audit chain proves what happened. This store serves a different purpose: it
persists enough typed runtime state to recover a suspended task after process
restart. Checkpoints are atomic JSON documents; events are fsync'd JSONL.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from taiyi.llm.base import LLMMessage
from taiyi.policy import EvidenceLedger, EvidenceRecord, resolve_policy
from taiyi.runtime.context import StepResult, TaskContext
from taiyi.runtime.protocol import CheckpointIncompatibleError, RunPhase
from taiyi.runtime.quality import prepare_quality_contract
from taiyi.runtime.state import TaskState
from taiyi.scheduler import ExecutionPlan, PlanStep

CHECKPOINT_SCHEMA = "taiyi.run-checkpoint/v1"
EVENT_SCHEMA = "taiyi.run-event/v1"
_SAFE_ID = re.compile(r"[A-Za-z0-9_.-]{1,255}")


def _check_id(task_id: str) -> None:
    if not isinstance(task_id, str) or not _SAFE_ID.fullmatch(task_id) or task_id in {".", ".."}:
        raise ValueError("unsafe task id")


def _sync_directory(fd: int) -> None:
    """Propagate I/O failures, tolerate filesystems without directory fsync."""
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise


@contextmanager
def _directory(name: str | Path, *, parent: int | None = None, create: bool = False):
    """Pin each directory descriptor to prevent symlink swaps below the state root."""
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        else:
            assert parent is not None
            _sync_directory(parent)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _check_file(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CheckpointIncompatibleError("unsafe run file")


def _step_to_dict(step: PlanStep) -> dict[str, Any]:
    return {"tool": step.tool, "args": list(step.args)}


def _step_from_dict(data: dict[str, Any]) -> PlanStep:
    return PlanStep(tool=str(data["tool"]), args=[str(arg) for arg in data.get("args", [])])


def serialize_messages(messages: Iterable[LLMMessage]) -> list[dict[str, str]]:
    return [{"role": message.role, "content": message.content} for message in messages]


def deserialize_messages(messages: Iterable[dict[str, Any]]) -> list[LLMMessage]:
    return [LLMMessage(str(message["role"]), str(message["content"])) for message in messages]


def checkpoint_digest(context: dict[str, Any], continuation: dict | None) -> str:
    """Bind a checkpoint to the exact context and continuation it will resume."""

    payload = {
        "schema_version": CHECKPOINT_SCHEMA,
        "context": context,
        "continuation": continuation,
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def serialize_context(ctx: TaskContext) -> dict[str, Any]:
    plan = None
    if ctx.plan is not None:
        plan = {
            "skill_name": ctx.plan.skill_name,
            "steps": [_step_to_dict(step) for step in ctx.plan.steps],
            "rationale": ctx.plan.rationale,
            "provider_model": ctx.plan.provider_model,
            "planner_output": ctx.plan.planner_output,
        }
    return {
        "task_id": ctx.task_id,
        "runtime_mode": ctx.runtime_mode,
        "recovery_profile": ctx.recovery_profile,
        "prompt": ctx.prompt,
        "scenario": ctx.scenario,
        "session_id": ctx.session_id,
        "user_id": ctx.user_id,
        "channel": ctx.channel,
        "state": ctx.state.value,
        "phase": ctx.phase.value,
        "attempt_id": ctx.attempt_id,
        "checkpoint_revision": ctx.checkpoint_revision,
        "failure_kind": ctx.failure_kind,
        "plan": plan,
        "step_results": [result.to_dict() for result in ctx.step_results],
        "final_output": ctx.final_output,
        "error": ctx.error,
        "approval_id": ctx.approval_id,
        "round": ctx.round,
        "executed_action_count": ctx.executed_action_count,
        "validation_attempts": ctx.validation_attempts,
        "validation_summary": ctx.validation_summary,
        "operating_mode": ctx.operating_mode,
        "execution_environment": ctx.execution_environment,
        "selected_skill": ctx.selected_skill,
        "scenario_definition": ctx.scenario_definition,
        "skill_instructions": ctx.skill_instructions,
        "provider_route": ctx.provider_route,
        "contract": ctx.contract.to_dict() if ctx.contract else None,
        "evidence": ctx.evidence.to_dict(),
        "created_at": ctx.created_at,
        "updated_at": ctx.updated_at,
    }


def restore_context(snapshot: dict[str, Any], *, validator=None, value_stream=None) -> TaskContext:
    """Rehydrate a context and fail closed if its frozen contract has drifted."""

    policy = resolve_policy(snapshot.get("operating_mode"), scenario=str(snapshot["scenario"]))
    contract, checklist = prepare_quality_contract(
        validator=validator,
        prompt=str(snapshot["prompt"]),
        scenario=str(snapshot["scenario"]),
        policy=policy,
        selected_skill=snapshot.get("selected_skill"),
    )
    saved_contract = snapshot.get("contract") or {}
    saved_contract_id = saved_contract.get("contract_id")
    if saved_contract_id and contract.contract_id != saved_contract_id:
        raise CheckpointIncompatibleError(
            "frozen task contract changed since checkpoint; refusing automatic resume"
        )

    plan_data = snapshot.get("plan")
    plan = None
    if plan_data:
        plan = ExecutionPlan(
            skill_name=plan_data.get("skill_name"),
            steps=[_step_from_dict(step) for step in plan_data.get("steps", [])],
            rationale=str(plan_data.get("rationale", "")),
            provider_model=plan_data.get("provider_model"),
            planner_output=plan_data.get("planner_output"),
        )

    step_results = [
        StepResult(
            step=_step_from_dict(item),
            verdict=str(item.get("verdict", "")),
            reason=str(item.get("reason", "")),
            matched_rule_id=item.get("matched_rule_id"),
            output=item.get("output"),
            executed=bool(item.get("executed", False)),
        )
        for item in snapshot.get("step_results", [])
    ]
    evidence = EvidenceLedger(records=[
        EvidenceRecord(**record) for record in (snapshot.get("evidence") or {}).get("records", [])
    ])
    ctx = TaskContext(
        task_id=str(snapshot["task_id"]),
        runtime_mode=str(snapshot.get("runtime_mode", "workflow")),
        recovery_profile=str(snapshot.get("recovery_profile", "")),
        prompt=str(snapshot["prompt"]),
        scenario=str(snapshot["scenario"]),
        session_id=str(snapshot.get("session_id", "s1")),
        user_id=str(snapshot.get("user_id", "u1")),
        channel=str(snapshot.get("channel", "cli")),
        state=TaskState(str(snapshot.get("state", TaskState.PENDING.value))),
        phase=RunPhase(str(snapshot.get("phase", RunPhase.READY.value))),
        attempt_id=int(snapshot.get("attempt_id", 1)),
        checkpoint_revision=int(snapshot.get("checkpoint_revision", 0)),
        failure_kind=snapshot.get("failure_kind"),
        plan=plan,
        step_results=step_results,
        final_output=snapshot.get("final_output"),
        error=snapshot.get("error"),
        approval_id=snapshot.get("approval_id"),
        round=int(snapshot.get("round", 0)),
        executed_action_count=int(snapshot.get("executed_action_count", 0)),
        validation_attempts=int(snapshot.get("validation_attempts", 0)),
        validation_summary=snapshot.get("validation_summary"),
        operating_mode=policy.requested_mode.value,
        execution_environment=str(snapshot.get("execution_environment", "unknown")),
        selected_skill=snapshot.get("selected_skill"),
        scenario_definition=snapshot.get("scenario_definition"),
        skill_instructions=snapshot.get("skill_instructions"),
        policy=policy,
        provider_route=snapshot.get("provider_route"),
        contract=contract,
        validation_checklist=checklist,
        evidence=evidence,
        created_at=float(snapshot.get("created_at", time.time())),
        updated_at=float(snapshot.get("updated_at", time.time())),
    )
    if value_stream is not None:
        ctx.goal = value_stream.anchor(ctx.prompt, ctx.scenario)
    return ctx


class RunStore:
    """Persist typed transitions and the latest recoverable checkpoint per task."""

    def __init__(self, base_dir: str | Path | None = None):
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self._lock = threading.RLock()

    @property
    def persistent(self) -> bool:
        return self.base_dir is not None

    def record(
        self,
        ctx: TaskContext,
        phase: RunPhase,
        event: str,
        *,
        continuation: dict[str, Any] | None = None,
        **payload: Any,
    ) -> None:
        _check_id(ctx.task_id)
        with self._lock:
            ctx.phase = phase
            ctx.updated_at = time.time()
            ctx.checkpoint_revision += 1
            if not self.persistent:
                return
            event_doc = {
                "schema_version": EVENT_SCHEMA,
                "task_id": ctx.task_id,
                "attempt_id": ctx.attempt_id,
                "revision": ctx.checkpoint_revision,
                "timestamp": ctx.updated_at,
                "event": event,
                "phase": phase.value,
                "state": ctx.state.value,
                "failure_kind": ctx.failure_kind,
                "payload": payload,
            }
            context = serialize_context(ctx)
            checkpoint = {
                "schema_version": CHECKPOINT_SCHEMA,
                "saved_at": ctx.updated_at,
                "context": context,
                "continuation": continuation,
                "digest": checkpoint_digest(context, continuation),
            }
            with self._runs(create=True) as runs, _directory(
                ctx.task_id, parent=runs, create=True
            ) as task:
                try:
                    _check_file(os.stat("checkpoint.json", dir_fd=task, follow_symlinks=False))
                except FileNotFoundError:
                    pass
                self._append_jsonl(task, event_doc)
                self._atomic_json(task, checkpoint)

    @contextmanager
    def _runs(self, *, create: bool = False):
        assert self.base_dir is not None
        if create:
            self.base_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _directory(self.base_dir) as base, _directory("runs", parent=base, create=create) as runs:
            yield runs

    def load(self, task_id: str) -> dict[str, Any] | None:
        _check_id(task_id)
        if not self.persistent:
            return None
        try:
            with self._runs() as runs:
                return self._load(runs, task_id)
        except FileNotFoundError:
            return None

    def iter_checkpoints(self) -> Iterable[dict[str, Any]]:
        """Stream one task at a time. A broken checkpoint must not block its siblings."""
        if not self.persistent:
            return
        try:
            with self._runs() as runs, os.scandir(runs) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            raise CheckpointIncompatibleError("unsafe task directory")
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        _check_id(entry.name)
                        yield self._load(runs, entry.name)
                    except FileNotFoundError:
                        continue  # No published checkpoint yet.
                    except (OSError, ValueError, CheckpointIncompatibleError) as exc:
                        yield {
                            "_load_error": str(exc) if isinstance(exc, CheckpointIncompatibleError)
                            else "cannot read task checkpoint",
                            "context": {"task_id": entry.name if _SAFE_ID.fullmatch(entry.name) else None},
                        }
        except FileNotFoundError:
            return
        except OSError:
            yield {"_load_error": "cannot read runs directory", "context": {"task_id": None}}

    @staticmethod
    def _load(runs: int, task_id: str) -> dict[str, Any]:
        with _directory(task_id, parent=runs) as task:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            # A concurrent finalization can atomically replace the checkpoint
            # between open and fstat. Reopen by name, never trust an unlinked
            # descriptor or weaken the regular-file / no-hard-links invariant.
            for attempt in range(4):
                fd = os.open("checkpoint.json", flags, dir_fd=task)
                with os.fdopen(fd, "r", encoding="utf-8") as handle:
                    info = os.fstat(fd)
                    if info.st_nlink == 0 and stat.S_ISREG(info.st_mode) and attempt < 3:
                        continue
                    _check_file(info)
                    try:
                        data = json.load(handle)
                        RunStore._validate_checkpoint(data, task_id)
                    except (ValueError, RecursionError, OverflowError):
                        raise CheckpointIncompatibleError("malformed checkpoint") from None
                    return data

    @staticmethod
    def _validate_checkpoint(data: dict[str, Any], task_id: str) -> None:
        if not isinstance(data, dict) or data.get("schema_version") != CHECKPOINT_SCHEMA:
            raise CheckpointIncompatibleError("unsupported checkpoint schema")
        context = data.get("context")
        if not isinstance(context, dict) or context.get("task_id") != task_id:
            raise CheckpointIncompatibleError("checkpoint task id differs from its directory")
        continuation = data.get("continuation")
        if continuation is not None and not isinstance(continuation, dict):
            raise CheckpointIncompatibleError("invalid checkpoint continuation")
        if "_load_error" in data or not isinstance(context.get("recovery_profile", ""), str):
            raise CheckpointIncompatibleError("invalid checkpoint metadata")
        if data.get("digest") != checkpoint_digest(context, continuation):
            raise CheckpointIncompatibleError("checkpoint digest mismatch")

    @staticmethod
    def _append_jsonl(task: int, data: dict[str, Any]) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open("events.jsonl", flags, 0o600, dir_fd=task)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            info = os.fstat(fd)
            _check_file(info)
            if stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(fd, 0o600)
            handle.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(fd)

    @staticmethod
    def _atomic_json(task: int, data: dict[str, Any]) -> None:
        temp = f".checkpoint-{secrets.token_hex(16)}.tmp"
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=task)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(fd)
            os.replace(temp, "checkpoint.json", src_dir_fd=task, dst_dir_fd=task)
        except BaseException:
            os.unlink(temp, dir_fd=task)
            raise
        _sync_directory(task)


def workflow_continuation(approval_id: str, held_index: int, steps: Iterable[PlanStep]) -> dict:
    return {
        "kind": "workflow_approval",
        "approval_id": approval_id,
        "held_index": held_index,
        "steps": [_step_to_dict(step) for step in steps],
    }


def agent_continuation(
    approval_id: str,
    held_index: int,
    messages: Iterable[LLMMessage],
) -> dict:
    return {
        "kind": "agent_approval",
        "approval_id": approval_id,
        "held_index": held_index,
        "messages": serialize_messages(messages),
    }


def continuation_steps(data: dict[str, Any]) -> list[PlanStep]:
    return [_step_from_dict(step) for step in data.get("steps", [])]
