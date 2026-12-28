"""Exercise the official GA loop, host MCP and checkpoints without a gateway."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from memorybenchmark.experiments.boundary import execute
from memorybenchmark.experiments.config import RuntimeConfig
from memorybenchmark.ga_runtime import memory_manifest
from memorybenchmark.ga_worker import FINAL_OPPORTUNITY
from memorybenchmark.prototypes.station_capability import load_design
from memorybenchmark.prototypes.station_independent import initialize, ownership
from memorybenchmark.prototypes.station_pilot import TASK_ONLY_PROMPT_PROTOCOL
from memorybenchmark.prototypes.station_routes import shortest_route
from memorybenchmark.recovery_runtime import RecoveryJail, install
from scripts.build_ga_review import POLICY
from scripts.check_station_native_sessions import ScriptedResponses
from scripts.report_station_experiment import report


def fixture(design, tasks, *, review=False):
    tools = []
    for number, task in enumerate(tasks):
        start = design["tasks"][task]["start"]
        path = next(
            path[1:3]
            for node in design["public"]["locations"]
            for path, _ in [shortest_route(design, start, node)]
            if len(path) >= 3
        )
        tools.append(("game_action", {"action": "move", "path": path}))
        operation = "Path('temporary').touch()"
        if number:
            operation = "assert not Path('temporary').exists(); print('observed_' + p.read_text())"
        elif not review:
            operation += "; p.write_text('retained_42')"
        script = (
            "from pathlib import Path; p=Path('../memory/test-only.txt'); " + operation
        )
        tools.append(("code_run", {"type": "python", "script": script}))
        # One main turn receives the last tool result before the final phase.
        tools.append(None)
        if review:
            path = "../memory/test-only.txt"
            if number:
                tools.append(
                    (
                        "file_patch",
                        dict(
                            path=path,
                            old_content="retained_42",
                            new_content="retained_43",
                        ),
                    )
                )
            else:
                tools.append(("file_write", dict(path=path, content="retained_42")))
                tools.append(
                    (
                        "file_patch",
                        dict(
                            path="../memory/global_mem_insight.txt",
                            old_content="L3: memory_cleanup_sop",
                            new_content="L3: test-only.txt | memory_cleanup_sop",
                        ),
                    )
                )
        tools.append(None)
    return ScriptedResponses(tools, agent="ga", game_access="native")


def check(runtime_path, output, *, review=False):
    config = RuntimeConfig.load(runtime_path)
    assert config.agent == "ga"
    assert (
        sha256(config.native_archive.read_bytes()).hexdigest()
        == config.native_archive_sha256
    )
    design_path = (
        Path(__file__).resolve().parents[1]
        / "memorybenchmark/data/unified-flexibility/capulin-easy.json"
    )
    design = load_design(design_path)
    tasks = list(design["tasks"])[:2]
    scripted = fixture(design, tasks, review=review)
    output.mkdir(parents=True, exist_ok=False)
    run = output / "scripted"
    jail = RecoveryJail(
        config.distro,
        config.native_runtime,
        config.runtime_dependencies,
        recovery_root=output / "fixture-leases",
    )
    install()
    with ownership(run):
        initialize(
            run,
            config.native_archive,
            agent="ga",
            condition="retain",
            design_path=design_path,
            tasks=tasks,
            model_alias="gpt-6-luna",
            max_turns=3,
            final_turns=6 if review else 1,
            reasoning_effort="high",
            movement_mode="route",
            prompt_protocol=TASK_ONLY_PROMPT_PROTOCOL,
            transport_retries=0,
            transport_failure_limit=0,
        )
        pilot = execute(run, jail, scripted)
    baseline = memory_manifest(run / "baseline")
    assert "test-only.txt" not in baseline
    a, b = pilot["sessions"]
    assert a["input_memory"] == baseline
    assert "test-only.txt" in a["output_memory"] == b["input_memory"]
    assert len(scripted.requests) == (11 if review else 8)
    if review:
        assert "test-only.txt" not in scripted.requests[0]["instructions"]
        assert "test-only.txt" in scripted.requests[a["llm_calls"]]["instructions"]
        opening = scripted.requests[a["llm_calls"]]
        assert "retained_42" not in json.dumps(opening)
        marker = "[GenericAgent / workspace]"
        assert marker not in scripted.requests[0]["instructions"]
        assert marker in opening["instructions"]
        assert "../memory/test-only.txt" in opening["instructions"].split(marker, 1)[1]
        cue = "[GenericAgent / context check]"
        assert all(
            cue not in str(r["input"]) for r in scripted.requests[: a["llm_calls"]]
        )
        assert cue not in str(opening["input"])
        following = scripted.requests[a["llm_calls"] + 1]
        assert cue in str(following["input"]) and "retained_42" not in str(following)
        offset = 0
        for session, expected_final in ((a, 3), (b, 2)):
            assert session["initial_session"]["task_review_policy"] == POLICY
            assert (
                session["main_calls"] == 3 and session["final_calls"] == expected_final
            )
            assert not any(
                t["name"] == "start_long_term_update" for t in session["tools"]
            )
            for i in range(session["llm_calls"]):
                request = scripted.requests[offset + i]
                assert ("This is L0:" in json.dumps(request["input"])) == (
                    i >= session["main_calls"]
                )
                assert (
                    "[GenericAgent / start_long_term_update]" in request["instructions"]
                ) == (i >= session["main_calls"])
                assert "[GA/L1]" not in json.dumps(request)
            offset += session["llm_calls"]
        assert (
            b["output_memory"]["test-only.txt"]["sha256"]
            == sha256(b"retained_43").hexdigest()
        )
    for request in scripted.requests:
        assert (
            request["model"] == "gpt-6-luna"
            and request["reasoning"]["effort"] == "high"
        )
        assert FINAL_OPPORTUNITY not in json.dumps(
            request["input"], ensure_ascii=False
        ).replace("\\n", "\n")
    assert any(
        item.get("type") == "function_call_output"
        and "observed_retained_42" in item["output"]
        for item in scripted.requests[-3 if review else -2]["input"]
    )
    for session in (a, b):
        initial = session["initial_session"]
        assert session["infrastructure_ok"] and session["game_actions"] == 2
        assert (
            session["action_policy"] == "batch" and session["movement_mode"] == "route"
        )
        assert initial["native_tool_registry_unchanged"]
        assert initial["native_context_win"] == 272000
        assert initial["memory_reminders"] is False
        assert initial["agent_game_interface"] == "ga-code-run-client-1"
    audit = report(run, native_archive=config.native_archive)
    assert (
        audit["replay"]["native_archive_verified"]
        and audit["replay"]["memory_chains_verified"]
    )
    receipt = dict(
        agent=config.agent,
        archived_source=pilot["archive_sha256"],
        baseline_sha256=sha256(
            json.dumps(baseline, sort_keys=True).encode()
        ).hexdigest(),
        scripted_requests=scripted.calls,
        live_requests=0,
        tasks=len(tasks),
        context=initial["native_context_win"],
        game_actions=[a["game_actions"], b["game_actions"]],
        task_only=True,
        automatic_task_review=review,
        review_policy=POLICY if review else None,
        index_pointer_delivered=review,
        opening_recall_on_learned_index=review,
        filename_catalog=review,
        optional_first_return_decision=review,
        automatic_document_delivery=False,
        isolation=True,
        retained_file_read=True,
        native_registry=True,
        passed=True,
    )
    (output / "contract.json").write_text(
        json.dumps(receipt, indent=2), encoding="utf-8"
    )
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--review", action="store_true")
    args = parser.parse_args()
    print(json.dumps(check(args.runtime, args.output, review=args.review)))
