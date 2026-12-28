"""An index, intent, echoed argument, or unrelated result is not a memory read."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from memorybenchmark.experiments.campaign import trial_scope
from memorybenchmark.experiments.ga_recall import (
    digest,
    observe_session,
    observe_campaign,
)

FACT = "The paper feed needs a short delay before duplex printing."
NOTE = "printer.md"


def data(value):
    return json.dumps(value).encode()


def sample(
    received,
    *,
    tool="file_read",
    returned=FACT,
    opening="printer.md",
    link="x",
    args=NOTE,
):
    content = ("# Printer\n" + FACT).encode()
    mem = {NOTE: dict(size=len(content), sha256=digest(content))}
    s1 = dict(name="01", output_memory=mem, infrastructure_ok=True)
    s2 = dict(
        name="02",
        task_id="T2",
        session_id="unique",
        main_calls=4,
        llm_calls=6,
        input_memory=mem,
        infrastructure_ok=True,
    )
    files = {
        "pilot.json": data(dict(sessions=[s1, s2], baseline_memory={})),
        "sessions/01/memory-after/" + NOTE: content,
    }
    events = []
    call = dict(type="function_call", call_id="x", name=tool, arguments=args)
    for i in range(1, 7):
        if i == 5:
            events.append(dict(method="task_end"))
        events.append(dict(method="model"))
        if i in (2, 3):
            events.append(
                dict(
                    method="game",
                    params=dict(action=dict(type="process" if i == 2 else "submit")),
                )
            )
        stem = f"sessions/02/model/{i:03d}-"
        out = [call] if i == received - 1 else []
        msg = dict(type="response.completed", response=dict(output=out))
        files[stem + "response.json"] = data({"lines": ["data: " + json.dumps(msg)]})
        inputs = (
            [call, dict(type="function_call_output", call_id=link, output=returned)]
            if i >= received
            else []
        )
        files[stem + "request.json"] = data(dict(input=inputs, instructions=opening))
    files["sessions/02/audit.jsonl"] = b"\n".join(map(data, events))
    return files, s1, s2


class RecallTests(unittest.TestCase):
    def test_other_maps_wait_for_sealed_review_and_matching_timings(self):
        auth = dict(
            task_review_policy="variant",
            recall_trial=dict(
                map="demo", first_repeat=5, last=12, minimum_early_relevant=6
            ),
        )
        arm = dict(condition="retain", completed=12, id="job", archive_sha256="archive")
        pilot = dict(map="demo", phase="active", pair_id="a", arms=[arm])
        rows = [dict(map="other"), pilot]
        with TemporaryDirectory() as d:
            base = Path(d)
            self.assertEqual(trial_scope(rows, {}, base), rows)
            self.assertEqual(trial_scope(rows, auth, base), [pilot])
            pilot["phase"] = "sealed"
            self.assertEqual(trial_scope(rows, auth, base), [pilot])
            review = dict(
                job_id="job",
                archive_sha256="archive",
                policy="variant",
                relevant_documents={f"T{i}": "note" for i in range(5, 11)},
            )
            (base / "trial-accepted.json").write_bytes(data(review))
            records = {
                f"T{i}": dict(
                    task=f"T{i}",
                    reads=[
                        dict(
                            before_first_process=True,
                            during_play=True,
                            at_close=False,
                            document_sha256="note",
                        )
                    ]
                    * 3,
                )
                for i in range(5, 13)
            }

            def write():
                (base / "ga-recall.json").write_bytes(data(dict(pairs={"a": records})))

            write()
            self.assertEqual(trial_scope(rows, auth, base), rows)
            for field, value in (
                ("at_close", True),
                ("before_first_process", False),
                ("document_sha256", "unrelated"),
            ):
                with patch.dict(records["T5"]["reads"][0], {field: value}):
                    write()
                    self.assertEqual(trial_scope(rows, auth, base), [pilot])
            write()
            arm["archive_sha256"] = "another"
            self.assertEqual(trial_scope(rows, auth, base), [pilot])

    def observe(self, i, **opts):
        f, s1, s2 = sample(i, **opts)
        return observe_session(f.__getitem__, s1, s2, {})

    def test_timing_uses_receipt_and_last_real_action(self):
        for i, expected in [
            (2, (True, True, False)),
            (3, (True, False, False)),
            (4, (False, False, False)),
            (5, (False, False, True)),
        ]:
            with self.subTest(i=i):
                row = self.observe(i, tool="code_run")
                (r,) = row["reads"]
                self.assertEqual(
                    (r["during_play"], r["before_first_process"], r["at_close"]),
                    expected,
                )
                self.assertNotIn(FACT, json.dumps(row))

    def test_false_positives(self):
        for opts in (
            dict(returned=NOTE),
            dict(link="z"),
            dict(tool="file_patch"),
            dict(args=NOTE + FACT),
            dict(opening=FACT),
            dict(returned="file not found"),
        ):
            with self.subTest(opts=opts):
                self.assertFalse(self.observe(2, **opts)["reads"])

    def test_uncommitted_or_corrupt_history_is_not_counted(self):
        f, s1, s2 = sample(2)
        f["sessions/01/memory-after/" + NOTE] = b"wrong"
        with self.assertRaises(ValueError):
            observe_session(f.__getitem__, s1, s2, {})
        s2["input_memory"] = {}
        with self.assertRaises(ValueError):
            observe_session(f.__getitem__, s1, s2, {})

    def test_newly_sealed_sessions_can_be_recovered_without_worker_files(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "pair" / "retain"
            root.mkdir(parents=True)
            row = dict(
                pair_id="pair", map="demo", phase="sealed", arms=[dict(completed=2)]
            )
            (root / "job.json").write_bytes(
                data(
                    dict(
                        pair_id="pair",
                        map="demo",
                        agent="ga",
                        condition="retain",
                        tasks_per_condition=2,
                    )
                )
            )
            observe_campaign(base, base, [row])

            def state():
                return json.loads((base / "ga-recall.json").read_bytes())

            self.assertIn("pair", state()["errors"])
            with ZipFile(root / "evidence.zip", "x") as archive:
                for name, body in sample(2)[0].items():
                    archive.writestr("run/" + name, body)
            observe_campaign(base, base, [row])
            self.assertFalse(state()["errors"])
            self.assertTrue(
                state()["pairs"]["pair"]["T2"]["reads"][0]["before_first_process"]
            )
