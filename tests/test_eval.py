"""Tests for the Evaluation Engine: the numbers must be *derivable*, not asserted."""

from __future__ import annotations

import unittest
from pathlib import Path

from taskforge.modules.eval import RuntimeSpec, aggregate, run_suite
from taskforge.modules.eval.cases import crash_recovery_case, failure_path_case, single_step_case
from taskforge.modules.eval.metrics import TaskMetrics, collect_metrics

TMP = Path(__file__).resolve().parents[1] / ".tmp" / "eval-tests"


def quiet(_message: str) -> None:
    return None


class EvalMetricsTests(unittest.TestCase):
    def test_single_step_metrics_come_from_the_spine(self) -> None:
        result = run_suite([single_step_case()], RuntimeSpec(max_attempts=3), TMP / "single", log=quiet)

        self.assertTrue(result.ok, msg=result.errors)
        metrics = result.results[0]
        self.assertEqual(metrics.status, "succeeded")
        self.assertEqual(metrics.turns, 1)      # one dispatch == one attempt.started
        self.assertEqual(metrics.retries, 0)
        self.assertEqual(metrics.steps_total, 1)
        self.assertGreater(metrics.tokens, 0)
        self.assertGreaterEqual(metrics.wall_ms, 0)
        self.assertIsNone(metrics.recovery_ok)  # not a crash case: undefined, not False
        self.assertTrue(metrics.event_digest)

    def test_metrics_are_reproducible_from_events(self) -> None:
        from taskforge.core.db import open_ledger

        run_suite([single_step_case()], RuntimeSpec(max_attempts=3), TMP / "replay", log=quiet)
        db = TMP / "replay" / "single-step" / "ledger.db"
        conn, ledger = open_ledger(db)
        try:
            task_id = ledger.task_ids()[0]
            first = collect_metrics(ledger, task_id)
            second = collect_metrics(ledger, task_id)
        finally:
            conn.close()

        self.assertEqual(first.as_dict(), second.as_dict())
        self.assertEqual(first.event_digest, second.event_digest)

    def test_crash_case_is_actually_crashed_and_recovered(self) -> None:
        result = run_suite([crash_recovery_case()], RuntimeSpec(max_attempts=3), TMP / "crash", log=quiet)

        self.assertTrue(result.ok, msg=result.errors)
        metrics = result.results[0]
        self.assertEqual(metrics.status, "succeeded")
        self.assertTrue(metrics.crashed, "a recovery case without attempt.interrupted proves nothing")
        self.assertEqual(metrics.attempts_interrupted, 1)
        self.assertTrue(metrics.run_resumed)
        self.assertTrue(metrics.recovery_ok)
        self.assertEqual(metrics.turns, 3)      # step1 + (step2 interrupted) + step2 retry
        self.assertEqual(metrics.retries, 1)    # only the interrupted step was re-dispatched
        self.assertEqual(metrics.steps_succeeded, 2)

    def test_failure_is_accounted_honestly(self) -> None:
        result = run_suite([failure_path_case()], RuntimeSpec(max_attempts=3), TMP / "failure", log=quiet)

        self.assertTrue(result.ok, msg=result.errors)
        metrics = result.results[0]
        self.assertEqual(metrics.status, "failed")
        self.assertTrue(metrics.ok)             # expectation *was* failure
        self.assertEqual(metrics.steps_succeeded, 1)
        self.assertEqual(metrics.steps_failed, 1)
        self.assertEqual(metrics.retries, 2)    # max_attempts=3 -> attempts 2 and 3 are retries
        self.assertEqual(metrics.turns, 4)      # 2 steps + 2 retries
        self.assertIn("simulated failure", metrics.error or "")
        self.assertIsNone(metrics.recovery_ok)

    def test_aggregate_rates(self) -> None:
        rows = [
            TaskMetrics(task_id="a", case_id="a", status="succeeded", ok=True, turns=1, tokens=10),
            TaskMetrics(task_id="b", case_id="b", status="succeeded", ok=True, turns=3, tokens=30),
            TaskMetrics(
                task_id="c", case_id="c", status="succeeded", ok=True, turns=3, tokens=30,
                attempts_interrupted=1, run_resumed=True, recovery_ok=True,
            ),
            TaskMetrics(task_id="d", case_id="d", status="failed", expect="succeeded", ok=False, turns=2, tokens=20),
        ]
        suite = aggregate(rows, runtime="simulated")

        self.assertEqual(suite.cases, 4)
        self.assertEqual(suite.succeeded, 3)
        self.assertAlmostEqual(suite.success_rate, 0.75)
        self.assertAlmostEqual(suite.turns_avg, 2.25)
        self.assertEqual(suite.tokens_total, 90)
        self.assertEqual(suite.crash_cases, 1)
        self.assertAlmostEqual(suite.recovery_rate or 0.0, 1.0)


if __name__ == "__main__":
    unittest.main()
