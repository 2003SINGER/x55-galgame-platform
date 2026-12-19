import math
import unittest

from x55platform.config import ConfigStore
from x55platform.input_core import InputCore
from x55platform.replay import (
    Timeline,
    chord_timeline,
    horizontal_move_timeline,
    replay,
)


class InputPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = ConfigStore()
        cls.aether = cls.store.resolve("aikagi-2", "aether")
        cls.artc = cls.store.resolve("aikagi-2", "artemis-compat")
        cls.native = cls.store.resolve("aikagi-2", "native-pad")

    # -- pointer curve ---------------------------------------------------
    def test_radial_deadzone(self):
        for strength in (0.0, 0.10, 0.159):
            tl = Timeline().axis(0, lx=strength).axis(1000, lx=0.0)
            r = replay(self.aether, tl, 1000, 60)
            self.assertEqual(r.distance_screen, 0.0, f"strength {strength} should be inside deadzone")

    def test_curve_exponent_and_speed(self):
        # 50% deflection: ((0.50-0.16)/(1-0.16))^1.35 * 600 px/s for 1s.
        expected50 = 600.0 * ((0.50 - 0.16) / 0.84) ** 1.35
        r = replay(self.aether, horizontal_move_timeline(1000, 0.5), 1000, 60)
        self.assertAlmostEqual(r.distance_screen, expected50, delta=0.05)
        # Full deflection, 0.5 s -> 300 screen px.
        rfull = replay(self.aether, horizontal_move_timeline(500, 1.0), 500, 60)
        self.assertAlmostEqual(rfull.distance_screen, 300.0, delta=0.01)

    def test_diagonal_speed_is_capped(self):
        # 200 ms keeps the diagonal path away from the screen edge.
        tl = Timeline().axis(0, lx=1.0, ly=1.0).axis(200, lx=0.0, ly=0.0)
        r = replay(self.aether, tl, 200, 60)
        self.assertAlmostEqual(r.distance_screen, 120.0, delta=0.05)
        self.assertAlmostEqual(r.screen_delta[0], 120.0 / math.sqrt(2.0), delta=0.05)
        self.assertAlmostEqual(r.screen_delta[1], 120.0 / math.sqrt(2.0), delta=0.05)
        # Long diagonal hits the bottom-right corner and never leaves the screen.
        tl2 = Timeline().axis(0, lx=1.0, ly=1.0).axis(5000, lx=0.0, ly=0.0)
        r2 = replay(self.aether, tl2, 5000, 60)
        self.assertEqual(r2.final_screen, (1279.0, 719.0))

    def test_full_stick_half_second_matrix_all_rates_and_stages(self):
        stages = ((1024, 768), (1280, 720), (1920, 1080))
        for host_name, host_default in (("aether", self.aether), ("artemis-compat", self.artc)):
            for sw, sh in stages:
                rcfg = host_default.with_stage(sw, sh)
                for hz in (20, 30, 60, 120):
                    with self.subTest(host=host_name, stage=f"{sw}x{sh}", hz=hz):
                        res = replay(rcfg, horizontal_move_timeline(500, 1.0), 500, hz)
                        self.assertAlmostEqual(res.screen_delta[0], 300.0, delta=2.0)
                        self.assertAlmostEqual(res.screen_delta[1], 0.0, delta=1e-6)
                        self.assertAlmostEqual(res.distance_screen, 300.0, delta=2.0)
                        self.assertEqual(res.final_screen[1], 360.0)
                        if host_name == "artemis-compat":
                            # Stage pointer must be converted by 1/sdl_scale.
                            target = res.adapter.last_pointer_target()
                            self.assertIsNotNone(target)
                            vp = res.core.viewport
                            start_stage = vp.screen_to_stage(640, 360)
                            self.assertAlmostEqual(target[0] - start_stage[0], 300.0 / vp.scale, delta=2.0)
                            self.assertAlmostEqual(target[1] - start_stage[1], 0.0, delta=0.5)

    def test_dpad_pointer_and_native_modes(self):
        # artemis-compat: dpad_mode=pointer => 0.75 * 600 for 0.5 s = 225 px.
        tl = Timeline().press(0, "dpad_right").release(500, "dpad_right")
        r = replay(self.artc, tl, 500, 60)
        self.assertAlmostEqual(r.distance_screen, 225.0, delta=0.5)
        # Aether: native navigation => native event, no cursor move.
        tl = Timeline().press(10, "dpad_right").release(200, "dpad_right")
        r = replay(self.aether, tl, 250, 60)
        self.assertEqual(r.distance_screen, 0.0)
        ev = r.adapter.native_events()
        self.assertIn(("dpad_right", True), [(e["action"], e["down"]) for e in ev])
        self.assertIn(("dpad_right", False), [(e["action"], e["down"]) for e in ev])

    # -- cursor ----------------------------------------------------------
    def test_cursor_hides_after_three_seconds(self):
        tl = Timeline().axis(0, lx=1.0).axis(500, lx=0.0)
        before = replay(self.aether, tl, 3499, 60)
        self.assertTrue(before.core.cursor_visible)
        at = replay(self.aether, tl, 3500, 60)
        self.assertFalse(at.core.cursor_visible)
        self.assertEqual(at.adapter.host_cursor_events[-1]["visible"], False)

    def test_only_one_cursor_owner(self):
        tl = Timeline().axis(0, lx=1.0).axis(500, lx=0.0)
        a = replay(self.aether, tl, 500, 60)
        b = replay(self.artc, tl, 500, 60)
        n = replay(self.native, tl, 500, 60)
        self.assertEqual(a.resolved.cursor_owner, "host")
        self.assertGreater(len(a.adapter.host_cursor_events), 0)
        self.assertTrue(a.adapter.host_cursor_events[-1]["visible"])
        self.assertEqual(b.resolved.cursor_owner, "game")
        self.assertEqual(b.adapter.host_cursor_events, [])  # host must not draw a second cursor
        self.assertTrue(b.core.cursor_visible)  # game-owned cursor state still tracked
        self.assertEqual(n.resolved.cursor_owner, "none")
        self.assertFalse(n.core.cursor_visible)
        self.assertEqual(n.adapter.pointer_moves(), [])

    def test_four_corners_letterbox_and_outside_clicks(self):
        # 4:3 stage: visible screen is x=160..1119, y=0..719; the pointer is
        # clamped to the game image, not to the 1280x720 black bars.
        artc = self.artc.with_stage(1024, 768)
        lu = Timeline().axis(0, lx=-1.0, ly=-1.0).axis(5000, lx=0.0, ly=0.0)
        r = replay(artc, lu, 5000, 60)
        self.assertEqual(r.final_screen, (160.0, 0.0))
        self.assertAlmostEqual(r.adapter.last_pointer_target()[0], 0.0, delta=1e-6)
        self.assertAlmostEqual(r.adapter.last_pointer_target()[1], 0.0, delta=1e-6)

        rd = Timeline().axis(0, lx=1.0, ly=1.0).axis(5000, lx=0.0, ly=0.0)
        r = replay(artc, rd, 5000, 60)
        self.assertEqual(r.final_screen, (1119.0, 719.0))
        tgt = r.adapter.last_pointer_target()
        self.assertAlmostEqual(tgt[0], 1022.9333333, places=5)
        self.assertAlmostEqual(tgt[1], 766.9333333, places=5)

        # Outside the viewport is never converted to a game click.
        adapter = artc.make_adapter()
        adapter.pointer_button(0, True, 100, 360)   # left black bar
        adapter.pointer_button(0, False, 100, 360)
        adapter.pointer_button(0, True, 1200, 360)  # right black bar
        self.assertEqual(adapter.pointer_buttons(), [])

    def test_window_resize_recomputes_viewport_and_reclamps_pointer(self):
        # Move right under the 1280x720-window (4:3 stage => x 160..1119),
        # then the window becomes 1024x768: the same stage fills 0..1023.
        artc = self.artc.with_stage(1024, 768)
        tl = Timeline().axis(0, lx=1.0).window(800, 1024, 768).axis(800, lx=0.0)
        r = replay(artc, tl, 800, 60)
        self.assertEqual(r.final_screen[0], 1023.0)
        self.assertEqual(r.final_screen[1], 360.0)
        self.assertEqual(r.core.viewport.screen_w, 1024)
        self.assertEqual(r.core.viewport.x, 0.0)
        self.assertEqual(r.core.viewport.w, 1024.0)

    # -- clicks ----------------------------------------------------------
    def test_click_is_exactly_one_down_up_pair_and_no_double_click(self):
        # Two short taps, both far shorter than a 20 Hz frame.
        tl = Timeline().press(10, "a").release(30, "a").press(100, "a").release(125, "a")
        for hz in (20, 30, 60, 120):
            with self.subTest(hz=hz):
                r = replay(self.aether, tl, 200, hz)
                downs = [e for e in r.adapter.pointer_buttons() if e["button"] == 0 and e["down"]]
                ups = [e for e in r.adapter.pointer_buttons() if e["button"] == 0 and not e["down"]]
                self.assertEqual(len(downs), 2)
                self.assertEqual(len(ups), 2)
                self.assertEqual(r.adapter.count("pointer_button", button=0), 4)
        # artemis gets exactly one left-button pair and stage coordinates.
        r = replay(self.artc, Timeline().press(10, "a").release(30, "a"), 100, 20)
        self.assertEqual(r.adapter.count("pointer_button", down=True, button=0), 1)
        self.assertEqual(r.adapter.count("pointer_button", down=False, button=0), 1)
        ev = r.adapter.pointer_buttons()[0]
        self.assertEqual(ev["space"], "stage")
        self.assertAlmostEqual(ev["target"][0], 512.0)
        self.assertAlmostEqual(ev["target"][1], 384.0)

    def test_a_is_confirm_b_is_back_on_pointer_hosts(self):
        tl = Timeline().press(10, "a").release(30, "a").press(100, "b").release(130, "b")
        r = replay(self.aether, tl, 200, 60)
        self.assertEqual(r.adapter.count("pointer_button", button=0, down=True), 1)
        self.assertEqual(r.adapter.count("pointer_button", button=1, down=True), 1)
        art = replay(self.artc, tl, 200, 60)
        self.assertEqual(art.adapter.count("pointer_button", button=0, down=True), 1)
        self.assertEqual(art.adapter.count("key", code=0x1B, down=True), 1)

    def test_native_adapter_never_loads_pointer(self):
        tl = Timeline().axis(0, lx=1.0, ly=0.0).axis(500, lx=0.0).press(10, "a").release(30, "a")
        r = replay(self.native, tl, 600, 60)
        self.assertEqual(r.adapter.pointer_moves(), [])
        self.assertEqual(r.adapter.pointer_buttons(), [])
        self.assertEqual(r.adapter.count("native", action="confirm", down=True), 1)
        self.assertEqual(r.adapter.count("native", action="confirm", down=False), 1)
        self.assertEqual(r.final_screen, (640.0, 360.0))
        self.assertFalse(r.core.cursor_visible)

    # -- exit chord ------------------------------------------------------
    def test_start_alone_is_preserved_for_hosts_that_bind_it(self):
        tl = Timeline().press(100, "start").release(250, "start")
        a = replay(self.aether, tl, 400, 60)
        self.assertEqual(a.adapter.count("pointer_button", button=1, down=True), 1)
        self.assertEqual(a.adapter.count("pointer_button", button=1, down=False), 1)
        self.assertEqual(a.adapter.exit_requests(), [])
        n = replay(self.native, tl, 400, 60)
        self.assertEqual(n.adapter.count("native", action="start", down=True), 1)
        self.assertEqual(n.adapter.count("native", action="start", down=False), 1)
        art = replay(self.artc, tl, 400, 60)
        # artemis-compat's host mapping intentionally leaves START unbound.
        self.assertEqual(art.adapter.pointer_buttons(), [])
        self.assertEqual(art.adapter.exit_requests(), [])

    def test_exit_chord_hold_600ms_once_at_all_rates(self):
        tl = chord_timeline(100, 800)
        for host_name, rcfg in (("aether", self.aether), ("artemis-compat", self.artc), ("native", self.native)):
            for hz in (20, 30, 60, 120):
                with self.subTest(host=host_name, hz=hz):
                    r = replay(rcfg, tl, 1000, hz)
                    self.assertEqual(len(r.adapter.exit_requests()), 1, f"{host_name}@{hz}Hz")
                    self.assertEqual(r.adapter.exit_requests()[0]["reason"], "normal_chord")
                    self.assertEqual(r.core.exit_request_count, 1)
                    # no single-key leak while the chord is held
                    self.assertEqual(r.adapter.pointer_buttons(), [], f"{host_name} leaked pointer button")
                    self.assertEqual(r.adapter.native_events(), [], f"{host_name} leaked native action")

    def test_exit_chord_short_press_does_not_fire(self):
        for hz in (20, 30, 60, 120):
            tl = Timeline().press(100, "select").press(100, "start").release(600, "select").release(600, "start")
            r = replay(self.aether, tl, 900, hz)
            self.assertEqual(r.adapter.exit_requests(), [], f"hz={hz}")
            self.assertEqual(r.adapter.pointer_buttons(), [])
            self.assertEqual(r.adapter.native_events(), [])

    def test_exit_chord_does_not_leak_start_when_start_pressed_first(self):
        tl = (
            Timeline()
            .press(100, "start")
            .press(150, "select")
            .release(800, "select")
            .release(800, "start")
        )
        r = replay(self.aether, tl, 1000, 60)
        self.assertEqual(len(r.adapter.exit_requests()), 1)
        self.assertEqual(r.adapter.pointer_buttons(), [])
        # second fresh chord after all released fires again, one request each
        tl2 = (
            Timeline()
            .press(100, "select").press(100, "start").release(200, "select").release(200, "start")
            .press(300, "select").press(300, "start").release(400, "select").release(400, "start")
        )
        # both are too short (<600ms)
        self.assertEqual(replay(self.aether, tl2, 500, 60).adapter.exit_requests(), [])

    def test_l1_select_start_cancels_adapter_exit_for_system(self):
        tl = chord_timeline(100, 800, extra_buttons=("l1",))
        for host_name, rcfg in (("aether", self.aether), ("native", self.native)):
            with self.subTest(host=host_name):
                r = replay(rcfg, tl, 1000, 60)
                self.assertEqual(r.adapter.exit_requests(), [])
                self.assertEqual(r.adapter.count("system_emergency"), 1)
                self.assertEqual(r.adapter.pointer_buttons(), [])
                self.assertEqual(r.adapter.native_events(), [])

    # -- focus / disconnect / suspend ------------------------------------
    def test_focus_loss_releases_all_and_requires_neutral_return(self):
        adapter = self.aether.make_adapter()
        core = InputCore(self.aether, adapter)
        core.set_axes(lx=1.0)
        core.button_down("a")
        core.button_down("x")  # key:0x20 (Space)
        core.advance(100)
        self.assertEqual(adapter.count("pointer_button", button=0, down=True), 1)
        self.assertEqual(adapter.count("key", code=0x20, down=True), 1)
        pos_before = core.pointer
        moves_before = adapter.count("pointer_move")

        core.set_focus(False)
        self.assertEqual(adapter.count("pointer_button", button=0, down=False), 1)
        self.assertEqual(adapter.count("key", code=0x20, down=False), 1)
        self.assertFalse(core.cursor_visible)
        self.assertFalse(core.active)
        self.assertTrue(core.blocked)

        # While unfocused, stick movement and clicks must not inject anything.
        core.advance(500)
        self.assertEqual(core.pointer, pos_before)
        self.assertEqual(adapter.count("pointer_move"), moves_before)
        core.button_down("b")
        self.assertEqual(adapter.count("pointer_button", button=1, down=True), 0)

        # Refocus while stick/button are still held: stay blocked until neutral.
        core.set_focus(True)
        self.assertTrue(core.blocked)
        core.advance(200)
        self.assertEqual(core.pointer, pos_before)
        core.button_up("b")
        core.button_up("a")
        core.button_up("x")
        core.set_axes(lx=0.0)
        core.advance(1)
        self.assertFalse(core.blocked)

        # After a clean neutral, a new movement is accepted normally.
        core.set_axes(lx=1.0)
        core.advance(100)
        self.assertAlmostEqual(core.pointer[0] - pos_before[0], 60.0, delta=0.1)

    def test_disconnect_and_suspend_release_and_gate_until_neutral(self):
        for action in ("disconnect", "suspend"):
            with self.subTest(action=action):
                adapter = self.aether.make_adapter()
                core = InputCore(self.aether, adapter)
                core.set_axes(lx=1.0)
                core.button_down("a")
                core.advance(100)
                pos = core.pointer
                key = "connected" if action == "disconnect" else "suspended"
                flag = False if action == "disconnect" else True
                getattr(core, "set_" + key)(flag)
                self.assertEqual(adapter.count("pointer_button", down=False), 1)
                self.assertTrue(core.blocked)
                self.assertEqual(core.pointer, pos)
                # keep the stick deflected while gated/offline
                getattr(core, "set_" + key)(not flag)
                self.assertTrue(core.blocked)
                core.advance(200)
                self.assertEqual(core.pointer, pos)
                core.set_axes(lx=0.0)
                core.button_up("a")
                core.advance(1)
                self.assertFalse(core.blocked)
                core.set_axes(lx=1.0)
                core.advance(100)
                self.assertGreater(core.pointer[0], pos[0])


if __name__ == "__main__":
    unittest.main()
