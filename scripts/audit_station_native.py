"""Replay native pilot evidence and verify memory/source chains without a model."""
from __future__ import annotations

from memorybenchmark.event_store import read_events
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from memorybenchmark.ga_runtime import memory_manifest
from memorybenchmark.prototypes.station_capability import StationGame
from scripts.check_station_capability import trace_graph
from memorybenchmark.support_integrity import verify_executed_support


def read(path):
    return path.read_text(encoding="utf-8-sig")


def audit(root, *, allow_partial=False, source_commit=None, source_newlines="raw", native_archive=None,
          support_newlines="raw"):
    root=Path(root)
    pilot=json.loads(read(root/"pilot.json"));design=json.loads(read(root/"design.json"))
    independent=pilot.get("experiment_mode")=="independent"
    if independent:
        condition=pilot["memory_condition"]
        assert condition in ("retain","clear")
        assert all(r["condition"]==condition for r in pilot["sessions"])
        for name,digest in pilot["implementation_sha256"].items():
            assert sha256(Path(name).read_bytes()).hexdigest()==digest,"Independent run source changed"
        assert memory_manifest(root/"baseline")==pilot["baseline_memory"]
    if not allow_partial and pilot["status"]!="completed":
        raise ValueError("Pilot is incomplete; partial auditing must be explicit")
    archive_verified=None
    if native_archive:
        archive_verified=sha256(Path(native_archive).read_bytes()).hexdigest()==pilot["archive_sha256"]
        assert archive_verified,"Native archive differs from declared source"
    game=StationGame(pilot["world"],design)
    baseline=memory_manifest(root/"baseline");main_memory=baseline
    checked_events=checked_current_events=0;rows=[];session_ids=[];support_receipts=[]
    for recorded in pilot["sessions"]:
        folder=root/"sessions"/recorded["name"]
        summary=json.loads(read(folder/"summary.json"))
        if not summary["infrastructure_ok"]:
            continue
        if independent or recorded["condition"]!="clear":
            checkpoint=deepcopy(game)
        before=baseline if recorded["condition"]=="clear" else main_memory
        assert json.loads(read(folder/"memory-before.json"))==before
        assert summary["input_memory"]==before
        assert memory_manifest(folder/"memory-after")==summary["output_memory"]
        assert read_events(folder/"prior-events.json")==checkpoint.events
        current=deepcopy(checkpoint);current.start_task(recorded["task_id"])
        events=read_events(folder / "events.jsonl")
        current_events=[e for e in events if e["task_run_id"]==current.task_run_id]
        assert current_events[0]==current.events[-1]
        for event in current_events[1:]:
            if event["kind"]=="action":current.step(event["action"])
            elif event["kind"]=="runner_terminated":current.finish_incomplete(event["delivered"]["feedback"]["reason"])
            else:raise AssertionError("Unexpected authoritative event kind")
            assert current.events[-1]==event
        assert current.done and current.events==events
        assert trace_graph(current)==json.loads(read(folder/"graph.json"))
        assert (current.state.success,current.steps,current.distance)==(summary["success"],summary["game_actions"],summary["distance"])
        requests=list((folder/"model").glob("*-request.json"));responses=list((folder/"model").glob("*-response.json"))
        assert len(requests)==len(responses)==summary["llm_calls"]
        if "reasoning_effort" in pilot:
            assert summary.get("reasoning_effort")==pilot["reasoning_effort"], "Session reasoning effort differs"
            # The frozen setting is the upstream agent configuration, not a
            # promise that every native auxiliary request uses the same effort.
            # Actual request/provider fields remain available in usage reports.
        assert summary["main_calls"]<=pilot["max_turns"] and summary["final_calls"]<=pilot["final_turns"]
        initial=summary["initial_session"]
        support_receipts.append(initial.get("executed_support_sha256", {}))
        assert initial["initial_history_size"]==initial["initial_backend_history_size"]==0
        assert initial["working"]=={} and all(v for k,v in initial["isolation"].items() if k!="pid")
        if pilot.get("agent") == "ga" and pilot.get("movement_mode") == "route":
            from memorybenchmark.model_context import context_configuration
            from memorybenchmark.prototypes.station_pilot import TASK_ONLY_PROMPT_PROTOCOL
            context = context_configuration(pilot["model_alias"])
            assert initial["native_context_configuration"] == context
            assert initial["native_context_win"] == context["model_context_length"]
            assert initial["native_tool_registry_unchanged"]
            assert initial["agent_game_interface"] == "ga-code-run-client-1"
            assert initial["memory_reminders"] == (pilot["prompt_protocol"] != TASK_ONLY_PROMPT_PROTOCOL)
            assert initial["action_policy"] == summary["action_policy"] == "batch"
            assert initial["executed_support_sha256"]["model-gateways.json"] == context["registry_sha256"]
        if pilot.get("action_policy") == "single":
            from scripts.check_ga_single_action import check_boundaries
            boundary = check_boundaries(folder)
            assert summary["action_policy"] == "single"
            if pilot.get("agent", "ga") == "ga":
                assert initial["native_tool_registry_unchanged"]
            elif pilot.get("game_access") == "native":
                assert initial["action_policy"] == "single"
                assert initial["native_mcp_game_tools"] == ["mcp__cartography__game_action"]
            assert boundary["rejected_extra_actions"] == summary["action_policy_rejections"]
        session_ids.append(summary["session_id"])
        checked_events+=len(events);checked_current_events+=len(current_events)
        rows.append({"name":recorded["name"],"success":current.state.success,"events":len(current_events),"calls":summary["llm_calls"]})
        if independent or recorded["condition"]!="clear":game=current
        if recorded["condition"]!="clear":main_memory=summary["output_memory"]
    assert len(set(session_ids))==len(session_ids)
    if pilot["status"]=="completed":
        expected=len(pilot["tasks"]) if independent else 2*len(pilot["tasks"])-(0 if pilot.get("clear_first_task",False) else 1)
        assert len(rows)==expected
        if independent:
            assert [r["name"] for r in rows]==[f"{i+1:02d}-{t}-{condition}" for i,t in enumerate(pilot["tasks"])]
    verified_sources={}
    verified_support={}
    support_provenance={}
    support_names={"ga_worker.py", "agent_bridge.py", "game_client.py", "native_game_io.py", "game_mcp_stdio.py"}
    if pilot.get("agent", "ga")=="hermes":
        support_names.add("hermes_worker.py")
    elif pilot.get("movement_mode") == "route":
        support_names.update(("model_context.py", "response_stream.py"))
    frozen_root=root/"provenance"/"frozen-source"
    if source_commit or frozen_root.exists():
        for name,digest in pilot["implementation_sha256"].items():
            normalized=name.replace("\\","/")
            candidates=[marker+normalized.rsplit('/'+marker,1)[1] for marker in ('memorybenchmark/','design/','scripts/') if '/'+marker in normalized]
            if len(candidates)!=1:raise ValueError("Ambiguous frozen source path")
            relative=candidates[0]
            if source_commit:
                content=subprocess.run(['git','show',f'{source_commit}:{relative}'],check=True,capture_output=True).stdout
                if source_newlines=="crlf":content=content.replace(b'\r\n',b'\n').replace(b'\n',b'\r\n')
                assert sha256(content).hexdigest()==digest,(relative,"frozen source differs from declared commit")
            frozen=frozen_root/relative
            if frozen_root.exists():
                assert frozen.is_file(),(relative,"missing frozen source")
                assert sha256(frozen.read_bytes()).hexdigest()==digest,(relative,"frozen source checksum mismatch")
            support=root/"support"/Path(relative).name
            if relative.startswith("memorybenchmark/") and relative.count("/")==1 and Path(relative).name in support_names and (root/"support").exists():
                assert support.is_file(),(relative,"missing executed worker support")
                provenance=verify_executed_support(Path(name).read_bytes(), support.read_bytes(),
                    [receipt.get(support.name) for receipt in support_receipts], newline_policy=support_newlines)
                verified_support[support.name]=provenance["executed_sha256"]
                support_provenance[support.name]=provenance
            verified_sources[relative]=digest
    return {"kind":"native_station_replay_and_memory_chain_audit","pilot_completed":pilot["status"]=="completed",
            "experiment_mode":"independent" if independent else "paired",
            "sessions":len(rows),"cumulative_event_records_replayed":checked_events,
            "current_session_event_records_replayed":checked_current_events,"canonical_tasks":game._runs,
            "memory_chains_verified":True,"fresh_sessions_and_isolation_verified":True,
            "source_commit":source_commit,"source_newlines":source_newlines,"source_files_verified":verified_sources,
            "support_files_verified":verified_support,
            "support_newlines":support_newlines,"support_file_provenance":support_provenance,
            "native_archive_verified":archive_verified,"rows":rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--allow-partial',action='store_true');parser.add_argument('--source-commit')
    parser.add_argument('--source-newlines',choices=('raw','crlf'),default='raw',help='explicit Git checkout newline conversion for frozen Windows files')
    parser.add_argument('--native-archive',type=Path)
    args=parser.parse_args();result=audit(args.run,allow_partial=args.allow_partial,source_commit=args.source_commit,source_newlines=args.source_newlines,native_archive=args.native_archive)
    with args.output.open('x',encoding='utf-8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k not in ('rows','source_files_verified')}))


if __name__=='__main__':main()
