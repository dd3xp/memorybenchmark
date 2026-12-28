"""Continue one owned, timed-out zero-model preflight on its original source."""

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import errno
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def baseline_digest(receipt):
    return sha256(json.dumps(receipt["baseline"], sort_keys=True).encode()).hexdigest()


def passed_receipt(path, job, expected_baseline):
    receipt = read(path)
    require(
        receipt["passed"] is True
        and receipt["model_calls"] == 0
        and receipt["source_digest"] == job["source_digest"]
        and baseline_digest(receipt) == expected_baseline,
        "Preflight receipt differs from the frozen source or original baseline",
    )
    return receipt


def check_empty_preflight(run):
    require(
        run.is_dir()
        and not run.is_symlink()
        and not getattr(run, "is_junction", lambda: False)()
        and not any(run.iterdir()),
        "Expected an owned empty run from before native-source publication",
    )


@contextmanager
def campaign_lock(exclusive, path):
    deadline = time.monotonic() + 120
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(exclusive(path))
                break
            except OSError as error:
                if (
                    error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)
                    or time.monotonic() >= deadline
                ):
                    raise
                time.sleep(2)
        yield


def recover(args):
    control = args.control.resolve(strict=True)
    source = args.source.resolve(strict=True)
    repair = args.repair.resolve(strict=True)
    require(
        source.parent == control and repair.parent == control / "repairs",
        "Source and repair must belong to the authorized campaign",
    )
    sys.path.insert(0, str(source))
    from memorybenchmark.experiments.campaign import AUTHORIZATION, plan_study
    from memorybenchmark.experiments.config import RuntimeConfig
    from memorybenchmark.experiments.repository import PairRepository, exclusive, utc
    from memorybenchmark.experiments.service import ExperimentService
    from memorybenchmark.watch import atomic_json

    config = replace(RuntimeConfig.load(args.runtime_config), project=source)
    authorization = read(source / AUTHORIZATION)
    require(
        control.name == authorization["id"]
        and control.is_relative_to(config.private_root.resolve()),
        "Recovery does not belong to the configured campaign",
    )
    _, requests, reused = plan_study(source, authorization)
    selection = (args.model, args.map)
    require(
        selection in requests and selection not in reused,
        "Recovery must select an authorized new pair",
    )
    pair_id = PairRepository.pair_id(requests[selection]["request_id"])
    require(pair_id == args.pair, "Authorized request ID differs from the repair")
    repository = ExperimentService(config, None).repository
    root = repository.pair_directory(pair_id).resolve(strict=True)
    error_path = control / "dispatch-errors" / f"{pair_id}.json"
    baseline = authorization["baseline_sha256"]
    failed = root / args.condition
    failure = repair / "dispatch-error-before.json"
    intent = repair / "recovery-intent.json"
    receipt = repair / "recovery-result.json"
    boundary = control / "campaign.lock"

    def review():
        pair = repository.read(pair_id)
        require(
            pair["phase"] == "prepared"
            and [job["condition"] for job in pair["jobs"]] == ["retain", "clear"]
            and pair["selection"]["model"] == args.model
            and pair["selection"]["map"] == args.map,
            "Experiment pair is no longer prepared and owned",
        )
        for job in pair["jobs"]:
            arm = root / job["condition"]
            require(
                arm.resolve() == arm
                and Path(job["root"]).resolve() == arm
                and job["pair_id"] == pair_id
                and job["model"] == args.model
                and job["map"] == args.map
                and read(arm / "job.json") == job
                and not any(
                    (arm / filename).exists()
                    for filename in (
                        "driver-started.json",
                        "driver-exit.json",
                        "paused.json",
                        "operator-gateway-hold.json",
                    )
                ),
                "The arm has a different owner, a dispatch, or a manual pause",
            )
        holds = control / "gateway-holds.json"
        gateway = config.gateways()["models"][args.model]["gateway"]
        require(
            not holds.exists() or gateway not in read(holds),
            "The selected gateway is held by the operator",
        )
        jobs = {job["condition"]: job for job in pair["jobs"]}
        peer = "clear" if args.condition == "retain" else "retain"
        passed_receipt(root / peer / "preflight.json", jobs[peer], baseline)
        error_bytes = error_path.read_bytes()
        error = json.loads(error_bytes)
        message = error.get("message", "").replace("\\\\", "\\").lower()
        require(
            error["type"] == "TimeoutExpired"
            and error["utc"] == args.error_utc
            and "--preflight-job" in message
            and str(failed / "job.json").lower() in message
            and message.endswith(f"timed out after {args.original_timeout} seconds"),
            "Dispatch error is not the observed timeout for this side",
        )
        return jobs[args.condition], error_bytes

    job, original_error = review()
    runtime = failed / "runtime-hermes"
    run = runtime / ".runs" / f"pilot-hermes-{args.condition}-{args.map}-{pair_id[:12]}"
    owner = run.with_name(run.name + ".owner.lock")
    require(
        owner.is_file()
        and run.resolve() == run
        and run.is_relative_to(runtime)
        and not (failed / "preflight.json").exists(),
        "Timed-out preflight is no longer at the observed boundary",
    )
    check_empty_preflight(run)
    review_record = {
        "utc": utc(),
        "pair": pair_id,
        "job": job["id"],
        "condition": args.condition,
        "source_digest": job["source_digest"],
        "baseline_sha256": baseline,
        "preflight_timeout_before_seconds": args.original_timeout,
        "preflight_timeout_seconds": args.timeout,
        "original_error_sha256": sha256(original_error).hexdigest(),
        "failed_run": str(run),
        "owner_lock_modified_ns": owner.stat().st_mtime_ns,
    }
    if not args.apply:
        return {
            **review_record,
            "phase": "ready_for_one_side_recovery",
            "model_calls": 0,
        }

    with exclusive(repair / "repair.owner.lock"):
        require(
            not any(path.exists() for path in (intent, receipt, failure)),
            "This recovery already has an attempt record",
        )
        with campaign_lock(exclusive, boundary), exclusive(owner):
            require(review() == (job, original_error), "Preflight boundary changed")
            check_empty_preflight(run)
            with failure.open("xb") as stream:
                stream.write(original_error)
            atomic_json(intent, {**review_record, "phase": "prepared_to_move"})
            preserved = repair / "incomplete-run-before"
            run.rename(preserved)
            atomic_json(intent, {**review_record, "phase": "preflight_in_progress"})

        try:
            with (
                (repair / "preflight.stdout.log").open("xb") as stdout,
                (repair / "preflight.stderr.log").open("xb") as stderr,
            ):
                result = subprocess.run(
                    [
                        str(config.python),
                        "-B",
                        "-X",
                        "utf8",
                        "-m",
                        "scripts.run_hard_calibration",
                        "--preflight-job",
                        str(failed / "job.json"),
                    ],
                    cwd=runtime,
                    stdout=stdout,
                    stderr=stderr,
                    timeout=args.timeout,
                    check=False,
                )
            require(result.returncode == 0, "Recovered zero-model preflight failed")
            passed_receipt(failed / "preflight.json", job, baseline)
            with campaign_lock(exclusive, boundary):
                require(review() == (job, original_error), "Dispatch boundary changed")
                shutil.copy2(failed / "preflight.json", repair / "preflight-pass.json")
                error_path.rename(repair / "dispatch-error-cleared.json")
                outcome = {
                    **review_record,
                    "utc": utc(),
                    "phase": "ready_for_original_queue",
                    "model_calls": 0,
                }
                atomic_json(receipt, outcome)
            return outcome
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            atomic_json(
                receipt,
                {
                    **review_record,
                    "utc": utc(),
                    "phase": "preflight_recovery_needs_review",
                    "error_type": type(error).__name__,
                },
            )
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("runtime-config", "control", "source", "repair"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("pair", "model", "map", "error-utc"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--condition", choices=("retain", "clear"), required=True)
    parser.add_argument("--original-timeout", type=int, required=True)
    parser.add_argument("--timeout", type=int, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    require(
        0 < args.original_timeout < args.timeout <= 604800,
        "Recovery timeout must fit the infrastructure window",
    )
    print(json.dumps(recover(args), ensure_ascii=True))


if __name__ == "__main__":
    main()
