"""Read graph events as movements through the game's legal state space."""

from collections import defaultdict, deque
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count

from .station_capability import State, actions_for, active_stage, transition
from .station_composition import current_state
from .unified_curriculum import FLEXIBILITY_PROTOCOL


def remaining_costs(incoming, goals, *, weight_index):
    """Backward shortest paths from one or more states satisfying the same goal."""
    order = count()
    queue = []
    best = {}
    for goal in goals:
        heappush(queue, (0, next(order), goal))
    while queue:
        cost, _, state = heappop(queue)
        if state in best:
            continue
        best[state] = cost
        for predecessor, distance in incoming[state]:
            if predecessor not in best:
                heappush(
                    queue,
                    (
                        cost + (distance if weight_index == 0 else 1),
                        next(order),
                        predecessor,
                    ),
                )
    return best


class LegalGoalCosts:
    def __init__(self, design, task, world):
        self.design, self.task, self.world = design, task, world
        self.start = State(task["start"])
        self.incoming = defaultdict(list)
        self.states = {self.start}
        pending = deque([self.start])
        while pending:
            state = pending.popleft()
            for action in actions_for(design, task, state):
                if action["type"] in ("abandon", "inspect"):
                    continue
                after, _, distance = transition(design, task, world, state, action)
                if state == after:
                    continue
                self.incoming[after].append((state, distance))
                if after not in self.states:
                    self.states.add(after)
                    pending.append(after)
        self.distance, self.actions = self.to_goal(
            [state for state in self.states if state.success]
        )
        if self.start not in self.distance:
            raise ValueError("No successful path in the frozen commission")

    def to_goal(self, states):
        return (
            remaining_costs(self.incoming, states, weight_index=0),
            remaining_costs(self.incoming, states, weight_index=1),
        )


@dataclass(frozen=True)
class TraceEdge:
    event: int
    action: str
    before: State
    after: State
    distance: int
    feedback: dict


def read_trace(design, task, world, graph):
    """Merge the recorded movement edges and stationary actions in event order."""
    rows = [
        (e["id"], {"type": "move", "target": e["target"]}, e["source"], e["weight"], e)
        for e in graph["edges"]
    ] + [
        (e["event_id"], e["action"], e["location"], 0, e) for e in graph["node_events"]
    ]
    state = State(task["start"])
    trace = []
    strict = design.get("flexibility_protocol") == FLEXIBILITY_PROTOCOL
    if strict and len(rows) > task["max_steps"]:
        raise ValueError("Graph exceeds the commission action budget")
    for event, action, location, distance, source in sorted(
        rows, key=lambda row: row[0]
    ):
        after, rule_feedback, actual_distance = transition(
            design, task, world, state, action
        )
        recorded = source.get("feedback", rule_feedback)
        if strict:
            if len(trace) + 1 == task["max_steps"] and not after.done:
                rule_feedback = {**rule_feedback, "termination": "budget_exhausted"}
            if (
                action["type"] != "move" and source.get("feedback") != rule_feedback
            ) or source["state_before"].get("material_state") != current_state(
                active_stage(task, state), state
            ):
                raise ValueError(
                    f"Inconsistent material state or feedback at event {event}"
                )
        if (
            location != state.position
            or actual_distance != distance
            or recorded["kind"] != rule_feedback["kind"]
            or recorded.get("result") != rule_feedback.get("result")
            or any(
                data.get("stage", 0) != s.stage
                or data["raw"] != s.raw
                or data["processed"] != s.processed
                for data, s in (
                    (source["state_before"], state),
                    (source["state_after"], after),
                )
            )
            or source["state_after"].get("material_state") != after.material_state
        ):
            raise ValueError(
                f"Recorded movement or processing differs at event {event}"
            )
        trace.append(TraceEdge(event, action["type"], state, after, distance, recorded))
        state = after
    if sum(edge.distance for edge in trace) != graph["distance"]:
        raise ValueError("Recorded distance differs from the chronological graph")
    return trace


def cost(edges, *, start, distances, actions):
    """Excess is actual cost minus the improvement in the remaining legal cost."""
    # Abandon is a reported outcome, with its pre-abandon state as the boundary
    # for progress. The abandon action still costs one primitive action.
    terminal = (
        (edges[-1].before if edges[-1].action == "abandon" else edges[-1].after)
        if edges
        else start
    )
    distance = sum(edge.distance for edge in edges)
    count = len(edges)
    remaining_distance, remaining_actions = distances[terminal], actions[terminal]
    extra_distance = distance + remaining_distance - distances[start]
    extra_actions = count + remaining_actions - actions[start]
    if min(extra_distance, extra_actions) < 0:
        raise ValueError("A recorded trajectory undercuts its legal reference")
    return {
        "distance": distance,
        "actions": count,
        "reference_distance": distances[start],
        "reference_actions": actions[start],
        "excess_distance": extra_distance,
        "excess_actions": extra_actions,
        "remaining_distance": remaining_distance,
        "remaining_actions": remaining_actions,
    }
