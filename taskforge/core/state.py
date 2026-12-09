"""The state machines, written down instead of implied.

Four machines share one rule: an illegal transition is a bug, not a warning.
Raising here means the ledger never contains a status combination that the
worker or the offline consumers cannot interpret.
"""

from __future__ import annotations

from collections.abc import Mapping

TASK_PENDING = "pending"
TASK_RUNNING = "running"
TASK_SUCCEEDED = "succeeded"
TASK_FAILED = "failed"
TASK_CANCELLED = "cancelled"

RUN_PENDING = "pending"
RUN_RUNNING = "running"
RUN_SUCCEEDED = "succeeded"
RUN_FAILED = "failed"
RUN_INTERRUPTED = "interrupted"
RUN_CANCELLED = "cancelled"

STEP_PENDING = "pending"
STEP_READY = "ready"
STEP_RUNNING = "running"
STEP_SUCCEEDED = "succeeded"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"

ATTEMPT_RUNNING = "running"
ATTEMPT_SUCCEEDED = "succeeded"
ATTEMPT_FAILED = "failed"
ATTEMPT_INTERRUPTED = "interrupted"

TASK_TERMINAL = frozenset({TASK_SUCCEEDED, TASK_FAILED, TASK_CANCELLED})
RUN_TERMINAL = frozenset({RUN_SUCCEEDED, RUN_FAILED, RUN_CANCELLED})
STEP_TERMINAL = frozenset({STEP_SUCCEEDED, STEP_FAILED, STEP_SKIPPED})

_TASK_TRANSITIONS: Mapping[str, frozenset[str]] = {
    TASK_PENDING: frozenset({TASK_RUNNING, TASK_CANCELLED}),
    TASK_RUNNING: frozenset({TASK_SUCCEEDED, TASK_FAILED, TASK_CANCELLED}),
    # a failed task may be retried, which opens a fresh run
    TASK_FAILED: frozenset({TASK_RUNNING}),
    TASK_SUCCEEDED: frozenset(),
    TASK_CANCELLED: frozenset(),
}

_RUN_TRANSITIONS: Mapping[str, frozenset[str]] = {
    RUN_PENDING: frozenset({RUN_RUNNING, RUN_CANCELLED}),
    RUN_RUNNING: frozenset({RUN_SUCCEEDED, RUN_FAILED, RUN_INTERRUPTED, RUN_CANCELLED}),
    # interrupted = the process died; the next boot resumes the SAME run
    RUN_INTERRUPTED: frozenset({RUN_RUNNING, RUN_FAILED, RUN_CANCELLED}),
    RUN_SUCCEEDED: frozenset(),
    RUN_FAILED: frozenset(),
    RUN_CANCELLED: frozenset(),
}

_STEP_TRANSITIONS: Mapping[str, frozenset[str]] = {
    STEP_PENDING: frozenset({STEP_READY, STEP_SKIPPED}),
    STEP_READY: frozenset({STEP_RUNNING, STEP_SKIPPED}),
    # running -> ready is the recovery edge: the process died, re-dispatch it
    STEP_RUNNING: frozenset({STEP_SUCCEEDED, STEP_FAILED, STEP_READY}),
    STEP_FAILED: frozenset({STEP_READY}),  # explicit retry
    STEP_SUCCEEDED: frozenset(),
    STEP_SKIPPED: frozenset(),
}

_ATTEMPT_TRANSITIONS: Mapping[str, frozenset[str]] = {
    ATTEMPT_RUNNING: frozenset({ATTEMPT_SUCCEEDED, ATTEMPT_FAILED, ATTEMPT_INTERRUPTED}),
    ATTEMPT_SUCCEEDED: frozenset(),
    ATTEMPT_FAILED: frozenset(),
    ATTEMPT_INTERRUPTED: frozenset(),
}

_MACHINES: Mapping[str, Mapping[str, frozenset[str]]] = {
    "task": _TASK_TRANSITIONS,
    "run": _RUN_TRANSITIONS,
    "step": _STEP_TRANSITIONS,
    "attempt": _ATTEMPT_TRANSITIONS,
}


class IllegalTransition(RuntimeError):
    """Raised when the ledger is asked to move a row along a non-existent edge."""


def ensure_transition(kind: str, src: str, dst: str) -> None:
    machine = _MACHINES[kind]
    if src not in machine:
        raise IllegalTransition(f"{kind}: unknown source status {src!r}")
    if dst not in machine[src]:
        raise IllegalTransition(f"{kind}: illegal transition {src} -> {dst}")
