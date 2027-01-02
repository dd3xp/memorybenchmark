"""Behavioral checks on the actual Capulin rules and the official graph scorer."""

from copy import deepcopy
from statistics import fmean
import unittest

from memorybenchmark.prototypes.single_type_scores import (
    PRIMARY,
    PROTOCOL,
    correction_rows,
)
from memorybenchmark.prototypes.station_capability import load_design, map_world
from memorybenchmark.prototypes.station_routes import known_world_route, walk
from memorybenchmark.prototypes.trace_memory_metrics import analyze_retained
from scripts.check_retained_metrics import SimulationGame, simulate, trace_graph
from scripts.check_single_type_scores import MAPS, evaluate
from scripts.score_retained_trajectories import score
from scripts.summarize_single_type_matrix import expected_runs, summarize


class MatrixSummary(unittest.TestCase):
    def setUp(self):
        self.reports = []
        for (agent, model, name), meta in expected_runs().items():
            m = meta["tasks"] // 3
            value = {4: 100, 8: 75, 12: 25, 16: 0}[m]
            rows = [dict(task=f"T{i}", score=value) for i in range(m + 1, 3 * m + 1)]
            self.reports.append(
                dict(
                    agent=agent,
                    model=model,
                    map=name,
                    protocol=PROTOCOL,
                    movement_mode="route",
                    design=f"{name}-unified-1.3",
                    primary_score=value,
                    primary=dict(measure=PRIMARY, rows=rows),
                    normalized_scores={},
                    evaluability={},
                    provenance=dict(**meta, experiment_id=meta["pair_id"]),
                )
            )

    def test_tiers_receive_equal_weight(self):
        result = summarize(self.reports)
        self.assertEqual(result["runs"], 48)
        self.assertEqual([g["score"] for g in result["groups"]], [50] * 4)

    def test_repeats_have_the_same_tasks_and_disjoint_run_identities(self):
        luna6 = self.check_repeat("gpt-6-luna", luna6_repeat=True)
        luna56 = self.check_repeat("gpt-5.6-luna", luna56_repeat=True)
        self.assertTrue(luna6.isdisjoint(luna56))
        with self.assertRaisesRegex(ValueError, "only one repeat"):
            expected_runs(luna6_repeat=True, luna56_repeat=True)

    def check_repeat(self, model, **selection):
        original = expected_runs()
        repeat = expected_runs(**selection)
        self.assertEqual(
            set(repeat), {k for k in original if k[:2] == ("ga", model)}
        )
        self.assertEqual(len(repeat), 12)
        self.assertEqual(sum(r["tasks"] for r in repeat.values()), 360)
        ids = {r["pair_id"] for r in repeat.values()}
        self.assertEqual(len(ids), 12)
        self.assertTrue(ids.isdisjoint(r["pair_id"] for r in original.values()))
        rows, first_round = [], []
        for report in self.reports:
            key = report["agent"], report["model"], report["map"]
            if key in repeat:
                meta = repeat[key]
                first_round.append(report)
                self.assertNotEqual(
                    meta["executor_sha256"], original[key]["executor_sha256"]
                )
                self.assertEqual(
                    meta,
                    dict(
                        original[key],
                        pair_id=meta["pair_id"],
                        executor_sha256=meta["executor_sha256"],
                    ),
                )
                rows.append(
                    dict(report, provenance=dict(meta, experiment_id=meta["pair_id"]))
                )
        result = summarize(rows, **selection)
        self.assertEqual(result["runs"], 12)
        self.assertEqual(result["groups"][0]["score"], 50)
        self.assertEqual(result["groups"][0]["model"], model)
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            summarize(
                rows,
                luna6_repeat=model != "gpt-6-luna",
                luna56_repeat=model != "gpt-5.6-luna",
            )
        with self.assertRaisesRegex(ValueError, "mismatch"):
            summarize(rows)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            summarize(rows[1:], **selection)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            summarize(first_round[:1] + rows[1:], **selection)
        return ids

    def test_incomplete_duplicate_and_substituted_runs_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            summarize(self.reports[1:])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            summarize(self.reports + self.reports[:1])
        for key in ("design_sha256", "executor_sha256", "registry_sha256", "pair_id"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "mismatch"):
                reports = deepcopy(self.reports)
                reports[0]["provenance"][key] = "other"
                summarize(reports)
        self.reports[0]["primary"]["rows"].pop()
        with self.assertRaisesRegex(ValueError, "denominator"):
            summarize(self.reports)


