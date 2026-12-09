"""TaskForge — a task-centric runtime layer on top of Octop Harness.

Phase 1 ships the TaskRun Manager: durable tasks, durable runs, a crash-safe
ledger, and a worker that resumes whatever a SIGKILL interrupted.

Nothing in this package imports ``octop_harness`` — only
``taskforge.adapters.octop`` does, and only when you bind a real agent.
"""

from __future__ import annotations

__version__ = "0.1.0"

from .core.ledger import AttemptContext, Ledger, RecoveryReport, thread_id_for
from .worker import RunOutcome, Worker

__all__ = [
    "AttemptContext",
    "Ledger",
    "RecoveryReport",
    "RunOutcome",
    "Worker",
    "__version__",
    "thread_id_for",
]
