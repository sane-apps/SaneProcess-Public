#!/usr/bin/env python3
"""Exercise real project installs in throwaway directories. Uses only the standard library."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
INIT = ROOT / "scripts/init.sh"
BASE = {"AGENTS.md"}
SHARED = {".agents/skills/sane-change/SKILL.md"}
GROK = {".grok/skills/sane-change/SKILL.md"}
CLAUDE = {
    "CLAUDE.md", ".claude/skills/sane-change/SKILL.md", ".claude/settings.json",
    ".claude/saneprocess/guard.rb", ".claude/saneprocess/hooks/core/command_words.rb",
    ".claude/saneprocess/hooks/core/hook_payload.rb",
}
CLIENTS = {"generic": BASE, "codex": BASE | SHARED, "grok": BASE | SHARED | GROK, "cursor": BASE | SHARED,
           "claude": BASE | CLAUDE, "all": BASE | SHARED | GROK | CLAUDE}
RUBY = bool(shutil.which("ruby"))


def snapshot(root):
    return {str(p.relative_to(root)): (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
            for p in root.rglob("*") if p.is_file()}


class InstallerTest(unittest.TestCase):
    def setUp(self):
        working = tempfile.TemporaryDirectory()
        self.addCleanup(working.cleanup)
        self.work = Path(working.name)
        self.project = self.work / "user's demo [1] $x"
        self.project.mkdir()
        self.home = self.work / "home"
        self.home.mkdir()
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "LC_ALL": "C",
                    "TMPDIR": str(self.work)}

    def cli(self, *args, directory=None, status=0, text="", init=INIT):
        rc = subprocess.run([str(init), *args], input=text, text=True, capture_output=True, env=self.env,
                            cwd=directory or self.project, timeout=12)
        self.assertEqual(rc.returncode, status, f"{args}: {rc.stdout} {rc.stderr}")
        return rc.stdout + rc.stderr

    def test_clients_dry_run_install_verify_and_repeat(self):
        for name, expected in CLIENTS.items():
            if not RUBY and name in ("all", "claude"):
                continue
            with self.subTest(client=name):
                target = self.project / name
                target.mkdir()
                args = ["--client", name, "--target", str(target)]
                preview = self.cli(*args, "--dry-run")
                self.assertEqual({line.split(None, 1)[1] for line in preview.splitlines()
                                  if line.startswith("ADD ")}, expected)
                self.cli(*args, "--check", status=1)
                self.assertEqual(list(target.iterdir()), [])
                self.cli(*args)
                installed = snapshot(target)
                self.assertEqual(set(installed), expected)
                self.assertEqual((target / "AGENTS.md").read_bytes(), (ROOT / "templates/AGENTS_TEMPLATE.md").read_bytes())
                for path in expected:
                    if path.endswith("SKILL.md"):
                        self.assertEqual((target / path).read_bytes(), (ROOT / "skills/sane-change/SKILL.md").read_bytes())
                        self.assertTrue((target / path).read_text().startswith("---\nname: sane-change\n"))
                self.cli("--" + name, "--check", directory=target)
                self.assertIn("added 0 file(s)", self.cli(*args))
                self.assertEqual(snapshot(target), installed)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_interactive_and_invalid_options(self):
        for args in (("--client", "other"), ("--client",), ("--target",), ("--dry-run", "--check"),
                     ("--unknown",), ("--force",), ("--interactive",), ("--target", "no-such-project")):
            self.cli(*args, status=1)
        self.assertIn("--target", self.cli("--help"))
        self.assertEqual(list(self.project.iterdir()), [])
        self.cli("--interactive", text="5\n")
        self.assertEqual(set(snapshot(self.project)), BASE)

    def test_no_gems_target_code_or_client_binaries(self):
        # A target Gemfile is executable code, even during a dependency check.
        (self.project / "Gemfile").write_text('File.write("oops", "evaluated")\n')
        tools = self.work / "tools"
        tools.mkdir()
        for command in ("ruby", "gem", "bundle", "brew", "claude", "codex", "ssh", "curl", "git", "python3"):
            tripwire = tools / command
            tripwire.write_text('#!/bin/sh\necho "$0" >> "$HOME/called"\nexit 7\n')
            tripwire.chmod(0o755)
        self.env["PATH"] = str(tools) + os.pathsep + self.env["PATH"]
        self.cli("--generic")
        self.cli("--codex")
        self.cli("--grok")
        self.cli("--grok", "--check")
        self.assertFalse((self.project / "oops").exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_missing_hook_runtime_does_not_leave_partial_install(self):
        tools = self.work / "tools"
        tools.mkdir()
        for name in ("cmp", "cat", "ln", "mktemp", "mkdir", "unlink"):
            (tools / name).symlink_to(shutil.which(name))
        self.env["PATH"] = str(tools)
        self.assertIn("Ruby", self.cli("--claude", status=1))
        self.assertEqual(list(self.project.iterdir()), [])
        self.cli("--codex")

    def test_preserves_existing_rules_and_reports_unverified_content(self):
        path = self.project / "AGENTS.md"
        path.write_text("# Project policy\n")
        before = snapshot(self.project)
        self.assertIn("KEEP", self.cli("--generic"))
        self.assertIn("custom", self.cli("--generic", "--check", status=1))
        self.cli("--generic", "--force", status=1)
        self.assertEqual(snapshot(self.project), before)
        path.write_text(path.read_text() + (ROOT / "templates/AGENTS_TEMPLATE.md").read_text())
        self.cli("--generic", "--check")

    def test_home_and_client_directories_are_never_project_targets(self):
        # Running an absolute installer from the home directory is an easy mistake.
        for mode in CLIENTS:
            with self.subTest(client=mode):
                self.assertIn("home", self.cli("--" + mode, directory=self.home, status=1))
                self.cli("--" + mode, "--target", str(self.project / ".." / "home"), status=1)
        alias = self.work / "alias-home"
        alias.symlink_to(self.home)
        self.env["HOME"] = str(alias)
        self.cli("--target", str(self.home), status=1)
        self.assertEqual(list(self.home.iterdir()), [])
        for name in (".codex", ".claude", ".grok", ".agents", ".cursor"):
            config = self.home / name
            config.mkdir()
            self.cli("--generic", "--target", str(config), status=1)
            self.assertEqual(list(config.iterdir()), [])
        self.env["CODEX_HOME"] = str(self.project)
        self.cli("--generic", status=1)
        self.assertEqual(list(self.project.iterdir()), [])

    @unittest.skipUnless(RUBY, "Claude checks need Ruby")
    def test_claude_import_needs_its_own_line(self):
        self.cli("--claude")
        path = self.project / "CLAUDE.md"
        for text in ("@AGENTS.md.backup", "An example @AGENTS.md", "# @AGENTS.md"):
            path.write_text(text + "\n")
            self.assertIn("custom", self.cli("--claude", "--check", status=1))
        path.write_text("\n".join(["# User rules", "", "@AGENTS.md", "# Custom", ""]))
        self.cli("--claude", "--check")

    def test_missing_skill_and_conflicts_are_preflighted(self):
        skill = self.project / next(iter(SHARED))
        skill.parent.mkdir(parents=True)
        self.cli("--codex", "--check", status=1)
        skill.write_text("my own skill")
        before = snapshot(self.project)
        self.assertIn("CONFLICT", self.cli("--codex", status=1))
        self.assertEqual(snapshot(self.project), before)
        self.assertFalse((self.project / "AGENTS.md").exists())

    def test_missing_source_before_any_write(self):
        source = self.work / "incomplete"
        (source / "scripts").mkdir(parents=True)
        (source / "templates").mkdir()
        shutil.copy2(ROOT / "scripts" / "portable_init.sh" if (ROOT / "scripts" / "portable_init.sh").exists()
                     else INIT, source / "scripts/init.sh")
        shutil.copy2(ROOT / "templates/AGENTS_TEMPLATE.md", source / "templates")
        self.assertIn("missing", self.cli("--codex", init=source / "scripts/init.sh", status=1))
        self.assertEqual(list(self.project.iterdir()), [])

    def test_refuses_target_file_directory_and_dangling_symlinks(self):
        outside = self.work / "outside"
        outside.mkdir()
        (outside / "file").write_text("keep")
        for index, (mode, link, dest) in enumerate([("--generic", "AGENTS.md", outside / "file"),
                                                    ("--generic", "AGENTS.md", outside / "absent"),
                                                    ("--codex", ".agents", outside),
                                                    ("--grok", ".agents/skills", outside),
                                                    ("--grok", ".grok", outside),
                                                    ("--claude", ".claude", outside)]):
            case = self.project / str(index)
            path = case / link
            path.parent.mkdir(parents=True)
            path.symlink_to(dest)
            before = snapshot(case)
            self.cli(mode, directory=case, status=1)
            self.assertTrue(path.is_symlink())
            self.assertEqual(before, snapshot(case))
        alias = self.work / "alias"
        alias.symlink_to(outside)
        self.cli("--generic", "--target", str(alias) + "/", status=1)
        self.assertEqual(set(snapshot(outside)), {"file"})
        self.assertEqual((outside / "file").read_text(), "keep")

    def test_non_regular_destinations_are_not_opened(self):
        (self.project / ".agents").write_text("plain")
        self.cli("--codex", status=1)
        self.assertFalse((self.project / "AGENTS.md").exists())
        os.mkfifo(self.project / "AGENTS.md")
        self.cli("--generic", status=1)

    def test_interruption_can_resume_without_overwriting(self):
        tools = self.work / "tools"
        tools.mkdir()
        real = shutil.which("ln")
        stop = tools / "ln"
        stop.write_text(f'#!/bin/sh\ncase "$2" in .agents/*) exit 1 ;; esac\nexec "{real}" "$@"\n')
        stop.chmod(0o755)
        path = self.env["PATH"]
        self.env["PATH"] = str(tools) + os.pathsep + path
        self.cli("--codex", status=1)
        before = snapshot(self.project)
        self.assertEqual(set(before), BASE)
        self.env["PATH"] = path
        self.cli("--codex")
        self.cli("--codex", "--check")
        self.assertEqual(before["AGENTS.md"], snapshot(self.project)["AGENTS.md"])

    @unittest.skipUnless(RUBY, "Claude checks need Ruby")
    def test_custom_settings_no_execution_or_overwrites(self):
        config = self.project / ".claude/settings.json"
        config.parent.mkdir()
        for data in ("{}", "{broken", "[]", '{"hooks":{},"hooks":{}}', '{"disableAllHooks":true}',
                     '{"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"touch OOPS"}]}]}}'):
            config.write_text(data)
            before = snapshot(self.project)
            self.cli("--all", status=1)
            self.assertEqual(snapshot(self.project), before)
            self.assertEqual(list(self.home.iterdir()), [])

    @unittest.skipUnless(RUBY, "Claude checks need Ruby")
    def test_merged_registration_and_damaged_hook(self):
        settings = self.project / ".claude/settings.json"
        settings.parent.mkdir()
        obj = json.loads((ROOT / "templates/claude-settings.json").read_text())
        obj["permissions"] = {"deny": ["Read(./.env)"]}
        obj["hooks"]["PreToolUse"].append({"hooks": [{"type": "command", "command": "touch OOPS"}]})
        settings.write_text(json.dumps(obj, separators=(",", ":")))
        before = snapshot(self.project)
        self.cli("--claude")
        self.cli("--claude", "--check")
        self.assertEqual(before[".claude/settings.json"], snapshot(self.project)[".claude/settings.json"])
        self.assertFalse((self.project / "OOPS").exists())
        guard = self.project / ".claude/saneprocess/guard.rb"
        guard.write_text('File.write("OOPS", "executed")')
        self.cli("--claude", "--check", status=1)
        self.cli("--claude", status=1)
        self.assertFalse((self.project / "OOPS").exists())

    @unittest.skipUnless(RUBY, "Claude checks need Ruby")
    def test_default_installed_hook_with_real_command_and_no_other_events(self):
        self.cli()
        self.assertEqual(set(snapshot(self.project)), CLIENTS["all"])
        settings = json.loads((self.project / ".claude/settings.json").read_text())
        self.assertEqual(list(settings), ["hooks"])
        self.assertEqual(list(settings["hooks"]), ["PreToolUse"])
        command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.env["CLAUDE_PROJECT_DIR"] = str(self.project)
        before = snapshot(self.project)
        for payload, expected in [
            ({"tool_name": "Bash", "tool_input": {"command": "pwd"}}, 0),
            ({"tool_name": "Bash", "tool_input": {"command": "git reset --hard"}}, 2),
            ({"tool_name": "Edit", "tool_input": {"file_path": ".env"}}, 2),
        ]:
            result = subprocess.run(["/bin/sh", "-c", command], cwd=self.home, env=self.env,
                                    input=json.dumps(payload), capture_output=True, text=True, timeout=8)
            self.assertEqual(result.returncode, expected, result.stderr)
            self.assertEqual(result.stdout, "")
            if expected:
                self.assertIn("blocked", result.stderr)
            else:
                self.assertEqual(result.stderr, "")
        self.assertEqual(snapshot(self.project), before)
        self.assertEqual(list(self.home.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
