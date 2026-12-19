import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from x55platform.config import ConfigError, ConfigStore, validate_store
from x55platform.paths import (
    PathResolver,
    identities_conflict,
    normalize_logical_path,
    paths_overlap,
    validate_declared_vs_actual,
)
from tests.helpers import mutate_json, temp_config, write_json


def set_host_fields(cfg: Path, game: str, host: str, **fields):
    def change(doc):
        doc["hosts"][host].update(fields)
    mutate_json(cfg / "games" / f"{game}.json", change)


class PathNormalizationUnitTests(unittest.TestCase):
    def test_normalize_trailing_dot_dot_and_backslash(self):
        base = "saves/aikagi-2/artemis-compat"
        for raw in (
            "saves/aikagi-2/artemis-compat/",
            "saves/aikagi-2/./artemis-compat",
            "saves/aikagi-2/x/../artemis-compat",
            "saves//aikagi-2//artemis-compat",
            "saves\\aikagi-2\\artemis-compat",
            " saves/not-trimmed ",  # spaces are part of POSIX filename, preserved
        ):
            with self.subTest(raw=raw):
                got = normalize_logical_path(raw)
                if raw.startswith(" "):
                    self.assertEqual(got, " saves/not-trimmed ")
                else:
                    self.assertEqual(got, base)
        self.assertEqual(normalize_logical_path("/storage/a/../b/"), "/storage/b")
        self.assertEqual(normalize_logical_path("./"), ".")
        self.assertEqual(normalize_logical_path("a/.."), ".")
        with self.assertRaises(ValueError):
            normalize_logical_path("")
        with self.assertRaises(ValueError):
            normalize_logical_path("   ")

    def test_overlap(self):
        self.assertTrue(paths_overlap("saves/game", "saves/game"))
        self.assertTrue(paths_overlap("saves/game", "saves/game/host"))
        self.assertTrue(paths_overlap("saves/game/host", "saves/game"))
        self.assertTrue(paths_overlap("/storage/saves", "/storage/saves/x"))
        self.assertFalse(paths_overlap("saves/game-a", "saves/game-ab"))
        self.assertFalse(paths_overlap("saves/game/aether", "saves/game/artemis"))

    def test_resolver_canonical_identity(self):
        r = PathResolver()
        a = r.identity("saves/x/./y/")
        b = r.identity("saves/x/z/../y")
        self.assertEqual(a.canonical, "saves/x/y")
        self.assertEqual(a.canonical, b.canonical)
        self.assertEqual(identities_conflict(a, b), (True, "duplicate"))

        c = r.identity("saves/X/y")
        conflict, why = identities_conflict(a, c)
        self.assertTrue(conflict)
        self.assertEqual(why, "case_collision")

        parent = r.identity("saves/x")
        conflict, why = identities_conflict(a, parent)
        self.assertTrue(conflict)
        self.assertEqual(why, "overlap")

    def test_virtual_symlinks_resolve(self):
        r = PathResolver(virtual_symlinks={"saves/game/link": "saves/game/real"})
        a = r.identity("saves/game/link")
        b = r.identity("saves/game/real/")
        self.assertEqual(a.canonical, "saves/game/real")
        self.assertTrue(a.alias_applied)
        conflict, why = identities_conflict(a, b)
        self.assertTrue(conflict)
        self.assertEqual(why, "duplicate")
        # Chained aliases
        r2 = PathResolver(virtual_symlinks={"saves/a": "saves/b", "saves/b": "saves/c"})
        self.assertEqual(r2.identity("saves/a/sub").canonical, "saves/c/sub")

    def test_declared_vs_actual(self):
        r = PathResolver()
        same = validate_declared_vs_actual(r.identity("saves/a/"), r.identity("saves/./a"))
        self.assertEqual(same, (True, None))
        mismatch = validate_declared_vs_actual(r.identity("saves/a"), r.identity("saves/b"))
        self.assertEqual(mismatch[0], False)
        self.assertEqual(mismatch[1], "mismatch")
        overlap = validate_declared_vs_actual(r.identity("saves/a"), r.identity("saves/a/child"))
        self.assertEqual(overlap, (False, "overlap"))


