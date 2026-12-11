"""Benchmark runner: the only place that turns cases into measurements.

Rules it follows, because a benchmark that cheats is worse than no benchmark:

1. **Same entry point as production.** Every case goes through
   ``Worker.submit`` + ``Worker.drive``. The runner never writes ledger rows
   itself, so what it measures is what a user would get.
2. **Isolation.** One SQLite file and one artifact dir per case: a leaked
   state between cases would make the baseline non-reproducible.
3. **Crash cases are actually crashed.** Phase 1 is a real child process that
   SIGKILLs itself mid-dispatch; the parent then reopens the database and
   resumes. If the child exits cleanly, the case is a FAIL, not a pass.
4. **Measure after the fact.** Metrics come from ``collect_metrics`` (the
   spine), never from counters the runner kept in memory.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ...core.db import open_ledger
from ...worker import Worker
from .cases import EvalCase
from .metrics import SuiteMetrics, TaskMetrics, aggregate, collect_metrics
from .runtime import RuntimeSpec, SkillRoutingRuntime, build_runtime

REPO_ROOT = Path(__file__).resolve().parents[3]
SIGKILL_EXIT_CODE = 137 if os.name == "nt" else -9


@dataclass
class SuiteResult:
    suite: SuiteMetrics
    results: list[TaskMetrics] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    case_dirs: dict[str, Path] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors and all(r.ok for r in self.results)


def _task_id_for(db: Path, external_key: str) -> str:
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute("SELECT task_id FROM task WHERE external_key=?", (external_key,)).fetchone()
        if row is None:
            raise RuntimeError(f"case run did not create a task for external_key={external_key!r}")
        return str(row[0])
    finally:
        conn.close()


def _phase1_crawl(case: EvalCase, spec: RuntimeSpec, db: Path, workdir: Path, log: Callable[[str], None]) -> str | None:
    """Run the doomed phase 1 in a child process. Returns an error string on failure."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [
        sys.executable, "-m", "taskforge.modules.eval.case_runner",
        "--db", str(db),
        "--workdir", str(workdir),
        "--case", case.case_id,
        "--crash-on", str(case.crash_on),
        *spec.child_args(),
    ]
    log(f"[eval] {case.case_id}: phase 1 (expect SIGKILL, {SIGKILL_EXIT_CODE})")
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != SIGKILL_EXIT_CODE:
        return (
            f"{case.case_id}: phase 1 exited {proc.returncode}, expected {SIGKILL_EXIT_CODE} — "
            f"the crash was not real, so the recovery number would be meaningless. "
            f"stderr tail: {proc.stderr.strip()[-400:]}"
        )
    return None


def _finish_case(
    case: EvalCase,
    spec: RuntimeSpec,
    db: Path,
    workdir: Path,
    log: Callable[[str], None],
    skill_router: object | None = None,
) -> None:
    """Phase 2 (or the whole run, for non-crash cases): boot, submit, drive."""
    conn, ledger = open_ledger(db)
    try:
        runtime = build_runtime(spec, workdir, case)
        if skill_router is not None:
            runtime = SkillRoutingRuntime(runtime, skill_router)
        worker = Worker(ledger, runtime, max_attempts=spec.max_attempts, log=log)
        worker.boot()  # on a crashed case this is where recovery happens
        submitted = worker.submit(
            case.plan,
            title=case.title,
            goal=case.goal,
            external_key=f"eval:{case.case_id}",
        )
        worker.drive(submitted.task_id)
    finally:
        conn.close()


def run_suite(
    cases: Sequence[EvalCase],
    spec: RuntimeSpec,
    out_dir: str | Path,
    *,
    log: Callable[[str], None] = print,
    skill_router: object | None = None,
) -> SuiteResult:
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    result = SuiteResult(suite=SuiteMetrics(runtime=spec.label(), model=spec.model or "-"))

    for case in cases:
        case_dir = root / case.case_id
        if case_dir.exists():
            shutil.rmtree(case_dir)
        workdir = case_dir / "work"
        workdir.mkdir(parents=True, exist_ok=True)
        db = case_dir / "ledger.db"
        result.case_dirs[case.case_id] = case_dir

        try:
            if skill_router is not None:
                skill_router.prepare_case(case.case_id, total_steps=len(case.plan.steps))  # type: ignore[attr-defined]
            if case.crash_on:
                error = _phase1_crawl(case, spec, db, workdir, log)
                if error:
                    result.errors.append(error)
                    log(f"[eval] {case.case_id}: {error}")
                    continue
                # Phase 2: same entry point, but with the runtime un-wrapped, so
                # it can finish the step the crashed process started.
                case = EvalCase(
                    case_id=case.case_id, title=case.title, goal=case.goal, plan=case.plan,
                    expect=case.expect, crash_on=None, fail_on=case.fail_on,
                    fail_times=case.fail_times, tags=case.tags,
                )
            _finish_case(case, spec, db, workdir, log, skill_router)
        except Exception as exc:  # noqa: BLE001 - a broken case is data
            result.errors.append(f"{case.case_id}: {type(exc).__name__}: {exc}")
            log(f"[eval] {case.case_id}: {type(exc).__name__}: {exc}")
            continue

        conn, ledger = open_ledger(db)
        try:
            task_id = _task_id_for(db, f"eval:{case.case_id}")
            metrics = collect_metrics(ledger, task_id, expect=case.expect)
        finally:
            conn.close()
        metrics.case_id = case.case_id
        result.results.append(metrics)
        log(
            f"[eval] {case.case_id}: {metrics.status} (expect {case.expect}) "
            f"turns={metrics.turns} retries={metrics.retries} tokens={metrics.tokens}",
        )

    result.suite = aggregate(result.results, runtime=spec.label(), model=spec.model or "-")
    return result

