from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.recover_campaign_interruption import review_attempt


def delivered(tmp_path, observations):
    data = b"".join(
        json.dumps({"response": {"observation": item}}).encode() + b"\n"
        for item in observations
    )
    (tmp_path / "game-deliveries.jsonl").write_bytes(data)
    final = observations[-1]
    return {
        "game_deliveries_sha256": sha256(data).hexdigest(),
        "done": final["done"],
        "game_actions": final["steps"],
        "distance": final["distance"],
    }


class CampaignInterruptionTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.folder = Path(workspace.name)
        self.initial = {"done": False, "success": False, "steps": 0, "distance": 0}

    def test_success_before_worker_exit_remains_recovery_evidence(self):
        terminal = {"done": True, "success": True, "steps": 6, "distance": 4}
        summary = delivered(self.folder, [terminal])
        self.assertEqual(review_attempt(self.folder, summary, self.initial), terminal)

    def test_a_delivered_game_failure_blocks_recovery(self):
        terminal = {"done": True, "success": False, "steps": 6, "distance": 4}
        summary = delivered(self.folder, [terminal])
        with self.assertRaisesRegex(ValueError, "terminal game failure"):
            review_attempt(self.folder, summary, self.initial)
