"""Summarize the registered matrix from disjoint official v9 score reports."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean

from memorybenchmark.experiments.campaign import plan_study
from memorybenchmark.experiments.repository import PairRepository
from memorybenchmark.prototypes.single_type_scores import PRIMARY, PROTOCOL
from memorybenchmark.prototypes.unified_curriculum import SINGLE_TYPE_VERSION


PROJECT = Path(__file__).resolve().parents[1]
TIERS = ("easy", "normal", "hard", "lunatic")


def expected_runs(*, luna6_repeat=False, luna56_repeat=False):
    planned = {}
    if luna6_repeat and luna56_repeat:
        raise ValueError("Select only one repeat cohort")
    if luna6_repeat or luna56_repeat:
        label, repeat_model = (
            ("luna6", "gpt-6-luna") if luna6_repeat else ("luna56", "gpt-5.6-luna")
        )
        release_name = f"single-type-{label}-r2-release.json"
        policies = {"ga": f"authorized-single-{label}-ga-r2.json"}
    else:
        repeat_model = None
        release_name = "single-type-release.json"
        policies = {
            agent: f"authorized-main-single-{agent}-retain.json"
            for agent in ("hermes", "ga")
        }
    release = json.loads((PROJECT / "config" / release_name).read_bytes())
    for agent, policy in policies.items():
        path = PROJECT / "config" / policy
        body = path.read_bytes()
        if sha256(body).hexdigest() != release["authorizations"][agent]:
            raise ValueError("Authorization differs from the frozen study")
        auth = json.loads(body)
        if repeat_model and (
            auth["agent"] != "ga"
            or auth["models"] != [repeat_model]
            or auth["replicate_index"] != 2
        ):
            raise ValueError("Repeat authorization does not match the selected cohort")
        study, requests, _ = plan_study(PROJECT, auth)
        if study["scoring_protocol"] != PRIMARY or study["conditions"] != ["retain"]:
            raise ValueError("Study does not match the single-type scoring protocol")
        for (model, name), request in requests.items():
            spec = study["maps"][name]
            planned[agent, model, name] = dict(
                pair_id=PairRepository.pair_id(request["request_id"]),
                design_sha256=spec["design_sha256"],
                tasks=spec["tasks_per_condition"],
                context_tokens=study["context_tokens"][model],
                prompt_protocol=auth["prompt_protocol"],
                native_sha256=release["native"][agent],
                registry_sha256=release["registry_sha256"],
                executor_sha256=release["executor_sha256"],
                baseline_sha256=auth["baseline_sha256"],
            )
    return planned


def summarize(reports, *, luna6_repeat=False, luna56_repeat=False):
    """Refuse to silently change a model, map, weight or observation count."""
    expected = expected_runs(luna6_repeat=luna6_repeat, luna56_repeat=luna56_repeat)
    observations = {}
    identities = set()
    for report in reports:
        key = report["agent"], report["model"], report["map"]
        if key not in expected or key in observations:
            raise ValueError(f"Unexpected or duplicate observation {key}")
        meta = report["provenance"]
        if (
            report["protocol"] != PROTOCOL
            or report["primary"]["measure"] != PRIMARY
            or report["movement_mode"] != "route"
            or report["design"] != f"{key[2]}-unified-{SINGLE_TYPE_VERSION}"
            or any(meta.get(k) != v for k, v in expected[key].items())
        ):
            raise ValueError(f"Study identity or protocol mismatch for {key}")
        m = expected[key]["tasks"] // 3
        rows = report["primary"]["rows"]
        if (
            [row["task"] for row in rows] != [f"T{i}" for i in range(m + 1, 3 * m + 1)]
            or not all(0 <= row["score"] <= 100 for row in rows)
            or report["primary_score"] != fmean(row["score"] for row in rows)
        ):
            raise ValueError(f"Invalid commission denominator or score for {key}")
        if not meta.get("experiment_id") or meta["experiment_id"] in identities:
            raise ValueError("Missing or duplicate experiment identity")
        identities.add(meta["experiment_id"])
        observations[key] = report
    if missing := expected.keys() - observations.keys():
        raise ValueError(f"Incomplete study with {len(missing)} missing runs")
    groups = []
    for agent, model in sorted({(a, b) for a, b, _ in expected}):
        maps = {
            name: {
                "score": r["primary_score"],
                "diagnostics": r["normalized_scores"],
                "evaluability": r["evaluability"],
            }
            for (a, b, name), r in sorted(observations.items())
            if (a, b) == (agent, model)
        }
        difficulty = {
            tier: fmean(
                row["score"] for name, row in maps.items() if name.endswith("-" + tier)
            )
            for tier in TIERS
        }
        groups.append(
            dict(
                agent=agent,
                model=model,
                score=fmean(difficulty.values()),
                difficulty=difficulty,
                maps=maps,
            )
        )
    release = next(iter(expected.values()))
    return {
        "protocol": PROTOCOL,
        "measure": PRIMARY,
        "runs": len(observations),
        "executor_sha256": release["executor_sha256"],
        "registry_sha256": release["registry_sha256"],
        "groups": groups,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", nargs="+", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    repeats = parser.add_mutually_exclusive_group()
    repeats.add_argument(
        "--luna6-repeat",
        action="store_true",
        help="Require the separate GA v11 GPT-6 Luna repeat.",
    )
    repeats.add_argument(
        "--luna56-repeat",
        action="store_true",
        help="Require the separate GA v11 GPT-5.6 Luna repeat.",
    )
    args = parser.parse_args()
    result = summarize(
        (row for path in args.reports for row in json.loads(path.read_bytes())),
        luna6_repeat=args.luna6_repeat,
        luna56_repeat=args.luna56_repeat,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
