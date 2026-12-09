"""Recovery tests: the crash is simulated by abandoning an open attempt.

That is *exactly* the database state a SIGKILL leaves — the process never got to
close its attempt — and unlike a real kill it is deterministic in CI.
The real-kill version lives in ``demo/two_phase_crash.py``.
"""

from __future__ import annotations

import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from taskforge.adapters.simulated import SimulatedRuntime  # noqa: E402
from taskforge.core import state  # noqa: E402
from taskforge.core.db import connect, init_schema  # noqa: E402
from taskforge.core.ledger import Ledger  # noqa: E402
from taskforge.modules.taskrun.planner import two_phase_report_plan  # noqa: E402
from taskforge.worker import Worker  # noqa: E402


_TMP_BASE = Path(__file__).resolve().parents[1] / ".tmp"


class RecoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        # Plain makedirs, not tempfile.TemporaryDirectory: on some hardened
        # Windows setups mkdtemp's 0o700 ACL locks the creating process out.
        _TMP_BASE.mkdir(exist_ok=True)
        self.tmp = _TMP_BASE / f"case-{uuid.uuid4().hex[:10]}"
        self.tmp.mkdir(parents=True)
        self.db = self.tmp / "ledger.db"
        self.work = self.tmp / "work"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _open(self) -> tuple[object, Ledger]:
        conn = connect(self.db)
        init_schema(conn)
        return conn, Ledger(conn)

    def test_submit_is_idempotent_per_external_key(self) -> None:
        conn, ledger = self._open()
        worker = Worker(ledger, SimulatedRuntime(self.work), log=lambda _m: None)
        first = worker.submit(two_phase_report_plan(), title="t", goal="g", external_key="k1")
        second = worker.submit(two_phase_report_plan(), title="t", goal="g", external_key="k1")
        self.assertEqual(first.task_id, second.task_id)
        self.assertEqual(first.run_id, second.run_id)
        self.assertFalse(second.created)
        self.assertEqual(len(ledger.task_ids()), 1)
        conn.close()

    def test_recovery_resumes_the_interrupted_step_only(self) -> None:
        conn, ledger = self._open()
        worker = Worker(ledger, SimulatedRuntime(self.work), log=lambda _m: None)
        submitted = worker.submit(two_phase_report_plan(), title="t", goal="g")
        run_id = submitted.run_id
        worker.boot()

        # --- drive step 1 to completion, then die in the middle of step 2 ---
        first = ledger.claim_next_step(run_id)
        self.assertIsNotNone(first)
        assert first is not None
        worker.dispatch(first)

        dirty = ledger.claim_next_step(run_id)
        self.assertIsNotNone(dirty)
        assert dirty is not None
        self.assertEqual(dirty.step_name, "compose_report")
        conn.close()  # <- SIGKILL equivalent: attempt stays 'running'

        # --- a brand new process boots ---
        conn2, ledger2 = self._open()
        worker2 = Worker(ledger2, SimulatedRuntime(self.work), log=lambda _m: None)
        report = worker2.boot()
        self.assertEqual(report.interrupted_attempts, [dirty.attempt_id])
        self.assertEqual(report.requeued_steps, ["compose_report"])

        run_row = ledger2.conn.execute("SELECT * FROM task_run WHERE run_id=?", (run_id,)).fetchone()
        self.assertEqual(run_row["status"], state.RUN_INTERRUPTED)

        outcome = worker2.drive_run(run_id)
        self.assertTrue(outcome.ok, outcome)

        steps = {str(row["name"]): row for row in ledger2.steps(run_id)}
        self.assertEqual(steps["collect_data"]["status"], state.STEP_SUCCEEDED)
        self.assertEqual(int(steps["collect_data"]["attempt_count"]), 1)  # not re-executed
        self.assertEqual(steps["compose_report"]["status"], state.STEP_SUCCEEDED)
        self.assertEqual(int(steps["compose_report"]["attempt_count"]), 2)  # interrupted + retried

        attempts = [a for a in ledger2.attempts(run_id) if str(a["step_name"]) == "compose_report"]
        self.assertEqual([str(a["status"]) for a in attempts], [state.ATTEMPT_INTERRUPTED, state.ATTEMPT_SUCCEEDED])
        self.assertEqual(attempts[0]["attempt_no"], 1)
        self.assertEqual(attempts[1]["attempt_no"], 2)

        events = [str(row["type"]) for row in ledger2.conn.execute("SELECT type FROM event ORDER BY event_id")]
        for required in ("attempt.interrupted", "step.requeued", "run.interrupted", "run.resumed", "task.succeeded"):
            self.assertIn(required, events)

        # the side effect of step 1 happened exactly once
        journal = (self.work / "journal.log").read_text(encoding="utf-8")
        self.assertEqual(journal.count("start step=collect_data"), 1)
        self.assertTrue((self.work / "work" / "report.md").is_file())
        conn2.close()

    def test_finalize_marks_task_failed_when_a_step_exhausts_retries(self) -> None:
        conn, ledger = self._open()
        worker = Worker(ledger, SimulatedRuntime(self.work), max_attempts=2, log=lambda _m: None)
        submitted = worker.submit(two_phase_report_plan(), title="t", goal="g")
        worker.boot()

        for _ in range(2):
            ctx = ledger.claim_next_step(submitted.run_id)
            assert ctx is not None
            ledger.finish_attempt(
                ctx, status=state.ATTEMPT_FAILED, error="boom", max_attempts=2,
            )
        outcome = worker.drive_run(submitted.run_id)
        self.assertEqual(outcome.status, state.RUN_FAILED)
        self.assertEqual(ledger.task(submitted.task_id)["status"], state.TASK_FAILED)
        conn.close()


if __name__ == "__main__":
    unittest.main()
