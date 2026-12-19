import json
import unittest
from pathlib import Path

from x55platform.config import (
    ConfigError,
    ConfigStore,
    deep_merge,
    validate_store,
)
from tests.helpers import mutate_json, read_json, temp_config, write_json


class BundledConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = ConfigStore()

    def test_bundled_config_is_valid_and_loaded(self):
        summary = validate_store(self.store)
        self.assertEqual(summary["schema_version"], 2)
        self.assertEqual(summary["supported_schema_versions"], [1, 2])
        self.assertEqual(summary["hosts"], 3)
        self.assertEqual(summary["games"], 3)
        self.assertEqual(summary["resolved_pairs"], 7)
        self.assertEqual(summary["save_roots"], 6)
        self.assertEqual(self.store.host_ids(), ["aether", "artemis-compat", "native-pad"])
        self.assertEqual(self.store.game_ids(), ["aikagi-2", "sakuranotoki", "sakuranouta10th"])

    def test_three_level_inheritance(self):
        r = self.store.resolve("aikagi-2", "artemis-compat")
        # defaults
        self.assertEqual(r.pointer["deadzone"], 0.16)
        self.assertEqual(r.pointer["curve_exponent"], 1.35)
        self.assertEqual(r.pointer["max_speed_px_s"], 600.0)
        # host
        self.assertEqual(r.adapter_id, "artemis-sim")
        self.assertEqual(r.lifecycle, "x55_run")
        self.assertEqual(r.input_mode, "internal_pointer")
        self.assertEqual(r.cursor_owner, "game")
        self.assertEqual(r.document["input"]["dpad_mode"], "pointer")
        # game override (nested display object merges with defaults/host)
        self.assertEqual(r.stage_size, (1024, 768))
        self.assertEqual(r.document["display"]["fit"], "contain")
        self.assertEqual(r.resource_path, "/storage/x55-tf2/x55-tf2-games/aikagi-2")
        self.assertEqual(r.save_root, "saves/aikagi-2/artemis-compat")

    def test_default_host_is_used(self):
        self.assertEqual(self.store.resolve("aikagi-2").host_id, "artemis-compat")
        self.assertEqual(self.store.resolve("sakuranotoki").host_id, "aether")
        self.assertEqual(self.store.resolve("sakuranouta10th").host_id, "aether")

    def test_same_game_has_isolated_save_roots_per_host(self):
        roots = []
        for host in ("artemis-compat", "aether", "native-pad"):
            roots.append(self.store.resolve("aikagi-2", host).require_save_root())
        self.assertEqual(len(roots), len(set(roots)))
        self.assertNotEqual(
            self.store.resolve("aikagi-2", "aether").require_save_root(),
            self.store.resolve("aikagi-2", "artemis-compat").require_save_root(),
        )

    def test_unknown_save_root_is_null_and_refuses_writes(self):
        r = self.store.resolve("sakuranouta10th", "artemis-compat")
        self.assertIsNone(r.save_root)
        with self.assertRaises(ConfigError) as cm:
            r.require_save_root()
        self.assertIn("unknown", str(cm.exception).lower())
        # Reading metadata is still allowed; the rule is only about writes.
        self.assertEqual(r.stage_size, (1920, 1080))
        self.assertIsNotNone(self.store.resolve("sakuranouta10th", "aether").require_save_root())

    def test_game_override_can_be_nested_without_losing_defaults(self):
        with temp_config() as cfg:
            p = cfg / "games" / "aikagi-2.json"
            def change(doc):
                doc["hosts"]["artemis-compat"]["overrides"] = {
                    "pointer": {"deadzone": 0.22},
                    "display": {"stage_size": [800, 600]},
                }
            mutate_json(p, change)
            store = ConfigStore(cfg)
            r = store.resolve("aikagi-2", "artemis-compat")
            self.assertEqual(r.pointer["deadzone"], 0.22)
            self.assertEqual(r.pointer["curve_exponent"], 1.35)  # sibling default kept
            self.assertEqual(r.pointer["max_speed_px_s"], 600.0)
            self.assertEqual(r.stage_size, (800, 600))
            self.assertEqual(r.adapter_id, "artemis-sim")  # host-owned, not overridden

    def test_deep_merge_arrays_replace_objects_merge(self):
        base = {"a": {"b": 1, "arr": [1, 2], "obj": {"x": 1, "y": 2}}}
        override = {"a": {"b": 2, "arr": [9], "obj": {"y": 3}}}
        got = deep_merge(base, override)
        self.assertEqual(got["a"]["b"], 2)
        self.assertEqual(got["a"]["arr"], [9])
        self.assertEqual(got["a"]["obj"], {"x": 1, "y": 3})
        # original not mutated
        self.assertEqual(base["a"]["b"], 1)

    def test_game_ids_not_folder_names(self):
        # Menu identity comes from config game_id, not the game directory.
        r = self.store.resolve("sakuranotoki", "aether")
        self.assertEqual(r.game_id, "sakuranotoki")
        self.assertTrue(r.resource_path.endswith("/sakuranotoki"))
        self.assertEqual(r.document["game_id"], "sakuranotoki")


