"""TaskRun Manager: plans, dispatch, recovery. Phase 1 scope.

Sibling packages ``skilleco`` (phase 2) and ``eval`` (phase 3) are intentionally
empty shells — they will read the event spine this package writes, never the
other way round.
"""

from __future__ import annotations

from .planner import PlanSpec, StepSpec, two_phase_report_plan

__all__ = ["PlanSpec", "StepSpec", "two_phase_report_plan"]
