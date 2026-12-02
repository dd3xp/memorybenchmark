"""Offline paired trajectory measures for the cartography benchmarks."""

from collections import defaultdict
from itertools import groupby, pairwise, product

from . import station_composition as composition
from . import station_interfaces as interfaces
from .composition_lab import plans
from .station_capability import region_matches, task_stages
from .station_knowledge import supports
from .station_routes import shortest_route


CONDITIONS = ("retain", "clear")
DISTANCE_COMPONENTS = {
    "chosen_stations": "extra_from_successful_station_choice",
    "extra_stops": "extra_from_processing_and_survey_stops",
    "walking_between_stops": "extra_on_the_walk_between_stops",
}


def _distance(design, stops):
    return sum(shortest_route(design, a, b)[1] for a, b in pairwise(stops))


def _operator(design, station):
    return design["public"]["locations"][station].get("station_type", station)


def _interface_rule(outcome):
    return (
        outcome.material,
        outcome.station,
        outcome.operation,
        outcome.input_format,
        outcome.output_format,
        outcome.processing_seal or outcome.delivery_condition,
    )


def _available_routes(design, world, stage):
    """Map each compatible processing chain to its physical station choices."""
    material = stage["required_kind"]
    stations_by_type = defaultdict(list)
    for station, data in design["public"]["locations"].items():
        if data["kind"] == "station" and region_matches(design, stage, station):
            stations_by_type[_operator(design, station)].append(station)

    if interfaces.enabled(design):
        item = interfaces.item(stage)
        routes = {}
        for chain in plans(world, item):
            available = [stations_by_type[operator] for operator in chain]
            if not all(available):
                continue
            fmt, rules = item.input_format, []
            for operator in chain:
                outcome = world.process(
                    operator, material, fmt, compare_seals=world.compares_seals(item)
                )
                rules.append(_interface_rule(outcome))
                fmt = outcome.output_format
            routes[tuple(rules)] = available
        return routes

    requirements = (
        composition.requirements(stage)
        if composition.enabled(design)
        else [stage.get("requirement", "process")]
    )
    choices = []
    for operation in requirements:
        compatible = defaultdict(list)
        for operator, stations in stations_by_type.items():
            for station in stations:
                if supports(world[station], material, operation):
                    compatible[material, operator, operation].append(station)
        choices.append(compatible)
    return {
        chain: [options[rule] for options, rule in zip(choices, chain)]
        for chain in product(*(options.keys() for options in choices))
    }


def _delivered_rules(design, event):
    feedback = event["feedback"]
    if feedback["kind"] == "processing_outcome" and feedback["result"] == "processed":
        yield _interface_rule(interfaces.outcome_from_feedback(feedback))
    elif feedback["kind"] == "station_information":
        capability = feedback["capability"]
        materials = [capability] if isinstance(capability, str) else capability
        for material in materials:
            yield (
                material,
                _operator(design, event["location"]),
                feedback.get("requirement", "process"),
            )


def _scope(stage):
    fields = (
        "required_kind",
        "requirement",
        "required_region",
        "input_state",
        "input_format",
        "output_state",
        "goal",
        "delivery_condition",
    )
    return tuple(stage.get(field) for field in fields)


def _acquisitions(nodes, edges, stage):
    acquired = [
        event["event_id"]
        for event in nodes
        if event["state_before"].get("stage", 0) == stage
        and event["feedback"].get("raw_collected")
    ]
    acquired.extend(
        edge["id"]
        for edge in edges
        if edge["state_before"].get("stage", 0) == stage
        and not edge["state_before"]["raw"]
        and edge["state_after"]["raw"]
    )
    return sorted(acquired)


def _reaches_product(event, stage):
    before, after = event["state_before"], event["state_after"]
    return after.get("stage", 0) > stage or (
        not before["processed"] and after["processed"]
    )


def _processing_attempt(design, event, allowed):
    feedback = event["feedback"]
    operator = _operator(design, event["location"])
    rules = list(_delivered_rules(design, event))
    rule = next(
        (key for key in rules if key in allowed and feedback["result"] == "processed"),
        None,
    )
    # An operation may succeed locally while delivering the wrong material state.
    return {
        "event": event["event_id"],
        "station": event["location"],
        "station_type": operator,
        "result": feedback["result"],
        "rule": rule,
        "error": (
            (
                operator,
                feedback.get("requirement", "process"),
                feedback.get("input_format"),
                feedback.get("station_region"),
                feedback["result"],
            )
            if rule is None
            else None
        ),
        "state_preserved": event["state_before"] == event["state_after"],
    }


