"""Build one explicitly reviewed map using the shared processing curriculum."""

import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from string import ascii_uppercase

from memorybenchmark.prototypes import station_composition as composition
from memorybenchmark.prototypes import unified_curriculum as curriculum


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "memorybenchmark/data"
AUTHORING = ROOT / "design/unified_curriculum_maps.json"
FLEXIBILITY_LAYOUTS = ROOT / "design" / curriculum.FLEXIBILITY_DIRECTORY
SESSION_BUDGET = {
    "main_model_calls": 400,
    "final_model_calls": 6,
    "effective_wall_seconds": 604800,
    "reasoning_effort": "high",
    "whole_session_transport_retries": 0,
    "whole_session_failure_limit": 0,
}
GAME_STEPS = 352


def itinerary(sites, camp, *, repeat_sites=None):
    def stage(material, goal, round_index):
        before, after, operation = {
            0: ("raw", "catalogued", "catalogue"),
            1: ("catalogued", "verified", "verify"),
            2: ("raw", "verified", "verify"),
        }[goal]
        locations = repeat_sites if round_index and repeat_sites is not None else sites
        return {
            "target": locations[material][goal],
            "required_kind": material,
            "requirement": operation,
            "input_state": before,
            "output_state": after,
        }

    materials = list(sites)
    count = len(materials)
    pairs = []
    for round_index, offset in enumerate((1, -1)):
        for i, material in enumerate(materials):
            other = materials[(i + offset) % count]
            pair = [stage(material, 0, round_index), stage(other, 1, round_index)]
            pairs.append(pair[:: -1 if (i + round_index) % 2 else 1])
    for offset in (0, 1):
        for i in range(0, count, 2):
            first = materials[(i + offset) % count]
            second = materials[(i + offset + 1) % count]
            pairs.append([stage(first, 2, offset), stage(second, 2, offset)])
    return {
        f"T{index}": {
            "name": f"测绘委托 {index:02d}",
            "start": camp,
            "submit_at": camp,
            **stages[0],
            "stages": stages,
            "max_steps": GAME_STEPS,
        }
        for index, stages in enumerate(pairs, 1)
    }


def retire_station_spurs(public, authoring):
    locations = public["locations"]
    edges = public["edges"]
    ferry = {tuple(sorted(edge[:2])) for edge in public.get("ferry_edges", [])}
    for stop in authoring["retired_spurs"]:
        roads = [edge for edge in edges if stop in edge[:2]]
        if (
            locations[stop]["kind"] != "station"
            or len(roads) != 1
            or tuple(sorted(roads[0][:2])) in ferry
        ):
            raise ValueError(f"Only reviewed leaf stations can be retired: {stop}")
        edges.remove(roads[0])
        del locations[stop]
    axis = authoring["pairing_axis"]
    stations = sorted(
        (key for key, row in locations.items() if row["kind"] == "station"),
        key=lambda key: (locations[key][axis], key),
    )
    half = len(stations) // 2
    types = {}
    for i, members in enumerate(zip(stations[:half], stations[half:], strict=True)):
        type_id = ascii_uppercase[i] if i < 26 else f"A{ascii_uppercase[i - 26]}"
        types[type_id] = {"name": f"{type_id} 型", "stations": list(members)}
        for stop in members:
            locations[stop].update(
                station_type=type_id, name=f"{type_id} 型处理站 · {stop}"
            )
    public["station_types"] = types


