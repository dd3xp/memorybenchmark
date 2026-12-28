"""Build and check the matched four-material hidden-rule experiment offline."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path

from memorybenchmark.prototypes.station_capability import (
    StationGame,
    load_design,
    map_world,
)
from memorybenchmark.prototypes.station_composition import requirements
from memorybenchmark.prototypes.station_pilot import access_guide, movement_tool
from memorybenchmark.prototypes.station_routes import known_world_route, shortest_route
from scripts.check_unified_curriculum import replay


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "memorybenchmark/data"
ORIGINAL = DATA / "unified-flexibility/capulin-easy.json"
VARIANT = DATA / "counterfactual/capulin-easy-b.json"


def relabel(tables, mapping):
    """Apply the same bijection to both operations and every replica."""
    return {
        key: {op: [mapping[k] for k in kinds] for op, kinds in table.items()}
        for key, table in tables.items()
    }


def distances(design, assignment):
    return [
        known_world_route(design, task, assignment)["distance"]
        for task in design["tasks"]
    ]


def select_variant(design):
    """Choose solely by map costs before observing any B decisions."""
    keys = sorted(design["public"]["kinds"])
    if len(keys) != 4:
        raise ValueError("The exhaustive intervention is for four materials")
    fixture = design["private_worlds"][map_world(design)]
    original = distances(design, fixture)
    candidates = []
    for labels in permutations(keys):
        mapping = dict(zip(keys, labels, strict=True))
        if any(k == v for k, v in mapping.items()):
            continue
        alternate = distances(design, relabel(fixture, mapping))
        gaps = [abs(x - y) for x, y in zip(original, alternate, strict=True)]
        candidates.append((sum(gaps), max(gaps), labels, alternate))
    total, worst, labels, alternate = min(candidates)
    mapping = dict(zip(keys, labels, strict=True))
    return mapping, {
        "candidates": len(candidates),
        "distance_a": original,
        "distance_b": alternate,
        "sum_absolute_change": total,
        "max_absolute_change": worst,
    }


def make_variant(source, mapping):
    result = deepcopy(source)
    result["design_id"] = "capulin-easy-cf1-unified-1.2"
    result["fixed_world"] = "capulin-easy-unified-world-b1"
    result["private_station_capabilities"] = relabel(
        source["private_station_capabilities"], mapping
    )
    return result


def ready_prefix(design, task_id):
    """Compare public inputs up to the first possible observation of a rule."""
    game = StationGame(map_world(design), design)
    game.start_task(task_id)
    task = design["tasks"][task_id]
    path, _ = shortest_route(design, task["start"], task["stages"][0]["target"])
    for node in path[1:]:
        game.step({"type": "move", "target": node})
    game.step({"type": "survey"})
    if not game.state.raw:
        raise ValueError("Reference prefix did not acquire the first sample")
    return [event["delivered"] for event in game.events]


def scheduled_repeats(design):
    """Separate the first decision of a fresh task from later decisions."""
    visits = Counter()
    rows = []
    for task_id, task in design["tasks"].items():
        for i, stage in enumerate(task["stages"], 1):
            for j, op in enumerate(requirements(stage), 1):
                key = stage["required_kind"], op
                visits[key] += 1
                if visits[key] > 1:
                    rows.append((task_id, i, j, *key, visits[key]))
    return rows


def check(original=ORIGINAL, variant=VARIANT):
    a, b = load_design(original), load_design(variant)
    mapping, costs = select_variant(a)
    source = json.loads(original.read_bytes())
    expected = make_variant(source, mapping)
    if json.loads(variant.read_bytes()) != expected:
        raise ValueError("Unexpected change outside the selected rule intervention")
    for field in ("public", "tasks", "native_session_budget"):
        if json.dumps(a[field]) != json.dumps(b[field]):
            raise ValueError(f"Changed public values or order in {field}")
    if access_guide("hermes", "native", a, memory_reminders=False) != access_guide(
        "hermes", "native", b, memory_reminders=False
    ) or movement_tool("route", a, memory_reminders=False) != movement_tool(
        "route", b, memory_reminders=False
    ):
        raise ValueError("Agent interface differs across worlds")
    for kind in a["public"]["kinds"]:
        for op in a["public"]["requirements"]:
            sets = [
                {
                    t
                    for t, row in d["private_station_capabilities"].items()
                    if kind in row[op]
                }
                for d in (a, b)
            ]
            if sets[0] & sets[1] or any(len(group) != 2 for group in sets):
                raise ValueError("Correct types must be disjoint across worlds")
    steps = []
    for task_id in a["tasks"]:
        if ready_prefix(a, task_id) != ready_prefix(b, task_id):
            raise ValueError(
                f"Public observations diverged before processing {task_id}"
            )
        plan = known_world_route(b, task_id, b["private_worlds"][map_world(b)])
        _, distance, actions, calls = replay(
            b, task_id, plan["station_chains"], mode="route"
        )
        if distance != plan["distance"] or actions > b["tasks"][task_id]["max_steps"]:
            raise ValueError(f"Reference route failed in {task_id}")
        if calls > b["native_session_budget"]["main_model_calls"]:
            raise ValueError("Reference exceeded the per-task tool budget")
        steps.append(actions)
    repeats = scheduled_repeats(b)
    primary = [task for task, i, j, *_ in repeats if i == j == 1]
    return {
        "design_a_sha256": sha256(original.read_bytes()).hexdigest(),
        "design_b_sha256": sha256(variant.read_bytes()).hexdigest(),
        "relabel": mapping,
        "reference_costs": costs,
        "commissions_checked": len(steps),
        "max_reference_steps": max(steps),
        "matched_first_decision_tasks": primary,
        "repeats": len(repeats),
        "model_calls": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--create", action="store_true", help="Write a new B fixture once"
    )
    args = parser.parse_args()
    if args.create:
        mapping, _ = select_variant(load_design(ORIGINAL))
        variant = make_variant(json.loads(ORIGINAL.read_bytes()), mapping)
        VARIANT.parent.mkdir(parents=True, exist_ok=True)
        with VARIANT.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(variant, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
    print(json.dumps(check(), indent=2))


if __name__ == "__main__":
    main()
