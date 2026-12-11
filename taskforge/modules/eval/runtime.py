"""Runtime selection for evaluation runs, plus fault injection wrappers.

Everything the runner needs to know about *how* to execute a step lives here, so
that the same case definition can be replayed on the simulated runtime (fast,
free, deterministic) or on the real Octop Harness (slow, billed, the thing we
actually want to measure) without touching the case.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...adapters.simulated import SimulatedRuntime
from ...core.crash import hard_kill
from .cases import EvalCase


@dataclass(frozen=True)
class RuntimeSpec:
    kind: str = "simulated"          # simulated | octop
    model: str = ""
    agent_factory: str = ""          # "package.module:callable", octop only
    max_attempts: int = 3

    def label(self) -> str:
        if self.kind == "octop":
            return f"octop:{self.model or 'default-model'}"
        return "simulated"

    def child_args(self) -> list[str]:
        args = [
            "--runtime", self.kind,
            "--model", self.model,
            "--max-attempts", str(self.max_attempts),
        ]
        if self.agent_factory:
            args += ["--agent-factory", self.agent_factory]
        return args


def build_runtime(spec: RuntimeSpec, workdir: str | Path, case: EvalCase) -> Any:
    if spec.kind == "simulated":
        runtime = SimulatedRuntime(workdir)
    elif spec.kind == "octop":
        from ...adapters.octop import OctopRuntime, resolve_agent_factory

        runtime = OctopRuntime(
            agent_factory=resolve_agent_factory(spec.agent_factory or None, model=spec.model or None),
            title=case.title,
        )
    else:
        raise ValueError(f"unknown runtime kind {spec.kind!r} (expected 'simulated' or 'octop')")
    if case.fail_on:
        runtime = FailRuntime(runtime, case.fail_on, times=case.fail_times)
    return runtime


class SkillRoutingRuntime:
    """In front of a runtime: let a router stage skills per attempt.

    The wrapper is deliberately ignorant of what the router *is* — it only hands
    it ``(step_name, attempt_no)`` and delegates. That keeps the eval package
    independent of the evolution package (which imports eval, not the reverse).
    """

    def __init__(self, inner: Any, router: Any) -> None:
        self.inner = inner
        self.router = router
        self.name = f"route({getattr(inner, 'name', 'runtime')})"

    def execute(self, request: Any) -> Any:
        self.router.apply(request.step_name, request.attempt_no, thread_id=request.thread_id)
        return self.inner.execute(request)

    def checkpoint_of(self, thread_id: str) -> str | None:
        return self.inner.checkpoint_of(thread_id)


class FailRuntime:
    """Make one step fail for real, without teaching the runtime to fail.

    Injecting at the boundary means the same case exercises the retry path of
    *any* runtime under test, including the real upstream agent — a failure-path
    case that can only fail on the simulator proves nothing about production.
    """

    def __init__(self, inner: Any, fail_on: str, *, times: int | None = None) -> None:
        self.inner = inner
        self.fail_on = fail_on
        self.times = times
        self.name = f"fail({getattr(inner, 'name', 'runtime')})"

    def execute(self, request: Any) -> Any:
        if request.step_name == self.fail_on and (self.times is None or request.attempt_no <= self.times):
            raise RuntimeError(
                f"injected failure of step {self.fail_on!r} on attempt {request.attempt_no}"
            )
        return self.inner.execute(request)

    def checkpoint_of(self, thread_id: str) -> str | None:
        return self.inner.checkpoint_of(thread_id)


class CrashRuntime:
    """Kill the process before the first dispatch of ``crash_on`` runs.

    Wrapping the runtime (instead of teaching each runtime to crash) keeps the
    fault at the boundary the worker sees: same request object, same ledger
    state, same correction path. It also means the crash case is a property of
    the *benchmark*, not of the runtime under test.
    """

    def __init__(self, inner: Any, crash_on: str) -> None:
        self.inner = inner
        self.crash_on = crash_on
        self.name = f"crash({getattr(inner, 'name', 'runtime')})"

    def execute(self, request: Any) -> Any:
        if request.step_name == self.crash_on and request.attempt_no == 1:
            print(
                f"[eval] injecting SIGKILL before step={request.step_name} attempt=1 "
                f"(thread={request.thread_id})",
                flush=True,
            )
            hard_kill()
        return self.inner.execute(request)

    def checkpoint_of(self, thread_id: str) -> str | None:
        return self.inner.checkpoint_of(thread_id)
