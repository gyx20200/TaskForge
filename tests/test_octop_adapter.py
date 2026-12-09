"""Adapter tests: the upstream agent is async, the worker is not.

The bug these tests pin down: ``HarnessAgent.call`` returns a coroutine, and an
un-awaited coroutine is silently truthy — every step "succeeded" in 0 ms with 0
tokens and no checkpoint. The event spine then recorded fiction. So the
assertions here are about *evidence* (tokens, duration, checkpoint, loop
identity), not about return codes.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from taskforge.adapters.base import StepRequest  # noqa: E402
from taskforge.adapters.octop import OctopRuntime  # noqa: E402
from taskforge.core.db import connect, init_schema  # noqa: E402
from taskforge.core.ledger import Ledger  # noqa: E402
from taskforge.modules.eval.runtime import FailRuntime  # noqa: E402
from taskforge.modules.taskrun.planner import two_phase_report_plan  # noqa: E402
from taskforge.worker import Worker  # noqa: E402


_TMP_BASE = Path(__file__).resolve().parents[1] / ".tmp"


def request(step_name: str = "collect_data", attempt_no: int = 1) -> StepRequest:
    return StepRequest(
        task_id="t1",
        run_id="r1",
        step_id="s1",
        step_name=step_name,
        step_kind="agent",
        step_input={"topic": "x"},
        attempt_no=attempt_no,
        thread_id="tf-t1-r1",
    )


class AsyncAgent:
    """An upstream-shaped agent: ``call`` is a coroutine function."""

    name = "async-fake"

    def __init__(self, tokens: int = 42, delay: float = 0.01) -> None:
        self.tokens = tokens
        self.delay = delay
        self.calls: list[tuple[str, str | None]] = []
        self.loop_ids: list[int] = []

    async def call(self, prompt: str, thread_id: str | None = None) -> object:
        self.loop_ids.append(id(asyncio.get_running_loop()))
        self.calls.append((prompt, thread_id))
        await asyncio.sleep(self.delay)
        return SimpleNamespace(
            content="ok",
            usage={"total_tokens": self.tokens},
            checkpoint_id="ckpt-42",
            thread_id=thread_id,
        )


class SyncAgent:
    name = "sync-fake"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def call(self, prompt: str, thread_id: str | None = None) -> object:
        self.calls.append(prompt)
        return SimpleNamespace(
            content="done",
            usage={"prompt_tokens": 3, "completion_tokens": 4},
        )


class OctopAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        _TMP_BASE.mkdir(exist_ok=True)
        self.tmp = _TMP_BASE / f"adapter-{uuid.uuid4().hex[:10]}"
        self.tmp.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_async_agent_is_awaited_before_the_attempt_is_recorded(self) -> None:
        agent = AsyncAgent()
        runtime = OctopRuntime(agent=agent)
        try:
            result = runtime.execute(request())
        finally:
            runtime.close()
        self.assertEqual(result.output["text"], "ok")
        self.assertEqual(result.checkpoint_id, "ckpt-42")
        self.assertEqual(result.tokens, 42)          # 0 here means "never awaited"
        self.assertGreater(result.duration_ms, 0)    # 0 here means "never awaited"
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(agent.calls[0][1], "tf-t1-r1")

    def test_sync_agent_still_works_and_tokens_add_up(self) -> None:
        agent = SyncAgent()
        runtime = OctopRuntime(agent=agent)
        try:
            result = runtime.execute(request())
        finally:
            runtime.close()
        self.assertEqual(result.output["text"], "done")
        self.assertEqual(result.tokens, 7)
        self.assertIsNone(result.checkpoint_id)

    def test_every_step_runs_on_the_same_event_loop(self) -> None:
        agent = AsyncAgent(delay=0.001)
        runtime = OctopRuntime(agent=agent)
        try:
            runtime.execute(request("one"))
            runtime.execute(request("two"))
        finally:
            runtime.close()
        self.assertEqual(len(agent.loop_ids), 2)
        self.assertEqual(agent.loop_ids[0], agent.loop_ids[1])  # clients stay warm

    def test_a_nested_coroutine_is_resolved_rather_than_stringified(self) -> None:
        class Nested:
            name = "nested"

            async def call(self, prompt: str, thread_id: str | None = None):  # type: ignore[no-untyped-def]
                async def inner() -> str:
                    return "x"

                return inner()

        runtime = OctopRuntime(agent=Nested())
        try:
            result = runtime.execute(request())
        finally:
            runtime.close()
        self.assertEqual(result.output["text"], "x")

    def test_worker_records_real_tokens_for_an_async_runtime(self) -> None:
        conn = connect(self.tmp / "ledger.db")
        init_schema(conn)
        ledger = Ledger(conn)
        runtime = OctopRuntime(agent=AsyncAgent(delay=0.001))
        try:
            worker = Worker(ledger, runtime, log=lambda _m: None)
            submitted = worker.submit(two_phase_report_plan(), title="t", goal="g")
            worker.boot()
            outcome = worker.drive_run(submitted.run_id)
            tokens = [int(row["tokens"]) for row in ledger.attempts(submitted.run_id)]
        finally:
            runtime.close()
            conn.close()
        self.assertTrue(outcome.ok, outcome)
        self.assertEqual(len(tokens), 2)
        self.assertEqual(tokens, [42, 42])

    def test_langgraph_state_yields_the_answer_and_message_usage(self) -> None:
        class LangGraphAgent:
            name = "lg"

            async def call(self, prompt: str, thread_id: str | None = None):  # type: ignore[no-untyped-def]
                return {
                    "messages": [
                        {"role": "human", "content": "prompt"},
                        {
                            "role": "assistant",
                            "content": "final answer",
                            "usage_metadata": {"input_tokens": 30, "output_tokens": 12, "total_tokens": 42},
                        },
                    ],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                }

        runtime = OctopRuntime(agent=LangGraphAgent())
        try:
            result = runtime.execute(request())
        finally:
            runtime.close()
        self.assertEqual(result.output["text"], "final answer")  # not the state JSON
        self.assertEqual(result.tokens, 42)  # from the message, not the zeroed state key

    def test_skill_roots_are_created_before_the_first_call(self) -> None:
        workspace = self.tmp / "ws"
        workspace.mkdir()
        agent = SimpleNamespace(
            config=SimpleNamespace(workspace_dir=str(workspace)),
            call=AsyncAgent(delay=0.001).call,
        )
        runtime = OctopRuntime(agent=agent)
        try:
            runtime.execute(request())
        finally:
            runtime.close()
        # deepagents warns per missing root; the adapter keeps the workspace clean.
        self.assertTrue((workspace / "skills").is_dir())
        self.assertTrue((workspace / "_builtin_skills").is_dir())

    def test_fail_runtime_injects_failure_at_the_boundary(self) -> None:
        runtime = FailRuntime(OctopRuntime(agent=AsyncAgent(delay=0.001)), "collect_data", times=1)
        try:
            with self.assertRaises(RuntimeError):
                runtime.execute(request("collect_data", attempt_no=1))
            result = runtime.execute(request("collect_data", attempt_no=2))
        finally:
            runtime.inner.close()
        self.assertEqual(result.output["text"], "ok")


if __name__ == "__main__":
    unittest.main()
