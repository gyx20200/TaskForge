"""The ledger: the only thing allowed to write TaskForge state.

Two jobs, always performed in one database transaction:

1. mutate the projection tables (``task`` / ``task_run`` / ``step`` / ``attempt``)
2. append the corresponding rows to ``event`` — the spine

Anything that reads task state (CLI, future Skill Evolution, future Evaluation)
reads the projection; anything that wants *history* replays the spine. Because
both are written atomically, a consumer that has seen an event can trust the
state that event describes survived the crash.

Single-writer invariant
-----------------------
``recover()`` assumes it is the *only* live writer: it treats every open
attempt as "abandoned by a dead process" and requeues it. That is true for
phase 1 (single process, single worker). Once we add a second worker, this
must become lease-based: ``attempt`` gains ``lease_owner`` + ``lease_expires_at``
and recovery only reclaims *expired* leases. Nothing else in this file changes.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import state
from .db import transaction
from .ids import new_id


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def thread_id_for(task_id: str, run_attempt_no: int) -> str:
    """Derive the upstream checkpoint namespace for a run.

    Deterministic on purpose: after a crash the worker recomputes this from
    ``task_id`` + the run's ``attempt_no``. There is no "where did I put the
    thread id" problem, because the thread id is a function of ledger state.
    """
    return f"tf-{task_id}-r{run_attempt_no}"


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str, sort_keys=True)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class AttemptContext:
    """Everything the worker needs to dispatch one step, resolved atomically."""

    task_id: str
    run_id: str
    run_attempt_no: int
    step_id: str
    step_name: str
    step_kind: str
    step_input: dict[str, Any]
    attempt_id: str
    attempt_no: int
    thread_id: str

    @property
    def resumed(self) -> bool:
        """True when this dispatch follows an earlier one (crash/retry)."""
        return self.attempt_no > 1


@dataclass
class RecoveryReport:
    """What ``recover()`` repaired on boot. Printed by the worker, asserted by the demo."""

    interrupted_runs: list[str] = field(default_factory=list)
    interrupted_attempts: list[str] = field(default_factory=list)
    requeued_steps: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not (self.interrupted_runs or self.interrupted_attempts or self.requeued_steps)


class Ledger:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # ------------------------------------------------------------------ writes

    def create_task(
        self,
        *,
        title: str,
        goal: str,
        external_key: str | None = None,
        tags: Sequence[str] = (),
    ) -> str:
        """Create a task, or return the existing one for a repeated ``external_key``."""
        with transaction(self.conn) as c:
            if external_key:
                row = c.execute("SELECT task_id FROM task WHERE external_key=?", (external_key,)).fetchone()
                if row is not None:
                    return str(row["task_id"])
            task_id = new_id("task")
            now = utcnow()
            c.execute(
                "INSERT INTO task(task_id, title, goal, status, tags, external_key, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (task_id, title, goal, state.TASK_PENDING, _dumps(list(tags)), external_key, now, now),
            )
            self._emit(c, "task.created", task_id=task_id, title=title, goal=goal)
        return task_id

    def start_run(self, task_id: str) -> str:
        """Open an execution attempt for a task. One run owns exactly one thread."""
        with transaction(self.conn) as c:
            task = self._require(c, "task", "task_id", task_id)
            next_no = int(
                c.execute("SELECT COALESCE(MAX(attempt_no),0)+1 FROM task_run WHERE task_id=?", (task_id,)).fetchone()[0],
            )
            run_id = new_id("run")
            thread_id = thread_id_for(task_id, next_no)
            now = utcnow()
            c.execute(
                "INSERT INTO task_run(run_id, task_id, attempt_no, status, thread_id, created_at, started_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (run_id, task_id, next_no, state.RUN_PENDING, thread_id, now, None),
            )
            self._emit(c, "run.created", task_id=task_id, run_id=run_id, attempt_no=next_no, thread_id=thread_id)
            if task["status"] in (state.TASK_PENDING, state.TASK_FAILED):
                self._set_status(c, "task", "task_id", task_id, "task", state.TASK_RUNNING)
                self._emit(c, "task.running", task_id=task_id, run_id=run_id)
        return run_id

    def set_plan(self, run_id: str, steps: Sequence[Mapping[str, Any]]) -> None:
        """Persist the plan as step rows. Called once per run, before any dispatch."""
        with transaction(self.conn) as c:
            run = self._require(c, "task_run", "run_id", run_id)
            now = utcnow()
            for seq, spec in enumerate(steps, start=1):
                step_id = new_id("step")
                name = str(spec["name"])
                c.execute(
                    "INSERT INTO step(step_id, run_id, seq, name, kind, status, depends_on, input,"
                    " attempt_count, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        step_id,
                        run_id,
                        seq,
                        name,
                        str(spec.get("kind") or "agent"),
                        state.STEP_PENDING,
                        _dumps(list(spec.get("depends_on") or [])),
                        _dumps(spec.get("input") or {}),
                        0,
                        now,
                        now,
                    ),
                )
                self._emit(
                    c,
                    "step.planned",
                    task_id=run["task_id"],
                    run_id=run_id,
                    step_id=step_id,
                    seq=seq,
                    name=name,
                    depends_on=list(spec.get("depends_on") or []),
                )
            c.execute("UPDATE task_run SET plan=? WHERE run_id=?", (_dumps(list(steps)), run_id))
            self._emit(c, "run.planned", task_id=run["task_id"], run_id=run_id, steps=len(steps))

    def ensure_run_running(self, run_id: str) -> None:
        with transaction(self.conn) as c:
            run = self._require(c, "task_run", "run_id", run_id)
            if run["status"] == state.RUN_INTERRUPTED:
                self._set_status(c, "task_run", "run_id", run_id, "run", state.RUN_RUNNING)
                self._emit(c, "run.resumed", task_id=run["task_id"], run_id=run_id, thread_id=run["thread_id"])
            elif run["status"] == state.RUN_PENDING:
                self._set_status(
                    c, "task_run", "run_id", run_id, "run", state.RUN_RUNNING, started_at=utcnow(),
                )
                self._emit(c, "run.started", task_id=run["task_id"], run_id=run_id, thread_id=run["thread_id"])

    def claim_next_step(self, run_id: str) -> AttemptContext | None:
        """Atomically pick the next ready step, mark it running, open an attempt.

        Returns ``None`` when no step is dispatchable: either everything that
        can run has run, or the remaining steps are blocked on a failed
        dependency (the caller finalizes the run in both cases).
        """
        with transaction(self.conn) as c:
            run = self._require(c, "task_run", "run_id", run_id)
            # An attempt may only exist inside a running run: promote the run
            # here so the invariant holds even for callers that skip drive_run().
            if run["status"] == state.RUN_PENDING:
                self._set_status(
                    c, "task_run", "run_id", run_id, "run", state.RUN_RUNNING, started_at=utcnow(),
                )
                self._emit(c, "run.started", task_id=str(run["task_id"]), run_id=run_id, thread_id=str(run["thread_id"]))
            elif run["status"] == state.RUN_INTERRUPTED:
                self._set_status(c, "task_run", "run_id", run_id, "run", state.RUN_RUNNING)
                self._emit(c, "run.resumed", task_id=str(run["task_id"]), run_id=run_id, thread_id=str(run["thread_id"]))
            rows = c.execute("SELECT * FROM step WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()
            if not rows:
                return None
            satisfied = {str(r["name"]) for r in rows if r["status"] == state.STEP_SUCCEEDED}
            chosen: sqlite3.Row | None = None
            for row in rows:
                if row["status"] not in (state.STEP_PENDING, state.STEP_READY):
                    continue
                deps = _loads(row["depends_on"], [])
                if all(str(dep) in satisfied for dep in deps):
                    chosen = row
                    break
            if chosen is None:
                return None

            now = utcnow()
            if chosen["status"] == state.STEP_PENDING:
                self._set_status(c, "step", "step_id", str(chosen["step_id"]), "step", state.STEP_READY)
            attempt_no = int(chosen["attempt_count"]) + 1
            attempt_id = new_id("att")
            self._set_status(
                c,
                "step",
                "step_id",
                str(chosen["step_id"]),
                "step",
                state.STEP_RUNNING,
                attempt_count=attempt_no,
                started_at=chosen["started_at"] or now,
                error=None,
            )
            c.execute(
                "INSERT INTO attempt(attempt_id, run_id, step_id, attempt_no, status, thread_id, started_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (attempt_id, run_id, str(chosen["step_id"]), attempt_no, state.ATTEMPT_RUNNING, str(run["thread_id"]), now),
            )
            self._emit(
                c,
                "step.started",
                task_id=str(run["task_id"]),
                run_id=run_id,
                step_id=str(chosen["step_id"]),
                attempt_id=attempt_id,
                step=chosen["name"],
                seq=int(chosen["seq"]),
                attempt_no=attempt_no,
                thread_id=str(run["thread_id"]),
            )
            self._emit(
                c,
                "attempt.started",
                task_id=str(run["task_id"]),
                run_id=run_id,
                step_id=str(chosen["step_id"]),
                attempt_id=attempt_id,
                attempt_no=attempt_no,
                resumed=attempt_no > 1,
            )
            return AttemptContext(
                task_id=str(run["task_id"]),
                run_id=run_id,
                run_attempt_no=int(run["attempt_no"]),
                step_id=str(chosen["step_id"]),
                step_name=str(chosen["name"]),
                step_kind=str(chosen["kind"]),
                step_input=_loads(chosen["input"], {}),
                attempt_id=attempt_id,
                attempt_no=attempt_no,
                thread_id=str(run["thread_id"]),
            )

    def note_checkpoint_in(self, attempt_id: str, checkpoint_id: str | None) -> None:
        """Record the checkpoint an attempt is resuming FROM (evidence, not control)."""
        if not checkpoint_id:
            return
        with transaction(self.conn) as c:
            c.execute("UPDATE attempt SET checkpoint_in=? WHERE attempt_id=?", (checkpoint_id, attempt_id))

    def finish_attempt(
        self,
        ctx: AttemptContext,
        *,
        status: str,
        output: Mapping[str, Any] | None = None,
        error: str | None = None,
        checkpoint_id: str | None = None,
        tokens: int = 0,
        duration_ms: int = 0,
        max_attempts: int = 3,
    ) -> str:
        """Close an attempt and cascade the result onto its step.

        Returns the resulting *step* status: ``succeeded``, ``failed`` or
        ``ready`` (retry scheduled).
        """
        if status not in (state.ATTEMPT_SUCCEEDED, state.ATTEMPT_FAILED, state.ATTEMPT_INTERRUPTED):
            raise ValueError(f"cannot finish an attempt as {status!r}")
        now = utcnow()
        with transaction(self.conn) as c:
            attempt = self._require(c, "attempt", "attempt_id", ctx.attempt_id)
            ensure_ok = attempt["status"]
            state.ensure_transition("attempt", str(ensure_ok), status)
            c.execute(
                "UPDATE attempt SET status=?, finished_at=?, output=?, error=?, checkpoint_out=?,"
                " tokens=?, duration_ms=? WHERE attempt_id=?",
                (
                    status,
                    now,
                    _dumps(output) if output is not None else None,
                    error,
                    checkpoint_id,
                    int(tokens),
                    int(duration_ms),
                    ctx.attempt_id,
                ),
            )
            self._emit(
                c,
                f"attempt.{status}",
                task_id=ctx.task_id,
                run_id=ctx.run_id,
                step_id=ctx.step_id,
                attempt_id=ctx.attempt_id,
                step=ctx.step_name,
                attempt_no=ctx.attempt_no,
                tokens=int(tokens),
                duration_ms=int(duration_ms),
                checkpoint_out=checkpoint_id,
                error=error,
            )
            if status == state.ATTEMPT_SUCCEEDED:
                self._set_status(
                    c,
                    "step",
                    "step_id",
                    ctx.step_id,
                    "step",
                    state.STEP_SUCCEEDED,
                    output=_dumps(output),
                    checkpoint_id=checkpoint_id,
                    finished_at=now,
                    error=None,
                )
                self._emit(
                    c,
                    "step.succeeded",
                    task_id=ctx.task_id,
                    run_id=ctx.run_id,
                    step_id=ctx.step_id,
                    step=ctx.step_name,
                    attempt_no=ctx.attempt_no,
                    duration_ms=int(duration_ms),
                    tokens=int(tokens),
                )
                if checkpoint_id:
                    c.execute("UPDATE task_run SET checkpoint_id=? WHERE run_id=?", (checkpoint_id, ctx.run_id))
                return state.STEP_SUCCEEDED

            if int(attempt["attempt_no"]) >= max_attempts:
                self._set_status(
                    c, "step", "step_id", ctx.step_id, "step", state.STEP_FAILED, error=error, finished_at=now,
                )
                self._emit(
                    c,
                    "step.failed",
                    task_id=ctx.task_id,
                    run_id=ctx.run_id,
                    step_id=ctx.step_id,
                    step=ctx.step_name,
                    attempts=int(attempt["attempt_no"]),
                    error=error,
                )
                return state.STEP_FAILED

            self._set_status(c, "step", "step_id", ctx.step_id, "step", state.STEP_READY, error=error)
            self._emit(
                c,
                "step.retry_scheduled",
                task_id=ctx.task_id,
                run_id=ctx.run_id,
                step_id=ctx.step_id,
                step=ctx.step_name,
                next_attempt=int(attempt["attempt_no"]) + 1,
                max_attempts=max_attempts,
                error=error,
            )
            return state.STEP_READY

    def finalize_run(self, run_id: str) -> str:
        """Close the run if, and only if, no step can run any more.

        Steps that can never run because an ancestor failed are cascaded to
        ``skipped`` first — otherwise the run would sit in ``running`` forever
        waiting on a dependency that is already dead.
        """
        with transaction(self.conn) as c:
            run = self._require(c, "task_run", "run_id", run_id)
            if run["status"] in state.RUN_TERMINAL:
                return str(run["status"])
            rows = [dict(r) for r in c.execute("SELECT * FROM step WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()]
            now = utcnow()
            status_of = {str(r["name"]): str(r["status"]) for r in rows}

            changed = True
            while changed:
                changed = False
                for row in rows:
                    if row["status"] not in (state.STEP_PENDING, state.STEP_READY):
                        continue
                    deps = _loads(row["depends_on"], [])
                    blockers = [d for d in deps if status_of.get(str(d)) in (state.STEP_FAILED, state.STEP_SKIPPED)]
                    if not blockers:
                        continue
                    self._set_status(
                        c, "step", "step_id", str(row["step_id"]), "step", state.STEP_SKIPPED,
                        error=f"unreachable: dependency {blockers} did not succeed", finished_at=now,
                    )
                    self._emit(
                        c, "step.skipped",
                        task_id=str(run["task_id"]), run_id=run_id, step_id=str(row["step_id"]),
                        step=str(row["name"]), blocked_by=blockers,
                    )
                    row["status"] = state.STEP_SKIPPED
                    status_of[str(row["name"])] = state.STEP_SKIPPED
                    changed = True

            statuses = [str(r["status"]) for r in rows]
            if any(s in (state.STEP_PENDING, state.STEP_READY, state.STEP_RUNNING) for s in statuses):
                return str(run["status"])  # still in flight
            task_id = str(run["task_id"])
            failed = [r for r in rows if str(r["status"]) == state.STEP_FAILED]
            if failed:
                err = f"step {failed[0]['name']!r} failed: {failed[0]['error'] or 'unknown error'}"
                self._set_status(
                    c, "task_run", "run_id", run_id, "run", state.RUN_FAILED, finished_at=now, error=err,
                )
                self._emit(c, "run.failed", task_id=task_id, run_id=run_id, error=err, failed_steps=len(failed))
                self._set_status(c, "task", "task_id", task_id, "task", state.TASK_FAILED, finished_at=now)
                self._emit(c, "task.failed", task_id=task_id, run_id=run_id, error=err)
                return state.RUN_FAILED
            self._set_status(c, "task_run", "run_id", run_id, "run", state.RUN_SUCCEEDED, finished_at=now, error=None)
            self._emit(c, "run.succeeded", task_id=task_id, run_id=run_id, steps=len(rows))
            self._set_status(c, "task", "task_id", task_id, "task", state.TASK_SUCCEEDED, finished_at=now)
            self._emit(c, "task.succeeded", task_id=task_id, run_id=run_id)
            return state.RUN_SUCCEEDED

    # ---------------------------------------------------------------- recovery

    def recover(self) -> RecoveryReport:
        """Repair the state a SIGKILL left behind. Idempotent; safe to run on a clean DB.

        The dirty rows are exactly: attempts still ``running`` (their process is
        gone) and runs still ``running``. Steps go back to ``ready`` so the next
        dispatch is the *same* step with ``attempt_no + 1`` — completed steps are
        never re-executed, and the in-flight one is resumed from its thread.
        """
        report = RecoveryReport()
        with transaction(self.conn) as c:
            open_attempts = c.execute(
                "SELECT a.*, s.name AS step_name FROM attempt a JOIN step s ON s.step_id = a.step_id"
                " WHERE a.status = ? ORDER BY a.started_at",
                (state.ATTEMPT_RUNNING,),
            ).fetchall()
            now = utcnow()
            for attempt in open_attempts:
                attempt_id = str(attempt["attempt_id"])
                step_id = str(attempt["step_id"])
                run = self._require(c, "task_run", "run_id", str(attempt["run_id"]))
                c.execute(
                    "UPDATE attempt SET status=?, finished_at=?, error=? WHERE attempt_id=?",
                    (
                        state.ATTEMPT_INTERRUPTED,
                        now,
                        "process terminated while the attempt was in flight",
                        attempt_id,
                    ),
                )
                self._set_status(c, "step", "step_id", step_id, "step", state.STEP_READY,
                                 error="interrupted; re-dispatched after recovery")
                self._emit(
                    c,
                    "attempt.interrupted",
                    task_id=str(run["task_id"]),
                    run_id=str(attempt["run_id"]),
                    step_id=step_id,
                    attempt_id=attempt_id,
                    step=attempt["step_name"],
                    attempt_no=int(attempt["attempt_no"]),
                )
                self._emit(
                    c,
                    "step.requeued",
                    task_id=str(run["task_id"]),
                    run_id=str(attempt["run_id"]),
                    step_id=step_id,
                    step=attempt["step_name"],
                    next_attempt=int(attempt["attempt_no"]) + 1,
                    reason="recovery",
                )
                report.interrupted_attempts.append(attempt_id)
                report.requeued_steps.append(str(attempt["step_name"]))

            interrupted_runs = c.execute(
                "SELECT * FROM task_run WHERE status = ? ORDER BY created_at", (state.RUN_RUNNING,),
            ).fetchall()
            for run in interrupted_runs:
                self._set_status(c, "task_run", "run_id", str(run["run_id"]), "run", state.RUN_INTERRUPTED)
                self._emit(
                    c,
                    "run.interrupted",
                    task_id=str(run["task_id"]),
                    run_id=str(run["run_id"]),
                    thread_id=str(run["thread_id"]),
                )
                report.interrupted_runs.append(str(run["run_id"]))
        return report

    # ------------------------------------------------------------------ reads

    def active_run(self, task_id: str) -> sqlite3.Row | None:
        """Latest run that has not reached a terminal state (pending counts)."""
        return self.conn.execute(
            "SELECT * FROM task_run WHERE task_id=? AND status IN (?,?,?) ORDER BY attempt_no DESC LIMIT 1",
            (task_id, state.RUN_PENDING, state.RUN_RUNNING, state.RUN_INTERRUPTED),
        ).fetchone()

    def task(self, task_id: str) -> sqlite3.Row:
        return self._require(self.conn, "task", "task_id", task_id)

    def steps(self, run_id: str) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM step WHERE run_id=? ORDER BY seq", (run_id,)).fetchall())

    def attempts(self, run_id: str) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT a.*, s.name AS step_name FROM attempt a JOIN step s ON s.step_id = a.step_id"
                " WHERE a.run_id=? ORDER BY s.seq, a.attempt_no",
                (run_id,),
            ).fetchall(),
        )

    def events_since(self, cursor: int = 0, limit: int = 500) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM event WHERE event_id > ? ORDER BY event_id LIMIT ?", (int(cursor), int(limit)),
            ).fetchall(),
        )

    def event_count(self) -> int:
        return int(self.conn.execute("SELECT COALESCE(MAX(event_id),0) FROM event").fetchone()[0])

    def checkpoint_chain(self, task_id: str) -> list[sqlite3.Row]:
        """The task_id -> run_id -> thread_id -> checkpoint_id audit trail."""
        return list(
            self.conn.execute(
                """
                SELECT r.run_id, r.attempt_no AS run_attempt, r.thread_id, r.status AS run_status,
                       s.seq, s.name AS step_name, s.status AS step_status,
                       a.attempt_no AS step_attempt, a.status AS attempt_status,
                       a.checkpoint_in, a.checkpoint_out
                FROM task_run r
                LEFT JOIN step s ON s.run_id = r.run_id
                LEFT JOIN attempt a ON a.step_id = s.step_id
                WHERE r.task_id = ?
                ORDER BY r.attempt_no, s.seq, a.attempt_no
                """,
                (task_id,),
            ).fetchall(),
        )

    def task_ids(self) -> list[str]:
        return [str(r["task_id"]) for r in self.conn.execute("SELECT task_id FROM task ORDER BY created_at")]

    # ---------------------------------------------------------------- internals

    def _require(self, c: sqlite3.Connection, table: str, id_col: str, row_id: str) -> sqlite3.Row:
        row = c.execute(f"SELECT * FROM {table} WHERE {id_col}=?", (row_id,)).fetchone()
        if row is None:
            raise KeyError(f"{table} {row_id!r} not found")
        return row

    def _set_status(
        self,
        c: sqlite3.Connection,
        table: str,
        id_col: str,
        row_id: str,
        kind: str,
        dst: str,
        **fields: Any,
    ) -> str:
        row = self._require(c, table, id_col, row_id)
        state.ensure_transition(kind, str(row["status"]), dst)
        sets: dict[str, Any] = {"status": dst, **fields}
        if table in ("task", "step"):
            sets.setdefault("updated_at", utcnow())
        assignments = ", ".join(f"{key}=?" for key in sets)
        c.execute(f"UPDATE {table} SET {assignments} WHERE {id_col}=?", (*sets.values(), row_id))
        return str(row["status"])

    def _emit(
        self,
        c: sqlite3.Connection,
        event_type: str,
        *,
        task_id: str | None = None,
        run_id: str | None = None,
        step_id: str | None = None,
        attempt_id: str | None = None,
        **payload: Any,
    ) -> None:
        c.execute(
            "INSERT INTO event(ts, type, task_id, run_id, step_id, attempt_id, payload) VALUES(?,?,?,?,?,?,?)",
            (utcnow(), event_type, task_id, run_id, step_id, attempt_id, _dumps(payload)),
        )
