"""Unit tests for the four state machines."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from taskforge.core import state  # noqa: E402


class StateMachineTest(unittest.TestCase):
    def test_happy_path_edges_are_allowed(self) -> None:
        for kind, src, dst in [
            ("task", state.TASK_PENDING, state.TASK_RUNNING),
            ("task", state.TASK_RUNNING, state.TASK_SUCCEEDED),
            ("task", state.TASK_FAILED, state.TASK_RUNNING),  # retry opens a new run
            ("run", state.RUN_RUNNING, state.RUN_INTERRUPTED),
            ("run", state.RUN_INTERRUPTED, state.RUN_RUNNING),  # resume
            ("step", state.STEP_PENDING, state.STEP_READY),
            ("step", state.STEP_READY, state.STEP_RUNNING),
            ("step", state.STEP_RUNNING, state.STEP_READY),  # recovery edge
            ("step", state.STEP_FAILED, state.STEP_READY),  # manual retry
            ("attempt", state.ATTEMPT_RUNNING, state.ATTEMPT_INTERRUPTED),
        ]:
            with self.subTest(kind=kind, src=src, dst=dst):
                state.ensure_transition(kind, src, dst)

    def test_terminal_states_are_dead_ends(self) -> None:
        for kind, src in [
            ("task", state.TASK_SUCCEEDED),
            ("run", state.RUN_SUCCEEDED),
            ("step", state.STEP_SUCCEEDED),
            ("attempt", state.ATTEMPT_SUCCEEDED),
        ]:
            machine = state._MACHINES[kind]
            self.assertEqual(machine[src], frozenset(), f"{kind}:{src} must be terminal")

    def test_illegal_transition_raises(self) -> None:
        with self.assertRaises(state.IllegalTransition):
            state.ensure_transition("step", state.STEP_SUCCEEDED, state.STEP_RUNNING)
        with self.assertRaises(state.IllegalTransition):
            state.ensure_transition("attempt", state.ATTEMPT_SUCCEEDED, state.ATTEMPT_FAILED)
        with self.assertRaises(state.IllegalTransition):
            state.ensure_transition("task", state.TASK_PENDING, state.TASK_SUCCEEDED)


if __name__ == "__main__":
    unittest.main()