class InvalidConfigTests(unittest.TestCase):
    def test_unknown_schema_version_in_defaults(self):
        with temp_config() as cfg:
            mutate_json(cfg / "defaults.json", lambda d: d.__setitem__("schema_version", 99))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("schema_version", str(cm.exception))

    def test_missing_schema_version_in_host(self):
        with temp_config() as cfg:
            mutate_json(cfg / "hosts" / "aether.json", lambda d: d.pop("schema_version"))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("schema_version", str(cm.exception))

    def test_duplicate_host_id(self):
        with temp_config() as cfg:
            a = read_json(cfg / "hosts" / "aether.json")
            write_json(cfg / "hosts" / "zz-duplicate.json", a)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("duplicate host_id", str(cm.exception))

    def test_host_filename_must_match_id(self):
        with temp_config() as cfg:
            a = read_json(cfg / "hosts" / "aether.json")
            a["host_id"] = "other-host"
            write_json(cfg / "hosts" / "different-name.json", a)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("does not match filename", str(cm.exception))

    def test_missing_host_reference(self):
        with temp_config() as cfg:
            p = cfg / "games" / "aikagi-2.json"
            def change(doc):
                doc["hosts"]["ghost"] = {
                    "resource_path": "/tmp/ghost", "save_root": None, "overrides": {}
                }
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("missing", str(cm.exception).lower())
            self.assertIn("ghost", str(cm.exception))

    def test_missing_default_host_entry(self):
        with temp_config() as cfg:
            mutate_json(cfg / "games" / "aikagi-2.json", lambda d: d.__setitem__("default_host", "ghost"))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("default_host", str(cm.exception))

    def test_unknown_adapter_is_rejected(self):
        with temp_config() as cfg:
            mutate_json(cfg / "hosts" / "aether.json", lambda d: d.__setitem__("adapter_id", "does-not-exist"))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("not registered", str(cm.exception))

    def test_config_cannot_define_executable_or_command(self):
        for key in ("executable", "command", "argv"):
            with self.subTest(key=key):
                with temp_config() as cfg:
                    mutate_json(cfg / "hosts" / "aether.json", lambda d, k=key: d.__setitem__(k, "/bin/sh"))
                    with self.assertRaises(ConfigError) as cm:
                        ConfigStore(cfg)
                    self.assertIn("must not define executables", str(cm.exception))

    def test_duplicate_action_sender_rejected(self):
        with temp_config() as cfg:
            p = cfg / "hosts" / "aether.json"
            def change(doc):
                doc["bindings"].append({"action": "confirm", "source": "r1", "emit": "pointer_left"})
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("duplicate action", str(cm.exception))

    def test_duplicate_source_rejected(self):
        with temp_config() as cfg:
            p = cfg / "hosts" / "aether.json"
            def change(doc):
                doc["bindings"].append({"action": "extra", "source": "a", "emit": "key:0x41"})
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("bound more than once", str(cm.exception))

    def test_reserved_select_or_l1_not_normal_binding(self):
        with temp_config() as cfg:
            p = cfg / "hosts" / "aether.json"
            def change(doc):
                doc["bindings"].append({"action": "quick", "source": "l1", "emit": "key:0x73"})
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("reserved", str(cm.exception))

    def test_native_host_cannot_emit_pointer_or_own_cursor(self):
        with temp_config() as cfg:
            p = cfg / "hosts" / "native-pad.json"
            def change(doc):
                doc["cursor"]["owner"] = "host"
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("native input_mode", str(cm.exception))

        with temp_config() as cfg:
            p = cfg / "hosts" / "native-pad.json"
            def change(doc):
                doc["bindings"].append({"action": "extra", "source": "r1", "emit": "pointer_left"})
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("must not emit pointer", str(cm.exception))

    def test_host_cursor_requires_adapter_support(self):
        with temp_config() as cfg:
            mutate_json(cfg / "hosts" / "artemis-compat.json", lambda d: d["cursor"].__setitem__("owner", "host"))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("cannot own a host-drawn cursor", str(cm.exception))

    def test_invalid_pointer_values(self):
        with temp_config() as cfg:
            mutate_json(cfg / "defaults.json", lambda d: d["pointer"].__setitem__("deadzone", 1.2))
            with self.assertRaises(ConfigError):
                ConfigStore(cfg)
        with temp_config() as cfg:
            mutate_json(cfg / "defaults.json", lambda d: d["pointer"].__setitem__("max_speed_px_s", 0))
            with self.assertRaises(ConfigError):
                ConfigStore(cfg)

    def test_missing_service_unit_for_existing_service(self):
        with temp_config() as cfg:
            mutate_json(cfg / "hosts" / "native-pad.json", lambda d: d.pop("service_unit"))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("service_unit", str(cm.exception))

    def test_duplicate_save_root_between_hosts_rejected(self):
        with temp_config() as cfg:
            p = cfg / "games" / "aikagi-2.json"
            def change(doc):
                doc["hosts"]["aether"]["save_root"] = doc["hosts"]["artemis-compat"]["save_root"]
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("duplicate save_root", str(cm.exception))

    def test_game_overrides_may_not_change_adapter_or_lifecycle(self):
        with temp_config() as cfg:
            p = cfg / "games" / "aikagi-2.json"
            def change(doc):
                doc["hosts"]["aether"]["overrides"]["adapter_id"] = "native-pad-sim"
            mutate_json(p, change)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("host-owned", str(cm.exception))

    def test_runemu_lifecycle_must_use_system_hotkey_and_no_duplicate_normal_exit(self):
        with temp_config() as cfg:
            a = read_json(cfg / "hosts" / "aether.json")
            a["host_id"] = "runemu-test"
            a["lifecycle"] = "runemu"
            a["exit_method"] = "sigterm"
            write_json(cfg / "hosts" / "runemu-test.json", a)
            # refer to it from a game so effective validation runs
            mutate_json(cfg / "games" / "aikagi-2.json", lambda d: d["hosts"].__setitem__(
                "runemu-test", {"resource_path": "/tmp/x", "save_root": None, "overrides": {}}
            ))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("runemu lifecycle", str(cm.exception))

        with temp_config() as cfg:
            a = read_json(cfg / "hosts" / "aether.json")
            a["host_id"] = "runemu-test"
            a["lifecycle"] = "runemu"
            a["exit_method"] = "system_hotkey"
            # normal_chord stays true from host file => duplicate exit sender
            write_json(cfg / "hosts" / "runemu-test.json", a)
            mutate_json(cfg / "games" / "aikagi-2.json", lambda d: d["hosts"].__setitem__(
                "runemu-test", {"resource_path": "/tmp/x", "save_root": None, "overrides": {}}
            ))
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("duplicate exit senders", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
