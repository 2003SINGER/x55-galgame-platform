import json
import math
import tempfile
import unittest

from x55platform.config import ConfigError, ConfigStore
from x55platform.input_core import InputCore
from x55platform.launch import LaunchManager
from x55platform.replay import Timeline, replay
from x55platform.viewport import Viewport
from tests.helpers import read_json, temp_config, write_json


class InputRobustnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = ConfigStore()
        cls.aether = cls.store.resolve("aikagi-2", "aether")
        cls.artc = cls.store.resolve("aikagi-2", "artemis-compat")

    def test_repeated_button_down_up_is_idempotent(self):
        adapter = self.aether.make_adapter()
        core = InputCore(self.aether, adapter)
        core.button_down("a")
        core.button_down("a")
        core.button_down("a")
        self.assertEqual(adapter.count("pointer_button", button=0, down=True), 1)
        core.button_up("a")
        core.button_up("a")
        self.assertEqual(adapter.count("pointer_button", button=0, down=False), 1)
        core.button_up("a")
        self.assertEqual(adapter.count("pointer_button", button=0), 2)

    def test_axis_clamps_and_rejects_nan_inf(self):
        adapter = self.aether.make_adapter()
        core = InputCore(self.aether, adapter)
        core.set_axis("lx", 99)
        self.assertEqual(core.axes["lx"], 1.0)
        core.advance(100)
        expected = 60.0
        self.assertAlmostEqual(core.pointer[0] - 640.0, expected, delta=0.01)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                core.set_axis("lx", bad)
        with self.assertRaises(ValueError):
            core.set_axis("bad", 1.0)

    def test_repeated_focus_transitions_do_not_duplicate_releases(self):
        adapter = self.aether.make_adapter()
        core = InputCore(self.aether, adapter)
        core.button_down("a")
        core.advance(10)
        core.set_focus(False)
        core.set_focus(False)
        self.assertEqual(adapter.count("pointer_button", button=0, down=False), 1)
        core.set_focus(True)
        core.set_focus(True)
        self.assertTrue(core.blocked)
        core.button_up("a")
        core.advance(1)
        self.assertFalse(core.blocked)
        core.set_focus(False)
        core.set_focus(False)
        self.assertEqual(adapter.count("pointer_button", button=0, down=False), 1)

    def test_repeated_disconnect_suspend_and_focus_cycles_gate_each_return(self):
        adapter = self.aether.make_adapter()
        core = InputCore(self.aether, adapter)
        for setter, disabled_value, enabled_value in (
            (core.set_connected, False, True),
            (core.set_suspended, True, False),
        ):
            core.set_axes(lx=1.0)
            core.button_down("a")
            core.advance(50)
            setter(disabled_value)  # disconnected / suspended
            setter(disabled_value)  # idempotent
            self.assertTrue(core.blocked)
            pos = core.pointer
            core.advance(100)
            self.assertEqual(core.pointer, pos)
            setter(enabled_value)
            self.assertTrue(core.blocked)
            core.advance(100)
            self.assertEqual(core.pointer, pos)
            core.set_axes(lx=0.0)
            core.button_up("a")
            core.advance(1)
            self.assertFalse(core.blocked)
        # focus cycle also re-arms only after neutral in the same way
        core.set_axes(lx=1.0)
        core.button_down("a")
        core.advance(20)
        core.set_focus(False)
        core.set_focus(False)
        core.set_focus(True)
        self.assertTrue(core.blocked)
        core.set_axes(lx=0.0)
        core.button_up("a")
        core.advance(1)
        self.assertFalse(core.blocked)

    def test_rearmed_exit_chord_fires_exactly_once_per_fresh_chord(self):
        tl = (
            Timeline()
            # short first chord: no exit
            .press(100, "select").press(100, "start").release(200, "select").release(200, "start")
            # 700ms chord: exit one
            .press(300, "select").press(300, "start").release(1000, "select").release(1000, "start")
            # third 700ms chord: exit two
            .press(1100, "select").press(1100, "start").release(1800, "select").release(1800, "start")
        )
        r = replay(self.aether, tl, 2000, 60)
        self.assertEqual(len(r.adapter.exit_requests()), 2)
        self.assertEqual(r.core.exit_request_count, 2)
        self.assertEqual(r.adapter.pointer_buttons(), [])

    def test_disconnect_during_chord_cancels_and_requires_fresh_chord(self):
        tl = (
            Timeline()
            .press(100, "select").press(100, "start")
            .connected(300, False)
            .connected(400, True)
            .release(500, "select").release(500, "start")
            .press(600, "select").press(600, "start")
            .release(1400, "select").release(1400, "start")
        )
        r = replay(self.aether, tl, 1700, 60)
        # first chord was cancelled by disconnect; only the fresh second one fires
        self.assertEqual(len(r.adapter.exit_requests()), 1)
        self.assertEqual(r.adapter.pointer_buttons(), [])
        self.assertEqual(r.adapter.native_events(), [])

    def test_suspend_during_chord_does_not_fire_on_resume_with_held_keys(self):
        tl = (
            Timeline()
            .press(100, "select").press(100, "start")
            .suspended(300, True)
            .suspended(400, False)
            .release(500, "select").release(500, "start")
        )
        r = replay(self.aether, tl, 900, 60)
        self.assertEqual(r.adapter.exit_requests(), [])
        self.assertEqual(r.adapter.pointer_buttons(), [])

    def test_many_rapid_clicks_remain_balanced(self):
        tl = Timeline()
        for i in range(25):
            t = 10 + i * 30
            tl.press(t, "a").release(t + 12, "a")
        r = replay(self.aether, tl, 1000, 20)
        downs = r.adapter.count("pointer_button", button=0, down=True)
        ups = r.adapter.count("pointer_button", button=0, down=False)
        self.assertEqual(downs, 25)
        self.assertEqual(ups, 25)
        self.assertEqual(r.adapter.exit_requests(), [])


class LaunchRobustnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="x55-robust-")
        self.addCleanup(self._tmp.cleanup)
        self.lock_dir = self._tmp.name
        self.store = ConfigStore()

    def test_crash_exit_code_restart_and_lock_reuse(self):
        m = LaunchManager(self.store, lock_dir=self.lock_dir)
        try:
            m.start("aikagi-2", "aether")
            m.request_exit("aikagi-2")
            res = m.finish("aikagi-2", graceful=False, exit_code=139)
            self.assertEqual(res["exit_code"], 139)
            self.assertEqual(m.governor, "ondemand")
            self.assertEqual(m.focus, "es")
            # restart after crash-like exit must succeed and not inherit state
            s2 = m.start("aikagi-2", "aether")
            self.assertTrue(s2.process_alive)
            self.assertEqual(m.governor, "performance")
            m.finish("aikagi-2")
        finally:
            m.close()

    def test_repeated_finish_and_stop_on_missing_session_raise_cleanly(self):
        m = LaunchManager(self.store, lock_dir=self.lock_dir)
        try:
            with self.assertRaises(Exception):
                m.finish("aikagi-2")
            m.start("aikagi-2", "aether")
            m.finish("aikagi-2")
            with self.assertRaises(Exception):
                m.finish("aikagi-2")
        finally:
            m.close()

    def test_manager_close_cleans_all_active_sessions(self):
        m = LaunchManager(self.store, lock_dir=self.lock_dir)
        m.start("aikagi-2", "aether")
        m.close()
        self.assertEqual(m.active, {})
        self.assertEqual(m.governor, "ondemand")
        self.assertEqual(m.focus, "es")
        # lock is released by close -> another manager can start
        m2 = LaunchManager(self.store, lock_dir=self.lock_dir)
        try:
            m2.start("aikagi-2", "aether")
            m2.finish("aikagi-2")
        finally:
            m2.close()

    def test_two_new_managers_in_same_process_cannot_both_start(self):
        from x55platform.launch import AlreadyRunningError

        m1 = LaunchManager(self.store, lock_dir=self.lock_dir)
        m2 = LaunchManager(self.store, lock_dir=self.lock_dir)
        try:
            m1.start("aikagi-2", "aether")
            with self.assertRaises(AlreadyRunningError):
                m2.start("aikagi-2", "aether")
            self.assertEqual(m2.active, {})
            m1.finish("aikagi-2")
            m2.start("aikagi-2", "aether")
            m2.finish("aikagi-2")
        finally:
            m1.close()
            m2.close()


