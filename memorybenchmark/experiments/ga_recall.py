"""Read committed GA sessions outside the worker. Persist evidence metadata only."""

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import PurePosixPath
from zipfile import ZipFile

from ..ga_runtime import filesystem_path
from ..watch import atomic_json
from .config import pilot_directory
from .repository import utc
from .verification import completed_response


def digest(data):
    return sha256(data).hexdigest()


@contextmanager
def session_files(root, job, sealed):
    if sealed:
        with ZipFile(root / "evidence.zip") as bundle:
            yield lambda name: bundle.read("run/" + name)
    else:
        directory = filesystem_path(pilot_directory(root, job))
        yield lambda name: (directory / name).read_bytes()


def inherited_documents(fetch, previous, baseline, opening):
    """Exclude bootstrap files and text already present in the opening instructions."""
    docs = {}
    prefix = f"sessions/{previous['name']}/memory-after/"
    for name, info in previous["output_memory"].items():
        if name in baseline or name in (
            "global_mem_insight.txt",
            "file_access_stats.json",
        ):
            continue
        path = PurePosixPath(name)
        if ".." in path.parts or "\\" in name or ":" in name or path.is_absolute():
            raise ValueError("Invalid memory path")
        if info["size"] > 2**20:
            continue
        data = fetch(prefix + name)
        if digest(data) != info["sha256"]:
            raise ValueError("Prior memory changed")
        try:
            body = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue
        lines = {line.strip() for line in body.splitlines() if line.strip()}
        lines = {
            line
            for line in lines
            if not line.startswith("#") and line not in opening and line not in name
        }
        if lines:
            docs[name] = lines
    return docs


def action_calls(audit):
    calls = 0
    steps, processes = [], []
    for line in audit.splitlines():
        event = json.loads(line)
        method = event.get("method")
        if method == "task_end":
            break
        if method == "model":
            calls += 1
        if method == "game":
            action = (event.get("params", {}).get("action") or {}).get("type")
            if action and action != "read":
                steps.append(calls)
            if action == "process":
                processes.append(calls)
    return calls, steps, processes


def linked_results(request, calls, seen):
    """Require a model-issued read or code call and its own returned tool output."""
    linked = {}
    for item in request["input"]:
        cid = item.get("call_id")
        if not cid or cid in seen or cid not in calls:
            continue
        original = calls[cid]
        if item.get("type") == "function_call" and item["name"] == original["name"]:
            linked[cid] = original
        if item.get("type") == "function_call_output" and cid in linked:
            seen.add(cid)
            if isinstance(item.get("output"), str):
                yield linked[cid], item["output"]


def observe_session(fetch, previous, current, baseline):
    prefix = f"sessions/{current['name']}/"
    if previous["output_memory"] != current["input_memory"]:
        raise ValueError("Invalid memory boundary")
    calls, steps, processes = action_calls(fetch(prefix + "audit.jsonl"))
    if calls != current["main_calls"]:
        raise ValueError("Uncertain phase boundary")
    first = json.loads(fetch(prefix + "model/001-request.json"))
    opening = first.get("instructions", "")
    docs = inherited_documents(fetch, previous, baseline, opening)
    result = dict(
        task=current["task_id"],
        session=current["session_id"],
        documents=len(docs),
        main=calls,
        first_process=next(iter(processes), None),
        last_action=steps[-1] if steps else None,
        filename_in_opening=any(PurePosixPath(k).stem in opening for k in docs),
        reads=[],
    )
    if not docs:
        return result
    seen, issued = set(), {}
    for number in range(1, current["llm_calls"] + 1):
        stem = prefix + f"model/{number:03d}-"
        reply = completed_response(json.loads(fetch(stem + "response.json")))
        if issued:
            request = json.loads(fetch(stem + "request.json"))
            for call, output in linked_results(request, issued, seen):
                for name, lines in docs.items():
                    arguments = call.get("arguments", "")
                    if not isinstance(arguments, str):
                        continue
                    hit = [
                        line
                        for line in lines
                        if line in output and line not in arguments
                    ]
                    if sum(map(len, hit)) < 12:
                        continue
                    named = name in arguments
                    if not named and (len(hit) < 2 or len(hit) != len(lines)):
                        continue
                    result["reads"].append(
                        dict(
                            received=number,
                            tool=call["name"],
                            named=named,
                            matched_lines=len(hit),
                            total_lines=len(lines),
                            document_sha256=current["input_memory"][name]["sha256"],
                            output_sha256=digest(output.encode()),
                            during_play=bool(steps and number <= steps[-1]),
                            before_first_process=bool(
                                processes and number <= processes[0]
                            ),
                            before_any_process=any(
                                number <= step for step in processes
                            ),
                            at_close=number > calls,
                        )
                    )
        for item in reply.get("output", []):
            if item.get("type") == "function_call" and item["name"] in (
                "file_read",
                "code_run",
            ):
                issued[item["call_id"]] = item
    return result


def refresh_map(root, row, cache):
    job = json.loads((root / "job.json").read_bytes())
    if (job["agent"], job["pair_id"], job["map"], job["condition"]) != (
        "ga",
        row["pair_id"],
        row["map"],
        "retain",
    ):
        raise ValueError("Inconsistent GA job")
    sealed = row["phase"] == "sealed"
    if sealed and len(cache) == job["tasks_per_condition"] - 1:
        return
    with session_files(root, job, sealed) as fetch:
        pilot = json.loads(fetch("pilot.json"))
        sessions = pilot["sessions"]
        for previous, current in zip(sessions, sessions[1:]):
            tid = current["task_id"]
            if tid in cache and cache[tid]["session"] == current["session_id"]:
                continue
            if current["infrastructure_ok"] and previous["infrastructure_ok"]:
                cache[tid] = observe_session(
                    fetch, previous, current, pilot["baseline_memory"]
                )


def observe_campaign(control, experiments, rows):
    """A missing snapshot during sealing can be read from the zip on a later pass."""
    target = control / "ga-recall.json"
    state = (
        json.loads(target.read_bytes())
        if target.exists()
        else dict(schema="ga-recall-1", pairs={})
    )
    errors = {}
    for row in rows:
        if not row.get("arms") or row["arms"][0].get("completed", 0) < 2:
            continue
        pair = row["pair_id"]
        try:
            cache = state["pairs"].setdefault(pair, {})
            refresh_map(experiments / pair / "retain", row, cache)
        except Exception as error:
            # Keep dispatch independent and do not copy private inputs into diagnostics.
            errors[pair] = type(error).__name__
    state.update(utc=utc(), errors=errors)
    atomic_json(target, state)
