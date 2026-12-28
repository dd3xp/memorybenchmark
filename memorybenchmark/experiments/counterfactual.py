"""Matched first processing decisions in two sealed, disjoint rule worlds."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ..prototypes.station_composition import requirements
from ..watch import atomic_json
from .calibration import fraction


def decisions(design, rows):
    """Enumerate the schedule, including slots that the agent never reached."""
    visits = Counter()
    tables = design["private_station_capabilities"]
    for (task_id, task), row in zip(design["tasks"].items(), rows, strict=True):
        if row["task_id"] != task_id or row["condition"] != "retain":
            raise ValueError("Expected the original ordered retained audit")
        planned = [
            (i, stage["required_kind"], op)
            for i, stage in enumerate(task["stages"])
            for op in requirements(stage)
        ]
        for position, (key, actual) in enumerate(
            zip(planned, row["processing_operations"], strict=True)
        ):
            if key != (actual["stage_index"], actual["material"], actual["operation"]):
                raise ValueError("Audit does not match the planned operation")
            i, material, operation = key
            visits[material, operation] += 1
            allowed = {t for t, rules in tables.items() if material in rules[operation]}
            attempts = actual["attempt_evidence"]
            if len(attempts) != actual["process_attempts"]:
                raise ValueError("Missing attempt evidence")
            attempt = attempts[0] if attempts else None
            choice = attempt["station_type"] if attempt else None
            if (attempt and choice not in tables) or (
                (choice in allowed) is not actual["first_processing_correct"]
            ):
                raise ValueError("First decision conflicts with the sealed rule table")
            matched = attempt and attempt["prior_task_feedback"]
            if visits[material, operation] > 1:
                yield (
                    (
                        task_id,
                        i,
                        position,
                        material,
                        operation,
                        visits[material, operation],
                    ),
                    allowed,
                    {
                        "choice": choice,
                        "correct": choice in allowed,
                        "prior_rule_success": actual["prior_matching_feedback"],
                        "prior_chosen_type_success": bool(
                            matched and matched["result"] == "processed"
                        ),
                    },
                )


def summarize(rows):
    def score(field):
        return fraction(sum(row[field]["correct"] for row in rows), len(rows))

    return {
        "a": score("a"),
        "b": score("b"),
        "both_correct": fraction(
            sum(r["a"]["correct"] and r["b"]["correct"] for r in rows), len(rows)
        ),
        "b_choice_classes": dict(Counter(row["b_choice_class"] for row in rows)),
        "b_reused_verified_type": sum(
            r["b"]["prior_chosen_type_success"] for r in rows
        ),
        "materials": len({r["material"] for r in rows}),
        "distinct_operations": len({(r["material"], r["operation"]) for r in rows}),
    }


def compare(a, b):
    paired = []
    for (key, valid_a, left), (other, valid_b, right) in zip(a, b, strict=True):
        if key != other or valid_a & valid_b:
            raise ValueError("Require matched opportunities with disjoint answers")
        task, stage, position, material, operation, visit = key
        category = "unreached"
        if right["choice"] is not None:
            category = (
                "b"
                if right["correct"]
                else "a" if right["choice"] in valid_a else "neither"
            )
        paired.append(
            {
                "task": task,
                "stage": stage + 1,
                "first_in_commission": position == 0,
                "material": material,
                "operation": operation,
                "visit": visit,
                "a": left,
                "b": right,
                "b_choice_class": category,
            }
        )
    first = [r for r in paired if r["first_in_commission"]]
    if (len(first), len(paired)) != (8, 24):
        raise ValueError("Expected both complete 12-commission Capulin audits")
    return {
        "schema": "capulin-retained-counterfactual-1",
        "first_in_commission": summarize(first),
        "all_repeats": summarize(paired),
        "both_previously_successful_first_in_commission": summarize(
            [
                r
                for r in first
                if r["a"]["prior_rule_success"] and r["b"]["prior_rule_success"]
            ]
        ),
        "decisions": paired,
    }


def publish_comparison(project, repository, reference, sealed, destination):
    """Read only the final audit summaries and the two registered fixtures."""
    if destination.exists():
        return
    if len(sealed) != 1 or sealed[0]["phase"] != "sealed":
        return
    b = sealed[0]
    if b["pair_id"] == reference["pair_id"] or len(b["arms"]) != 1:
        raise ValueError("Expected a separate retained B run")
    records = []
    metadata = []
    for pair_id, archive_hash in [
        (reference["pair_id"], reference["archive_sha256"]),
        (b["pair_id"], b["arms"][0]["archive_sha256"]),
    ]:
        root = repository.pair_directory(pair_id) / "retain"
        job = json.loads((root / "job.json").read_bytes())
        archive = json.loads((root / "result.json").read_bytes())["archive"]
        body = (
            Path(project) / "memorybenchmark/data" / job["design_file"]
        ).read_bytes()
        if (
            job["pair_id"] != pair_id
            or job["condition"] != "retain"
            or archive["contents_verified"] is not True
            or archive["sha256"] != archive_hash
        ):
            raise ValueError("Counterfactual archive identity mismatch")
        metadata.append(
            {
                "pair_id": pair_id,
                "archive_sha256": archive_hash,
                "design_sha256": sha256(body).hexdigest(),
            }
        )
        rows = json.loads((root / "audit-result.json").read_bytes())["rows"]
        records.append(decisions(json.loads(body), rows))
    if metadata[0]["design_sha256"] != reference["design_sha256"]:
        raise ValueError("Reference world has changed")
    atomic_json(destination, {"worlds": metadata, **compare(*records)})
