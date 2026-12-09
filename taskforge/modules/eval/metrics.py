"""Metrics for the Evaluation Engine, computed by folding the event spine only.

Why events and not the state tables?
  * the spine is append-only: a metric cannot be "improved" by a later retry
    rewriting a row;
  * replaying from cursor 0 reproduces the same numbers every time, which is
    what makes a baseline comparable with the next skill version;
  * every reported number traces back to concrete ``event_id``s, so a
    surprising result is falsifiable instead of authoritative.

Definitions (deliberately small, because a metric nobody can explain is worse
than no metric):

  turn      one dispatch of one step to the runtime == one ``attempt.started``.
            NOT one model message: upstream may loop inside a single call, and
            we refuse to guess another component's internal turn count.
  retry     a turn beyond the first for the same step (crash or failure).
  tokens    sum of ``tokens`` on ``attempt.succeeded`` + ``attempt.failed``,
            i.e. what was actually billed, failed attempts included.
  wall      first -> last event timestamp of the task.
  recovery  defined only for tasks that were interrupted mid-flight:
            run resumed AND task finished AND no step succeeded twice.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any

from ...core.ledger import Ledger

TERMINAL_TASK_EVENTS = ("task.succeeded", "task.failed", "task.cancelled")


def _payload(row: Any) -> dict[str, Any]:
    try:
        data = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _ts(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None


@dataclass
class TaskMetrics:
    """One task, measured from the spine alone."""

    task_id: str
    case_id: str = ""
    expect: str = "succeeded"
    status: str = "unknown"
    ok: bool = False
    steps_total: int = 0
    steps_succeeded: int = 0
    steps_failed: int = 0
    steps_skipped: int = 0
    turns: int = 0
    retries: int = 0
    tokens: int = 0
    wall_ms: int = 0
    attempts_interrupted: int = 0
    steps_requeued: int = 0
    run_resumed: bool = False
    recovery_ok: bool | None = None
    events: int = 0
    first_event_id: int = 0
    last_event_id: int = 0
    event_digest: dict[str, int] = field(default_factory=dict)
    error: str | None = None

    @property
    def crashed(self) -> bool:
        return self.attempts_interrupted > 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def collect_metrics(
    ledger: Ledger,
    task_id: str,
    *,
    expect: str = "succeeded",
    max_events: int = 200_000,
) -> TaskMetrics:
    """Fold the whole spine for one task into a metric row.

    ``events_since`` is the same cursor API the Skill Evolution consumer uses:
    any metric produced here can be reproduced by a stranger from the events.
    """
    rows = [r for r in ledger.events_since(0, limit=max_events) if str(r["task_id"] or "") == task_id]
    metrics = TaskMetrics(task_id=task_id, expect=expect, events=len(rows))
    if not rows:
        return metrics

    types = Counter(str(r["type"]) for r in rows)
    metrics.event_digest = dict(types.most_common())
    metrics.first_event_id = int(rows[0]["event_id"])
    metrics.last_event_id = int(rows[-1]["event_id"])

    starts = _ts(rows[0]["ts"])
    ends = _ts(rows[-1]["ts"])
    if starts and ends:
        metrics.wall_ms = int((ends - starts).total_seconds() * 1000)

    metrics.steps_total = types.get("step.planned", 0)
    metrics.steps_succeeded = types.get("step.succeeded", 0)
    metrics.steps_failed = types.get("step.failed", 0)
    metrics.steps_skipped = types.get("step.skipped", 0)
    metrics.turns = types.get("attempt.started", 0)
    metrics.attempts_interrupted = types.get("attempt.interrupted", 0)
    metrics.steps_requeued = types.get("step.requeued", 0)
    metrics.run_resumed = types.get("run.resumed", 0) > 0

    tokens = 0
    for row in rows:
        kind = str(row["type"])
        if kind in ("attempt.succeeded", "attempt.failed"):
            tokens += int(_payload(row).get("tokens") or 0)
            if kind == "attempt.failed" and metrics.error is None:
                metrics.error = _payload(row).get("error")
    metrics.tokens = tokens

    # A retry is any turn beyond the first one for the same step.
    per_step_starts: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        if str(row["type"]) == "attempt.started":
            step = str(_payload(row).get("step") or _payload(row).get("step_id") or row["step_id"])
            per_step_starts[step].append(int(_payload(row).get("attempt_no") or 0))
    metrics.retries = sum(max(0, len(v) - 1) for v in per_step_starts.values())

    # Terminal status: the spirit of the task is what the spine says last.
    terminal = [str(r["type"]) for r in rows if str(r["type"]) in TERMINAL_TASK_EVENTS]
    if terminal:
        metrics.status = terminal[-1].split(".", 1)[1]
    metrics.ok = metrics.status == metrics.expect

    if metrics.crashed:
        # No step may have succeeded twice: recovery must resume, not redo.
        success_attempts: dict[str, list[int]] = defaultdict(list)
        for row in rows:
            if str(row["type"]) == "attempt.succeeded":
                step = str(_payload(row).get("step") or row["step_id"])
                success_attempts[step].append(int(_payload(row).get("attempt_no") or 0))
        redone = [step for step, nos in success_attempts.items() if len(nos) > 1]
        metrics.recovery_ok = bool(metrics.run_resumed and metrics.status == "succeeded" and not redone)
        if redone and metrics.error is None:
            metrics.error = f"steps executed twice after recovery: {redone}"
    return metrics


@dataclass
class SuiteMetrics:
    runtime: str = ""
    model: str = ""
    cases: int = 0
    succeeded: int = 0
    success_rate: float = 0.0
    turns_avg: float = 0.0
    tokens_avg: float = 0.0
    wall_ms_avg: float = 0.0
    retries_total: int = 0
    tokens_total: int = 0
    crash_cases: int = 0
    recovery_ok: int = 0
    recovery_rate: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def aggregate(results: Sequence[TaskMetrics], *, runtime: str = "", model: str = "") -> SuiteMetrics:
    total = len(results)
    suite = SuiteMetrics(runtime=runtime, model=model, cases=total)
    if not total:
        return suite
    suite.succeeded = sum(1 for r in results if r.ok)
    suite.success_rate = round(suite.succeeded / total, 4)
    suite.turns_avg = round(sum(r.turns for r in results) / total, 2)
    suite.tokens_avg = round(sum(r.tokens for r in results) / total, 2)
    suite.wall_ms_avg = round(sum(r.wall_ms for r in results) / total, 2)
    suite.retries_total = sum(r.retries for r in results)
    suite.tokens_total = sum(r.tokens for r in results)
    crashed = [r for r in results if r.crashed]
    suite.crash_cases = len(crashed)
    if crashed:
        suite.recovery_ok = sum(1 for r in crashed if r.recovery_ok)
        suite.recovery_rate = round(suite.recovery_ok / len(crashed), 4)
    return suite


def metric_table(results: Iterable[TaskMetrics]) -> list[tuple[Any, ...]]:
    """Rows for the CLI table: one line per case, no interpretation."""
    rows: list[tuple[Any, ...]] = []
    for r in results:
        rows.append(
            (
                r.case_id or r.task_id,
                r.expect,
                r.status,
                "PASS" if r.ok else "FAIL",
                r.turns,
                r.retries,
                r.tokens,
                r.wall_ms,
                "yes" if r.recovery_ok else ("-" if r.recovery_ok is None else "NO"),
            ),
        )
    return rows
