"""Human-in-the-loop: pending approvals for suspended tasks.

When governance returns NEEDS_REVIEW, the task suspends mid-flight. Rather than
abandoning it, the runtime parks a `PendingApproval` here keyed by approval id; a
human (via the gateway) then approves or rejects, and the runtime resumes the task
from exactly where it stopped — the steps already done are kept.

Deliberately free of runtime imports (it holds the live context by duck type), so
there is no import cycle. This live index is repopulated from validated checkpoints
when a gateway with persistent storage starts.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Any


@dataclass
class PendingApproval:
    approval_id: str
    task_id: str
    tool: str
    reason: str
    scenario: str
    ctx: Any              # the live TaskContext, suspended
    held_index: int       # index of the held step within the plan
    steps: list           # the full plan steps
    # AgentRuntime has no fixed plan; it suspends mid-ReAct-loop. To resume, it
    # needs the conversation messages so the model can continue reasoning. The
    # plan-once TaskRuntime leaves this None (it rebuilds from held_index/steps).
    messages: Any = None

    def summary(self) -> dict:
        held = self.ctx.step_results[self.held_index].step
        return {
            "approval_id": self.approval_id,
            "task_id": self.task_id,
            "tool": held.tool,
            "args": list(held.args),
            "prompt": self.ctx.prompt,
            "execution_environment": self.ctx.execution_environment,
            "recovered": self.ctx.attempt_id > 1,
            "reason": self.reason,
            "scenario": self.scenario,
            "held_step": self.held_index,
            "total_steps": len(self.steps) if self.steps else None,
        }


class ApprovalStore:
    def __init__(self):
        self._lock = Lock()
        self._pending: dict[str, PendingApproval] = {}

    def add(self, pending: PendingApproval) -> None:
        with self._lock:
            self._pending[pending.approval_id] = pending

    def get(self, approval_id: str) -> PendingApproval | None:
        with self._lock:
            return self._pending.get(approval_id)

    def claim(self, approval_id: str) -> PendingApproval | None:
        """Only one concurrent decision may take ownership of a suspended task."""
        with self._lock:
            return self._pending.pop(approval_id, None)

    def remove(self, approval_id: str) -> None:
        self.claim(approval_id)

    def list(self) -> list[PendingApproval]:
        with self._lock:
            return list(self._pending.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._pending)