def _project_phase(design, phase, nodes, edges, acquisitions, end, routes, evidence):
    """Keep a row for every planned phase, including ones never entered."""
    index = phase["stage"] - 1
    origin, destination = phase["origin"], phase["destination"]
    start = acquisitions[0] if acquisitions else None
    allowed = {rule for chain in routes for rule in chain}
    operations = [
        event
        for event in nodes
        if start is not None
        and event["event_id"] > start
        and event["state_before"].get("stage", 0) == index
        and event["action"]["type"] == "process"
    ]
    finish = next(
        (event["event_id"] for event in operations if _reaches_product(event, index)),
        None,
    )
    attempts = [
        _processing_attempt(design, event, allowed)
        for event in operations
        if finish is None or event["event_id"] <= finish
    ]
    successful = []
    if finish is not None:
        last_acquisition = max(event for event in acquisitions if event < finish)
        successful = [
            attempt
            for attempt in attempts
            if attempt["event"] > last_acquisition and attempt["rule"] is not None
        ]
        if tuple(attempt["rule"] for attempt in successful) not in routes:
            raise ValueError("Completed product has no compatible processing chain")
    refreshed = [
        event
        for attempt in successful
        for event in evidence.get(attempt["rule"], ())
        if event < attempt["event"]
    ]

    route_complete = start is not None and finish is not None and end is not None
    if route_complete and finish >= end:
        raise ValueError("A route reaches its end before completing the product")
    actual_edges = [
        edge
        for edge in edges
        if start is not None
        and edge["id"] > start
        and (end is None or edge["id"] <= end)
    ]
    actual = sum(edge["weight"] for edge in actual_edges) if start is not None else None
    shortest = min(
        _distance(design, [origin, *stations, destination])
        for choices in routes.values()
        for stations in product(*choices)
    )
    stops = [
        (event["event_id"], event["location"])
        for event in nodes
        if route_complete
        and start < event["event_id"] < end
        and event["action"]["type"] in ("process", "inspect", "survey")
    ]
    components = {key: None for key in DISTANCE_COMPONENTS.values()}
    via_stops = None
    if route_complete:
        if origin != destination or actual_edges:
            if (
                not actual_edges
                or actual_edges[0]["source"] != origin
                or actual_edges[-1]["target"] != destination
            ):
                raise ValueError("Completed graph does not join its fixed milestones")
        chosen = _distance(
            design,
            [origin, *[operation["station"] for operation in successful], destination],
        )
        via_stops = _distance(
            design, [origin, *[place for _, place in stops], destination]
        )
        if not actual >= via_stops >= chosen >= shortest:
            raise ValueError("Observed walk and shortest-route decomposition disagree")
        components = {
            "extra_from_successful_station_choice": chosen - shortest,
            "extra_from_processing_and_survey_stops": via_stops - chosen,
            "extra_on_the_walk_between_stops": actual - via_stops,
        }
    return {
        **phase,
        "start_event": start,
        "product_event": finish,
        "end_event": end if route_complete else None,
        "product_complete": finish is not None,
        "route_complete": route_complete,
        "shortest": shortest,
        "actual": actual,
        "extra_distance": actual - shortest if route_complete else None,
        **components,
        "walk_event_ids": [edge["id"] for edge in actual_edges],
        "attempts": attempts,
        "successful_processing": successful,
        "matching_feedback_before_successful_operations": sorted(set(refreshed)),
        "reacquired_material": len(acquisitions) > 1,
        "stops": stops,
        "distance_via_processing_and_survey_stops": via_stops,
    }


