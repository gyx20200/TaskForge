"""Skill Evolution Engine: traces in, tested skills out.

The loop this package implements is deliberately small and auditable:

    event spine ──► extractor ──► draft JSON ──► registry ──► skills/<slug>/SKILL.md
                        ▲                                          │
                        │                                          ▼
                    A/B report  ◄── evaluation run  ◄── upstream loads the skill

Three rules keep it honest:

1. **Only the spine is read.** Extraction never invents a step; every draft
   cites the `case_id`/`step` it came from.
2. **A skill is a hypothesis.** It is installed, measured against a
   without-skill run, and rolled back if the numbers get worse.
3. **The simulator cannot show a skill effect** (it is deterministic), so the
   diff report says so instead of manufacturing a delta.
"""

from .ab import CaseComparison, EvolutionResult, compare, run_evolution
from .distill import AgentDistiller, TemplateDistiller, parse_skill_json
from .extractor import ExperienceExtractor, collect_from_dirs, collect_traces, summarize
from .registry import SkillRegistry
from .types import SkillDraft, TraceRecord

__all__ = [
    "AgentDistiller",
    "CaseComparison",
    "EvolutionResult",
    "ExperienceExtractor",
    "SkillDraft",
    "SkillRegistry",
    "TemplateDistiller",
    "TraceRecord",
    "collect_from_dirs",
    "collect_traces",
    "compare",
    "parse_skill_json",
    "run_evolution",
    "summarize",
]
