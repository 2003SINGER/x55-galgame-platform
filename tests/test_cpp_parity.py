import json
import unittest

from x55platform.config import ConfigStore
from x55platform.replay import replay
from tools.generate_shared_vectors import summary
from tools.run_cpp_parity import VECTORS_JSON, run_parity

ROOT = VECTORS_JSON.parent.parent


class SharedVectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(VECTORS_JSON.read_text(encoding="utf-8"))
        cls.store = ConfigStore()

    def test_python_reference_matches_shared_expected_vectors(self):
        self.assertGreaterEqual(len(self.doc["cases"]), 20)
        for case in self.doc["cases"]:
            with self.subTest(case=case["name"]):
                r = self.store.resolve("aikagi-2", case["host_id"])
                if tuple(case["stage_size"]) != r.stage_size:
                    r = r.with_stage(*case["stage_size"])
                res = replay(r, case["events"], case["duration_ms"], case["hz"])
                got = summary(res)
                for field, expected in case["expected"].items():
                    tol = float(case.get("tolerance", {}).get(field, 0.0))
                    actual = got.get(field)
                    self.assertIsNotNone(actual, field)
                    self.assertLessEqual(
                        abs(actual - float(expected)),
                        tol + 1e-12,
                        f"{case['name']} {field}: expected {expected}, got {actual}, tol {tol}",
                    )

    def test_expected_fields_are_complete_and_names_unique(self):
        names = [c["name"] for c in self.doc["cases"]]
        self.assertEqual(len(names), len(set(names)))
        required = {
            "distance_screen", "final_screen_x", "final_screen_y",
            "cursor_visible", "blocked", "exit_requests", "exit_request_count",
            "system_emergency", "pointer_moves", "pointer_down_0", "pointer_up_0",
            "pointer_down_1", "pointer_up_1", "key_down", "key_up",
            "native_down", "native_up", "native_events",
        }
        for c in self.doc["cases"]:
            self.assertEqual(set(c["expected"]), required, c["name"])
            self.assertEqual(set(c["tolerance"]), required, c["name"])


class CppParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_parity()
        if cls.result.get("compiler") is None:
            raise unittest.SkipTest("local C++17 compiler not available; Python vectors still tested")

    def test_cpp_reference_matches_shared_vectors(self):
        self.assertTrue(
            self.result["ok"],
            f"compiler={self.result.get('compiler')} error={self.result.get('error')} "
            f"mismatches={self.result.get('mismatches')} stderr={self.result.get('stderr')}",
        )
        self.assertEqual(self.result["cases"], self.result["expected_cases"])
        self.assertEqual(self.result["mismatches"], [])
        self.assertGreaterEqual(self.result["cases"], 20)


if __name__ == "__main__":
    unittest.main()
