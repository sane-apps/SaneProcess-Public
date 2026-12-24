#!/usr/bin/env python3
"""Tests for scripts/ctx.py (refs, outline, def, run). No network, no model calls."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ctx  # noqa: E402

SWIFT = """import SwiftUI

/// Brand palette.
struct Palette {
    let name: String

    init(name: String) {
        self.name = name
    }

    func color(for key: String) -> Color {
        if key == "a" {
            return .red
        }
        return .blue
    }
}

protocol Named {
    var name: String { get }
}

extension Palette: Named {}
"""

RUBY = """module Tools
  class Runner
    def run(args)
      args.each do |a|
        puts a
      end
    end

    def self.build = new
  end
end
"""

PYTHON = """import os


class Box:
    def open(self):
        return 1

    async def close(self):
        if True:
            return 2


def helper(x):
    # note
    return x
"""

MD = """# Title
intro
## One
```
# not a heading
```
text
## Two
more
"""

SHELL = """#!/bin/bash
usage() {
  echo hi
}
function main {
  usage
}
"""


class CtxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        original_log_dir = ctx.LOG_DIR
        self.addCleanup(setattr, ctx, "LOG_DIR", original_log_dir)
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        p = self.dir / name
        p.write_text(text)
        return p

    def names(self, path):
        return {(d["kind"], d["name"]): (d["start"], d["end"], d["parent"]) for d in ctx.outline(path)}

    def test_swift_outline_ranges_and_parents(self):
        got = self.names(self.write("a.swift", SWIFT))
        self.assertEqual(got[("struct", "Palette")][:2], (4, 17))
        self.assertEqual(got[("init", "init")], (7, 9, "Palette"))
        self.assertEqual(got[("func", "color")], (11, 16, "Palette"))
        self.assertEqual(got[("protocol", "Named")][:2], (19, 21))
        self.assertEqual(got[("extension", "Palette")][:2], (23, 23))

    def test_swift_computed_properties_but_not_stored(self):
        src = "struct V: View {\n    let a: Int = 1\n    var b: Int\n    private var body: some View {\n        Text(\"x\")\n    }\n}\n"
        got = self.names(self.write("v.swift", src))
        self.assertEqual(got[("var", "body")], (4, 6, "V"))
        self.assertNotIn(("var", "b"), got)

    def test_ruby_outline_end_matching_and_endless_method(self):
        got = self.names(self.write("a.rb", RUBY))
        self.assertEqual(got[("module", "Tools")][:2], (1, 11))
        self.assertEqual(got[("class", "Runner")][:2], (2, 10))
        self.assertEqual(got[("def", "run")], (3, 7, "Runner"))
        self.assertEqual(got[("def", "self.build")][:2], (9, 9))

    @unittest.skipUnless(shutil.which("git"), "reference scan needs Git")
    def test_refs_only_counts_tracked_text_across_repo(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir)}
        script = str(Path(ctx.__file__).resolve())
        here = self.dir / "nested"
        here.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("app.py", "call(value)\ncall(private_value)\n")
        self.write("notes\none.md", "call(here)\n")
        self.write("nested/test.py", "other[value]\n")
        self.write("data.bin", "\0call(here)\n")
        subprocess.run(["git", "add", "."], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("ignored.py", "call(example)\n")

        def refs(*args):
            return subprocess.run([sys.executable, "-IB", script, "refs", *args], cwd=here,
                                  env=env, capture_output=True, text=True, timeout=10)
        result = refs("call(", "other[")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3 tracked files, 4 matching lines", result.stdout)
        self.assertIn("nested/test.py", result.stdout)
        self.assertIn("notes\\none.md", result.stdout)
        self.assertNotIn("private_value", result.stdout)
        self.assertNotIn("ignored.py", result.stdout)
        self.assertNotIn("data.bin", result.stdout)
        self.assertIn("1 file omitted", refs("call(", "--limit", "1").stdout)
        self.assertEqual(refs("unmatched").returncode, 1)
        self.assertEqual(refs("a\nb").returncode, 2)

    def test_refs_counts_matches_separate_lookups_in_one_git_scan(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir)}
        for args in (["init", "-q"], ["config", "grep.lineNumber", "true"],
                     ["config", "grep.column", "true"]):
            subprocess.run(["git", *args], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("a\nb:\x1b.md", "ababa aba private_detail\nbab\n--dash \x1b[0m\n")
        self.write("c", "aba\nbeta;$(echo) café\n")
        self.write("binary", "\x00aba\n")
        self.write(".gitignore", "ignored\n")
        self.write("ignored", "aba\n")
        subprocess.run(["git", "add", "."], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("untracked", "aba\n")
        self.write("c", "aba\nbeta;$(echo) café\naba")
        terms = ["aba", "bab", "ababa", "aba", "--dash", "\x1b[0m", "beta;$(echo)", "café"]
        expected = {"aba": [2, 3], "bab": [1, 2], "ababa": [1, 1], "--dash": [1, 1],
                    "\x1b[0m": [1, 1], "beta;$(echo)": [1, 1], "café": [1, 1]}
        env.update(GIT_DIR=str(self.dir / ".git"), GIT_WORK_TREE=str(self.dir))
        with mock.patch.dict(os.environ, env, clear=True):
            stdout = io.StringIO()
            with mock.patch("subprocess.Popen", wraps=subprocess.Popen) as git, contextlib.redirect_stdout(stdout):
                self.assertEqual(ctx.main(["refs", "--counts", "--", *terms]), 0)
            git.assert_called_once()
            data = json.loads(stdout.getvalue())
            self.assertEqual(data["counts"], expected)
            self.assertEqual(data["missing"], [])
            self.assertEqual(data["fields"], ["files", "lines"])
            self.assertEqual(len(stdout.getvalue().splitlines()), 1)
            self.assertNotIn("private_detail", stdout.getvalue())
            self.assertNotIn("\x1b", stdout.getvalue())
            self.assertNotIn(".md", stdout.getvalue())
            for term, (files, lines) in data["counts"].items():
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    self.assertEqual(ctx.main(["refs", "--", term]), 0)
                self.assertTrue(stdout.getvalue().startswith(f"{files} tracked files, {lines} matching lines "))

    def test_refs_filters_answer_locally_with_one_scan(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir)}
        subprocess.run(["git", "init", "-q"], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("one", "aba aba --dash\naba\nab\nsecret\n")
        self.write("two", "ab --dash\n")
        subprocess.run(["git", "add", "."], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("ignored", "absent\n")
        terms = ["ab", "absent", "aba", "--dash", "b", "ab", "absent", "void"]
        env.update(GIT_DIR=str(self.dir / ".git"), GIT_WORK_TREE=str(self.dir))
        with mock.patch.dict(os.environ, env, clear=True):
            for mode, expected in [
                (["--min-files", "2"], ["ab", "--dash", "b"]),
                (["--min-lines", "4"], ["ab", "b"]),
                (["--min-lines", "2"], ["ab", "aba", "--dash", "b"]),
                (["--min-files", "3"], []), (["--missing"], ["absent", "void"]),
            ]:
                out = io.StringIO()
                with mock.patch("subprocess.Popen", wraps=subprocess.Popen) as git, contextlib.redirect_stdout(out):
                    self.assertEqual(ctx.main(["refs", *mode, "--", *terms]), 0)
                git.assert_called_once()
                self.assertEqual(json.loads(out.getvalue()), expected)

    def test_refs_filters_reject_bad_input_and_unavailable_git(self):
        for args in [("--min-files", "0"), ("--min-lines", "-1"), ("--min-lines", "1.1"),
                     ("--missing", "--counts"), ("--min-files", "2", "--limit", "1"),
                     ("--min-lines", "2", "--min-files", "1"), ("--missing",)]:
            result = subprocess.run([sys.executable, "-IB", ctx.__file__, "refs", *args, "--", "absent"],
                                    cwd=self.dir, env={"PATH": str(self.dir), "HOME": str(self.dir)},
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            if args != ("--missing",):
                self.assertNotIn("search incomplete", result.stderr)

    def test_refs_scan_limits_workers_under_pressure(self):
        with mock.patch("os.cpu_count", return_value=8):
            with mock.patch("os.getloadavg", return_value=(6, 0, 0)):
                self.assertEqual(ctx._scan_threads(), 1)
            with mock.patch("os.getloadavg", return_value=(0, 0, 0)):
                self.assertEqual(ctx._scan_threads(), 6)
            with mock.patch("os.getloadavg", side_effect=OSError):
                self.assertEqual(ctx._scan_threads(), 1)

    def test_refs_counts_common_paths_keep_dots_literal_and_count_overlaps(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir)}
        subprocess.run(["git", "init", "-q"], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("one", "x.y.z x.y.z\nxAyBz\n" * 1000 + "x.y\n--dash\n")
        self.write("two", "y.z\nsrc/aXb\n")
        subprocess.run(["git", "add", "."], cwd=self.dir, env=env, check=True, capture_output=True)
        terms = ["x.y", "y.z", "x.y.z", "x.y", "--dash", "src/a.b"]
        for extra in [[], ["q" * 1025], ["x.*"]]:
            result = subprocess.run([sys.executable, "-IB", ctx.__file__, "refs", "--counts", "--", *terms, *extra],
                                    cwd=self.dir, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 1, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["counts"], {"x.y": [1, 1001], "y.z": [2, 1001], "x.y.z": [1, 1000],
                                              "--dash": [1, 1]})
            self.assertEqual(data["missing"], ["src/a.b", *extra])

    def test_refs_counts_groups_missing_terms_and_rejects_partial_results(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir)}
        script = str(Path(ctx.__file__).resolve())

        def run(*terms):
            return subprocess.run([sys.executable, "-IB", script, "refs", "--counts", "--", *terms],
                                  cwd=self.dir, env=env, capture_output=True, text=True, timeout=10)

        result = run("absent")
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        subprocess.run(["git", "init", "-q"], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write("tracked", "found\n")
        subprocess.run(["git", "add", "."], cwd=self.dir, env=env, check=True, capture_output=True)
        for terms, expected in [([], {}), (["found"], {"found": [1, 1]})]:
            result = run("a", *terms, "b", "a")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["missing"], ["a", "b"])
            self.assertEqual(json.loads(result.stdout)["counts"], expected)
        for bad in ["a\nb", "\r", ""]:
            result = run("found", bad)
            self.assertEqual((result.returncode, result.stdout), (2, ""))

        # A Git warning after a valid hit, an error exit, or a short record invalidates the entire batch.
        env["PATH"] = str(self.dir) + os.pathsep + env["PATH"]
        for ending in ["echo sensitive >&2", "exit 2", "printf short", "exit 1", "printf 'file\\000other\\n'"]:
            self.write("git", "#!/bin/sh\nprintf 'file\\000found\\n'\n" + ending + "\n").chmod(0o700)
            result = run("found")
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            self.assertNotIn("sensitive", result.stderr)

    def test_refs_counts_handles_long_lines_and_embedded_nuls_in_tracked_text(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir)}
        subprocess.run(["git", "init", "-q"], cwd=self.dir, env=env, check=True, capture_output=True)
        self.write(".gitattributes", "text* diff\nskip -diff\n")
        self.write("text\nfile", "left " + "x" * 150000 + "\0right\n" + "left right\n" * 10000)
        self.write("skip", "left right\n")
        subprocess.run(["git", "add", "."], cwd=self.dir, env=env, check=True, capture_output=True)
        subdir = self.dir / "nested"
        subdir.mkdir()
        result = subprocess.run([sys.executable, "-IB", ctx.__file__, "refs", "--counts", "left", "right"],
                                cwd=subdir, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["counts"], {"left": [1, 10001], "right": [1, 10001]})
        self.assertLess(len(result.stdout), 200)

    def test_refs_counts_cancels_timeout_without_printing_results(self):
        stdout = io.StringIO()
        with mock.patch("select.select", side_effect=TimeoutError), contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ctx.main(["refs", "--counts", "term"]), 2)
        self.assertEqual(stdout.getvalue(), "")

    def test_ruby_closers_shared_across_incomplete_declarations(self):
        p = self.write("draft.rb", "module M\n\tdef one\n\t  end\n\tend.call\n\tdef two\n\tend # done\n"
                                   "\tdef three = 3\n\tdef unfinished\n    # last line\n  class Missing\n    body\n")
        with mock.patch.object(ctx, "_ruby_closers", wraps=ctx._ruby_closers) as index:
            rows = ctx.outline(p)
        self.assertEqual(index.call_count, 1)
        self.assertEqual([(d["name"], d["end"]) for d in rows],
                         [("M", 1), ("one", 4), ("two", 6), ("three", 7), ("unfinished", 9), ("Missing", 11)])

    def test_python_outline_indent_ranges(self):
        got = self.names(self.write("a.py", PYTHON))
        self.assertEqual(got[("class", "Box")][:2], (4, 10))
        self.assertEqual(got[("def", "close")], (8, 10, "Box"))
        self.assertEqual(got[("def", "helper")][:2], (13, 15))

    def test_markdown_skips_fenced_code(self):
        got = self.names(self.write("a.md", MD))
        self.assertEqual(got[("#", "Title")][:2], (1, 9))
        self.assertEqual(got[("##", "One")][:2], (3, 7))
        self.assertNotIn(("#", "not a heading"), got)

    def test_shell_functions(self):
        got = self.names(self.write("a.sh", SHELL))
        self.assertEqual(got[("function", "usage")][:2], (2, 4))
        self.assertEqual(got[("function", "main")][:2], (5, 7))

    def test_lookup_uses_one_snapshot_per_file_and_refreshes_on_next_call(self):
        p = self.write("edit.py", "def first():\n    pass\n")
        for command, name, text in [("outline", "first", "def first():\r\n    pass\r\n"),
                                    ("def", "second", "def second():\n    pass")]:
            p.write_bytes(text.encode())
            out = io.StringIO()
            with mock.patch.object(Path, "open", wraps=p.open) as opened, contextlib.redirect_stdout(out):
                args = [command, str(p)] + ([name] if command == "def" else [])
                self.assertEqual(ctx.main(args), 0)
            self.assertEqual(opened.call_count, 1)
            self.assertIn(f"def {name}", out.getvalue())
            if command == "outline":
                self.assertIn("(2 lines)", out.getvalue())

    def test_multi_file_def_matches_separate_calls_and_keeps_worst_status(self):
        first = str(self.write("one file.py", PYTHON))
        second = str(self.write("two.rb", RUBY))
        absent = str(self.dir / "missing.py")

        def lookup(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ctx.main(["def", *args, "--max-lines", "2"])
            return code, out.getvalue(), err.getvalue()

        groups = [[first, "Box.open", "helper"], [second, "Runner.run", "self.build"],
                  [first, "helper", "helper", "elp"], [absent, "anything"], [second, "run"]]
        for count, status in ((2, 0), (3, 1), (5, 2)):
            expected = [lookup(*g) for g in groups[:count]]
            argv = groups[0] + [word for g in groups[1:count] for word in ["--also", *g]]
            code, out, err = lookup(*argv)
            self.assertEqual(code, status)
            self.assertEqual(out, "".join(row[1] for row in expected))
            self.assertEqual(err, "".join(row[2] for row in expected))

    def test_multi_file_def_rejects_incomplete_groups_before_reading(self):
        with mock.patch.object(ctx, "_read_lines") as reader:
            for extra in (["--also"], ["--also", "other.py"], ["--also", "other.py", "--also", "b", "c"]):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                    ctx.main(["def", str(Path(ctx.__file__)), "main", *extra])
                self.assertEqual(exc.exception.code, 2)
            reader.assert_not_called()

    def test_definition_index_keeps_instance_and_class_methods_in_file_order(self):
        p = self.write("order.rb", "class C\n  def self.run = 1\n  def run = 2\n  def self.run = 3\nend\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ctx.main(["def", str(p), "C.run", "self.run"]), 0)
        lines = [s.strip() for s in out.getvalue().splitlines() if s.startswith("== ")]
        self.assertEqual([s.split(":")[-1].split()[0] for s in lines], ["2-2", "3-3", "4-4", "2-2", "4-4"])

    def test_named_lookup_skips_ranges_for_unrelated_siblings(self):
        p = self.write("many.py", "".join(f"def task_{i}():\n    pass\n" for i in range(800)))
        out = io.StringIO()
        with mock.patch.object(ctx, "find_end", wraps=ctx.find_end) as end, contextlib.redirect_stdout(out):
            self.assertEqual(ctx.main(["def", str(p), "task_41", "task_777"]), 0)
        self.assertEqual(end.call_count, 2)
        self.assertIn("task_41()", out.getvalue())
        self.assertIn("task_777()", out.getvalue())

    def test_selective_ranges_still_find_parents_near_names_and_ruby_fallback(self):
        p = self.write("missing.rb", "class A\n  def found\n  def other\nend\ndef more_found = 1\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ctx.main(["def", str(p), "A.found", "oun"]), 1)
        self.assertIn(":2-2 def found (in A)", out.getvalue())
        self.assertIn("(close: found, more_found)", out.getvalue())
        self.assertNotIn("def other", out.getvalue())

    def test_crossing_ranges_keep_all_containers_until_their_end(self):
        # Incomplete Ruby can produce intersecting ranges. A ends before B,
        # yet contains a and x. B is a's nearest parent and also contains b.
        p = self.write("edit.rb", "class A\n  class B\n    def a = 1\n def x = 2\nend\n"
                                  "    def b = 3\n  end\n  def c")
        rows = ctx.outline(p)
        self.assertEqual([d["parent"] for d in rows], ["", "", "B", "A", "B", ""])
        self.assertEqual(rows[2], {"start": 3, "end": 3, "indent": 4, "kind": "def", "name": "a", "parent": "B"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ctx.main(["outline", str(p)]), 0)
        self.assertEqual(out.getvalue(), f"{p} (8 lines)\n"
                         "      1-5     class A\n      2-7     class B\n      3-3         def a\n"
                         "      4-4       def x\n      6-6       def b\n      8-8     def c\n")

    def test_flat_outline_drops_expired_ranges(self):
        # Count lookups instead of timings. Increasing the number of siblings
        # should not repeatedly inspect declarations that have already ended.
        reads = 0

        class Row(dict):
            def __getitem__(self, key):
                nonlocal reads
                reads += 1
                return super().__getitem__(key)

        rows = [Row(start=i, end=i + 1, indent=0, name=f"fn{i}") for i in range(1, 1025, 2)]
        self.assertEqual(ctx._nesting(rows), [0] * len(rows))
        self.assertTrue(all(row["parent"] == "" for row in rows))
        self.assertLess(reads, 10 * len(rows))

    def test_failed_run_collapses_repeated_lines_once(self):
        with mock.patch.object(ctx, "collapse", wraps=ctx.collapse) as folded:
            summary = ctx.summarize("error 1\nerror 2\nend\n", 1, 0, Path("log"), 1, 5)
        self.assertIn("2x error 1", summary)
        self.assertTrue(summary.endswith("  end"))
        self.assertEqual(folded.call_count, 1)

    def test_def_selects_type_method_with_doc_comment(self):
        p = self.write("a.swift", SWIFT)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ctx.main(["def", str(p), "Palette.color", "Palette"])
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn(":11-16 func color (in Palette)", out)
        self.assertIn(":3-17 struct Palette", out)  # doc comment on line 3 included
        self.assertIn("    15          return .blue", out)

    def test_def_missing_name_suggests_and_fails(self):
        p = self.write("a.py", PYTHON)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ctx.main(["def", str(p), "hel"])
        self.assertEqual(rc, 1)
        self.assertIn("close: helper", buf.getvalue())

    def test_def_long_body_is_trimmed_with_sed_hint(self):
        body = "def big():\n" + "".join(f"    x{i} = {i}\n" for i in range(300))
        p = self.write("b.py", body)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ctx.main(["def", str(p), "big", "--max-lines", "30"])
        out = buf.getvalue()
        self.assertIn("271 lines omitted; sed -n", out)
        self.assertLess(len(out.splitlines()), 40)

    def test_run_status_only_sends_streams_nowhere_and_preserves_return_code(self):
        ctx.LOG_DIR = self.dir / "not-created"
        for mode, result in (("0", 0), ("7", 7), ("timeout", 124)):
            script = ("import os, sys, time; print('dummy-out'); print('dummy-err',file=sys.stderr); "
                      "assert not os.isatty(1) and os.path.samestat(os.fstat(1), os.stat(os.devnull)); "
                      "time.sleep(4) if sys.argv[1]=='timeout' else sys.exit(int(sys.argv[1]))")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = ctx.main(["run", "--status-only", "--timeout", "1", "--", sys.executable, "-c", script, mode])
            self.assertEqual(rc, result)
            self.assertNotIn("dummy", out.getvalue())
            self.assertIn("output suppressed", out.getvalue())
            self.assertIn(f"exit {result}", out.getvalue())
        self.assertFalse(ctx.LOG_DIR.exists())

    def test_run_protects_piped_and_logged_output_without_changing_child_env(self):
        ctx.LOG_DIR = self.dir / "logs"
        script = """import os, sys, time
