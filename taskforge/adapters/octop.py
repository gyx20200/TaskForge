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

import asyncio
import importlib
import inspect
import json
import os
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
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


AGENT_FACTORY_ENV = "TASKFORGE_AGENT_FACTORY"


def _accepted_kwargs(target: Any) -> set[str]:
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):  # pragma: no cover - C callables
        return set()
    return {
        name
        for name, parameter in parameters.items()
        if parameter.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }


def resolve_agent_factory(spec: str | None = None, *, model: str | None = None) -> Callable[[], Any]:
    """Return a zero-arg callable that builds a configured upstream agent.

    Lookup order (first match wins):

    1. ``spec`` as ``"module:callable"`` — used by ``eval --agent-factory``;
    2. ``$TASKFORGE_AGENT_FACTORY`` in the same form;
    3. :func:`build_harness_agent` — best effort against the installed version.

    Option 1/2 are the supported path and the reason the adapter stays
    zero-invasive: you keep building your agent (model keys, tools, memory,
    MCP), and TaskForge only calls it.
    """
    target = (spec or os.environ.get(AGENT_FACTORY_ENV) or "").strip()
    if not target:
        return lambda: build_harness_agent(model=model)
    module_name, sep, attr = target.partition(":")
    if not sep or not module_name or not attr:
        raise UpstreamUnavailable(
            f"agent factory must look like 'package.module:callable', got {target!r} "
            f"(set via --agent-factory or ${AGENT_FACTORY_ENV})",
        )
    module = importlib.import_module(module_name)
    factory = getattr(module, attr)
    if not callable(factory):
        raise UpstreamUnavailable(f"agent factory {target!r} is not callable")
    return factory


def build_harness_agent(*, model: str | None = None, **overrides: Any) -> Any:
    """Best-effort construction of an upstream ``HarnessAgent``.

    Upstream's constructor changed across 0.9.x/1.0.x (config object vs.
    keyword args vs. a manager). We try the shapes we know, in order, and if
    none fits we raise with **every** failure listed instead of a bare stack
    trace. If your installed version is not among them, set
    ``TASKFORGE_AGENT_FACTORY=your.module:build_agent`` — that is the supported
    escape hatch, and it keeps this file from becoming a fork of upstream.
    """
    try:
        import octop_harness as upstream
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise UpstreamUnavailable(
            "octop-harness is not installed. `pip install octop-harness`, or point "
            f"${AGENT_FACTORY_ENV} at your own agent factory.",
        ) from exc

    agent_cls = getattr(upstream, "HarnessAgent", None)
    if agent_cls is None:
        raise UpstreamUnavailable(
            f"installed octop_harness {getattr(upstream, '__version__', '?')} has no HarnessAgent; "
            f"set ${AGENT_FACTORY_ENV} instead.",
        )
    attempts: list[str] = []

    def attempt(label: str, fn: Callable[[], Any]) -> Any | None:
        try:
            agent = fn()
        except Exception as exc:  # noqa: BLE001 - we report, the caller decides
            attempts.append(f"{label}: {type(exc).__name__}: {exc}")
            return None
        return agent

    config_cls = getattr(upstream, "HarnessAgentConfig", None)
    config: Any | None = None
    if config_cls is not None:
        wanted = {key: value for key, value in {"model": model, **overrides}.items() if value is not None}
        kwargs = {key: value for key, value in wanted.items() if key in _accepted_kwargs(config_cls)}
        config = attempt(f"HarnessAgentConfig({', '.join(kwargs)})", lambda: config_cls(**kwargs))

    candidates: list[tuple[str, Callable[[], Any]]] = []
    if config is not None:
        from_config = getattr(agent_cls, "from_config", None)
        if callable(from_config):
            candidates.append(("HarnessAgent.from_config(config)", lambda: from_config(config)))
        candidates.append(("HarnessAgent(config)", lambda: agent_cls(config)))
    manager_cls = getattr(upstream, "HarnessAgentManager", None)
    if manager_cls is not None and config is not None:
        def via_manager() -> Any:
            manager = manager_cls()
            return manager.create_agent(config)

        candidates.append(("HarnessAgentManager().create_agent(config)", via_manager))
    candidates.append(("HarnessAgent(model=..., ...)", lambda: agent_cls(**({"model": model} if model else {}), **overrides)))

    for label, build in candidates:
        agent = attempt(label, build)
        if agent is not None:
            return agent

    detail = "; ".join(attempts) or "no construction path available"
    raise UpstreamUnavailable(
        "could not construct a HarnessAgent from the installed octop-harness. Tried: "
        f"{detail}. Set ${AGENT_FACTORY_ENV}=your.module:build_agent to supply the agent "
        "you already build successfully -- TaskForge only needs `.call(prompt, thread_id=...)`.",
    )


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