class SavePathConfigTests(unittest.TestCase):
    def test_equivalent_save_root_variants_are_rejected(self):
        variants = (
            "saves/aikagi-2/artemis-compat/",
            "saves/aikagi-2/./artemis-compat",
            "saves/aikagi-2/x/../artemis-compat",
            "saves//aikagi-2//artemis-compat",
            "saves\\aikagi-2\\artemis-compat",
        )
        for variant in variants:
            with self.subTest(variant=variant):
                with temp_config() as cfg:
                    set_host_fields(cfg, "aikagi-2", "aether", save_root=variant)
                    with self.assertRaises(ConfigError) as cm:
                        ConfigStore(cfg)
                    msg = str(cm.exception)
                    self.assertIn("duplicate save_root", msg)
                    self.assertIn("aikagi-2/aether", msg)
                    self.assertIn("aikagi-2/artemis-compat", msg)

    def test_overlapping_save_roots_rejected(self):
        with temp_config() as cfg:
            set_host_fields(cfg, "aikagi-2", "aether", save_root="saves/aikagi-2/")
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("overlap save_root", str(cm.exception))
        with temp_config() as cfg:
            # Parent of a root from another game also conflicts globally.
            set_host_fields(cfg, "sakuranotoki", "aether", save_root="saves/aikagi-2/aether/child")
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("overlap save_root", str(cm.exception))

    def test_case_collision_rejected(self):
        with temp_config() as cfg:
            set_host_fields(cfg, "aikagi-2", "aether", save_root="saves/AIKAGI-2/artemis-compat")
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("case_collision save_root", str(cm.exception))

    def test_declared_only_still_allowed_but_not_write_cleared(self):
        store = ConfigStore()
        r = store.resolve("aikagi-2", "aether")
        self.assertEqual(r.save_root_declared, "saves/aikagi-2/aether")
        self.assertIsNone(r.save_root_actual)
        self.assertFalse(r.save_root_verified)
        self.assertEqual(r.require_save_root(), r.save_root_declared)
        with self.assertRaises(ConfigError):
            r.require_verified_save_root()

    def test_actual_matching_declared_after_normalization_is_verified(self):
        with temp_config() as cfg:
            set_host_fields(
                cfg, "aikagi-2", "aether",
                save_root="saves/aikagi-2/aether/",
                save_root_actual="saves/aikagi-2/x/../aether",
            )
            store = ConfigStore(cfg)
            r = store.resolve("aikagi-2", "aether")
            self.assertTrue(r.save_root_verified)
            self.assertEqual(r.require_verified_save_root(), "saves/aikagi-2/x/../aether")
            summary = validate_store(store)
            self.assertEqual(summary["verified_save_roots"], 1)
            self.assertEqual(summary["unverified_save_roots"], 5)
            rows = { (x["game_id"], x["host_id"]): x for x in store.path_audit() }
            row = rows[("aikagi-2", "aether")]
            self.assertEqual(row["status"], "verified")
            self.assertEqual(row["declared_canonical"], "saves/aikagi-2/aether")
            self.assertEqual(row["actual_canonical"], "saves/aikagi-2/aether")

    def test_actual_mismatch_or_overlap_rejected(self):
        for actual, reason in (
            ("saves/aikagi-2/aether-actual", "mismatch"),
            ("saves/aikagi-2", "overlap"),
            ("saves/aikagi-2/aether/sub", "overlap"),
        ):
            with self.subTest(actual=actual):
                with temp_config() as cfg:
                    set_host_fields(cfg, "aikagi-2", "aether", save_root_actual=actual)
                    with self.assertRaises(ConfigError) as cm:
                        ConfigStore(cfg)
                    msg = str(cm.exception)
                    self.assertIn("declared vs actual inconsistent", msg)
                    self.assertIn(reason, msg)

    def test_actual_of_one_host_conflicting_with_other_declared(self):
        with temp_config() as cfg:
            # Declare a different logical root but claim engine writes into artemis' root.
            set_host_fields(
                cfg, "aikagi-2", "aether",
                save_root="saves/aikagi-2/aether-logical",
                save_root_actual="saves/aikagi-2/artemis-compat/",
            )
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg)
            self.assertIn("declared vs actual inconsistent", str(cm.exception))

    def test_virtual_symlink_alias_conflict_rejected(self):
        with temp_config() as cfg:
            resolver = PathResolver(
                virtual_symlinks={"saves/aikagi-2/aether": "saves/aikagi-2/artemis-compat"}
            )
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg, path_resolver=resolver)
            self.assertIn("duplicate save_root", str(cm.exception))

    def test_virtual_symlink_declared_vs_actual_consistent(self):
        with temp_config() as cfg:
            set_host_fields(
                cfg, "aikagi-2", "aether",
                save_root="saves/aikagi-2/aether-link",
                save_root_actual="saves/aikagi-2/aether-real",
            )
            resolver = PathResolver(
                virtual_symlinks={"saves/aikagi-2/aether-link": "saves/aikagi-2/aether-real"}
            )
            store = ConfigStore(cfg, path_resolver=resolver)
            r = store.resolve("aikagi-2", "aether")
            self.assertTrue(r.save_root_verified)
            row = next(x for x in store.path_audit() if x["game_id"] == "aikagi-2" and x["host_id"] == "aether")
            self.assertEqual(row["declared_canonical"], "saves/aikagi-2/aether-real")
            self.assertEqual(row["actual_canonical"], "saves/aikagi-2/aether-real")

    def test_real_filesystem_junction_resolves_duplicate(self):
        """Use an NTFS directory junction (no admin required) as a real symlink-ish alias."""
        with temp_config() as cfg, tempfile.TemporaryDirectory(prefix="x55-junction-") as d:
            base = Path(d)
            real = base / "saves" / "aikagi-2" / "artemis-compat"
            real.mkdir(parents=True)
            link = base / "saves" / "aikagi-2" / "aether"
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(real)],
                capture_output=True, text=True,
            )
            if proc.returncode != 0 or not link.exists():
                self.skipTest("directory junction creation is not available")
            resolver = PathResolver(base_dir=base)
            with self.assertRaises(ConfigError) as cm:
                ConfigStore(cfg, path_resolver=resolver)
            msg = str(cm.exception)
            self.assertIn("duplicate save_root", msg)
            self.assertIn("aikagi-2/aether", msg)
            self.assertIn("aikagi-2/artemis-compat", msg)


if __name__ == "__main__":
    unittest.main()
