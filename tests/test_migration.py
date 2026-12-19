import copy
import json
import tempfile
import unittest
from pathlib import Path

from x55platform.config import (
    ConfigError,
    ConfigStore,
    migrate_config_dir,
    migrate_document,
    validate_store,
)
from tests.helpers import read_json, temp_config, write_json


def downgrade_to_v1(cfg: Path) -> None:
    """Turn a v2 config tree back into the legacy v1 shape (for migration tests)."""
    for p in [cfg / "defaults.json", *sorted((cfg / "hosts").glob("*.json")), *sorted((cfg / "games").glob("*.json"))]:
        doc = read_json(p)
        if "game_id" in doc:
            for entry in doc["hosts"].values():
                entry.pop("save_root_actual", None)
        doc["schema_version"] = 1
        write_json(p, doc)


class MigrationTests(unittest.TestCase):
    def test_v1_config_loads_and_migrates_in_memory(self):
        with temp_config() as cfg:
            downgrade_to_v1(cfg)
            # confirm the raw tree is really v1
            self.assertEqual(read_json(cfg / "defaults.json")["schema_version"], 1)
            self.assertNotIn("save_root_actual", read_json(cfg / "games" / "aikagi-2.json")["hosts"]["aether"])
            store = ConfigStore(cfg)
            summary = validate_store(store)
            self.assertEqual(summary["schema_version"], 2)
            self.assertEqual(summary["legacy_migrations"], 7)
            self.assertEqual(len(store.migrations), 7)
            r = store.resolve("aikagi-2", "aether")
            self.assertEqual(r.save_root_declared, "saves/aikagi-2/aether")
            self.assertIsNone(r.save_root_actual)
            self.assertFalse(r.save_root_verified)

    def test_migrate_config_dir_writes_valid_v2_copy_and_leaves_source(self):
        with temp_config() as cfg, tempfile.TemporaryDirectory(prefix="x55-migrate-") as d:
            downgrade_to_v1(cfg)
            source_before = {p.relative_to(cfg).as_posix(): p.read_bytes() for p in cfg.rglob("*.json")}
            out = Path(d) / "config-v2"
            summary = migrate_config_dir(cfg, out)
            self.assertEqual(summary["schema_version"], 2)
            self.assertEqual(summary["migrated_files"], 7)
            self.assertEqual(summary["migrated_from_v1"], 7)
            self.assertEqual(summary["hosts"], 3)
            self.assertEqual(summary["games"], 3)
            self.assertEqual(
                source_before,
                {p.relative_to(cfg).as_posix(): p.read_bytes() for p in cfg.rglob("*.json")},
                "source config tree must never be modified by migration",
            )
            self.assertEqual(read_json(out / "defaults.json")["schema_version"], 2)
            game = read_json(out / "games" / "aikagi-2.json")
            self.assertEqual(game["schema_version"], 2)
            self.assertIn("save_root_actual", game["hosts"]["aether"])
            self.assertIsNone(game["hosts"]["aether"]["save_root_actual"])
            # output is loadable and identical behavior
            store = ConfigStore(out)
            self.assertEqual(store.resolve("aikagi-2").host_id, "artemis-compat")

    def test_migrate_config_dir_does_not_overwrite_nonempty_without_flag(self):
        with temp_config() as cfg, tempfile.TemporaryDirectory(prefix="x55-migrate-") as d:
            out = Path(d) / "out"
            out.mkdir()
            (out / "keep.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(ConfigError) as cm:
                migrate_config_dir(cfg, out)
            self.assertIn("not empty", str(cm.exception))
            self.assertTrue((out / "keep.txt").exists())
            # overwrite only replaces owned JSON layout, not unrelated files
            summary = migrate_config_dir(cfg, out, overwrite=True)
            self.assertEqual(summary["schema_version"], 2)
            self.assertTrue((out / "keep.txt").exists())
        with temp_config() as cfg:
            with self.assertRaises(ConfigError):
                migrate_config_dir(cfg, cfg)

    def test_migrate_document_rejects_unknown_future_version(self):
        with self.assertRaises(ConfigError):
            migrate_document({"schema_version": 3})
        with self.assertRaises(ConfigError):
            migrate_document({"schema_version": True})
        # A host/default-shaped v1 doc has no hosts map but still migrates its
        # schema version to 2.
        self.assertEqual(migrate_document({"schema_version": 1})["schema_version"], 2)

    def test_migration_preserves_host_game_content(self):
        with temp_config() as cfg:
            downgrade_to_v1(cfg)
            orig_game = read_json(cfg / "games" / "aikagi-2.json")
            migrated = migrate_document(orig_game, "aikagi-2")
            self.assertEqual(migrated["schema_version"], 2)
            for h, entry in orig_game["hosts"].items():
                self.assertEqual(migrated["hosts"][h]["resource_path"], entry["resource_path"])
                self.assertEqual(migrated["hosts"][h]["save_root"], entry["save_root"])
                self.assertEqual(migrated["hosts"][h]["overrides"], entry["overrides"])
                self.assertIn("save_root_actual", migrated["hosts"][h])
            # idempotent for v2
            again = migrate_document(migrated, "aikagi-2")
            self.assertEqual(again, migrated)


if __name__ == "__main__":
    unittest.main()
