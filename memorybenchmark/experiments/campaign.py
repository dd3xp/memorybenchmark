"""Dispatch a frozen study in bounded gateway queues."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
import ctypes
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import shutil
from subprocess import SubprocessError

from scripts.run_lunatic_recall_pilot import probe

from ..ga_runtime import filesystem_path
from ..map_catalog import MAPS
from ..prototypes.station_pilot import TASK_ONLY_PROMPT_PROTOCOL
from ..watch import atomic_json
from .calibration import unified_repeat_first_choice_success
from .config import RuntimeConfig, runtime_directory
from .counterfactual import publish_comparison
from .repository import PairRepository, exclusive, utc
from .scheduler import WindowsScheduler
from .service import ExperimentService


PROJECT = Path(__file__).resolve().parents[2]
STUDY_FILE = "config/ijcai-trajectory-study.json"
AUTHORIZATION = "config/authorized-ijcai-trajectory-campaign.json"


def authorization_path(project, name):
    if not re.fullmatch(r"authorized-[a-z0-9-]+\.json", name):
        raise ValueError("Select a server-owned campaign authorization filename")
    return project / "config" / name


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def plan_study(project, authorization):
    if authorization["schema"] != "benchmark-campaign-1":
        raise ValueError("Unsupported campaign authorization")
    study_name = authorization.get("study_file", Path(STUDY_FILE).name)
    if not re.fullmatch(r"[a-z0-9-]+\.json", study_name):
        raise ValueError("Select a server-owned study filename")
    study_bytes = (project / "config" / study_name).read_bytes()
    if sha256(study_bytes).hexdigest() != authorization["study_sha256"]:
        raise ValueError("Study design differs from the authorized matrix")
    study = json.loads(study_bytes)
    movement = authorization.get("movement_mode", "step")
    conditions = authorization.get("conditions", study["conditions"])
    prompt_protocol = authorization.get("prompt_protocol")
    if (
        conditions not in (["retain"], ["clear"], ["retain", "clear"])
        or not set(conditions) <= set(study["conditions"])
        or prompt_protocol not in (None, TASK_ONLY_PROMPT_PROTOCOL)
        or study["agent"] not in ("hermes", "ga")
        or study["agent"] != authorization.get("agent", "hermes")
        or movement not in ("step", "route")
        or study["movement_mode"] != movement
    ):
        raise ValueError("The study does not match the authorized native mode")
    if study["agent"] == "ga" and (
        authorization.get("sealed_pairs")
        or not re.fullmatch(
            r"[a-f0-9]{64}", authorization.get("native_archive_sha256", "")
        )
    ):
        raise ValueError("GenericAgent requires a pinned archive and fresh experiments")
    study["conditions"] = conditions
    maps = authorization.get("maps", list(study["maps"]))
    models = authorization.get("models", list(study["context_tokens"]))
    if (
        len(maps) != len(set(maps))
        or not set(maps) <= study["maps"].keys()
        or len(models) != len(set(models))
        or not set(models) <= study["context_tokens"].keys()
    ):
        raise ValueError("Authorized selections differ from the frozen study")
    study["maps"] = {map_id: study["maps"][map_id] for map_id in maps}
    study["context_tokens"] = {
        model: study["context_tokens"][model] for model in models
    }
    reused = {(row["model"], row["map"]): row for row in authorization["sealed_pairs"]}
    if len(reused) != len(authorization["sealed_pairs"]):
        raise ValueError("Repeated sealed pair in the authorization")
    requests = {
        (model, map_id): {
            "model": model,
            "map": map_id,
            "movement_mode": study["movement_mode"],
            "request_id": (
                f"{authorization['id']}-{sha256(f'{model}:{map_id}'.encode()).hexdigest()[:24]}"
            ),
        }
        for map_id in study["maps"]
        for model in study["context_tokens"]
    }
    if not reused.keys() <= requests.keys() or (
        len(requests) - len(reused) != authorization["remaining_pairs"]
    ):
        raise ValueError("The queue differs from the authorized pair count")
    remaining = sum(
        len(conditions) * study["maps"][map_id]["tasks_per_condition"]
        for _, map_id in requests.keys() - reused.keys()
    )
    if remaining != authorization["remaining_task_outcomes"]:
        raise ValueError("The queue differs from the authorized task count")
    for (model, map_id), row in reused.items():
        if (
            row["design_id"] != study["maps"][map_id]["design_id"]
            or row["tasks"]
            != len(conditions) * study["maps"][map_id]["tasks_per_condition"]
            or row["context_tokens"] != study["context_tokens"][model]
        ):
            raise ValueError("A reused pair does not match the study")
    return study, requests, reused


def job_status(job, root):
    result = read(root / "result.json", {})
    archive = result.get("archive", {})
    if archive.get("contents_verified") and (
        read(root / "retention.json", {}).get("phase") == "complete"
        and read(root / "driver-exit.json", {}).get("exit_code") == 0
    ):
        verified = (
            archive["name"] == "evidence.zip"
            and (root / "evidence.zip").is_file()
            and (root / "evidence.zip").stat().st_size == archive["bytes"]
            and result["tasks"] == job["tasks_per_condition"]
        )
        if verified:
            terminal = {
                "phase": "sealed",
                "completed": result["tasks"],
                "archive_sha256": archive["sha256"],
            }
            if job.get("design_id", "").endswith(
                ("-unified-1.0", "-unified-1.1", "-unified-1.2")
            ):
                audited_tasks = read(root / "audit-result.json")["rows"]
                terminal["repeat_first_choice_success"] = (
                    unified_repeat_first_choice_success(audited_tasks)
                )
                terminal["processing_accuracy"] = processing_accuracy(audited_tasks)
                terminal["processing_task_error_rate"] = processing_task_error_rate(
                    audited_tasks
                )
            return terminal
        return {"phase": "needs_attention", "error_type": "SealedArchiveMismatch"}

    status = read(root / "status.json", {})
    paused = read(root / "paused.json", {})
    held = read(root / "operator-gateway-hold.json", {})
    row = {
        "phase": status.get("phase", "queued"),
        "completed": status.get("completed", 0),
        "status_utc": status.get("utc"),
    }
    if held:
        row.update(phase="operator_held", hold_utc=held["utc"])
    elif paused:
        row["phase"] = "needs_attention"
        row["error_type"] = paused.get("type")
    if status.get("transport"):
        row["transport"] = status["transport"]
    if status.get("run"):
        run = filesystem_path(Path(status["run"]).resolve())
        if not run.is_relative_to(filesystem_path(root.resolve())):
            raise ValueError("Run escaped its paired job root")
        pilot = read(run / "pilot.json", {})
        if pilot:
            sessions = [
                session
                for session in pilot["sessions"]
                if session["infrastructure_ok"] is True
            ]
            row["completed"] = len(sessions)
            if len(sessions) < len(pilot["tasks"]):
                row["current_task"] = pilot["tasks"][len(sessions)]
    return row


def processing_accuracy(rows):
    """Pool correct processing actions and attempts, excluding first episodes separately."""
    all_attempts = {"correct": 0, "attempts": 0}
    revisits = {"correct": 0, "attempts": 0}
    seen = set()
    for row in rows:
        for operation in row["processing_operations"]:
            key = operation["material"], operation["operation"]
            attempts, correct = (
                operation["process_attempts"],
                operation["successful_processes"],
            )
            if not 0 <= correct <= attempts:
                raise ValueError(
                    "Inconsistent processing action counts in strict audit"
                )
            all_attempts["correct"] += correct
            all_attempts["attempts"] += attempts
            if key in seen:
                revisits["correct"] += correct
                revisits["attempts"] += attempts
            if attempts:
                seen.add(key)
    return {"all": all_attempts, "after_first_encounter": revisits}


def processing_task_error_rate(rows):
    """Count audited tasks with a processing error on a previously attempted goal."""
    seen_goals = set()
    tasks_with_errors = 0
    for row in rows:
        attempted_goals = set()
        has_repeat_error = False
        for operation in row["processing_operations"]:
            attempts = operation["process_attempts"]
            if not attempts:
                continue
            chain = "combined" if operation["composition"] else operation["operation"]
            goal = operation["material"], chain
            if goal in seen_goals and operation["successful_processes"] < attempts:
                has_repeat_error = True
            attempted_goals.add(goal)
        tasks_with_errors += has_repeat_error
        seen_goals.update(attempted_goals)
    total_tasks = len(rows)
    return {
        "tasks_with_errors": tasks_with_errors,
        "total_tasks": total_tasks,
        "rate": tasks_with_errors / total_tasks if total_tasks else None,
    }


def snapshot(service, requests, reused, control, registry):
    rows = []
    for key, request in requests.items():
        model, map_id = key
        gateway = registry["models"][model]["gateway"]
        row = {"model": model, "map": map_id, "gateway": gateway}
        if key in reused:
            sealed = {
                name: value
                for name, value in reused[key].items()
                if name != "successes"
            }
            if "arms" in sealed:
                sealed["arms"] = [
                    {name: value for name, value in arm.items() if name != "successes"}
                    for arm in sealed["arms"]
                ]
            rows.append({**row, **sealed, "phase": "existing_sealed"})
            continue
        pair_id = service.repository.pair_id(request["request_id"])
        row["pair_id"] = pair_id
        row["phase"] = "pending"
        pair = service.repository.read(pair_id)
        if pair:
            if pair["selection"] != {
                key: request[key] for key in ("model", "map", "movement_mode")
            }:
                raise ValueError("The study request ID belongs to another selection")
            selection = service.public_pair(pair)
            row["phase"] = (
                "active" if selection["phase"] == "dispatched" else "prepared"
            )
            row["arms"] = []
            for job in service.selected_jobs(pair):
                root = service.repository.pair_directory(pair_id) / job["condition"]
                if Path(job["root"]).resolve() != root.resolve():
                    raise ValueError("A queued job escaped its pair")
                row["arms"].append(
                    {
                        "id": job["id"],
                        "condition": job["condition"],
                        **job_status(job, root),
                    }
                )
            if all(arm["phase"] == "sealed" for arm in row["arms"]):
                row["phase"] = "sealed"
            elif any(arm["phase"] == "operator_held" for arm in row["arms"]):
                row["phase"] = "operator_held"
            elif any(arm["phase"] == "needs_attention" for arm in row["arms"]):
                row["phase"] = "needs_attention"
        fault = read(control / "dispatch-errors" / f"{pair_id}.json")
        if fault:
            row.update(phase="needs_attention", dispatch_error=fault)
        rows.append(row)
    return rows


def priority_slots(project, control, authorization, registry):
    """Allow an older, independent queue to fill its own open slots first.

    Each unfinished row might run before our next snapshot, including pending
    rows. Only released slots that the older queue cannot refill are safe.
    """
    policy = authorization.get("priority_authorization")
    if policy is None:
        return {}
    body = authorization_path(project, policy["name"]).read_bytes()
    if sha256(body).hexdigest() != policy["sha256"]:
        raise ValueError("Priority authorization changed")
    prior = json.loads(body)
    limit = authorization["parallel_pairs_per_gateway"]
    if (
        not re.fullmatch(r"[a-z0-9-]+", prior["id"])
        or prior["id"] == authorization["id"]
        or prior.get("priority_authorization") is not None
        or prior["parallel_pairs_per_gateway"] != limit
    ):
        raise ValueError("Incompatible priority queue")
    study, requests, reused = plan_study(project, prior)
    directory = control.parent / prior["id"]
    report = read(directory / "queue-status.json", {})
    rows = report.get("rows", [])
    if (
        len(rows) != len(requests)
        or {(r["model"], r["map"]) for r in rows} != requests.keys()
        or report.get("conditions") != study["conditions"]
        or report.get("parallel_pairs_per_gateway") != limit
    ):
        raise ValueError("Missing or inconsistent priority queue status")
    reserved = {}
    for row in rows:
        key = row["model"], row["map"]
        gateway = registry["models"][row["model"]]["gateway"]
        expected = (
            reused[key]["pair_id"]
            if key in reused
            else PairRepository.pair_id(requests[key]["request_id"])
        )
        if row["pair_id"] != expected or row["gateway"] != gateway:
            raise ValueError("Priority queue job mismatch")
        terminal = "existing_sealed" if key in reused else "sealed"
        if row["phase"] != terminal:
            reserved[gateway] = min(limit, reserved.get(gateway, 0) + 1)
    for gateway in read(directory / "gateway-holds.json", {}):
        reserved[gateway] = limit
    return reserved


def dispatch_candidates(rows, pair_limit, *, held_gateways=(), reserved=None):
    lanes = {}
    for row in rows:
        if row["gateway"] not in held_gateways:
            lanes.setdefault(row["gateway"], []).append(row)
    available = []
    for gateway, lane in lanes.items():
        occupied = sum(
            row["phase"] in ("active", "needs_attention", "operator_held")
            for row in lane
        )
        ready = [
            row
            for phase in ("prepared", "pending")
            for row in lane
            if row["phase"] == phase
        ]
        free = pair_limit - occupied - (reserved or {}).get(gateway, 0)
        available.append(ready[: max(0, free)])
    return [
        row for round_ in zip_longest(*available) for row in round_ if row is not None
    ]


def free_resources(root):
    memory = None
    if os.name == "nt":
        info = (ctypes.c_ulonglong * 8)()
        info[0] = ctypes.sizeof(info)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
            raise OSError("Could not measure available Windows memory")
        memory = info[2]
    return {
        "disk_free_bytes": shutil.disk_usage(root).free,
        "memory_free_bytes": memory,
    }


def prepare_pair(service, study, request):
    model, map_id = request["model"], request["map"]
    selected = study["maps"][map_id]
    if (
        sha256(service.design_path(map_id).read_bytes()).hexdigest()
        != selected["design_sha256"]
    ):
        raise ValueError("The selected map changed after the study was frozen")
    review = service.preview(request)
    if any(
        review[key] != value
        for key, value in {
            "design_id": selected["design_id"],
            "tasks_per_condition": selected["tasks_per_condition"],
            "context_tokens": study["context_tokens"][model],
            "conditions": study["conditions"],
            "agent": study["agent"],
        }.items()
    ):
        raise ValueError("The managed preview differs from the study")
    prepared = service.prepare(request)
    pair = service.repository.read(prepared["id"])
    jobs = service.selected_jobs(pair)
    job_review = {
        name: value
        for name, value in review.items()
        if name not in ("conditions", "total_tasks")
    }
    for job in jobs:
        if any(job[name] != value for name, value in job_review.items()):
            raise ValueError("The saved job differs from the managed preview")
        design = (
            runtime_directory(job["root"], job["agent"])
            / "memorybenchmark/data"
            / selected["design_file"]
        )
        if sha256(design.read_bytes()).hexdigest() != selected["design_sha256"]:
            raise ValueError("The job did not freeze the authorized map bytes")
    return jobs


def probe_pair(jobs, config, baseline):
    for job in jobs:
        probe(job, config, baseline)


def can_start_pair(config):
    capacity = free_resources(config.private_root)
    return capacity["disk_free_bytes"] >= max(24, config.minimum_free_gib) * 2**30 and (
        capacity["memory_free_bytes"] is None
        or capacity["memory_free_bytes"] >= 6 * 2**30
    )


def record_dispatch_error(control, pair_id, error):
    errors = control / "dispatch-errors"
    errors.mkdir(exist_ok=True)
    atomic_json(
        errors / f"{pair_id}.json",
        {"utc": utc(), "type": type(error).__name__, "message": str(error)},
    )


def dispatch_pairs(service, study, authorization, control, requests, candidates):
    """Prepare in gateway order, verifying independent pairs while others dispatch."""
    errors = (OSError, RuntimeError, ValueError, SubprocessError)
    config = service.config
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = {}
        for candidate in candidates:
            if not can_start_pair(config):
                break
            pair_id = candidate["pair_id"]
            request = requests[candidate["model"], candidate["map"]]
            try:
                jobs = prepare_pair(service, study, request)
            except BlockingIOError:
                continue
            except errors as error:
                record_dispatch_error(control, pair_id, error)
                continue
            checked = pool.submit(
                probe_pair, jobs, config, authorization["baseline_sha256"]
            )
            pending[checked] = (candidate, request)

        for checked in as_completed(pending):
            candidate, request = pending[checked]
            try:
                checked.result()
                holds = read(control / "gateway-holds.json", {})
                if candidate["gateway"] not in holds and can_start_pair(config):
                    service.create(request)
            except BlockingIOError:
                continue
            except errors as error:
                record_dispatch_error(control, candidate["pair_id"], error)


def trial_scope(rows, authorization, control):
    """Keep other maps ineligible until both review and timed evidence agree."""
    trial = authorization.get("recall_trial")
    if not trial:
        return rows
    pilots = [r for r in rows if r["map"] == trial["map"]]
    if len(pilots) != 1:
        raise ValueError("A retrieval trial needs one unique pilot")
    pilot = pilots[0]
    if pilot["phase"] != "sealed":
        return pilots
    (arm,) = pilot["arms"]
    review = read(control / "trial-accepted.json", {})
    if not (
        arm["condition"] == "retain"
        and arm["completed"] == trial["last"]
        and review.get("job_id") == arm["id"]
        and review.get("archive_sha256") == arm["archive_sha256"]
        and review.get("policy") == authorization["task_review_policy"]
    ):
        return pilots
    observer = read(control / "ga-recall.json", {})
    key = pilot["pair_id"]
    if key in observer.get("errors", {}):
        return pilots
    evidence = observer.get("pairs", {}).get(key, {})
    verified = review.get("relevant_documents", {})
    count = 0
    for i in range(trial["first_repeat"], trial["last"] + 1):
        task = f"T{i}"
        record = evidence.get(task)
        if not record or record["task"] != task:
            return pilots
        if any(
            r["before_first_process"]
            and r["during_play"]
            and not r["at_close"]
            and r["document_sha256"] == verified.get(task)
            for r in record["reads"]
        ):
            count += 1
    return rows if count >= trial["minimum_early_relevant"] else pilots


def check_campaign(runtime_path, control, *, dispatch, authorization_name=None):
    control = control.resolve()
    policy = authorization_path(PROJECT, authorization_name or Path(AUTHORIZATION).name)
    authorization = read(policy)
    if control.name != authorization["id"]:
        raise ValueError(
            "Campaign controller directory does not match its authorization"
        )
    pair_limit = authorization.get("parallel_pairs_per_gateway", 1)
    if type(pair_limit) is not int or pair_limit < 1:
        raise ValueError("Each gateway needs a positive paired concurrency limit")
    study, requests, reused = plan_study(PROJECT, authorization)
    config = replace(RuntimeConfig.load(runtime_path), project=PROJECT)
    if config.agent != study["agent"] or (
        config.native_archive_sha256 != authorization.get("native_archive_sha256")
    ):
        raise ValueError("The server native runtime differs from the authorization")
    if not control.is_relative_to(config.private_root.resolve()):
        raise ValueError("Campaign controller escaped the managed private root")
    service = ExperimentService(
        config,
        WindowsScheduler(),
        conditions=tuple(study["conditions"]),
        prompt_protocol=authorization.get("prompt_protocol"),
        maps={
            map_id: (MAPS[map_id][0], spec["design_id"], spec["design_file"])
            for map_id, spec in study["maps"].items()
        },
    )
    registry = config.gateways()
    lock = exclusive(control / "campaign.lock") if dispatch else nullcontext()
    with lock:
        rows = snapshot(service, requests, reused, control, registry)
        held_gateways = read(control / "gateway-holds.json", {})
        reserved = priority_slots(PROJECT, control, authorization, registry)
        if dispatch:
            dispatch_pairs(
                service,
                study,
                authorization,
                control,
                requests,
                dispatch_candidates(
                    trial_scope(rows, authorization, control),
                    pair_limit,
                    held_gateways=held_gateways,
                    reserved=reserved,
                ),
            )
            rows = snapshot(service, requests, reused, control, registry)
        report = {
            "utc": utc(),
            "agent": study["agent"],
            "resources": free_resources(config.private_root),
            "planned_pairs": len(requests),
            "conditions": study["conditions"],
            "planned_task_outcomes": sum(
                len(study["conditions"]) * study["maps"][map_id]["tasks_per_condition"]
                for _, map_id in requests
            ),
            "existing_sealed_pairs": len(reused),
            "parallel_pairs_per_gateway": pair_limit,
            "held_gateways": held_gateways,
            "rows": rows,
        }
        if "priority_authorization" in authorization:
            report["reserved_gateway_slots"] = reserved
        if dispatch:
            atomic_json(control / "queue-status.json", report)
            if "external_reference" in authorization:
                publish_comparison(
                    PROJECT,
                    service.repository,
                    authorization["external_reference"],
                    rows,
                    control / "counterfactual-comparison.json",
                )
        else:
            history = control / "hourly"
            history.mkdir(exist_ok=True)
            hour = datetime.now(timezone.utc).strftime("%Y%m%dT%HZ")
            atomic_json(history / f"{hour}.json", report)
            atomic_json(control / "hourly-status.json", report)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-config", required=True, type=Path)
    parser.add_argument("--control", required=True, type=Path)
    parser.add_argument(
        "--authorization", help="Server-owned authorization filename in config"
    )
    parser.add_argument("--observe", action="store_true")
    args = parser.parse_args()
    try:
        report = check_campaign(
            args.runtime_config,
            args.control,
            dispatch=not args.observe,
            authorization_name=args.authorization,
        )
    except BlockingIOError:
        return
    if (
        not args.observe
        and report["agent"] == "ga"
        and report["conditions"] == ["retain"]
    ):
        policy = read(
            authorization_path(PROJECT, args.authorization or Path(AUTHORIZATION).name)
        )
        if policy.get("observe_memory_reads") is True:
            try:
                from .ga_recall import observe_campaign

                observe_campaign(
                    args.control,
                    RuntimeConfig.load(args.runtime_config).experiments,
                    report["rows"],
                )
            except Exception as error:
                # No scientific retry or dispatch failure on a reporting error.
                print(json.dumps({"recall_observation_error": type(error).__name__}))
    print(json.dumps({"utc": report["utc"], "planned_pairs": report["planned_pairs"]}))


if __name__ == "__main__":
    main()
