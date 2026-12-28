"""Metamorphic and boundary tests on actual 1.2 state transitions."""

from copy import deepcopy
from unittest import TestCase

from memorybenchmark.prototypes.retained_scores import (
    attach_history,
    correction,
    evaluability,
    material_sensitivity,
    trial_burden,
)
from memorybenchmark.prototypes.station_capability import (
    StationGame,
    load_design,
    map_world,
)
from memorybenchmark.prototypes.station_flexibility import station_credit
from memorybenchmark.prototypes.station_routes import known_world_route
from memorybenchmark.prototypes.trace_memory_metrics import analyze_retained
from memorybenchmark.prototypes.trajectory_state import read_trace
from scripts.check_retained_metrics import MAPS, evaluate, simulate
from scripts.check_station_capability import trace_graph
from scripts.score_retained_trajectories import score


def capulin():
    design = load_design(MAPS / "capulin-easy.json")
    world = map_world(design)
    plans = {
        tid: known_world_route(design, tid, design["private_worlds"][world])
        for tid in design["tasks"]
    }
    return design, world, plans


class RetainedScoresTest(TestCase):
    def test_same_origin_can_reverse_the_best_station_or_hide_the_decision(self):
        # Capulin. The earlier receipts establish type D for catalogue and A
        # for verification. Keep the actual same choice at V in T8 and T10.
        design, world, plans = capulin()
        for tid, i, chain in (
            ("T3", 1, ["A2"]),
            ("T4", 1, ["D2"]),
            ("T5", 0, ["A1"]),
            ("T8", 0, ["D2"]),
            ("T10", 1, ["D2", "A2"]),
            ("T12", 0, ["D2", "A2"]),
        ):
            plans[tid]["station_chains"][i] = chain
        graphs = simulate(design, world, plans, "walk_loop", 1729)
        report = analyze_retained(design, world, graphs)
        rows = {
            r["task"]: r
            for r in report["d4"]["rows"]
            if r["material"] == "erosion_form" and r["operation"] == "catalogue"
        }
        t8, t10, t12 = (rows[tid] for tid in ("T8", "T10", "T12"))
        assert t8["from_location"] == t10["from_location"] == "V"
        assert (
            t8["direct_distances"]
            == t10["direct_distances"]
            == {"D1": 11, "D2": 10, "q2": 9}
        )
        assert t8["remaining_distance_via_station"] == {"D1": 21, "D2": 23, "q2": 24}
        assert t8["score"] == 0
        assert t10["remaining_distance_via_station"] == {"D1": 19, "D2": 13, "q2": 22}
        assert t10["status"] == "reference_already_optimal"
        assert t10["score"] is None
        assert t12["status"] == "ambiguous_continuation"
        assert t12["score"] is None

    def test_synthetic_controls_cover_all_four_measures(self):
        results = evaluate(MAPS / "capulin-easy.json", 1729)["policies"]
        assert results["optimal"]["one_way"] < 100
        assert results["optimal"]["scores"]["d4"] == 100
        assert results["alternate"]["counts"]["d4"] == 0
        assert results["correct"]["counts"]["d3"] == 8
        assert results["relapse_100"]["d3_outcomes"] == {"repeated_error": 24}
        assert results["different_error"]["d3_outcomes"] == {"no_reduction": 24}
        assert results["fixed"]["scores"]["d2"] == 100
        assert results["fixed"]["scores"]["d4"] == 0
        assert results["repeat_prior_rejection"]["d3_outcomes"] == {
            "repeated_error": 8,
            "clean": 8,
        }
        assert results["avoid_prior_rejection"]["d3_outcomes"]["partial"] > 0
        assert results["abandon"]["first_choice"]["denominator"] == 24
        assert results["abandon"]["scores"] == dict(d1=0, d2=0, d3=0, d4=None)
        assert results["abandon"]["d4_outcomes"]["no_attempt"] > 0
        assert results["alternate"]["d4_outcomes"]["correct_other_type"] > 0
        for policy in ("alternate", "abandon", "relapse_100"):
            evidence = results[policy]["evaluability"]["d4"]
            assert evidence["eligible"] > 0
            assert evidence["scored"] == evidence["conditional_coverage"] == 0
            assert results[policy]["scores"]["d4"] is None
        # Comparable but never switching is zero performance with actual evidence.
        fixed = results["fixed"]["evaluability"]["d4"]
        assert fixed["scored"] == fixed["eligible"] > 0
        assert fixed["conditional_coverage"] == 1

    def test_coverage_separates_no_schedule_no_evidence_and_conditioning(self):
        assert evaluability(0, 0, 0, 0)["coverage"] is None
        no_mistakes = evaluability(24, 0, 0, 0)
        assert no_mistakes["coverage"] == 0
        assert no_mistakes["conditional_coverage"] is None
        scarce = evaluability(24, 18, 3, 2)
        assert scarce["coverage"] == 3 / 24
        assert scarce["conditional_coverage"] == 3 / 18
        with self.assertRaisesRegex(ValueError, "evidence counts"):
            evaluability(24, 2, 3, 2)

    def test_planned_denominators_do_not_depend_on_previous_success(self):
        design, world, _ = capulin()
        graphs = []
        for tid in design["tasks"]:
            game = StationGame(world, design)
            game.start_task(tid)
            game.step({"type": "abandon"})
            graphs.append((tid, trace_graph(game)))
        report = analyze_retained(design, world, graphs)
        assert report["repeat_first_choice_success"]["denominator"] == 24
        for k, planned in (("d1", 16), ("d2", 24), ("d3", 24), ("d4", 24)):
            assert report["normalized_scores"][k] is None
            assert report["evaluability"][k] == evaluability(planned, 0, 0, 0)

    def test_official_scorer_checks_order_coverage_and_unchanged_success_endpoint(self):
        design, world, plans = capulin()
        graphs = simulate(design, world, plans, "relapse_50", 1729)
        sample = dict(
            design=design,
            world=world,
            graphs=graphs,
            map="capulin-easy",
            model="simulated",
            movement_mode="route",
            provenance={"tasks": 12, "successes": 12},
        )
        result = score(sample)
        assert result["repeat_first_choice_success"]["correct"] < 24
        assert result["d4"]["conditional_score"] == 100
        assert result["normalized_scores"]["d4"] == result["d4"]["score"] == 100
        assert 0 < result["evaluability"]["d4"]["conditional_coverage"] < 1
        assert result["d4"]["outcomes"]["first_choice_wrong"] > 0
        for row in result["d4"]["rows"]:
            assert (row["score"] is not None) == (row["status"] == "scored")
        for key in result["normalized_scores"]:
            rows = result[key]["rows"]
            evidence = result["evaluability"][key]
            assert evidence["scored"] == result["sample_sizes"][key]
            assert evidence["scored"] == sum(r["score"] is not None for r in rows)
            assert (
                evidence["materials_scored"]
                == result[key]["material_sensitivity"]["materials_scored"]
            )
        for bad in (graphs[1:], graphs[::-1], [graphs[0], *graphs[:-1]]):
            with self.assertRaisesRegex(ValueError, "complete ordered"):
                score({**sample, "graphs": bad})
        with self.assertRaisesRegex(ValueError, "reproduce"):
            score({**sample, "provenance": {"tasks": 12, "successes": 11}})

    def test_graph_feedback_cannot_forge_prior_knowledge(self):
        design, world, plans = capulin()
        tid, graph = simulate(design, world, plans, "optimal", 1729)[0]
        event = next(
            row for row in graph["node_events"] if row["action"]["type"] == "process"
        )
        event["feedback"]["station_type"] = "forged"
        with self.assertRaisesRegex(ValueError, "feedback"):
            read_trace(design, design["tasks"][tid], world, graph)

    def test_new_combination_and_verification_start_at_actual_progress(self):
        design, world, plans = capulin()
        graphs = simulate(design, world, plans, "verified", 1729)
        report = analyze_retained(design, world, graphs)
        assert report["d1"]["new_combination"] == {"phases": 4, "score": 100}
        assert report["d2"]["eligible_operations"] == 24
        assert report["d3"]["score"] is None
        assert report["evaluability"]["d3"] == evaluability(24, 0, 0, 0)
        d4 = report["d4"]["rows"]
        first, second = [r for r in d4 if r["task"] == "T9" and r["stage"] == 1]
        assert first["station"] == second["from_location"]
        assert first["first_processing_event"] == second["ready_event"]
        assert second["reference"]["task"] == "T4"
        assert first["reference"]["task"] == "T1"
        assert first["from_location"] != second["from_location"]
        assert all(len(r["direct_distances"]) == 3 for r in d4)

    def test_later_commission_cannot_change_any_earlier_decision(self):
        design, world, plans = capulin()
        graphs = simulate(design, world, plans, "relapse_50", 1729)
        prefix = analyze_retained(design, world, graphs[:10])
        full = analyze_retained(design, world, graphs)
        for key in ("d1", "d2", "d3", "d4"):
            before = prefix[key]["rows"]
            assert before == full[key]["rows"][: len(before)]

    def test_verified_atom_survives_unfinished_chain_and_same_task_has_no_lookahead(
        self,
    ):
        design, world, plans = capulin()
        graphs = simulate(design, world, plans, "optimal", 1729)
        # Deliberately restrict the low-level comparison to T9 and T12.
        # T9's lithology verification never happens, catalogue did succeed.
        tid, graph = deepcopy(graphs[8])
        event = next(
            row
            for row in graph["node_events"]
            if row["feedback"].get("operation_completed") == "catalogue"
        )
        limit = event["event_id"]
        graph["node_events"] = [
            r for r in graph["node_events"] if r["event_id"] <= limit
        ]
        graph["edges"] = [r for r in graph["edges"] if r["id"] <= limit]
        graph["distance"] = sum(r["weight"] for r in graph["edges"])
        report = analyze_retained(design, world, [(tid, graph), graphs[-1]])
        assert report["d1"]["eligible_phases"] == 0
        assert report["d2"]["eligible_operations"] == 1
        assert report["d2"]["rows"][0]["operation"] == "catalogue"
        assert report["d4"]["outcomes"] == {
            "no_verified_continuation": 1,
            "no_prior_success": 1,
        }
        row = report["d2"]["rows"][0]
        simultaneous = [deepcopy(row), deepcopy(row)]
        attach_history(design, simultaneous, {})
        assert all(r["previous_use"] is None for r in simultaneous)

    def test_same_processing_count_can_have_different_detour_costs(self):
        design = {
            "public": {
                "edges": [
                    ("origin", "on_path", 1),
                    ("on_path", "accepted", 2),
                    ("on_path", "branch", 3),
                ]
            }
        }

        def burden(wrong):
            return trial_burden(
                design,
                {
                    "start_location": "origin",
                    "progress_station": "accepted",
                    "rejected_attempts": [{"station": wrong}],
                },
            )

        assert burden("on_path") == {"rejections": 1, "detour": 0, "cost": 1}
        assert burden("branch") == {"rejections": 1, "detour": 6, "cost": 7}

    def test_partial_correction_requires_fewer_errors_and_lower_cost(self):
        pair = {
            "earlier": {"trial_burden": {"rejections": 4, "cost": 10}},
            "later": {
                "progress_event": 15,
                "trial_burden": {"rejections": 1, "cost": 8},
            },
            "repeated_rejection_events": [],
        }
        self.assertAlmostEqual(correction(pair)[1], 20)
        pair["later"]["trial_burden"]["cost"] = 1
        assert correction(pair) == ("partial", 75)
        pair["repeated_rejection_events"] = [12]
        assert correction(pair) == ("repeated_error", 0)
        pair["later"]["progress_event"] = None
        assert correction(pair) == ("no_progress", 0)

    def test_tied_costs_and_no_switch_opportunity(self):
        assert station_credit(10, 6, 6) == 1
        assert station_credit(10, 6, 7) == 0.75
        assert station_credit(10, 6, 11) == 0
        with self.assertRaises(ValueError):
            station_credit(10, 10, 10)
        with self.assertRaises(ValueError):
            station_credit(10, 6, 5)

    def test_concentration_is_visible_even_with_many_repeats(self):
        rows = [{"material": "A", "score": 100}] * 3
        assert material_sensitivity(rows)["omit_one_max"] is None
        rows.append({"material": "B", "score": 0})
        assert material_sensitivity(rows)["by_omitted_material"] == {"A": 0, "B": 100}
