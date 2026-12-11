"""Command line entry point: ``python -m taskforge.cli <command>``.

Commands
    run     boot the worker (which recovers first), submit the demo plan, drive it
    status  render the ledger: task, run, steps, attempts, checkpoint chain, events
    eval    run a benchmark suite through the same submit path, write a baseline report
    probe   report the installed Octop Harness contract (version + real signatures)
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Sequence

from .adapters.simulated import SimulatedRuntime
from .core import state
from .core.db import open_ledger
from .core.ledger import Ledger
from .modules.taskrun.planner import two_phase_report_plan
from .worker import Worker

DEFAULT_DB = ".state/taskforge.db"
DEFAULT_WORK = ".state/work"
DEFAULT_EVAL_RUNS = ".state/eval"
DEFAULT_REPORTS = "reports"
DEMO_TASK_KEY = "demo:two-phase-crash"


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


def cmd_probe(args: argparse.Namespace) -> int:
    from .adapters.base import StepRequest
    from .adapters.octop import OctopRuntime, build_harness_agent, describe_result, probe_upstream

    report = probe_upstream()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report.get("installed"):
        return 1
    if not getattr(args, "call", False):
        return 0

    # One real call, dumping the shape: this is how we learn where a given
    # upstream release hides tokens / text / checkpoints.
    agent = build_harness_agent(model=args.model)
    runtime = OctopRuntime(agent=agent, title="probe")
    request = StepRequest(
        task_id="probe",
        run_id="probe-run",
        step_id="probe-step",
        step_name="ping",
        step_kind="agent",
        step_input={"note": "probe"},
        attempt_no=1,
        thread_id="tf-probe",
    )
    started = time.perf_counter()
    try:
        raw = runtime.call_raw(request)
    finally:
        runtime.close()
    duration_ms = (time.perf_counter() - started) * 1000
    result = runtime.interpret(request, raw, duration_ms)

    print("\n[probe] raw result structure:")
    for line in describe_result(raw):
        print(line)
    print(f"\n[probe] text={result.output['text'][:120]!r}")
    print(f"[probe] tokens={result.tokens}  duration_ms={result.duration_ms}  checkpoint={result.checkpoint_id}")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .modules.eval import RuntimeSpec, environment_meta, get_suite, metric_table, run_suite, write_report

    root = Path(__file__).resolve().parents[1]
    cases = get_suite(args.suite)
    spec = RuntimeSpec(
        kind=args.runtime,
        model=args.model,
        agent_factory=args.agent_factory,
        max_attempts=args.max_attempts,
    )
    print(f"[eval] suite={args.suite} cases={len(cases)} runtime={spec.label()}")
    result = run_suite(cases, spec, Path(args.out) / args.runtime)

    meta = environment_meta(runtime=spec.label(), model=args.model, suite=args.suite, root=root)
    md_path, json_path = write_report(args.reports, result.suite, result.results, meta, stem=args.name)

    print()
    print(
        table(
            ["case", "expect", "got", "result", "turns", "retries", "tokens", "wall_ms", "recovery"],
            metric_table(result.results),
        ),
    )
    print()
    recovery = "-" if result.suite.recovery_rate is None else f"{result.suite.recovery_rate:.0%}"
    print(
        f"success_rate={result.suite.success_rate:.0%}  avg_turns={result.suite.turns_avg}  "
        f"avg_tokens={result.suite.tokens_avg}  avg_wall_ms={result.suite.wall_ms_avg}  recovery={recovery}",
    )
    for error in result.errors:
        print(f"error: {error}")
    print(f"\nreport: {md_path}")
    print(f"json:   {json_path}")
    return 0 if result.ok else 1


def filter_cases(cases: Sequence[Any], selector: str) -> list[Any]:
    """Keep only the cases named in ``--cases``; unknown names are a hard error.

    Selecting a single case is how a high-variance case (e.g. crash-recovery)
    gets measured N times per arm without paying for the whole suite each round.
    Order follows the selector, so reports read in the order you asked for.
    """
    names = [name.strip() for name in selector.split(",") if name.strip()]
    if not names:
        return list(cases)
    known = {case.case_id: case for case in cases}
    missing = [name for name in names if name not in known]
    if missing:
        available = ", ".join(known)
        raise SystemExit(f"unknown case(s): {', '.join(missing)}; available: {available}")
    return [known[name] for name in names]


def cmd_evolve(args: argparse.Namespace) -> int:
    """Learn → install → A/B → report, in one command.

    The order matters and is visible in the output: baseline (no skill),
    extraction from that baseline's ledgers, install, evolved run. If the
    verdict regresses the new skill is rolled back into `.taskforge/attic`.
    """
    from .modules.eval import RuntimeSpec, get_suite
    from .modules.evolution import AgentDistiller, SkillRegistry, TemplateDistiller, run_evolution
    from .modules.evolution.report import write_diff

    root = Path(__file__).resolve().parents[1]
    spec = RuntimeSpec(
        kind=args.runtime,
        model=args.model,
        agent_factory=args.agent_factory,
        max_attempts=args.max_attempts,
    )
    registry = SkillRegistry(root / args.skills_dir)
    distiller: object
    if args.reuse_skill:
        # No distillation this round; the distiller is never called.
        distiller = TemplateDistiller()
    elif args.runtime == "octop":
        from .adapters.octop import resolve_agent_factory

        distiller = AgentDistiller(resolve_agent_factory(args.agent_factory or None, model=args.model or None))
    else:
        distiller = TemplateDistiller()

    suite_cases = filter_cases(get_suite(args.suite), args.cases)
    print(f"[evolve] suite={args.suite} runtime={spec.label()} skills_dir={registry.root}")
    if args.reuse_skill:
        print(f"[evolve] reuse mode: measuring skills/{args.reuse_skill} (no distillation)")
    if args.route_skills != "off":
        print(f"[evolve] route-skills={args.route_skills}: evolved arm sees skills only on qualifying dispatches")
    if not args.gate:
        print("[evolve] gate disabled (--no-gate): distilled skills go straight to the A/B arm")
    elif args.gate_token_ratio != 1.10 or args.gate_turns_ratio != 1.0:
        print(
            f"[evolve] gate ratios: tokens≤{args.gate_token_ratio:g}× "
            f"turns≤{args.gate_turns_ratio:g}× the case baseline"
        )
    if args.cases:
        print(f"[evolve] cases={','.join(case.case_id for case in suite_cases)}")
    try:
        evolution = run_evolution(
            suite_cases,
            spec,
            registry=registry,
            distiller=distiller,
            runs_root=Path(args.runs),
            suite=args.suite,
            skill_limit=args.skill_limit,
            reuse_skill=args.reuse_skill or None,
            route_skills=args.route_skills,
            gate=args.gate,
            gate_token_ratio=args.gate_token_ratio,
            gate_turns_ratio=args.gate_turns_ratio,
        )
    finally:
        close = getattr(distiller, "close", None)
        if callable(close):
            close()

    md_path, json_path = write_diff(
        evolution,
        suite=args.suite,
        spec=spec,
        registry=registry,
        reports_dir=args.reports,
        stem=args.name,
    )

    print()
    print(
        table(
            ["case", "result 无/有", "tokens 无", "tokens 有", "Δtokens", "turns 无", "turns 有", "Δturns"],
            [
                [
                    f"`{row.case_id}`",
                    f"{'PASS' if row.ok_without else 'FAIL'}/{'PASS' if row.ok_with else 'FAIL'}",
                    row.tokens_without,
                    row.tokens_with,
                    f"{row.tokens_delta:+d}",
                    row.turns_without,
                    row.turns_with,
                    f"{row.turns_delta:+d}",
                ]
                for row in evolution.comparisons
            ],
        ),
    )
    print()
    print(
        f"tokens: {evolution.tokens_without} → {evolution.tokens_with}  "
        f"turns: {evolution.turns_without} → {evolution.turns_with}",
    )
    print(f"verdict: {evolution.verdict}")
    for gate_outcome in evolution.gates:
        print(f"gate: {gate_outcome.slug} {gate_outcome.headline()}")
    for note in evolution.notes:
        print(f"note: {note}")
    print(f"\nreport: {md_path}")
    print(f"json:   {json_path}")
    return 0 if evolution.evolved.ok else 1


def cmd_dashboard(args: argparse.Namespace) -> int:
    from .dashboard import write_dashboard

    out = write_dashboard(args.out, reports_dir=args.reports, db_path=args.db, skills_dir=args.skills_dir)
    print(f"dashboard: {out}")
    if args.open:
        import webbrowser

        webbrowser.open(out.resolve().as_uri())
    return 0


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
    probe.add_argument("--call", action="store_true", help="also make one real call and dump the result shape")
    probe.add_argument("--model", default="", help="model id when --call is used")
    probe.set_defaults(func=cmd_probe)

    ev = sub.add_parser("eval", help="run a benchmark suite and write a baseline report")
    ev.add_argument("--suite", default="baseline", choices=("baseline",))
    ev.add_argument("--runtime", default="simulated", choices=("simulated", "octop"))
    ev.add_argument("--model", default="", help="model id for the octop runtime")
    ev.add_argument(
        "--agent-factory",
        default="",
        metavar="MODULE:CALLABLE",
        help="build the upstream HarnessAgent yourself (default: $TASKFORGE_AGENT_FACTORY)",
    )
    ev.add_argument("--out", default=DEFAULT_EVAL_RUNS, help=f"per-case ledgers/artifacts (default {DEFAULT_EVAL_RUNS})")
    ev.add_argument("--reports", default=DEFAULT_REPORTS, help=f"report dir (default {DEFAULT_REPORTS})")
    ev.add_argument("--max-attempts", type=int, default=3)
    ev.add_argument("--name", default=None, help="report file stem (default: eval-<runtime>-<utc stamp>)")
    ev.set_defaults(func=cmd_eval)

    evo = sub.add_parser("evolve", help="learn a skill from a run, then A/B it")
    evo.add_argument("--suite", default="baseline", choices=("baseline",))
    evo.add_argument("--runtime", default="simulated", choices=("simulated", "octop"))
    evo.add_argument("--model", default="", help="model id for the octop runtime")
    evo.add_argument(
        "--agent-factory",
        default="",
        metavar="MODULE:CALLABLE",
        help="build the upstream HarnessAgent yourself (default: $TASKFORGE_AGENT_FACTORY)",
    )
    evo.add_argument("--max-attempts", type=int, default=3)
    evo.add_argument("--skill-limit", type=int, default=1, help="how many skills to learn per run")
    evo.add_argument(
        "--reuse-skill",
        default="",
        metavar="SLUG",
        help="re-measure an existing skills/<slug> instead of distilling a new one",
    )
    evo.add_argument(
        "--route-skills",
        default="shape",
        choices=("off", "shape", "late", "retry"),
        help="when the evolved arm sees skills (default: shape). off=every attempt (upstream default), "
        "shape=multi-step/retry tasks, late=second dispatch on or retry, retry=failed-then-retried only",
    )
    evo.add_argument("--skills-dir", default="skills", help="where learned skills live (default skills/)")
    evo.add_argument(
        "--no-gate",
        dest="gate",
        action="store_false",
        default=True,
        help="skip the install-time gate; distilled skills go straight to the A/B arm",
    )
    evo.add_argument(
        "--gate-token-ratio",
        type=float,
        default=1.10,
        metavar="RATIO",
        help="gate rejects a skill whose tokens exceed RATIO × its case baseline (default 1.10)",
    )
    evo.add_argument(
        "--gate-turns-ratio",
        type=float,
        default=1.0,
        metavar="RATIO",
        help="gate rejects a skill whose turns exceed RATIO × its case baseline (default 1.0)",
    )
    evo.add_argument(
        "--cases",
        default="",
        metavar="CSV",
        help="run only these cases (comma separated); default all. Use it to sample a high-variance "
        "case N times per arm instead of paying for the whole suite",
    )
    evo.add_argument("--runs", default=".state/evolve", help="A/B ledgers (default .state/evolve)")
    evo.add_argument("--reports", default=DEFAULT_REPORTS, help=f"report dir (default {DEFAULT_REPORTS})")
    evo.add_argument("--name", default="evolution-diff", help="report file stem")
    evo.set_defaults(func=cmd_evolve)

    dash = sub.add_parser("dashboard", help="render a static HTML dashboard over reports/ and the ledger")
    dash.add_argument("--reports", default=DEFAULT_REPORTS, help=f"report dir (default {DEFAULT_REPORTS})")
    dash.add_argument("--db", default=None, help="ledger to show (default: none)")
    dash.add_argument("--skills-dir", default="skills", help="installed skills (default skills/)")
    dash.add_argument("--out", default="reports/dashboard.html", help="output file (default reports/dashboard.html)")
    dash.add_argument("--open", action="store_true", help="open the generated page in the default browser")
    dash.set_defaults(func=cmd_dashboard)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
