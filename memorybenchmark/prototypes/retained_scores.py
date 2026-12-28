"""Graph-based scoring for the outcome-only, three-station curriculum."""

from collections import Counter
from itertools import pairwise, product
from statistics import fmean

from .station_composition import OPERATIONS, requirements
from .station_routes import shortest_route


PROTOCOL = "retained-state-trajectories-8"


def average(rows, field="score"):
    scores = [row[field] for row in rows if row[field] is not None]
    if not all(0 <= score <= 100 for score in scores):
        raise ValueError("Invalid retained trajectory score")
    return fmean(scores) if scores else None


def repeat_success(operations):
    """Use planned appearances, independently of the evidence-conditioned metrics."""
    seen = Counter()
    correct = denominator = 0
    for row in operations:
        key = row["material"], row["operation"]
        seen[key] += 1
        if seen[key] > 1:
            denominator += 1
            correct += int(
                row["progress_event"] is not None and not row["rejected_attempts"]
            )
    return {
        "correct": correct,
        "denominator": denominator,
        "rate": correct / denominator if denominator else None,
    }


def chain_stations(design, stage, verified):
    """Only station types demonstrated before this commission enter the planner."""
    types = design["public"]["station_types"]
    return [
        [
            stop
            for group in verified.get((stage["required_kind"], op), {})
            for stop in types[group]["stations"]
        ]
        for op in requirements(stage)
    ]


def stop_distance(design, stops):
    return sum(shortest_route(design, a, b)[1] for a, b in pairwise(stops))


def transfer(design, phase, row, known_stations):
    """D1. Project the chosen processing stops onto shortest walks.

    Fix the end at the next survey or submission. The game charges each
    stationary action one unit, even for a rejection along a shortest road.
    """
    if not all(known_stations):
        raise ValueError("Transfer requires earlier evidence for the whole goal")
    known_distance = min(
        stop_distance(design, [phase["origin"], *chain, phase["destination"]])
        for chain in product(*known_stations)
    )
    row["verified_route_distance"] = known_distance
    row["score"] = 0.0
    row["including_walk_score"] = 0.0
    if not row["complete"]:
        return
    required = len(phase["successful_processing"]) + 1
    # A newly discovered shortcut can improve on every previously demonstrated
    # chain. Its saving cannot offset rejection costs or yield more than 100.
    chosen = phase["shortest"] + phase["extra_from_successful_station_choice"]
    minimum = min(known_distance, chosen) + required
    via = phase["distance_via_processing_and_survey_stops"] + len(phase["stops"]) + 1
    cost = row["route_cost"]
    actual = cost["distance"] + cost["actions"] - len(phase["walk_event_ids"])
    if not 0 < minimum <= via <= actual:
        raise ValueError("Inconsistent phase stop and route costs")
    row.update(
        score=100 * minimum / via,
        including_walk_score=100 * minimum / actual,
        cost_via_stops=via,
        minimum_cost=minimum,
        extra_from_station_choice=chosen + required - minimum,
        extra_from_stops=via - chosen - required,
        extra_from_walking=actual - via,
    )


def trial_burden(design, row):
    """Remove only rejected processing stops, holding the two endpoints fixed."""
    rejected = [attempt["station"] for attempt in row["rejected_attempts"]]
    start, end = row["start_location"], row["progress_station"]
    if end is None:
        # A censored trial has no observed successful endpoint.
        return {"rejections": len(rejected), "detour": None, "cost": None}
    via = stop_distance(design, [start, *rejected, end])
    detour = via - shortest_route(design, start, end)[1]
    if detour < 0:
        raise ValueError("Rejected processing stops undercut the shortest walk")
    return {
        "rejections": len(rejected),
        "detour": detour,
        "cost": len(rejected) + detour,
    }


def attach_history(design, operations, verified):
    """Record positive evidence per atomic rule, including partial chains.

    Commit the task's successes together, after all decisions were read.
    """
    pending = []
    for row in operations:
        key = row["material"], row["operation"]
        known = verified.get(key, {})
        row["planned_input"] = next(
            state for state, op in OPERATIONS.items() if op == row["operation"]
        )
        if row["input"] is not None and row["input"] != row["planned_input"]:
            raise ValueError(
                "Observed processing input differs from the planned operation"
            )
        row["prior_verified_types"] = sorted(known)
        row["earlier_operation_available"] = bool(known)
        row["trial_burden"] = trial_burden(design, row)
        station = row["progress_station"]
        if station is None:
            continue
        group = design["public"]["locations"][station]["station_type"]
        row["previous_use"] = known.get(group)
        event = {
            "task": row["task"],
            "event": row["progress_event"],
            "station": station,
            "station_type": group,
            "rule": (row["material"], group, row["operation"]),
        }
        pending.append((key, group, event))
    for key, group, event in pending:
        verified.setdefault(key, {}).setdefault(group, event)