class _AsyncBridge:
    """One background event loop: the sync/async seam of this adapter.

    TaskForge stays synchronous on purpose — a task ledger does not become more
    reliable by becoming async, and sync code is far easier to replay. But the
    upstream agent is async. So the adapter owns a single event loop on a single
    daemon thread and blocks on ``run_coroutine_threadsafe``: the agent sees a
    normal async world (and keeps its clients and connection pools alive on that
    one loop across steps), while the worker sees a blocking ``execute``.
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None or self._loop.is_closed():
                loop = asyncio.new_event_loop()
                thread = threading.Thread(
                    target=self._serve,
                    args=(loop,),
                    name="taskforge-agent-loop",
                    daemon=True,
                )
                thread.start()
                self._loop, self._thread = loop, thread
            return self._loop

    @staticmethod
    def _serve(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        loop.run_forever()

    def run(self, awaitable: Any, timeout: float | None = None) -> Any:
        loop = self._ensure()
        future = asyncio.run_coroutine_threadsafe(_as_coroutine(awaitable), loop)
        return future.result(timeout)

    def close(self) -> None:
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop, self._thread = None, None
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=5)


async def _as_coroutine(value: Any) -> Any:
    return await value


def _as_text(value: Any) -> str | None:
    """Pull text out of a str, a content-block list, or a message-like mapping."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        joined = "".join(part for part in (_as_text(item) for item in value) if part)
        return joined or None
    if isinstance(value, Mapping):
        for key in ("text", "content"):
            text = _as_text(value.get(key))
            if text:
                return text
        return None
    return None


def _total_tokens(usage: Any) -> int:
    """Token count of a usage record, dict-shaped or attribute-shaped."""
    if usage is None:
        return 0
    if isinstance(usage, Mapping):
        for key in ("total_tokens", "total", "tokens"):
            value = usage.get(key)
            if isinstance(value, (int, float)) and value:
                return int(value)
        return sum(
            int(usage.get(key, 0) or 0)
            for key in ("prompt_tokens", "completion_tokens", "input_tokens", "output_tokens")
        )
    for attr in ("total_tokens", "total", "tokens"):
        value = getattr(usage, attr, None)
        if isinstance(value, (int, float)) and value:
            return int(value)
    prompt = getattr(usage, "prompt_tokens", None) or getattr(usage, "input_tokens", None)
    completion = getattr(usage, "completion_tokens", None) or getattr(usage, "output_tokens", None)
    return int(prompt or 0) + int(completion or 0)


def _is_assistant(message: Any) -> bool:
    if isinstance(message, Mapping):
        return message.get("role") in (None, "assistant")
    return "AI" in type(message).__name__


def _messages_of(result: Any) -> list[Any]:
    """Upstream's default protocol returns the graph state: ``{"messages": [...]}``."""
    if isinstance(result, Mapping):
        messages = result.get("messages")
        if isinstance(messages, list):
            return messages
    return []


