"""Evaluate retained trajectory metrics using audited graphs and frozen rules."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from memorybenchmark.agent_sessions import native_model_request_kind
from memorybenchmark.prototypes.unified_curriculum import single_type
from scripts.score_trajectory_pair import MANIFEST, load_run


AUTOMATIC_CARRIERS = ("memories/MEMORY.md", "memories/USER.md")


def checked_member(archive, manifest, path):
    data = archive.read(path)
    if manifest[path] != {"bytes": len(data), "sha256": sha256(data).hexdigest()}:
        raise ValueError(f"Integrity check failed for {path}")
    return data


def startup_text(request):
    instructions = request.get("instructions")
    if isinstance(instructions, str):
        yield instructions
    for message in request.get("input", request.get("messages", [])):
        if message.get("role") not in ("system", "developer"):
            continue
        content = message.get("content")
        if isinstance(content, str):
            yield content
        elif isinstance(content, list):
            yield "".join(part.get("text", "") for part in content)


def verified_startup_carriers(archive, manifest, pilot, session, previous):
    """Read only the first real game request and its prior automatic carriers."""
    prefix = f"run/sessions/{session['name']}/model/"
    names = sorted(
        (
            name
            for name in manifest
            if name.startswith(prefix) and name.endswith("-request.json")
        ),
        key=lambda name: int(name[len(prefix) :].split("-", 1)[0]),
    )
    for name in names:
        request = json.loads(checked_member(archive, manifest, name))
        if native_model_request_kind(request, "hermes-session-1") == "agent":
            break
    else:
        return {"confirmed_bytes": None, "matched_carriers": 0}
    if request.get("model") != pilot["model_alias"] or not request.get("tools"):
        return {"confirmed_bytes": None, "matched_carriers": 0}

    text = tuple(startup_text(request))
    baseline = pilot["baseline_memory"]
    current = session["input_memory"]
    bodies = {}
    unknown = False
    for carrier in AUTOMATIC_CARRIERS:
        if carrier not in current or current[carrier] == baseline.get(carrier):
            continue
        if previous is None:
            raise ValueError("The retained stream did not begin at its baseline")
        path = f"run/sessions/{previous['name']}/memory-after/{carrier}"
        source = checked_member(archive, manifest, path)
        if current[carrier] != {
            "size": len(source),
            "sha256": sha256(source).hexdigest(),
        }:
            raise ValueError("The incoming carrier and previous checkpoint differ")
        body = source.decode("utf-8").replace("\r\n", "\n").strip()
        if carrier in baseline:
            original = checked_member(archive, manifest, f"run/baseline/{carrier}")
            if body == original.decode("utf-8").replace("\r\n", "\n").strip():
                continue
        if body:
            if any(body in element for element in text):
                bodies[carrier] = body
            else:
                unknown = True
    return {
        "confirmed_bytes": (
            None
            if unknown
            else sum(len(body.encode("utf-8")) for body in set(bodies.values()))
        ),
        "matched_carriers": len(bodies),
        "request_sha256": manifest[name]["sha256"],
    }


def archive_memory_evidence(path, pilot):
    baseline = pilot["baseline_memory"]
    memory = []
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read(MANIFEST))
        previous = None
        for row in pilot["sessions"]:
            sizes = [
                meta["size"]
                for name, meta in row["input_memory"].items()
                if name != "file_access_stats.json" and baseline.get(name) != meta
            ]
            memory.append(
                {
                    "task": row["task_id"],
                    "changed_memory_bytes": sum(sizes),
                    "changed_memory_files": len(sizes),
                    "entry_memory": verified_startup_carriers(
                        archive, manifest, pilot, row, previous
                    ),
                }
            )
            previous = row
    return memory


def archive_stream(path, *, include_d4=False):
    design, pilot, graphs, evidence = load_run(path, "retain")
    if single_type(design):
        for session in pilot["sessions"]:
            config = session["initial_session"]["native_context_configuration"]
            if (
                config["model_context_length"] != evidence["context_tokens"]
                or config["model"] != pilot["model_alias"]
                or config["registry_sha256"] != evidence["registry_sha256"]
            ):
                raise ValueError("Session differs from the frozen model or context")
        evidence["design_sha256"] = pilot["map_configuration_sha256"]
        evidence["native_sha256"] = pilot["archive_sha256"]
        evidence["baseline_sha256"] = sha256(
            json.dumps(pilot["baseline_memory"], sort_keys=True).encode()
        ).hexdigest()
    stream = {
        "model": pilot["model_alias"],
        "agent": pilot.get("agent"),
        "map": evidence["map"],
        "world": pilot["world"],
        "movement_mode": pilot.get("movement_mode", "step"),
        "design": design,
        "graphs": graphs,
        "provenance": {**evidence, "prompt_protocol": pilot.get("prompt_protocol")},
    }
    if include_d4:
        stream["memory_storage_before_tasks"] = archive_memory_evidence(path, pilot)
    return stream


def verified_graphs(path):
    body = path.read_bytes()
    receipt = json.loads(path.with_suffix(".receipt.json").read_bytes())
    if len(body) != receipt["bytes"] or sha256(body).hexdigest() != receipt["sha256"]:
        raise ValueError(
            "Historical graph download differs from the sealed export receipt"
        )
    return json.loads(gzip.decompress(body))


def score(sample, *, include_d4=False):
    from memorybenchmark.prototypes.trace_memory_metrics import analyze_retained
    from memorybenchmark.prototypes.unified_curriculum import FLEXIBILITY_PROTOCOL

    if sample["design"].get("flexibility_protocol") == FLEXIBILITY_PROTOCOL:
        scheduled = list(sample["design"]["tasks"])
        if sample["provenance"].get("context_tokens") == 64_000:
            raise ValueError("Invalid historical 64k context")
        if [task for task, _ in sample["graphs"]] != scheduled or sample["provenance"][
            "tasks"
        ] != len(scheduled):
            raise ValueError(
                "Official scoring requires the complete ordered task stream"
            )
    report = analyze_retained(
        sample["design"],
        sample["world"],
        sample["graphs"],
        sample["memory_storage_before_tasks"] if include_d4 else None,
    )
    if report.pop("successes") != sample["provenance"]["successes"]:
        raise ValueError(
            "The state trajectories did not reproduce the sealed task outcomes"
        )
    return {
        "model": sample["model"],
        **({"agent": sample["agent"]} if "agent" in sample else {}),
        "map": sample["map"],
        "design": sample["design"]["design_id"],
        "movement_mode": sample["movement_mode"],
        "provenance": {
            key: value
            for key, value in sample["provenance"].items()
            if key != "successes"
        },
        **report,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archive", type=Path, nargs="+")
    source.add_argument("--graphs", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--include-memory-load",
        "--include-d4",
        dest="include_d4",
        action="store_true",
        help="Also calculate the historical memory-load diagnostic",
    )
    args = parser.parse_args()
    streams = (
        verified_graphs(args.graphs)
        if args.graphs
        else [archive_stream(path, include_d4=args.include_d4) for path in args.archive]
    )
    results = []
    for stream in streams:
        result = score(stream, include_d4=args.include_d4)
        results.append(result)
        print(
            json.dumps(
                {
                    key: result[key]
                    for key in (
                        "agent",
                        "model",
                        "map",
                        "design",
                        "protocol",
                        "primary_score",
                        "normalized_scores",
                        "sample_sizes",
                        "evaluability",
                    )
                    if key in result
                },
                ensure_ascii=True,
            ),
            flush=True,
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(results, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.write("\n")


if __name__ == "__main__":
    main()