s = os.environ["TEST_ACCESS_TOKEN"]
assert s == "dummy-value-in-env"
print("normal progress 7")
print("error: inherited " + s)
print("Authorization: Bearer dummy-auth")
print("credential " + "dummy-person" + chr(64) + "example.invalid")
print('{"license_key": "dummy-license-long"}')
print("client_" + "secret: dummy-derived")
print("password=" + "dummy-other")
print("X-Api-Key: dummy-header")
print("secret_key=" + "dummy-parameter")
print("--token dummy-argument")
print("Authorization: Basic dummy-encoded")
print(chr(27)+"[31mBearer "+chr(27)+"[0mdummy-color")
print("-"*5+"BEGIN TEST PRIVATE KEY"+"-"*5)
print("dummy-body")
print("-"*5+"END TEST PRIVATE KEY"+"-"*5)
print("a"*65532+"dummy-value", end="", flush=True)
time.sleep(0.01)
print("-in-env", flush=True)
print("stderr survives", file=sys.stderr)
print("plain error: " + s)
sys.exit(8)
"""
        for opts in (["--no-log"], []):
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"TEST_ACCESS_TOKEN": "dummy-value-in-env"}), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = ctx.main(["run", *opts, "--", sys.executable, "-c", script])
            self.assertEqual(rc, 8)
            files = list(ctx.LOG_DIR.glob("*.log"))
            self.assertEqual(len(files), 0 if opts else 1)
            for text in [out.getvalue()] + [p.read_text() for p in files]:
                self.assertIn("stderr survives", text)
                self.assertIn("[REDACTED]", text)
                self.assertNotIn("dummy-", text)
                self.assertNotIn("example.invalid", text)
                self.assertIn("normal progress 7", text)

    def test_run_bounded_capture_keeps_first_error_last_group_and_unicode(self):
        ctx.LOG_DIR = self.dir / "logs"
        script = """import os,sys