def _message_usage(message: Any) -> int:
    """Token usage carried by one LangChain-style message, if any."""
    if isinstance(message, Mapping):
        total = _total_tokens(message.get("usage_metadata"))
        if total:
            return total
        for key in ("token_usage", "usage"):
            total = _total_tokens(message.get(key))
            if total:
                return total
        meta = message.get("response_metadata")
        if isinstance(meta, Mapping):
            for key in ("token_usage", "usage"):
                total = _total_tokens(meta.get(key))
                if total:
                    return total
        return 0
    total = _total_tokens(getattr(message, "usage_metadata", None))
    if total:
        return total
    meta = getattr(message, "response_metadata", None)
    if isinstance(meta, Mapping):
        for key in ("token_usage", "usage"):
            total = _total_tokens(meta.get(key))
            if total:
                return total
    return 0


def _workspace_of(agent: Any) -> Path | None:
    """The directory upstream treats as the agent workspace (defaults to cwd)."""
    for owner in (agent, getattr(agent, "config", None), getattr(agent, "_config", None)):
        if owner is None:
            continue
        value = getattr(owner, "workspace_dir", None)
        if value:
            return Path(str(value))
    workspace = getattr(agent, "workspace", None)
    for attr in ("workspace_dir", "root_dir"):
        value = getattr(workspace, attr, None)
        if value:
            return Path(str(value))
    return None


