"""Skill registry: install, stash, promote and roll back ``skills/<slug>``.

The directory layout is upstream's own convention — a skill root contains
``<slug>/SKILL.md`` — so nothing here is a TaskForge-specific format:

    skills/
      crash-safe-report/
        SKILL.md

"Gray release" is expressed with plain moves, not a feature flag:

* ``install`` writes a draft into the live root (the with-skill run sees it),
* ``rollback`` moves it out to ``.taskforge/attic`` when the numbers regress,
* ``stash``/``restore`` make room for a clean without-skill baseline without
  deleting anything the user already had.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from .types import SkillDraft

SKILL_FILE = "SKILL.md"
ATTIC = ".taskforge/attic"
STASH = ".tmp/skills-stash"


class SkillRegistry:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    # ---------------------------------------------------------------- reading

    def active(self) -> list[Path]:
        """Installed skill directories (``<root>/<slug>/SKILL.md``)."""
        if not self.root.is_dir():
            return []
        return sorted(
            path for path in self.root.iterdir() if path.is_dir() and (path / SKILL_FILE).is_file()
        )

    def active_slugs(self) -> list[str]:
        return [path.name for path in self.active()]

    # --------------------------------------------------------------- writing

    def install(self, draft: SkillDraft, *, overwrite: bool = False) -> Path:
        """Write ``<root>/<slug>/SKILL.md``; returns the file path."""
        target = self.root / draft.slug
        if target.exists() and not overwrite:
            raise FileExistsError(f"skill {draft.slug!r} already exists at {target}; pass overwrite")
        target.mkdir(parents=True, exist_ok=True)
        path = target / SKILL_FILE
        path.write_text(draft.render(), encoding="utf-8")
        return path

    def rollback(self, slug: str) -> Path | None:
        """Move a skill out of the load path (kept on disk for inspection)."""
        source = self.root / slug
        if not source.exists():
            return None
        attic = self.root.parent / ATTIC
        attic.mkdir(parents=True, exist_ok=True)
        target = attic / f"{slug}-{time.strftime('%Y%m%dT%H%M%S')}"
        shutil.move(str(source), str(target))
        return target

    # ---------------------------------------------------------------- stashing

    def stash(self, *, tag: str = "") -> Path | None:
        """Move every active skill aside; returns the stash dir (None if empty)."""
        active = self.active()
        if not active:
            return None
        stamp = time.strftime("%Y%m%dT%H%M%S") + (f"-{tag}" if tag else "")
        stash_dir = self.root.parent / STASH / stamp
        stash_dir.mkdir(parents=True, exist_ok=True)
        for path in active:
            shutil.move(str(path), str(stash_dir / path.name))
        return stash_dir

    def restore(self, stash_dir: Path | None) -> None:
        if stash_dir is None or not Path(stash_dir).is_dir():
            return
        self.root.mkdir(parents=True, exist_ok=True)
        for path in sorted(Path(stash_dir).iterdir()):
            if not path.is_dir():
                continue
            target = self.root / path.name
            if target.exists():
                continue  # a freshly promoted skill won; keep the stashed copy for review
            shutil.move(str(path), str(target))

    # ---------------------------------------------------------------- helpers

    def load_draft(self, slug: str) -> SkillDraft | None:
        """Read a skill back (used by the report to show what was learned)."""
        path = self.root / slug / SKILL_FILE
        if not path.is_file():
            return None
        head, body = _split_frontmatter(path.read_text(encoding="utf-8"))
        return SkillDraft(
            slug=head.get("slug", slug),
            name=head.get("name", slug),
            description=head.get("description", ""),
            body=body,
            provenance={
                "case": head.get("source_case", ""),
                "task_id": head.get("source_task", ""),
                "step": head.get("source_step", ""),
                "thread_id": head.get("source_thread", ""),
            },
        )


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse the small YAML subset :meth:`SkillDraft.render` writes.

    No PyYAML dependency: every scalar we write is a double-quoted JSON-safe
    string, and the only nesting is ``metadata.taskforge``.
    """
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    block = text[3:end].strip("\n")
    body = text[end + 4 :].lstrip("\n")
    head: dict[str, str] = {}
    nested: str | None = None
    for raw in block.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("    ") and nested == "taskforge":
            key, _, value = line.strip().partition(":")
            head[key.strip()] = _unquote(value.strip())
        elif line.startswith("  "):
            nested = "taskforge" if line.strip().startswith("taskforge") else line.strip().rstrip(":")
        else:
            key, _, value = line.partition(":")
            key = key.strip()
            nested = None if value.strip() else key
            if value.strip():
                head[key] = _unquote(value.strip())
    return head, body


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        try:
            return str(json.loads(value))
        except ValueError:
            return value[1:-1]
    return value
