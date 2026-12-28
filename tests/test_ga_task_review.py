"""The review is a single GA-owned opportunity after settlement, never a game hint."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import sys
import tarfile
import tempfile

from memorybenchmark.ga_worker import FINAL_OPPORTUNITY, task_end_message
from scripts.build_ga_review import (
    build,
    modify_handler,
    POLICY,
    MIN_TURNS,
    UPSTREAM_SHA256,
)


def review_config():
    return json.loads(
        (
            Path(__file__).resolve().parents[1] / "config/ga-task-review.json"
        ).read_bytes()
    )


class TaskReviewTests(unittest.TestCase):
    def test_original_agent_receives_the_original_message(self):
        emit = Mock()
        handler = SimpleNamespace()
        self.assertEqual(task_end_message(handler, "done", False, emit), "done")
        self.assertEqual(
            task_end_message(handler, "done", True, emit),
            "done\n" + FINAL_OPPORTUNITY,
        )
        emit.assert_not_called()

    def test_boundary_only_passes_through_the_native_result(self):
        self.assertEqual(review_config()["policy"], POLICY)
        self.assertEqual(review_config()["base_archive_sha256"], UPSTREAM_SHA256)
        handler = SimpleNamespace(
            task_review_policy=POLICY,
            current_turn=MIN_TURNS,
            review_min_turns=MIN_TURNS,
            begin_task_review=Mock(return_value="native output"),
        )
        emit = Mock()
        self.assertEqual(review_config()["minimum_turns"], MIN_TURNS)
        self.assertEqual(
            task_end_message(handler, "done", False, emit), "done\nnative output"
        )
        handler.begin_task_review.assert_called_once_with()
        emit.assert_called_once_with(
            "ga_task_review",
            policy=POLICY,
            initiated=True,
            turn=MIN_TURNS,
            minimum=MIN_TURNS,
        )
        handler.begin_task_review.return_value = None
        self.assertEqual(task_end_message(handler, "done", False, emit), "done")

    def test_reject_unknown_source(self):
        with self.assertRaises(ValueError):
            modify_handler(b"class Unknown: pass")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "fork.tar.gz"
            with self.assertRaises(ValueError):
                build(__file__, out)
            self.assertFalse(out.exists())

    @unittest.skipUnless(
        os.getenv("GA_REVIEW_UPSTREAM"), "requires the pinned local GA archive"
    )
    def test_real_handler_and_unchanged_memory_tree(self):
        source = os.environ["GA_REVIEW_UPSTREAM"]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fork = root / "fork.tar.gz"
            receipt = build(source, fork)
            with self.assertRaises(FileExistsError):
                build(source, fork)
            self.assertEqual(receipt["policy"], POLICY)
            self.assertEqual(
                receipt["archive_sha256"], review_config()["native_archive_sha256"]
            )
            with tarfile.open(source) as old, tarfile.open(fork) as new:
                self.assertEqual(old.getnames(), new.getnames())
                changed = [
                    m.name
                    for m in old
                    if m.isfile()
                    and old.extractfile(m).read() != new.extractfile(m.name).read()
                ]
                self.assertEqual(changed, ["GenericAgent/ga.py"])
                for name in (
                    "ga.py",
                    "agent_loop.py",
                    "simphtml.py",
                    "assets/insight_fixed_structure.txt",
                    "assets/global_mem_insight_template.txt",
                    "memory/memory_management_sop.md",
                ):
                    target = root / name
                    target.parent.mkdir(exist_ok=True)
                    target.write_bytes(new.extractfile("GenericAgent/" + name).read())
            with patch.object(sys, "path", [d, *sys.path]), patch.dict(sys.modules):
                for name in ("ga", "agent_loop", "simphtml"):
                    sys.modules.pop(name, None)
                import ga
                from agent_loop import exhaust

                with tarfile.open(source) as origin:
                    upstream = {
                        "__file__": str(root / "ga.py"),
                        "__name__": "pinned_ga",
                    }
                    exec(
                        compile(
                            origin.extractfile("GenericAgent/ga.py").read(),
                            "ga.py",
                            "exec",
                        ),
                        upstream,
                    )

                def handler(turn, cls=ga.GenericAgentHandler):
                    instance = cls(SimpleNamespace())
                    instance.current_turn = turn
                    return instance

                self.assertIsNone(handler(0).begin_task_review())
                for turn in (1, 3, 8, 9):
                    short = handler(turn)
                    self.assertNotIn(
                        "This is L0:",
                        exhaust(short.do_start_long_term_update({}, None)).data,
                    )
                    self.assertEqual(short.review_system_suffix, "")
                    self.assertIsNotNone(short.begin_task_review())
                    self.assertEqual(short.current_turn, turn)
                    self.assertIsNone(short.begin_task_review())

                voluntary = handler(10)
                self.assertIn(
                    "This is L0:",
                    exhaust(voluntary.do_start_long_term_update({}, None)).data,
                )
                voluntary.current_turn = 40
                self.assertIsNone(voluntary.begin_task_review())

                with patch.dict(os.environ, GA_LANG="zh"):
                    index = root / "memory/global_mem_insight.txt"
                    index.write_text("L3: prn", encoding="utf8")
                    (root / "memory/file_access_stats.json").write_text("{}")
                    global_note = root / "memory/global_mem.txt"
                    global_note.write_bytes(b"# [Global Memory - L2]\n")
                    self.assertEqual(
                        ga.get_global_memory(), upstream["get_global_memory"]()
                    )
                    no_notes = handler(1)
                    ordinary = [
                        {"tool_name": "code_run", "args": {"script": "print(1)"}}
                    ]
                    self.assertEqual(no_notes._workspace_decision(1, ordinary, {}), "")
                    (root / "memory/printer.md").write_text(
                        "duplex option", encoding="utf8"
                    )
                    self.assertEqual(
                        ga.get_global_memory(opening=False),
                        upstream["get_global_memory"](),
                    )
                    # The catalog never needs to open the document or use a user request.
                    with patch.object(ga, "file_read", side_effect=AssertionError):
                        opening = ga.get_global_memory()
                    self.assertIn("../memory/printer.md", opening)
                    self.assertNotIn("duplex option", opening)
                    self.assertNotIn("file_access_stats", opening)
                    self.assertEqual(ga._workspace_catalog().count("../memory/"), 1)
                    global_note.write_bytes(
                        b"# [Global Memory - L2]\nPaper tray in office B."
                    )
                    self.assertIn("../memory/global_mem.txt", ga._workspace_catalog())
                    self.assertNotIn("office B", ga.get_global_memory())
                    reader = handler(1)
                    cue = reader._workspace_decision(1, ordinary, {})
                    self.assertIn("[GenericAgent / context check]", cue)
                    for word in (
                        "office B",
                        "duplex option",
                        "printer.md",
                        "测绘",
                        "工序",
                        "基站",
                        "委托",
                        "game_action",
                    ):
                        self.assertNotIn(word, cue)
                    self.assertEqual(reader._workspace_decision(2, ordinary, {}), "")
                    self.assertEqual(reader._workspace_decision(1, ordinary, {}), "")
                    for calls, exit_reason in (
                        ([{"tool_name": "file_read"}], {}),
                        (
                            [
                                {
                                    "tool_name": "code_run",
                                    "args": {"script": "open('../memory/printer.md')"},
                                }
                            ],
                            {},
                        ),
                        (ordinary, {"result": "EXITED"}),
                    ):
                        skip = handler(1)
                        self.assertEqual(
                            skip._workspace_decision(1, calls, exit_reason), ""
                        )
                        self.assertEqual(skip._workspace_decision(1, ordinary, {}), "")
                    finalizer = handler(1)
                    self.assertIsNotNone(finalizer.begin_task_review())
                    self.assertEqual(finalizer._workspace_decision(1, ordinary, {}), "")
                    self.assertNotIn(
                        "memory_management_sop.md", ga._workspace_catalog()
                    )
                    native = handler(10, upstream["GenericAgentHandler"])
                    outcome = exhaust(native.do_start_long_term_update({}, None))
                    self.assertIn("This is L0:", outcome.data)
                    # Only the interactive handoff differs for internal review.
                    native_rules, _, handoff = outcome.next_prompt.rpartition("\n")
                    self.assertIn("报告原任务结果", handoff)
                    expected = outcome.data + "\n" + native_rules
                    voluntary = handler(10)
                    original = exhaust(voluntary.do_start_long_term_update({}, None))
                    self.assertEqual(original.next_prompt, outcome.next_prompt)
                    self.assertEqual(original.data, outcome.data)
                    self.assertIsNone(voluntary.begin_task_review())
                    self.assertEqual(voluntary.review_system_suffix, "")
                    before = {
                        p.name: p.read_bytes() for p in (root / "memory").iterdir()
                    }
                    for message in (
                        "The build completed.",
                        "Printer unavailable.",
                        "Done.",
                    ):
                        worker = handler(MIN_TURNS)
                        self.assertEqual(worker.review_system_suffix, "")
                        terminal, info, instructions = task_end_message(
                            worker, message, False, Mock()
                        ).split("\n", 2)
                        self.assertEqual(
                            worker.review_system_suffix,
                            "\n[GenericAgent / start_long_term_update] 当前为内部维护阶段，整理已启动。"
                            "本工作区的记忆供多个独立会话共用。只有记忆目录持久化，L4 历史归档未开启。"
                            "请按 L0 第一节评估本次会话相对于已有记忆的信息差，按第二节执行必要的变更。"
                            "无需再答复原请求。完成时简报变更，若无须更新则返回 SKIP 并简述原因。",
                        )
                        self.assertEqual(terminal, message)
                        self.assertEqual(instructions, expected)
                        self.assertEqual(
                            json.loads(info),
                            dict(
                                event="session_end",
                                mode="start_long_term_update",
                                persistent_paths=["../memory/"],
                                conversation_retained=False,
                                working_memory_retained=False,
                                L4_archive_enabled=False,
                                user_response_pending=False,
                                reply_persisted=False,
                                L1_max_growth_per_patch_chars=upstream["L1_GROWTH"],
                                L1_max_chars=upstream["L1_LIMIT"],
                            ),
                        )
                        self.assertIsNone(worker.begin_task_review())
                        worker.current_turn = 1
                        worker.max_turns = 6
                        exhaust(
                            worker.do_no_tool(
                                {}, SimpleNamespace(content="Done.", thinking="")
                            )
                        )
                        self.assertEqual(worker._done_hooks, [])
                    self.assertEqual(
                        before,
                        {p.name: p.read_bytes() for p in (root / "memory").iterdir()},
                    )
                    # A requested but rejected patch must not turn into a
                    # host-generated index entry or a silent retry.
                    too_long = "x" * (upstream["L1_GROWTH"] + 1)
                    result = ga.file_patch(index, "L3:", "L3:" + too_long)
                    self.assertEqual(result["status"], "error")
                    self.assertEqual(index.read_bytes(), before[index.name])
                with patch.object(ga.os.path, "exists", return_value=False):
                    with self.assertRaisesRegex(RuntimeError, "SOP"):
                        handler(MIN_TURNS).begin_task_review()
