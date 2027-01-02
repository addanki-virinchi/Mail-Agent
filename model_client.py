"""Text generation for Mail-Agent."""

import logging
import os
from collections.abc import Callable

import httpx
from google import genai
from google.genai import errors, types
from openai import APIError as OpenAIError
from openai import OpenAI

DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
OPENAI_MODEL = "gpt-6.2-sol"
logger = logging.getLogger(__name__)


class ModelError(RuntimeError):
    """No usable model response was produced."""


def _required_key(name: str) -> str:
    key = os.environ.get(name, "").strip()
    if not key:
        raise ModelError(f"Set {name} in the environment.")
    return key


def _require_text(text: str | None, provider: str) -> str:
    if not text or not text.strip():
        raise ModelError(f"{provider} returned no text.")
    return text.strip()


def _ask_gemini(prompt: str, model: str) -> str:
    with genai.Client(
        api_key=_required_key("GEMINI_API_KEY"),
        vertexai=False,
        http_options=types.HttpOptions(
            timeout=20_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    ) as client:
        response = client.models.generate_content(model=model, contents=prompt)
        return _require_text(response.text, "Gemini")


def _ask_openai(prompt: str) -> str:
    with OpenAI(
        api_key=_required_key("OPENAI_API_KEY"), timeout=45.0, max_retries=0
    ) as client:
        response = client.responses.create(
            model=OPENAI_MODEL,
            input=prompt,
            reasoning={"effort": "medium"},
            store=False,
        )
        if response.status != "completed":
            raise ModelError("OpenAI did not complete the response.")
        return _require_text(response.output_text, "OpenAI")


def generate_text(prompt: str, *, gemini_only: bool = False) -> str:
    """Return model text, or raise ModelError so callers can halt and report."""
    return _generate_text(prompt, _ask_gemini, gemini_only=gemini_only)


def _generate_text(
    prompt: str,
    ask_gemini: Callable[[str, str], str],
    *,
    gemini_only: bool = False,
) -> str:
    gemini_model = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    gemini_model = gemini_model.strip() or DEFAULT_GEMINI_MODEL
    try:
        text = ask_gemini(prompt, gemini_model)
    except (httpx.TimeoutException, TimeoutError):
        failure = "Gemini timed out."
    except errors.APIError as exc:
        failure = f"Gemini returned HTTP {exc.code}."
        if exc.code not in (408, 429) and not 500 <= exc.code < 600:
            raise ModelError(failure) from None
    except httpx.RequestError:
        raise ModelError("Could not connect to Gemini.") from None
    else:
        logger.info("Gemini model %s answered.", gemini_model)
        return text

    if gemini_only or os.getenv("ALLOW_PAID_FALLBACK", "").casefold() != "true":
        raise ModelError(failure)

    logger.warning("%s Trying OpenAI.", failure)
    try:
        text = _ask_openai(prompt)
    except ModelError as exc:
        raise ModelError(f"{failure} {exc}") from None
    except OpenAIError:
        raise ModelError("Gemini and OpenAI failed to produce a response.") from None
    logger.info("OpenAI model %s answered.", OPENAI_MODEL)
    return text