print("error: missing widget",flush=True)
block=b"build 47\\r\\n"*5000
for _ in range(100): os.write(1,block)
os.write(1,"\\nerror: missing widget\\rfinal ✓".encode())
sys.exit(9)
"""
        for opts in ([], ["--no-log"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = ctx.main(["run", "--tail", "3", *opts, "--", sys.executable, "-c", script])
            self.assertEqual(rc, 9)
            self.assertIn("500,004 lines", out.getvalue())
            self.assertIn("2x error: missing widget", out.getvalue())
            self.assertTrue(out.getvalue().rstrip().endswith("final ✓"))
            self.assertLess(len(out.getvalue()), 500)
        saved, = ctx.LOG_DIR.glob("*.log")
        self.assertEqual(saved.read_text().count("build 47\n"), 500000)

    def test_run_drops_one_huge_line_then_recovers(self):
        ctx.LOG_DIR = self.dir / "logs"
        out = io.StringIO()
        cmd = "print('never-copy-'+'x'*3000000);print('end of check')"
        with contextlib.redirect_stdout(out):
            rc = ctx.main(["run", "--", sys.executable, "-c", cmd])
        self.assertEqual(rc, 0)
        saved, = ctx.LOG_DIR.glob("*.log")
        for text in (out.getvalue(), saved.read_text()):
            self.assertNotIn("never-copy-", text)
            self.assertIn("oversized line omitted", text)
            self.assertIn("end of check", text)
            self.assertLess(len(text), 500)

    def test_interrupted_cli_stops_only_its_process_group_even_in_status_only_mode(self):
        import fcntl
        import signal
        import time

        code = """import fcntl, os, pathlib, sys, time
