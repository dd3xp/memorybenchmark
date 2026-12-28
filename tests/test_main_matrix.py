"""The two new queues complete the two-agent, two-model main study."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import unittest

from memorybenchmark.experiments.campaign import dispatch_candidates, plan_study
from memorybenchmark.experiments.repository import PairRepository
from memorybenchmark.prototypes.station_pilot import TASK_ONLY_PROMPT_PROTOCOL


ROOT = Path(__file__).resolve().parents[1]


def policy(name):
    return json.loads((ROOT / "config" / f"authorized-{name}.json").read_bytes())


HERMES = policy("main-hermes-luna56-retain")
GA = policy("main-ga11-luna56-retain")
HERMES_6 = policy("unified-flexibility-luna6-task-only-retain")
GA_6 = policy("unified-flexibility-ga-review11-luna6-retain")


class MainMatrixTests(unittest.TestCase):
    def test_same_twelve_maps_and_task_protocol_for_all_four_cells(self):
        reference = plan_study(ROOT, HERMES_6)[0]
        sizes = Counter(m["tasks_per_condition"] for m in reference["maps"].values())
        self.assertEqual(sizes, {12: 3, 24: 3, 36: 3, 48: 3})
        for name, spec in reference["maps"].items():
            data = (ROOT / "memorybenchmark/data" / spec["design_file"]).read_bytes()
            self.assertEqual(sha256(data).hexdigest(), spec["design_sha256"])
            self.assertEqual(spec["design_id"], name + "-unified-1.2")
            self.assertEqual(len(json.loads(data)["tasks"]), spec["tasks_per_condition"])
        for new, old, agent in ((HERMES, HERMES_6, "hermes"), (GA, GA_6, "ga")):
            self.assertEqual(new["baseline_sha256"], old["baseline_sha256"])
            for auth, model in ((old, "gpt-6-luna"), (new, "gpt-5.6-luna")):
                study, requests, _ = plan_study(ROOT, auth)
                self.assertEqual(auth["prompt_protocol"], TASK_ONLY_PROMPT_PROTOCOL)
                self.assertEqual(len(requests), 12)
                self.assertEqual(
                    study,
                    dict(
                        reference,
                        agent=agent,
                        movement_mode="route",
                        conditions=["retain"],
                        context_tokens={model: 272000},
                    ),
                )
        self.assertEqual(GA["task_review_policy"], "ga-task-review-11")
        self.assertEqual(GA["native_archive_sha256"], GA_6["native_archive_sha256"])
        self.assertTrue(GA["observe_memory_reads"])

    def test_one_historical_56_arm_and_eight_combined_slots(self):
        prior = policy("capulin-task-only-retain")
        _, prior_requests, _ = plan_study(ROOT, prior)
        _, _, reused = plan_study(ROOT, HERMES)
        self.assertEqual(reused.keys(), prior_requests.keys())
        for key, row in reused.items():
            self.assertEqual(
                row["pair_id"], PairRepository.pair_id(prior_requests[key]["request_id"])
            )
            self.assertEqual(row["prompt_protocol"], prior["prompt_protocol"])
            (arm,) = row["arms"]
            self.assertEqual((arm["condition"], arm["phase"]), ("retain", "sealed"))
            self.assertEqual(arm["completed"], 12)
        identities = set()
        for auth in (HERMES, GA, HERMES_6, GA_6):
            _, requests, sealed = plan_study(ROOT, auth)
            for key, request in requests.items():
                identities.add(
                    sealed[key]["pair_id"]
                    if key in sealed
                    else PairRepository.pair_id(request["request_id"])
                )
        self.assertEqual(len(identities), 48)
        rows = [{"gateway": "openai-subscription", "phase": "pending"}] * 12
        for auth in (HERMES, GA):
            limit = auth["parallel_pairs_per_gateway"]
            self.assertEqual(len(dispatch_candidates(rows, limit)), 4)
            active = [dict(rows[0], phase="active")] * 4
            self.assertFalse(dispatch_candidates(active + rows, limit))
        self.assertEqual(HERMES["remaining_pairs"] + GA["remaining_pairs"], 23)
        self.assertEqual(
            HERMES["remaining_task_outcomes"] + GA["remaining_task_outcomes"], 708
        )