def describe_result(result: Any, *, depth: int = 0, limit: int = 12) -> list[str]:
    """A compact structure tree, for ``probe --call`` when a shape surprises us."""
    pad = "  " * depth
    lines: list[str] = []
    if depth > 4:
        return [f"{pad}…"]
    if isinstance(result, Mapping):
        lines.append(f"{pad}{type(result).__name__}[{len(result)}]")
        for index, (key, value) in enumerate(result.items()):
            if index >= limit:
                lines.append(f"{pad}  … {len(result) - limit} more keys")
                break
            lines.append(f"{pad}  {key!r}: {type(value).__name__}")
            if depth < 2 and isinstance(value, (Mapping, list)):
                lines.extend(describe_result(value, depth=depth + 1, limit=limit))
    elif isinstance(result, (list, tuple)):
        lines.append(f"{pad}{type(result).__name__}[{len(result)}]")
        for item in list(result)[:limit]:
            lines.extend(describe_result(item, depth=depth + 1, limit=limit))
    elif isinstance(result, str):
        lines.append(f"{pad}str({len(result)}): {result[:80]!r}")
    else:
        attrs = [
            attr
            for attr in dir(result)
            if not attr.startswith("_") and not callable(getattr(result, attr, None))
        ]
        lines.append(f"{pad}{type(result).__name__} attrs={attrs[:limit]}")
        for attr in attrs[:4]:
            value = getattr(result, attr, None)
            if isinstance(value, (Mapping, list)):
                lines.append(f"{pad}  {attr}:")
                lines.extend(describe_result(value, depth=depth + 2, limit=limit))
    return lines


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
        self._skill_dirs_ready = False
        self._bridge = _AsyncBridge()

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
        self._ensure_skill_dirs(self._agent)
        return self._agent

    def _ensure_skill_dirs(self, agent: Any) -> None:
        """Create upstream's two skill roots before the first call.

        deepagents' skills middleware warns once per missing root, and on a
        fresh workspace both ``skills/`` and ``_builtin_skills/`` are absent —
        so every run would start with two warnings. Upstream owns the content
        (``_builtin_skills`` is re-synced at init); we only make the
        directories exist so the workspace is "clean" from the first step.
        """
        if self._skill_dirs_ready:
            return
        self._skill_dirs_ready = True
        workspace = _workspace_of(agent)
        if workspace is None:
            return
        for name in ("skills", "_builtin_skills"):
            try:
                (workspace / name).mkdir(parents=True, exist_ok=True)
            except OSError:  # read-only workspace: let upstream decide
                continue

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

    def execute(self, request: StepRequest, *, prompt: str | None = None) -> StepResult:
        started = time.perf_counter()
        result = self.call_raw(request, prompt=prompt)
        return self.interpret(request, result, (time.perf_counter() - started) * 1000)

    def interpret(self, request: StepRequest, result: Any, duration_ms: float = 0.0) -> StepResult:
        """Turn a raw upstream result into the adapter-level ``StepResult``."""
        text = self._text_of(result)
        checkpoint_id = self._checkpoint_of(self._resolve_agent(), result)
        if checkpoint_id:
            self._last_checkpoints[request.thread_id] = checkpoint_id
        return StepResult(
            output={"text": text, "step": request.step_name, "attempt": request.attempt_no},
            checkpoint_id=checkpoint_id,
            tokens=self._tokens_of(result),
            duration_ms=int(duration_ms),
        )

    def call_raw(self, request: StepRequest, *, prompt: str | None = None) -> Any:
        """Call upstream and return its *settled* result (the raw object).

        Kept public so ``probe --call`` can dump the structure when a version
        ships a shape we do not recognise. ``prompt`` overrides the default
        step prompt (used by skill distillation, which is an agent call too).
        """
        agent = self._resolve_agent()
        effective_prompt = prompt or (
            self._prompt_builder(request) if self._prompt_builder else self._default_prompt(request)
        )

        kwargs: dict[str, Any] = {}
        if self._supports_thread_kwarg(agent):
            kwargs[self._thread_kwarg] = request.thread_id

        # ``HarnessAgent.call`` is async in current upstream releases, while a
        # few fakes and older builds return plain values. ``_settle`` makes both
        # behave the same: an attempt is only recorded after the agent is done.
        return self._settle(agent.call(effective_prompt, **kwargs))

    def _settle(self, value: Any) -> Any:
        """Drive coroutines to completion; pass plain values straight through."""
        for _ in range(4):
            if inspect.isasyncgen(value):
                value = self._bridge.run(self._drain(value))
                continue
            if not inspect.isawaitable(value):
                return value
            value = self._bridge.run(value)
        raise UpstreamUnavailable(
            f"agent result is still awaitable after 4 rounds ({type(value)!r}); "
            "return a final result object instead of a nested coroutine"
        )

    @staticmethod
    async def _drain(agen: Any) -> str:
        chunks: list[str] = []
        async for chunk in agen:
            text = _as_text(getattr(chunk, "content", chunk))
            chunks.append(text if text is not None else str(chunk))
        return "".join(chunks)

    def close(self) -> None:
        """Release the background loop. Safe to call more than once."""
        self._bridge.close()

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
        # Upstream's default protocol returns the graph state ``{"messages": [...]}``;
        # the answer is the last assistant message, not the whole state blob.
        for message in reversed(_messages_of(result)):
            if not _is_assistant(message):
                continue
            content = message.get("content") if isinstance(message, Mapping) else getattr(message, "content", None)
            text = _as_text(content)
            if text:
                return text
        for attr in ("content", "text", "output", "message"):
            text = _as_text(getattr(result, attr, None))
            if text is not None:
                return text
        if isinstance(result, Mapping):
            for key in ("content", "text", "output", "message"):
                text = _as_text(result.get(key))
                if text is not None:
                    return text
            return json.dumps(result, ensure_ascii=False, default=str)
        if isinstance(result, str):
            return result
        return str(result)

    @staticmethod
    def _tokens_of(result: Any) -> int:
        """Token count of the final assistant message, across known shapes.

        LangGraph's state keeps usage on each ``AIMessage`` (``usage_metadata``
        or ``response_metadata['token_usage']``); the plain ``usage`` key on the
        state itself is always zero, so messages are checked first.
        """
        for message in reversed(_messages_of(result)):
            total = _message_usage(message)
            if total:
                return total
        owners = [result, getattr(result, "response_metadata", None)]
        for owner in owners:
            if owner is None:
                continue
            for attr in ("usage", "usage_metadata", "token_usage", "stats"):
                usage = owner.get(attr) if isinstance(owner, Mapping) else getattr(owner, attr, None)
                total = _total_tokens(usage)
                if total:
                    return total
        return 0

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
