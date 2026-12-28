"""Contracts for removing regional constraints and reusing specific outcomes."""

from collections import Counter
import json
from pathlib import Path
import unittest

from memorybenchmark.map_catalog import station_design
from memorybenchmark.prototypes.composition_lab import plans
from memorybenchmark.prototypes.station_capability import (
    StationGame,
    load_design,
    map_world,
)
from memorybenchmark.prototypes.station_interfaces import item, world
from memorybenchmark.prototypes.station_routes import walk
from memorybenchmark.prototypes.station_session import StationSession
from scripts.build_hard_calibration import validate
from scripts.build_lunatic_recall import DATA, assess_recall, goal_switch_full, pilot


class LunaticRecallTests(unittest.TestCase):
    def test_all_candidate_maps_keep_geography_and_drop_processing_zones(self):
        for theme in ("scandinavia", "mongolia", "andes"):
            with self.subTest(theme=theme):
                path = station_design(f"{theme}-lunatic", historical=True)
                current = load_design(path)
                previous = load_design(DATA / f"{theme}_lunatic64.json")
                public = current["public"]
                old = previous["public"]
                for key in ("edges", "ferry_edges", "view_box", "kinds"):
                    self.assertEqual(public[key], old[key])
                self.assertEqual(public["locations"].keys(), old["locations"].keys())
                self.assertNotIn("processing_regions", public)
                for key, place in public["locations"].items():
                    self.assertNotIn("region_category", place)
                    self.assertEqual(
                        (place["x"], place["y"]),
                        (old["locations"][key]["x"], old["locations"][key]["y"]),
                    )
                for task in current["tasks"].values():
                    self.assertNotIn("required_region", task)
                    self.assertNotIn("required_region", task["stages"][0])
                    self.assertNotIn("required_region", task["stages"][1])
                self.assertEqual(len(current["tasks"]), 64)

    def test_same_goal_wrong_material_path_succeeds_locally_but_cannot_advance(self):
        design = load_design(station_design("scandinavia-lunatic", historical=True))
        game = StationGame(map_world(design), design)
        session = StationSession(game, "T33", feedback_mode="compact")
        visible = json.dumps(session.initial, ensure_ascii=False)
        self.assertIn("交付目标", visible)
        self.assertNotIn("private_interfaces", visible)
        first, second = game.task["stages"]
        self.assertEqual(first["goal"], second["goal"])

        def process_path(path):
            walk(game, first["target"])
            game.step({"type": "survey"})
            for station_type in path:
                walk(
                    game, design["public"]["station_types"][station_type]["stations"][0]
                )
                feedback = game.step({"type": "process"})["feedback"]
                self.assertEqual(feedback["result"], "processed")
                self.assertNotIn("capability", feedback)
            return feedback

        engine = world(design)
        wrong = process_path(plans(engine, item(second))[0])
        self.assertNotEqual(wrong["output_format"], first["goal"])
        self.assertEqual(game.state.stage, 0)
        right = process_path(plans(engine, item(first))[0])
        self.assertEqual(right["output_format"], first["goal"])
        self.assertEqual(game.state.stage, 1)
        self.assertFalse(game.state.raw)
        self.assertIsNone(game.state.material_state)

    def test_published_pilot_preserves_identical_full_map_rules_and_real_prerequisites(
        self,
    ):
        full = json.loads(station_design("scandinavia-lunatic", historical=True).read_bytes())
        selected = pilot(full)
        deployed = DATA / "calibration/scandinavia_lunatic_recall12.json"
        self.assertEqual(selected, json.loads(deployed.read_bytes()))
        self.assertEqual(selected["private_interfaces"], full["private_interfaces"])
        self.assertEqual(selected["evaluation"]["allocation"]["combined_stages"], 8)
        self.assertGreater(
            selected["evaluation"]["allocation"]["shortest_prior_experience_gap_tasks"],
            1,
        )

    def test_goal_switch_adds_both_standards_as_ordinary_then_combined_experience(self):
        full = json.loads(station_design("scandinavia-lunatic", historical=True).read_bytes())
        previous = pilot(full)
        candidate = pilot(full, goal_switch=True)
        deployed = DATA / "calibration/scandinavia_lunatic_goal_switch18.json"
        self.assertEqual(candidate, json.loads(deployed.read_bytes()))
        self.assertEqual(
            candidate["private_interfaces"], previous["private_interfaces"]
        )
        self.assertEqual(
            candidate["public"],
            {**previous["public"], "version": candidate["design_id"]},
        )
        source_tasks = candidate["provenance"]["pilot_from_tasks"]
        self.assertEqual(
            [
                task_id
                for task_id in source_tasks
                if task_id in previous["provenance"]["pilot_from_tasks"]
            ],
            previous["provenance"]["pilot_from_tasks"],
        )
        proof = validate(candidate)
        self.assertEqual(proof["successes"], len(candidate["tasks"]))
        self.assertTrue(proof["actual_prior_feedback_for_every_combined_operation"])
        self.assertLess(proof["maximum_reference_actions"], 352)

    def test_expanded_pilot_uses_the_older_of_two_available_goals(self):
        full = json.loads(station_design("scandinavia-lunatic", historical=True).read_bytes())
        previous = pilot(full, goal_switch=True)
        candidate = pilot(full, expanded_goal_switch=True)
        deployed = DATA / "calibration/scandinavia_lunatic_goal_switch24.json"
        self.assertEqual(candidate, json.loads(deployed.read_bytes()))
        self.assertEqual(
            candidate["private_interfaces"], previous["private_interfaces"]
        )
        self.assertEqual(
            candidate["public"],
            {**previous["public"], "version": candidate["design_id"]},
        )
        source_tasks = candidate["provenance"]["pilot_from_tasks"]
        previous_tasks = previous["provenance"]["pilot_from_tasks"]
        self.assertEqual(
            [key for key in source_tasks if key in previous_tasks], previous_tasks
        )
        proof = validate(candidate)
        self.assertEqual(proof["successes"], len(candidate["tasks"]))
        self.assertTrue(proof["actual_prior_feedback_for_every_combined_operation"])
        tasks = candidate["tasks"]
        recent_goal_first = {
            **candidate,
            "tasks": {**tasks, "T17": tasks["T21"], "T21": tasks["T17"]},
        }
        with self.assertRaisesRegex(ValueError, "older goal"):
            assess_recall(recent_goal_first, require_older_goal=True)

    def test_full_goal_switch_preserves_the_pilot_and_repeats_at_new_survey_points(self):
        source = json.loads(station_design("scandinavia-lunatic", historical=True).read_bytes())
        candidate = goal_switch_full(source)
        frozen = DATA / "calibration/scandinavia_lunatic_goal_switch64.json"
        earlier = DATA / "calibration/scandinavia_lunatic_goal_switch24.json"
        prefix = json.loads(earlier.read_bytes())
        self.assertEqual(candidate, json.loads(frozen.read_bytes()))
        self.assertEqual(candidate["private_interfaces"], prefix["private_interfaces"])
        self.assertEqual(
            candidate["public"], {**prefix["public"], "version": candidate["design_id"]}
        )
        self.assertEqual(
            list(candidate["tasks"].items())[:24], list(prefix["tasks"].items())
        )

        targets = {}
        for commission in candidate["tasks"].values():
            for raw_stage in commission["stages"]:
                current = item(raw_stage)
                if current.mode == "combined":
                    targets.setdefault((current.material, current.goal), []).append(
                        raw_stage["target"]
                    )
        self.assertEqual(Counter(map(len, targets.values())), {2: 32})
        self.assertTrue(all(len(set(points)) == 2 for points in targets.values()))

        proof = validate(candidate)
        self.assertEqual(proof["successes"], len(candidate["tasks"]))
        self.assertEqual(proof["required_operations"], 192)
        self.assertTrue(proof["actual_prior_feedback_for_every_combined_operation"])
        self.assertLessEqual(proof["maximum_reference_actions"], 352)


if __name__ == "__main__":
    unittest.main()
