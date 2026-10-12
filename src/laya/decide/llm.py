"""OpenAI-compatible decision provider (stdlib-only HTTP client).

Works against any /chat/completions endpoint that supports JSON-mode
responses: Ollama (default, fully local), llama.cpp server, LM Studio, vLLM,
OpenRouter, OpenAI itself, etc. The provider is replaceable without touching
the desktop automation engine - that is the point of the DecisionProvider port.

Privacy: only the compact, redacted context built by decide/context.py is sent.
Screenshots are NEVER attached unless privacy.upload_screenshots is true (and
this provider does not implement image input at all - see decide/vision note).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

from ..decide.schema import SchemaError, action_reference, decision_json_example, parse_decision
from ..log import get_logger, register_secret
from .provider import DecisionProvider, DecisionRequest, ProviderError

log = get_logger("decide.llm")

_SYSTEM_PROMPT = """You are Laya's action-selection engine for a Linux KDE Wayland desktop.
You receive: the user's goal, a compact observation of the current desktop (windows,
accessible UI elements, recent action results), and the list of available actions.

Choose EXACTLY ONE next action - the single most useful next step toward the goal.
Respond with strict JSON only, matching this shape:
{example}

Hard rules:
1. Only use element selectors that appear in the provided observation. Never invent
   UI elements, window titles, file paths or URLs.
2. Prefer CLICK_ELEMENT/TYPE_TEXT on named accessible elements over coordinate-free
   guessing. Do not use SCROLL blindly when a named element is available.
3. If the goal is already achieved, return DONE with outcome "success".
4. If you cannot proceed due to a real blocker (permission, missing app, denied
   action), return DONE with outcome "blocked" and explain it in the summary, or
   ASK_USER with a short question if a single answer would unblock you.
5. RUN_DIAGNOSTIC accepts only simple allowlisted commands (df, free, ip addr, ping,
   systemctl --user status, journalctl --user, git status...). Never sudo. Never
   destructive commands.
6. FILE_ORGANIZE with op "trash" moves files to the trash - that is the ONLY form of
   deletion available. There is no action that deletes permanently.
7. One action per response. No prose outside the JSON. No markdown fences.
8. If previous steps failed, read the history and CHANGE your approach instead of
   repeating the identical failed action.
9. When the user's request is ambiguous in a way that changes what you would do,
   use ASK_USER with a short, concrete question.
"""

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class OpenAICompatProvider(DecisionProvider):
    name = "openai-compat"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key_env: str = "LAYA_API_KEY",
        timeout_s: float = 45.0,
        temperature: float = 0.0,
        max_repair_rounds: int = 1,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env
        self.timeout_s = timeout_s
        self.temperature = temperature
        self.max_repair_rounds = max_repair_rounds
        self._api_key = os.environ.get(api_key_env, "")
        register_secret(self._api_key)
        self.last_latency_s: float | None = None

    # ------------------------------------------------------------------ http
    def _post(self, payload: dict, use_json_mode: bool) -> dict:
        url = f"{self.base_url}/chat/completions"
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 400 and use_json_mode:
                # endpoint may not support response_format - retry without it
                return self._post(payload_without_json_mode(payload), use_json_mode=False)
            raise ProviderError(f"HTTP {exc.code} from {url}: {body}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"cannot reach decision provider at {url}: {exc}") from exc

    # ---------------------------------------------------------------- decide
    def decide(self, request: DecisionRequest):
        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT.replace("{example}", decision_json_example()) + "\n\n" + request.action_reference},
            {"role": "user", "content": self._user_content(request)},
        ]
        errors: list[str] = []
        for _ in range(self.max_repair_rounds + 1):
            payload = {
                "model": self.model,
                "messages": messages,
                "temperature": self.temperature,
                "response_format": {"type": "json_object"},
            }
            if errors:
                payload["messages"] = messages + [
                    {
                        "role": "user",
                        "content": "Your previous response violated the action schema: "
                        + " | ".join(errors)
                        + "\nRespond again with ONE corrected action as strict JSON.",
                    }
                ]
            started = time.monotonic()
            response = self._post(payload, use_json_mode=True)
            self.last_latency_s = time.monotonic() - started
            content = self._extract_content(response)
            try:
                raw = self._parse_json(content)
                return parse_decision(raw)
            except SchemaError as exc:
                errors.append(str(exc))
                log.warning("decision schema violation, asking provider to repair: %s", exc)
        raise ProviderError(f"provider kept producing invalid actions: {errors}")

    def _user_content(self, request: DecisionRequest) -> str:
        parts = [f"USER GOAL: {request.goal}", "", "DESKTOP OBSERVATION:", request.context_text]
        if request.history:
            parts.append("RECENT STEPS:")
            for step in request.history[-8:]:
                parts.append(
                    f"- {step.get('action', '?')} -> {step.get('status', '?')}: {str(step.get('evidence', ''))[:160]}"
                )
        if request.repair_errors:
            parts.append("SCHEMA ERRORS TO AVOID: " + " | ".join(request.repair_errors))
        parts.append("Respond with one action as strict JSON.")
        return "\n".join(parts)

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _extract_content(response: dict) -> str:
        try:
            content = response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"unexpected provider response shape: {str(response)[:200]}") from exc
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("provider returned empty content")
        return content

    @staticmethod
    def _parse_json(content: str) -> dict:
        text = _FENCE_RE.sub("", content.strip()).strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            start, end = text.find("{"), text.rfind("}")
            if start == -1 or end <= start:
                raise SchemaError(f"response is not JSON: {text[:120]!r}") from None
            try:
                parsed = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                raise SchemaError(f"response is not parseable JSON: {text[:120]!r}") from None
        if not isinstance(parsed, dict):
            raise SchemaError("decision JSON must be an object")
        return parsed


def payload_without_json_mode(payload: dict) -> dict:
    payload = dict(payload)
    payload.pop("response_format", None)
    return payload
