"""Exercise single-type scoring using scripted game trajectories without a model."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from memorybenchmark.prototypes.single_type_scores import PROTOCOL
from memorybenchmark.prototypes.station_capability import load_design, map_world
from memorybenchmark.prototypes.station_routes import known_world_route
from memorybenchmark.prototypes.trace_memory_metrics import analyze_retained
from memorybenchmark.prototypes.trajectory_state import LegalGoalCosts
from memorybenchmark.prototypes.unified_curriculum import SINGLE_TYPE_DIRECTORY
from scripts.check_retained_metrics import PAIRED_HISTORY, RELAPSE, simulate


MAPS = (
    Path(__file__).resolve().parents[1] / "memorybenchmark/data" / SINGLE_TYPE_DIRECTORY
)
POLICIES = (
    "optimal",
    "walk_loop",
    "fixed",
    "nearest",
    "different_error",
    "abandon",
    *PAIRED_HISTORY,
    *RELAPSE,
)


def check(results):
    ideal = results["optimal"]
    if not (
        ideal["primary"] == ideal["d1"] == ideal["d2"] == ideal["d4"] == 100
        and ideal["d3"] is None
        and results["walk_loop"] == ideal
    ):
        raise AssertionError(
            "The oracle or movement-only detour changed decision quality"
        )
    fixed = results["fixed"]
    if not (
        fixed["primary"] < 100
        and fixed["d1"] == fixed["d2"] == 100
        and fixed["d4"] == 0
    ):
        raise AssertionError(
            "Site inflexibility must be observable even with correct processing"
        )
    if results["abandon"]["primary"] != 0:
        raise AssertionError("Failure must not benefit from missing stages")
    repeat, avoid = (results[key] for key in PAIRED_HISTORY)
    if not (
        repeat["d3"] < avoid["d3"]
        and all(repeat[key] == avoid[key] for key in ("primary", "d1", "d2", "d4"))
    ):
        raise AssertionError(
            "Only D3 should depend on which past station type was rejected"
        )
    if not (
        results["different_error"]["d3"] == 100 and results["relapse_100"]["d3"] == 0
    ):
        raise AssertionError(
            "Repeating a rejection differs from trying another incorrect type"
        )
    series = [results[key]["primary"] for key in RELAPSE]
    if series != sorted(series, reverse=True) or series[-1] >= series[0]:
        raise AssertionError(
            "Adding errors along a fixed solution increased its efficiency"
        )


def evaluate(path, seed):
    design = load_design(path)
    world = map_world(design)
    fixture = design["private_worlds"][world]
    plans = {tid: known_world_route(design, tid, fixture) for tid in design["tasks"]}
    refs = {
        tid: LegalGoalCosts(design, task, world)
        for tid, task in design["tasks"].items()
    }
    results = {}
    for policy in POLICIES:
        graphs = simulate(design, world, plans, policy, seed)
        report = analyze_retained(design, world, graphs, references=refs)
        results[policy] = {
            "primary": report["primary_score"],
            **report["normalized_scores"],
            "samples": report["sample_sizes"],
        }
    check(results)
    return {
        "map": path.stem,
        "design_sha256": sha256(path.read_bytes()).hexdigest(),
        "commissions": len(plans),
        "policies": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    results = []
    for path in sorted(MAPS.glob("*.json")):
        results.append(evaluate(path, args.seed))
        print(path.stem, "passed", flush=True)
    if len(results) != 12:
        raise ValueError("Expected twelve single-type maps")
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            {
                "protocol": PROTOCOL,
                "model_calls": 0,
                "seed": args.seed,
                "maps": results,
            },
            stream,
            indent=2,
            allow_nan=False,
        )
        stream.write("\n")


if __name__ == "__main__":
    main()
