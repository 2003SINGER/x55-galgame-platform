import unittest

from x55platform.viewport import Viewport


class ViewportTests(unittest.TestCase):
    def test_1280x720_fullscreen(self):
        vp = Viewport.fit_stage(1280, 720)
        self.assertAlmostEqual(vp.scale, 1.0)
        self.assertEqual((vp.x, vp.y, vp.w, vp.h), (0.0, 0.0, 1280.0, 720.0))
        self.assertEqual(vp.screen_to_stage(0, 0), (0.0, 0.0))
        self.assertEqual(vp.screen_to_stage(640, 360), (640.0, 360.0))
        self.assertIsNotNone(vp.screen_to_stage(1279, 719))
        self.assertIsNone(vp.screen_to_stage(1280, 719))
        self.assertIsNone(vp.screen_to_stage(640, 720))

    def test_1024x768_letterbox(self):
        vp = Viewport.fit_stage(1024, 768)
        self.assertAlmostEqual(vp.scale, 0.9375)
        self.assertEqual(vp.x, 160.0)
        self.assertEqual(vp.y, 0.0)
        self.assertEqual(vp.w, 960.0)
        self.assertEqual(vp.h, 720.0)
        # Closed visible pixel range is 160..1119 horizontally.
        self.assertFalse(vp.contains_screen(159, 100))
        self.assertTrue(vp.contains_screen(160, 0))
        self.assertTrue(vp.contains_screen(1119, 719))
        self.assertFalse(vp.contains_screen(1120, 0))
        self.assertIsNone(vp.screen_to_stage(100, 100))
        self.assertIsNone(vp.screen_to_stage(1200, 100))
        # Screen -> stage -> screen round trip.
        sx, sy = 640.0, 360.0
        st = vp.screen_to_stage(sx, sy)
        self.assertIsNotNone(st)
        self.assertAlmostEqual(st[0], 512.0)
        self.assertAlmostEqual(st[1], 384.0)
        self.assertAlmostEqual(vp.stage_to_screen(*st)[0], sx)
        # 300 screen px = 320 stage px here.
        end = vp.screen_to_stage(940, 360)
        self.assertAlmostEqual(end[0] - st[0], 320.0)
        self.assertAlmostEqual(vp.right, 1119.0)

    def test_1920x1080_fullscreen(self):
        vp = Viewport.fit_stage(1920, 1080)
        self.assertAlmostEqual(vp.scale, 2.0 / 3.0)
        self.assertEqual((vp.x, vp.y, vp.w, vp.h), (0.0, 0.0, 1280.0, 720.0))
        self.assertAlmostEqual(vp.screen_to_stage(640, 360)[0], 960.0)
        self.assertAlmostEqual(vp.screen_to_stage(640, 360)[1], 540.0)
        self.assertAlmostEqual(vp.screen_to_stage(940, 360)[0] - 960.0, 450.0)

    def test_corners_and_clamp(self):
        vp = Viewport.fit_stage(1024, 768)
        self.assertEqual(vp.clamp_screen(-500, 9000), (160.0, 719.0))
        self.assertEqual(vp.clamp_screen(5000, -5), (1119.0, 0.0))
        left, top, right, bottom = vp.stage_visible_bounds()
        self.assertAlmostEqual(left, 0.0)
        self.assertAlmostEqual(top, 0.0)
        self.assertAlmostEqual(right, 1022.9333333333333, places=6)
        self.assertAlmostEqual(bottom, 766.9333333333333, places=6)
        # The full-screen 16:9/16:10-stage cases have no bars.
        for w, h in ((1280, 720), (1920, 1080)):
            v = Viewport.fit_stage(w, h)
            self.assertIsNotNone(v.screen_to_stage(0, 0))
            self.assertIsNotNone(v.screen_to_stage(1279, 719))
            self.assertIsNotNone(v.screen_to_stage(640, 360))
        # A 16:10 stage is also letterboxed in the 16:9 output.
        v = Viewport.fit_stage(1280, 800)
        self.assertIsNone(v.screen_to_stage(0, 0))
        self.assertIsNotNone(v.screen_to_stage(640, 360))

    def test_window_resize_recomputes_view(self):
        base = Viewport.fit_stage(1024, 768, 1280, 720)
        resized = base.resized_window(1024, 768)
        # 4:3 stage in a 4:3 window fills the output with no bars.
        self.assertAlmostEqual(resized.scale, 1.0)
        self.assertEqual((resized.x, resized.y, resized.w, resized.h), (0.0, 0.0, 1024.0, 768.0))
        # Resizing back keeps the same stage.
        back = resized.resized_window(1280, 720)
        self.assertEqual(back.stage_w, base.stage_w)
        self.assertEqual((back.x, back.y, back.w, back.h), (160.0, 0.0, 960.0, 720.0))

    def test_reject_stretch_and_bad_dimensions(self):
        with self.assertRaises(ValueError):
            Viewport.fit_stage(1024, 768, fit="stretch")
        with self.assertRaises(ValueError):
            Viewport.fit_stage(0, 768)


if __name__ == "__main__":
    unittest.main()
