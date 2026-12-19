import unittest

from x55platform.adapters import ADAPTER_CLASSES, BaseSimAdapter, register_adapter
from x55platform.config import ConfigStore
from x55platform.replay import Timeline, chord_timeline, horizontal_move_timeline, replay
from tests.helpers import mutate_json, read_json, temp_config, write_json


class EchoNativeAdapter(BaseSimAdapter):
    """Test-only new-engine adapter: native gamepad input, no pointer."""

    adapter_id = "echo-native-sim"
    supports_host_cursor = False
    pointer_space = "screen"


class ExtensionTests(unittest.TestCase):
    def test_add_game_only_by_adding_config(self):
        """A new game for an existing host is one new JSON file; core untouched."""
        with temp_config() as cfg:
            game = {
                "schema_version": 1,
                "game_id": "new-imouto-test",
                "name": "新游戏（仅配置示例）",
                "default_host": "aether",
                "hosts": {
                    "aether": {
                        "resource_path": "/storage/x55-tf2/x55-tf2-games/new-imouto-test",
                        "save_root": "saves/new-imouto-test/aether",
                        "overrides": {"display": {"stage_size": [1600, 900]}},
                    }
                },
            }
            write_json(cfg / "games" / "new-imouto-test.json", game)
            store = ConfigStore(cfg)
            self.assertIn("new-imouto-test", store.game_ids())
            r = store.resolve("new-imouto-test")
            self.assertEqual(r.game_id, "new-imouto-test")
            self.assertEqual(r.host_id, "aether")
            self.assertEqual(r.stage_size, (1600, 900))
            # Inherited defaults + host values still apply with no core change.
            self.assertEqual(r.pointer["max_speed_px_s"], 600.0)
            self.assertEqual(r.pointer["deadzone"], 0.16)
            self.assertEqual(r.cursor_owner, "host")
            res = replay(r, horizontal_move_timeline(500, 1.0), 500, 60)
            self.assertAlmostEqual(res.screen_delta[0], 300.0, delta=2.0)

    def test_switch_same_game_between_hosts_keeps_identity_isolates_saves(self):
        store = ConfigStore()
        art = store.resolve("aikagi-2", "artemis-compat")
        aet = store.resolve("aikagi-2", "aether")
        # menu/game identity is stable
        self.assertEqual(art.game_id, aet.game_id)
        self.assertEqual(art.document["game_id"], aet.document["game_id"])
        self.assertEqual(art.game["name"], aet.game["name"])
        self.assertEqual(art.resource_path, aet.resource_path)
        # host adapter and viewport change without touching the game record
        self.assertEqual(art.adapter_id, "artemis-sim")
        self.assertEqual(aet.adapter_id, "aether-sim")
        self.assertEqual(art.stage_size, (1024, 768))
        self.assertEqual(aet.stage_size, (1280, 720))
        # saves are isolated by host out of the box
        self.assertNotEqual(art.save_root, aet.save_root)
        self.assertNotEqual(art.require_save_root(), aet.require_save_root())
        # same physical click lands in different coordinate spaces by adapter.
        click = Timeline().press(10, "a").release(30, "a")
        ra = replay(art, click, 100, 60)
        re = replay(aet, click, 100, 60)
        self.assertEqual(ra.adapter.pointer_buttons()[0]["space"], "stage")
        self.assertEqual(re.adapter.pointer_buttons()[0]["space"], "screen")
        self.assertAlmostEqual(ra.adapter.pointer_buttons()[0]["target"][0], 512.0)
        self.assertAlmostEqual(re.adapter.pointer_buttons()[0]["target"][0], 640.0)

    def test_add_new_engine_with_new_adapter_no_core_change(self):
        before = set(ADAPTER_CLASSES)
        register_adapter(EchoNativeAdapter)
        try:
            with temp_config() as cfg:
                host = {
                    "schema_version": 1,
                    "host_id": "echo-native",
                    "adapter_id": "echo-native-sim",
                    "lifecycle": "x55_run",
                    "input_mode": "native",
                    "exit_method": "sigterm",
                    "display": {"stage_size": [1280, 720], "fit": "contain"},
                    "cursor": {"owner": "none", "hide_after_ms": 3000, "shape": "none"},
                    "input": {"dpad_mode": "native_nav"},
                    "exit": {"normal_chord": True},
                    "bindings": [
                        {"action": "confirm", "source": "a", "emit": "native:confirm"},
                        {"action": "back", "source": "b", "emit": "native:cancel"},
                        {"action": "start", "source": "start", "emit": "native:start"},
                    ],
                }
                write_json(cfg / "hosts" / "echo-native.json", host)

                def add_to_game(doc):
                    doc["hosts"]["echo-native"] = {
                        "resource_path": doc["hosts"]["aether"]["resource_path"],
                        "save_root": "saves/aikagi-2/echo-native",
                        "overrides": {},
                    }

                mutate_json(cfg / "games" / "aikagi-2.json", add_to_game)
                store = ConfigStore(cfg)
                r = store.resolve("aikagi-2", "echo-native")
                self.assertEqual(r.adapter_id, "echo-native-sim")
                self.assertEqual(r.input_mode, "native")
                self.assertIsInstance(r.make_adapter(), EchoNativeAdapter)
                # Native adapter: no virtual mouse, no cursor, native actions still work.
                tl = (
                    Timeline()
                    .axis(0, lx=1.0, ly=0.0).axis(300, lx=0.0, ly=0.0)
                    .press(10, "a").release(40, "a")
                )
                res = replay(r, tl, 350, 60)
                self.assertEqual(res.adapter.pointer_moves(), [])
                self.assertEqual(res.adapter.pointer_buttons(), [])
                self.assertFalse(res.core.cursor_visible)
                self.assertEqual(res.adapter.count("native", action="confirm", down=True), 1)
                self.assertEqual(res.core.pointer, (640.0, 360.0))
                # Exit policy, focus guard etc. are inherited unchanged.
                e = replay(r, chord_timeline(100, 800), 1000, 60)
                self.assertEqual(len(e.adapter.exit_requests()), 1)
        finally:
            for key in list(ADAPTER_CLASSES):
                if key not in before:
                    del ADAPTER_CLASSES[key]

    def test_new_host_can_reuse_existing_adapter_only_with_config(self):
        """A new native gamepad host can reuse native-pad-sim without new code."""
        with temp_config() as cfg:
            host = read_json(cfg / "hosts" / "native-pad.json")
            host["host_id"] = "native-pad-second"
            host["service_unit"] = "x55-native-second.service"
            write_json(cfg / "hosts" / "native-pad-second.json", host)

            def add_to_game(doc):
                doc["hosts"]["native-pad-second"] = {
                    "resource_path": doc["hosts"]["native-pad"]["resource_path"],
                    "save_root": "saves/aikagi-2/native-pad-second",
                    "overrides": {},
                }

            mutate_json(cfg / "games" / "aikagi-2.json", add_to_game)
            store = ConfigStore(cfg)
            r = store.resolve("aikagi-2", "native-pad-second")
            self.assertEqual(r.adapter_id, "native-pad-sim")
            res = replay(r, Timeline().axis(0, lx=1.0).axis(100, lx=0.0).press(10, "a").release(30, "a"), 200, 60)
            self.assertEqual(res.adapter.pointer_moves(), [])
            self.assertEqual(res.adapter.count("native", action="confirm", down=True), 1)


if __name__ == "__main__":
    unittest.main()
