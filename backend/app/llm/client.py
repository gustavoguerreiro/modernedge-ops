"""Structured extraction with Claude.

One request per document. The answer must fit a pydantic schema: the SDK sends
the schema as the response format (structured outputs), so the model can only
answer with JSON of that shape, and pydantic validates it again on the way in.
A refusal, a truncated answer or an answer that does not validate raises
`ExtractionFailed`, so the caller records an exception instead of using it.
"""

from __future__ import annotations

from typing import Protocol, TypeVar

import anthropic
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class ExtractionUnavailable(RuntimeError):
    """No model is configured (no API key), so nothing can be extracted."""


class ExtractionFailed(RuntimeError):
    """The model was called but gave no usable answer."""


class ModelAccountError(RuntimeError):
    """The provider refuses every request from this account: a bad key, no
    permission, or no credits left.

    This is deliberately NOT an `ExtractionFailed`. That one is about a single
    document, and the callers record an exception and carry on. Here every other
    document would fail the same way, and carrying on would end with a partial
    set of absences written to payroll. So nothing catches this one: the run
    stops (see app/pipeline.py), and the answers already read stay cached."""


def _account_problem(exc: anthropic.APIStatusError) -> bool:
    """Whether the error is about the account rather than about this request."""
    if exc.status_code in (401, 403):   # bad key, or the key may not do this
        return True
    # An empty balance is a 400 whose only distinguishing mark is its message.
    return exc.status_code == 400 and "credit balance" in str(exc.message).lower()


class Extractor(Protocol):
    """Anything that turns content into a validated `output_type`.
    Tests use a fake; production uses `ClaudeExtractor` behind the cache."""

    model: str

    def extract(self, *, system: str, content: list[dict], output_type: type[T]) -> tuple[T, dict]:
        """Returns (parsed answer, token usage)."""
        ...


class ClaudeExtractor:
    """Calls the Messages API.

    `effort` is kept low: extraction is reading, not reasoning, and low effort
    spends fewer tokens. The SDK retries rate limits and server errors itself
    (`max_retries`), so a transient fault does not lose a document.
    """

    def __init__(self, api_key: str, model: str, *, effort: str = "low",
                 max_tokens: int = 8000, max_retries: int = 4, client=None):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self._client = client or anthropic.Anthropic(api_key=api_key, max_retries=max_retries)

    @classmethod
    def from_settings(cls) -> "ClaudeExtractor":
        from app.config import settings

        if not settings.anthropic_api_key:
            raise ExtractionUnavailable("ANTHROPIC_API_KEY is not set")
        return cls(settings.anthropic_api_key, settings.anthropic_model)

    def extract(self, *, system: str, content: list[dict], output_type: type[T]) -> tuple[T, dict]:
        try:
            response = self._client.messages.parse(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_format=output_type,
                output_config={"effort": self.effort},
            )
        except anthropic.APIStatusError as exc:
            if _account_problem(exc):
                raise ModelAccountError(
                    f"the model API refused the request ({exc.status_code}: {exc.message}). Fix the API key "
                    "or add credits, then run again: the answers already read are cached.") from exc
            # Any other 4xx, or 5xx after the SDK's retries: this document only.
            raise ExtractionFailed(f"model API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise ExtractionFailed(f"could not reach the model API: {exc}") from exc

        if response.stop_reason == "refusal":
            raise ExtractionFailed("the model declined to answer")
        if response.stop_reason == "max_tokens":
            raise ExtractionFailed("the answer was cut off at the token limit")
        if response.parsed_output is None:
            raise ExtractionFailed("the answer did not match the schema")

        usage = {"input_tokens": response.usage.input_tokens,
                 "output_tokens": response.usage.output_tokens}
        return response.parsed_output, usage
