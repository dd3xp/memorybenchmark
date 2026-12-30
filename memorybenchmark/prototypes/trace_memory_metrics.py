"""Retained-stream metrics from chronological states and game feedback."""

from collections import defaultdict
from statistics import median

from . import station_composition as composition
from . import station_interfaces as interfaces
from . import station_flexibility as flexibility
from . import retained_scores, single_type_scores
from .station_capability import map_world, task_stages
from .trajectory_scores import _available_routes, _delivered_rules, project_stream
from .trajectory_state import LegalGoalCosts, cost, read_trace
from .unified_curriculum import (
    FLEXIBILITY_PROTOCOL,
    PROTOCOL as UNIFIED_CURRICULUM,
    single_type,
)


PROTOCOL = "retained-state-trajectories-5"
DIAGNOSTIC_PROTOCOL = "retained-state-trajectories-4"
FLEXIBILITY_REPORT_PROTOCOL = "retained-state-trajectories-6"


def fact_keys(design, edge):
    record = {"feedback": edge.feedback, "location": edge.before.position}
    yield from _delivered_rules(design, record)
    feedback = edge.feedback
    if feedback["kind"] == "processing_outcome" and feedback["result"] != "processed":
        if composition.outcome_only(design):
            yield ("rejected-processing", *composition.outcome_key(feedback))
        else:
            yield (
                "rejected-interface",
                feedback["station_type"],
                feedback["required_kind"],
                feedback["requirement"],
                feedback.get("input_format"),
                feedback["result"],
            )


def unproductive_loops(design, trace, known):
    """Erase disjoint cycles returning to the same state without new feedback."""
    if not trace:
        return []
    states = [trace[0].before]
    positions = {states[0]: 0}
    walk, loops = [], []
    for edge in trace:
        facts = set(fact_keys(design, edge)) - known
        if facts:
            known.update(facts)
            positions, states, walk = {edge.after: 0}, [edge.after], []
            continue
        walk.append(edge)
        if edge.after not in positions:
            positions[edge.after] = len(states)
            states.append(edge.after)
            continue
        first = positions[edge.after]
        cycle = walk[first:]
        loops.append(
            {
                "events": [step.event for step in cycle],
                "actions": len(cycle),
                "distance": sum(step.distance for step in cycle),
                "location": edge.after.position,
                "stage": edge.after.stage + 1,
                "stationary": all(step.action != "move" for step in cycle),
            }
        )
        for state in states[first + 1 :]:
            del positions[state]
        del states[first + 1 :]
        del walk[first:]
    return loops


def task_segment(trace, index, beginning, end=None):
    if beginning is None:
        return []
    last = index[end] + 1 if end is not None else len(trace)
    return trace[index[beginning] + 1 : last]


def metrics_for_segment(trace, index, beginning, end, reference):
    if beginning is None:
        return None
    return cost(
        task_segment(trace, index, beginning, end),
        start=trace[index[beginning]].after,
        distances=reference.distance,
        actions=reference.actions,
    )


def input_at(design, stage, state):
    if interfaces.enabled(design):
        return interfaces.current_format(stage, state)
    return state.material_state or stage.get("input_state") or "raw"


