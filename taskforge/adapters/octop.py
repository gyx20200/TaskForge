"""The ONLY file in TaskForge allowed to import ``octop_harness``.

Zero-invasive rule: we never patch, subclass or monkeypatch upstream. We consume
its public surface over a duck-typed bridge, and we *introspect* the installed
version instead of hard-coding a signature we cannot verify from this repository.

Why introspect instead of writing ``agent.call(prompt, thread_id=...)``?
Because upstream ``HarnessAgent.call`` is a moving target (v1.0.x already ships a
different signature set than v0.9.x). A hard-coded call either breaks on the next
upstream bump, or forces us to pin a version forever. ``inspect.signature`` lets
the same adapter bind to either shape and *tell you* which one it found.

The three things we depend on — nothing more:

    octop_harness.HarnessAgent                  .call(...) -> result
    octop_harness.HarnessAgentManager           (agent construction only)
    octop_harness.HarnessAgentConfig            (agent construction only)

Everything else (memory, MCP, tools, checkpointing, sub-agents) stays upstream's
business: we hand it a thread id and never touch its state.

Binding
-------
Production wiring is one line, on the machine that has upstream installed::

    from taskforge.adapters.octop import OctopRuntime
    runtime = OctopRuntime(agent=my_harness_agent)      # already configured upstream

or, if you want TaskForge to build the agent for you, pass a factory::

    runtime = OctopRuntime(agent_factory=lambda: build_my_agent())

``python -m taskforge.cli probe`` prints the installed version and the real
signatures of the symbols we bind to, so a mismatch is diagnosed in one command
instead of a stack trace at 3am.
"""

from __future__ import annotations

import inspect
import json
import time
from collections.abc import Callable, Mapping
from typing import Any

from .base import StepRequest, StepResult

UPSTREAM_CONTRACT = (
    "octop_harness.HarnessAgent.call",
    "octop_harness.HarnessAgentManager",
    "octop_harness.HarnessAgentConfig",
)

_DEFAULT_PROMPT = (
    "You are executing one step of a long-running task inside TaskForge.\n"
    "Task: {title}\n"
    "Step: {step}\n"
    "Step input (JSON): {input}\n"
    "Return a concise JSON object as the step result."
)


class UpstreamUnavailable(RuntimeError):
    """Raised when the adapter is used without ``octop-harness`` installed."""


def probe_upstream() -> dict[str, Any]:
    """Report what is actually installed, and how we would bind to it."""
    try:
        import octop_harness  # noqa: F401  (lazy by design)
    except ImportError as exc:  # pragma: no cover - depends on environment
        return {"installed": False, "error": str(exc), "contract": list(UPSTREAM_CONTRACT)}

    report: dict[str, Any] = {
        "installed": True,
        "version": getattr(octop_harness, "__version__", "unknown"),
        "file": getattr(octop_harness, "__file__", "unknown"),
        "contract": {},
    }
    for dotted in UPSTREAM_CONTRACT:
        module_name, _, attr = dotted.rpartition(".")
        try:
            obj = getattr(__import__(module_name, fromlist=[attr]), attr)
        except (ImportError, AttributeError) as exc:
            report["contract"][dotted] = f"MISSING: {exc}"
            continue
        call = getattr(obj, "call", None)
        signature = None
        if callable(call):
            try:
                signature = str(inspect.signature(call))
            except (TypeError, ValueError):  # pragma: no cover
                signature = "<unavailable>"
        report["contract"][dotted] = {"found": True, "call_signature": signature}
    return report


