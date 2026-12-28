"""The first decision about a known station type earns the distance-ranked credit."""

from pathlib import Path
from unittest import TestCase

from memorybenchmark.prototypes import station_composition as composition
from memorybenchmark.prototypes.station_capability import (
    StationGame,
    load_design,
    map_world,
)
from memorybenchmark.prototypes.station_knowledge import supports
from memorybenchmark.prototypes.station_routes import (
    known_world_route,
    shortest_route,
    walk,
)
from memorybenchmark.prototypes.trace_memory_metrics import analyze_retained
from scripts.check_station_capability import trace_graph


class StationFlexibilityTest(TestCase):
    def test_flexibility_scores_first_processing_at_a_ranked_same_type_station(self):
        design = load_design(
            Path(__file__).parents[1]
            / "memorybenchmark/data/unified-flexibility/capulin-easy.json"
        )
        world = map_world(design)
        fixture = design["private_worlds"][world]
        material = "lithology"
        first, later = [
            (task, index, stage["target"])
            for task, spec in design["tasks"].items()
            for index, stage in enumerate(spec["stages"])
            if stage["required_kind"] == material
            and composition.requirements(stage) == ["catalogue"]
        ]
        candidates = [
            sites["stations"]
            for sites in design["public"]["station_types"].values()
            if supports(fixture[sites["stations"][0]], material, "catalogue")
        ]
        ranked = next(
            options
            for options in (
                sorted(
                    (shortest_route(design, later[2], stop)[1], stop)
                    for stop in same_type
                )
                for same_type in candidates
            )
            if len({distance for distance, _ in options}) == 3
        )
        (best_distance, best), (middle_distance, middle), (old_distance, old) = ranked
        wrong = next(
            stop
            for stop, capability in fixture.items()
            if not supports(capability, material, "catalogue")
        )

        def graph(occurrence, choice, retry=False):
            task, index, _ = occurrence
            game = StationGame(world, design)
            game.start_task(task)
            chains = known_world_route(design, task, fixture)["station_chains"]
            for stage_index, (stage, chain) in enumerate(
                zip(game.task["stages"], chains, strict=True)
            ):
                walk(game, stage["target"])
                game.step({"type": "survey"})
                if stage_index == index:
                    chain = [wrong, choice] if retry else [choice]
                for stop in chain:
                    walk(game, stop)
                    game.step({"type": "process"})
            walk(game, game.task["submit_at"])
            game.step({"type": "submit"})
            assert game.state.success
            return task, trace_graph(game)

        original = graph(first, old)
        for choice, retry, expected in (
            (best, False, 100),
            (
                middle,
                False,
                100 * (old_distance - middle_distance) / (old_distance - best_distance),
            ),
            (old, False, 0),
            (best, True, None),
        ):
            summary = analyze_retained(
                design, world, [original, graph(later, choice, retry)]
            )["d4"]
            case = next(
                row for row in summary["one_way"]["rows"] if row["material"] == material
            )
            assert case["reference"]["station"] == old
            assert case["from_location"] == later[2]
            self.assertAlmostEqual(case["score"], expected)
            if retry:
                assert case["status"] == "first_choice_wrong_or_missing"
            route = next(row for row in summary["rows"] if row["material"] == material)
            task, stage, origin = later
            spec = design["tasks"][task]
            dest = spec["stages"][1]["target"] if stage == 0 else spec["submit_at"]
            costs = {
                stop: shortest_route(design, origin, stop)[1]
                + shortest_route(design, stop, dest)[1]
                for _, stop in ranked
            }
            saving = costs[old] - min(costs.values())
            assert route["available_saving"] == saving
            if saving == 0:
                assert route["score"] is None
            elif retry:
                assert route["status"] == "first_choice_wrong"
                assert route["score"] is None
            else:
                self.assertAlmostEqual(
                    route["score"], 100 * max(0, costs[old] - costs[choice]) / saving
                )
