"""Validate every commission of one unified map through the native route tool."""

import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
import json

from memorybenchmark.agent_bridge import GameTool
from memorybenchmark.prototypes import station_composition as composition
from memorybenchmark.prototypes.station_capability import (
    StationGame,
    State,
    load_design,
    map_world,
    transition,
)
from memorybenchmark.prototypes.station_flexibility import station_distances
from memorybenchmark.prototypes.station_pilot import movement_tool
from memorybenchmark.prototypes.station_routes import known_world_route, shortest_route
from memorybenchmark.prototypes.station_session import StationSession
from memorybenchmark.prototypes.trajectory_state import LegalGoalCosts
from memorybenchmark.prototypes.unified_curriculum import (
    FLEXIBILITY_DIRECTORY,
    validate,
)
from scripts.build_unified_curriculum import (
    DATA,
    AUTHORING,
    FLEXIBILITY_LAYOUTS,
    build,
    build_flexibility,
)


def replay(design, task_id, station_chains, *, mode):
    game = StationGame(map_world(design), design)
    session = StationSession(game, task_id, feedback_mode="compact")
    tool = GameTool(
        session.dispatch,
        definition=movement_tool(mode, design),
        target_actions=("move",),
    )
    tool_calls = 0

    def act(action, **args):
        nonlocal tool_calls
        tool_calls += 1
        result = tool({"action": action, **args})
        if "error" in result:
            raise ValueError(f"{task_id}: route replay rejected an action")
        feedback = result["feedback"]
        if action == "process" and composition.outcome_only(design):
            if feedback["kind"] != "processing_outcome" or "capability" in feedback:
                raise ValueError(f"{task_id}: process leaked a station capability list")
        return feedback

    def walk_to(stop):
        path, _ = shortest_route(design, game.state.position, stop)
        steps = path[1:]
        if mode == "route":
            for start in range(0, len(steps), 32):
                act("move", path=steps[start : start + 32])
        else:
            for node in steps:
                act("move", target=node)

    task = design["tasks"][task_id]
    for stage, chain in zip(task["stages"], station_chains, strict=True):
        walk_to(stage["target"])
        act("survey")
        for operation, stop in zip(composition.requirements(stage), chain, strict=True):
            walk_to(stop)
            feedback = act("process")
            if feedback.get("operation_completed") != operation:
                raise ValueError(f"{task_id}: reference did not complete {operation}")
    walk_to(task["submit_at"])
    act("submit")
    if not game.state.success:
        raise ValueError(f"{task_id}: reference did not reach a successful submission")
    return game.events, game.distance, game.steps, tool_calls


def flexibility_coverage(design, world_id, references):
    """Count opportunities before any model runs, under explicit legal routes."""
    visits, coverage, origins = defaultdict(list), Counter(), defaultdict(set)
    fixture = design["private_worlds"][world_id]
    for task_id, chains in references:
        task = design["tasks"][task_id]
        legal = LegalGoalCosts(design, task, world_id)
        for stage_number, (stage, chain) in enumerate(
            zip(task["stages"], chains, strict=True)
        ):
            state = State(stage["target"], raw=True, stage=stage_number)
            for operation, station in zip(
                composition.requirements(stage), chain, strict=True
            ):
                key = stage["required_kind"], operation
                if not visits[key]:
                    origins[key].update(
                        old
                        for old, abilities in fixture.items()
                        if key[0] in abilities[operation]
                    )
                if visits[key]:
                    old_station = visits[key][0]
                    old_distance, closer = station_distances(
                        design, state.position, old_station
                    )
                    coverage["repeat_operations"] += 1
                    coverage["shorter_station_options"] += len(closer)
                    if closer:
                        coverage["repeat_with_closer_station"] += 1
                        coverage["repeat_with_two_closer_stations"] += len(closer) == 2
                        after, _, _ = transition(
                            design,
                            task,
                            world_id,
                            replace(state, position=old_station),
                            {"type": "process"},
                        )
                        old_total = old_distance + legal.distance[after]
                        totals = []
                        for stop, distance in closer.items():
                            after, _, _ = transition(
                                design,
                                task,
                                world_id,
                                replace(state, position=stop),
                                {"type": "process"},
                            )
                            totals.append(distance + legal.distance[after])
                        coverage["repeat_also_saves_total_distance"] += (
                            min(totals) < old_total
                        )
                        coverage["scorable_scripted_same_type"] += (
                            design["public"]["locations"][old_station]["station_type"]
                            == design["public"]["locations"][station]["station_type"]
                        )
                    for start_station in tuple(origins[key]):
                        if station_distances(design, state.position, start_station)[1]:
                            origins[key].discard(start_station)
                visits[key].append(station)
                state, _, _ = transition(
                    design,
                    task,
                    world_id,
                    replace(state, position=station),
                    {"type": "process"},
                )
    copies = len(next(iter(design["public"]["station_types"].values()))["stations"])
    possible = {
        key: sum(
            key[0] in table[key[1]]
            for table in design["private_station_capabilities"].values()
        )
        * copies
        for key in visits
    }
    return {
        **coverage,
        "possible_first_station_choices": sum(possible.values()),
        "atoms_missing_opportunities_for_some_first_stations": [
            {"material": k[0], "operation": k[1], "stations": sorted(s)}
            for k, s in origins.items()
            if s
        ],
        "atoms_with_closer_station": sum(
            1 for key, choices in origins.items() if len(choices) < possible[key]
        ),
    }


