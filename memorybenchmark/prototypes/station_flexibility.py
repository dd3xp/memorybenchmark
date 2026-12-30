"""Measure same-type station choices using game feedback and public road costs."""

from collections import Counter
from dataclasses import replace

from .station_capability import transition
from .station_routes import shortest_route
from .unified_curriculum import FLEXIBILITY_PROTOCOL, single_type

ROUTE_MEASURE = "same-type-remaining-route-2"


def station_distances(design, start, reference):
    """Return the old distance and the strictly shorter stops, nearest first."""
    public = design["public"]
    type_id = public["locations"][reference]["station_type"]
    old_distance = shortest_route(design, start, reference)[1]
    peers = public["station_types"][type_id]["stations"]
    distances = sorted((shortest_route(design, start, stop)[1], stop) for stop in peers)
    return old_distance, {
        stop: distance for distance, stop in distances if distance < old_distance
    }


def station_credit(old_distance, best_distance, chosen_distance):
    """Fraction of available savings, with equal distances scoring equally."""
    if not 0 <= best_distance < old_distance or chosen_distance < best_distance:
        raise ValueError("Invalid saving or reference station cost")
    return max(0, old_distance - chosen_distance) / (old_distance - best_distance)


def _via(design, world, task, state, operation, legal, direct):
    via = {}
    for stop, distance in direct.items():
        after, feedback, _ = transition(
            design, task, world, replace(state, position=stop), {"type": "process"}
        )
        if feedback.get("operation_completed") != operation["operation"]:
            raise ValueError("An equivalent station rejected the reference operation")
        via[stop] = distance + legal.distance[after]
    return via


def observe(design, world, task, operation, trace, index, legal, prior):
    """Reproduce the v6 one-way diagnostic including its original selection rule."""
    row = {
        "task": operation["task"],
        "stage": operation["stage"],
        "material": operation["material"],
        "operation": operation["operation"],
        "reference": prior,
        "score": None,
    }
    if prior is None:
        return {**row, "status": "no_prior_success"}
    ready = operation["ready_event"]
    if ready is None:
        return {**row, "status": "not_ready"}
    state = trace[index[ready]].after
    old_station = prior["station"]
    old_distance, closer = station_distances(design, state.position, old_station)
    row.update(
        ready_event=ready, from_location=state.position, old_distance=old_distance
    )
    if not closer:
        return {**row, "status": "no_closer_same_type_station"}

    # The brief rewards the shortest complete itinerary. Keep the remaining
    # cost of each option visible alongside the one-way D4 score.
    via = _via(
        design,
        world,
        task,
        state,
        operation,
        legal,
        {old_station: old_distance, **closer},
    )
    best_distance = min(closer.values())
    row.update(
        closer_stations=[
            {"station": stop, "distance": d} for stop, d in closer.items()
        ],
        remaining_distance_via_station=via,
        nearest_saves_total_distance=any(
            d == best_distance and via[stop] < via[old_station]
            for stop, d in closer.items()
        ),
    )
    if operation["rejected_attempts"] or operation["progress_event"] is None:
        rejected = next(iter(operation["rejected_attempts"]), None)
        return {
            **row,
            "first_processing_event": rejected["event"] if rejected else None,
            "status": "first_choice_wrong_or_missing",
        }

    selected = operation["progress_station"]
    row.update(station=selected, first_processing_event=operation["progress_event"])
    locations = design["public"]["locations"]
    if locations[selected]["station_type"] != locations[old_station]["station_type"]:
        return {**row, "status": "correct_other_type"}
    distance = shortest_route(design, state.position, selected)[1]
    return {
        **row,
        "status": "scored",
        "selected_distance": distance,
        "score": 100 * station_credit(old_distance, best_distance, distance),
    }


def summarize(rows):
    counts = Counter(row["status"] for row in rows)
    geometry = [row for row in rows if "closer_stations" in row]
    scored = [row for row in rows if row["status"] == "scored"]
    return {
        "measure": FLEXIBILITY_PROTOCOL,
        "score": sum(row["score"] for row in scored) / len(scored) if scored else None,
        "repeat_operations": len(rows),
        "closer_station_opportunities": len(geometry),
        "operations_scored": len(scored),
        "switched_to_closer": sum(row["score"] > 0 for row in scored),
        "chose_nearest": sum(row["score"] == 100 for row in scored),
        "nearest_also_saves_total_distance": sum(
            row["nearest_saves_total_distance"] for row in geometry
        ),
        "outcomes": dict(counts),
        "rows": rows,
    }


