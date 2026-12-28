"""The intervention changes station rules without scoring another campaign."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memorybenchmark.experiments.campaign import (
    dispatch_candidates,
    plan_study,
    priority_slots,
    read,
)
from memorybenchmark.experiments.counterfactual import (
    compare,
    decisions,
    publish_comparison,
)
from memorybenchmark.experiments.repository import PairRepository
from memorybenchmark.prototypes.station_composition import requirements
from scripts.check_counterfactual_world import check, ORIGINAL, VARIANT, ROOT


AUTH = read(ROOT / "config/authorized-capulin-counterfactual-retain.json")


def perfect(design):
    rows = []
    for task, spec in design["tasks"].items():
        ops = []
        for i, stage in enumerate(spec["stages"]):
            for op in requirements(stage):
                material = stage["required_kind"]
                station = next(
                    t
                    for t, info in design["private_station_capabilities"].items()
                    if material in info[op]
                )
                ops.append(
                    dict(
                        stage_index=i,
                        material=material,
                        operation=op,
                        first_processing_correct=True,
                        prior_matching_feedback=False,
                        process_attempts=1,
                        attempt_evidence=[
                            dict(station_type=station, prior_task_feedback=None)
                        ],
                    )
                )
        rows.append(dict(task_id=task, condition="retain", processing_operations=ops))
    return rows


class CounterfactualTests(unittest.TestCase):
    def test_independent_repeat_keeps_the_same_b_world_and_distinct_identity(self):
        repeat = read(ROOT / "config/authorized-capulin-counterfactual-repeat-retain.json")
        prior, before, _ = plan_study(ROOT, AUTH)
        study, requests, reused = plan_study(ROOT, repeat)
        self.assertEqual(study, prior)
        self.assertEqual(requests.keys(), before.keys())
        self.assertEqual(reused, {})
        for field in ("baseline_sha256", "prompt_protocol", "external_reference"):
            self.assertEqual(repeat[field], AUTH[field])
        key = ("gpt-6-luna", "capulin-easy")
        first = PairRepository.pair_id(before[key]["request_id"])
        second = PairRepository.pair_id(requests[key]["request_id"])
        self.assertEqual(first, repeat["replication_of"]["pair_id"])
        self.assertNotIn(second, {first, AUTH["external_reference"]["pair_id"]})

    def test_geometry_instructions_and_budgets_match(self):
        result = check()
        study, requests, old = plan_study(ROOT, AUTH)
        self.assertEqual(set(requests), {("gpt-6-luna", "capulin-easy")})
        self.assertEqual(old, {})
        self.assertEqual(study["conditions"], ["retain"])
        self.assertEqual(
            study["maps"]["capulin-easy"]["design_sha256"], result["design_b_sha256"]
        )
        self.assertEqual(
            AUTH["external_reference"]["design_sha256"], result["design_a_sha256"]
        )
        self.assertEqual(result["commissions_checked"], 12)
        self.assertEqual(result["reference_costs"]["max_absolute_change"], 4)
        self.assertEqual(
            result["matched_first_decision_tasks"], [f"T{i}" for i in range(5, 13)]
        )
        self.assertEqual(result["repeats"], 24)

    def test_a_type_and_unreached_first_choices_stay_in_denominator(self):
        a, b = read(ORIGINAL), read(VARIANT)
        left, right = perfect(a), perfect(b)
        self.assertEqual(
            compare(decisions(a, left), decisions(b, right))["all_repeats"][
                "both_correct"
            ]["correct"],
            24,
        )
        op = right[4]["processing_operations"][0]
        op["attempt_evidence"].insert(
            0, left[4]["processing_operations"][0]["attempt_evidence"][0]
        )
        op.update(process_attempts=2, first_processing_correct=False)
        right[5]["processing_operations"][0].update(
            attempt_evidence=[], process_attempts=0, first_processing_correct=False
        )
        result = compare(decisions(a, left), decisions(b, right))
        self.assertEqual(
            result["first_in_commission"]["b_choice_classes"],
            {"a": 1, "b": 6, "unreached": 1},
        )
        self.assertEqual(result["first_in_commission"]["b"]["rate"], 6 / 8)
        self.assertEqual(result["all_repeats"]["both_correct"]["rate"], 22 / 24)
        self.assertIsNone(
            result["both_previously_successful_first_in_commission"]["b"]["rate"]
        )
        with self.assertRaises(ValueError):
            compare(decisions(a, left), decisions(a, left))
        with self.assertRaises(ValueError):
            compare(decisions(a, left), decisions(b, right[:-1]))

    def test_publish_once_only_for_sealed_registered_worlds(self):
        with TemporaryDirectory() as tmp:
            repo = PairRepository(Path(tmp))
            ref = AUTH["external_reference"]
            target = Path(tmp) / "comparison.json"
            b = {
                "pair_id": "b" * 32,
                "arms": [{"archive_sha256": "f" * 64}],
                "phase": "prepared",
            }
            publish_comparison(ROOT, repo, ref, [b], target)
            self.assertFalse(target.exists())
            b["phase"] = "sealed"
            for pid, digest, design in [
                (ref["pair_id"], ref["archive_sha256"], ORIGINAL),
                (b["pair_id"], b["arms"][0]["archive_sha256"], VARIANT),
            ]:
                root = repo.pair_directory(pid) / "retain"
                root.mkdir(parents=True)
                job = dict(
                    pair_id=pid,
                    condition="retain",
                    design_file=design.relative_to(
                        ROOT / "memorybenchmark/data"
                    ).as_posix(),
                )
                (root / "job.json").write_text(json.dumps(job))
                (root / "result.json").write_text(
                    json.dumps(
                        {"archive": {"contents_verified": True, "sha256": digest}}
                    )
                )
                (root / "audit-result.json").write_text(
                    json.dumps({"rows": perfect(read(design))})
                )
            with self.assertRaisesRegex(ValueError, "identity"):
                publish_comparison(
                    ROOT, repo, dict(ref, archive_sha256="0" * 64), [b], target
                )
            publish_comparison(ROOT, repo, ref, [b], target)
            self.assertEqual(
                read(target)["first_in_commission"]["both_correct"]["correct"], 8
            )
            self.assertEqual(len(read(target)["decisions"]), 24)
            original = target.read_bytes()
            publish_comparison(
                ROOT, repo, dict(ref, archive_sha256="0" * 64), [b], target
            )
            self.assertEqual(original, target.read_bytes())

    def test_preserve_priority_even_when_earlier_picks_are_pending(self):
        prior = read(ROOT / "config" / AUTH["priority_authorization"]["name"])
        study, requests, reused = plan_study(ROOT, prior)
        registry = read(ROOT / "config/model-gateways.json")
        gateway = registry["models"]["gpt-6-luna"]["gateway"]
        rows = []
        for key, request in requests.items():
            ident = (
                reused[key]["pair_id"]
                if key in reused
                else PairRepository.pair_id(request["request_id"])
            )
            rows.append(
                dict(
                    model=key[0],
                    map=key[1],
                    gateway=gateway,
                    pair_id=ident,
                    phase="existing_sealed" if key in reused else "pending",
                )
            )
        with TemporaryDirectory() as tmp:
            control = Path(tmp) / AUTH["id"]
            preceding = Path(tmp) / prior["id"]
            preceding.mkdir()
            report = dict(
                rows=rows, parallel_pairs_per_gateway=4, conditions=study["conditions"]
            )
            next_row = dict(phase="prepared", gateway=gateway)

            def candidates():
                (preceding / "queue-status.json").write_text(json.dumps(report))
                slots = priority_slots(ROOT, control, AUTH, registry)
                return dispatch_candidates([next_row], 4, reserved=slots)

            self.assertEqual(candidates(), [])
            for row in rows[1:-3]:
                row["phase"] = "sealed"
            rows[-1]["phase"] = "active"
            self.assertEqual(candidates(), [next_row])
            rows[-4]["phase"] = "needs_attention"
            self.assertEqual(candidates(), [])
            rows[-4]["phase"] = "sealed"
            (preceding / "gateway-holds.json").write_text(json.dumps({gateway: True}))
            self.assertEqual(candidates(), [])
            rows.pop()
            with self.assertRaises(ValueError):
                candidates()