def check(map_id, authoring, *, outcome_only=False, layout=None):
    if layout is not None:
        directory = FLEXIBILITY_DIRECTORY
        expected = build_flexibility(map_id, authoring, layout)
    else:
        directory = "unified-outcome" if outcome_only else "unified"
        expected = build(map_id, authoring, outcome_only=outcome_only)
    path = DATA / directory / f"{map_id}.json"
    if expected != json.loads(path.read_bytes()):
        raise ValueError("Frozen map differs from its authoring decisions")
    return check_routes(path, map_id, flexibility=layout is not None)


def check_routes(path, map_id, *, flexibility):
    design = load_design(path)
    world = design["private_worlds"][map_world(design)]
    counts = validate(design)
    rows, references = [], []
    for task_id in design["tasks"]:
        reference = known_world_route(design, task_id, world)
        references.append((task_id, reference["station_chains"]))
        route = replay(design, task_id, reference["station_chains"], mode="route")
        step = replay(design, task_id, reference["station_chains"], mode="step")
        if route[:3] != step[:3] or route[1] != reference["distance"]:
            raise ValueError(
                f"{task_id}: route mode changed the scored game trajectory"
            )
        rows.append((route[1], route[2], route[3], step[3]))
    result = {
        "passed": True,
        "map": map_id,
        "design_id": design["design_id"],
        "design_sha256": sha256(path.read_bytes()).hexdigest(),
        **counts,
        "survey_sites_used": len(
            {s["target"] for t in design["tasks"].values() for s in t["stages"]}
        ),
        "locations": len(design["public"]["locations"]),
        "roads": len(design["public"]["edges"]),
        "max_reference_distance": max(row[0] for row in rows),
        "max_reference_steps": max(row[1] for row in rows),
        "route_tool_calls": sum(row[2] for row in rows),
        "step_tool_calls": sum(row[3] for row in rows),
        "model_calls": 0,
    }
    if flexibility:
        result["flexibility"] = flexibility_coverage(
            design, map_world(design), references
        )
    return result


def main():
    authoring = json.loads(AUTHORING.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("map", choices=authoring)
    versions = parser.add_mutually_exclusive_group()
    versions.add_argument("--outcome-only", action="store_true")
    versions.add_argument("--flexibility", action="store_true")
    args = parser.parse_args()
    layout = (
        json.loads((FLEXIBILITY_LAYOUTS / f"{args.map}.json").read_bytes())
        if args.flexibility
        else None
    )
    print(
        json.dumps(
            check(
                args.map,
                authoring[args.map],
                outcome_only=args.outcome_only,
                layout=layout,
            ),
            ensure_ascii=True,
        )
    )


if __name__ == "__main__":
    main()