def _best(costs):
    minimum = min(costs.values())
    return sorted(stop for stop, cost in costs.items() if cost == minimum)


def _verified_via(design, operation, direct):
    """After catalogue, try only earlier verified options for the next verification.

    At the next fixed milestone every choice rejoins the same state. Costs
    beyond it are constant, so neither future receipts nor choices are needed.
    """
    destination = operation["next_milestone"]
    return {
        stop: distance
        + min(
            shortest_route(design, stop, option)[1]
            + shortest_route(design, option, destination)[1]
            for option in operation["verified_next_stations"]
        )
        for stop, distance in direct.items()
    }


def route_choice(design, world, task, operation, trace, index, legal, prior):
    """Compare all equivalent next stops from the same observed ready state.

    Freeze the decision before the first attempt. Later errors and walking
    detours cannot change the value assigned to the chosen station.
    """
    row = {
        "task": operation["task"],
        "stage": operation["stage"],
        "material": operation["material"],
        "operation": operation["operation"],
        "reference": prior,
        "score": None,
    }
    if prior is None:
        return {**row, "status": "no_prior_success"}
    ready = operation["ready_event"]
    if ready is None:
        return {**row, "status": "not_ready"}
    state = trace[index[ready]].after
    old = prior["station"]
    public = design["public"]
    group = public["locations"][old]["station_type"]
    direct = {
        stop: shortest_route(design, state.position, stop)[1]
        for stop in public["station_types"][group]["stations"]
    }
    via = _via(design, world, task, state, operation, legal, direct)
    best = min(via.values())
    best_stops = _best(via)
    nearest = min(direct.values())
    saving = via[old] - best
    first_error = next(iter(operation["rejected_attempts"]), None)
    selected = first_error["station"] if first_error else operation["progress_station"]
    row.update(
        ready_event=ready,
        from_location=state.position,
        first_processing_event=(
            first_error["event"] if first_error else operation["progress_event"]
        ),
        station=selected,
        direct_distances=direct,
        remaining_distance_via_station=via,
        best_stations=best_stops,
        full_information_saving=saving,
        nearest_can_be_optimal=any(direct[stop] == nearest for stop in best_stops),
    )
    if "verified_next_stations" in operation:
        if not operation["verified_next_stations"]:
            return {**row, "status": "no_verified_continuation"}
        row["next_milestone"] = operation["next_milestone"]
        row["verified_next_stations"] = operation["verified_next_stations"]
        if not single_type(design):
            verified = _verified_via(design, operation, direct)
            row["verified_cost_to_milestone"] = verified
            if _best(verified) != best_stops:
                return {**row, "status": "ambiguous_continuation"}
    row["available_saving"] = saving
    if not saving:
        return {**row, "status": "reference_already_optimal"}
    # Only the first action can reveal a choice among the verified replicas.
    # A successful retry after feedback must not enter either score or count.
    if first_error:
        return {**row, "status": "first_choice_wrong"}
    if selected is None:
        return {**row, "status": "no_attempt"}
    if selected not in via:
        return {**row, "status": "correct_other_type"}
    # With one possible type, a demonstrated continuation is the entire legal set.
    fraction = station_credit(via[old], best, via[selected])
    if verified := row.get("verified_cost_to_milestone"):
        fraction = min(
            fraction,
            station_credit(verified[old], min(verified.values()), verified[selected]),
        )
    return {
        **row,
        "status": "scored",
        "saving": via[old] - via[selected],
        "score": 100 * fraction,
    }


def summarize_routes(rows, one_way):
    opportunities = [row for row in rows if row.get("available_saving", 0) > 0]
    scored = [row for row in opportunities if row["status"] == "scored"]
    score = sum(row["score"] for row in scored) / len(scored) if scored else None
    return {
        "measure": ROUTE_MEASURE,
        "score": score,
        "repeat_operations": len(rows),
        "full_information_opportunities": sum(
            row.get("full_information_saving", 0) > 0 for row in rows
        ),
        "route_opportunities": len(opportunities),
        "operations_scored": len(scored),
        "same_type_choices": len(scored),
        "conditional_score": score,
        "chose_best": sum(row["score"] == 100 for row in scored),
        "saved_distance": sum(row["score"] > 0 for row in scored),
        "nearest_conflicts": sum(not row["nearest_can_be_optimal"] for row in scored),
        "outcomes": dict(Counter(row["status"] for row in rows)),
        "one_way": summarize(one_way),
        "rows": rows,
    }
