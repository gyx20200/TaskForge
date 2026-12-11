"""Distillers: turn a trace digest into one ``SKILL.md`` payload.

Two implementations, on purpose:

* :class:`TemplateDistiller` — deterministic, offline, no model. It derives the
  procedure from the step names and outputs the trace actually recorded, so the
  whole pipeline can be tested without a network or an API key.
* :class:`AgentDistiller` — asks the configured upstream agent to write the
  skill. Same entry point as any other step: it goes through ``OctopRuntime``,
  so token/time evidence is recorded like everything else.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Callable, Sequence

from .extractor import summarize
from .types import SkillDraft, TraceRecord, slug_from

_DISTILL_PROMPT = """You are recording a reusable skill for an agent harness.

Below are steps that SUCCEEDED in a prior run (some needed retries). Distill
what is genuinely reusable. Rules:
- Do not include task-specific values (dates, ids, names, urls).
- Prefer the procedure that made the retried step succeed.
- 3-8 short numbered steps, plus a "Pitfalls" section from observed retries.
- Keep the whole body under 1200 characters.

Return ONLY JSON:
{"slug": "kebab-case-slug", "name": "Human name", "description": "one line", "body": "markdown"}

IMPORTANT: The "slug" field MUST contain only lowercase alphanumeric characters and single hyphens (e.g., "my-skill-name"). Do NOT use spaces or uppercase letters.

Trace:
{digest}
"""

def _sanitize_slug(raw: str) -> str:
    """Force a string into a strict kebab-case slug the spec accepts."""
    if not raw:
        return ""
    text = re.sub(r"[\s_]+", "-", raw.lower())
    # Remove anything that is not a-z, 0-9, or hyphen
    text = re.sub(r"[^a-z0-9-]", "", text)
    text = re.sub(r"-+", "-", text)
    return text.strip("-")


class TemplateDistiller:
    """Offline distiller: a procedure assembled from the trace itself."""

    def distill(self, records: Sequence[TraceRecord]) -> str:
        retried = next((record for record in records if record.retried), records[0])
        steps = [record.step_name for record in records]

        # The trace case id is already kebab-case; sanitize anyway so a future
        # case id with an underscore or space cannot produce an invalid slug.
        raw_slug = f"{retried.case_id} {retried.step_name}"
        slug = _sanitize_slug(raw_slug) or "learned-procedure"

        procedure = "\n".join(
            f"{index}. {_describe(record)}" for index, record in enumerate(records[:8], start=1)
        )
        pitfalls = [
            f"- `{record.step_name}` needed {record.attempts} attempts; re-read its input and "
            "finish it before starting the next step."
            for record in records
            if record.retried
        ]
        body = "\n".join(
            [
                "## When to use",
                "",
                f"For tasks shaped like `{retried.case_id}`: {retried.goal[:200]}",
                "",
                "## Procedure",
                "",
                procedure or "1. Re-read the task goal and execute one step at a time.",
                "",
                "## Pitfalls",
                "",
                "\n".join(pitfalls) or "- None observed yet.",
                "",
            ],
        )
        return json.dumps(
            {
                "slug": slug,
                # The spec wants a lowercase id here too, so reuse the slug.
                "name": slug,
                "description": f"Learned from {len(steps)} successful step(s) of {retried.case_id}.",
                "body": body,
            },
            ensure_ascii=False,
        )


def _build_prompt(records: Sequence[TraceRecord]) -> str:
    """Fill the digest slot only.

    ``str.format`` would also try to read the ``{"slug": ...}`` JSON example in
    the prompt and raise ``KeyError``; a single ``replace`` leaves it verbatim.
    """
    return _DISTILL_PROMPT.replace("{digest}", summarize(records))


class AgentDistiller:
    """Ask the real agent; the call goes through the normal runtime bridge."""

    def __init__(self, agent_factory: Callable[[], Any], *, title: str = "skill-distillation") -> None:
        from ...adapters.octop import OctopRuntime

        self._runtime = OctopRuntime(agent_factory=agent_factory, title=title)

    def distill(self, records: Sequence[TraceRecord]) -> str:
        from ...adapters.base import StepRequest

        request = StepRequest(
            task_id="distill",
            run_id="distill",
            step_id="distill",
            step_name="distill",
            step_kind="agent",
            step_input={"records": len(records)},
            attempt_no=1,
            thread_id=f"tf-distill-{uuid.uuid4().hex[:8]}",
        )
        result = self._runtime.execute(request, prompt=_build_prompt(records))
        return str(result.output.get("text", ""))

    def close(self) -> None:
        self._runtime.close()


def parse_skill_json(raw: str) -> list[SkillDraft]:
    """Accept a fenced block, a single object, or ``{"skills": [...]}``.

    Anything unparseable yields ``[]`` — a distiller that rambles is a miss,
    not a crash.
    """
    text = _strip_fence(raw)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return []
    if isinstance(data, dict) and isinstance(data.get("skills"), list):
        items = data["skills"]
    elif isinstance(data, list):
        items = data
    else:
        items = [data]
    
    drafts: list[SkillDraft] = []
    for item in items:
        if not isinstance(item, dict):
            continue

        raw_name = str(item.get("name") or "")
        raw_slug = str(item.get("slug") or "")
        # Slug first, name second; either may be garbage the model invented.
        slug = _sanitize_slug(raw_slug or raw_name) or "unnamed-skill"
        # The spec also constrains `name`; fall back to the slug when sanitizing
        # wipes it out (e.g. a non-ASCII name).
        name = _sanitize_slug(raw_name) or slug

        body = str(item.get("body") or "").strip()
        if not body:
            continue

        drafts.append(
            SkillDraft(
                slug=slug,
                name=name,
                description=str(item.get("description") or ""),
                body=body,
                provenance={"distilled_by": "agent"},
            ),
        )
    return drafts


def _strip_fence(raw: str) -> str:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        return fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def _as_text(value: object) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _describe(record: TraceRecord) -> str:
    text = " ".join(_as_text(record.output).split())[:120]
    return f"{record.step_name}: {text or record.goal[:120]}"