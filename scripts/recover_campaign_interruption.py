"""Continue original, paused campaign jobs after a verified shared WSL interruption.

Run on the campaign host with the frozen controller on sys.path. The default
is inspection. Applying a reviewed UTC window preserves the interrupted task
before releasing its pause. The existing scheduled task retains ownership.
"""

import argparse
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import ctypes
import json
from pathlib import Path
import re
import subprocess
import sys


def require(ok, message):
    if not ok:
        raise ValueError(message)


def timestamp(value):
    when = datetime.fromisoformat(value)
    require(when.utcoffset() is not None, "The incident window needs a UTC offset")
    return when


def same_driver_is_live(start):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, start["pid"])
    if not handle:
        if ctypes.get_last_error() == 87:
            return False
        raise ctypes.WinError(ctypes.get_last_error())
    handle = ctypes.c_void_p(handle)
    try:
        status = ctypes.c_ulong()
        stamps = [ctypes.c_ulonglong() for _ in range(4)]
        if not kernel.GetExitCodeProcess(
            handle, ctypes.byref(status)
        ) or not kernel.GetProcessTimes(
            handle, *(ctypes.byref(stamp) for stamp in stamps)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return status.value == 259 and stamps[0].value == start["created_filetime"]
    finally:
        kernel.CloseHandle(handle)


def review_attempt(folder, summary, initial):
    """Validate the delivered game independently of the host's worker result."""
    content = (folder / "game-deliveries.jsonl").read_bytes()
    require(
        sha256(content).hexdigest() == summary["game_deliveries_sha256"],
        "Game delivery digest differs",
    )
    last = initial
    for row in content.splitlines():
        observation = json.loads(row)["response"].get("observation")
        if observation is not None:
            require(
                not observation["done"] or observation["success"] is True,
                "A delivered terminal game failure must not be replayed",
            )
            last = observation
    require(
        (last["done"], last["steps"], last["distance"])
        == (summary["done"], summary["game_actions"], summary["distance"]),
        "Delivered game and interrupted summary disagree",
    )
    return {key: last[key] for key in ("done", "success", "steps", "distance")}


def inspect_job(root, run, job, authorization, window, incident):
    from memorybenchmark.experiments.boundary import events_at, restore
    from memorybenchmark.experiments.campaign import read
    from memorybenchmark.ga_runtime import filesystem_path, memory_manifest
    from memorybenchmark.prototypes.station_capability import StationGame
    from memorybenchmark.prototypes.station_session import StationSession

    require(
        root.resolve() == filesystem_path(job["root"]).resolve()
        and read(root / "job.json") == job,
        "Job ownership differs from the dispatched pair",
    )
    require(
        not (root / "result.json").exists()
        and not (root / "operator-gateway-hold.json").exists(),
        "Sealed or operator-held jobs must not be resumed",
    )
    history = root / "recovery" / incident
    ended = read(
        root / "driver-exit.json", read(history / "before-driver-exit.json", {})
    )
    pause = read(root / "paused.json", {})
    started = read(root / "driver-started.json", {})
    ordinary_exit = (ended.get("type"), pause.get("message")) == (
        "RuntimeError",
        "Native infrastructure failed; preserve task for classification",
    )
    interrupted_start = (ended.get("type"), pause.get("message")) == (
        "KeyError",
        "'initial_session'",
    )
    require(
        ended.get("exit_code") == 1
        and (ordinary_exit or interrupted_start)
        and window[0] <= timestamp(ended["utc"]) <= window[1]
        and not same_driver_is_live(started),
        f"Original driver for {job['map']}/{job['condition']} is outside the incident or still alive",
    )
    preflight = read(root / "preflight.json")
    require(
        preflight["passed"] is True
        and preflight["model_calls"] == 0
        and preflight["source_digest"] == job["source_digest"]
        and filesystem_path(preflight["run"]).resolve() == run.resolve(),
        "Frozen preflight differs",
    )
    pilot = read(run / "pilot.json")
    condition = job["condition"]
    names = [f"{i:02d}-{task}-{condition}" for i, task in enumerate(pilot["tasks"], 1)]
    prefix = pilot["sessions"]
    count = len(prefix)
    baseline = memory_manifest(run / "baseline")
    require(
        pilot["status"] == "interrupted"
        and pilot["model_alias"] == job["model"]
        and pilot["memory_condition"] == condition
        and len(names) == job["tasks_per_condition"]
        and count < len(names)
        and [row["name"] for row in prefix] == names[:count]
        and all(row["infrastructure_ok"] is True for row in prefix)
        and baseline == pilot["baseline_memory"] == preflight["baseline"]
        and sha256(json.dumps(baseline, sort_keys=True).encode()).hexdigest()
        == authorization["baseline_sha256"],
        "Task prefix or original baseline differs",
    )
    name, task = names[count], pilot["tasks"][count]
    session = run / "sessions" / name
    destination = run / "failed-attempts" / f"{name}-{incident}"
    intent = read(history / "preservation-intent.json", {})
    require(
        session.resolve().is_relative_to(run.resolve())
        and destination.resolve().is_relative_to(run.resolve())
        and session.is_dir() != destination.is_dir()
        and (
            not destination.exists() or intent.get("preserved_at") == str(destination)
        ),
        "Interrupted evidence has a missing or invalid destination",
    )
    attempt = session if session.is_dir() else destination
    summary_path = attempt / "summary.json"
    summary = read(summary_path)
    lease_id = summary["request_recovery"]["lease_id"]
    require(re.fullmatch(r"[0-9a-f]{32}", lease_id), "Invalid original lease identity")
    lease = root / "request-recovery-state/leases" / lease_id
    last_lease = read(sorted(lease.glob("lease-*.json"))[-1])
    rc = summary["worker_returncode"]
    io = summary.get("host_io_error", {})
    require(
        (
            rc == 15
            or (rc == 1 and io.get("errno") == 22 and io.get("worker_returncode") == 1)
        )
        and summary.get("infrastructure_error")
        in ("OSError", "worker exited without a completed result")
        and summary["infrastructure_ok"] is False
        and summary.get("worker_result") is None
        and (summary["condition"], summary["task_id"]) == (condition, task)
        and summary.get("model_error_at_call") is None
        and not summary.get("underlying_worker_error")
        and (
            not interrupted_start
            or (summary["llm_calls"] == 0 and not summary.get("initial_session"))
        )
        and not (attempt / "memory-after").exists()
        and (attempt / "worker.stderr").stat().st_size == 0
        and (
            summary["llm_calls"] == 0
            or (attempt / "transport-attempts.jsonl").is_file()
        )
        and last_lease["closed"] is True
        and not (lease / "guard-exit.json").exists(),
        "Worker exit differs from the shared unguarded infrastructure interruption",
    )
    design = read(run / "design.json")
    game = StationGame(pilot["world"], design)
    expected_memory = baseline
    if count:
        previous = run / "sessions" / names[count - 1]
        checkpoint = read(previous / "summary.json")
        require(
            prefix[-1] == {"name": previous.name, **checkpoint}
            and memory_manifest(previous / "memory-after")
            == checkpoint["output_memory"],
            "Last committed checkpoint differs",
        )
        game = restore(
            design,
            pilot["world"],
            events_at(previous / "events.jsonl"),
            checkpoint,
            count,
        )
        if condition == "retain":
            expected_memory = checkpoint["output_memory"]
    require(
        read(attempt / "memory-before.json") == expected_memory
        and events_at(attempt / "prior-events.json") == game.events,
        "Interrupted attempt does not start at its own committed boundary",
    )
    initial = StationSession(game, task, feedback_mode=pilot["feedback_mode"]).initial[
        "observation"
    ]
    require(
        read(attempt / "initial-public.json")["observation"] == initial,
        "Interrupted task has a different initial public state",
    )
    partial = review_attempt(attempt, summary, initial)
    return (
        pilot,
        session,
        destination,
        {
            "recovery_kind": "operator",
            "reason": "shared_wsl_worker_interruption",
            "name": name,
            "task_id": task,
            "condition": condition,
            "source": str(session),
            "preserved_at": str(destination),
            "previous_lease": lease_id,
            "previous_driver_exit_utc": ended["utc"],
            "worker_returncode": rc,
            "summary_sha256": sha256(summary_path.read_bytes()).hexdigest(),
            "partial_game": partial,
            "prior_model_calls": summary["llm_calls"],
            "partial_live_memory_imported": False,
            "unknown_usage_preserved": True,
        },
    )


def scheduled(jobs, *, start=False):
    from base64 import b64encode

    spec = json.dumps([{"id": job["id"], "root": job["root"]} for job in jobs])
    command = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$s=New-Object -ComObject Schedule.Service
$s.Connect()
$folder=$s.GetFolder('\')
$jobs=ConvertFrom-Json -InputObject '__SPEC__'
$start=__START__
$tasks=@(foreach($job in $jobs){
    $task=$folder.GetTask('MemorybenchmarkExperiment_'+$job.id)
    $action=$task.Definition.Actions.Item(1)
    $allowedStates=if($start){@(2,3,4)}else{@(3)}
    if(-not $task.Enabled -or $task.State -notin $allowedStates -or $task.Definition.Actions.Count -ne 1 -or
       $task.Definition.Principal.LogonType -ne 2 -or $task.Definition.Settings.MultipleInstances -ne 2 -or
       $action.Path -ne 'powershell.exe' -or
       -not $action.Arguments.Replace('/','\').EndsWith('"'+(Join-Path $job.root 'launch.ps1')+'"',[StringComparison]::OrdinalIgnoreCase)){
        throw 'Task is not the original idle managed S4U entry'
    }
    $task
})
if($start) { foreach($task in $tasks){if($task.State -eq 3){$null=$task.Run($null)}} }
@{confirmed=$tasks.Count}|ConvertTo-Json -Compress
""".replace(
        "__SPEC__", spec.replace("'", "''")
    ).replace(
        "__START__", "$true" if start else "$false"
    )
    encoded = b64encode(command.encode("utf-16le")).decode("ascii")
    run = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        timeout=35,
    )
    require(
        run.returncode == 0 and json.loads(run.stdout)["confirmed"] == len(jobs),
        "Managed Task Scheduler ownership or state check failed",
    )


def stage(root, run, inspected, incident):
    from memorybenchmark.experiments.campaign import read
    from memorybenchmark.experiments.repository import utc
    from memorybenchmark.watch import atomic_json

    pilot, session, destination, evidence = inspected
    history = root / "recovery" / incident
    require(
        history.resolve().is_relative_to(root.resolve()),
        "Recovery receipt escaped the job",
    )
    history.mkdir(parents=True, exist_ok=True)
    for path in (
        run / "pilot.json",
        root / "status.json",
        root / "driver-started.json",
        root / "driver-exit.json",
        root / "paused.json",
    ):
        before = history / ("before-" + path.name)
        if not before.exists():
            before.write_bytes(path.read_bytes())
    intent = history / "preservation-intent.json"
    entry = read(intent, {})
    if entry:
        require(
            all(entry.get(key) == value for key, value in evidence.items()),
            "Prior preservation intent differs",
        )
    else:
        entry = dict(evidence, utc=utc())
        atomic_json(intent, entry)
    if session.exists():
        destination.parent.mkdir(exist_ok=True)
        session.rename(destination)
    attempts = pilot.setdefault("attempt_history", [])
    matching = [
        attempt
        for attempt in attempts
        if attempt.get("preserved_at") == str(destination)
    ]
    require(not matching or matching == [entry], "Prior recovery record differs")
    if not matching:
        attempts.append(entry)
        pilot["operator_whole_task_retries"] = (
            pilot.get("operator_whole_task_retries", 0) + 1
        )
        atomic_json(run / "pilot.json", pilot)
    atomic_json(
        history / "prepared.json",
        {"task_id": entry["task_id"], "prefix": len(pilot["sessions"])},
    )
    return history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-config", type=Path, required=True)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--incident", required=True)
    parser.add_argument("--from-utc", type=timestamp, required=True)
    parser.add_argument("--until-utc", type=timestamp, required=True)
    parser.add_argument("--pair", action="append", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    control, source = args.control.resolve(), args.source.resolve()
    require(
        source.parent == control and re.fullmatch(r"source-[0-9a-f]{16}", source.name),
        "Use the frozen campaign controller",
    )
    require(
        re.fullmatch(r"wsl-interruption-[0-9]{8}T[0-9]{6}Z", args.incident)
        and 0 < (args.until_utc - args.from_utc).total_seconds() <= 600,
        "Use one bounded incident window",
    )
    sys.path.insert(0, str(source))
    from memorybenchmark.experiments.campaign import (
        AUTHORIZATION,
        can_start_pair,
        plan_study,
        read,
        snapshot,
    )
    from memorybenchmark.experiments.config import RuntimeConfig
    from memorybenchmark.experiments.repository import exclusive, utc
    from memorybenchmark.experiments.scheduler import WindowsScheduler
    from memorybenchmark.experiments.service import ExperimentService
    from memorybenchmark.ga_runtime import filesystem_path
    from memorybenchmark.prototypes.station_independent import ownership

    config = replace(RuntimeConfig.load(args.runtime_config), project=source)
    auth = read(source / AUTHORIZATION)
    require(
        control.name == auth["id"]
        and control.is_relative_to(config.private_root.resolve()),
        "Campaign differs from authorization",
    )
    _, requests, reused = plan_study(source, auth)
    service = ExperimentService(config, WindowsScheduler())
    outputs = []
    with exclusive(control / "campaign.lock") if args.apply else nullcontext():
        if args.apply:
            require(
                can_start_pair(config), "Host resources cannot support continuation"
            )
        rows = {
            row.get("pair_id"): row
            for row in snapshot(service, requests, reused, control, config.gateways())
        }
        holds = read(control / "gateway-holds.json", {})
        selected = [rows[key] for key in dict.fromkeys(args.pair)]
        jobs = []
        with ExitStack() as locks:
            for row in selected:
                pair_id = row["pair_id"]
                pair = service.repository.read(pair_id)
                require(
                    row["phase"] == "needs_attention"
                    and pair["phase"] == "dispatched"
                    and row["gateway"] not in holds
                    and not row.get("dispatch_error"),
                    "Only a dispatched, infrastructure-paused pair may continue",
                )
                directory = filesystem_path(service.repository.pair_directory(pair_id))
                for job in pair["jobs"]:
                    root = directory / job["condition"]
                    run = (
                        root
                        / "runtime-hermes/.runs"
                        / f"pilot-hermes-{job['condition']}-{job['map']}-{pair_id[:12]}"
                    )
                    require(
                        job["id"] in pair["dispatched_jobs"]
                        and root.resolve().parent == directory.resolve()
                        and run.resolve().is_relative_to(root.resolve()),
                        "Recovery path is outside its owned pair",
                    )
                    if args.apply:
                        locks.enter_context(exclusive(root / "runner.owner.lock"))
                        locks.enter_context(ownership(run))
                    inspected = inspect_job(
                        root,
                        run,
                        job,
                        auth,
                        (args.from_utc, args.until_utc),
                        args.incident,
                    )
                    jobs.append((job, root, run, inspected))
            scheduled([job for job, _, _, _ in jobs])
            if args.apply:
                for job, root, run, inspected in jobs:
                    stage(root, run, inspected, args.incident)
                for _, root, _, _ in jobs:
                    history = root / "recovery" / args.incident
                    if (root / "driver-exit.json").exists():
                        (root / "driver-exit.json").rename(
                            history / "previous-driver-exit.json"
                        )
                    (root / "paused.json").rename(history / "released-paused.json")
            for job, _, _, (pilot, _, _, record) in jobs:
                outputs.append(
                    {
                        "model": job["model"],
                        "map": job["map"],
                        "condition": job["condition"],
                        "task": record["task_id"],
                        "prefix": len(pilot["sessions"]),
                        "interrupted_game": record["partial_game"],
                        "prior_model_calls": record["prior_model_calls"],
                    }
                )
        if args.apply:
            # A normal timer may acquire the released job immediately. IgnoreNew
            # and the original runner lock continue to enforce one live owner.
            scheduled([job for job, _, _, _ in jobs], start=True)
    print(
        json.dumps(
            {"utc": utc(), "applied": args.apply, "jobs": outputs}, ensure_ascii=True
        )
    )


if __name__ == "__main__":
    main()