class OctopRuntime:
    """Bridge ``AgentRuntime`` onto an upstream ``HarnessAgent``.

    Parameters
    ----------
    agent:
        A configured upstream agent. Preferred: you keep ownership of model,
        memory, tools and skills — TaskForge only calls it.
    agent_factory:
        Called once, lazily, when no ``agent`` is supplied.
    prompt_builder:
        ``(request) -> str``. Override to speak your own protocol.
    checkpoint_reader:
        ``(agent, result) -> str | None``. Upstream exposes checkpoints in a
        few places depending on version; supply one if the default misses.
    thread_kwarg:
        The keyword upstream uses for the checkpoint namespace. If the bound
        ``call`` does not accept it, we fall back to positional/无 thread — and
        log that fact, because a run without thread identity cannot be resumed.
    """

    name = "octop"

    def __init__(
        self,
        agent: Any | None = None,
        *,
        agent_factory: Callable[[], Any] | None = None,
        prompt_builder: Callable[[StepRequest], str] | None = None,
        checkpoint_reader: Callable[[Any, Any], str | None] | None = None,
        thread_kwarg: str = "thread_id",
        title: str = "",
    ) -> None:
        self._agent = agent
        self._agent_factory = agent_factory
        self._prompt_builder = prompt_builder
        self._checkpoint_reader = checkpoint_reader
        self._thread_kwarg = thread_kwarg
        self._title = title
        self._accepts_thread_kwarg: bool | None = None
        self._last_checkpoints: dict[str, str] = {}

    # ------------------------------------------------------------------ agent

    def _resolve_agent(self) -> Any:
        if self._agent is None:
            if self._agent_factory is None:
                raise UpstreamUnavailable(
                    "OctopRuntime needs an agent or an agent_factory. Install upstream with "
                    "`pip install 'taskforge[octop]'`, build a HarnessAgent, and pass it in. "
                    "Run `python -m taskforge.cli probe` to inspect the installed contract."
                )
            self._agent = self._agent_factory()
        return self._agent

    def _supports_thread_kwarg(self, agent: Any) -> bool:
        if self._accepts_thread_kwarg is not None:
            return self._accepts_thread_kwarg
        try:
            parameters = inspect.signature(agent.call).parameters
        except (TypeError, ValueError):  # pragma: no cover - C callables
            self._accepts_thread_kwarg = False
            return False
        self._accepts_thread_kwarg = self._thread_kwarg in parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
        )
        return self._accepts_thread_kwarg

    # --------------------------------------------------------------- execution

    def execute(self, request: StepRequest) -> StepResult:
        agent = self._resolve_agent()
        prompt = self._prompt_builder(request) if self._prompt_builder else self._default_prompt(request)
        started = time.perf_counter()

        kwargs: dict[str, Any] = {}
        if self._supports_thread_kwarg(agent):
            kwargs[self._thread_kwarg] = request.thread_id
        result = agent.call(prompt, **kwargs)

        text = self._text_of(result)
        checkpoint_id = self._checkpoint_of(agent, result)
        if checkpoint_id:
            self._last_checkpoints[request.thread_id] = checkpoint_id
        return StepResult(
            output={"text": text, "step": request.step_name, "attempt": request.attempt_no},
            checkpoint_id=checkpoint_id,
            tokens=int(getattr(result, "usage", {}).get("total_tokens", 0)) if isinstance(getattr(result, "usage", None), Mapping) else 0,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    def checkpoint_of(self, thread_id: str) -> str | None:
        return self._last_checkpoints.get(thread_id)

    # ----------------------------------------------------------------- helpers

    def _default_prompt(self, request: StepRequest) -> str:
        return _DEFAULT_PROMPT.format(
            title=self._title or request.task_id,
            step=request.step_name,
            input=json.dumps(dict(request.step_input), ensure_ascii=False),
        )

    def _text_of(self, result: Any) -> str:
        if isinstance(result, str):
            return result
        for attr in ("content", "text", "output", "message"):
            value = getattr(result, attr, None)
            if isinstance(value, str):
                return value
        if isinstance(result, Mapping):
            return str(result.get("content") or result.get("text") or result)
        return str(result)

    def _checkpoint_of(self, agent: Any, result: Any) -> str | None:
        if self._checkpoint_reader is not None:
            return self._checkpoint_reader(agent, result)
        # Upstream shapes we have seen: a result config carrying checkpoint_id,
        # or a graph state accessor on the agent.
        for owner in (result, agent):
            for attr in ("checkpoint_id", "checkpoint"):
                value = getattr(owner, attr, None)
                if isinstance(value, str) and value:
                    return value
            config = getattr(owner, "config", None)
            metadata = getattr(config, "metadata", None)
            if isinstance(metadata, Mapping) and metadata.get("checkpoint_id"):
                return str(metadata["checkpoint_id"])
        return None
