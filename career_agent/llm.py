"""Shared OpenAI access for the Career Agent modules.

Modules call ``get_llm()``. It returns ``None`` when no key or model is
configured, and the module then keeps its rule-based path, so the app still runs
from a clean checkout without credentials. Errors follow the adapter contract:
``TimeoutError`` for timeouts and ``AdapterError`` for anything unusable, which
the workflow turns into a retryable message.

Configuration comes from environment variables, usually loaded from a local
``.env`` file with ``uv run --env-file .env ...``. Never put the key in code.
"""

import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from .contracts import AdapterError

API_KEY_VAR = "OPENAI_API_KEY"
MODEL_VAR = "CAREER_AGENT_OPENAI_MODEL"

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_TOKENS = 800  # caps the output of one call to protect the team's quota
DEFAULT_USAGE_LOG = Path(".career-agent-llm-usage.jsonl")


@dataclass(frozen=True, slots=True)
class LLMSettings:
    api_key: str
    model: str
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    usage_log: Path | None = DEFAULT_USAGE_LOG

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "LLMSettings | None":
        api_key = environ.get(API_KEY_VAR, "").strip()
        model = environ.get(MODEL_VAR, "").strip()
        if not api_key or not model:
            return None
        return cls(api_key, model)


class LLMClient:
    def __init__(self, settings: LLMSettings, client: Any = None) -> None:
        self.settings = settings
        if client is None:
            from openai import OpenAI

            client = OpenAI(
                api_key=settings.api_key, timeout=settings.timeout_seconds, max_retries=1
            )
        self._client = client

    @property
    def model(self) -> str:
        return self.settings.model

    def complete_json(
        self,
        system: str,
        user: str,
        *,
        purpose: str,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float | None = None,
    ) -> dict:
        """Ask the model for one JSON object and return it as a dict.

        ``purpose`` names the caller in the usage log, for example
        ``"D: answer evaluation"``. ``temperature`` is left to the model's
        default unless given, because some models accept only the default.
        """
        import openai

        request: dict[str, Any] = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": max_tokens,
        }
        if temperature is not None:
            request["temperature"] = temperature
        started = time.monotonic()
        try:
            response = self._client.chat.completions.create(**request)
        except (openai.APITimeoutError, TimeoutError) as error:
            raise TimeoutError(f"The language model timed out ({purpose}).") from error
        except openai.OpenAIError as error:
            raise AdapterError(
                f"The language model request failed ({purpose}): {type(error).__name__}."
            ) from error
        self._record_usage(purpose, response, time.monotonic() - started)

        choice = response.choices[0] if getattr(response, "choices", None) else None
        if choice is None:
            raise AdapterError(f"The language model returned no answer ({purpose}).")
        if choice.finish_reason == "length":
            raise AdapterError(
                f"The language model answer was cut off ({purpose}). Raise max_tokens or shorten the prompt."
            )
        try:
            data = json.loads(choice.message.content or "")
        except json.JSONDecodeError as error:
            raise AdapterError(f"The language model did not return valid JSON ({purpose}).") from error
        if not isinstance(data, dict):
            raise AdapterError(f"The language model returned JSON that is not an object ({purpose}).")
        return data

    def _record_usage(self, purpose: str, response: Any, seconds: float) -> None:
        log = self.settings.usage_log
        usage = getattr(response, "usage", None)
        if log is None or usage is None:
            return
        entry = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "purpose": purpose,
            "model": self.settings.model,
            "prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None),
            "seconds": round(seconds, 2),
        }
        try:
            with log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        except OSError:
            pass  # a usage log failure must not break the user's request


def get_llm(environ: Mapping[str, str] | None = None) -> LLMClient | None:
    """Return a client when a key and model are configured, otherwise None."""
    settings = LLMSettings.from_env(os.environ if environ is None else environ)
    return None if settings is None else LLMClient(settings)


def llm_status(environ: Mapping[str, str] | None = None) -> str:
    """A one-line status for the startup banner. Never includes the key."""
    environ = os.environ if environ is None else environ
    if not environ.get(API_KEY_VAR, "").strip():
        return f"off (no {API_KEY_VAR}; rule-based modules)"
    model = environ.get(MODEL_VAR, "").strip()
    if not model:
        return f"off (no {MODEL_VAR}; rule-based modules)"
    return f"on ({model})"


Result = TypeVar("Result")


def with_fallback(
    primary: Callable[[], Result],
    fallback: Callable[[], Result],
    *,
    on_fallback: Callable[[Exception], None] | None = None,
) -> Result:
    """Try the model-backed call; on a timeout or unusable answer use the rules.

    ``on_fallback`` receives the error so the module can tell the user, for
    example by adding a note that this answer was scored by the rules.
    """
    try:
        return primary()
    except (TimeoutError, AdapterError) as error:
        if on_fallback is not None:
            on_fallback(error)
        return fallback()
