"""Split one reviewed map's duplicate types, then check its entire route schedule."""

import argparse
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from itertools import product
import json

from memorybenchmark.prototypes import station_composition, unified_curriculum as rules
from memorybenchmark.prototypes.station_routes import shortest_route
from scripts.check_unified_curriculum import DATA, check_routes


def assignments(design):
    """Exactly one catalogue and one verify type from each old duplicate pair."""
    pairs = defaultdict(list)
    for name, table in design["private_station_capabilities"].items():
        pairs[table["catalogue"][0], table["verify"][0]].append(name)
    if not all(len(names) == 2 for names in pairs.values()):
        raise ValueError("Expected duplicate capability pairs in the original map")
    return [(key, sorted(names)) for key, names in sorted(pairs.items())]


def opportunities(design, kind, catalogue, verify, distance):
    """Count changes of optimal site, including downstream processing and delivery."""
    first, counts = {}, defaultdict(int)
    for task in design["tasks"].values():
        for i, stage in enumerate(task["stages"]):
            if stage["required_kind"] != kind:
                continue
            end = task["submit_at"] if i else task["stages"][1]["target"]
            start = stage["target"]
            ops = station_composition.requirements(stage)
            sites = {"catalogue": catalogue, "verify": verify}
            for j, op in enumerate(ops):
                # A later stage starts from a fixed survey, so its cost cancels.
                totals = {}
                for stop in sites[op]:
                    tail = distance(stop, end)
                    if j + 1 < len(ops):
                        tail = min(distance(stop, v) + distance(v, end) for v in verify)
                    totals[stop] = distance(start, stop) + tail
                best = min(totals.values())
                if op in first:
                    # Count only savings guaranteed for every tied first choice.
                    counts[op] += all(totals[x] > best for x in first[op])
                else:
                    first[op] = [x for x in totals if totals[x] == best]
                start = min(totals, key=lambda x: (totals[x], x))
    return sum(n > 0 for n in counts.values()), sum(counts.values())


def split(design):
    """Maximise atom coverage, then repeat opportunities. No agent results enter."""
    pairs = assignments(design)
    types = design["public"]["station_types"]

    @lru_cache(None)
    def distance(a, b):
        return shortest_route(design, a, b)[1]

    alternatives = []
    for i, ((kind, _), cat) in enumerate(pairs):
        j = next(j for j, (key, _) in enumerate(pairs) if key[1] == kind)
        ver = pairs[j][1]
        scores = [
            opportunities(
                design,
                kind,
                types[cat[a]]["stations"],
                types[ver[1 - b]]["stations"],
                distance,
            )
            for a, b in product(range(2), repeat=2)
        ]
        alternatives.append((i, j, scores))

    def score(bits):
        covered = changes = 0
        for i, j, values in alternatives:
            a, b = values[2 * bits[i] + bits[j]]
            covered += a
            changes += b
        return covered, changes

    bits = max(product(range(2), repeat=len(pairs)), key=score)
    tables = {}
    for bit, ((k, v), names) in zip(bits, pairs, strict=True):
        tables[names[bit]] = {"catalogue": [k], "verify": []}
        tables[names[1 - bit]] = {"catalogue": [], "verify": [v]}
    return {name: tables[name] for name in types}, score(bits)


def build(map_id):
    if not map_id.replace("-", "").isalnum():
        raise ValueError("Invalid map name")
    source = DATA / rules.FLEXIBILITY_DIRECTORY / f"{map_id}.json"
    raw = source.read_bytes()
    d = json.loads(raw)
    rules.validate(d)
    if d["design_id"] != f"{map_id}-unified-{rules.FLEXIBILITY_VERSION}":
        raise ValueError("Expected a reviewed flexibility map")
    d["private_station_capabilities"], coverage = split(d)
    d["assignment_protocol"] = rules.SINGLE_TYPE_PROTOCOL
    d["design_id"] = d["public"]["version"] = (
        f"{map_id}-unified-{rules.SINGLE_TYPE_VERSION}"
    )
    d["fixed_world"] = f"{map_id}-single-type-world-1"
    d["public"]["rules"][3] = rules.SINGLE_TYPE_RULE
    d["provenance"]["single_type_source_sha256"] = sha256(raw).hexdigest()
    return d, coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("map_id")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    design, coverage = build(args.map_id)
    path = DATA / rules.SINGLE_TYPE_DIRECTORY / f"{args.map_id}.json"
    body = (json.dumps(design, ensure_ascii=False, indent=2) + "\n").encode()
    if args.write:
        path.parent.mkdir(exist_ok=True)
        with path.open("xb") as stream:
            stream.write(body)
    if path.read_bytes() != body:
        raise ValueError("Map differs from the independently derived assignment")
    report = check_routes(path, args.map_id, flexibility=False)
    report.update(reference_atoms=coverage[0], reference_switches=coverage[1])
    print(json.dumps(report))


if __name__ == "__main__":
    main()
