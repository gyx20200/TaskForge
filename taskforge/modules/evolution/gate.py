"""Install-time gate: a learned skill must survive one real case before it ships.

Why install time and not injection time: one eval case costs a full dispatch
(tens of thousands of tokens). Gating every dispatch would double the cost of
the very runs the skill exists to make cheaper. So the gate runs exactly once
per candidate — on the case the skill was learned from — and its result is
written next to the skill as ``EVAL.json`` (sidecar, never inside ``SKILL.md``:
the upstream loader parses that frontmatter, and a private key there is a
compatibility risk for no benefit).

The comparison target is the baseline the same round already produced, so the
gate needs no extra control run: it is one run, judged against numbers we
already own.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..eval.metrics import TaskMetrics

EVAL_FILENAME = "EVAL.json"


@dataclass(frozen=True)
class GateSpec:
    """The admission contract for one skill; lives in ``skills/<slug>/EVAL.json``."""

    case: str
    expect: str = "succeeded"
    samples: int = 1
    max_token_ratio: float = 1.10
    max_turns_ratio: float = 1.0

    @classmethod
    def for_case(
        cls,
        case_id: str,
        expect: str = "succeeded",
        *,
        token_ratio: float = 1.10,
        turns_ratio: float = 1.0,
    ) -> GateSpec:
        """Default contract for a case; ``*_ratio`` flags can tighten it."""
        return cls(case=case_id, expect=expect, max_token_ratio=token_ratio, max_turns_ratio=turns_ratio)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case": self.case,
            "expect": self.expect,
            "samples": self.samples,
            "max_token_ratio": self.max_token_ratio,
            "max_turns_ratio": self.max_turns_ratio,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, default_case: str = "", default_expect: str = "succeeded") -> GateSpec:
        return cls(
            case=str(data.get("case") or default_case),
            expect=str(data.get("expect") or default_expect),
            samples=int(data.get("samples") or 1),
            max_token_ratio=float(data.get("max_token_ratio") or 1.10),
            max_turns_ratio=float(data.get("max_turns_ratio") or 1.0),
        )


@dataclass
class GateOutcome:
    """What the gate measured, kept for the report and for ``EVAL.json``."""

    slug: str
    spec: GateSpec
    passed: bool
    status: str
    baseline_tokens: int
    gate_tokens: int
    baseline_turns: int
    gate_turns: int
    reasons: list[str] = field(default_factory=list)
    run_dir: Path | None = None

    @property
    def tokens_delta(self) -> int:
        return self.gate_tokens - self.baseline_tokens

    @property
    def token_ratio(self) -> float | None:
        if not self.baseline_tokens:
            return None
        return self.gate_tokens / self.baseline_tokens

    def headline(self) -> str:
        if self.passed:
            return f"PASS（{self.spec.case}: {self.baseline_tokens}→{self.gate_tokens} tokens）"
        return "REJECTED（" + "；".join(self.reasons) + "）"

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "spec": self.spec.to_dict(),
            "passed": self.passed,
            "status": self.status,
            "baseline_tokens": self.baseline_tokens,
            "gate_tokens": self.gate_tokens,
            "baseline_turns": self.baseline_turns,
            "gate_turns": self.gate_turns,
            "reasons": list(self.reasons),
        }


def load_spec(skill_dir: str | Path, *, default_case: str = "", default_expect: str = "succeeded") -> GateSpec | None:
    """Read ``EVAL.json`` if present; ``None`` means "no contract declared"."""
    path = Path(skill_dir) / EVAL_FILENAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError):
        return None
    return GateSpec.from_dict(data, default_case=default_case, default_expect=default_expect)


def write_spec(skill_dir: str | Path, spec: GateSpec) -> Path:
    target = Path(skill_dir) / EVAL_FILENAME
    target.write_text(json.dumps(spec.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def evaluate_gate(
    *,
    slug: str,
    spec: GateSpec,
    baseline: TaskMetrics,
    gate: TaskMetrics,
    run_dir: Path | None = None,
) -> GateOutcome:
    """Pure comparison: outcome must match, tokens and turns must not blow up."""
    reasons: list[str] = []
    if gate.status != spec.expect:
        reasons.append(f"结果 {gate.status} ≠ 期望 {spec.expect}")
    turns_cap = spec.max_turns_ratio
    if baseline.turns and gate.turns > baseline.turns * turns_cap:
        reasons.append(f"turns {gate.turns} > 基线 {baseline.turns}×{turns_cap:g}")
    if baseline.tokens and gate.tokens > baseline.tokens * spec.max_token_ratio:
        ratio = gate.tokens / baseline.tokens
        reasons.append(f"tokens {gate.tokens} = 基线 {baseline.tokens} 的 {ratio:.2f}× > {spec.max_token_ratio:g}×")
    return GateOutcome(
        slug=slug,
        spec=spec,
        passed=not reasons,
        status=gate.status,
        baseline_tokens=baseline.tokens,
        gate_tokens=gate.tokens,
        baseline_turns=baseline.turns,
        gate_turns=gate.turns,
        reasons=reasons,
        run_dir=run_dir,
    )


def rejected_gate(slug: str, spec: GateSpec, reason: str) -> GateOutcome:
    """A gate that could not even run is a rejection, not a crash."""
    return GateOutcome(
        slug=slug,
        spec=spec,
        passed=False,
        status="not-run",
        baseline_tokens=0,
        gate_tokens=0,
        baseline_turns=0,
        gate_turns=0,
        reasons=[reason],
    )