path = pathlib.Path(sys.argv[1])
with path.open("w") as f:
    fcntl.flock(f, fcntl.LOCK_EX)
    f.write(str(os.getpgrp()))
    f.flush()
    time.sleep(15)
"""
        for sig, options in ((signal.SIGTERM, ["--status-only"]), (signal.SIGINT, ["--no-log"])):
            ready = self.dir / ("held-" + str(sig))
            args = [sys.executable, "-IB", ctx.__file__, "run", *options, "--", sys.executable, "-c", code, str(ready)]
            runner = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 5
                while not (ready.is_file() and ready.stat().st_size):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.02)
                runner.send_signal(sig)
                out, err = runner.communicate(timeout=4)
                self.assertEqual(runner.returncode, 128 + sig)
                self.assertNotIn(b"Traceback", err)
                with ready.open() as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                if runner.poll() is None:
                    runner.kill()
                if ready.is_file() and ready.stat().st_size:
                    with ready.open() as f:
                        try:
                            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            group = int(f.read())
                            self.assertGreater(group, 1)
                            self.assertNotEqual(group, os.getpgrp())
                            os.killpg(group, signal.SIGKILL)
                runner.communicate(timeout=4)

    def test_run_child_exits_but_pipe_remains_held(self):
        out = io.StringIO()
        script = "import os,time; print('ready',flush=True); time.sleep(8) if os.fork()==0 else os._exit(0)"
        with contextlib.redirect_stdout(out):
            rc = ctx.main(["run", "--no-log", "--timeout", "1", "--", sys.executable, "-c", script])
        self.assertEqual(rc, 124)
        self.assertIn("ready", out.getvalue())
        self.assertIn("timed out", out.getvalue())

    def test_runner_only_holds_bounded_diagnostics_and_never_loses_an_early_error(self):
        stats = ctx._RunStats(2)
        def errors():
            for n in range(6000):
                # Keep the normalized labels distinct after digit folding.
                yield "error: " + chr(0x4E00 + n)
            yield "error: " + chr(0x4E00)
            yield "final line"
        tail = ctx.collapse(errors(), keep=2, stats=stats)
        self.assertEqual(len(tail), 2)
        self.assertLessEqual(len(stats.cache), 1024)
        self.assertEqual(len(stats.groups), ctx._MAX_ERRORS)
        self.assertEqual(len(stats.first), 2)
        summary = stats.format(1, 0.0, None, 1, tail)
        self.assertIn(f"distinct error lines ({ctx._MAX_ERRORS}+)", summary)
        self.assertIn("2x error: " + chr(0x4E00), summary)
        self.assertTrue(summary.endswith("final line"))

    def test_pipe_decoding_and_filtering_do_not_depend_on_chunk_boundaries(self):
        marker = "test-mask-92"
        raw = f"build ✓\r\naccess_token: {marker}\nlast {marker}\r\n".encode() + b"invalid \xff"
        expected = "build ✓\n[REDACTED]\nlast [REDACTED]\ninvalid �"
        with mock.patch.dict(os.environ, {"BUILD_SECRET": marker}):
            for i in range(len(raw) + 1):
                log = io.StringIO()
                cmd = ctx._CommandOutput(log)
                got = list(cmd.feed(raw[:i])) + list(cmd.feed(raw[i:], final=True))
                self.assertEqual(got, expected.splitlines())
                self.assertEqual(log.getvalue(), expected)

    def test_output_failure_stops_the_owning_process_group(self):
        ctx.LOG_DIR = self.dir / "logs"
        with mock.patch.object(ctx._LogFilter, "clean", side_effect=OSError("output failure")), \
                mock.patch.object(os, "killpg", wraps=os.killpg) as kill:
            with self.assertRaisesRegex(OSError, "output failure"):
                ctx.main(["run", "--", sys.executable, "-c", "import time; print('start',flush=True); time.sleep(20)"])
            self.assertEqual(kill.call_count, 1)

    def test_run_groups_errors_keeps_log_and_exit_code(self):
        ctx.LOG_DIR = self.dir / "logs"
        script = ("for i in $(seq 1 30); do echo \"compiling $i\"; done; "
                  "for i in 1 2 3 4 5; do echo \"test_$i FAILED: expected 200 got 500\"; done; "
                  "echo 'error: missing Foo.swift'; exit 7")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ctx.main(["run", "--tail", "4", "--", script])
        out = buf.getvalue()
        self.assertEqual(rc, 7)
        self.assertIn("FAILED (exit 7", out)
        self.assertIn("test_1 FAILED: expected 200 got 500   (+4 similar)", out)
        self.assertIn("compiling 1   (+29 similar)", out)
        self.assertIn("error: missing Foo.swift", out)
        logs = list((self.dir / "logs").glob("*.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("compiling 17", logs[0].read_text())  # full output kept on disk
        self.assertNotIn("compiling 17", out)

    def test_run_counts_repeated_errors_spread_through_long_output(self):
        ctx.LOG_DIR = self.dir / "logs"
        script = "for i in $(seq 1 20); do echo \"step $i ok\"; echo \"error: disk $i full\"; done; exit 2"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ctx.main(["run", "--tail", "4", "--", script])
        out = buf.getvalue()
        self.assertEqual(rc, 2)
        self.assertIn("distinct error lines (1):", out)
        self.assertIn("20x error: disk 1 full", out)

    def test_run_success_is_short(self):
        ctx.LOG_DIR = self.dir / "logs"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ctx.main(["run", "--", "seq 1 500"])
        self.assertEqual(rc, 0)
        self.assertLessEqual(len(buf.getvalue().splitlines()), 5)

    def test_success_tail_matches_full_folding(self):
        for text in ["state", "abc\nabc\nabc", "a\nb 1\nb 2\nc\nc\nd\ne", "x 1\nx 2\ny\nz 9\nz 10",
                     "line 1\n\n\nline 2", "a\nb\nc\nd\ne\nf", "b\ntest 3\ntest 4\ntest 5\nend"]:
            for count in (1, 2, 3, 10):
                self.assertEqual(ctx._success_tail(text, count), ctx.collapse(text.split("\n"))[-count:])

    def test_success_ignores_hidden_groups(self):
        output = "checking\nbuilt\n" * 1000 + "first\nsecond\nthird\n"
        with mock.patch.object(ctx, "normalize", wraps=ctx.normalize) as normalized:
            summary = ctx.summarize(output, 0, 1, None, 15, 10)
        self.assertIn("2,003 lines", summary)
        self.assertTrue(summary.endswith("  first\n  second\n  third"))
        self.assertLessEqual(normalized.call_count, 4)

    def test_run_keeps_private_distinct_logs_without_command_arguments(self):
        ctx.LOG_DIR = self.dir / "logs"
        ctx.LOG_DIR.mkdir()
        other = ctx.LOG_DIR / "user.log"
        other.write_text("keep")
        os.utime(other, (1, 1))
        with contextlib.redirect_stdout(io.StringIO()):
            for i in range(2):
                self.assertEqual(ctx.main(["run", "--", sys.executable, "-c", f"print({i})", "private-arg"]), 0)
        logs = list(ctx.LOG_DIR.glob("ctx-*.log"))
        self.assertEqual({p.read_text() for p in logs}, {"0\n", "1\n"})
        self.assertEqual(other.read_text(), "keep")
        for log in logs:
            self.assertNotIn("private-arg", log.name)
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_no_log_and_literal_arguments(self):
        ctx.LOG_DIR = self.dir / "logs"
        result = io.StringIO()
        with contextlib.redirect_stdout(result):
            code = ctx.main(["run", "--no-log", "--", sys.executable, "-c",
                             "import sys; print(sys.argv[1]); sys.exit(9)", "spaces & $(echo changed)"])
        self.assertEqual(code, 9)
        self.assertIn("spaces & $(echo changed)", result.getvalue())
        self.assertIn("no log saved", result.getvalue())
        self.assertFalse(ctx.LOG_DIR.exists())

    def test_run_refuses_redirected_log_directory_before_command(self):
        ctx.LOG_DIR = self.dir / "link"
        ctx.LOG_DIR.symlink_to(self.dir, target_is_directory=True)
        flag = self.dir / "ran"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ctx.main(["run", "--", "touch", str(flag)]), 2)
        self.assertFalse(flag.exists())

    def test_run_timeout_captures_earlier_output(self):
        ctx.LOG_DIR = self.dir / "logs"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ctx.main(["run", "--timeout", "1", "--", "echo started; sleep 5"])
        self.assertEqual(rc, 124)
        self.assertIn("started", out.getvalue())
        self.assertIn("timed out", out.getvalue())

    def test_invalid_limits_do_not_start_a_command(self):
        for argv in (["run", "--timeout", "0", "--", "pwd"], ["run", "--max-errors", "-1", "--", "pwd"],
                     ["def", "anything", "name", "--max-lines", "-2"], ["run", "--tail", "-3", "--", "pwd"]):
            with self.assertRaises(SystemExit) as exc, contextlib.redirect_stderr(io.StringIO()):
                ctx.main(argv)
            self.assertEqual(exc.exception.code, 2)

    def test_read_ranges_across_supported_javascript_inputs(self):
        text = "export class Box {\n  value = 1\n}\nconst f = (x) => { return x }\n"
        for ext in ("js", "ts", "jsx", "tsx"):
            got = self.names(self.write("input." + ext, text))
            self.assertEqual(got[("class", "Box")][:2], (1, 3))
            self.assertEqual(got[("const", "f")][:2], (4, 4))

    def test_collapse_folds_numbered_runs(self):
        self.assertEqual(ctx.collapse(["a 1", "a 2", "a 3", "b"]), ["a 1   (+2 similar)", "b"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
