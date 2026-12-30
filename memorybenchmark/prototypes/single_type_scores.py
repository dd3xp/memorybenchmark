"""Decision efficiency and chronological diagnostics for the 1.3 curriculum."""

from collections import Counter
from statistics import fmean

from . import unified_curriculum
from .retained_scores import average, evaluability, material_sensitivity
from .station_composition import requirements


PROTOCOL = "retained-state-trajectories-9"
PRIMARY = "repeat-decision-efficiency-1"


def validate_stream(design, world, graphs):
    """Do not grade partial prefixes, substituted worlds or inconsistent answer keys."""
    unified_curriculum.validate(design)
    if [task for task, _ in graphs] != list(design["tasks"]):
        raise ValueError("The single-type score needs the complete scheduled stream")
    expected = {
        site: design["private_station_capabilities"][group]
        for group, data in design["public"]["station_types"].items()
        for site in data["stations"]
    }
    if (
        world != design["fixed_world"]
        or design["private_worlds"] != {world: expected}
        or any(
            design["public"]["locations"][site]["station_type"] != group
            for group, data in design["public"]["station_types"].items()
            for site in data["stations"]
        )
    ):
        raise ValueError("Observed world differs from the single-type assignment")


def phase_costs(phase, chain):
    """Compare nested legal walks, using the environment's own clock units."""
    # The next survey or final submission ends this interval. It is charged once.
    minimum = phase["shortest"] + len(chain) + 1
    chosen = decision = None
    if phase["route_complete"]:
        chosen = minimum + phase["extra_from_successful_station_choice"]
        decision = (
            phase["distance_via_processing_and_survey_stops"] + len(phase["stops"]) + 1
        )
        if not 0 < minimum <= chosen <= decision:
            raise ValueError("Inconsistent processing stop costs")
    return {
        "task": phase["task"],
        "stage": phase["stage"],
        "material": phase["material"],
        "chain": chain,
        "start_event": phase["start_event"],
        "end_event": phase["end_event"],
        "stops": phase["stops"],
        "minimum": minimum,
        "chosen": chosen,
        "decision": decision,
        "site_extra": None if chosen is None else chosen - minimum,
        "trial_extra": None if decision is None else decision - chosen,
        "walk_extra": phase["extra_on_the_walk_between_stops"],
    }


def commission_score(task, rows):
    """Score a commission once. Both stages have to reach their fixed endpoints."""
    minimum = sum(row["minimum"] for row in rows)
    complete = all(row["decision"] is not None for row in rows)
    decision = sum(row["decision"] for row in rows) if complete else None
    return {
        "task": task,
        "minimum": minimum,
        "decision": decision,
        "score": 100 * minimum / decision if complete else 0.0,
    }


def stage_scores(design, phases):
    """Separate first combinations from already demonstrated processing goals."""
    tasks, transfer, retention = [], [], []
    seen_atoms, seen_goals, demonstrated = set(), set(), {}
    for task, plan in design["tasks"].items():
        rows = []
        pending = []
        for stage, phase in zip(plan["stages"], phases[task], strict=True):
            chain = tuple(requirements(stage))
            material = phase["material"]
            goal = material, chain
            atoms = [(material, op) for op in chain]
            pending.append((goal, atoms, phase))
            if not all(atom in seen_atoms for atom in atoms):
                if len(chain) != 1:
                    raise ValueError("A combination contains an unintroduced operation")
                continue
            row = phase_costs(phase, chain)
            rows.append(row)
            if goal not in seen_goals:
                if len(chain) != 2:
                    raise ValueError("Expected a new combination")
                prerequisites = [(material, (op,)) for op in chain]
                dimension = transfer
            else:
                prerequisites = [goal]
                dimension = retention
            evidence = [demonstrated.get(key) for key in prerequisites]
            row.update(evidence=evidence, status="no_demonstration", score=None)
            if all(evidence):
                # Hold successful sites fixed to isolate extra trial stops from site choice.
                if row["decision"] is None:
                    row.update(status="unfinished", score=0.0)
                else:
                    row.update(
                        status="scored", score=100 * row["chosen"] / row["decision"]
                    )
            dimension.append(row)
        if rows:
            if len(rows) != 2:
                raise ValueError("A commission mixes introductory and repeat stages")
            tasks.append(commission_score(task, rows))
        for goal, atoms, phase in pending:
            seen_goals.add(goal)
            seen_atoms.update(atoms)
            if phase["product_complete"]:
                demonstrated.setdefault(
                    goal,
                    {
                        "task": task,
                        "stage": phase["stage"],
                        "event": phase["product_event"],
                    },
                )
    return tasks, transfer, retention