class SingleTypeScoring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = MAPS / "capulin-easy.json"
        cls.design = load_design(cls.path)
        cls.world = map_world(cls.design)
        fixture = cls.design["private_worlds"][cls.world]
        cls.plans = {
            t: known_world_route(cls.design, t, fixture) for t in cls.design["tasks"]
        }

    def graphs(self, policy):
        return simulate(self.design, self.world, self.plans, policy, 1729)

    def test_oracle_old_site_wrong_type_and_adjacent_rejections(self):
        results = evaluate(self.path, 1729)["policies"]
        self.assertEqual(results["optimal"]["samples"]["d3"], 0)
        self.assertIsNone(results["relapse_100"]["d4"])
        self.assertEqual(results["fixed"]["d4"], 0)
        self.assertEqual(results["correct"]["primary"], 100)

    def test_commissions_are_equally_weighted_and_dimensions_are_disjoint(self):
        result = score(
            dict(
                map="capulin-easy",
                agent="ga",
                model="simulated",
                design=self.design,
                world=self.world,
                graphs=self.graphs("relapse_50"),
                movement_mode="route",
                provenance=dict(tasks=12, successes=12, context_tokens=272000),
            )
        )
        self.assertNotIn("successes", result)
        self.assertNotIn("repeat_first_choice_success", result)
        self.assertEqual(result["primary"]["measure"], PRIMARY)
        tasks = result["primary"]["rows"]
        self.assertEqual([r["task"] for r in tasks], [f"T{i}" for i in range(5, 13)])
        rows = result["d1"]["rows"] + result["d2"]["rows"]
        self.assertEqual(len({(r["task"], r["stage"]) for r in rows}), 16)
        self.assertTrue(
            all(
                len(r["chain"]) == 2 and len(r["evidence"]) == 2
                for r in result["d1"]["rows"]
            )
        )
        self.assertTrue(all(len(r["evidence"]) == 1 for r in result["d2"]["rows"]))
        for r in rows:
            self.assertTrue(
                all(int(e["task"][1:]) < int(r["task"][1:]) for e in r["evidence"])
            )
            self.assertEqual(
                r["minimum"] + r["site_extra"] + r["trial_extra"], r["decision"]
            )
        for t in tasks:
            stages = [r for r in rows if r["task"] == t["task"]]
            self.assertEqual(
                t["score"],
                100
                * sum(r["minimum"] for r in stages)
                / sum(r["decision"] for r in stages),
            )
        self.assertEqual(result["primary_score"], fmean(t["score"] for t in tasks))
        self.assertEqual(
            [result["evaluability"][d]["planned"] for d in ("d1", "d2", "d3", "d4")],
            [4, 12, 24, 24],
        )
        for d, counts in result["evaluability"].items():
            self.assertEqual(
                counts["scored"], sum(r["score"] is not None for r in result[d]["rows"])
            )
            self.assertLessEqual(counts["scored"], counts["eligible"])
            self.assertLessEqual(counts["eligible"], counts["planned"])
        for r in result["d4"]["rows"]:
            if r["status"] == "scored":
                via = r["remaining_distance_via_station"]
                old = via[r["reference"]["station"]]
                self.assertAlmostEqual(
                    r["score"],
                    100 * max(0, old - via[r["station"]]) / (old - min(via.values())),
                )

    def test_missing_initial_demonstration_and_abandonment_are_distinct(self):
        graphs = self.graphs("optimal")
        for tid in ("T1", "T9"):
            game = SimulationGame(self.world, self.design)
            game.start_task(tid)
            game.step({"type": "abandon"})
            graphs[int(tid[1:]) - 1] = (tid, trace_graph(game))
        result = analyze_retained(self.design, self.world, graphs)
        self.assertEqual(result["primary_score"], 87.5)
        self.assertEqual(result["d1"]["outcomes"]["unfinished"], 2)
        self.assertEqual(result["d2"]["outcomes"]["no_demonstration"], 4)
        self.assertEqual(result["sample_sizes"]["d2"], 8)
        self.assertEqual(result["evaluability"]["d2"]["conditional_coverage"], 1)
        self.assertIsNone(result["evaluability"]["d3"]["conditional_coverage"])

    def test_second_rejection_at_the_same_site_has_nonzero_cost(self):
        tid = "T5"
        plan = self.design["tasks"][tid]
        graphs = self.graphs("optimal")

        def repeat(times):
            game = SimulationGame(self.world, self.design)
            game.start_task(tid)
            for i, stage in enumerate(plan["stages"]):
                walk(game, stage["target"])
                game.step({"type": "survey"})
                stop = self.plans[tid]["station_chains"][i][0]
                if i == 0:
                    sites = self.design["public"]["locations"]
                    wrong = next(
                        s
                        for s, v in sites.items()
                        if v["kind"] == "station"
                        and v["station_type"] != sites[stop]["station_type"]
                    )
                    walk(game, wrong)
                    for _ in range(times):
                        game.step({"type": "process"})
                walk(game, stop)
                game.step({"type": "process"})
            walk(game, plan["submit_at"])
            game.step({"type": "submit"})
            graphs[4] = (tid, trace_graph(game))
            return analyze_retained(self.design, self.world, graphs)["primary"]["rows"][
                0
            ]

        once, twice = repeat(1), repeat(2)
        self.assertEqual(once["decision"] + 1, twice["decision"])
        self.assertLess(twice["score"], once["score"])

    def test_no_reward_for_unobserved_correction_and_no_skipping_over_it(self):
        def op(t, groups, done):
            return dict(
                task=t,
                stage=1,
                material="a",
                operation="verify",
                progress_event=5 if done else None,
                rejected_attempts=[
                    dict(station_type=g, event=i) for i, g in enumerate(groups)
                ],
            )

        rows = list(
            correction_rows(
                [
                    op("T1", ["A", "B"], True),
                    op("T2", ["Z", "B"], False),
                    op("T3", [], False),
                    op("T4", [], True),
                ]
            )
        )
        self.assertEqual([r["score"] for r in rows], [0, None, None])
        self.assertEqual(
            [r["status"] for r in rows], ["repeated", "unresolved", "no_previous_error"]
        )

    def test_incomplete_or_forged_graphs_do_not_get_scores(self):
        graphs = self.graphs("optimal")
        with self.assertRaises(ValueError):
            analyze_retained(self.design, self.world, graphs[:-1])
        forged = deepcopy(self.design)
        forged["private_worlds"][self.world].popitem()
        with self.assertRaisesRegex(ValueError, "world"):
            analyze_retained(forged, self.world, graphs)
        event = next(
            e for e in graphs[0][1]["node_events"] if e["action"]["type"] == "process"
        )
        event["feedback"]["station_type"] = "forged"
        with self.assertRaises(ValueError):
            analyze_retained(self.design, self.world, graphs)
