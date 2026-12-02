"""Score D1–D3 from the canonical graphs in a sealed retain/clear pair."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from memorybenchmark.prototypes.trajectory_scores import project_stream, score_pair


MANIFEST = "provenance/archive-content-manifest.json"
PAIR_FIELDS = (
    "protocol",
    "agent",
    "agent_game_interface",
    "game_access",
    "archive_sha256",
    "model_alias",
    "seed",
    "world",
    "tasks",
    "map_configuration_sha256",
    "station_assignment_sha256",
    "movement_mode",
    "action_policy",
    "baseline_memory",
    "max_turns",
    "final_turns",
    "wall_seconds",
    "prompt_protocol",
    "feedback_protocol",
    "reasoning_effort",
)
FROZEN_SETTINGS = (
    "map",
    "context_tokens",
    "registry_sha256",
    "executor_sha256",
    "game_steps",
)


def load_run(path, condition):
    with ZipFile(path) as archive:
        manifest_bytes = archive.read(MANIFEST)
        manifest = json.loads(manifest_bytes)

        def read(name):
            body = archive.read(name)
            expected = {"bytes": len(body), "sha256": sha256(body).hexdigest()}
            if manifest.get(name) != expected:
                raise ValueError(f"{path}: integrity check failed for {name}")
            return json.loads(body)

        pilot = read("run/pilot.json")
        design = read("run/design.json")
        audit = read("provenance/audit-result.json")
        plan = (
            read("provenance/job.json")
            if "provenance/job.json" in manifest
            else read("provenance/run-plan.json")
        )
        context = plan.get("context_tokens", plan.get("context_tokens_configured"))
        if type(context) is not int or context <= 0 or context == 64_000:
            raise ValueError(
                f"{path}: expected an experiment with a valid recorded context"
            )

        if (
            pilot["status"] != "completed"
            or audit["status"] != "completed_and_audited"
            or pilot["experiment_mode"] != "independent"
            or pilot["memory_condition"] != condition
            or audit["condition"] != condition
            or audit["experiment_id"] != pilot["experiment_id"]
            or pilot["design_id"] != design["design_id"]
            or audit["tasks"] != len(pilot["tasks"])
            or [session["task_id"] for session in pilot["sessions"]] != pilot["tasks"]
        ):
            raise ValueError(f"{path}: expected a complete, audited {condition} stream")

        audited_tasks = {row["task_id"]: row for row in audit["rows"]}
        if (
            len(audited_tasks) != audit["tasks"]
            or sum(row["success"] for row in audited_tasks.values())
            != audit["successes"]
        ):
            raise ValueError(f"{path}: audit must describe every planned commission")
        graphs = []
        for session in pilot["sessions"]:
            task, name = session["task_id"], session["name"]
            graph = read(f"run/sessions/{name}/graph.json")
            submitted = any(
                row["feedback"]["kind"] == "submitted" for row in graph["node_events"]
            )
            if (
                not session["infrastructure_ok"]
                or submitted != session["success"]
                or session["success"] != audited_tasks[task]["success"]
                or graph["distance"] != session["distance"]
                or graph["distance"] != sum(edge["weight"] for edge in graph["edges"])
            ):
                raise ValueError(f"{path}: inconsistent scientific outcome for {task}")
            graphs.append((task, graph))
    return (
        design,
        pilot,
        graphs,
        {
            "archive": str(path.resolve()),
            "manifest_sha256": sha256(manifest_bytes).hexdigest(),
            "map": plan.get("map_id") or plan["map"],
            "context_tokens": context,
            "registry_sha256": plan.get(
                "registry_sha256", plan.get("model_context_registry_sha256")
            ),
            "executor_sha256": plan.get("source_digest", plan.get("source_zip_sha256")),
            "game_steps": plan.get("game_steps", plan.get("game_operations_limit")),
            "experiment_id": pilot["experiment_id"],
            "tasks": audit["tasks"],
            "successes": audit["successes"],
        },
    )


def score_archives(retain_path, clear_path):
    design, retain, retain_graphs, retain_source = load_run(retain_path, "retain")
    clear_design, clear, clear_graphs, clear_source = load_run(clear_path, "clear")
    if (
        design != clear_design
        or retain["experiment_id"] == clear["experiment_id"]
        or any(retain.get(key) != clear.get(key) for key in PAIR_FIELDS)
        or any(retain_source[key] != clear_source[key] for key in FROZEN_SETTINGS)
    ):
        raise ValueError("The streams do not form a matched retain/clear pair")
    world = retain["world"]
    result = score_pair(
        design,
        project_stream(design, world, retain_graphs),
        project_stream(design, world, clear_graphs),
    )
    return {
        "protocol": "paired-trajectory-d1-d3-v2",
        "model": retain["model_alias"],
        "map": retain_source["map"],
        "design": design["design_id"],
        "world": world,
        "sources": {"retain": retain_source, "clear": clear_source},
        **result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for side in ("retain", "clear"):
        parser.add_argument(
            f"--{side}", required=True, type=Path, help="Sealed evidence.zip"
        )
    parser.add_argument("--output", required=True, type=Path, help="New JSON report")
    args = parser.parse_args()
    result = score_archives(args.retain, args.clear)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(
        json.dumps(
            {
                "model": result["model"],
                "normalized_scores": result["normalized_scores"],
                "d1_excess_distance": result["d1"]["excess_distance"],
                "d2_direct_reuse": result["d2"]["direct_reuse"],
                "d3_correction": result["d3"]["correction"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
