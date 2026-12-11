"""Data shapes shared by extraction, distillation and the registry."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass(frozen=True)
class TraceRecord:
    """One successful step observed on the event spine."""

    case_id: str
    task_id: str
    goal: str
    step_name: str
    attempts: int
    output: Any
    retried: bool
    tokens: int
    thread_id: str

    def as_provenance(self) -> dict[str, Any]:
        return {
            "case": self.case_id,
            "task_id": self.task_id,
            "step": self.step_name,
            "attempts": self.attempts,
            "tokens": self.tokens,
            "thread_id": self.thread_id,
        }


@dataclass(frozen=True)
class SkillDraft:
    """A candidate skill, before it is written to disk and measured."""

    slug: str
    name: str
    description: str
    body: str
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def normalized(self) -> "SkillDraft":
        slug = self.slug.strip().lower()
        if not _SLUG_RE.match(slug):
            slug = slug_from(self.name or self.slug)
        return SkillDraft(
            slug=slug,
            name=self.name.strip() or slug,
            description=" ".join(self.description.split())[:300],
            body=self.body.strip() + "\n",
            provenance=dict(self.provenance),
        )

    def render(self) -> str:
        """The full ``SKILL.md``: YAML frontmatter + markdown body.

        Frontmatter keys follow upstream's catalog (`name`, `description`) and
        add a ``metadata.taskforge`` block so a promoted skill can always be
        traced back to the trace it was distilled from.
        """
        lines = [
            "---",
            f"name: {_yaml_str(self.name)}",
            f"description: {_yaml_str(self.description)}",
            "version: 0.1.0",
            "metadata:",
            "  taskforge:",
            f"    slug: {_yaml_str(self.slug)}",
            f"    source_case: {_yaml_str(str(self.provenance.get('case', '')))}",
            f"    source_task: {_yaml_str(str(self.provenance.get('task_id', '')))}",
            f"    source_step: {_yaml_str(str(self.provenance.get('step', '')))}",
            f"    source_thread: {_yaml_str(str(self.provenance.get('thread_id', '')))}",
            "---",
            "",
        ]
        return "\n".join(lines) + self.body.strip() + "\n"


def slug_from(text: str, *, fallback: str = "learned-skill") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:64].strip("-")
    return slug or fallback


_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def sanitize_slug(text: str) -> str:
    """Lowercase, hyphenate, and strip everything a skill id may not contain.

    Used on both halves of the spec pair (`slug`, `name`); callers fall back to
    the slug when a non-ASCII name sanitizes to the empty string.
    """
    if not text:
        return ""
    slug = re.sub(r"[\s_]+", "-", text.lower())
    slug = re.sub(r"[^a-z0-9-]", "", slug)
    return re.sub(r"-{2,}", "-", slug).strip("-")


def _yaml_str(value: str) -> str:
    """One-line YAML scalar; quoted so ':' and '#' cannot break the frontmatter."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