def operations_for_phase(design, fixture, stage, phase, trace, index, ref):
    routes = _available_routes(design, fixture, stage)
    sequences = {tuple(rule[2] for rule in chain) for chain in routes}
    if len(sequences) != 1:
        raise ValueError("Cannot assign operation-level metrics to an ambiguous goal")
    known_rules = {
        tuple(event["rule"]): event
        for chain in phase["earlier_successful_chains"]
        for event in chain
    }
    attempts = phase["attempts"]
    ready = phase["start_event"]
    for operation in next(iter(sequences)):
        allowed = {rule for chain in routes for rule in chain if rule[2] == operation}
        matched = [
            attempt
            for attempt in attempts
            if ready is not None
            and attempt["event"] > ready
            and trace[index[attempt["event"]]].feedback.get("requirement", "process")
            == operation
        ]
        accepted = next(
            (attempt for attempt in matched if attempt["rule"] is not None), None
        )
        end = accepted["event"] if accepted else None
        rejected = []
        for attempt in matched:
            if attempt["rule"] is not None or (
                end is not None and attempt["event"] >= end
            ):
                continue
            edge = trace[index[attempt["event"]]]
            candidates = fact_keys(design, edge)
            actual_rule = next(
                (rule for rule in candidates if rule[0] == phase["material"]), None
            )
            rejected.append(
                {
                    **attempt,
                    "input": input_at(design, stage, edge.before),
                    "observed_rule": actual_rule,
                    "required_region": stage.get("required_region"),
                }
            )
        prefix = task_segment(trace, index, ready, end)
        prefix_cost = metrics_for_segment(trace, index, ready, end, ref)
        used_rule = tuple(accepted["rule"]) if accepted else None
        recited = [
            edge.event
            for edge in (prefix[:-1] if end is not None else prefix)
            if used_rule is not None and used_rule in fact_keys(design, edge)
        ]
        first_rejected = rejected[0]["event"] if rejected else None
        recovery = None
        if first_rejected is not None:
            fault = index[first_rejected]
            recovery = cost(
                trace[fault : index[end] + 1 if end is not None else len(trace)],
                start=trace[fault].before,
                distances=ref.distance,
                actions=ref.actions,
            )
        yield {
            "task": phase["task"],
            "task_number": phase["task_number"],
            "stage": phase["stage"],
            "scope": phase["scope"],
            "material": phase["material"],
            "operation": operation,
            "ready_event": ready,
            "progress_event": end,
            "start_location": (
                trace[index[ready]].after.position if ready is not None else None
            ),
            "progress_station": accepted["station"] if accepted else None,
            "previous_use": known_rules.get(used_rule),
            "matching_feedback_before_use": recited,
            "reacquisition_events": [
                edge.event for edge in prefix if edge.action == "survey"
            ],
            "earlier_chain_available": bool(known_rules),
            "input": (
                input_at(design, stage, trace[index[ready]].after)
                if ready is not None
                else None
            ),
            "allowed_rules": sorted(allowed, key=repr),
            "required_region": stage.get("required_region"),
            "rejected_attempts": rejected,
            "prefix": prefix_cost,
            "recovery": recovery,
        }
        ready = end


def corrections(operations):
    """Match a rejection at the next occurrence where the same choice is still invalid."""
    by_task = defaultdict(list)
    for row in operations:
        by_task[row["task_number"]].append(row)
    unresolved, matches = defaultdict(list), []
    for rows in by_task.values():
        next_failures = defaultdict(list)
        for later in rows:
            key = (later["material"], later["operation"])
            valid = set(later["allowed_rules"])
            waiting = []
            for earlier in unresolved[key]:
                eligible = [
                    attempt
                    for attempt in earlier["rejected_attempts"]
                    if attempt["input"] == later.get("planned_input", later["input"])
                    and attempt["observed_rule"] not in valid
                    and (
                        attempt["result"] != "wrong_region"
                        or attempt["required_region"] == later["required_region"]
                    )
                ]
                if not eligible:
                    waiting.append(earlier)
                    continue
                rejected = {rejection_identity(a) for a in eligible}
                repeated = [
                    a
                    for a in later["rejected_attempts"]
                    if rejection_identity(a) in rejected
                ]
                complete = (
                    earlier["progress_event"] is not None
                    and later["progress_event"] is not None
                )
                matches.append(
                    {
                        "earlier": earlier,
                        "later": later,
                        "earlier_eligible_rejection_events": [
                            a["event"] for a in eligible
                        ],
                        "repeated_rejection_events": [a["event"] for a in repeated],
                        "excess_actions_saved": (
                            earlier["prefix"]["excess_actions"]
                            - later["prefix"]["excess_actions"]
                            if complete
                            else None
                        ),
                        "excess_distance_saved": (
                            earlier["prefix"]["excess_distance"]
                            - later["prefix"]["excess_distance"]
                            if complete
                            else None
                        ),
                    }
                )
            unresolved[key] = waiting
            if later["rejected_attempts"]:
                next_failures[key].append(later)
        for key, failures in next_failures.items():
            unresolved[key].extend(failures)
    return matches, sum(map(len, unresolved.values()))