def reuse(row):
    """D2. Charge extra trial time against one verified processing action."""
    if row["progress_event"] is None:
        return "no_progress", 0.0
    if row["previous_use"] is None:
        if not row["rejected_attempts"]:
            return "new_valid_type", None
        return "new_type_after_rejection", 0.0
    cost = row["trial_burden"]["cost"]
    return ("after_rejection" if cost else "direct"), 100 / (1 + cost)


def correction(pair):
    """D3. A repeated invalid type disqualifies a correction, even at a new site."""
    earlier, later = pair["earlier"], pair["later"]
    if later["progress_event"] is None:
        return "no_progress", 0.0
    if pair["repeated_rejection_events"]:
        return "repeated_error", 0.0
    old, new = earlier["trial_burden"], later["trial_burden"]
    if not new["rejections"]:
        return "clean", 100.0
    if old["cost"] is None:
        return "incomplete_reference", None
    # A shorter trip to equally many wrong stations is not error correction.
    reduction = min(
        1 - new["rejections"] / old["rejections"],
        1 - new["cost"] / old["cost"],
    )
    if reduction <= 0:
        return "no_reduction", 0.0
    return "partial", 100 * reduction


def evaluability(planned, eligible, scored, materials):
    """Separate scheduled evidence, witnessed opportunities and usable rows.

    A real zero contributes evidence. Missing rows never adjust the score.
    """
    if not 0 <= materials <= scored <= eligible <= planned:
        raise ValueError("Inconsistent retained scoring evidence counts")
    return {
        "planned": planned,
        "eligible": eligible,
        "scored": scored,
        "coverage": scored / planned if planned else None,
        "conditional_coverage": scored / eligible if eligible else None,
        "materials_scored": materials,
    }


def summarize(report, *, planned_transfers):
    d1, d2, d3 = report["d1"], report["d2"], report["d3"]
    d1["score"] = average(d1["rows"])
    d1["including_walk_score"] = average(d1["rows"], "including_walk_score")
    d1["new_combination"] = subset(d1["rows"], True)
    d1["other_transfer"] = subset(d1["rows"], False)
    for group, measure in ((d2, reuse), (d3, correction)):
        for row in group["rows"]:
            row["status"], row["score"] = measure(row)
        group["score"] = average(group["rows"])
        group["scored"] = sum(row["score"] is not None for row in group["rows"])
        group["outcomes"] = dict(Counter(row["status"] for row in group["rows"]))
    repeats = report["repeat_first_choice_success"]["denominator"]
    d4 = report["d4"]
    if d4["repeat_operations"] != repeats:
        raise ValueError("D4 must account for every planned repeat")
    # On 1.2 maps each repeat is paired with its preceding atomic appearance.
    # D3 has evidence only if that earlier appearance produced a rejection.
    pools = {
        "d1": (planned_transfers, d1["eligible_phases"]),
        "d2": (repeats, d2["eligible_operations"]),
        "d3": (repeats, d3["reencounters"]),
        "d4": (repeats, d4["route_opportunities"]),
    }
    report["normalized_scores"] = {key: report[key]["score"] for key in pools}
    report["sample_sizes"] = {}
    report["evaluability"] = {}
    for key, (planned, eligible) in pools.items():
        rows = report[key]["rows"]
        scorable = [row for row in rows if row["score"] is not None]
        if key == "d4" and len(scorable) != d4["operations_scored"]:
            raise ValueError(
                "D4 evidence must contain only first-choice same-type decisions"
            )
        report["sample_sizes"][key] = len(scorable)
        sensitivity = material_sensitivity(scorable)
        report[key]["material_sensitivity"] = sensitivity
        report["evaluability"][key] = evaluability(
            planned, eligible, len(scorable), sensitivity["materials_scored"]
        )


def material_sensitivity(rows):
    """Describe concentration within one history. These are not confidence limits."""

    def material(row):
        return row.get("later", row)["material"]

    kinds = {material(row) for row in rows}
    omitted = {
        kind: average([row for row in rows if material(row) != kind])
        for kind in sorted(kinds)
    }
    estimates = [score for score in omitted.values() if score is not None]
    return {
        "materials_scored": len(kinds),
        "omit_one_min": min(estimates, default=None),
        "omit_one_max": max(estimates, default=None),
        "by_omitted_material": omitted,
    }


def subset(rows, combined):
    selected = [row for row in rows if row["new_combination"] == combined]
    return {"phases": len(selected), "score": average(selected)}
