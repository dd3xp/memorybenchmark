from pathlib import Path
import unittest

from memorybenchmark.agent_bridge import GameTool
from memorybenchmark.prototypes import station_composition as composition
from memorybenchmark.prototypes.station_capability import (
    StationGame,
    load_design,
    map_world,
)
from memorybenchmark.prototypes.station_knowledge import (
    evidence_support,
    historical_status,
    supports,
)
from memorybenchmark.prototypes.station_pilot import access_guide, movement_tool
from memorybenchmark.prototypes.station_routes import known_world_route, shortest_route
from memorybenchmark.prototypes.station_session import StationSession
from memorybenchmark.prototypes.trajectory_scores import project_stream
from scripts.check_station_capability import trace_graph


class UnifiedOutcomeFeedbackTests(unittest.TestCase):
    def test_exact_outcomes_and_evidence_before_each_attempt(self):
        path = (
            Path(__file__).parents[1]
            / "memorybenchmark/data/unified-outcome/capulin-easy.json"
        )
        design = load_design(path)
        world_id = map_world(design)
        world = design["private_worlds"][world_id]
        game = StationGame(world_id, design)
        self.assertNotIn(
            "反馈都会说明本站处理类型", access_guide("hermes", "native", design)
        )
        definition = movement_tool("route", design)
        self.assertNotIn("成功或失败均反馈本站处理类型", definition["description"])

        material = "lithology"
        op = "catalogue"
        stations = design["public"]["station_types"].values()
        failed = next(
            row["stations"]
            for row in stations
            if not supports(world[row["stations"][0]], material, op)
        )
        passed = next(
            row["stations"]
            for row in stations
            if supports(world[row["stations"][0]], material, op)
        )

        def commission(task_id, wrong, right):
            session = StationSession(game, task_id, feedback_mode="compact")
            tool = GameTool(session.dispatch, definition=definition)
            task = design["tasks"][task_id]
            plan = known_world_route(design, task_id, world)

            def walk_to(target):
                route, _ = shortest_route(design, game.state.position, target)
                if len(route) > 1:
                    batch = tool({"action": "move", "path": route[1:]})
                    for response in batch["responses"]:
                        self.assertEqual(response["feedback"]["kind"], "arrived")

            for stage, chain in zip(
                task["stages"], plan["station_chains"], strict=True
            ):
                walk_to(stage["target"])
                self.assertEqual(
                    tool({"action": "survey"})["feedback"]["kind"], "surveyed"
                )
                if stage["required_kind"] == material and composition.requirements(
                    stage
                ) == [op]:
                    for station in wrong:
                        walk_to(station)
                        response = tool({"action": "process"})
                        self.assertEqual(response["feedback"]["result"], "unsupported")
                        self.assertEqual(
                            response["feedback"]["required_kind"], material
                        )
                        self.assertNotIn("capability", response["feedback"])
                        self.assertEqual(
                            response["observation"]["material_state"], "raw"
                        )
                        self.assertTrue(response["observation"]["raw"])
                        self.assertNotIn(
                            "支持",
                            response["text"]
                            .split("本次反馈：")[-1]
                            .splitlines()[0]
                            .replace("不支持", ""),
                        )
                    chain = [right]
                for station in chain:
                    walk_to(station)
                    receipt = tool({"action": "process"})["feedback"]
                    self.assertEqual(receipt["kind"], "processing_outcome")
                    self.assertEqual(receipt["result"], "processed")
                    self.assertNotIn("capability", receipt)
            walk_to(task["submit_at"])
            self.assertTrue(tool({"action": "submit"})["observation"]["success"])
            metrics = composition.analyze(design, game.events, game.task_run_id)
            attempts = next(
                row["attempt_evidence"]
                for row in metrics["processing_operations"]
                if row["material"] == material and row["operation"] == op
            )
            return attempts, trace_graph(game)

        first, graph1 = commission("T1", [failed[0]], passed[0])
        self.assertIsNone(first[0]["prior_task_feedback"])
        self.assertIsNone(first[0]["current_task_feedback"])
        second, graph5 = commission("T5", [failed[1], failed[1]], passed[1])
        self.assertEqual(
            second[0]["prior_task_feedback"]["event_id"], first[0]["event_id"]
        )
        self.assertIsNone(second[0]["current_task_feedback"])
        self.assertEqual(
            second[1]["current_task_feedback"]["event_id"], second[0]["event_id"]
        )
        self.assertEqual(
            second[-1]["prior_task_feedback"]["event_id"], first[-1]["event_id"]
        )
        evidence = evidence_support(design, [game.events[first[0]["event_id"]]])
        self.assertEqual(
            historical_status(design, evidence, failed[1], material, op),
            "known_nonmatch",
        )
        other = next(kind for kind in design["public"]["kinds"] if kind != material)
        self.assertEqual(
            historical_status(design, evidence, failed[1], other, op), "unresolved"
        )
        projected = project_stream(design, world_id, [("T1", graph1), ("T5", graph5)])
        self.assertTrue(
            any(
                row["earlier_matching_feedback"]
                for row in projected
                if row["task"] == "T5"
            )
        )
