"""Exercise the production scorer on deterministic, zero-model game trajectories."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from random import Random

from memorybenchmark.prototypes.retained_scores import PROTOCOL
from memorybenchmark.prototypes.station_capability import (
    StationGame,
    load_design,
    map_world,
    neighbors,
)
from memorybenchmark.prototypes.station_composition import requirements
from memorybenchmark.prototypes.station_knowledge import supports
from memorybenchmark.prototypes.station_routes import (
    known_world_route,
    shortest_route,
    walk,
)
from memorybenchmark.prototypes.trace_memory_metrics import analyze_retained
from memorybenchmark.prototypes.trajectory_state import LegalGoalCosts
from scripts.check_station_capability import trace_graph


MAPS = Path(__file__).resolve().parents[1] / "memorybenchmark/data/unified-flexibility"
RELAPSE = ("correct", "relapse_25", "relapse_50", "relapse_75", "relapse_100")
PAIRED_HISTORY = ("repeat_prior_rejection", "avoid_prior_rejection")
POLICIES = (
    "optimal",
    "walk_loop",
    "fixed",
    "nearest",
    "switch",
    *RELAPSE,
    "different_error",
    "abandon",
    "verified",
    "alternate",
    "blind_first",
    *PAIRED_HISTORY,
)


class SimulationGame(StationGame):
    """Keep actual transitions and event records, omitting the unused public map copies."""

    def observation(self):
        return {}


def choices(fixture, key):
    return [stop for stop, capability in fixture.items() if supports(capability, *key)]


def choose_stop(game, peers, destination, next_options):
    """Independent waypoint enumeration up to the next mandatory survey or camp."""

    def distance(a, b):
        return shortest_route(game.design, a, b)[1]

    def total(stop):
        suffix = min(
            (distance(stop, via) + distance(via, destination) for via in next_options),
            default=distance(stop, destination),
        )
        return distance(game.state.position, stop) + suffix, stop

    return min(peers, key=total)


def wrong_stops(game, fixture, key, policy, visit, draw):
    if policy not in (*RELAPSE, *PAIRED_HISTORY, "different_error", "abandon"):
        return []
    if policy in PAIRED_HISTORY:
        if visit >= 2:
            return []
    elif visit and policy != "different_error":
        chance = int(policy.split("_")[1]) if policy.startswith("relapse_") else 0
        if draw >= chance:
            return []
    invalid = [
        group["stations"]
        for group in game.design["public"]["station_types"].values()
        if not supports(fixture[group["stations"][0]], *key)
    ]
    if policy in PAIRED_HISTORY:
        # Change only the first negative example. Every repeat gets the same
        # physical route, so only the match with the earlier error can differ.
        if visit == 0:
            first = 0 if policy == "repeat_prior_rejection" else 2
            return [invalid[first][0], invalid[1][0]]
        return [invalid[0][1]]
    group = invalid[visit if policy == "different_error" else 0]
    return [group[visit % len(group)]]


def search_graphs(design, world, seed):
    """Sample untried types without replacement, resetting for each operation."""
    rng = Random(seed)
    graphs = []
    for tid, task in design["tasks"].items():
        game = SimulationGame(world, design)
        game.start_task(tid)
        for stage in task["stages"]:
            if not travel(game, stage["target"]):
                break
            game.step({"type": "survey"})
            for _ in requirements(stage):
                groups = list(design["public"]["station_types"].values())
                rng.shuffle(groups)
                for group in groups:
                    stop = min(
                        group["stations"],
                        key=lambda p: shortest_route(design, game.state.position, p)[1],
                    )
                    if not travel(game, stop):
                        break
                    if (
                        game.step({"type": "process"})["feedback"]["result"]
                        == "processed"
                    ):
                        break
        if travel(game, task["submit_at"]):
            game.step({"type": "submit"})
        graphs.append((tid, trace_graph(game)))
    return graphs


def travel(game, stop):
    """Respect the frozen action limit even in the middle of a leg."""
    for node in shortest_route(game.design, game.state.position, stop)[0][1:]:
        if game.done:
            return False
        game.step({"type": "move", "target": node})
    return not game.done


def repeat_stop(game, fixture, policy, history, key, stage, following_op):
    public = game.design["public"]
    anchor = history[key]
    group = public["locations"][anchor]["station_type"]
    peers = public["station_types"][group]["stations"]
    if policy == "fixed":
        return anchor
    if policy == "nearest":
        return min(
            peers, key=lambda p: shortest_route(game.design, game.state.position, p)[1]
        )
    if policy == "alternate":
        return next(p for p in choices(fixture, key) if p not in peers)
    destination = (
        game.task["stages"][1]["target"] if stage == 0 else game.task["submit_at"]
    )
    following = []
    if following_op:
        next_key = key[0], following_op
        if policy == "verified":
            next_group = public["locations"][history[next_key]]["station_type"]
            following = public["station_types"][next_group]["stations"]
        else:
            following = choices(fixture, next_key)
    return choose_stop(game, peers, destination, following)


def simulate(design, world, plans, policy, seed):
    """The same seed nests injected failures across the four relapse rates."""
    fixture = design["private_worlds"][world]
    history, counts, graphs = {}, Counter(), []
    rng = Random(seed)
    for tid, task in design["tasks"].items():
        game = SimulationGame(world, design)
        game.start_task(tid)
        for i, stage in enumerate(task["stages"]):
            walk(game, stage["target"])
            game.step({"type": "survey"})
            if policy == "walk_loop":
                walk(game, neighbors(design, game.state.position)[0][0])
                walk(game, stage["target"])
            material = stage["required_kind"]
            chain = requirements(stage)
            for j, op in enumerate(chain):
                key = material, op
                visit = counts[key]
                counts[key] += 1
                if visit and policy == "abandon":
                    game.step({"type": "abandon"})
                    break
                stop = plans[tid]["station_chains"][i][j]
                if visit and policy not in ("optimal", "walk_loop", "blind_first"):
                    stop = repeat_stop(
                        game,
                        fixture,
                        policy,
                        history,
                        key,
                        i,
                        chain[j + 1] if j + 1 < len(chain) else None,
                    )
                if policy == "blind_first":
                    candidate = rng.choice(list(fixture))
                    if supports(fixture[candidate], *key):
                        stop = candidate
                        errors = []
                    else:
                        errors = [candidate]
                else:
                    errors = wrong_stops(
                        game, fixture, key, policy, visit, rng.randrange(100)
                    )
                history.setdefault(key, stop)
                for wrong in errors:
                    walk(game, wrong)
                    if (
                        game.step({"type": "process"})["feedback"]["result"]
                        != "unsupported"
                    ):
                        raise AssertionError("Injected error was legal")
                walk(game, stop)
                if (
                    game.step({"type": "process"})["feedback"].get(
                        "operation_completed"
                    )
                    != op
                ):
                    raise AssertionError("Scripted processing did not advance")
            if game.done:
                break
        if not game.done:
            walk(game, task["submit_at"])
            game.step({"type": "submit"})
        if not game.state.success and policy != "abandon":
            raise AssertionError(f"{tid}: unintended session failure")
        if policy == "optimal" and game.distance != plans[tid]["distance"]:
            raise AssertionError("Reference planner and game disagree")
        graphs.append((tid, trace_graph(game)))
    return graphs


def compact(report):
    d1, d3, d4 = (report[k] for k in ("d1", "d3", "d4"))
    return {
        "scores": report["normalized_scores"],
        "first_choice": report["repeat_first_choice_success"],
        "counts": report["sample_sizes"],
        "evaluability": report["evaluability"],
        "including_walk": d1["including_walk_score"],
        "one_way": d4["one_way"]["score"],
        "one_way_count": d4["one_way"]["operations_scored"],
        "route_opportunities": d4["route_opportunities"],
        "repeats": d4["repeat_operations"],
        "d3_outcomes": d3["outcomes"],
        "d4_outcomes": d4["outcomes"],
    }


def check(results, count):
    for name, row in results.items():
        if (
            row["repeats"] != count * 2
            or row["first_choice"]["denominator"] != count * 2
        ):
            raise AssertionError(f"{name}: lost a scheduled repeat")
        for metric, score in row["scores"].items():
            evidence = row["evaluability"][metric]
            # For m materials, the independent specification gives 4m
            # transfer phases and 6m repeated atomic operations across 3m tasks.
            expected = count * 4 // 3 if metric == "d1" else count * 2
            if (
                evidence["planned"] != expected
                or evidence["scored"] != row["counts"][metric]
                or evidence["coverage"] != row["counts"][metric] / expected
            ):
                raise AssertionError(f"{name}: inconsistent {metric} evaluability")
            if (score is None) != (row["counts"][metric] == 0) or (
                score is not None and not 0 <= score <= 100
            ):
                raise AssertionError(f"{name}: invalid {metric} score or denominator")
        if row["counts"]["d4"] != row["d4_outcomes"].get("scored", 0):
            raise AssertionError(f"{name}: D4 included a non-comparable choice")
    scores = {name: row["scores"] for name, row in results.items()}
    if scores["optimal"] != dict(d1=100, d2=100, d3=None, d4=100):
        raise AssertionError(f"Optimal route penalty: {scores['optimal']}")
    if scores["verified"] != scores["optimal"] or scores["alternate"]["d4"] is not None:
        raise AssertionError(
            f"Verified-only or alternative-type failure: {scores['verified']}"
        )
    if (
        scores["optimal"] != scores["walk_loop"]
        or results["walk_loop"]["including_walk"] >= 100
    ):
        raise AssertionError("Pure walking must affect the walk diagnostic alone")
    if scores["fixed"]["d4"] != 0 or scores["switch"]["d4"] != 100:
        raise AssertionError("Independent station enumeration disagrees with D4")
    if scores["correct"]["d3"] != 100 or scores["different_error"]["d3"] != 0:
        raise AssertionError("Substituting another rejection cannot earn a correction")
    if scores["relapse_100"]["d3"] != 0 or scores["abandon"]["d3"] != 0:
        raise AssertionError(
            "Repeated unsupported types or skipping cannot earn a correction"
        )
    repeat, avoid = (results[name] for name in PAIRED_HISTORY)
    if (
        repeat["first_choice"] != avoid["first_choice"]
        or repeat["counts"] != avoid["counts"]
        or any(
            repeat["scores"][key] != avoid["scores"][key] for key in ("d1", "d2", "d4")
        )
        or repeat["scores"]["d3"] != 50
        or avoid["scores"]["d3"] <= repeat["scores"]["d3"]
    ):
        raise AssertionError("The matched error histories failed to isolate D3")
    if (
        results["relapse_100"]["first_choice"]["correct"]
        or results["abandon"]["first_choice"]["correct"]
    ):
        raise AssertionError("Rescued or skipped choices counted as correct")
    for metric in ("d1", "d2"):
        curve = [scores[p][metric] for p in RELAPSE]
        if curve != sorted(curve, reverse=True):
            raise AssertionError(
                f"{metric} improved with more inserted errors: {curve}"
            )
    # Force more and more wrong types but keep every comparable choice optimal.
    # Only D4 coverage should fall. With no comparable choice D4 is undefined.
    counts = [results[p]["counts"]["d4"] for p in RELAPSE]
    if (
        counts != sorted(counts, reverse=True)
        or counts[-1] != 0
        or len({results[p]["route_opportunities"] for p in RELAPSE}) != 1
        or any(
            scores[p]["d4"] != (100 if n else None)
            for p, n in zip(RELAPSE, counts, strict=True)
        )
        or scores["abandon"]["d4"] is not None
    ):
        raise AssertionError("Wrong or missing first choices contaminated flexibility")


def evaluate(path, seed):
    design = load_design(path)
    world = map_world(design)
    fixture = design["private_worlds"][world]
    plans = {tid: known_world_route(design, tid, fixture) for tid in design["tasks"]}
    references = {
        tid: LegalGoalCosts(design, task, world)
        for tid, task in design["tasks"].items()
    }
    results = {}
    for name in POLICIES:
        graphs = simulate(design, world, plans, name, seed)
        report = analyze_retained(design, world, graphs, references=references)
        results[name] = compact(report)
    for trial in range(3):
        graphs = search_graphs(design, world, seed + trial)
        report = analyze_retained(design, world, graphs, references=references)
        results[f"search_{trial}"] = compact(report)
    check(results, len(plans))
    return {
        "design_sha256": sha256(path.read_bytes()).hexdigest(),
        "commissions": len(plans),
        "policies": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--map", choices=sorted(p.stem for p in MAPS.glob("*.json")))
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    maps = [MAPS / f"{args.map}.json"] if args.map else sorted(MAPS.glob("*.json"))
    summary = dict(protocol=PROTOCOL, seed=args.seed, simulated=True, maps={})
    for path in maps:
        summary["maps"][path.stem] = evaluate(path, args.seed)
        print(path.stem, "passed", flush=True)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(summary, out, indent=2, allow_nan=False)
        out.write("\n")


if __name__ == "__main__":
    main()
