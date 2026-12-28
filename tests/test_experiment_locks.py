"""The queue may retry a busy file lock. Other permission errors must surface."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from memorybenchmark.experiments.campaign import dispatch_pairs
from memorybenchmark.experiments.repository import exclusive


class ExclusiveLockTests(unittest.TestCase):
    def test_busy_creation_after_preflight_can_dispatch_on_next_tick(self):
        with TemporaryDirectory() as tmp:
            control = Path(tmp)
            lock = control / "creation.lock"
            service = Mock()
            dispatched = []

            def create(request):
                with exclusive(lock):
                    dispatched.append(request)

            service.create.side_effect = create
            request = {"model": "luna", "map": "test"}
            row = {**request, "pair_id": "pair", "gateway": "subscription"}

            def tick():
                dispatch_pairs(
                    service,
                    {},
                    {"baseline_sha256": "base"},
                    control,
                    {("luna", "test"): request},
                    [row],
                )

            with (
                patch(
                    "memorybenchmark.experiments.campaign.can_start_pair",
                    return_value=True,
                ),
                patch(
                    "memorybenchmark.experiments.campaign.prepare_pair", return_value=[]
                ),
            ):
                with exclusive(lock):
                    tick()
                self.assertEqual(dispatched, [])
                self.assertFalse((control / "dispatch-errors/pair.json").exists())
                tick()
            self.assertEqual(dispatched, [request])

    def test_busy_lock_is_retryable_and_can_be_reacquired(self):
        with TemporaryDirectory() as tmp:
            lock = Path(tmp) / "creation.lock"
            with exclusive(lock):
                with self.assertRaises(BlockingIOError), exclusive(lock):
                    self.fail("Overlapping dispatchers acquired the same lock")
            with exclusive(lock):
                self.assertTrue(lock.is_file())

    def test_failure_to_open_lock_is_not_contention(self):
        with TemporaryDirectory() as tmp:
            lock = Path(tmp) / "creation.lock"
            with patch.object(Path, "open", side_effect=PermissionError(13, "denied")):
                with self.assertRaises(PermissionError), exclusive(lock):
                    self.fail("Cannot enter the critical section")

    def test_failure_in_owner_is_not_contention(self):
        with TemporaryDirectory() as tmp:
            lock = Path(tmp) / "creation.lock"
            with self.assertRaises(PermissionError), exclusive(lock):
                raise PermissionError(13, "cannot write job")


if __name__ == "__main__":
    unittest.main()
