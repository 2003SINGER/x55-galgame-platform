import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path

from tools import rocknix_readonly_audit as audit

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "rocknix_readonly_audit.py"


class ReadonlyAuditToolTests(unittest.TestCase):
    def test_all_planned_commands_are_allowlisted_readonly(self):
        planned = audit.planned_commands()
        self.assertGreaterEqual(len(planned), 10)
        for spec in planned:
            argv = spec["argv"]
            self.assertTrue(audit.is_readonly_command(argv), spec)
            low = " ".join(argv).lower()
            for forbidden in (" start ", " stop ", " restart ", " enable ", " disable ",
                              " exec ", " kill", " systemd-run", " rm ", " chmod ", " tee ", " sudo "):
                self.assertNotIn(forbidden, " " + low + " ", spec)
        # Mutating commands are rejected even if someone later tries to pass them.
        for bad in (
            ["systemctl", "start", "games.slice"],
            ["systemctl", "stop", "games.slice"],
            ["systemctl", "restart", "games.slice"],
            ["swaymsg", "exec", "rm -rf /"],
            ["swaymsg", "workspace", "2"],
            ["kill", "123"],
            ["rm", "-rf", "/storage/x"],
            ["systemd-run", "--scope", "/bin/true"],
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "50%"],
            ["df", "-h", "/storage; rm"],
        ):
            self.assertFalse(audit.is_readonly_command(bad), bad)

    def test_dry_run_subprocess_reports_plan_without_collecting(self):
        p = subprocess.run(
            [sys.executable, str(SCRIPT), "--dry-run"],
            cwd=str(ROOT), text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertTrue(data["dry_run"])
        self.assertTrue(data["readonly"])
        self.assertTrue(data["commands_pass_allowlist"])
        self.assertGreaterEqual(len(data["planned_commands"]), 10)
        self.assertNotIn("commands", data)  # nothing collected/run
        self.assertTrue(any("systemctl" in c["argv"][0] for c in data["planned_commands"]))
        self.assertIn("forbidden_examples", data)

    def test_safe_collection_on_windows_does_not_fail_without_linux_paths(self):
        p = subprocess.run(
            [sys.executable, str(SCRIPT), "--no-commands", "--no-watch", "--no-processes"],
            cwd=str(ROOT), text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["audit_schema_version"], 1)
        self.assertTrue(data["readonly"])
        self.assertEqual(data["commands"], {})
        self.assertEqual(data["processes"], [])
        self.assertEqual(data["watched"], {})
        self.assertIn("system_files", data)
        self.assertIn("host", data)

    def test_source_has_no_shell_or_os_system_or_state_changes(self):
        src = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("shell=True", src)
        self.assertNotIn("os.system(", src)
        self.assertNotIn("os.popen(", src)
        self.assertNotIn("subprocess.Popen", src)
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, {"system", "popen", "remove", "unlink", "rename"})
        # Only the user-supplied report path is written, never system state.
        self.assertIn("Path(args.output).write_text", src)

    def test_report_file_output(self):
        import tempfile

        with tempfile.TemporaryDirectory(prefix="x55-audit-") as d:
            out = Path(d) / "audit.json"
            p = subprocess.run(
                [sys.executable, str(SCRIPT), "--no-commands", "--no-watch", "--no-processes", "--output", str(out)],
                cwd=str(ROOT), text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(out.exists())
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(data["readonly"])
            self.assertEqual(p.stdout, "")


if __name__ == "__main__":
    unittest.main()
