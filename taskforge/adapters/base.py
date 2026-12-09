"""The one seam between TaskForge and any agent runtime.

TaskForge core knows nothing about deepagents, LangGraph or Octop. It knows
``AgentRuntime.execute(StepRequest) -> StepResult``. That is the whole contract,
which is why the ledger, the worker and the recovery logic are testable without
a model, a network, or the upstream package installed.

A runtime is responsible for exactly two things:

1. do the work of one step (and be idempotent per ``(step_id, attempt_no)``)
2. tell us which checkpoint it produced on the run's thread, so the ledger can
   record the task_id -> thread_id -> checkpoint_id chain
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class StepRequest:
    task_id: str
    run_id: str
    step_id: str
    step_name: str
    step_kind: str
    step_input: Mapping[str, Any]
    attempt_no: int
    thread_id: str
    resumed: bool = False

    @property
    def idempotency_key(self) -> str:
        """Stable per dispatch. Pass it to side-effecting tools."""
        return f"{self.step_id}:{self.attempt_no}"


@dataclass
class StepResult:
    output: dict[str, Any] = field(default_factory=dict)
    checkpoint_id: str | None = None
    tokens: int = 0
    duration_ms: int = 0


@runtime_checkable
class AgentRuntime(Protocol):
    """Anything that can execute a step. ``name`` shows up in events."""

    name: str

    def execute(self, request: StepRequest) -> StepResult: ...

    def checkpoint_of(self, thread_id: str) -> str | None:
        """Latest checkpoint on a thread, or ``None``. Used for resume evidence."""
        ...
