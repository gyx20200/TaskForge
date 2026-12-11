"""Task-shape skill routing: the lesson joins the prompt only when it can apply.

The upstream harness injects every skill under ``<workspace>/skills/`` into the
system prompt of *every* call. Four real A/B rounds showed what that costs on a
task the skill was never about: a one-step task paid +17.8k and +10.7k tokens
(median +6.7k over four rounds) for the privilege of reading a crash-recovery
lesson. Worse, in one round the whole suite regressed. The lesson is not wrong —
it is simply irrelevant before anything needs continuity.

There is no need for an intent classifier to know that. The ledger already owns
the applicability signal: **how much continuity this dispatch needs** — is it a
first attempt on a single-step task, or a step that resumes an existing thread,
or a retry? Modes:

``off``
    Every attempt sees the skills (the upstream default; kept as control).
``shape``
    Skills appear only in runs that have more than one step (or that retry).
    A one-step task is the one shape where a recovered-workflow lesson can only
    be noise, and it is exactly the shape that blew up in the measurements.
``late``
    Sharper: no skill on the first dispatch of a thread; from the second
    dispatch on, or on any retry. Tests whether step 2+ is where the lesson
    earns its keep.
``retry``
    Narrowest: only attempts that follow a failure.

Zero-invasive: it only moves directories between the TaskForge-owned skill root
and a stash directory *outside* it. The upstream keeps reading ``skills/``
exactly as before; it just finds it empty when the route says "no lesson".
Every decision is one row in :attr:`events`, so a report can show which
attempts really saw the skill instead of asking the reader to trust a prompt.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

MODES = ("off", "shape", "late", "retry")


class SkillRouter:
    """Stage skills per dispatch according to the task's continuity needs."""

    def __init__(
        self,
        skills_root: str | Path,
        *,
        mode: str = "retry",
        stash_dir: str | Path | None = None,
    ) -> None:
        if mode not in MODES:
            raise ValueError(f"route mode must be one of {MODES}, got {mode!r}")
        self.mode = mode
        self.skills_root = Path(skills_root)
        self.stash_dir = Path(stash_dir) if stash_dir is not None else self.skills_root.parent / ".taskforge-skill-stash"
        self.events: list[dict[str, Any]] = []
        self._case: str | None = None
        self._steps_total = 0
        self._thread_dispatches: dict[str, int] = {}

    # -- lifecycle -------------------------------------------------------

    def prepare_case(self, case_id: str, *, total_steps: int = 1) -> None:
        """Every case starts with an empty skill root, including a crashed phase 1."""
        self._case = case_id
        self._steps_total = max(1, int(total_steps))
        self._thread_dispatches = {}
        self.withdraw()

    def apply(self, step_name: str, attempt_no: int, *, thread_id: str = "") -> list[str]:
        """Stage or withdraw for this dispatch; return the slugs the agent will see."""
        dispatched = self._thread_dispatches.get(thread_id, 0)
        self._thread_dispatches[thread_id] = dispatched + 1
        needs_continuity = self._needs_continuity(dispatched, attempt_no)
        if needs_continuity:
            self.reinstate()
            slugs = self.active_slugs()
        else:
            self.withdraw()
            slugs = []
        self.events.append(
            {
                "case": self._case,
                "step": step_name,
                "attempt": attempt_no,
                "thread": thread_id,
                "staged": slugs,
            },
        )
        return slugs

    def _needs_continuity(self, dispatched_before: int, attempt_no: int) -> bool:
        if self.mode == "off":
            return True
        if attempt_no > 1:
            return True
        if self.mode == "retry":
            return False
        if self.mode == "shape":
            return self._steps_total > 1
        # "late": not the first dispatch on this thread
        return dispatched_before > 0

    def finish(self) -> None:
        """Leave the workspace as a normal run would: every skill back in place."""
        self.reinstate()

    # -- disk moves ------------------------------------------------------

    def active_slugs(self) -> list[str]:
        if not self.skills_root.is_dir():
            return []
        return sorted(d.name for d in self.skills_root.iterdir() if d.is_dir() and (d / "SKILL.md").is_file())

    def withdraw(self) -> list[str]:
        moved: list[str] = []
        self.stash_dir.mkdir(parents=True, exist_ok=True)
        for slug in self.active_slugs():
            target = self.stash_dir / slug
            if target.exists():
                shutil.rmtree(target)
            shutil.move(str(self.skills_root / slug), str(target))
            moved.append(slug)
        return moved

    def reinstate(self) -> list[str]:
        if not self.stash_dir.is_dir():
            return []
        restored: list[str] = []
        self.skills_root.mkdir(parents=True, exist_ok=True)
        for entry in sorted(self.stash_dir.iterdir()):
            if not entry.is_dir():
                continue
            target = self.skills_root / entry.name
            if (target / "SKILL.md").is_file():
                shutil.rmtree(entry)
                continue
            if target.exists():
                shutil.rmtree(target)
            shutil.move(str(entry), str(target))
            restored.append(entry.name)
        if not any(self.stash_dir.iterdir()):
            self.stash_dir.rmdir()
        return restored

    # -- introspection ---------------------------------------------------

    def staged_attempts(self) -> list[dict[str, Any]]:
        return [event for event in self.events if event["staged"]]

    def summary(self) -> dict[str, Any]:
        staged = self.staged_attempts()
        return {
            "mode": self.mode,
            "attempts": len(self.events),
            "staged_attempts": len(staged),
            "staged_cases": sorted({str(event["case"]) for event in staged}),
        }