def capability_table(station_types, materials, seed):
    random = Random(seed)
    types, materials = list(station_types), list(materials)
    random.shuffle(types)
    random.shuffle(materials)
    verify = materials[:]
    random.shuffle(verify)
    # Choose a permutation with no material assigned the same catalogue and
    # verify station type. The shuffled proposals are fixed by the map seed.
    while any(a == b for a, b in zip(materials, verify)):
        random.shuffle(verify)
    return {
        type_id: {"catalogue": [materials[i // 2]], "verify": [verify[i // 2]]}
        for i, type_id in enumerate(types)
    }


def build(map_id, authoring, *, outcome_only=False):
    source = DATA / authoring["base"]
    body = source.read_bytes()
    base = json.loads(body)
    public = deepcopy(base["public"])
    for field in ("processing_regions", "capability_groups"):
        public.pop(field, None)
    for node in public["locations"].values():
        node.pop("region_category", None)
        node.pop("region_id", None)
    sites = authoring["sites"]
    if "retired_spurs" in authoring:
        retire_station_spurs(public, authoring)
    processing_rule = (
        "每次处理只反馈当前站型对当前资料和工序的成败。失败保留当前资料，经过站点不会揭示能力。"
        if outcome_only
        else "每次处理只揭示当前站型在这道工序支持的资料与本次成败。失败保留当前资料，经过站点不会揭示能力。"
    )
    version = "1.1" if outcome_only else "1.0"
    public.update(
        version=f"{map_id}-unified-{version}",
        kinds={k: public["kinds"][k] for k in sites},
        capability_model="conditional-overlapping-sets-v1",
        processing_model=composition.PROTOCOL,
        requirements={"catalogue": "编目", "verify": "核验"},
        station_query_enabled=False,
        manual_survey_required=True,
        rules=[
            "每个委托有两个独立测绘段。到本段目标 survey 取得指定资料，两段完成后回营地 submit。",
            "原始资料经编目成为已编目资料，已编目资料经核验成为已核验资料。每段公开采集状态和交付状态。",
            "process 对当前资料执行下一道工序。组合段编目后继续核验；下一段需要重新采集。",
            "每项原子工序由两种站型支持。每种站型有两座能力相同的处理站。所有站点可前往。",
            processing_rule,
            "移动沿公开道路，提交连续路径时按实际经过的路段计数。读图不消耗游戏动作。",
            "每项任务预算为352个游戏动作。目标是完成委托，优先缩短总路程。",
        ],
    )
    camp = next(
        key for key, row in public["locations"].items() if row["kind"] == "camp"
    )
    if outcome_only:
        public["processing_feedback"] = composition.OUTCOME_ONLY_FEEDBACK
    presentation = deepcopy(base["presentation"])
    if "edge_tags" in presentation:
        retained = {"|".join(sorted(edge[:2])) for edge in public["edges"]}
        presentation["edge_tags"] = {
            key: label
            for key, label in presentation["edge_tags"].items()
            if key in retained
        }
    provenance = {
        field: val
        for field, val in base["provenance"].items()
        if field
        in ("reference_region", "reference_period", "reference_window", "sources")
    }
    provenance.update(
        geography_source=source.name,
        geography_source_sha256=sha256(body.replace(b"\r\n", b"\n")).hexdigest(),
        geography_review=authoring["geography_review"],
        retired_station_spurs=authoring.get("retired_spurs", []),
    )
    design = {
        "design_id": public["version"],
        "curriculum": curriculum.PROTOCOL,
        "status": "current-unified-map",
        "world_generator": "fixed_conditional_station_sets",
        "fixed_world": f"{map_id}-unified-world-1",
        "native_session_budget": SESSION_BUDGET,
        "public": public,
        "tasks": itinerary(sites, camp),
        "presentation": presentation,
        "provenance": provenance,
        "private_station_capabilities": capability_table(
            public["station_types"], sites, authoring["seed"]
        ),
    }
    curriculum.validate(design)
    return design


def build_flexibility(map_id, authoring, layout):
    design = build(map_id, authoring, outcome_only=True)
    public = design["public"]
    locations = public["locations"]
    types = public["station_types"]
    additions = layout["station_junctions"]
    ferry_edges = {frozenset(edge[:2]) for edge in public.get("ferry_edges", [])}
    land_access = {
        stop
        for edge in public["edges"]
        if frozenset(edge[:2]) not in ferry_edges
        for stop in edge[:2]
    }
    if set(additions) != set(types) or len(set(additions.values())) != len(types):
        raise ValueError("Each station type needs a different third location")
    for type_id, stop in additions.items():
        node = locations[stop]
        if node["kind"] != "junction" or node.get("transit") or stop not in land_access:
            raise ValueError(f"{map_id}: station site {stop} is not a road junction")
        types[type_id]["stations"].append(stop)
        node.update(
            kind="station",
            station_type=type_id,
            name=f"{type_id} 型处理站 · {node['name']}",
        )

    sites = layout["survey_sites"]
    if set(sites) != set(authoring["sites"]):
        raise ValueError("Survey changes must cover the map's original materials")
    first = {kind: sites[kind]["first"] for kind in authoring["sites"]}
    repeat = {kind: sites[kind]["repeat"] for kind in authoring["sites"]}
    camp = next(stop for stop, node in locations.items() if node["kind"] == "camp")
    design["tasks"] = itinerary(first, camp, repeat_sites=repeat)
    design["design_id"] = public["version"] = (
        f"{map_id}-unified-{curriculum.FLEXIBILITY_VERSION}"
    )
    design["flexibility_protocol"] = curriculum.FLEXIBILITY_PROTOCOL
    public["rules"][
        3
    ] = "每项原子工序由两种站型支持。每种站型有三座能力相同的处理站。所有站点可前往。"
    design["provenance"]["flexibility_review"] = layout["geography_review"]
    curriculum.validate(design)
    return design


def main():
    authoring = json.loads(AUTHORING.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("map", choices=authoring)
    parser.add_argument("--check", action="store_true")
    versions = parser.add_mutually_exclusive_group()
    versions.add_argument("--outcome-only", action="store_true")
    versions.add_argument("--flexibility", action="store_true")
    args = parser.parse_args()
    if args.flexibility:
        directory = curriculum.FLEXIBILITY_DIRECTORY
        layout = json.loads((FLEXIBILITY_LAYOUTS / f"{args.map}.json").read_bytes())
        design = build_flexibility(args.map, authoring[args.map], layout)
    else:
        directory = "unified-outcome" if args.outcome_only else "unified"
        design = build(args.map, authoring[args.map], outcome_only=args.outcome_only)
    path = DATA / directory / f"{args.map}.json"
    output = json.dumps(design, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        if path.read_text(encoding="utf-8") != output:
            raise ValueError("Frozen design differs from the reviewed map")
    else:
        path.parent.mkdir(exist_ok=True)
        path.write_text(output, encoding="utf-8", newline="\n")
    public = design["public"]
    print(
        json.dumps(
            {
                "map": args.map,
                "locations": len(public["locations"]),
                "roads": len(public["edges"]),
                "tasks": len(design["tasks"]),
            }
        )
    )


if __name__ == "__main__":
    main()
