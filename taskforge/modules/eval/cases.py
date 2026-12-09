"""Benchmark cases: what the Evaluation Engine runs, and what counts as a pass.

A case is data, not code — plan + expectations + optional fault injection. That
keeps the baseline honest: the runner cannot "help" a case pass, it can only
submit the same plan a user would submit (``Worker.submit``) and then read the
spine back.

The baseline is intentionally boring. It exists to measure the *plumbing*
(success accounting, turn accounting, recovery accounting); the interesting
comparisons start when Skill Evolution changes the plan and we diff two runs of
this same suite.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..taskrun.planner import PlanSpec, StepSpec, two_phase_report_plan


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    title: str
    goal: str
    plan: PlanSpec
    expect: str = "succeeded"          # expected terminal task status
    crash_on: str | None = None        # SIGKILL during the first dispatch of this step
    fail_on: str | None = None         # this step raises RuntimeError ...
    fail_times: int | None = None      # ... on its first N attempts (None = always)
    tags: tuple[str, ...] = ()

    @property
    def exercises_recovery(self) -> bool:
        return self.crash_on is not None


def single_step_case() -> EvalCase:
    return EvalCase(
        case_id="single-step",
        title="单步任务：摘要一份材料",
        goal="用一个步骤完成摘要，作为最短路径的基线",
        plan=PlanSpec([StepSpec("summarize_findings", input={"topic": "quarterly revenue"})]),
        tags=("short",),
    )


def two_step_case() -> EvalCase:
    return EvalCase(
        case_id="two-step",
        title="两步任务：先采集再成稿",
        goal="采集数据并基于采集结果写报告，验证步骤间依赖与产物传递",
        plan=two_phase_report_plan(),
        tags=("long-horizon",),
    )


def crash_recovery_case() -> EvalCase:
    return EvalCase(
        case_id="crash-recovery",
        title="恢复任务：第二步执行到一半进程被 SIGKILL",
        goal="同样的两步任务，但在第二步第一次执行时进程被杀，重启后必须续跑而不是重做",
        plan=two_phase_report_plan(),
        crash_on="compose_report",
        tags=("recovery",),
    )


def failure_path_case() -> EvalCase:
    return EvalCase(
        case_id="failure-path",
        title="失败任务：第二步必然报错",
        goal="验证失败被如实记账：重试到上限后 step 失败、run 失败、task 失败",
        plan=two_phase_report_plan(),
        expect="failed",
        fail_on="compose_report",
        fail_times=None,
        tags=("negative",),
    )


def baseline_cases() -> list[EvalCase]:
    """The phase-2 baseline suite: one happy path, one long horizon, one crash, one failure."""
    return [single_step_case(), two_step_case(), crash_recovery_case(), failure_path_case()]


SUITES = {"baseline": baseline_cases}


def get_case(case_id: str) -> EvalCase:
    for case in baseline_cases():
        if case.case_id == case_id:
            return case
    raise KeyError(f"unknown case {case_id!r}; available: {[c.case_id for c in baseline_cases()]}")


def get_suite(name: str) -> list[EvalCase]:
    try:
        return SUITES[name]()
    except KeyError:
        raise KeyError(f"unknown suite {name!r}; available: {sorted(SUITES)}") from None