def rejection_identity(attempt):
    site = (
        attempt["station"]
        if attempt["result"] == "wrong_region"
        else attempt["station_type"]
    )
    return site, attempt["input"], attempt["result"], attempt["observed_rule"]


def load_pairs(tasks, measure):
    """Describe whole-task differences at contrasting observed memory loads."""
    ordered = sorted(tasks, key=lambda row: (row[measure], row["task_number"]))
    half = len(ordered) // 2
    pool = ordered[:half]
    pairs = []
    for heavy in reversed(ordered[-half:]) if half else []:
        comparable = [
            light
            for light in pool
            if light["profile"] == heavy["profile"] and light[measure] < heavy[measure]
        ]
        if not comparable:
            continue
        light = min(
            comparable,
            key=lambda row: (
                abs(row["reference_actions"] - heavy["reference_actions"]),
                abs(row["reference_distance"] - heavy["reference_distance"]),
                row["task_number"],
            ),
        )
        pool.remove(light)
        pairs.append(
            {
                "light": light["task"],
                "heavy": heavy["task"],
                f"{measure}_difference": heavy[measure] - light[measure],
                "both_completed": light["success"] and heavy["success"],
                "light_success": light["success"],
                "heavy_success": heavy["success"],
                "exact_commission_goals": light["goals"] == heavy["goals"],
                **{
                    key: heavy[key] - light[key]
                    for key in ("excess_distance", "excess_actions", "loop_actions")
                },
            }
        )
    return pairs


def median_value(rows, key):
    values = [row[key] for row in rows if row[key] is not None]
    return median(values) if values else None


def load_bands(tasks, measure):
    """Describe observed loads, retaining failure and coverage in both bands."""
    if not tasks:
        return []
    threshold = median(row[measure] for row in tasks)
    bands = []
    for label, cohort in (
        (
            "at_or_below_median",
            [row for row in tasks if row[measure] <= threshold],
        ),
        ("above_median", [row for row in tasks if row[measure] > threshold]),
    ):
        complete = [row for row in cohort if row["success"]]
        unfinished = [row for row in cohort if not row["success"]]
        bands.append(
            {
                "band": label,
                "tasks": len(cohort),
                "completed": len(complete),
                f"median_{measure}": median_value(cohort, measure),
                "median_excess_actions_completed": median_value(
                    complete, "excess_actions"
                ),
                "median_excess_distance_completed": median_value(
                    complete, "excess_distance"
                ),
                "median_loop_actions": median_value(cohort, "loop_actions"),
                "median_remaining_actions_unfinished": median_value(
                    unfinished, "remaining_actions"
                ),
            }
        )
    return bands


def d4_load_summary(tasks, measure):
    observed = [row for row in tasks if row[measure] is not None]
    comparisons = load_pairs(observed, measure)
    completed = [row for row in comparisons if row["both_completed"]]
    return {
        "observed_tasks": len(observed),
        "unknown_tasks": len(tasks) - len(observed),
        "bands": load_bands(observed, measure),
        "matched_task_pairs": len(comparisons),
        "both_completed": len(completed),
        "exact_goal_pairs": sum(row["exact_commission_goals"] for row in comparisons),
        **{
            f"median_heavy_minus_light_{metric}": median_value(completed, metric)
            for metric in ("excess_actions", "excess_distance", "loop_actions")
        },
        "pairs": comparisons,
    }


