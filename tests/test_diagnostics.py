import json
import tempfile
import unittest
from pathlib import Path

from x55platform.audit import AuditLog
from x55platform.config import ConfigStore
from x55platform.diagnostics import diagnose_config, preflight
from x55platform.launch import LaunchManager, SystemCapabilities
from x55platform.locking import CrossProcessLock
from tests.helpers import mutate_json, read_json, temp_config, write_json


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="x55-diag-")
        self.addCleanup(self._tmp.cleanup)
        self.lock_dir = self._tmp.name

    def test_diagnose_bundled_config_reports_unverified_save_actual(self):
        res = diagnose_config()
        self.assertTrue(res["ok"])
        self.assertEqual(res["summary"]["schema_version"], 2)
        self.assertEqual(len(res["save_paths"]), 7)
        codes = [i["code"] for i in res["issues"]]
        self.assertEqual(codes.count("W_SAVE_ACTUAL_UNVERIFIED"), 6)
        self.assertEqual(res["migrations"], [])

    def test_diagnose_invalid_json_returns_structured_error(self):
        with temp_config() as cfg:
            (cfg / "hosts" / "aether.json").write_text('{"schema_version": 2, "broken": ', encoding="utf-8")
            res = diagnose_config(cfg)
            self.assertFalse(res["ok"])
            self.assertEqual(res["issues"][0]["code"], "E_CONFIG_JSON")
            self.assertIn("invalid JSON", res["issues"][0]["message"])

    def test_preflight_default_ok_with_save_warning(self):
        store = ConfigStore()
        res = preflight(store, "aikagi-2", "aether", lock_dir=self.lock_dir)
        self.assertTrue(res["ok"])
        self.assertEqual(res["plan"]["management_owner"], "x55-run")
        codes = [i["code"] for i in res["issues"]]
        self.assertIn("W_SAVE_ACTUAL_UNVERIFIED", codes)
        self.assertNotIn("E_SAVE_NOT_VERIFIED", codes)
        self.assertFalse(res["lock"]["active"])
        # preflight must be side-effect free: no audit log or lock metadata created
        self.assertFalse((Path(self.lock_dir) / "events.jsonl").exists())
        self.assertFalse((Path(self.lock_dir) / "active-session.json").exists())

    def test_preflight_save_write_requires_verified_actual(self):
        store = ConfigStore()
        res = preflight(store, "aikagi-2", "aether", save_write=True, lock_dir=self.lock_dir)
        self.assertFalse(res["ok"])
        codes = [i["code"] for i in res["issues"]]
        self.assertIn("E_SAVE_NOT_VERIFIED", codes)
        self.assertIn("save_root_actual", res["issues"][0]["message"])

        with temp_config() as cfg:
            def set_actual(doc):
                doc["hosts"]["aether"]["save_root_actual"] = "saves/aikagi-2/aether"
            mutate_json(cfg / "games" / "aikagi-2.json", set_actual)
            store2 = ConfigStore(cfg)
            res2 = preflight(store2, "aikagi-2", "aether", save_write=True, lock_dir=self.lock_dir)
            self.assertTrue(res2["ok"], res2["issues"])
            self.assertTrue(res2["save_root_verified"])
            codes2 = [i["code"] for i in res2["issues"]]
            self.assertNotIn("E_SAVE_NOT_VERIFIED", codes2)

    def test_preflight_for_null_save_root(self):
        store = ConfigStore()
        res = preflight(store, "sakuranouta10th", "artemis-compat", save_write=True, lock_dir=self.lock_dir)
        self.assertFalse(res["ok"])
        codes = [i["code"] for i in res["issues"]]
        self.assertIn("E_SAVE_UNKNOWN", codes)

    def test_preflight_reports_management_unavailable(self):
        store = ConfigStore()
        res = preflight(store, "aikagi-2", "native-pad", lock_dir=self.lock_dir)
        self.assertFalse(res["ok"])
        self.assertIn("E_MANAGEMENT_UNAVAILABLE", [i["code"] for i in res["issues"]])
        caps = SystemCapabilities().with_services("x55-native-game.service")
        res2 = preflight(store, "aikagi-2", "native-pad", capabilities=caps, lock_dir=self.lock_dir)
        self.assertTrue(res2["ok"], res2["issues"])
        self.assertEqual(res2["plan"]["management_owner"], "existing_service:x55-native-game.service")

    def test_preflight_warns_for_lifecycle_capability_gaps(self):
        store = ConfigStore()
        caps = SystemCapabilities(input_sense_available=False, games_slice_available=False)
        res = preflight(store, "aikagi-2", "aether", capabilities=caps, lock_dir=self.lock_dir)
        self.assertTrue(res["ok"])
        lifecycle = [i for i in res["issues"] if i["code"] == "W_LIFECYCLE_CAPABILITY"]
        self.assertEqual(len(lifecycle), 2)
        self.assertTrue(res["plan"]["fallback_adapter_exit"])

    def test_preflight_reports_live_lock_without_stealing(self):
        store = ConfigStore()
        m = LaunchManager(store, lock_dir=self.lock_dir)
        try:
            m.start("aikagi-2", "aether")
            res = preflight(store, "aikagi-2", "aether", lock_dir=self.lock_dir)
            self.assertFalse(res["ok"])
            issue = next(i for i in res["issues"] if i["code"] == "E_ALREADY_RUNNING")
            self.assertIn("aikagi-2", issue["message"])
            self.assertTrue(res["lock"]["active"])
            self.assertEqual(res["lock"]["metadata"]["game_id"], "aikagi-2")
            # holder still owns the lock
            self.assertTrue(CrossProcessLock(self.lock_dir).inspect().active)
        finally:
            m.close()

    def test_prepare_manifest_schema_backed_audit_log_roundtrip(self):
        store = ConfigStore()
        m = LaunchManager(store, lock_dir=self.lock_dir)
        try:
            m.start("aikagi-2", "aether")
            m.request_exit("aikagi-2")
            m.finish("aikagi-2")
        finally:
            m.close()
        rows = AuditLog(Path(self.lock_dir) / "events.jsonl").read()
        events = [r["event"] for r in rows]
        self.assertIn("start", events)
        self.assertIn("exit_request", events)
        self.assertIn("finish", events)
        start = next(r for r in rows if r["event"] == "start")
        finish = next(r for r in rows if r["event"] == "finish")
        self.assertEqual(start["game_id"], "aikagi-2")
        self.assertEqual(start["host_id"], "aether")
        self.assertIn("lock_token", start)
        self.assertEqual(finish["exit_code"], 0)
        self.assertEqual(finish["governor"], "ondemand")
        self.assertEqual(finish["focus"], "es")
        # a later manager appends to the same log rather than truncating history
        m2 = LaunchManager(store, lock_dir=self.lock_dir)
        try:
            m2.start("sakuranotoki", "aether")
            m2.finish("sakuranotoki")
        finally:
            m2.close()
        self.assertGreater(len(AuditLog(Path(self.lock_dir) / "events.jsonl").read()), len(rows))

    def test_preflight_does_not_start_or_acquire_anything(self):
        store = ConfigStore()
        res = preflight(store, "aikagi-2", "aether", lock_dir=self.lock_dir)
        self.assertTrue(res["ok"])
        self.assertFalse(CrossProcessLock(self.lock_dir).inspect().active)
        self.assertFalse(CrossProcessLock(self.lock_dir).inspect().stale)


if __name__ == "__main__":
    unittest.main()
