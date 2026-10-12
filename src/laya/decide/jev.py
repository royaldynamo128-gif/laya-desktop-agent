"""Jev / TypeSafe AI "System One" decision provider.

STATUS: ISOLATED AND UNVERIFIED.
TypeSafe AI (typesafe.ai) is a real AI lab; Jev is its System One decision
model that returns typed decisions with probabilities/confidence. Public
third-party pages describe a hosted HTTPS API (`POST .../api/v1/decide` with
`Authorization: Bearer jv_live_...` keys, state + typed questions in, typed
answers out). The official API reference could NOT be retrieved from the build
environment used to write this adapter, so the exact request/response contract
below is a best-effort encoding that MUST be verified against the official
TypeSafe docs before use (docs/VERIFICATION.md tracks this).

The adapter is deliberately tiny and isolated here: if the contract differs,
only this file changes - the desktop automation engine is untouched.
Configure with: [decide] provider = "jev", base_url = "https://<jev-endpoint>".
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from ..decide.schema import SchemaError, action_reference, parse_decision
from ..log import get_logger, register_secret
from .provider import DecisionProvider, DecisionRequest, ProviderError

log = get_logger("decide.jev")

_JEV_PROMPT_HINT = """You are choosing one next computer-use action for a Linux desktop.
Available actions and their argument schemas follow; reply with exactly one action
as strict JSON of the form {"action": {"type": ..., "args": {...}}, "confidence": 0..1}.
"""


class JevProvider(DecisionProvider):
    name = "jev"

    def __init__(
        self,
        base_url: str,
        api_key_env: str = "LAYA_API_KEY",
        timeout_s: float = 30.0,
        max_repair_rounds: int = 1,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = os.environ.get(api_key_env, "")
        register_secret(self._api_key)
        self.timeout_s = timeout_s
        self.max_repair_rounds = max_repair_rounds
        self.last_latency_s: float | None = None

    def decide(self, request: DecisionRequest):
        errors: list[str] = []
        for _ in range(self.max_repair_rounds + 1):
            body = {
                # Best-effort contract per public descriptions: send state +
                # the typed question, get a typed answer back.
                "state": {
                    "goal": request.goal,
                    "desktop": request.context_text,
                    "recent_steps": request.history[-8:],
                    "action_reference": action_reference(),
                    **({"repair_errors": errors} if errors else {}),
                },
                "questions": [
                    {
                        "id": "next_action",
                        "type": "json",
                        "question": _JEV_PROMPT_HINT,
                        "schema": {"type": "object", "properties": {"action": {"type": "object"}}},
                    }
                ],
            }
            started = time.monotonic()
            data = json.dumps(body).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            url = f"{self.base_url}/decide"
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise ProviderError(f"cannot reach Jev endpoint {url}: {exc}") from exc
            self.last_latency_s = time.monotonic() - started
            try:
                raw = self._extract_decision(payload)
                return parse_decision(raw)
            except SchemaError as exc:
                errors.append(str(exc))
                log.warning("jev decision schema violation: %s", exc)
        raise ProviderError(f"jev provider kept producing invalid actions: {errors}")

    @staticmethod
    def _extract_decision(payload: dict) -> dict:
        # Anticipated shape: {"answers": {"next_action": {...}}} or a direct
        # decision object. Adjust ONLY here after verifying official docs.
        if isinstance(payload, dict):
            answers = payload.get("answers")
            if isinstance(answers, dict) and "next_action" in answers:
                candidate = answers["next_action"]
                if isinstance(candidate, dict):
                    return candidate.get("action", candidate) if "action" not in candidate and "value" in candidate else candidate
            if "action" in payload:
                return payload
        raise SchemaError(f"unrecognised Jev response shape: {str(payload)[:160]!r}")