def analyze_retained(design, world_id, graphs, memory_storage=None, *, references=None):
    """Score chronological game traces and same-type flexibility on unified maps."""
    graphs = list(graphs)
    unique = single_type(design)
    if unique:
        single_type_scores.validate_stream(design, world_id, graphs)
    current = design.get("flexibility_protocol") == FLEXIBILITY_PROTOCOL
    if current:
        map_world(design, world_id)
        if (
            not composition.outcome_only(design)
            or design.get("curriculum") != UNIFIED_CURRICULUM
        ):
            raise ValueError("Incompatible station feedback or curriculum")
        positions = {tid: i for i, tid in enumerate(design["tasks"])}
        order = [positions[tid] for tid, _ in graphs]
        if order != sorted(set(order)):
            raise ValueError("Expected unique commissions in planned order")
    phases = defaultdict(list)
    for phase in project_stream(design, world_id, graphs):
        phases[phase["task"]].append(phase)
    fixture = (
        interfaces.world(design)
        if interfaces.enabled(design)
        else design["private_worlds"][world_id]
    )
    memory = (
        None if memory_storage is None else {row["task"]: row for row in memory_storage}
    )
    successes = 0
    facts, tasks, learning, operations = set(), [], [], []
    scores_flexibility = design.get("curriculum") == UNIFIED_CURRICULUM
    first_success, known_operations, switches = {}, set(), []
    verified, route_switches = {}, []
    planned_transfers = 0
    for order, (task_id, graph) in enumerate(graphs, 1):
        task = design["tasks"][task_id]
        ref = (
            references[task_id]
            if references is not None
            else LegalGoalCosts(design, task, world_id)
        )
        if ref.design is not design or ref.task is not task or ref.world != world_id:
            raise ValueError("Route reference belongs to a different game")
        trace = read_trace(design, task, world_id, graph)
        index = {edge.event: i for i, edge in enumerate(trace)}
        success = bool(trace and trace[-1].after.success)
        successes += success
        stages = task_stages(task)
        phase_rows = phases[task_id]
        if memory is not None:
            loops = unproductive_loops(design, trace, facts)
            memory_before = memory.get(task_id, {})
            entry = memory_before.get("entry_memory") or {}
            task_cost = cost(
                trace, start=ref.start, distances=ref.distance, actions=ref.actions
            )
            tasks.append(
                {
                    "task": task_id,
                    "task_number": order,
                    "success": success,
                    "profile": [
                        (
                            s.get("input_state"),
                            s.get("output_state"),
                            s.get("requirement"),
                            bool(p["earlier_matching_feedback"]),
                        )
                        for s, p in zip(stages, phase_rows, strict=True)
                    ],
                    "goals": [
                        (s["target"], p["scope"])
                        for s, p in zip(stages, phase_rows, strict=True)
                    ],
                    "stored_bytes": memory_before.get("changed_memory_bytes"),
                    "entry_carrier_bytes": entry.get("confirmed_bytes"),
                    "entry_memory": entry or None,
                    **task_cost,
                    "loop_actions": sum(loop["actions"] for loop in loops),
                    "loops": loops,
                }
            )
        task_operations = []
        for stage, phase in zip(stages, phase_rows, strict=True):
            if current:
                # Structural opportunity counts use the schedule even when a
                # previous operation was skipped or never verified.
                if phase["first_scheduled_use_at_target"] and all(
                    (phase["material"], op) in known_operations
                    for op in composition.requirements(stage)
                ):
                    planned_transfers += 1
                known_stations = retained_scores.chain_stations(design, stage, verified)
            first_new_site = bool(
                phase["earlier_matching_feedback"]
                and phase["first_scheduled_use_at_target"]
            )
            if not unique and (first_new_site or phase["first_new_composition"]):
                phase_cost = metrics_for_segment(
                    trace, index, phase["start_event"], phase["end_event"], ref
                )
                if phase["route_complete"]:
                    phase_trace = task_segment(
                        trace, index, phase["start_event"], phase["end_event"]
                    )
                    terminal = phase_trace[-1].after
                    if terminal.success:
                        phase_goals = [state for state in ref.states if state.success]
                    else:
                        phase_goals = [terminal]
                    distances, actions = ref.to_goal(phase_goals)
                    phase_cost = cost(
                        phase_trace,
                        start=phase_trace[0].before,
                        distances=distances,
                        actions=actions,
                    )
                    if phase_cost["excess_distance"] != phase["extra_distance"]:
                        raise ValueError(
                            f"{task_id}: legal phase distance differs between two graph calculations"
                        )
                learning.append(
                    {
                        "task": task_id,
                        "stage": phase["stage"],
                        "material": phase["material"],
                        "new_site": first_new_site,
                        "new_combination": phase["first_new_composition"],
                        "complete": phase["route_complete"],
                        "prior_feedback": phase["earlier_matching_feedback"],
                        "first_event": phase["start_event"],
                        "end_event": phase["end_event"],
                        "exact_phase_excess_distance": phase["extra_distance"],
                        "route_cost": phase_cost,
                    }
                )
                if current:
                    retained_scores.transfer(
                        design, phase, learning[-1], known_stations
                    )
            stage_operations = list(
                operations_for_phase(design, fixture, stage, phase, trace, index, ref)
            )
            if current and len(stage_operations) == 2:
                stage_operations[0]["verified_next_stations"] = known_stations[1]
                stage_operations[0]["next_milestone"] = phase["destination"]
            task_operations.extend(stage_operations)
        operations.extend(task_operations)
        if current:
            retained_scores.attach_history(design, task_operations, verified)
        if scores_flexibility:
            for operation in task_operations:
                key = (operation["material"], operation["operation"])
                if key in known_operations:
                    decision = (
                        design,
                        world_id,
                        task,
                        operation,
                        trace,
                        index,
                        ref,
                        first_success.get(key),
                    )
                    if not unique:
                        switches.append(flexibility.observe(*decision))
                    if current:
                        route_switches.append(flexibility.route_choice(*decision))
            for operation in task_operations:
                key = (operation["material"], operation["operation"])
                known_operations.add(key)
                if operation["progress_event"] is not None:
                    first_success.setdefault(
                        key,
                        {
                            "task": task_id,
                            "event": operation["progress_event"],
                            "station": operation["progress_station"],
                        },
                    )

    if unique:
        result = single_type_scores.score(
            design, phases, operations, route_switches, successes
        )
        if memory is not None:
            result["memory_load_diagnostic"] = memory_load_diagnostic(tasks)
        return result
    eligibility = (
        "earlier_operation_available" if current else "earlier_chain_available"
    )
    retention = [row for row in operations if row[eligibility]]
    reused = [row for row in retention if row["previous_use"] is not None]
    corrected, no_later = corrections(operations)
    report = {
        "protocol": PROTOCOL if memory is None else DIAGNOSTIC_PROTOCOL,
        "successes": successes,
        "d1": {
            "eligible_phases": len(learning),
            "completed_phases": sum(row["complete"] for row in learning),
            "median_exact_phase_excess_distance": median_value(
                learning, "exact_phase_excess_distance"
            ),
            "median_exact_phase_excess_actions": median_value(
                [row["route_cost"] for row in learning if row["complete"]],
                "excess_actions",
            ),
            "rows": learning,
        },
        "d2": {
            "eligible_operations": len(retention),
            "reused_operations": len(reused),
            "median_excess_actions_before_reuse": median_value(
                [row["prefix"] for row in reused], "excess_actions"
            ),
            "median_excess_distance_before_reuse": median_value(
                [row["prefix"] for row in reused], "excess_distance"
            ),
            "rows": retention,
        },
        "d3": {
            "reencounters": len(corrected),
            "without_later_opportunity": no_later,
            "distinct_followup_operations": len(
                {
                    (
                        row["later"]["task"],
                        row["later"]["stage"],
                        row["later"]["operation"],
                    )
                    for row in corrected
                }
            ),
            "both_reached_legal_progress": sum(
                row["excess_actions_saved"] is not None for row in corrected
            ),
            "median_excess_actions_saved": median_value(
                corrected, "excess_actions_saved"
            ),
            "median_excess_distance_saved": median_value(
                corrected, "excess_distance_saved"
            ),
            "rows": corrected,
        },
    }
    if current:
        report["protocol"] = retained_scores.PROTOCOL
        report["repeat_first_choice_success"] = retained_scores.repeat_success(
            operations
        )
        report["d4"] = flexibility.summarize_routes(route_switches, switches)
        retained_scores.summarize(report, planned_transfers=planned_transfers)
    elif scores_flexibility:
        report["protocol"] = FLEXIBILITY_REPORT_PROTOCOL
        report["d4"] = flexibility.summarize(switches)
    if memory is not None:
        key = "memory_load_diagnostic" if scores_flexibility else "d4"
        report[key] = memory_load_diagnostic(tasks)
    return report


def memory_load_diagnostic(tasks):
    return {
        "measure": "entry_carrier_delivery_and_whole_task_behavior",
        "causal_effect": None,
        "entry_carriers": d4_load_summary(tasks, "entry_carrier_bytes"),
        "stored_memory": d4_load_summary(tasks, "stored_bytes"),
        "tasks": tasks,
    }
