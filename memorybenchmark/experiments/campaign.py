"""Dispatch a frozen paired study in bounded gateway queues."""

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
import shutil
from subprocess import SubprocessError

from scripts.run_lunatic_recall_pilot import probe

from ..ga_runtime import filesystem_path
from ..map_catalog import MAPS
from ..watch import atomic_json
from .config import RuntimeConfig
from .repository import exclusive, utc
from .scheduler import WindowsScheduler
from .service import ExperimentService


PROJECT = Path(__file__).resolve().parents[2]
STUDY_FILE = "config/ijcai-trajectory-study.json"
AUTHORIZATION = "config/authorized-ijcai-trajectory-campaign.json"


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def plan_study(project, authorization):
    if authorization["schema"] != "benchmark-campaign-1":
        raise ValueError("Unsupported campaign authorization")
    study_bytes = (project / STUDY_FILE).read_bytes()
    if sha256(study_bytes).hexdigest() != authorization["study_sha256"]:
        raise ValueError("Study design differs from the authorized matrix")
    study = json.loads(study_bytes)
    if study["conditions"] != ["retain", "clear"] or study["movement_mode"] != "step":
        raise ValueError("The study requires matched native single-step arms")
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
        2 * study["maps"][map_id]["tasks_per_condition"]
        for _, map_id in requests.keys() - reused.keys()
    )
    if remaining != authorization["remaining_task_outcomes"]:
        raise ValueError("The queue differs from the authorized task count")
    for (model, map_id), row in reused.items():
        if (
            row["design_id"] != study["maps"][map_id]["design_id"]
            or row["tasks"] != 2 * study["maps"][map_id]["tasks_per_condition"]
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
            return {
                "phase": "sealed",
                "completed": result["tasks"],
                "successes": result["successes"],
                "archive_sha256": archive["sha256"],
            }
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
            row["successes"] = sum(session["success"] is True for session in sessions)
            if len(sessions) < len(pilot["tasks"]):
                row["current_task"] = pilot["tasks"][len(sessions)]
    return row


def snapshot(service, requests, reused, control, registry):
    rows = []
    for key, request in requests.items():
        model, map_id = key
        gateway = registry["models"][model]["gateway"]
        row = {"model": model, "map": map_id, "gateway": gateway}
        if key in reused:
            rows.append({**row, **reused[key], "phase": "existing_sealed"})
            continue
        pair_id = service.repository.pair_id(request["request_id"])
        row["pair_id"] = pair_id
        row["phase"] = "pending"
        pair = service.repository.read(pair_id)
        if pair:
            if [job["condition"] for job in pair["jobs"]] != ["retain", "clear"]:
                raise ValueError("A queued pair must own both memory conditions")
            if pair["selection"] != {
                key: request[key] for key in ("model", "map", "movement_mode")
            }:
                raise ValueError("The study request ID belongs to another selection")
            row["phase"] = "active" if pair["phase"] == "dispatched" else "prepared"
            row["arms"] = []
            for job in pair["jobs"]:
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


def dispatch_candidates(rows, pair_limit, *, held_gateways=()):
    lanes = {}
    for row in rows:
        if row["gateway"] not in held_gateways:
            lanes.setdefault(row["gateway"], []).append(row)
    available = []
    for lane in lanes.values():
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
        available.append(ready[: max(0, pair_limit - occupied)])
    return [row for round_ in zip_longest(*available) for row in round_ if row is not None]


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
    for job in pair["jobs"]:
        if any(job[name] != review[name] for name in review):
            raise ValueError("The saved job differs from the managed preview")
        design = (
            Path(job["root"])
            / "runtime-hermes/memorybenchmark/data"
            / selected["design_file"]
        )
        if sha256(design.read_bytes()).hexdigest() != selected["design_sha256"]:
            raise ValueError("The job did not freeze the authorized map bytes")
    return pair["jobs"]


def probe_pair(jobs, config, baseline):
    for job in jobs:
        probe(job, config, baseline)


def can_start_pair(config):
    capacity = free_resources(config.private_root)
    return capacity["disk_free_bytes"] >= max(24, config.minimum_free_gib) * 2**30 and (
        capacity["memory_free_bytes"] is None or capacity["memory_free_bytes"] >= 6 * 2**30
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


def check_campaign(runtime_path, control, *, dispatch):
    control = control.resolve()
    authorization = read(PROJECT / AUTHORIZATION)
    if control.name != authorization["id"]:
        raise ValueError(
            "Campaign controller directory does not match its authorization"
        )
    pair_limit = authorization.get("parallel_pairs_per_gateway", 1)
    if type(pair_limit) is not int or pair_limit < 1:
        raise ValueError("Each gateway needs a positive paired concurrency limit")
    study, requests, reused = plan_study(PROJECT, authorization)
    config = replace(RuntimeConfig.load(runtime_path), project=PROJECT)
    if not control.is_relative_to(config.private_root.resolve()):
        raise ValueError("Campaign controller escaped the managed private root")
    service = ExperimentService(
        config,
        WindowsScheduler(),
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
        if dispatch:
            dispatch_pairs(
                service,
                study,
                authorization,
                control,
                requests,
                dispatch_candidates(rows, pair_limit, held_gateways=held_gateways),
            )
            rows = snapshot(service, requests, reused, control, registry)
        report = {
            "utc": utc(),
            "resources": free_resources(config.private_root),
            "planned_pairs": len(requests),
            "existing_sealed_pairs": len(reused),
            "parallel_pairs_per_gateway": pair_limit,
            "held_gateways": held_gateways,
            "rows": rows,
        }
        if dispatch:
            atomic_json(control / "queue-status.json", report)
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
    parser.add_argument("--observe", action="store_true")
    args = parser.parse_args()
    try:
        report = check_campaign(
            args.runtime_config, args.control, dispatch=not args.observe
        )
    except BlockingIOError:
        return
    print(json.dumps({"utc": report["utc"], "planned_pairs": report["planned_pairs"]}))


if __name__ == "__main__":
    main()
