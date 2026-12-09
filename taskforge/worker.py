"""Worker: the process that makes a task live.

It is the only component that *drives* state. Its loop is deliberately boring:

    boot()  -> recover()          # heal whatever a previous crash left open
    submit() -> task + run + plan # user intent becomes durable rows
    drive()  -> claim/dispatch/close, until nothing is dispatchable
             -> finalize_run()

The worker never holds task state in memory across a dispatch. Everything it
needs for the next step comes out of ``claim_next_step()`` in one transaction,
so being killed at any instant loses at most the in-flight step — which is
exactly the thing ``recover()`` knows how to redo.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .adapters.base import AgentRuntime, StepRequest
from .core import state
from .core.ledger import AttemptContext, Ledger, RecoveryReport
from .modules.taskrun.planner import PlanSpec


@dataclass
class SubmitResult:
    task_id: str
    run_id: str
    created: bool


@dataclass
class RunOutcome:
    task_id: str
    run_id: str
    status: str
    steps: list[dict[str, Any]]
    dispatches: int

    @property
    def ok(self) -> bool:
        return self.status == state.RUN_SUCCEEDED


class Worker:
    def __init__(
        self,
        ledger: Ledger,
        runtime: AgentRuntime,
        *,
        max_attempts: int = 3,
        log: Callable[[str], None] = print,
    ) -> None:
        self.ledger = ledger
        self.runtime = runtime
        self.max_attempts = max(1, int(max_attempts))
        self.log = log

    # ------------------------------------------------------------------- boot

    def boot(self) -> RecoveryReport:
        """Heal the ledger. Must run before driving anything."""
        report = self.ledger.recover()
        if report.clean:
            self.log("[worker] boot: ledger clean, nothing to recover")
        else:
            self.log(
                f"[worker] boot: recovered {len(report.interrupted_runs)} run(s), "
                f"{len(report.interrupted_attempts)} interrupted attempt(s), "
                f"re-queued {len(report.requeued_steps)} step(s): {report.requeued_steps}",
            )
        return report

    # ----------------------------------------------------------------- submit

    def submit(
        self,
        plan: PlanSpec,
        *,
        title: str,
        goal: str,
        external_key: str | None = None,
    ) -> SubmitResult:
        """Idempotent: the same ``external_key`` yields the same task+run."""
        steps = plan.as_dicts()
        if external_key:
            existing = self.ledger.conn.execute(
                "SELECT task_id FROM task WHERE external_key=?", (external_key,),
            ).fetchone()
            if existing is not None:
                task_id = str(existing["task_id"])
                run = self.ledger.active_run(task_id)
                if run is not None:
                    return SubmitResult(task_id=task_id, run_id=str(run["run_id"]), created=False)

        task_id = self.ledger.create_task(title=title, goal=goal, external_key=external_key)
        run_id = self.ledger.start_run(task_id)
        self.ledger.set_plan(run_id, steps)
        self.log(f"[worker] submitted task={task_id} run={run_id} steps={len(steps)}")
        return SubmitResult(task_id=task_id, run_id=run_id, created=True)

    # ------------------------------------------------------------------ drive

    def drive(self, task_id: str) -> RunOutcome:
        """Drive a task to a terminal state, resuming its run if it was interrupted."""
        run = self.ledger.active_run(task_id)
        if run is None:
            task = self.ledger.task(task_id)
            if task["status"] in state.TASK_TERMINAL:
                return RunOutcome(task_id, "", str(task["status"]), [], 0)
            run_id = self.ledger.start_run(task_id)
        else:
            run_id = str(run["run_id"])
        return self.drive_run(run_id)

    def drive_run(self, run_id: str) -> RunOutcome:
        self.ledger.ensure_run_running(run_id)
        run = self.ledger.conn.execute("SELECT * FROM task_run WHERE run_id=?", (run_id,)).fetchone()
        task_id = str(run["task_id"])

        planned = len(self.ledger.steps(run_id))
        budget = max(4, planned * (self.max_attempts + 1) + 4)
        dispatches = 0

        while dispatches < budget:
            ctx = self.ledger.claim_next_step(run_id)
            if ctx is None:
                break
            dispatches += 1
            self.dispatch(ctx)

        status = self.ledger.finalize_run(run_id)
        return RunOutcome(
            task_id=task_id,
            run_id=run_id,
            status=status,
            steps=self._step_summary(run_id),
            dispatches=dispatches,
        )

    def dispatch(self, ctx: AttemptContext) -> None:
        """Execute one claimed attempt and close it in the ledger. Never raises."""
        request = StepRequest(
            task_id=ctx.task_id,
            run_id=ctx.run_id,
            step_id=ctx.step_id,
            step_name=ctx.step_name,
            step_kind=ctx.step_kind,
            step_input=ctx.step_input,
            attempt_no=ctx.attempt_no,
            thread_id=ctx.thread_id,
            resumed=ctx.resumed,
        )
        # Evidence only: what checkpoint did this dispatch inherit?
        inherited = self.runtime.checkpoint_of(ctx.thread_id)
        if ctx.resumed and inherited:
            self.ledger.note_checkpoint_in(ctx.attempt_id, inherited)
        resumed_note = f" (resumed from {inherited})" if ctx.resumed and inherited else ""
        self.log(
            f"[worker] dispatch step={ctx.step_name} attempt={ctx.attempt_no} "
            f"thread={ctx.thread_id}{resumed_note}",
        )
        try:
            result = self.runtime.execute(request)
        except Exception as exc:  # noqa: BLE001 - step failures are data, not crashes
            step_status = self.ledger.finish_attempt(
                ctx,
                status=state.ATTEMPT_FAILED,
                error=f"{type(exc).__name__}: {exc}",
                max_attempts=self.max_attempts,
            )
            self.log(f"[worker] step={ctx.step_name} attempt={ctx.attempt_no} failed -> {step_status}")
            return
        self.ledger.finish_attempt(
            ctx,
            status=state.ATTEMPT_SUCCEEDED,
            output=result.output,
            checkpoint_id=result.checkpoint_id,
            tokens=result.tokens,
            duration_ms=result.duration_ms,
            max_attempts=self.max_attempts,
        )
        self.log(
            f"[worker] step={ctx.step_name} succeeded checkpoint={result.checkpoint_id} "
            f"duration={result.duration_ms}ms",
        )

    def _step_summary(self, run_id: str) -> list[dict[str, Any]]:
        return [
            {
                "seq": int(row["seq"]),
                "name": str(row["name"]),
                "status": str(row["status"]),
                "attempts": int(row["attempt_count"]),
                "checkpoint": row["checkpoint_id"],
            }
            for row in self.ledger.steps(run_id)
        ]