class ResolutionRobustnessTests(unittest.TestCase):
    def test_abnormal_aspect_ratios_and_tiny_stages(self):
        cases = [
            (2560, 1080),  # ultrawide -> top/bottom bars
            (800, 1280),   # portrait -> left/right bars
            (1024, 1024),  # square
            (320, 240),    # tiny 4:3, integer 3x scale
            (1366, 768),   # odd/non-round scale
            (1, 1),        # degenerate aspect but positive
        ]
        for sw, sh in cases:
            with self.subTest(stage=f"{sw}x{sh}"):
                vp = Viewport.fit_stage(sw, sh)
                self.assertGreater(vp.scale, 0)
                self.assertGreaterEqual(vp.w, 1)
                self.assertGreaterEqual(vp.h, 1)
                self.assertLessEqual(vp.w, 1280.0 + 1e-6)
                self.assertLessEqual(vp.h, 720.0 + 1e-6)
                # center maps to stage center
                st = vp.screen_to_stage(640, 360)
                self.assertIsNotNone(st)
                self.assertAlmostEqual(st[0], vp.stage_w / 2.0, delta=1.0)
                self.assertAlmostEqual(st[1], vp.stage_h / 2.0, delta=1.0)
                self.assertIsNotNone(vp.screen_to_stage(vp.left, vp.top))
                self.assertIsNotNone(vp.screen_to_stage(vp.right, vp.bottom))

    def test_ultrawide_and_portrait_actual_viewports(self):
        vp = Viewport.fit_stage(2560, 1080)
        self.assertAlmostEqual(vp.scale, 0.5)
        self.assertEqual((vp.x, vp.y, vp.w, vp.h), (0.0, 90.0, 1280.0, 540.0))
        self.assertAlmostEqual(vp.screen_to_stage(640, 360)[0], 1280.0)
        self.assertAlmostEqual(vp.screen_to_stage(640, 360)[1], 540.0)
        vp2 = Viewport.fit_stage(800, 1280)
        self.assertAlmostEqual(vp2.scale, 0.5625)
        self.assertEqual((vp2.x, vp2.y, vp2.w, vp2.h), (415.0, 0.0, 450.0, 720.0))
        self.assertAlmostEqual(vp2.screen_to_stage(640, 360)[0], 400.0)
        self.assertAlmostEqual(vp2.screen_to_stage(640, 360)[1], 640.0)

    def test_replay_on_ultrawide_clamps_and_scales(self):
        r = ConfigStore().resolve("aikagi-2", "artemis-compat").with_stage(2560, 1080)
        tl = Timeline().axis(0, lx=1.0).axis(500, lx=0.0)
        res = replay(r, tl, 500, 60)
        # 0.5s full speed = 300 screen px; stage delta = 300 / 0.5 = 600
        self.assertAlmostEqual(res.screen_delta[0], 300.0, delta=2.0)
        self.assertEqual(res.final_screen[1], 360.0)
        tgt = res.adapter.last_pointer_target()
        start = res.core.viewport.screen_to_stage(640, 360)
        self.assertAlmostEqual(tgt[0] - start[0], 600.0, delta=4.0)
        # pointer cannot leave the top/bottom-barred viewport
        self.assertGreaterEqual(res.final_screen[1], res.core.viewport.top)
        self.assertLessEqual(res.final_screen[1], res.core.viewport.bottom)

    def test_invalid_stage_sizes_rejected_by_viewport(self):
        for sw, sh in ((0, 720), (1280, -1), (0, 0)):
            with self.assertRaises(ValueError):
                Viewport.fit_stage(sw, sh)
        with self.assertRaises(ValueError):
            Viewport.fit_stage(1024, 768, fit="cover")


class CorruptConfigRobustnessTests(unittest.TestCase):
    def test_truncated_json(self):
        with temp_config() as cfg:
            (cfg / "games" / "aikagi-2.json").write_text('{"schema_version": 2, "game_id": ', encoding="utf-8")
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("invalid JSON", str(cm.exception))

    def test_duplicate_json_keys(self):
        with temp_config() as cfg:
            p = cfg / "hosts" / "aether.json"
            raw = p.read_text(encoding="utf-8")
            # insert a duplicate top-level-ish key inside the object after schema_version
            raw = raw.replace('"schema_version": 2,', '"schema_version": 2,\n  "schema_version": 2,', 1)
            p.write_text(raw, encoding="utf-8")
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("duplicate JSON key", str(cm.exception))

    def test_wrong_json_types_do_not_crash_with_unstructured_errors(self):
        mutations = [
            ("defaults.json", lambda d: d.update(pointer=[])),
            ("defaults.json", lambda d: d["platform"]["output"].update(width="1280")),
            ("hosts/aether.json", lambda d: d.update(bindings={})),
            ("hosts/aether.json", lambda d: d.update(display={"stage_size": "1280x720"})),
            ("games/aikagi-2.json", lambda d: d["hosts"].update({"aether": []})),
            ("games/aikagi-2.json", lambda d: d["hosts"]["aether"].update(resource_path=None)),
        ]
        for rel, fn in mutations:
            with self.subTest(rel=rel, fn=fn):
                with temp_config() as cfg:
                    p = cfg / rel
                    doc = read_json(p)
                    fn(doc)
                    write_json(p, doc)
                    with self.assertRaises(ConfigError):
                        ConfigStore(cfg)

    def test_malformed_or_missing_config_directories(self):
        with temp_config() as cfg:
            (cfg / "hosts" / "aether.json").unlink()
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("missing", str(cm.exception).lower())
        with temp_config() as cfg:
            (cfg / "defaults.json").unlink()
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("cannot read config", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
