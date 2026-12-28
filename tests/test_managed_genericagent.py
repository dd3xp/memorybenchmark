"""GenericAgent uses a pinned server runtime and the same public game rules."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from memorybenchmark.agent_bridge import GameTool
from memorybenchmark.experiments.campaign import plan_study
from memorybenchmark.experiments.config import RuntimeConfig, pilot_directory
from memorybenchmark.experiments.service import ExperimentService
from memorybenchmark.ga_worker import native_request
from memorybenchmark.game_client import action
from memorybenchmark.native_game_io import GameBroker
from memorybenchmark.prototypes.station_capability import StationGame, load_design
from memorybenchmark.prototypes.station_pilot import (
    TASK_ONLY_PROMPT_PROTOCOL,
    movement_tool,
)
from memorybenchmark.prototypes.station_session import (
    EASY20_REUSE_DESIGN,
    StationSession,
)

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config/authorized-unified-flexibility-ga-luna6-task-only-retain.json"


class ManagedGenericAgentTests(unittest.TestCase):
    def test_uses_original_maps_with_fresh_identities_and_agent_owned_runtime(self):
        policy = json.loads(POLICY.read_bytes())
        study, requests, reused = plan_study(ROOT, policy)
        original = json.loads(
            (
                ROOT
                / "config/ijcai-trajectory-study-unified-flexibility-luna6-task-only.json"
            ).read_bytes()
        )
        self.assertEqual(study, dict(original, agent="ga"))
        self.assertFalse(reused)
        self.assertEqual(len(requests), 12)
        self.assertEqual(
            sum(s["tasks_per_condition"] for s in study["maps"].values()), 360
        )
        with tempfile.TemporaryDirectory() as tmp:
            config = RuntimeConfig(
                ROOT,
                Path(tmp),
                Path(tmp) / "native.tar.gz",
                "/runtime",
                (),
                Path("python"),
                agent="ga",
                native_archive_sha256=policy["native_archive_sha256"],
            )
            scheduler = Mock()
            service = ExperimentService(
                config, scheduler, prompt_protocol=TASK_ONLY_PROMPT_PROTOCOL
            )
            for key, request in requests.items():
                record = study["maps"][key[1]]
                self.assertEqual(
                    sha256(service.design_path(key[1]).read_bytes()).hexdigest(),
                    record["design_sha256"],
                )
                result = service.preview(request)
                self.assertEqual(result["agent"], "ga")
                self.assertEqual(result["conditions"], ["retain"])
                self.assertEqual(
                    (result["context_tokens"], result["movement_mode"]),
                    (272000, "route"),
                )
            request = requests["gpt-6-luna", "capulin-easy"]
            with self.assertRaises(ValueError):
                service.preview(dict(request, agent="hermes"))
            pair = service.prepare(request)
            scheduler.dispatch.assert_not_called()
            (job,) = service.repository.read(pair["id"])["jobs"]
            self.assertTrue(
                (Path(job["root"]) / "runtime-ga/source-manifest.json").is_file()
            )
            self.assertTrue(
                pilot_directory(job["root"], job).name.startswith("pilot-ga-retain-")
            )
            hermes = replace(config, agent="hermes", native_archive_sha256=None)
            with self.assertRaises(ValueError):
                ExperimentService(
                    hermes, scheduler, prompt_protocol=TASK_ONLY_PROMPT_PROTOCOL
                ).create(request)
            scheduler.dispatch.assert_not_called()
            service.create(request)
            service.create(request)
            scheduler.dispatch.assert_called_once()

    def test_encoded_requests_and_legacy_json_preserve_native_content(self):
        payload = {
            "input": [{"role": "user", "content": "任务"}],
            "reasoning": {"effort": "high"},
        }
        args = dict(reminder="T1", finalizing=True, memory_reminders=False)
        request = native_request(
            {"data": json.dumps(payload, ensure_ascii=False).encode()}, **args
        )
        self.assertEqual(request, native_request({"json": payload}, **args))
        self.assertEqual(request["input"][1:], payload["input"])
        self.assertNotIn("整理经验", str(request))
        self.assertEqual(request["reasoning"], payload["reasoning"])

    def test_ga_route_keeps_each_edge_and_cannot_skip_a_step(self):
        game = StationGame("omega_15_05", load_design(EASY20_REUSE_DESIGN))
        session = StationSession(game, "T1", feedback_mode="compact")
        tool = GameTool(
            session.dispatch,
            definition=movement_tool("route"),
            target_actions=("move",),
        )
        with GameBroker(tool, endpoint="tcp:127.0.0.1:0") as broker:
            response = action(
                "move", path=["J", "JN", "NL", "P"], endpoint=broker.endpoint
            )
            self.assertEqual(response["batch"]["attempted"], 4)
            self.assertEqual(game.steps, 4)
            self.assertIn(
                "error",
                action("move", target="J", path=["J"], endpoint=broker.endpoint),
            )
            self.assertEqual(game.steps, 4)

    def test_agent_cannot_be_swapped_or_reused_without_matching_authorization(self):
        policy = json.loads(POLICY.read_bytes())
        with self.assertRaises(ValueError):
            plan_study(ROOT, dict(policy, agent="hermes"))
        with self.assertRaises(ValueError):
            plan_study(ROOT, dict(policy, sealed_pairs=[{"map": "capulin-easy"}]))
