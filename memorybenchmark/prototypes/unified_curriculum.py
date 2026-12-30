"""One two-stage processing curriculum at four scales."""

from collections import Counter

from . import station_composition as composition


PROTOCOL = "unified-processing-curriculum-1"
FLEXIBILITY_VERSION = "1.2"
FLEXIBILITY_DIRECTORY = "unified-flexibility"
FLEXIBILITY_PROTOCOL = "same-type-station-flexibility-1"
SINGLE_TYPE_PROTOCOL = "one-type-per-operation-1"
SINGLE_TYPE_VERSION = "1.3"
SINGLE_TYPE_DIRECTORY = "unified-single-type"
SINGLE_TYPE_RULE = (
    "每项原子工序只有一种正确站型。每种站型有三座能力相同的处理站。所有站点可前往。"
)
MATERIAL_COUNTS = {"Easy": 4, "Normal": 8, "Hard": 12, "Lunatic": 16}


def single_type(design):
    return design.get("assignment_protocol") == SINGLE_TYPE_PROTOCOL


def validate(design):
    public, tasks = design["public"], design["tasks"]
    count = MATERIAL_COUNTS[public["difficulty"]]
    types = public["station_types"]
    fixture = design["private_station_capabilities"]
    flexibility = design.get("flexibility_protocol") == FLEXIBILITY_PROTOCOL
    unique = single_type(design)
    if design.get("assignment_protocol") and not unique:
        raise ValueError("Unknown station assignment protocol")
    if unique and (
        not flexibility
        or not design["design_id"].endswith("-unified-" + SINGLE_TYPE_VERSION)
        or public["version"] != design["design_id"]
        or SINGLE_TYPE_RULE not in public["rules"]
        or any(sum(map(len, table.values())) != 1 for table in fixture.values())
    ):
        raise ValueError(
            "Single-type maps require one operation per type and three replicas"
        )
    if not unique and design["design_id"].endswith("-unified-" + SINGLE_TYPE_VERSION):
        raise ValueError("A single-type map must declare its assignment protocol")
    copies = 3 if flexibility else 2
    if (
        not composition.enabled(design)
        or len(public["kinds"]) != count
        or list(tasks) != [f"T{i}" for i in range(1, 3 * count + 1)]
        or set(public["requirements"]) != set(composition.OUTPUTS)
        or set(fixture) != set(types)
        or len(types) != 2 * count
        or any(len(row["stations"]) != copies for row in types.values())
        or public.get("station_query_enabled") is not False
        or public.get("manual_survey_required") is not True
        or public.get("processing_feedback")
        not in (None, composition.OUTCOME_ONLY_FEEDBACK)
        or "processing_regions" in public
        or "capability_groups" in public
        or any("region_category" in node for node in public["locations"].values())
        or (flexibility and not composition.outcome_only(design))
    ):
        raise ValueError("Map differs from the unified processing curriculum")

    for operation in composition.OUTPUTS:
        supported = Counter()
        for table in fixture.values():
            if not unique and (
                len(table[operation]) != 1 or table["catalogue"] == table["verify"]
            ):
                raise ValueError(
                    "A station type must support distinct atomic operations"
                )
            supported.update(table[operation])
        if supported != Counter(dict.fromkeys(public["kinds"], 1 if unique else 2)):
            raise ValueError(
                "Incorrect number of legal station types per atomic operation"
            )

    planned = Counter()
    standalone = Counter()
    targets = {}
    for i, task in enumerate(tasks.values()):
        stages = task["stages"]
        if (
            len(stages) != 2
            or len({s["target"] for s in stages}) != 2
            or len({s["required_kind"] for s in stages}) != 2
        ):
            raise ValueError("A commission needs two independent survey stages")
        for stage in stages:
            material = stage["required_kind"]
            operations = tuple(composition.requirements(stage))
            if (len(operations) == 1) != (i < 2 * count):
                raise ValueError("Standalone rounds precede both combined rounds")
            if len(operations) == 2 and any(
                standalone[material, op] != 2 for op in operations
            ):
                raise ValueError("Combined stages require both earlier standalone uses")
            if len(operations) == 1:
                standalone[material, operations[0]] += 1
            key = (material, operations)
            if public["locations"][stage["target"]]["kind"] != "survey":
                raise ValueError("A task target must be a survey site")
            goal_sites = targets.setdefault(key, set())
            goal_sites.add(stage["target"])
            if not flexibility and len(goal_sites) != 1:
                raise ValueError(
                    "Each complete goal needs a planned exact re-encounter"
                )
            planned[key] += 1

    expected = {
        (kind, operations)
        for kind in public["kinds"]
        for operations in (("catalogue",), ("verify",), ("catalogue", "verify"))
    }
    if planned != Counter(dict.fromkeys(expected, 2)):
        raise ValueError("Each complete goal needs two scheduled uses")
    if flexibility and any(len(sites) != 2 for sites in targets.values()):
        raise ValueError("Each goal must be revisited at a second survey site")
    if not flexibility and any(
        len(
            {
                site
                for (material, _), sites in targets.items()
                if material == kind
                for site in sites
            }
        )
        != 3
        for kind in public["kinds"]
    ):
        raise ValueError(
            "Each material needs two uses of each goal at three survey sites"
        )
    return composition.validate_allocation(design)
