import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import temp_config
from tests.test_migration import downgrade_to_v1

ROOT = Path(__file__).resolve().parent.parent


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "x55platform", *args],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        timeout=30,
    )


class CliTests(unittest.TestCase):
    def test_validate_command(self):
        p = run_cli("validate")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["schema_version"], 2)
        self.assertEqual(data["hosts"], 3)
        self.assertEqual(data["games"], 3)

    def test_show_command(self):
        p = run_cli("show", "aikagi-2", "artemis-compat")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["adapter_id"], "artemis-sim")
        self.assertEqual(data["stage_size"], [1024, 768])
        self.assertEqual(data["cursor_owner"], "game")

    def test_replay_command(self):
        p = run_cli("replay", "--game", "aikagi-2", "--host", "artemis-compat", "--hz", "60")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertAlmostEqual(data["distance_screen"], 300.0, delta=2.0)
        self.assertEqual(data["stage_size"], [1024, 768])
        self.assertAlmostEqual(data["screen_delta"][0], 300.0, delta=2.0)
        self.assertAlmostEqual(data["screen_delta"][1], 0.0, delta=1e-6)

    def test_demo_matrix_has_all_rates_and_stages(self):
        p = run_cli("demo")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        rows = data["rows"]
        self.assertEqual(len(rows), 2 * 3 * 4)
        for row in rows:
            self.assertAlmostEqual(row["distance_screen"], 300.0, delta=2.0)
        # Example checks for the stage coordinate conversion at 0.5 s.
        by = {(r["host"], r["stage"], r["hz"]): r for r in rows}
        self.assertAlmostEqual(by[("artemis-compat", "1024x768", 60)]["stage_target"][0], 832.0)
        self.assertAlmostEqual(by[("artemis-compat", "1920x1080", 60)]["stage_target"][0], 1410.0)

    def test_plan_command_uses_no_real_system(self):
        p = run_cli("plan", "aikagi-2", "aether")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["management_owner"], "x55-run")
        self.assertTrue(data["use_x55_run"])
        p2 = run_cli("plan", "aikagi-2", "aether", "--no-input-sense")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertTrue(json.loads(p2.stdout)["fallback_adapter_exit"])

    def test_invalid_plan_is_clean_nonzero_error(self):
        p = run_cli("plan", "aikagi-2", "native-pad")
        self.assertEqual(p.returncode, 2)
        self.assertIn("ManagementUnavailableError", p.stderr)

    def test_diagnose_and_paths_commands(self):
        p = run_cli("diagnose")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["summary"]["schema_version"], 2)
        self.assertEqual(len(data["save_paths"]), 7)
        p2 = run_cli("paths")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        rows = json.loads(p2.stdout)["save_paths"]
        self.assertEqual(len(rows), 7)
        row = next(x for x in rows if x["game_id"] == "aikagi-2" and x["host_id"] == "aether")
        self.assertFalse(row["verified"])
        self.assertEqual(row["status"], "declared_only_unverified")

    def test_preflight_command(self):
        with tempfile.TemporaryDirectory(prefix="x55-cli-preflight-") as d:
            p = run_cli("preflight", "aikagi-2", "aether", "--lock-dir", d)
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["plan"]["management_owner"], "x55-run")
            self.assertIn("W_SAVE_ACTUAL_UNVERIFIED", [i["code"] for i in data["issues"]])
            p2 = run_cli("preflight", "aikagi-2", "aether", "--save-write", "--lock-dir", d)
            self.assertEqual(p2.returncode, 1)
            data2 = json.loads(p2.stdout)
            self.assertFalse(data2["ok"])
            self.assertIn("E_SAVE_NOT_VERIFIED", [i["code"] for i in data2["issues"]])

    def test_migrate_config_command_creates_v2_copy(self):
        with temp_config() as cfg, tempfile.TemporaryDirectory(prefix="x55-cli-mig-") as d:
            downgrade_to_v1(cfg)
            out = Path(d) / "v2"
            p = run_cli("migrate-config", "--source", str(cfg), "--output", str(out))
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(data["schema_version"], 2)
            self.assertEqual(data["migrated_from_v1"], 7)
            self.assertTrue((out / "defaults.json").exists())
            p2 = run_cli("--config", str(out), "validate")
            self.assertEqual(p2.returncode, 0, p2.stderr)


if __name__ == "__main__":
    unittest.main()