def project_stream(design, world_id, task_graphs):
    """Attach frozen goals and trace evidence to each phase of the task stream."""
    world = (
        interfaces.world(design)
        if interfaces.enabled(design)
        else design["private_worlds"][world_id]
    )
    roads = {frozenset((a, b)): cost for a, b, cost in design["public"]["edges"]}
    earlier_feedback, earlier_success = {}, {}
    earlier_completed_chains = set()
    seen_scopes = set()
    seen_targets = set()
    rows = []
    for order, (task_id, graph) in enumerate(task_graphs, 1):
        task = design["tasks"][task_id]
        stages = task_stages(task)
        nodes = sorted(graph["node_events"], key=lambda event: event["event_id"])
        edges = sorted(graph["edges"], key=lambda edge: edge["id"])
        if not all(
            edge["kind"] == "commute"
            and roads.get(frozenset((edge["source"], edge["target"]))) == edge["weight"]
            for edge in edges
        ) or any(a["target"] != b["source"] for a, b in pairwise(edges)):
            raise ValueError(f"Invalid walking edges in {task_id}")
        if len(
            {event["event_id"] for event in nodes} | {edge["id"] for edge in edges}
        ) != len(nodes) + len(edges):
            raise ValueError(f"Duplicate graph events in {task_id}")
        evidence = defaultdict(list)
        for event in nodes:
            for key in _delivered_rules(design, event):
                evidence[key].append(event["event_id"])
        starts = [_acquisitions(nodes, edges, index) for index in range(len(stages))]
        submit = next(
            (
                event["event_id"]
                for event in nodes
                if event["feedback"]["kind"] == "submitted"
            ),
            None,
        )
        completed = []
        for index, stage in enumerate(stages):
            origin = stage["target"]
            if index + 1 == len(stages):
                destination, end = task["submit_at"], submit
            else:
                destination = stages[index + 1]["target"]
                end = starts[index + 1][0] if starts[index + 1] else None
            routes = _available_routes(design, world, stage)
            if not routes:
                raise ValueError(
                    f"No compatible processing route for {task_id} phase {index + 1}"
                )
            known = next(
                (
                    chain
                    for chain in routes
                    if all(key in earlier_feedback for key in chain)
                ),
                (),
            )
            learned = [
                chain
                for chain in routes
                if all(key in earlier_success for key in chain)
            ]
            scope = _scope(stage)
            target_key = (scope, origin)
            phase = {
                "task": task_id,
                "task_number": order,
                "stage": index + 1,
                "scope": scope,
                "material": stage["required_kind"],
                "origin": origin,
                "destination": destination,
                "earlier_matching_feedback": [earlier_feedback[key] for key in known],
                "earlier_successful_chains": [
                    [earlier_success[key] for key in chain] for chain in learned
                ],
                "first_scheduled_use_at_target": target_key not in seen_targets,
                "first_new_composition": (
                    scope not in seen_scopes
                    and bool(learned)
                    and all(
                        len(chain) > 1 and chain not in earlier_completed_chains
                        for chain in routes
                    )
                ),
            }
            row = _project_phase(
                design, phase, nodes, edges, starts[index], end, routes, evidence
            )
            rows.append(row)
            seen_scopes.add(scope)
            seen_targets.add(target_key)
            if row["product_complete"]:
                completed.append(row["successful_processing"])
        for rule, events in evidence.items():
            earlier_feedback[rule] = {
                "task": task_id,
                "event": events[-1],
                "rule": rule,
            }
        for chain in completed:
            earlier_completed_chains.add(tuple(attempt["rule"] for attempt in chain))
            for attempt in chain:
                earlier_success.setdefault(
                    attempt["rule"], {"task": task_id, **attempt}
                )
    return rows


def _paired_rates(pairs, field):
    count = len(pairs)
    totals = {side: sum(pair[side][field] for pair in pairs) for side in CONDITIONS}
    return {
        "pairs": count,
        **{
            side: {
                "count": totals[side],
                "total": count,
                "percent": 100 * totals[side] / count if count else None,
            }
            for side in CONDITIONS
        },
        "retain_minus_clear_pp": (
            100 * (totals["retain"] - totals["clear"]) / count if count else None
        ),
    }


def _paired_distance(pairs, field="extra_distance"):
    comparable = [
        pair
        for pair in pairs
        if all(pair[side][field] is not None for side in CONDITIONS)
    ]
    retain, clear = (
        sum(case[side][field] for case in comparable) for side in CONDITIONS
    )
    return {
        "pairs_with_distance": len(comparable),
        "retain": retain if comparable else None,
        "clear": clear if comparable else None,
        "saved": clear - retain if comparable else None,
        "percent_saved": 100 * (clear - retain) / clear if clear else None,
    }


def _headroom_score(improvement, remaining):
    return 100 * max(0, improvement) / remaining if remaining else None


def _rate_score(rates):
    baseline = rates["clear"]
    return _headroom_score(
        rates["retain"]["count"] - baseline["count"],
        baseline["total"] - baseline["count"],
    )


