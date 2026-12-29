"""Run one sample prompt through Gemini or the OpenAI fallback."""

import argparse
import logging
from pathlib import Path

from dotenv import load_dotenv
from google.genai import errors

from model_client import ModelError, _generate_text, generate_text

PROMPT = "Reply with one brief sentence confirming this model connection test."


def _simulate_rate_limit(_prompt: str, _model: str) -> str:
    raise errors.ClientError(429, {"error": {"status": "RESOURCE_EXHAUSTED"}})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force-fallback",
        action="store_true",
        help="Simulate a Gemini rate limit and make one paid OpenAI request.",
    )
    args = parser.parse_args()
    load_dotenv(Path(__file__).with_name(".env"), override=False, interpolate=False)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logger = logging.getLogger("model_client")
    logger.setLevel(logging.INFO)
    try:
        if args.force_fallback:
            answer = _generate_text(PROMPT, _simulate_rate_limit)
        else:
            answer = generate_text(PROMPT, gemini_only=True)
    except ModelError as exc:
        logger.error("Model check failed. %s", exc)
        return 1
    print(answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
