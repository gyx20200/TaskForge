"""Internal entry point: run ONE evaluation case through the real submit path.

``python -m taskforge.modules.eval.case_runner --db ... --workdir ... --case crash-recovery --runtime simulated --crash-on compose_report``

Why this module exists at all: a SIGKILL cannot be simulated in-process. The
recovery case needs the worker to die *inside* a dispatch, and the only honest
way to do that is a real child process. So the evaluation runner spawns this
module for the "phase 1" of a crash case, then reopens the same database to
recover and finish — the same two-phase flow the demo uses, driven by the same
``Worker.submit`` / ``Worker.drive`` entry points a user would drive.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from ...core.db import open_ledger
from ...worker import Worker
from .cases import EvalCase, get_case
from .runtime import CrashRuntime, RuntimeSpec, build_runtime


def run_case(case: EvalCase, spec: RuntimeSpec, *, db: str | Path, workdir: str | Path, log=print) -> int:
    """Submit and drive one case; returns a process-style exit code."""
    conn, ledger = open_ledger(db)
    try:
        runtime = build_runtime(spec, workdir, case)
        if case.crash_on:
            # Phase 1 dies here: the wrapped runtime kills this process before
            # the step executes, leaving a dirty attempt for recovery to find.
            runtime = CrashRuntime(runtime, case.crash_on)
        worker = Worker(ledger, runtime, max_attempts=spec.max_attempts, log=log)
        worker.boot()
        submitted = worker.submit(
            case.plan,
            title=case.title,
            goal=case.goal,
            external_key=f"eval:{case.case_id}",
        )
        outcome = worker.drive(submitted.task_id)
        return 0 if outcome.status == case.expect else 1
    finally:
        conn.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="taskforge-eval-case", description="run one eval case")
    parser.add_argument("--db", required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--case", required=True, help="case id, see taskforge.modules.eval.cases")
    parser.add_argument("--runtime", default="simulated", choices=("simulated", "octop"))
    parser.add_argument("--model", default="")
    parser.add_argument("--agent-factory", default="", help="module:callable that builds the upstream agent")
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--crash-on", default=None, metavar="STEP")
    args = parser.parse_args(argv)

    case = get_case(args.case)
    spec = RuntimeSpec(
        kind=args.runtime,
        model=args.model,
        agent_factory=args.agent_factory,
        max_attempts=args.max_attempts,
    )
    if args.crash_on:
        # The fault is injected by the runner wrapper, not by the case, so the
        # exact same case also runs to completion elsewhere.
        case = EvalCase(
            case_id=case.case_id,
            title=case.title,
            goal=case.goal,
            plan=case.plan,
            expect=case.expect,
            crash_on=args.crash_on,
            fail_on=case.fail_on,
            fail_times=case.fail_times,
            tags=case.tags,
        )
    return run_case(case, spec, db=args.db, workdir=args.workdir)


if __name__ == "__main__":
    sys.exit(main())
