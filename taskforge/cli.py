"""Command line entry point: ``python -m taskforge.cli <command>``.

Commands
    run     boot the worker (which recovers first), submit the demo plan, drive it
    status  render the ledger: task, run, steps, attempts, checkpoint chain, events
    probe   report the installed Octop Harness contract (version + real signatures)
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import unicodedata
from pathlib import Path
from typing import Any, Sequence

from .adapters.simulated import SimulatedRuntime
from .core import state
from .core.db import connect, init_schema
from .core.ledger import Ledger
from .modules.taskrun.planner import two_phase_report_plan
from .worker import Worker

DEFAULT_DB = ".state/taskforge.db"
DEFAULT_WORK = ".state/work"
DEMO_TASK_KEY = "demo:two-phase-crash"


def open_ledger(db_path: str | Path) -> tuple[sqlite3.Connection, Ledger]:
    conn = connect(db_path)
    init_schema(conn)
    return conn, Ledger(conn)


# --------------------------------------------------------------------- rendering


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    cells = [[("" if cell is None else str(cell)) for cell in row] for row in rows]
    widths = [_display_width(h) for h in headers]
    for row in cells:
        for index, cell in enumerate(row):
            if index < len(widths):
                widths[index] = max(widths[index], _display_width(cell))
    lines = ["  ".join(_pad(h, widths[i]) for i, h in enumerate(headers))]
    lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in cells:
        lines.append("  ".join(_pad(cell, widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def render_task(ledger: Ledger, task_id: str, *, event_limit: int = 40) -> str:
    task = ledger.task(task_id)
    out: list[str] = []
    out.append(f"task {task_id}  status={task['status']}  title={task['title']}")
    out.append(
        table(
            ["run_id", "attempt", "status", "thread_id", "latest_checkpoint"],
            [
                (r["run_id"], r["attempt_no"], r["status"], r["thread_id"], r["checkpoint_id"])
                for r in ledger.conn.execute(
                    "SELECT * FROM task_run WHERE task_id=? ORDER BY attempt_no", (task_id,),
                )
            ],
        ),
    )
    for run in ledger.conn.execute("SELECT * FROM task_run WHERE task_id=? ORDER BY attempt_no", (task_id,)):
        run_id = str(run["run_id"])
        steps = ledger.steps(run_id)
        if not steps:
            continue
        out.append("")
        out.append(f"steps of run {run_id}")
        out.append(
            table(
                ["seq", "name", "status", "dispatches", "checkpoint", "error"],
                [
                    (s["seq"], s["name"], s["status"], s["attempt_count"], s["checkpoint_id"], s["error"])
                    for s in steps
                ],
            ),
        )
        attempts = ledger.attempts(run_id)
        if attempts:
            out.append("")
            out.append(f"attempts of run {run_id}")
            out.append(
                table(
                    ["step", "attempt", "status", "checkpoint_in", "checkpoint_out", "tokens", "ms"],
                    [
                        (
                            a["step_name"],
                            a["attempt_no"],
                            a["status"],
                            a["checkpoint_in"],
                            a["checkpoint_out"],
                            a["tokens"],
                            a["duration_ms"],
                        )
                        for a in attempts
                    ],
                ),
            )

    chain = ledger.checkpoint_chain(task_id)
    out.append("")
    out.append("checkpoint chain  task_id -> run_id -> thread_id -> checkpoint_id")
    out.append(
        table(
            ["run", "thread_id", "step", "attempt", "attempt_status", "ckpt_in", "ckpt_out"],
            [
                (c["run_attempt"], c["thread_id"], c["step_name"], c["step_attempt"], c["attempt_status"],
                 c["checkpoint_in"], c["checkpoint_out"])
                for c in chain
            ],
        ),
    )

    out.append("")
    out.append(f"event spine (last {event_limit})")
    rows = list(
        ledger.conn.execute(
            "SELECT * FROM event WHERE task_id=? ORDER BY event_id DESC LIMIT ?", (task_id, event_limit),
        ),
    )
    out.append(
        table(
            ["event_id", "type", "step", "payload"],
            [
                (
                    row["event_id"],
                    row["type"],
                    json.loads(row["payload"]).get("step", ""),
                    _compact(row["payload"]),
                )
                for row in reversed(rows)
            ],
        ),
    )
    return "\n".join(out)


def _compact(payload: str, limit: int = 96) -> str:
    try:
        data = json.loads(payload)
    except ValueError:
        return payload[:limit]
    for noisy in ("goal", "input", "output", "thread_id"):
        data.pop(noisy, None)
    text = json.dumps(data, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------------- commands


def cmd_run(args: argparse.Namespace) -> int:
    _, ledger = open_ledger(args.db)
    runtime = SimulatedRuntime(args.workdir, crash_on=args.crash_on)
    worker = Worker(ledger, runtime, max_attempts=args.max_attempts)
    worker.boot()

    plan = two_phase_report_plan()
    submitted = worker.submit(
        plan,
        title="两阶段报告任务（演示崩溃恢复）",
        goal="先采集数据，再基于采集结果生成报告；中途进程被 SIGKILL 也必须能续跑",
        external_key=DEMO_TASK_KEY,
    )
    outcome = worker.drive(submitted.task_id)
    print()
    print(render_task(ledger, submitted.task_id))
    print()
    print(
        f"outcome: run={outcome.run_id} status={outcome.status} "
        f"dispatches={outcome.dispatches} steps={[s['name'] + ':' + s['status'] for s in outcome.steps]}",
    )
    return 0 if outcome.ok else 1


def cmd_status(args: argparse.Namespace) -> int:
    conn, ledger = open_ledger(args.db)
    try:
        task_ids = [args.task] if args.task else ledger.task_ids()
        if not task_ids:
            print(f"no tasks in {args.db}")
            return 0
        for task_id in task_ids:
            print(render_task(ledger, task_id))
            print()
        return 0
    finally:
        conn.close()


def cmd_probe(_args: argparse.Namespace) -> int:
    from .adapters.octop import probe_upstream

    report = probe_upstream()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("installed") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="taskforge", description="TaskForge CLI (phase 1: TaskRun Manager)")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="boot worker, recover, submit the demo plan and drive it")
    run.add_argument("--db", default=DEFAULT_DB, help=f"ledger path (default {DEFAULT_DB})")
    run.add_argument("--workdir", default=DEFAULT_WORK, help=f"artifact dir (default {DEFAULT_WORK})")
    run.add_argument("--crash-on", default=None, metavar="STEP", help="SIGKILL self while executing this step")
    run.add_argument("--max-attempts", type=int, default=3)
    run.set_defaults(func=cmd_run)

    status = sub.add_parser("status", help="render the ledger")
    status.add_argument("--db", default=DEFAULT_DB)
    status.add_argument("--task", default=None)
    status.set_defaults(func=cmd_status)

    probe = sub.add_parser("probe", help="report the installed Octop Harness contract")
    probe.set_defaults(func=cmd_probe)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
