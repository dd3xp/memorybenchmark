"""Native Chat keeps task anchoring, tools, signatures and provider metadata."""

from copy import deepcopy
import sys
from unittest import TestCase
from unittest.mock import patch

from memorybenchmark import ga_worker
from memorybenchmark.agent_sessions import observed_reasoning_effort
from memorybenchmark.model_context import context_configuration

with patch.dict(sys.modules, {"ga_worker": ga_worker}):
    from memorybenchmark.hermes_worker import NATIVE_MODEL_ROUTES, pin_chat_task_reminder


class HermesGatewayContractTests(TestCase):
    def test_each_model_resolves_to_its_native_transport(self):
        for model, provider, endpoint in (
            ("gpt-5.6-luna", "custom", "responses"),
            ("gpt-6-luna", "custom", "responses"),
            ("gemini-3.1-flash-lite", "gemini", "chat/completions"),
            ("gemini-3.5-flash-lite", "gemini", "chat/completions"),
        ):
            with self.subTest(model=model):
                actual_provider, _, actual_endpoint = NATIVE_MODEL_ROUTES[
                    context_configuration(model)["api_mode"]
                ]
                self.assertEqual((actual_provider, actual_endpoint), (provider, endpoint))

    def test_chat_anchor_keeps_the_provider_parameters_and_messages(self):
        payload = {
            "model": "gemini-3.1-flash-lite",
            "reasoning_effort": "high",
            "messages": [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"extra_content": {"google": {"thought_signature": "opaque"}}}
                    ],
                },
                {"role": "tool", "content": "public game feedback"},
            ],
        }
        original = deepcopy(payload)
        pinned = pin_chat_task_reminder(payload, "current task", finalizing=True)
        self.assertEqual(payload, original)
        self.assertIn("current task", pinned["messages"][0]["content"])
        self.assertEqual(pinned["messages"][0]["role"], "system")
        self.assertEqual(pinned["messages"][1:], original["messages"])
        self.assertEqual(observed_reasoning_effort(pinned), "high")
        self.assertEqual(
            observed_reasoning_effort({"model": payload["model"]}), "unspecified"
        )

    def test_chat_thinking_level_is_observed_when_provided_as_google_configuration(self):
        payload = {
            "extra_body": {"google": {"thinking_config": {"thinking_level": "HIGH"}}}
        }
        self.assertEqual(observed_reasoning_effort(payload), "high")
