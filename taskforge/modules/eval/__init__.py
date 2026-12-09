"""Evaluation Engine (thin): measure first, then evolve.

The whole point of this module is to make "the agent got better" a *checkable*
sentence. Three pieces, deliberately boring:

    cases.py    what to run (plan + expectation + optional fault injection)
    runner.py   how to run it (same Worker.submit / Worker.drive as production)
    metrics.py  how to read the result (fold the event spine, nothing else)
    report.py   how to show it (fixed columns so two runs can be diffed)

Public entry point used by the CLI::

    from taskforge.modules.eval import run_suite, get_suite, RuntimeSpec, write_report
    result = run_suite(get_suite("baseline"), RuntimeSpec(kind="octop", model="..."), "eval_runs")
"""

from __future__ import annotations

from .cases import EvalCase, baseline_cases, get_case, get_suite
from .metrics import SuiteMetrics, TaskMetrics, aggregate, collect_metrics, metric_table
from .report import environment_meta, render_markdown, write_report
from .runner import SuiteResult, run_suite
from .runtime import CrashRuntime, FailRuntime, RuntimeSpec, build_runtime

__all__ = [
    "CrashRuntime",
    "EvalCase",
    "FailRuntime",
    "RuntimeSpec",
    "SuiteMetrics",
    "SuiteResult",
    "TaskMetrics",
    "aggregate",
    "baseline_cases",
    "build_runtime",
    "collect_metrics",
    "environment_meta",
    "get_case",
    "get_suite",
    "metric_table",
    "render_markdown",
    "run_suite",
    "write_report",
]
