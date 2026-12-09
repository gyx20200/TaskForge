"""Plans: the data shape the worker schedules, independent of who produced it.

Phase 1 ships a hand-written two-step plan. Phase 2 swaps in an LLM planner —
and nothing downstream changes, because a planner only has to return a
``PlanSpec``. Keeping that boundary now is what makes "Agent 自动拆解任务" an
addition later rather than a rewrite.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StepSpec:
    name: str
    kind: str = "agent"
    input: Mapping[str, object] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanSpec:
    steps: tuple[StepSpec, ...]

    def validate(self) -> None:
        names = [step.name for step in self.steps]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate step names in plan: {names}")
        known = set(names)
        for step in self.steps:
            missing = [dep for dep in step.depends_on if dep not in known]
            if missing:
                raise ValueError(f"step {step.name!r} depends on unknown steps: {missing}")
        if not self.steps:
            raise ValueError("a plan needs at least one step")

    def as_dicts(self) -> list[dict[str, object]]:
        self.validate()
        return [
            {"name": s.name, "kind": s.kind, "input": dict(s.input), "depends_on": list(s.depends_on)}
            for s in self.steps
        ]


def two_phase_report_plan(*, topic: str = "Q3 performance") -> PlanSpec:
    """The demo plan: gather data, then compose a report from it.

    Two steps with a real dependency — the minimum shape that can prove
    "completed work is not re-executed on resume" instead of merely "the
    process came back".
    """
    return PlanSpec(
        steps=(
            StepSpec(name="collect_data", kind="agent", input={"topic": topic}),
            StepSpec(
                name="compose_report",
                kind="agent",
                input={"format": "markdown"},
                depends_on=("collect_data",),
            ),
        ),
    )