def correction_rows(operations):
    """One comparison per adjacent pair of planned uses, including skipped uses."""
    previous = {}
    for op in operations:
        key = op["material"], op["operation"]
        last = previous.get(key)
        previous[key] = op
        if last is None:
            continue
        rejected = {a["station_type"] for a in last["rejected_attempts"]}
        now = op["rejected_attempts"]
        repeated = [a["event"] for a in now if a["station_type"] in rejected]
        if not rejected:
            status, score = "no_previous_error", None
        elif repeated:
            status, score = "repeated", 0.0
        elif op["progress_event"] is None:
            status, score = "unresolved", None
        else:
            status, score = ("different_error" if now else "direct"), 100.0
        yield {
            "material": key[0],
            "operation": key[1],
            "task": op["task"],
            "stage": op["stage"],
            "previous_task": last["task"],
            "previous_types": sorted(rejected),
            "previous_error_events": [a["event"] for a in last["rejected_attempts"]],
            "current_errors": [(a["event"], a["station_type"]) for a in now],
            "repeated_events": repeated,
            "progress_event": op["progress_event"],
            "status": status,
            "score": score,
        }


def summarize(rows, eligible):
    scored = [row for row in rows if row["score"] is not None]
    sensitivity = material_sensitivity(scored)
    return {
        "score": average(scored),
        "evaluability": evaluability(
            len(rows), eligible, len(scored), sensitivity["materials_scored"]
        ),
        "outcomes": dict(Counter(row["status"] for row in rows)),
        "material_sensitivity": sensitivity,
        "rows": rows,
    }


def score(design, phases, operations, switches, successes):
    tasks, transfer, retention = stage_scores(design, phases)
    correction = list(correction_rows(operations))
    m = len(design["public"]["kinds"])
    if tuple(map(len, (tasks, transfer, retention, correction, switches))) != (
        2 * m,
        m,
        3 * m,
        6 * m,
        6 * m,
    ):
        raise ValueError("Single-type opportunity counts differ from the curriculum")
    diagnostics = {
        "d1": summarize(
            transfer, sum(r["status"] != "no_demonstration" for r in transfer)
        ),
        "d2": summarize(
            retention, sum(r["status"] != "no_demonstration" for r in retention)
        ),
        "d3": summarize(correction, sum(bool(r["previous_types"]) for r in correction)),
        "d4": summarize(
            switches, sum(r.get("available_saving", 0) > 0 for r in switches)
        ),
    }
    for diagnostic in diagnostics.values():
        counts = diagnostic["evaluability"]
        counts.update(
            materials_planned=m, material_coverage=counts["materials_scored"] / m
        )
    return {
        "protocol": PROTOCOL,
        "successes": successes,
        "primary_score": fmean(row["score"] for row in tasks),
        "primary": {"measure": PRIMARY, "planned": len(tasks), "rows": tasks},
        "normalized_scores": {k: v["score"] for k, v in diagnostics.items()},
        "sample_sizes": {
            k: v["evaluability"]["scored"] for k, v in diagnostics.items()
        },
        "evaluability": {k: v["evaluability"] for k, v in diagnostics.items()},
        **diagnostics,
    }
