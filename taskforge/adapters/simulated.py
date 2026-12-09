"""Deterministic offline runtime used by the crash-recovery demo and tests.

It is NOT the production path — it is a harness for proving that the *ledger*
and the *worker* survive a SIGKILL. It imitates the two upstream behaviours we
actually depend on:

* a thread that accumulates turns and exposes a checkpoint id (so
  ``thread_id`` -> ``checkpoint_id`` has something real behind it)
* side effects that are not transactional (files on disk), which is exactly
  why a killed attempt may leave partial work behind and why steps must be
  idempotent rather than assumed exactly-once
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..core.crash import hard_kill
from .base import StepRequest, StepResult

_ARTIFACTS = "work"


class SimulatedRuntime:
    name = "simulated"

    def __init__(
        self,
        workdir: str | Path,
        *,
        crash_on: str | None = None,
        fail_on: str | None = None,
        fail_times: int | None = None,
        step_delay: float = 0.0,
    ) -> None:
        self.workdir = Path(workdir)
        self.artifacts = self.workdir / _ARTIFACTS
        self.threads = self.workdir / ".threads"
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.threads.mkdir(parents=True, exist_ok=True)
        self.journal = self.workdir / "journal.log"
        self.crash_on = crash_on
        # Failure injection for the evaluation baseline: "this step raises".
        # fail_times=None -> always fail; N -> fail only the first N attempts.
        self.fail_on = fail_on
        self.fail_times = fail_times
        self.step_delay = step_delay

    # ------------------------------------------------------------- thread state

    def _thread_file(self, thread_id: str) -> Path:
        return self.threads / f"{thread_id}.json"

    def _load_thread(self, thread_id: str) -> dict[str, Any]:
        path = self._thread_file(thread_id)
        if not path.is_file():
            return {"thread_id": thread_id, "turns": [], "checkpoint_id": None}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"thread_id": thread_id, "turns": [], "checkpoint_id": None}

    def _save_thread(self, state: Mapping[str, Any]) -> None:
        path = self._thread_file(str(state["thread_id"]))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)  # atomic: a crash never leaves a half-written checkpoint record

    def checkpoint_of(self, thread_id: str) -> str | None:
        return self._load_thread(thread_id).get("checkpoint_id")

    # ---------------------------------------------------------------- execution

    def execute(self, request: StepRequest) -> StepResult:
        started = time.perf_counter()
        thread = self._load_thread(request.thread_id)
        prior_turns = len(thread["turns"])
        print(
            f"[sim] step={request.step_name} attempt={request.attempt_no} "
            f"thread={request.thread_id} prior_turns={prior_turns}"
            + ("  <- resuming existing thread" if prior_turns else ""),
            flush=True,
        )
        self._journal(f"start step={request.step_name} attempt={request.attempt_no} thread={request.thread_id}")

        if self.crash_on and request.step_name == self.crash_on:
            # Leave a half-written artifact, then die like SIGKILL. The ledger
            # will still say "running"; boot recovery is what cleans it up.
            partial = self.artifacts / "report.md.partial"
            partial.write_text("# Quarterly report\n\n(interrupted while writing at attempt 1)\n", encoding="utf-8")
            self._journal(f"partial_side_effect step={request.step_name} attempt={request.attempt_no}")
            hard_kill()

        if self.step_delay:
            time.sleep(self.step_delay)

        if self.fail_on and request.step_name == self.fail_on:
            if self.fail_times is None or request.attempt_no <= self.fail_times:
                # A plain step failure (not a crash): the ledger must record it,
                # retry it, and eventually fail the run — the eval baseline
                # checks that this accounting is right.
                self._journal(f"fail step={request.step_name} attempt={request.attempt_no}")
                raise RuntimeError(
                    f"simulated failure of step {request.step_name!r} on attempt {request.attempt_no}",
                )

        handler = getattr(self, f"_do_{request.step_name}", None)
        output = handler(request, thread) if handler is not None else self._do_generic(request)

        checkpoint_id = "ckpt-" + hashlib.sha1(
            f"{request.thread_id}:{request.step_name}:{prior_turns}".encode(),
        ).hexdigest()[:12]
        thread["turns"].append(
            {"step": request.step_name, "attempt": request.attempt_no, "output": output},
        )
        thread["checkpoint_id"] = checkpoint_id
        self._save_thread(thread)
        self._journal(f"done step={request.step_name} attempt={request.attempt_no}")

        return StepResult(
            output=output,
            checkpoint_id=checkpoint_id,
            tokens=len(json.dumps(output, ensure_ascii=False)) // 4,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    # ------------------------------------------------------------- step bodies

    def _do_collect_data(self, request: StepRequest, thread: Mapping[str, Any]) -> dict[str, Any]:
        payload = {
            "source": "simulated",
            "facts": ["revenue up 12%", "churn down 1.4pt", "north region lagging"],
            "thread_turns_before": len(thread["turns"]),
            "idempotency_key": request.idempotency_key,
        }
        path = self.artifacts / "collected.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"artifact": "collected.json", "facts": len(payload["facts"])}

    def _do_compose_report(self, request: StepRequest, thread: Mapping[str, Any]) -> dict[str, Any]:
        collected = self.artifacts / "collected.json"
        facts = json.loads(collected.read_text(encoding="utf-8"))["facts"] if collected.is_file() else []
        body = "# Quarterly report\n\n" + "\n".join(f"- {fact}" for fact in facts) + "\n"
        path = self.artifacts / "report.md"
        path.write_text(body, encoding="utf-8")
        partial = self.artifacts / "report.md.partial"
        if partial.exists():
            partial.unlink()  # the retry finished the job; drop the corpse
        return {"artifact": "report.md", "facts_used": len(facts), "attempt": request.attempt_no}

    def _do_generic(self, request: StepRequest) -> dict[str, Any]:
        return {"step": request.step_name, "input": dict(request.step_input), "echo": True}

    def _journal(self, line: str) -> None:
        with self.journal.open("a", encoding="utf-8") as handle:
            handle.write(f"{line}\n")
