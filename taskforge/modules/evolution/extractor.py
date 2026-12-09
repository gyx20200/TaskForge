"""Turn the event spine into TraceRecords, then into one distilled skill.

The extractor reads only what the ledger already recorded. It does not "help"
the model by inventing steps or rewriting outputs: a successful step is chosen
because its row says ``succeeded``, and its text is the text the runtime wrote.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable, Sequence

from .types import SkillDraft, TraceRecord

_EVAL_PREFIX = "eval:"
_OUTPUT_LIMIT = 600


def collect_traces(db: Path) -> list[TraceRecord]:
    """Every succeeded step in one case ledger, with its retry history."""
    path = Path(db)
    if not path.exists():
        return []
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        rows = conn.execute(
            """
            SELECT t.task_id,
                   COALESCE(t.external_key, t.task_id) AS case_key,
                   t.goal,
                   s.name,
                   s.output,
                   s.attempt_count,
                   r.thread_id,
                   COALESCE(SUM(CASE WHEN a.status = 'succeeded' THEN a.tokens ELSE 0 END), 0) AS tokens
            FROM step s
            JOIN task_run r ON r.run_id = s.run_id
            JOIN task t ON t.task_id = r.task_id
            LEFT JOIN attempt a ON a.step_id = s.step_id
            WHERE s.status = 'succeeded'
            GROUP BY s.step_id
            ORDER BY r.created_at, s.seq
            """,
        ).fetchall()
    finally:
        conn.close()

    records: list[TraceRecord] = []
    for task_id, case_key, goal, name, output, attempt_count, thread_id, tokens in rows:
        records.append(
            TraceRecord(
                case_id=str(case_key).removeprefix(_EVAL_PREFIX),
                task_id=str(task_id),
                goal=str(goal or ""),
                step_name=str(name),
                attempts=int(attempt_count or 0),
                output=_output_text(output),
                retried=int(attempt_count or 0) > 1,
                tokens=int(tokens or 0),
                thread_id=str(thread_id),
            ),
        )
    return records


def collect_from_dirs(dirs: Iterable[Path]) -> list[TraceRecord]:
    """All traces under a set of ``case/ledger.db`` directories."""
    records: list[TraceRecord] = []
    for directory in dirs:
        records.extend(collect_traces(Path(directory) / "ledger.db"))
    return records


def summarize(records: Sequence[TraceRecord], *, limit: int = 12) -> str:
    """The digest handed to the distiller. Bounded so prompts stay cheap."""
    lines: list[str] = []
    for record in records[:limit]:
        retry = f", needed {record.attempts} attempts" if record.retried else ", first try"
        lines.append(f"- case={record.case_id} step={record.step_name}{retry} tokens={record.tokens}")
        lines.append(f"  goal: {record.goal[:160]}")
        lines.append(f"  output: {_as_text(record.output)[:320]}")
    return "\n".join(lines)


def _as_text(value: object) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


class ExperienceExtractor:
    """Rank observations, ask a distiller, return validated drafts.

    Ranking prefers steps that *failed before succeeding*: they encode a
    pitfall, which is exactly what a reusable skill should warn about.
    """

    def __init__(self, distiller: object, *, max_records: int = 12) -> None:
        self._distiller = distiller
        self._max_records = max_records

    def extract(self, records: Sequence[TraceRecord], *, limit: int = 1) -> list[SkillDraft]:
        if not records:
            raise ValueError(
                "no successful steps in the trace: nothing to learn from yet. "
                "Run the benchmark first (it writes the ledgers this reads).",
            )
        ranked = sorted(records, key=lambda record: (record.retried, record.tokens), reverse=True)
        chosen = ranked[: self._max_records]
        raw = self._distiller.distill(chosen)  # type: ignore[attr-defined]
        drafts = [_with_provenance(draft, ranked) for draft in _parse_drafts(raw)]
        if not drafts:
            raise ValueError(f"distiller returned no usable skill; raw={raw[:200]!r}")
        return drafts[: max(1, limit)]


def _parse_drafts(raw: str) -> list[SkillDraft]:
    from .distill import parse_skill_json

    return [draft.normalized() for draft in parse_skill_json(raw)]


def _with_provenance(draft: SkillDraft, ranked: Sequence[TraceRecord]) -> SkillDraft:
    """Every installed skill must point back to the step it was learned from.

    A distiller may or may not echo the source; if it does not, the draft is
    attributed to the highest-ranked record whose step name appears in the body
    (falling back to the top record).
    """
    if draft.provenance.get("case"):
        return draft
    match = next((record for record in ranked if record.step_name in draft.body), ranked[0])
    return SkillDraft(
        slug=draft.slug,
        name=draft.name,
        description=draft.description,
        body=draft.body,
        provenance=match.as_provenance(),
    )


def _output_text(raw: object) -> str:
    if raw is None:
        return ""
    try:
        data = json.loads(str(raw))
    except json.JSONDecodeError:
        return str(raw)[: _OUTPUT_LIMIT]
    if isinstance(data, dict):
        text = data.get("text") or data.get("content") or ""
        return str(text)[: _OUTPUT_LIMIT]
    return str(data)[: _OUTPUT_LIMIT]
