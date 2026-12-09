"""Runtime adapters. ``octop`` is the only module that touches upstream."""

from __future__ import annotations

from .base import AgentRuntime, StepRequest, StepResult

__all__ = ["AgentRuntime", "StepRequest", "StepResult"]
