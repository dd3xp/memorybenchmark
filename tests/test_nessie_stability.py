"""Check the independent fourth and fifth Nessie runs against all original jobs."""

import json
import unittest
from pathlib import Path

from memorybenchmark.experiments.campaign import plan_study
from memorybenchmark.experiments.repository import PairRepository


ROOT = Path(__file__).resolve().parents[1]
KEY = ("gpt-6-luna", "nessie-normal")


def policy(name):
    return json.loads((ROOT / "config" / f"authorized-{name}.json").read_bytes())


def identity(request):
    return PairRepository.pair_id(request["request_id"])


class NessieStabilityTests(unittest.TestCase):
    def test_same_study_only_nessie_and_no_inherited_replay(self):
        for agent, original in (
            ("ga11", "unified-flexibility-ga-review11-luna6-retain"),
            ("hermes", "unified-flexibility-luna6-task-only-retain"),
        ):
            prior = policy(original)
            study, requests, _ = plan_study(ROOT, prior)
            expected = dict(study, maps={KEY[1]: study["maps"][KEY[1]]})
            for index in (4, 5):
                with self.subTest(agent=agent, run=index):
                    auth = policy(f"{agent}-nessie-stability-r{index}")
                    new_study, new_requests, reused = plan_study(ROOT, auth)
                    self.assertEqual(new_study, expected)
                    self.assertEqual(list(new_requests), [KEY])
                    self.assertFalse(reused)
                    self.assertEqual(auth["original_pair_id"], identity(requests[KEY]))
                    self.assertEqual(auth["repeat_of"], prior["id"])
                    self.assertEqual(auth["replicate_index"], index)
                    self.assertEqual(auth["conditions"], ["retain"])
                    self.assertEqual(auth["remaining_task_outcomes"], 24)
                    self.assertNotIn("recall_trial", auth)
                    for field in (
                        "prompt_protocol",
                        "baseline_sha256",
                        "study_sha256",
                        "native_archive_sha256",
                        "task_review_policy",
                        "observe_memory_reads",
                    ):
                        self.assertEqual(auth.get(field), prior.get(field))

    def test_fresh_identities_across_matrix_and_replications(self):
        occupied = set()
        for name in (
            "unified-flexibility-ga-review11-luna6-retain",
            "unified-flexibility-luna6-task-only-retain",
            "main-ga11-luna56-retain",
            "main-hermes-luna56-retain",
            "ga-review11-nessie-andes-repeat-1",
            "ga-review11-nessie-andes-repeat-2",
            "hermes-nessie-stability-r2",
            "hermes-nessie-stability-r3",
        ):
            _, requests, reused = plan_study(ROOT, policy(name))
            for key, req in requests.items():
                occupied.add(reused.get(key, {}).get("pair_id", identity(req)))

        new = set()
        for agent in ("ga11", "hermes"):
            for index in (4, 5):
                auth = policy(f"{agent}-nessie-stability-r{index}")
                _, requests, _ = plan_study(ROOT, auth)
                new.add(identity(requests[KEY]))
        self.assertEqual(len(new), 4)
        self.assertFalse(new & occupied)
