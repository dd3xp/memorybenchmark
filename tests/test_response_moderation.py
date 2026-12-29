"""Use synthetic SSE frames. Do not call a provider or replay an experiment."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memorybenchmark.errors import InfrastructureError
from memorybenchmark.experiments.runner import transport_progress
from memorybenchmark.request_recovery import RecoveringGatewayModel
from memorybenchmark.transport_status import read_status
from memorybenchmark.transports.moderation import ResponseModeration


CREATED = {"type": "response.created", "response": {"id": "resp_fixture"}}
REFUSAL = {
    "type": "error",
    "error": {"code": "invalid_request_error", "message": "Request blocked."},
}


def stage(*flags):
    return {"check": {"outputs": [{"is_blocked": flag} for flag in flags]}}


def metadata(**stages):
    return {
        "type": "response.metadata",
        "response_id": "resp_fixture",
        "metadata": {"openai_chatgpt_moderation_metadata": stages},
    }


class ResponseModerationTests(unittest.TestCase):
    def test_typed_stages_reach_ledger_and_latest_status_without_a_second_call(self):
        events = [
            CREATED,
            {"type": "response.in_progress"},
            metadata(prompt=stage(False), tool_call=stage(False, True, False)),
            metadata(tool_call=stage(False), unrelated=stage(True)),
            REFUSAL,
        ]
        raw = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status = root / "transport-status.json"
            model = RecoveringGatewayModel(
                "https://example.test", "fixture", "test", None, status_path=status
            )
            model.output = root
            with patch("memorybenchmark.request_recovery._RoutedHTTPS") as connection:
                response = connection.return_value.getresponse.return_value
                response.status = 200
                response.getheaders.return_value = []
                response.getheader.return_value = "text/event-stream"
                response.readline.side_effect = BytesIO(raw).readline
                with self.assertRaisesRegex(InfrastructureError, "nonretryable"):
                    model({"input": []})
                connection.return_value.request.assert_called_once()

            events = [
                json.loads(row)
                for row in (root / "transport-attempts.jsonl").read_bytes().splitlines()
            ]
            self.assertEqual(
                [e["kind"] for e in events],
                ["request_started", "request_failed", "needs_attention"],
            )
            failure = events[1]
            self.assertFalse(failure["retryable"])
            self.assertTrue(failure["provider_usage_unknown"])
            self.assertEqual(failure["provider_blocked_stages"], ["tool_call"])
            evidence = failure["response_stream_evidence"]
            original = raw.rstrip(b"\n") + b"\n"
            self.assertEqual(evidence["sha256"], sha256(original).hexdigest())
            self.assertEqual(Path(evidence["path"]).read_bytes(), original)
            last = read_status(status)
            self.assertEqual(last, events[-1])
            self.assertEqual(last["provider_blocked_stages"], ["tool_call"])
            self.assertNotIn("resp_fixture", json.dumps(last))
            self.assertNotIn("check", json.dumps(last))
            versions = root / "transport-status.versions"
            (versions / ("9" * 20 + "-incomplete.json")).write_bytes(b"{")
            public = transport_progress(root)
            self.assertEqual(public["provider_blocked_stages"], ["tool_call"])
            self.assertEqual(public["kind"], "needs_attention")
            self.assertNotIn("request_sha256", public)
            self.assertNotIn("upstream_error", public)

    def test_no_inference_from_a_generic_error_or_another_response(self):
        for event in [
            {"type": "response.metadata", "metadata": None},
            metadata(tool_call=stage(True)) | {"response_id": "another"},
            metadata(tool_call=stage(True)) | {"response_id": None},
            metadata(tool_call=stage("true", 1, None, False)),
            metadata(tool_call={"check": {"outputs": [None, "bad"]}}),
            metadata(tool_call=None, prompt=[], unknown=stage(True)),
        ]:
            with self.subTest(event=event):
                evidence = ResponseModeration()
                evidence.observe(CREATED)
                evidence.observe(event)
                self.assertEqual(evidence.failure_fields(REFUSAL), {})

    def test_only_a_matching_terminal_block_exposes_stages(self):
        evidence = ResponseModeration()
        evidence.observe(CREATED)
        evidence.observe(metadata(prompt=stage(True)))
        evidence.observe(metadata(tool_response=stage(True)))
        for event in [
            {"type": "response.completed"},
            {"type": "error", "error": {"code": "server_error"}},
            {"type": "error", "error": {"code": "invalid_request_error"}},
            REFUSAL | {"response_id": "different"},
        ]:
            self.assertEqual(evidence.failure_fields(event), {})
        self.assertEqual(
            evidence.failure_fields(REFUSAL),
            {"provider_blocked_stages": ["prompt", "tool_response"]},
        )
        evidence.observe({"type": "response.created", "response": {"id": "next"}})
        self.assertEqual(evidence.failure_fields(REFUSAL), {})
