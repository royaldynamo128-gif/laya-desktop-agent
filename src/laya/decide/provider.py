"""Decision provider protocol + mock provider.

The decision engine is fully provider-independent: the orchestrator only ever
talks to a DecisionProvider. Concrete providers:
- OpenAICompatProvider (decide/llm.py): any OpenAI-compatible /chat/completions
  endpoint (Ollama, llama.cpp server, LM Studio, vLLM, OpenRouter, ...).
- JevProvider (decide/jev.py): TypeSafe AI's System One decision model.
- MockDecisionProvider (below): deterministic, offline - used by tests and by
  the text-command fallback when no model endpoint is configured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..decide.schema import Decision, SchemaError, parse_decision

__all__ = ["DecisionRequest", "DecisionProvider", "ProviderError", "MockDecisionProvider"]


@dataclass
class DecisionRequest:
    goal: str
    context_text: str          # compact, redacted desktop observation
    action_reference: str      # generated from the schema module (single source of truth)
    history: list[dict] = field(default_factory=list)   # previous steps: action + result
    repair_errors: list[str] = field(default_factory=list)  # schema violations to fix


class ProviderError(Exception):
    """Provider could not produce a usable decision (network, auth, format)."""


class DecisionProvider:
    name = "base"

    def decide(self, request: DecisionRequest) -> Decision:
        raise NotImplementedError


class MockDecisionProvider(DecisionProvider):
    """Scripted provider for tests and offline demo mode.

    Modes:
    - script=[{action...}, ...]: decisions are consumed in order; a dict may
      also be a callable(request) -> dict for dynamic behaviour.
    - fallback: if the script is exhausted, returns DONE(partial).
    """

    name = "mock"

    def __init__(self, script: list[Any] | None = None) -> None:
        self.script: list[Any] = list(script or [])
        self.requests: list[DecisionRequest] = []
        self._consumed: list[dict] = []

    def decide(self, request: DecisionRequest) -> Decision:
        self.requests.append(request)
        if not self.script:
            raw = {
                "action": {"type": "DONE", "args": {"summary": "mock provider has no script", "outcome": "partial"}},
                "confidence": 0.5,
            }
        else:
            item = self.script.pop(0)
            raw = item(request) if callable(item) else item
        decision = parse_decision(raw)  # mock goes through the SAME strict validation
        self._consumed.append(raw)
        return decision

    @property
    def consumed(self) -> list[dict]:
        return list(self._consumed)


class RepairingProviderWrapper(DecisionProvider):
    """Adds one schema-repair round: on invalid output, feeds the validation
    error back to the wrapped provider and tries exactly once more. Bounded -
    a provider that keeps emitting invalid JSON fails the step, never loops."""

    name = "repairing"

    def __init__(self, inner: DecisionProvider, max_repair_rounds: int = 1) -> None:
        self.inner = inner
        self.max_repair_rounds = max_repair_rounds

    def decide(self, request: DecisionRequest) -> Decision:
        errors: list[str] = []
        for _ in range(self.max_repair_rounds + 1):
            attempt = DecisionRequest(
                goal=request.goal,
                context_text=request.context_text,
                action_reference=request.action_reference,
                history=request.history,
                repair_errors=request.repair_errors + errors,
            )
            try:
                return self.inner.decide(attempt)
            except SchemaError as exc:
                errors.append(str(exc))
        raise ProviderError(f"provider kept producing invalid actions after repair: {errors}")
