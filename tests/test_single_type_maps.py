"""A single processing answer still has three physical choices."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import unittest

from memorybenchmark.experiments.campaign import plan_study, PairRepository
from memorybenchmark.prototypes import unified_curriculum
from memorybenchmark.prototypes.station_capability import (
    load_design,
    StationGame,
    map_world,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "memorybenchmark/data"
MAPS = DATA / unified_curriculum.SINGLE_TYPE_DIRECTORY


class SingleTypeMaps(unittest.TestCase):
    def test_experiment_contract(self):
        identities, maps = set(), None
        for agent in ("hermes", "ga"):
            auth = json.loads(
                (
                    ROOT / f"config/authorized-main-single-{agent}-retain.json"
                ).read_bytes()
            )
            study, requests, reused = plan_study(ROOT, auth)
            self.assertEqual(study["agent"], agent)
            self.assertEqual(study["conditions"], ["retain"])
            self.assertEqual(
                study["context_tokens"], {"gpt-6-luna": 272000, "gpt-5.6-luna": 272000}
            )
            self.assertEqual(auth["parallel_pairs_per_gateway"], 4)
            self.assertEqual(auth["remaining_task_outcomes"], 720)
            self.assertFalse(reused)
            if maps is not None:
                self.assertEqual(maps, study["maps"])
            maps = study["maps"]
            for request in requests.values():
                self.assertEqual(request["movement_mode"], "route")
                identities.add(PairRepository.pair_id(request["request_id"]))
        self.assertEqual(len(identities), 48)
        self.assertEqual(len(maps), 12)
        for name, spec in maps.items():
            with self.subTest(name=name):
                path = MAPS / (name + ".json")
                self.assertEqual(DATA / spec["design_file"], path)
                self.assertEqual(
                    sha256(path.read_bytes()).hexdigest(), spec["design_sha256"]
                )
                design = load_design(path)
                self.assertEqual(spec["design_id"], design["design_id"])
                self.assertEqual(len(design["tasks"]), spec["tasks_per_condition"])
                old_path = DATA / "unified-flexibility" / path.name
                old = load_design(old_path)
                self.assertEqual(old["tasks"], design["tasks"])
                self.assertEqual(
                    old["native_session_budget"], design["native_session_budget"]
                )
                self.assertNotEqual(map_world(design), map_world(old))
                for field in ("locations", "edges", "station_types", "kinds"):
                    self.assertEqual(old["public"][field], design["public"][field])
                world = design["private_worlds"][map_world(design)]
                for kind in design["public"]["kinds"]:
                    for op in ("catalogue", "verify"):
                        valid = [
                            site for site, caps in world.items() if kind in caps[op]
                        ]
                        self.assertEqual(len(valid), 3)
                        self.assertEqual(
                            len(
                                {
                                    design["public"]["locations"][site]["station_type"]
                                    for site in valid
                                }
                            ),
                            1,
                        )

    def test_no_duplicate_or_missing_capability(self):
        d = load_design(MAPS / "capulin-easy.json")
        table = d["private_station_capabilities"]
        bad = deepcopy(d)
        bad["private_station_capabilities"]["A"] = table["B"]
        with self.assertRaises(ValueError):
            unified_curriculum.validate(bad)
        game = StationGame(map_world(d), d)
        game.start_task("T1")
        visible = game.observation()["environment"]
        self.assertEqual(visible["version"], "unified-processing-1.3")
        self.assertIn(unified_curriculum.SINGLE_TYPE_RULE, visible["rules"])
        self.assertNotIn("private_station_capabilities", visible)
