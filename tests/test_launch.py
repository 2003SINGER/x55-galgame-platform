import tempfile
import unittest

from x55platform.config import ConfigError, ConfigStore
from x55platform.launch import (
    AlreadyRunningError,
    LaunchManager,
    ManagementUnavailableError,
    SystemCapabilities,
)
from tests.helpers import mutate_json, read_json, temp_config, write_json


def add_runemu_host(cfg):
    """Copy native-pad config into a runemu-hosted example in a temp config."""
    host = read_json(cfg / "hosts" / "native-pad.json")
    host["host_id"] = "runemu-test"
    host["lifecycle"] = "runemu"
    host["exit_method"] = "system_hotkey"
    host.pop("service_unit", None)
    host["exit"] = {"normal_chord": False}
    host["notes"] = "temp test host: already managed by ROCKNIX runemu"
    write_json(cfg / "hosts" / "runemu-test.json", host)

    def change_game(doc):
        doc["hosts"]["runemu-test"] = {
            "resource_path": "/storage/x55-tf2/x55-tf2-games/aikagi-2",
            "save_root": "saves/aikagi-2/runemu-test",
            "overrides": {},
        }

    mutate_json(cfg / "games" / "aikagi-2.json", change_game)


class LaunchManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="x55-lock-test-")
        self.addCleanup(self._tmp.cleanup)
        self.lock_dir = self._tmp.name
        self.store = ConfigStore()
        self._managers = []
        self.addCleanup(self._cleanup_managers)

    def _cleanup_managers(self):
        for m in self._managers:
            try:
                m.close()
            except Exception:
                pass

    def mgr(self, store=None, caps=None):
        m = LaunchManager(store or self.store, caps, lock_dir=self.lock_dir)
        self._managers.append(m)
        return m

    def test_x55_run_plan_recognizes_system_capabilities(self):
        m = self.mgr()
        plan = m.plan("aikagi-2", "aether")
        self.assertEqual(plan.management_owner, "x55-run")
        self.assertTrue(plan.use_x55_run)
        self.assertTrue(plan.joins_games_slice)
        self.assertTrue(plan.registers_kill_data)
        self.assertTrue(plan.system_hotkey_available)
        self.assertTrue(plan.adapter_normal_exit_required)
        self.assertFalse(plan.fallback_adapter_exit)
        self.assertEqual(plan.save_root, "saves/aikagi-2/aether")

    def test_x55_run_start_single_instance_and_finish_restores_state(self):
        m = self.mgr()
        s = m.start("aikagi-2", "aether")
        self.assertTrue(s.process_alive)
        self.assertFalse(s.external)
        self.assertEqual(m.governor, "performance")
        self.assertEqual(m.focus, "game")
        self.assertIn("aikagi-2", m.slice_members)
        self.assertEqual(m.kill_data_name, "game:aikagi-2")

        with self.assertRaises(AlreadyRunningError):
            m.start("aikagi-2", "artemis-compat")
        # Existing session must not be killed or replaced.
        self.assertIn("aikagi-2", m.active)
        self.assertEqual(m.active["aikagi-2"].resolved.host_id, "aether")

        s2 = m.request_exit("aikagi-2")
        self.assertTrue(s2.exit_requested)
        self.assertEqual(s2.exit_reason, "normal_chord")
        self.assertFalse(s2.process_alive)

        result = m.finish("aikagi-2", graceful=True)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["governor_restored"], "ondemand")
        self.assertEqual(result["focus_restored"], "es")
        self.assertEqual(m.governor, "ondemand")
        self.assertEqual(m.focus, "es")
        self.assertNotIn("aikagi-2", m.slice_members)
        self.assertIsNone(m.kill_data_name)
        self.assertEqual(m.active, {})
        # after a clean finish the same game can be started again
        s3 = m.start("aikagi-2", "aether")
        self.assertTrue(s3.process_alive)

    def test_x55_run_non_graceful_maps_to_137_and_restores(self):
        m = self.mgr()
        m.start("aikagi-2", "artemis-compat")
        m.request_exit("aikagi-2")
        result = m.finish("aikagi-2", graceful=False)
        self.assertEqual(result["exit_code"], 137)
        self.assertEqual(m.governor, "ondemand")
        self.assertEqual(m.focus, "es")
        self.assertIsNone(m.kill_data_name)

    def test_fallback_exit_kept_when_system_hotkey_not_available(self):
        caps = SystemCapabilities(input_sense_available=False)
        m = self.mgr(caps=caps)
        plan = m.plan("aikagi-2", "aether")
        self.assertFalse(plan.system_hotkey_available)
        self.assertTrue(plan.adapter_normal_exit_required)
        self.assertTrue(plan.fallback_adapter_exit)
        self.assertFalse(plan.registers_kill_data)
        self.assertTrue(any("input_sense" in w for w in plan.warnings))
        m.start("aikagi-2", "aether")
        self.assertIsNone(m.kill_data_name)
        # No system emergency hotkey is claimed in this state.
        self.assertEqual(m.kill_data_name, None)

    def test_no_games_slice_is_reported_not_silently_faked(self):
        caps = SystemCapabilities(games_slice_available=False)
        m = self.mgr(caps=caps)
        plan = m.plan("aikagi-2", "aether")
        self.assertFalse(plan.joins_games_slice)
        self.assertTrue(any("games.slice" in w for w in plan.warnings))
        self.assertTrue(plan.registers_kill_data)  # input_sense kill registry still available
        m.start("aikagi-2", "aether")
        self.assertNotIn("aikagi-2", m.slice_members)
        self.assertEqual(m.kill_data_name, "game:aikagi-2")

    def test_existing_service_is_detected_and_not_duplicated(self):
        # Without probe detection the platform must refuse to take over.
        m0 = self.mgr()
        with self.assertRaises(ManagementUnavailableError):
            m0.plan("aikagi-2", "native-pad")

        caps = SystemCapabilities().with_services("x55-native-game.service")
        m = self.mgr(caps=caps)
        plan = m.plan("aikagi-2", "native-pad")
        self.assertEqual(plan.management_owner, "existing_service:x55-native-game.service")
        self.assertFalse(plan.use_x55_run)
        self.assertFalse(plan.registers_kill_data)
        self.assertIsNone(plan.joins_games_slice)
        self.assertEqual(plan.lifecycle, "existing_service")
        s = m.start("aikagi-2", "native-pad")
        self.assertTrue(s.external)
        # The platform manager did not set governor, add a slice member or
        # register kill data for an externally managed service.
        self.assertEqual(m.governor, "ondemand")
        self.assertNotIn("aikagi-2", m.slice_members)
        self.assertIsNone(m.kill_data_name)
        self.assertEqual(m.focus, "es")
        m.request_exit("aikagi-2")
        self.assertEqual(m.external_exit_requests, [("aikagi-2", "normal_chord")])
        m.finish("aikagi-2")
        self.assertEqual(m.focus, "es")

    def test_runemu_lifecycle_is_left_to_rocknix(self):
        with temp_config() as cfg:
            add_runemu_host(cfg)
            store = ConfigStore(cfg)
            m = self.mgr(store)
            plan = m.plan("aikagi-2", "runemu-test")
            self.assertEqual(plan.management_owner, "rocknix:runemu")
            self.assertFalse(plan.use_x55_run)
            self.assertTrue(plan.joins_games_slice)  # runemu creates it
            self.assertFalse(plan.registers_kill_data)  # runemu set_kill owns registry
            self.assertFalse(plan.adapter_normal_exit_required)
            self.assertTrue(plan.system_hotkey_available)

            s = m.start("aikagi-2", "runemu-test")
            self.assertTrue(s.external)
            self.assertEqual(m.governor, "ondemand")
            self.assertEqual(m.slice_members, set())
            self.assertIsNone(m.kill_data_name)
            m.request_exit("aikagi-2")
            self.assertEqual(m.external_exit_requests, [("aikagi-2", "normal_chord")])
            m.finish("aikagi-2")
            self.assertEqual(m.active, {})

    def test_runemu_unavailable_is_refused_not_silently_taken_over(self):
        with temp_config() as cfg:
            add_runemu_host(cfg)
            store = ConfigStore(cfg)
            caps = SystemCapabilities(runemu_available=False)
            m = self.mgr(store, caps)
            with self.assertRaises(ManagementUnavailableError):
                m.plan("aikagi-2", "runemu-test")
            with self.assertRaises(ManagementUnavailableError):
                m.start("aikagi-2", "runemu-test")

    def test_null_save_root_blocks_save_write_before_state_change(self):
        m = self.mgr()
        with self.assertRaises(ConfigError):
            m.start("sakuranouta10th", "artemis-compat", save_write=True)
        self.assertEqual(m.active, {})
        self.assertEqual(m.governor, "ondemand")
        self.assertEqual(m.focus, "es")
        # It is still possible to launch read-only/unknown-path sessions.
        s = m.start("sakuranouta10th", "artemis-compat", save_write=False)
        self.assertTrue(s.process_alive)
        m.finish("sakuranouta10th")

    def test_declared_save_root_alone_is_not_write_clearance(self):
        m = self.mgr()
        with self.assertRaises(ConfigError) as cm:
            m.start("aikagi-2", "aether", save_write=True)
        self.assertIn("save_root_actual", str(cm.exception))
        self.assertEqual(m.active, {})
        self.assertEqual(m.governor, "ondemand")
        self.assertEqual(m.focus, "es")
        # A verified actual path that canonicalizes equal unlocks save_write.
        with temp_config() as cfg:
            def set_actual(doc):
                doc["hosts"]["aether"]["save_root_actual"] = "saves/aikagi-2/aether"
            mutate_json(cfg / "games" / "aikagi-2.json", set_actual)
            store2 = ConfigStore(cfg)
            m2 = self.mgr(store2)
            s = m2.start("aikagi-2", "aether", save_write=True)
            self.assertTrue(s.process_alive)
            m2.finish("aikagi-2")

    def test_two_different_games_also_rejected_by_single_instance_guard(self):
        m = self.mgr()
        m.start("aikagi-2", "aether")
        with self.assertRaises(AlreadyRunningError):
            m.start("sakuranotoki", "aether")
        self.assertIn("aikagi-2", m.active)
        self.assertNotIn("sakuranotoki", m.active)


if __name__ == "__main__":
    unittest.main()
