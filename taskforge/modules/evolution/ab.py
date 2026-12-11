"""A/B orchestration: baseline ─► extract ─► install ─► re-run ─► diff.

Ordering is the whole design:

1. **baseline first, with the skill root empty** — so "without skill" is a real
   control, not a guess.
2. extract from the baseline's *own* ledgers — the loop learns from evidence it
   just produced, and every draft keeps a pointer to that evidence.
3. install, then run the same suite again — the only difference between the two
   runs is the presence of ``skills/<slug>/SKILL.md``.
4. judge by tokens/turns, roll back if it regressed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Sequence

from ..eval import get_suite, run_suite
from ..eval.metrics import TaskMetrics
from ..eval.runner import SuiteResult
from ..eval.runtime import RuntimeSpec
from .extractor import ExperienceExtractor, collect_from_dirs
from .gate import GateOutcome, GateSpec, evaluate_gate, rejected_gate, write_spec
from .registry import SkillRegistry
from .router import MODES, SkillRouter
from .types import SkillDraft, sanitize_slug


@dataclass
class CaseComparison:
    case_id: str
    ok_without: bool
    ok_with: bool
    tokens_without: int
    tokens_with: int
    turns_without: int
    turns_with: int
    wall_ms_without: int
    wall_ms_with: int

    @property
    def tokens_delta(self) -> int:
        return self.tokens_with - self.tokens_without

    @property
    def turns_delta(self) -> int:
        return self.turns_with - self.turns_without

    @property
    def tokens_pct(self) -> float | None:
        if not self.tokens_without:
            return None
        return self.tokens_delta / self.tokens_without * 100


@dataclass
class EvolutionResult:
    baseline: SuiteResult
    evolved: SuiteResult
    skills: list[SkillDraft]
    comparisons: list[CaseComparison]
    verdict: str
    reports: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    run_dir: Path | None = None
    #: Set when the round measured a pre-existing skill instead of learning one.
    reused_skill: str | None = None
    #: "off" — every attempt sees the skills; "retry" — only attempts after a failure.
    route_mode: str = "off"
    #: Router decisions, so a report can show which attempts really saw the skill.
    route_events: list[dict] = field(default_factory=list)
    #: Install-time gate results (one per candidate); empty when the gate was skipped.
    gates: list[GateOutcome] = field(default_factory=list)

    @property
    def tokens_without(self) -> int:
        return sum(item.tokens_without for item in self.comparisons)

    @property
    def tokens_with(self) -> int:
        return sum(item.tokens_with for item in self.comparisons)

    @property
    def turns_without(self) -> int:
        return sum(item.turns_without for item in self.comparisons)

    @property
    def turns_with(self) -> int:
        return sum(item.turns_with for item in self.comparisons)


def compare(baseline: SuiteResult, evolved: SuiteResult) -> list[CaseComparison]:
    without = {metrics.case_id: metrics for metrics in baseline.results}
    with_skill = {metrics.case_id: metrics for metrics in evolved.results}
    rows: list[CaseComparison] = []
    for case_id in sorted(set(without) | set(with_skill)):
        a = without.get(case_id)
        b = with_skill.get(case_id)
        rows.append(
            CaseComparison(
                case_id=case_id,
                ok_without=bool(a and a.ok),
                ok_with=bool(b and b.ok),
                tokens_without=a.tokens if a else 0,
                tokens_with=b.tokens if b else 0,
                turns_without=a.turns if a else 0,
                turns_with=b.turns if b else 0,
                wall_ms_without=a.wall_ms if a else 0,
                wall_ms_with=b.wall_ms if b else 0,
            ),
        )
    return rows


def judge(comparisons: Sequence[CaseComparison], evolved: SuiteResult) -> str:
    if not evolved.ok:
        return "REGRESSED: a case failed with the learned skill"
    tokens_delta = sum(item.tokens_delta for item in comparisons)
    turns_delta = sum(item.turns_delta for item in comparisons)
    if tokens_delta < 0 and turns_delta <= 0:
        return "IMPROVED: fewer tokens and no more turns"
    if tokens_delta > 0 and turns_delta >= 0:
        return "REGRESSED: more tokens and no fewer turns"
    if tokens_delta < 0 or turns_delta < 0:
        return "MIXED: one metric improved, the other did not"
    return "NEUTRAL: no measurable change"


def _pick_lesson_case(traces: list) -> str:
    """One evolution run yields one coherent lesson, not a mash-up.

    The case with the most retried steps wins (a retry is what encodes a
    pitfall); ties fall back to the most steps, then to the first case id.
    """
    groups: dict[str, list] = {}
    for trace in traces:
        groups.setdefault(trace.case_id, []).append(trace)
    return max(
        sorted(groups),
        key=lambda case_id: (sum(1 for t in groups[case_id] if t.retried), len(groups[case_id])),
    )


def run_evolution(
    cases: Sequence,
    spec: RuntimeSpec,
    *,
    registry: SkillRegistry,
    distiller: object,
    runs_root: str | Path,
    suite: str = "baseline",
    skill_limit: int = 1,
    reuse_skill: str | None = None,
    route_skills: str = "off",
    gate: bool = True,
    gate_token_ratio: float = 1.10,
    gate_turns_ratio: float = 1.0,
    log: Callable[[str], None] = print,
) -> EvolutionResult:
    """One closed loop: baseline → learn (or reuse) → evolved → judge.

    With ``reuse_skill`` the round does **not** distil: it re-measures a skill
    that is already on disk. That isolates model noise from skill quality when
    the same lesson is A/B-tested several times.

    With ``route_skills="retry"`` the evolved arm is measured under retry
    routing: the skill root is empty before attempt 1 and populated for retries
    only (see :class:`~taskforge.modules.evolution.router.RetrySkillRouter`), so
    a case that never retries cannot be polluted by a lesson it does not need.

    With ``gate=True`` (the default) every freshly distilled candidate must pass
    one install-time gate run on its source case before the evolved arm starts:
    wrong outcome, ``turns`` above baseline, or ``tokens`` above
    ``max_token_ratio`` × baseline rejects it into ``.taskforge/attic``. The
    contract is written to the skill directory as ``EVAL.json``.
    """
    suite_cases = list(cases) or get_suite(suite)
    run_dir = Path(runs_root) / f"evolve-{time.strftime('%Y%m%dT%H%M%S')}"
    notes: list[str] = []
    if route_skills not in MODES:
        raise ValueError(f"route_skills must be one of {MODES}, got {route_skills!r}")

    reused: SkillDraft | None = None
    if reuse_skill:
        loaded = registry.load_draft(reuse_skill)
        if loaded is None:
            raise ValueError(
                f"skill {reuse_skill!r} not found under {registry.root}; "
                f"available: {registry.active_slugs() or 'none'}"
            )
        # Re-render through the spec rules, so a hand-written or legacy skill
        # cannot reintroduce a naming warning downstream.
        clean_slug = sanitize_slug(loaded.slug) or sanitize_slug(loaded.name) or reuse_skill
        reused = replace(
            loaded,
            slug=clean_slug,
            name=sanitize_slug(loaded.name) or clean_slug,
        )
        log(f"[evolve] reuse mode: measuring existing skill {reused.slug!r}")

    if registry.active_slugs():
        log(f"[evolve] stashing {registry.active_slugs()} so the baseline has no skills")
        stashed = registry.stash(tag="ab")
        notes.append(f"pre-existing skills stashed to {stashed}")
    else:
        stashed = None

    drafts: list[SkillDraft] = []
    gates: list[GateOutcome] = []
    baseline: SuiteResult | None = None
    evolved: SuiteResult | None = None
    router: SkillRouter | None = None
    try:
        log(f"[evolve] baseline run ({spec.label()}) → {run_dir / 'baseline'}")
        baseline = run_suite(suite_cases, spec, run_dir / "baseline", log=log)
        if not baseline.ok:
            notes.append("baseline itself did not pass; the diff is still written for diagnosis")

        if reused is not None:
            drafts = [reused]
            path = registry.install(reused, overwrite=True)
            notes.append(f"reused pre-existing skill {reused.slug!r}; no distillation this round")
            if gate:
                notes.append("install-time gate skipped in reuse mode: the skill was already accepted")
            log(f"[evolve] reinstalled reused skill {reused.slug} → {path}")
        else:
            traces = collect_from_dirs(baseline.case_dirs.values())
            lesson_case = _pick_lesson_case(traces)
            traces = [trace for trace in traces if trace.case_id == lesson_case]
            log(f"[evolve] extracting from {len(traces)} successful step(s) of case {lesson_case!r}")
            gate_case = next((case for case in suite_cases if case.case_id == lesson_case), None)
            for draft in ExperienceExtractor(distiller).extract(traces, limit=skill_limit):
                path = registry.install(draft, overwrite=False)
                gate_spec = GateSpec.for_case(
                    lesson_case,
                    getattr(gate_case, "expect", "succeeded"),
                    token_ratio=gate_token_ratio,
                    turns_ratio=gate_turns_ratio,
                )
                if not gate:
                    drafts.append(draft)
                    log(f"[evolve] installed skill {draft.slug} → {path} (gate disabled)")
                    continue
                write_spec(path.parent, gate_spec)
                if gate_case is None:
                    drafts.append(draft)
                    notes.append(f"gate skipped for {draft.slug}: its case is not in this suite")
                    log(f"[evolve] installed skill {draft.slug} → {path} (no gate case in suite)")
                    continue
                outcome = _gate_candidate(draft, gate_case, gate_spec, spec, baseline, run_dir, log)
                gates.append(outcome)
                notes.append(f"gate {outcome.headline()} for {draft.slug}")
                if outcome.passed:
                    drafts.append(draft)
                    log(f"[evolve] gate PASS for {draft.slug}; kept for the evolved arm")
                else:
                    attic = registry.rollback(draft.slug)
                    notes.append(f"gate rejected {draft.slug}; moved to {attic}")

        if drafts:
            if route_skills != "off":
                router = SkillRouter(registry.root, mode=route_skills)
                notes.append(
                    f"skill injection routed ({route_skills}): a dispatch only sees skills when the route says "
                    f"the lesson applies (stash: {router.stash_dir})",
                )
                log(f"[evolve] route-skills={route_skills}: dispatching {registry.active_slugs()} conditionally")

            log(f"[evolve] evolved run ({spec.label()}) → {run_dir / 'evolved'}")
            evolved = run_suite(suite_cases, spec, run_dir / "evolved", log=log, skill_router=router)
        else:
            notes.append("no candidate skill survived the gate; the with-skill arm was not run")
            log("[evolve] no skill to inject; skipping the with-skill arm")
    finally:
        if router is not None:
            router.finish()
        registry.restore(stashed)
        if stashed is not None:
            log(f"[evolve] restored stashed skills from {stashed}")

    assert baseline is not None  # noqa: S101 - setup error otherwise
    if evolved is None:
        comparisons = compare(baseline, baseline)
        verdict = "NEUTRAL: gate rejected the learned skill (with-skill arm not run)"
    else:
        comparisons = compare(baseline, evolved)
        verdict = judge(comparisons, evolved)

    if verdict.startswith("REGRESSED") and drafts and reused is None:
        for draft in drafts:
            attic = registry.rollback(draft.slug)
            if attic:
                notes.append(f"rolled back {draft.slug} → {attic}")
    elif verdict.startswith("REGRESSED") and reused is not None:
        notes.append("the reused skill regressed; left it in place for inspection")

    return EvolutionResult(
        baseline=baseline,
        evolved=evolved or baseline,
        skills=drafts,
        comparisons=comparisons,
        verdict=verdict,
        notes=notes,
        run_dir=run_dir,
        reused_skill=reused.slug if reused is not None else None,
        route_mode=route_skills,
        route_events=list(router.events) if router is not None else [],
        gates=gates,
    )


def _gate_candidate(
    draft: SkillDraft,
    gate_case: object,
    gate_spec: GateSpec,
    runtime_spec: RuntimeSpec,
    baseline: SuiteResult,
    run_dir: Path,
    log: Callable[[str], None],
) -> GateOutcome:
    """Run the skill's own case once, with the skill in place, before the A/B."""
    log(f"[evolve] gate: running {gate_case.case_id!r} with {draft.slug!r} before the evolved arm")
    gate_dir = run_dir / "gate" / draft.slug
    result = run_suite([gate_case], runtime_spec, gate_dir, log=log)
    baseline_metrics = next((item for item in baseline.results if item.case_id == gate_case.case_id), None)
    if baseline_metrics is None:
        return rejected_gate(draft.slug, gate_spec, "baseline has no metrics for the gate case")
    if not result.results:
        reason = result.errors[0] if result.errors else "gate run produced no metrics"
        return rejected_gate(draft.slug, gate_spec, reason)
    return evaluate_gate(
        slug=draft.slug,
        spec=gate_spec,
        baseline=baseline_metrics,
        gate=result.results[0],
        run_dir=gate_dir,
    )
