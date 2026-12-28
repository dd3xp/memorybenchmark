"""Exercise the trajectory measures with deterministic game events."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from memorybenchmark.prototypes import station_interfaces as interfaces
from memorybenchmark.prototypes.composition_lab import plans
from memorybenchmark.prototypes.station_capability import (
    StationGame,
    load_design,
    map_world,
)
from memorybenchmark.prototypes.station_routes import walk
from memorybenchmark.prototypes.trajectory_scores import (
    SCORING_PROTOCOL,
    project_stream,
    score_pair,
)
from scripts.check_station_capability import trace_graph
from scripts.score_retained_trajectories import archive_stream, score
from scripts.score_trajectory_pair import MANIFEST, score_archives


DATA = Path(__file__).resolve().parents[1] / "memorybenchmark" / "data"


def commission(game, task, *actions):
    game.start_task(task)
    for location, verb in actions:
        if location is not None:
            walk(game, location)
        game.step({"type": verb})
    return task, trace_graph(game)


def seal_fixture(path, design, world, condition, graphs):
    sessions = []
    outcomes = []
    members = {}
    for index, (task, graph) in enumerate(graphs, 1):
        name = f"{index:02}-{task}-{condition}"
        members[f"run/sessions/{name}/graph.json"] = graph
        success = any(
            event["feedback"]["kind"] == "submitted" for event in graph["node_events"]
        )
        sessions.append(
            {
                "name": name,
                "task_id": task,
                "success": success,
                "infrastructure_ok": True,
                "distance": graph["distance"],
            }
        )
        outcomes.append({"task_id": task, "success": success})
    members["run/pilot.json"] = {
        "status": "completed",
        "experiment_mode": "independent",
        "memory_condition": condition,
        "model_alias": "fixture",
        "experiment_id": condition,
        "design_id": design["design_id"],
        "world": world,
        "tasks": [task for task, _ in graphs],
        "sessions": sessions,
    }
    members["run/design.json"] = design
    members["provenance/audit-result.json"] = {
        "status": "completed_and_audited",
        "condition": condition,
        "experiment_id": condition,
        "tasks": len(outcomes),
        "successes": sum(outcome["success"] for outcome in outcomes),
        "rows": outcomes,
    }
    members["provenance/job.json"] = {"map": "capulin-easy", "context_tokens": 250_000}
    manifest = {}
    with ZipFile(path, "w") as archive:
        for name, contents in members.items():
            body = json.dumps(contents).encode("utf-8")
            archive.writestr(name, body)
            manifest[name] = {"bytes": len(body), "sha256": sha256(body).hexdigest()}
        archive.writestr(MANIFEST, json.dumps(manifest))


class TrajectoryScoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.design = load_design(DATA / "capulin_easy16.json")
        cls.world = map_world(cls.design)

    def game(self):
        return StationGame(self.world, self.design)

    def score(self, retain, clear):
        return score_pair(
            self.design,
            project_stream(self.design, self.world, retain),
            project_stream(self.design, self.world, clear),
        )

    def test_retained_archive_scores_three_dimensions_with_only_game_evidence(self):
        game = self.game()
        earlier = commission(
            game,
            "T3",
            ("Q", "survey"),
            ("H2", "process"),
            ("R", "survey"),
            ("D2", "process"),
            ("E1", "process"),
            ("C", "submit"),
        )
        later = commission(
            game,
            "T9",
            ("S", "survey"),
            ("E2", "process"),
            ("U", "survey"),
            ("F2", "process"),
            ("C", "submit"),
        )
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "retain.zip"
            seal_fixture(path, self.design, self.world, "retain", [earlier, later])
            report = score(archive_stream(path))

        self.assertNotIn("successes", report)
        self.assertNotIn("successes", report["provenance"])
        self.assertEqual(report["d1"]["completed_phases"], 1)
        self.assertEqual(report["d2"]["reused_operations"], 1)
        self.assertEqual(report["d3"]["both_reached_legal_progress"], 1)
        self.assertNotIn("d4", report)

    def test_d1_uses_the_best_legal_route_and_counts_extra_stops(self):
        streams = {}
        for side in ("retain", "clear"):
            game = self.game()
            earlier = commission(
                game,
                "T3",
                ("Q", "survey"),
                ("H2", "process"),
                ("R", "survey"),
                ("E1", "process"),
                ("C", "submit"),
            )
            # E1 is closer to the new collection site, but E2 minimizes the whole leg.
            stops = (
                [("E2", "process")]
                if side == "retain"
                else [("D2", "process"), ("E1", "process")]
            )
            later = commission(
                game,
                "T9",
                ("S", "survey"),
                *stops,
                ("U", "survey"),
                ("F2", "process"),
                ("C", "submit"),
            )
            streams[side] = [earlier, later]
        result = self.score(**streams)
        phase = result["paired_phases"][2]
        self.assertEqual(phase["retain"]["shortest"], 15)
        self.assertEqual(phase["clear"]["shortest"], 15)
        self.assertEqual(phase["clear"]["actual"], 20)
        new_target = result["d1"]["first_use_at_target"]
        self.assertEqual(new_target["excess_distance"]["pairs_with_distance"], 1)
        self.assertEqual(new_target["excess_distance"]["saved"], 5)
        self.assertEqual(result["normalized_scores"]["d1"], 100.0)
        self.assertEqual(
            result["d1"]["first_new_composition"]["route_completion"]["pairs"], 0
        )
        components = new_target["distance_components"]
        self.assertEqual(components["chosen_stations"]["clear"], 1)
        self.assertEqual(components["extra_stops"]["clear"], 4)
        self.assertEqual(components["walking_between_stops"]["clear"], 0)
        tied = self.score(streams["clear"], streams["clear"])
        self.assertEqual(tied["normalized_scores"]["d1"], 0.0)

    def test_first_new_composition_requires_prior_component_success(self):
        design = load_design(
            DATA / "candidates" / "orcia_binding36_staged_composition.json"
        )
        world_id = map_world(design)
        world = interfaces.world(design)
        types = design["public"]["station_types"]
        game = StationGame(world_id, design)
        graphs = []
        for task_id, task in design["tasks"].items():
            actions = []
            for stage in task["stages"]:
                actions.append((stage["target"], "survey"))
                for operator in plans(world, interfaces.item(stage))[0]:
                    actions.append((types[operator]["stations"][0], "process"))
            graphs.append(
                commission(game, task_id, *actions, (task["submit_at"], "submit"))
            )
            if task_id == "T21":
                break
        rows = project_stream(design, world_id, graphs)
        new = [row for row in rows if row["first_new_composition"]]
        self.assertEqual(
            [(row["task"], row["stage"]) for row in new], [("T21", 1), ("T21", 2)]
        )
        self.assertTrue(
            all(
                len(chain) == 2
                for row in new
                for chain in row["earlier_successful_chains"]
            )
        )
        self.assertTrue(
            all(
                event["task"] != "T21"
                for row in new
                for chain in row["earlier_successful_chains"]
                for event in chain
            )
        )
        unknown = project_stream(design, world_id, graphs[-1:])
        self.assertTrue(all(not row["first_new_composition"] for row in unknown))

    def test_unreached_stage_stays_in_all_denominators(self):
        retain_game, clear_game = self.game(), self.game()
        retain = [
            commission(
                retain_game,
                "T1",
                ("S", "survey"),
                ("D2", "process"),
                ("C1", "process"),
                (None, "abandon"),
            ),
            commission(retain_game, "T7", (None, "abandon")),
        ]
        clear = [
            commission(
                clear_game, "T1", ("S", "survey"), ("C1", "process"), (None, "abandon")
            ),
            commission(
                clear_game,
                "T7",
                ("S", "survey"),
                ("C1", "process"),
                ("U", "survey"),
                ("B2", "process"),
                ("C", "submit"),
            ),
        ]
        with TemporaryDirectory() as folder:
            retain_path, clear_path = (
                Path(folder) / side for side in ("retain.zip", "clear.zip")
            )
            seal_fixture(retain_path, self.design, self.world, "retain", retain)
            seal_fixture(clear_path, self.design, self.world, "clear", clear)
            result = score_archives(retain_path, clear_path)
        self.assertEqual(result["protocol"], SCORING_PROTOCOL)
        self.assertEqual(result["design"], self.design["design_id"])
        self.assertEqual(result["planned_phases"], 4)
        for outcome in (
            result["d1"]["product_completion"],
            result["d2"]["direct_reuse"],
        ):
            self.assertEqual(outcome["pairs"], 1)
            self.assertEqual(outcome["retain"]["count"], 0)
            self.assertEqual(outcome["clear"]["count"], 1)
        self.assertEqual(result["d1"]["excess_distance"]["pairs_with_distance"], 0)
        self.assertIsNone(result["d1"]["excess_distance"]["saved"])
        self.assertIsNone(result["paired_phases"][2]["retain"]["start_event"])
        self.assertEqual(result["normalized_scores"], {"d1": None, "d2": None})
        self.assertNotIn("d3", result)
        self.assertEqual(result["d2"]["direct_reuse"]["retain_minus_clear_pp"], -100.0)

    def test_feedback_received_again_in_the_commission_blocks_direct_reuse(self):
        streams = {}
        for side in ("retain", "clear"):
            game = self.game()
            history = commission(
                game, "T2", ("X", "survey"), ("B1", "process"), (None, "abandon")
            )
            redisclosure = [("B1", "process")] if side == "retain" else []
            later = commission(
                game,
                "T7",
                ("S", "survey"),
                *redisclosure,
                ("C1", "process"),
                ("U", "survey"),
                ("B2", "process"),
                ("C", "submit"),
            )
            streams[side] = [history, later]
        result = self.score(**streams)
        self.assertEqual(result["d2"]["direct_reuse"]["pairs"], 1)
        self.assertEqual(result["d2"]["direct_reuse"]["retain"]["count"], 0)
        self.assertEqual(result["d2"]["direct_reuse"]["clear"]["count"], 1)
        row = result["paired_phases"][-1]["retain"]
        self.assertTrue(row["product_complete"])
        self.assertTrue(row["matching_feedback_before_successful_operations"])

    def test_extra_processing_blocks_direct_reuse_at_the_same_distance(self):
        streams = {}
        for side in ("retain", "clear"):
            game = self.game()
            prior_stop = [("B1", "process")] if side == "retain" else []
            later_stop = [("B1", "process")] if side == "clear" else []
            streams[side] = [
                commission(
                    game,
                    "T3",
                    ("Q", "survey"),
                    *prior_stop,
                    ("H2", "process"),
                    ("R", "survey"),
                    ("E1", "process"),
                    ("C", "submit"),
                ),
                commission(
                    game,
                    "T13",
                    ("Y", "survey"),
                    ("F1", "process"),
                    ("Q", "survey"),
                    *later_stop,
                    ("H2", "process"),
                    ("C", "submit"),
                ),
            ]
        result = self.score(**streams)
        phase = result["paired_phases"][-1]
        self.assertEqual(phase["retain"]["extra_distance"], 1)
        self.assertEqual(phase["clear"]["extra_distance"], 1)
        self.assertTrue(phase["retain"]["direct_reuse"])
        self.assertFalse(phase["clear"]["direct_reuse"])
        self.assertTrue(phase["clear"]["product_complete"])

    def test_typed_goal_rejects_product_with_wrong_seal(self):
        design = load_design(
            DATA / "calibration" / "scandinavia_lunatic_capacity_spacing30.json"
        )
        world = interfaces.world(design)
        world_id = map_world(design)
        stages = design["tasks"]["T13"]["stages"]
        types = design["public"]["station_types"]

        first = ("W", "J")
        wrong_actions = [
            (stages[0]["target"], "survey"),
            *[(types[operator]["stations"][0], "process") for operator in first],
            (None, "abandon"),
        ]
        wrong = commission(StationGame(world_id, design), "T13", *wrong_actions)
        valid_actions = []
        for stage in stages:
            valid_actions.append((stage["target"], "survey"))
            for operator in plans(world, interfaces.item(stage))[0]:
                valid_actions.append((types[operator]["stations"][0], "process"))
        valid_actions.append((design["tasks"]["T13"]["submit_at"], "submit"))
        valid = commission(StationGame(world_id, design), "T13", *valid_actions)

        retain = project_stream(design, world_id, [wrong])
        clear = project_stream(design, world_id, [valid])
        self.assertEqual(retain[0]["attempts"][-1]["result"], "processed")
        self.assertIsNone(retain[0]["attempts"][-1]["rule"])
        self.assertFalse(retain[0]["product_complete"])
        self.assertIsNone(retain[1]["start_event"])
        self.assertTrue(all(row["route_complete"] for row in clear))
        score = score_pair(design, retain, clear)
        self.assertEqual(score["all_phase_products"]["pairs"], 2)
        self.assertEqual(score["all_phase_products"]["retain"]["count"], 0)
        self.assertEqual(score["all_phase_products"]["clear"]["count"], 2)
