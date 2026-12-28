"""Campaign scheduling uses already verified receipts and stable paired jobs."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from memorybenchmark.experiments.campaign import (
    check_campaign,
    dispatch_candidates,
    dispatch_pairs,
    job_status,
    plan_study,
)
from memorybenchmark.experiments.config import RuntimeConfig
from memorybenchmark.experiments.repository import PairRepository
from memorybenchmark.ga_runtime import filesystem_path
from memorybenchmark.watch import atomic_json


class ExperimentCampaignTests(unittest.TestCase):
    def test_matched_existing_pair_leaves_the_dispatch_queue(self):
        study = {
            "agent": "hermes",
            "conditions": ["retain", "clear"],
            "movement_mode": "step",
            "context_tokens": {"gemini-a": 250000, "gpt-5.6-luna": 272000},
            "maps": {
                "capulin-easy": {"design_id": "easy-v4", "tasks_per_condition": 16}
            },
        }
        body = json.dumps(study).encode()
        authorization = {
            "schema": "benchmark-campaign-1",
            "id": "study-20261201",
            "study_sha256": sha256(body).hexdigest(),
            "remaining_pairs": 1,
            "remaining_task_outcomes": 32,
            "sealed_pairs": [
                {
                    "model": "gemini-a",
                    "map": "capulin-easy",
                    "design_id": "easy-v4",
                    "context_tokens": 250000,
                    "tasks": 32,
                }
            ],
        }
        with TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "config").mkdir()
            (project / "config/ijcai-trajectory-study.json").write_bytes(body)
            _, requests, reused = plan_study(project, authorization)
            self.assertEqual(
                set(requests) - set(reused), {("gpt-5.6-luna", "capulin-easy")}
            )
            ids = {
                PairRepository.pair_id(request["request_id"])
                for request in requests.values()
            }
            self.assertEqual(len(ids), 2)
            authorization["remaining_task_outcomes"] = 48
            with self.assertRaisesRegex(ValueError, "task count"):
                plan_study(project, authorization)
            scope, retained, reused = plan_study(project, {
                **authorization,
                "models": ["gpt-5.6-luna"],
                "conditions": ["retain"],
                "remaining_task_outcomes": 16,
                "sealed_pairs": [],
            })
            self.assertEqual(scope["conditions"], ["retain"])
            self.assertEqual(
                retained[("gpt-5.6-luna", "capulin-easy")],
                requests[("gpt-5.6-luna", "capulin-easy")],
            )
            self.assertEqual(reused, {})

    def test_each_gateway_fills_its_own_slots_and_resumes_prepared_pairs(self):
        rows = [
            {"gateway": gateway, "phase": phase, "pair_id": pair_id}
            for gateway, phase, pair_id in (
                ("gemini", "active", "waiting"),
                ("gemini", "needs_attention", "paused"),
                ("gemini", "existing_sealed", "reused"),
                ("gemini", "pending", "g1"),
                ("gemini", "pending", "g2"),
                ("gemini", "prepared", "g3"),
                ("luna", "active", "luna1"),
                ("luna", "active", "luna2"),
                ("luna", "active", "luna3"),
                ("luna", "pending", "l1"),
                ("luna", "pending", "l2"),
            )
        ]
        self.assertEqual(
            [row["pair_id"] for row in dispatch_candidates(rows, 4)], ["g3", "l1", "g1"]
        )
        rows[0]["phase"] = "sealed"
        self.assertEqual(
            [row["pair_id"] for row in dispatch_candidates(rows, 4)],
            ["g3", "l1", "g1", "g2"],
        )
        self.assertEqual(
            [
                row["pair_id"]
                for row in dispatch_candidates(rows, 4, held_gateways={"gemini"})
            ],
            ["l1"],
        )

    def test_gateway_hold_during_a_preflight_keeps_other_gateway_dispatching(self):
        candidates = [
            {"gateway": gateway, "model": model, "map": "map", "pair_id": gateway}
            for gateway, model in (("luna", "gpt"), ("gemini", "flash"))
        ]
        requests = {(row["model"], "map"): row for row in candidates}
        service = Mock()
        with TemporaryDirectory() as directory:
            control = Path(directory)

            def hold_gateway(jobs, config, baseline):
                if jobs["model"] == "gpt":
                    atomic_json(
                        control / "gateway-holds.json", {"luna": {"reason": "user_hold"}}
                    )

            with (
                patch(
                    "memorybenchmark.experiments.campaign.can_start_pair", return_value=True
                ),
                patch(
                    "memorybenchmark.experiments.campaign.prepare_pair",
                    side_effect=lambda service, study, request: request,
                ),
                patch(
                    "memorybenchmark.experiments.campaign.probe_pair",
                    side_effect=hold_gateway,
                ),
            ):
                dispatch_pairs(
                    service,
                    {},
                    {"baseline_sha256": "base"},
                    control,
                    requests,
                    candidates,
                )
        service.create.assert_called_once_with(requests["flash", "map"])

    def test_archive_must_still_exist_at_the_verified_size(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            result = {
                "tasks": 16,
                "successes": 15,
                "archive": {
                    "contents_verified": True,
                    "name": "evidence.zip",
                    "bytes": 8,
                    "sha256": "digest",
                },
            }
            for name, value in (
                ("result.json", result),
                ("retention.json", {"phase": "complete"}),
                ("driver-exit.json", {"exit_code": 0}),
            ):
                (root / name).write_text(json.dumps(value), encoding="utf-8")
            job = {"tasks_per_condition": 16}
            self.assertEqual(job_status(job, root)["phase"], "needs_attention")
            (root / "evidence.zip").write_bytes(b"12345678")
            status = job_status(job, root)
            self.assertEqual(status["completed"], 16)
            self.assertNotIn("successes", status)

    def test_sealed_report_counts_each_task_once_after_its_full_goal_recurs(self):
        def operation(material, name, attempts, correct, *, combined=False):
            return {
                "material": material,
                "operation": name,
                "composition": combined,
                "process_attempts": attempts,
                "successful_processes": correct,
                "first_processing_correct": attempts == correct == 1,
            }

        tasks = [
            [operation("rock", "catalogue", 3, 1), operation("soil", "verify", 0, 0)],
            [operation("rock", "verify", 2, 1)],
            [
                operation("rock", "catalogue", 3, 1, combined=True),
                operation("rock", "verify", 1, 1, combined=True),
                operation("soil", "verify", 2, 1),
            ],
            [
                operation("rock", "catalogue", 4, 1, combined=True),
                operation("rock", "verify", 2, 1, combined=True),
                operation("soil", "verify", 0, 0),
            ],
            [operation("rock", "catalogue", 2, 1)],
        ]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            documents = {
                "result.json": {
                    "tasks": len(tasks),
                    "successes": len(tasks) - 1,
                    "archive": {
                        "contents_verified": True,
                        "name": "evidence.zip",
                        "bytes": 8,
                        "sha256": "digest",
                    },
                },
                "retention.json": {"phase": "complete"},
                "driver-exit.json": {"exit_code": 0},
                "audit-result.json": {
                    "rows": [
                        {
                            "processing_operations": task,
                            "necessary_operation_denominator": len(task),
                        }
                        for task in tasks
                    ]
                },
            }
            for name, value in documents.items():
                atomic_json(root / name, value)
            (root / "evidence.zip").write_bytes(b"12345678")
            status = job_status(
                {"design_id": "capulin-easy-unified-1.0", "tasks_per_condition": 5},
                root,
            )
        self.assertEqual(status["phase"], "sealed")
        self.assertEqual(
            status["repeat_first_choice_success"],
            {"correct": 1, "denominator": 7, "rate": 1 / 7},
        )
        self.assertEqual(
            status["processing_task_error_rate"],
            {"tasks_with_errors": 2, "total_tasks": 5, "rate": 0.4},
        )

    def test_runner_status_accepts_its_extended_path_and_rejects_its_sibling(self):
        with TemporaryDirectory() as directory:
            pair = Path(directory)
            root = pair / "retain"
            run = root / "runtime-hermes" / ".runs" / "pilot"
            run.mkdir(parents=True)
            (run / "pilot.json").write_text(
                json.dumps({"sessions": [], "tasks": ["T1"]}), encoding="utf-8"
            )
            status = root / "status.json"
            status.write_text(
                json.dumps({"phase": "running", "run": str(filesystem_path(run))}),
                encoding="utf-8",
            )
            self.assertEqual(job_status({}, root)["current_task"], "T1")

            sibling = pair / "clear" / "runtime-hermes" / ".runs" / "pilot"
            sibling.mkdir(parents=True)
            status.write_text(
                json.dumps({"phase": "running", "run": str(filesystem_path(sibling))}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "escaped"):
                job_status({}, root)

    def test_first_hourly_report_creates_its_own_history(self):
        with TemporaryDirectory() as directory:
            project = Path(directory)
            control = project / "study-20261201"
            control.mkdir()
            config = project / "config"
            config.mkdir()
            body = json.dumps(
                {
                    "agent": "hermes",
                    "conditions": ["retain", "clear"],
                    "movement_mode": "step",
                    "context_tokens": {"gpt-5.6-luna": 272000},
                    "maps": {
                        "capulin-easy": {
                            "design_id": "easy-v4",
                            "design_file": "capulin_easy16.json",
                            "tasks_per_condition": 16,
                        }
                    },
                }
            ).encode()
            (config / "ijcai-trajectory-study.json").write_bytes(body)
            (config / "authorized-ijcai-trajectory-campaign.json").write_text(
                json.dumps(
                    {
                        "schema": "benchmark-campaign-1",
                        "id": control.name,
                        "study_sha256": sha256(body).hexdigest(),
                        "remaining_pairs": 1,
                        "remaining_task_outcomes": 32,
                        "parallel_pairs_per_gateway": 4,
                        "sealed_pairs": [],
                    }
                ),
                encoding="utf-8",
            )
            (config / "model-gateways.json").write_text(
                json.dumps({"models": {"gpt-5.6-luna": {"gateway": "luna"}}}),
                encoding="utf-8",
            )
            runtime = RuntimeConfig(project, project, Path(), "", (), Path())
            with (
                patch("memorybenchmark.experiments.campaign.PROJECT", project),
                patch.object(RuntimeConfig, "load", return_value=runtime),
            ):
                result = check_campaign(
                    project / "runtime.json", control, dispatch=False
                )
            self.assertEqual(result["rows"][0]["phase"], "pending")
            self.assertEqual(result["parallel_pairs_per_gateway"], 4)
            self.assertEqual(len(list((control / "hourly").glob("*.json"))), 1)
            self.assertTrue((control / "hourly-status.json").is_file())
