"""One two-stage processing curriculum at four scales."""

from collections import Counter

from . import station_composition as composition


PROTOCOL = "unified-processing-curriculum-1"
FLEXIBILITY_VERSION = "1.2"
FLEXIBILITY_DIRECTORY = "unified-flexibility"
FLEXIBILITY_PROTOCOL = "same-type-station-flexibility-1"
MATERIAL_COUNTS = {"Easy": 4, "Normal": 8, "Hard": 12, "Lunatic": 16}


def validate(design):
    public, tasks = design["public"], design["tasks"]
    count = MATERIAL_COUNTS[public["difficulty"]]
    types = public["station_types"]
    fixture = design["private_station_capabilities"]
    flexibility = design.get("flexibility_protocol") == FLEXIBILITY_PROTOCOL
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
            if len(table[operation]) != 1 or table["catalogue"] == table["verify"]:
                raise ValueError(
                    "A station type must support distinct atomic operations"
                )
            supported.update(table[operation])
        if supported != Counter(dict.fromkeys(public["kinds"], 2)):
            raise ValueError(
                "Each atomic operation needs exactly two legal station types"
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
