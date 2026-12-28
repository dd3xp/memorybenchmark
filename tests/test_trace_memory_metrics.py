from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

from memorybenchmark.prototypes.station_capability import State
from memorybenchmark.prototypes.trace_memory_metrics import (
    corrections,
    d4_load_summary,
    unproductive_loops,
)
from memorybenchmark.prototypes.trajectory_state import TraceEdge
from scripts.score_retained_trajectories import verified_startup_carriers


def test_correction_waits_for_a_reencounter_where_old_output_is_still_wrong():
    rule = ("sediment", "A", "verify", "F-1", "standard-1", None)
    old_rejection = {
        "event": 11,
        "station": "A1",
        "station_type": "A",
        "input": "F-1",
        "result": "processed",
        "observed_rule": rule,
        "required_region": None,
    }
    row = {
        "task": "T1",
        "task_number": 1,
        "material": "sediment",
        "operation": "verify",
        "input": "F-1",
        "rejected_attempts": [old_rejection],
        "progress_event": 18,
        "prefix": {"excess_actions": 8, "excess_distance": 5},
        "allowed_rules": [],
    }
    now_valid = {
        **row,
        "task": "T2",
        "task_number": 2,
        "rejected_attempts": [],
        "allowed_rules": [rule],
    }
    comparable = {
        **now_valid,
        "task": "T3",
        "task_number": 3,
        "allowed_rules": [],
        "prefix": {"excess_actions": 1, "excess_distance": 0},
    }
    pairs, unmatched = corrections([row, now_valid, comparable])
    assert unmatched == 0
    assert len(pairs) == 1
    assert pairs[0]["later"]["task"] == "T3"
    assert pairs[0]["excess_actions_saved"] == 7


def test_loop_erasure_excludes_new_feedback_and_changed_material_state():
    before = State("A", raw=True, material_state="raw")
    other = State("B", raw=True, material_state="raw")
    after = State("A", raw=True, material_state="catalogued")
    design = {"public": {"locations": {"A": {"station_type": "T"}, "B": {}}}}
    trace = [
        TraceEdge(1, "move", before, other, 2, {"kind": "arrived"}),
        TraceEdge(2, "move", other, before, 2, {"kind": "arrived"}),
        TraceEdge(
            3,
            "process",
            before,
            before,
            0,
            {
                "kind": "station_information",
                "capability": "clay",
                "requirement": "catalogue",
            },
        ),
        TraceEdge(
            4,
            "process",
            before,
            before,
            0,
            {
                "kind": "station_information",
                "capability": "clay",
                "requirement": "catalogue",
            },
        ),
        TraceEdge(
            5,
            "process",
            before,
            after,
            0,
            {
                "kind": "station_information",
                "capability": "sediment",
                "requirement": "catalogue",
            },
        ),
    ]
    loops = unproductive_loops(design, trace, set())
    assert [row["events"] for row in loops] == [[1, 2], [4]]
    assert [row["distance"] for row in loops] == [4, 0]


def test_first_request_only_counts_carriers_present_in_startup_roles():
    carrier = "memories/MEMORY.md"
    body = b"Retained observations from the previous game\n"
    model = "gpt-5.6-luna"
    pilot = {"model_alias": model, "baseline_memory": {}}
    previous = {"name": "01-retain"}
    previous_member = f"run/sessions/01-retain/memory-after/{carrier}"
    session = {
        "name": "02-retain",
        "input_memory": {
            carrier: {"size": len(body), "sha256": sha256(body).hexdigest()}
        },
    }
    for role, size in (("developer", len(body.strip())), ("assistant", None)):
        buffer = BytesIO()
        request = {
            "model": model,
            "tools": [{"name": "game"}],
            "input": [{"role": role, "content": [{"text": body.decode().strip()}]}],
        }
        files = {
            previous_member: body,
            "run/sessions/02-retain/model/001-request.json": json.dumps(
                request
            ).encode(),
        }
        manifest = {
            path: {"bytes": len(data), "sha256": sha256(data).hexdigest()}
            for path, data in files.items()
        }
        with ZipFile(buffer, "w") as bundle:
            for path, data in files.items():
                bundle.writestr(path, data)
        with ZipFile(buffer) as bundle:
            result = verified_startup_carriers(
                bundle, manifest, pilot, session, previous
            )
        assert result["confirmed_bytes"] == size


def test_d4_preserves_unknown_exposure_and_failed_heavy_tasks():
    common = {
        "profile": [("raw", "verified", True)],
        "goals": [("survey", "verify")],
        "reference_actions": 10,
        "reference_distance": 8,
        "remaining_actions": 4,
        "loop_actions": 2,
        "excess_actions": 5,
        "excess_distance": 2,
    }
    tasks = [
        {**common, "task": "T1", "task_number": 1, "load": 0, "success": True},
        {**common, "task": "T2", "task_number": 2, "load": None, "success": True},
        {**common, "task": "T3", "task_number": 3, "load": 300, "success": False},
    ]
    result = d4_load_summary(tasks, "load")
    assert result["unknown_tasks"] == 1
    assert result["bands"][1]["tasks"] == 1 and result["bands"][1]["completed"] == 0
    assert result["matched_task_pairs"] == 1 and result["both_completed"] == 0
    assert result["median_heavy_minus_light_excess_actions"] is None