def _learning(pairs):
    return {
        "product_completion": _paired_rates(pairs, "product_complete"),
        "route_completion": _paired_rates(pairs, "route_complete"),
        "excess_distance": _paired_distance(pairs),
        "distance_components": {
            name: _paired_distance(pairs, field)
            for name, field in DISTANCE_COMPONENTS.items()
        },
    }


def _retention(pairs):
    eligible = []
    for pair in pairs:
        chains = pair["retain"]["earlier_successful_chains"]
        if not chains:
            continue
        allowed = {tuple(event["rule"] for event in chain) for chain in chains}
        eligible.append(pair)
        for side in CONDITIONS:
            phase = pair[side]
            actual = tuple(event["rule"] for event in phase["successful_processing"])
            phase["direct_reuse"] = (
                phase["product_complete"]
                and actual in allowed
                and len(phase["attempts"]) == len(actual)
                and not phase["matching_feedback_before_successful_operations"]
                and not phase["reacquired_material"]
            )
    return {
        "direct_reuse": _paired_rates(eligible, "direct_reuse"),
        "product_completion": _paired_rates(eligible, "product_complete"),
        "excess_distance": _paired_distance(eligible),
    }


def _correction(design, pairs):
    eligible, unmatched, next_phase = [], [], {}
    for _, task in groupby(
        reversed(pairs), key=lambda pair: pair["retain"]["task_number"]
    ):
        phases = list(task)
        for pair in phases:
            row = pair["retain"]
            errors = [
                {"task": row["task"], "stage": row["stage"], **attempt}
                for attempt in row["attempts"]
                if attempt["error"] is not None
            ]
            later = next_phase.get(row["scope"])
            if later is None:
                unmatched.extend(errors)
            elif errors:
                later.setdefault("earlier_errors", []).extend(errors)
        for pair in phases:
            next_phase[pair["retain"]["scope"]] = pair

    for pair in pairs:
        if "earlier_errors" not in pair:
            continue
        eligible.append(pair)
        old_errors = {event["error"] for event in pair["earlier_errors"]}
        for side in CONDITIONS:
            row = pair[side]
            repeats = [
                attempt for attempt in row["attempts"] if attempt["error"] in old_errors
            ]
            row["repeated_old_errors"] = repeats
            row["corrected"] = row["product_complete"] and not repeats
            row["removable_repeat_stop_distance"] = None
            if row["route_complete"]:
                remove = {
                    event["event"] for event in repeats if event["state_preserved"]
                }
                kept = [
                    location for event, location in row["stops"] if event not in remove
                ]
                row["removable_repeat_stop_distance"] = row[
                    "distance_via_processing_and_survey_stops"
                ] - _distance(design, [row["origin"], *kept, row["destination"]])
    return {
        "correction": _paired_rates(eligible, "corrected"),
        "product_completion": _paired_rates(eligible, "product_complete"),
        "repeated_actions": {
            side: sum(len(pair[side]["repeated_old_errors"]) for pair in eligible)
            for side in CONDITIONS
        },
        "removable_repeat_stop_distance": _paired_distance(
            eligible, "removable_repeat_stop_distance"
        ),
        "errors_without_later_opportunity": unmatched,
    }


def score_pair(design, retain, clear):
    pairs = []
    for left, right in zip(retain, clear, strict=True):
        if any(
            left[key] != right[key]
            for key in ("task", "stage", "scope", "origin", "destination", "shortest")
        ):
            raise ValueError("Trajectory phases differ from the matched plan")
        pairs.append({"retain": dict(left), "clear": dict(right)})
    known = [pair for pair in pairs if pair["retain"]["earlier_matching_feedback"]]
    d1, d2, d3 = _learning(known), _retention(pairs), _correction(design, pairs)
    distance = d1["excess_distance"]
    return {
        "planned_phases": len(pairs),
        "all_phase_products": _paired_rates(pairs, "product_complete"),
        "normalized_scores": {
            "d1": _headroom_score(distance["saved"], distance["clear"]),
            "d2": _rate_score(d2["direct_reuse"]),
            "d3": _rate_score(d3["correction"]),
        },
        "d1": {
            **d1,
            "first_use_at_target": _learning(
                [
                    pair
                    for pair in known
                    if pair["retain"]["first_scheduled_use_at_target"]
                ]
            ),
            "first_new_composition": _learning(
                [pair for pair in known if pair["retain"]["first_new_composition"]]
            ),
        },
        "d2": d2,
        "d3": d3,
        "paired_phases": pairs,
    }
