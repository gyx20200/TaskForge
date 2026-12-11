"""Fixture: one learned skill that fails the install-time gate.

Why a fixture instead of a full ``evolve`` round? The simulated runtime answers
every step identically, so an A/B round on it can never *lose* tokens — the gate
would always pass. This script therefore feeds the **real** gate
(:func:`taskforge.modules.evolution.gate.evaluate_gate`, default 1.10x / 1.0x
contract) and the **real** report writer
(:func:`taskforge.modules.evolution.report.write_diff`) with fixed, demo-sized
metrics, so ``reports/gate-demo.*`` shows the rejection path exactly as it
appears in production.

The numbers mimic a real crash-recovery round: the gate arm spent 47,860 tokens
and 4 turns where the baseline spent 40,120 tokens and 3 turns. Both limits are
violated on purpose, so the report renders two rejection reasons and the skill
lands in ``.taskforge/attic`` — the material a demo needs, without spending
model tokens.

Run it from the repo root::

    python demo/gate_rejection.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from taskforge.modules.eval.metrics import TaskMetrics, aggregate  # noqa: E402
from taskforge.modules.eval.runner import SuiteResult  # noqa: E402
from taskforge.modules.eval.runtime import RuntimeSpec  # noqa: E402
from taskforge.modules.evolution.ab import EvolutionResult, compare  # noqa: E402
from taskforge.modules.evolution.gate import GateSpec, evaluate_gate  # noqa: E402
from taskforge.modules.evolution.registry import SkillRegistry  # noqa: E402
from taskforge.modules.evolution.report import write_diff  # noqa: E402
from taskforge.modules.evolution.types import SkillDraft  # noqa: E402

# Plausible crash-recovery magnitudes (baseline vs gate arm of the same case).
BASELINE = {
    "crash-recovery": (40120, 3),
    "failure-path": (12300, 4),
    "single-step": (8900, 1),
    "two-step": (23450, 2),
}
# What the gate arm reported for the skill's source case: tokens and turns up.
GATE_ARM = {"crash-recovery": (47860, 4)}


def _metrics(case_id: str, tokens: int, turns: int) -> TaskMetrics:
    return TaskMetrics(
        task_id=f"demo-{case_id}",
        case_id=case_id,
        status="succeeded",
        ok=True,
        steps_total=turns,
        steps_succeeded=turns,
        turns=turns,
        tokens=tokens,
        wall_ms=turns * 4800,
    )


def main() -> int:
    tmp = ROOT / ".tmp" / "gate-demo"
    shutil.rmtree(tmp, ignore_errors=True)
    skills_dir = tmp / "skills"
    skills_dir.mkdir(parents=True)
    registry = SkillRegistry(skills_dir)

    draft = SkillDraft(
        slug="crash-recovery-compose-report",
        name="crash-recovery-compose-report",
        description="Resume a crashed multi-step task and compose the final report in one pass.",
        body=(
            "## When to use\n\nA crashed multi-step task resumes and its final step composes a report.\n\n"
            "## Procedure\n\n1. Read the checkpoint and the last succeeded step.\n"
            "2. Resume the next step directly; do not restart finished steps.\n"
            "3. Compose one report from the collected data.\n\n"
            "## Pitfalls\n\n- Never re-run a step that already succeeded before the crash.\n"
        ),
        provenance={"distilled_by": "demo-fixture"},
    )
    installed = registry.install(draft)

    baseline_results = [_metrics(case_id, tokens, turns) for case_id, (tokens, turns) in BASELINE.items()]
    by_case = {item.case_id: item for item in baseline_results}
    gate_tokens, gate_turns = GATE_ARM["crash-recovery"]
    spec = GateSpec.for_case("crash-recovery")
    outcome = evaluate_gate(
        slug=draft.slug,
        spec=spec,
        baseline=by_case["crash-recovery"],
        gate=_metrics("crash-recovery", gate_tokens, gate_turns),
    )
    if outcome.passed:  # pragma: no cover - the fixture is built to be rejected
        raise SystemExit("demo fixture is expected to fail the gate")

    attic = registry.rollback(draft.slug)
    baseline = SuiteResult(
        suite=aggregate(baseline_results, runtime="simulated", model=""),
        results=baseline_results,
    )
    # The with-skill arm never runs when the gate rejects the only candidate.
    evolved = SuiteResult(suite=baseline.suite, results=list(baseline_results))
    result = EvolutionResult(
        baseline=baseline,
        evolved=evolved,
        skills=[draft],
        comparisons=compare(baseline, evolved),
        verdict="NEUTRAL: gate rejected the learned skill (with-skill arm not run)",
        gates=[outcome],
        route_mode="shape",
        notes=[
            f"gate REJECTED（{'；'.join(outcome.reasons)}） for {draft.slug}",
            f"gate rejected {draft.slug}; moved to {attic}",
            "no candidate skill survived the gate; the with-skill arm was not run",
            "demo fixture: metrics are fixed demo values; verdict and reasons come from the real "
            "evaluate_gate contract (1.10x tokens / 1.0x turns)",
        ],
    )

    md_path, json_path = write_diff(
        result,
        suite="baseline",
        spec=RuntimeSpec(kind="simulated"),
        registry=registry,
        reports_dir=ROOT / "reports",
        stem="gate-demo",
    )
    print(f"installed: {installed}")
    print(f"attic:     {attic}")
    print(f"report:    {md_path}")
    print(f"json:      {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
