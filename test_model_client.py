import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from google.genai import errors
from openai import APIConnectionError

import model_client
from model_check import _simulate_rate_limit


class ModelClientTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "test-only", "OPENAI_API_KEY": "test-only", "ALLOW_PAID_FALLBACK": "true"},
            clear=True,
        )
        environment.start()
        self.addCleanup(environment.stop)

        gemini = patch("model_client.genai.Client")
        openai = patch("model_client.OpenAI")
        gemini_client = gemini.start().return_value.__enter__.return_value
        openai_client = openai.start().return_value.__enter__.return_value
        self.gemini = gemini_client.models.generate_content
        self.openai = openai_client.responses.create
        self.addCleanup(gemini.stop)
        self.addCleanup(openai.stop)
        self.gemini.return_value = SimpleNamespace(text="Gemini OK")
        self.openai.return_value = SimpleNamespace(
            status="completed", output_text="OpenAI OK"
        )

    def test_gemini_uses_configured_model_and_skips_openai(self):
        os.environ["GEMINI_MODEL"] = "configured-model"
        with self.assertLogs("model_client", level="INFO") as logs:
            self.assertEqual(model_client.generate_text("test"), "Gemini OK")
        self.gemini.assert_called_once_with(model="configured-model", contents="test")
        self.openai.assert_not_called()
        self.assertIn("configured-model", logs.output[0])

    def test_fallback_on_retryable_status_and_timeouts(self):
        for failure in (
            errors.ClientError(408, {}),
            errors.ClientError(429, {}),
            errors.ServerError(500, {}),
            httpx.ReadTimeout("test timeout"),
            TimeoutError(),
        ):
            with self.subTest(failure=type(failure).__name__):
                self.openai.reset_mock()
                self.gemini.side_effect = failure
                with self.assertLogs("model_client", level="INFO") as logs:
                    self.assertEqual(model_client.generate_text("test"), "OpenAI OK")
                self.openai.assert_called_once_with(
                    model="gpt-6.2-sol",
                    input="test",
                    reasoning={"effort": "medium"},
                    store=False,
                )
                self.assertIn("gpt-6.2-sol", logs.output[-1])

    def test_forced_failure_uses_openai_without_calling_gemini(self):
        with self.assertLogs("model_client", level="INFO"):
            self.assertEqual(
                model_client._generate_text("test", _simulate_rate_limit), "OpenAI OK"
            )
        self.gemini.assert_not_called()
        self.openai.assert_called_once()

    def test_auth_error_and_unavailable_text_do_not_trigger_fallback(self):
        self.gemini.side_effect = errors.ClientError(403, {})
        with self.assertRaisesRegex(model_client.ModelError, "HTTP 403"):
            model_client.generate_text("test")
        self.gemini.side_effect = None
        self.gemini.return_value = SimpleNamespace(text=None)
        with self.assertRaisesRegex(model_client.ModelError, "no text"):
            model_client.generate_text("test")
        self.openai.assert_not_called()

    def test_gemini_only_never_calls_openai(self):
        os.environ.pop("ALLOW_PAID_FALLBACK")
        self.gemini.side_effect = errors.ClientError(429, {})
        with self.assertRaises(model_client.ModelError):
            model_client.generate_text("test")
        self.openai.assert_not_called()
        os.environ["ALLOW_PAID_FALLBACK"] = "true"
        self.gemini.side_effect = errors.ClientError(429, {})
        with self.assertRaisesRegex(model_client.ModelError, "HTTP 429"):
            model_client.generate_text("test", gemini_only=True)
        self.openai.assert_not_called()

    def test_missing_gemini_key_never_calls_either_provider(self):
        del os.environ["GEMINI_API_KEY"]
        with self.assertRaisesRegex(model_client.ModelError, "GEMINI_API_KEY"):
            model_client.generate_text("test")
        self.gemini.assert_not_called()
        self.openai.assert_not_called()

    def test_both_providers_failure_raises_without_returning_a_draft(self):
        self.gemini.side_effect = errors.ServerError(503, {})
        self.openai.side_effect = APIConnectionError(
            request=httpx.Request("POST", "https://api.openai.com/v1/responses")
        )
        with self.assertLogs("model_client", level="WARNING"):
            with self.assertRaisesRegex(model_client.ModelError, "Gemini and OpenAI"):
                model_client.generate_text("test")


if __name__ == "__main__":
    unittest.main()
