#!/usr/bin/env python3
"""ctx: inspect source and summarize checks locally.

  ctx.py refs TERM [TERM...]        Find related tracked files without printing their contents.
  ctx.py refs --counts TERM...      Get separate file and line totals as JSON in one scan.
  ctx.py refs --min-files N TERM... Get names reaching N files. Also --min-lines N or --missing.
  ctx.py outline FILE...            Show declaration ranges.
  ctx.py def FILE NAME [NAME...]    Read definitions. Repeat --also FILE NAME... across files.
  ctx.py run [--no-log] -- CMD...   Print a short summary and preserve the exit status.
  ctx.py run --status-only -- CMD   Discard all child output for sensitive checks.

Supports Swift, Ruby, Python, JS/TS, shell and Markdown. Treat ranges as
navigation hints. Check the source before relying on them. Only run trusted
commands. A saved log contains the command's output and may be sensitive.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from bisect import bisect_right
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIR = ROOT / "outputs" / "ctx-run"
LOG_DIR = Path(os.environ.get("CTX_LOG_DIR", DEFAULT_LOG_DIR))
LOG_KEEP_DAYS = 7
LOG_KEEP_MAX = 200

MODS = r"(?:(?:@\w+(?:\([^)]*\))?|public|private|fileprivate|internal|open|final|static|class(?=\s+(?:func|var))|" \
       r"override|mutating|nonmutating|nonisolated|convenience|required|indirect|async|export|default|abstract|" \
       r"protected|readonly|declare)\s+)*"
PATTERNS = {
    "swift": (r"^(?P<ind>\s*)" + MODS +
              r"(?P<kind>func|class|struct|enum|protocol|extension|actor|init|deinit|subscript|typealias)"
              r"\b\s*(?P<name>[\w.]+|\([^)]*\))?"),
    "ruby": r"^(?P<ind>\s*)(?P<kind>def|class|module)\s+(?P<name>(?:self\.)?[\w:.]+[?!=]?)",
    "python": r"^(?P<ind>\s*)(?:async\s+)?(?P<kind>def|class)\s+(?P<name>\w+)",
    "js": (r"^(?P<ind>\s*)" + MODS +
           r"(?:(?P<kind>function\*?|class|interface|type|enum)\s+(?P<name>[\w$]+)|"
           r"(?P<kind2>const|let|var)\s+(?P<name2>[\w$]+)\s*=\s*(?:async\s*)?(?:function|\([^)]*\)\s*=>|"
           r"[\w$]+\s*=>))"),
    "shell": r"^(?P<ind>\s*)(?:(?P<kind>function)\s+(?P<name>[\w:.-]+)|(?P<name2>[\w:.-]+)\s*\(\)\s*\{)",
    "markdown": r"^(?P<ind>)(?P<kind>#{1,6})\s+(?P<name>.+?)\s*#*\s*$",
}
EXT = {".swift": "swift", ".rb": "ruby", ".rake": "ruby", ".py": "python", ".js": "js", ".mjs": "js", ".cjs": "js",
       ".ts": "js", ".tsx": "js", ".jsx": "js", ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".md": "markdown"}
# Swift computed properties such as `var body: some View {` (stored properties are skipped).
SWIFT_COMPUTED = (r"^(?P<ind>\s*)" + MODS + r"(?:lazy\s+)?(?P<kind>var)\s+(?P<name>\w+)\s*:\s*[^=]+\{\s*$")


def language(path: Path, first_line: str = "") -> str | None:
    lang = EXT.get(path.suffix.lower())
    if lang or not first_line.startswith("#!"):
        return lang
    for word, name in (("python", "python"), ("ruby", "ruby"), ("node", "js"), ("sh", "shell")):
        if word in first_line:
            return name
    return None


def indent_of(line: str) -> int:
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip())


def _ruby_closers(lines: list[str]) -> dict[int, list[int]]:
    """Index the same-indent end lines once, even for incomplete Ruby."""
    ends = {}
    for i, line in enumerate(lines):
        s = line.strip()
        if s == "end" or s.startswith(("end ", "end.")):
            ends.setdefault(indent_of(line), []).append(i)
    return ends


def find_end(lines: list[str], start: int, lang: str, ind: int, heads: list[int],
             ruby_ends: dict[int, list[int]] | None = None) -> int:
    """Last line (0-based) of the declaration that starts at `start`."""
    n = len(lines)
    if lang == "markdown":
        level = len(lines[start]) - len(lines[start].lstrip("#"))
        fence = False
        for j in range(start + 1, n):
            if lines[j].lstrip().startswith("```"):
                fence = not fence
            m = None if fence else re.match(PATTERNS["markdown"], lines[j])
            if m and len(m.group("kind")) <= level:
                return j - 1
        return n - 1
    if lang == "python":
        last = start
        for j in range(start + 1, n):
            s = lines[j].strip()
            if not s:
                continue
            if indent_of(lines[j]) <= ind and not s.startswith((")", "]", "}")):
                break
            last = j
        return last
    if lang in {"swift", "js", "shell"}:
        depth, opened = 0, False
        for j in range(start, n):
            code = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//.*$', "", lines[j])
            depth += code.count("{") - code.count("}")
            opened = opened or "{" in code
            if opened and depth <= 0:
                return j
            if not opened and j > start + 3:
                return start  # one-line declaration (protocol requirement, typealias, ...)
        return n - 1
    if re.match(r"^def\s[^(]*(\([^)]*\))?\s*=\s*\S", lines[start].strip()):
        return start  # endless method
    if ruby_ends is None:
        ruby_ends = _ruby_closers(lines)
    matching = ruby_ends.get(ind, [])
    j = bisect_right(matching, start)
    if j < len(matching):
        return matching[j]
    nxt = bisect_right(heads, start)
    return (heads[nxt] if nxt < len(heads) else n) - 1


def _read_lines(path: Path) -> list[str]:
    lines = path.read_text(errors="replace").split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _nesting(rows: list[dict]) -> list[int]:
    """Set each parent and return the corresponding display depths in source order."""
    active = []
    depths = []
    for row in rows:
        # Ranges can cross in incomplete source. A non-parent stays eligible
        # for later declarations until its last line has passed.
        start, end, indent = row["start"], row["end"], row["indent"]
        active = [p for p in active if p["end"] >= start]
        parents = [p for p in active if p["end"] >= end and p["indent"] < indent]
        row["parent"] = parents[-1]["name"] if parents else ""
        depths.append(len(parents))
        if end > start:
            active.append(row)
    return depths


def _scan(path: Path, lines: list[str], wanted: set[str] | None = None) -> tuple[list[dict], list[int], set[str]]:
    lang = language(path, lines[0] if lines else "")
    if not lang:
        return [], [], set()
    pat = re.compile(PATTERNS[lang])
    heads = []
    in_fence = False
    for i, line in enumerate(lines):
        if lang == "markdown" and line.lstrip().startswith("```"):
            in_fence = not in_fence
        if in_fence:
            continue
        m = pat.match(line)
        if not m and lang == "swift":
            m = re.match(SWIFT_COMPUTED, line)
        if not m:
            continue
        kind = m.group("kind") or (m.groupdict().get("kind2")) or "function"
        name = m.group("name") or m.groupdict().get("name2") or ""
        if lang == "swift" and kind in {"init", "deinit", "subscript"}:
            name = kind
        heads.append((i, len(m.group("ind").expandtabs(4)), kind, name.strip()))
    starts = [h[0] for h in heads]
    names = set()
    if wanted is not None:
        # Retain every start for Ruby's missing-end fallback, plus all names for
        # suggestions. Only a less-indented declaration can contain a match.
        names = {h[3] for h in heads}
        deepest = max((h[1] for h in heads if h[3] in wanted), default=-1)
        heads = [h for h in heads if h[1] < deepest or h[3] in wanted]
    ruby_ends = _ruby_closers(lines) if lang == "ruby" and heads else None
    out = []
    for i, ind, kind, name in heads:
        end = find_end(lines, i, lang, ind, starts, ruby_ends)
        out.append({"start": i + 1, "end": end + 1, "indent": ind, "kind": kind, "name": name})
    return out, _nesting(out), names


def outline(path: Path) -> list[dict]:
    return _scan(path, _read_lines(path))[0]


def _grep_records(proc, deadline: float):
    """Stream Git's path NUL line LF records. Either field can contain the other's delimiter."""
    import select

    streams = [proc.stdout, proc.stderr]
    path, field = None, bytearray()
    while streams:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        for stream in select.select(streams, [], [], left)[0]:
            chunk = os.read(stream.fileno(), 65536)
            if not chunk:
                streams.remove(stream)
                continue
            if stream is proc.stderr:
                raise ValueError
            start = 0
            while True:
                end = chunk.find(b"\0" if path is None else b"\n", start)
                if end < 0:
                    field.extend(chunk[start:])
                    break
                field.extend(chunk[start:end])
                if path is None:
                    if not field:
                        raise ValueError
                    path = field
                else:
                    yield path, field
                    path = None
                field = bytearray()
                start = end + 1
    if path is not None or field:
        raise ValueError


def _scan_threads() -> int:
    """Keep short searches cheap on a busy or unmeasured host."""
    cores = os.cpu_count() or 1
    try:
        return min(cores, 6) if os.getloadavg()[0] < 0.75 * cores else 1
    except (AttributeError, OSError):
        return 1


def _refs_counts(cmd: list[str], args: argparse.Namespace) -> int:
    """Count each literal once per line and once per file. Git groups hits by path."""
    import json
    import subprocess

    totals = {os.fsencode(term): [0, 0] for term in args.terms}
    cmd.extend([f"--threads={_scan_threads()}", "-z", "--no-line-number", "--no-column", "--no-heading", "--no-break"])
    # For ordinary names and paths Git can test one alternation much faster
    # than a series of -e patterns. Only dots need escaping in this alphabet.
    # Bound compilation cost and the number of workers compiling the pattern.
    if (len(totals) > 1 and sum(map(len, totals)) <= 1024
            and all(re.fullmatch(rb"[a-zA-Z0-9_./: @%#-]+", term) for term in totals)):
        pattern = "|".join(term.decode("ascii").replace(".", r"\.") for term in totals)
        cmd.extend(["-E", "-e", pattern])
    else:
        cmd.append("-F")
        for term in totals:
            cmd.extend(["-e", os.fsdecode(term)])
    previous = None
    seen = set()
    deadline = time.monotonic() + 30
    try:
        with subprocess.Popen(cmd + ["--", ":(top)"], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                for path, line in _grep_records(proc, deadline):
                    if path != previous:
                        previous = path
                        seen.clear()
                    # Git's -o would lose shorter and overlapping literals.
                    hits = [term for term in totals if line.find(term) >= 0]
                    if not hits:
                        raise ValueError
                    for term in hits:
                        totals[term][1] += 1
                        if term not in seen:
                            totals[term][0] += 1
                            seen.add(term)
                expected_status = 1 if previous is None else 0
                if proc.wait(timeout=max(0, deadline - time.monotonic())) != expected_status:
                    raise ValueError
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        print("ctx refs: search incomplete. Check git status or try fewer terms.", file=sys.stderr)
        return 2

    # Don't emit partial selections when Git fails partway through a search.
    if args.missing or args.min_files or args.min_lines:
        def matches(files, lines):
            if args.missing:
                return not files
            return files >= args.min_files if args.min_files else lines >= args.min_lines

        print(json.dumps([os.fsdecode(k) for k, v in totals.items() if matches(*v)], separators=(",", ":")))
        return 0

    found = {os.fsdecode(k): v for k, v in totals.items() if v[0]}
    missing = [os.fsdecode(k) for k, v in totals.items() if not v[0]]
    print(json.dumps({"fields": ["files", "lines"], "counts": found, "missing": missing,
                      "detail": "ctx.py refs -- TERM"}, separators=(",", ":")))
    return int(bool(missing))


def cmd_refs(args) -> int:
    """One literal search across the Git worktree. Print counts, never matching source."""
    import subprocess

    if args.limit < 1 or any(not s.strip() or "\n" in s or "\r" in s for s in args.terms):
        print("ctx refs: give nonempty single-line terms and a positive limit", file=sys.stderr)
        return 2
    cmd = ["git", "--no-pager", "-c", "grep.fallbackToNoIndex=false", "grep", "--no-color",
           "--no-textconv", "--no-recurse-submodules", "--full-name", "-I", "-H"]
    if any(n is not None and n < 1 for n in (args.min_files, args.min_lines)):
        print("ctx refs: minimum must be a positive integer", file=sys.stderr)
        return 2
    if args.counts or args.missing or args.min_files or args.min_lines:
        return _refs_counts(cmd, args)
    cmd.extend(["-F", "-c", "-z"])
    for term in args.terms:
        cmd.extend(["-e", term])
    try:
        proc = subprocess.run(cmd + ["--", ":(top)"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        print("ctx refs: could not run git grep within 30 seconds", file=sys.stderr)
        return 2
    if proc.returncode not in (0, 1) or proc.stderr:
        print("ctx refs: search incomplete. Check the repository with git status.", file=sys.stderr)
        return 2

    # With -z a path can contain newlines, but never a NUL. Escape control
    # characters so a filename cannot add fake rows or terminal sequences.
    hits = [(int(n), os.fsdecode(path)) for path, n in re.findall(rb"([^\0]*)\0(\d+)\n", proc.stdout)]
    if not hits:
        print("No literal match in tracked text. Check untracked files and dynamic references separately.")
        return 1
    print(f"{len(hits)} tracked files, {sum(n for n, _ in hits)} matching lines (literal text)")
    for count, path in sorted(hits, key=lambda item: (-item[0], item[1]))[:args.limit]:
        print(f"{count:>6}  {path if path.isprintable() else ascii(path)}")
    if len(hits) > args.limit:
        omitted = len(hits) - args.limit
        print(f"... {omitted} file{'s' if omitted != 1 else ''} omitted. Increase --limit to see more.")
    return 0


def cmd_outline(args) -> int:
    rc = 0
    for f in args.files:
        p = Path(f)
        if not p.is_file():
            print(f"{f}: not a file", file=sys.stderr)
            rc = 1
            continue
        lines = _read_lines(p)
        decls, depths, _ = _scan(p, lines)
        print(f"{f} ({len(lines)} lines)")
        if not decls:
            print("  (no declarations found; use sed -n or rg -n)")
        for d, depth in zip(decls, depths):
            label = d["kind"] if d["name"] in ("", d["kind"]) else f"{d['kind']} {d['name']}"
            print(f"  {d['start']:>5}-{d['end']:<5} {'  ' * depth}{label}")
    return rc


def cmd_def(args) -> int:
    groups = [(args.file, args.names)] + [(g[0], g[1:]) for g in getattr(args, "also", ())]
    return max(_print_definitions(path, names, args.max_lines) for path, names in groups)


def _print_definitions(filename: str, queries: list[str], max_lines: int) -> int:
    p = Path(filename)
    if not p.is_file():
        print(f"{filename}: not a file", file=sys.stderr)
        return 2
    lines = _read_lines(p)
    leaves = {q if q.startswith("self.") else q.rpartition(".")[2] for q in queries}
    wanted = set(queries) | leaves | {f"self.{leaf}" for leaf in leaves}
    decls, _, names = _scan(p, lines, wanted)
    by_name = {}
    for decl in decls:
        by_name.setdefault(decl["name"], []).append(decl)
    rc = 0
    for want in queries:
        parent, _, leaf = want.rpartition(".") if "." in want and not want.startswith("self.") else ("", "", want)
        # Each spelling appears once. Restore source order across class and instance methods.
        spellings = dict.fromkeys((leaf, want, f"self.{leaf}"))
        hits = [d for spelling in spellings for d in by_name.get(spelling, ())
                if not parent or d["parent"].endswith(parent)]
        if len(hits) > 1:
            hits.sort(key=lambda d: d["start"])
        if not hits:
            near = sorted(n for n in names if leaf.lower() in n.lower())[:8]
            print(f"{want}: not found in {filename}" + (f" (close: {', '.join(near)})" if near else ""))
            rc = 1
            continue
        for d in hits:
            s, e = d["start"], d["end"]
            # Include doc comments and attributes directly above.
            while s > 1 and re.match(r"^\s*(///|#(?!!)|//|@|\*|/\*\*)", lines[s - 2]):
                s -= 1
            span = e - s + 1
            print(f"== {filename}:{s}-{e} {d['kind']} {d['name']}" + (f" (in {d['parent']})" if d["parent"] else ""))
            show = range(s, e + 1)
            if span > max_lines:
                head = max_lines * 2 // 3
                tail = max_lines - head
                show = list(range(s, s + head)) + [None] + list(range(e - tail + 1, e + 1))
            for n in show:
                if n is None:
                    print(f"  ... {span - max_lines} lines omitted; sed -n '{s + head},{e - tail}p' {filename}")
                else:
                    print(f"{n:>6}  {lines[n - 1]}")
    return rc


ERROR_LINE = (r"(error|fail(ed|ure)?|fatal|exception|traceback|assert|panic|denied|not found|"
              r"cannot|unable|refused|timed? ?out|✗|❌|\bE\s{2,})")
NOISE = r"(0 (errors|failures)|\bno errors\b|errors?: 0\b|failures?: 0\b|warnings? generated)"


_HEX = re.compile(r"0x[0-9a-f]+", re.I)
_DIGITS = re.compile(r"\d+")


def normalize(line: str) -> str:
    if "0x" in line or "0X" in line:
        line = _HEX.sub("0x…", line)
    return " ".join(_DIGITS.sub("N", line).split())[:240]


# Keep command arguments out of diagnostics. These patterns are a safety net,
# not a way to make a sensitive command safe to print. Use --status-only for it.
_ENV_NAME = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|PASSWD|PASSPHRASE|BEARER|CREDENTIAL|AUTH|COOKIE|PRIVATE|DATABASE_URL", re.I)
_CREDENTIAL = re.compile(
    r"(?:authorization|password|passwd|passphrase|(?:access[-_ ]?|refresh[-_ ]?)?token|secret|cookie|credential|"
    r"(?:api|access|license|private|secret|signing)[-_ ]?key)\b(?:\\?[\"'])?[ \t]*[:=]|"
    r"--(?:password|passphrase|token|secret|api-key|access-token|license-key)\s+|"
    r"\bbearer[ \t]+\S|\bbasic[ \t]+[A-Za-z0-9+/]{12}|://[^\s/@]{1,512}@",
    re.I,
)
_EMAIL = re.compile(r"[\w.+%-]{1,80}@[\w.-]{1,255}\.[A-Za-z]{2,}")
_COLOR = re.compile(r"\x1b\[[0-9;:]*m")
_MAX_LINE = 1024 * 1024
_MAX_ERRORS = 4096


class _LogFilter:
    def __init__(self):
        parts = {s for name, val in os.environ.items() if _ENV_NAME.search(name)
                 for s in val.splitlines() if len(s) >= 8}
        self.hidden = re.compile("|".join(map(re.escape, sorted(parts, key=len, reverse=True)))) if parts else None
        self.private = False

    def clean(self, line):
        if "\x1b" in line:
            line = _COLOR.sub("", line)
        if "PRIVATE KEY-----" in line:
            if "-----BEGIN " in line:
                self.private = True
            if "-----END " in line:
                self.private = False
            return "[REDACTED]"
        if self.private:
            return "[REDACTED]"
        if self.hidden:
            line = self.hidden.sub("[REDACTED]", line)
        if "@" in line:
            line = _EMAIL.sub("[REDACTED]", line)
        # Suppress everything after the field, including whitespace and quoted
        # compound values. Never echo the rest of an authentication header.
        lower = line.lower()
        if "bearer" in lower or "basic" in lower or ":" in line or "=" in line or "--" in line:
            hit = _CREDENTIAL.search(line)
            if hit:
                line = line[:hit.start()] + "[REDACTED]"
        return line


def collapse(lines, *, keep=None, stats=None) -> list[str]:
    """Fold adjacent numeric variants and retain only requested groups on a stream."""
    from collections import deque

    out = deque(maxlen=keep)
    prev, count = None, 0
    for line in lines:
        key = stats.add(line) if stats else normalize(line)
        if key == prev:
            count += 1
            continue
        if count > 1:
            out[-1] += f"   (+{count - 1} similar)"
        out.append(line if stats is None else line[:300])
        prev, count = key, 1
    if count > 1:
        out[-1] += f"   (+{count - 1} similar)"
    return list(out)


class _RunStats:
    error, noise = re.compile(ERROR_LINE, re.I), re.compile(NOISE, re.I)
    plain = re.compile(ERROR_LINE.lower())

    def __init__(self, max_errors):
        self.max_errors = max_errors
        self.groups, self.first = Counter(), {}
        self.more = False
        self.count = 0
        self.cache = {}

    def add(self, line):
        self.count += 1
        item = self.cache.get(line)
        if item is None:
            key = normalize(line)
            hit = self.plain.search(line.lower()) if line.isascii() else self.error.search(line)
            is_error = bool(hit and not self.noise.search(line))
            if len(line) <= 512:
                if len(self.cache) >= 1024:
                    self.cache.clear()
                self.cache[line] = key, is_error
        else:
            key, is_error = item
        if is_error:
            if key not in self.groups:
                if len(self.groups) == _MAX_ERRORS:
                    self.more = True
                    return key
                if len(self.first) < self.max_errors:
                    self.first[key] = line.strip()[:240]
            self.groups[key] += 1
        return key

    def format(self, code, seconds, log, tail, folded):
        total = self.count
        head = f"{'ok' if code == 0 else 'FAILED'} (exit {code}, {seconds:.1f}s, {total:,} lines)"
        out = [head + (f" log: {log}" if log else " (no log saved)")]
        if code and len(folded) > tail and self.groups:
            n = len(self.groups)
            suffix = "+" if self.more else ""
            out.append(f"distinct error lines ({n}{suffix}):")
            for key, example in self.first.items():
                c = self.groups[key]
                out.append(f"  {str(c) + 'x ' if c > 1 else ''}{example}")
            if n > len(self.first) or self.more:
                hint = f"; search {log}" if log else ""
                minimum = n - len(self.first) + int(self.more)
                out.append(f"  ... {minimum}{suffix} more{hint}")
        n = tail if code else min(tail, 3)
        if n and self.count:
            shown = folded[-n:]
            out.append(f"last {len(shown)} lines:")
            out.extend("  " + line[:300] for line in shown)
        return "\n".join(out)


def prune_logs():
    # A directory specified by the caller may contain other programs' logs.
    if LOG_DIR != DEFAULT_LOG_DIR or LOG_DIR.resolve() != DEFAULT_LOG_DIR:
        return
    logs = []
    for p in LOG_DIR.glob("ctx-*.log"):
        if not re.fullmatch(r"ctx-\d{8}-\d{6}-[a-z0-9_]{8}\.log", p.name):
            continue
        try:
            if not p.is_symlink() and p.is_file():
                logs.append((p.stat().st_mtime, p))
        except OSError:
            continue  # Another run may be pruning at the same time.
    cutoff = time.time() - LOG_KEEP_DAYS * 86400
    for i, (modified, path) in enumerate(sorted(logs, reverse=True)):
        if i >= LOG_KEEP_MAX - 1 or modified < cutoff:
            try:
                path.unlink()
            except OSError:
                pass


def _success_tail(output: str, wanted: int) -> list[str]:
    """Walk back only as far as needed to recover the last complete groups."""
    if not output or wanted <= 0:
        return []
    shown = []
    end = len(output)
    prev = None
    count = 0
    while True:
        start = output.rfind("\n", 0, end) + 1
        line = output[start:end]
        key = normalize(line)
        if key != prev:
            if count > 1:
                shown[-1] += f"   (+{count - 1} similar)"
            if len(shown) == wanted:
                return shown[::-1]
            shown.append(line)
            prev, count = key, 1
        else:
            shown[-1] = line
            count += 1
        if start == 0:
            if count > 1:
                shown[-1] += f"   (+{count - 1} similar)"
            return shown[::-1]
        end = start - 1


def _trim_lines(rows):
    """Keep interior blank lines. Treat newline-only output as one blank line."""
    blanks = 0
    seen = False
    for line in rows:
        if not line:
            blanks += 1
            continue
        for _ in range(blanks):
            yield ""
        blanks = 0
        seen = True
        yield line
    if blanks and not seen:
        yield ""


def summarize(output: str, code: int, seconds: float, log: Path | None, tail: int, max_errors: int) -> str:
    """Summarize caller-supplied, already filtered output with a known status."""
    stats = _RunStats(max_errors)
    text = output.rstrip("\n")
    if code:
        folded = collapse(text.split("\n") if output else (), keep=tail + 1, stats=stats)
    else:
        stats.count = text.count("\n") + 1 if output else 0
        folded = _success_tail(text, min(tail, 3)) or [""]
    return stats.format(code, seconds, log, tail, folded)


class _CommandOutput:
    """Decode complete lines before filtering, even across pipe or UTF-8 boundaries."""

    def __init__(self, handle):
        import codecs
        import io

        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.decoder = io.IncrementalNewlineDecoder(decoder, translate=True)
        self.handle = handle
        self.filter = None
        self.pending = ""
        self.oversized = False
        self.previous = self.safe = None
        self.code = 0

    def _line(self, text, terminated):
        if self.filter is None:
            self.filter = _LogFilter()
        if self.oversized or len(text) > _MAX_LINE:
            self.oversized = False
            self.previous = None
            line = "[ctx run] oversized line omitted"
        elif text == self.previous:
            line = self.safe
        else:
            line = self.filter.clean(text)
            self.previous, self.safe = text, line
        if self.handle:
            self.handle.write(line + ("\n" if terminated else ""))
        return line

    def feed(self, block, final=False):
        text = self.decoder.decode(block, final)
        lines = text.split("\n")
        if len(lines) > 1:
            yield self._line(self.pending + lines[0], True)
            self.pending = ""
            for i in range(1, len(lines) - 1):
                yield self._line(lines[i], True)
        if not self.oversized:
            self.pending += lines[-1]
            if len(self.pending) > _MAX_LINE:
                self.oversized, self.pending = True, ""
        if final and (self.pending or self.oversized):
            yield self._line(self.pending, False)

    def read(self, proc, deadline):
        import select
        import subprocess

        fd = proc.stdout.fileno()
        while True:
            wait = deadline - time.monotonic()
            if wait <= 0 or not select.select([fd], [], [], wait)[0]:
                raise subprocess.TimeoutExpired(proc.args, 0)
            block = os.read(fd, 65536)
            if not block:
                return
            yield from self.feed(block)

    def run(self, proc, timeout):
        import signal
        import subprocess

        deadline = time.monotonic() + timeout
        try:
            if proc.stdout:
                yield from self.read(proc, deadline)
            rc = proc.wait(timeout=max(0, deadline - time.monotonic()))
            self.code = rc if rc >= 0 else 128 - rc
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            if isinstance(exc, KeyboardInterrupt):
                self.code = 128 + (exc.args[0] if exc.args else signal.SIGINT)
            else:
                self.code = 124
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if proc.stdout:
                try:
                    yield from self.read(proc, time.monotonic() + 2)
                except subprocess.TimeoutExpired:  # A detached child may still hold the pipe.
                    pass
                reason = f"timed out after {timeout}s" if self.code == 124 else "interrupted"
                yield from self.feed(f"\n[ctx run] {reason}".encode())
        yield from self.feed(b"", final=True)


def cmd_run(args) -> int:
    import signal
    import subprocess
    import tempfile

    cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not cmd:
        print("ctx run: give a command after --", file=sys.stderr)
        return 2
    log = handle = None
    if not args.no_log and not args.status_only:
        try:
            if LOG_DIR.is_symlink() or (LOG_DIR == DEFAULT_LOG_DIR and LOG_DIR.resolve() != DEFAULT_LOG_DIR):
                raise OSError("choose a real directory for CTX_LOG_DIR")
            LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
            prune_logs()
            handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=LOG_DIR, delete=False,
                                                 prefix=time.strftime("ctx-%Y%m%d-%H%M%S-"), suffix=".log")
            log = Path(handle.name)
        except OSError as exc:
            print(f"ctx run: cannot open log ({exc}). No command ran. Try --no-log.", file=sys.stderr)
            return 2

    # A single shell expression is supported for compatibility. Keep an argv
    # list literal, even when an argument contains spaces or shell punctuation.
    argv = ["/bin/bash", "-c", cmd[0]] if len(cmd) == 1 else cmd
    t0 = time.monotonic()
    try:
        capture = _CommandOutput(handle)
        stats = _RunStats(args.max_errors)
        try:
            child = subprocess.Popen(argv, stdout=subprocess.DEVNULL if args.status_only else subprocess.PIPE,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            capture.code = 127 if isinstance(exc, FileNotFoundError) else 126
            rows = capture.feed(f"ctx run: {exc.strerror}\n".encode(), final=True)
            folded = collapse(rows, keep=args.tail + 1, stats=stats)
        else:
            with child:
                try:
                    rows = capture.run(child, args.timeout)
                    folded = collapse(_trim_lines(rows), keep=args.tail + 1, stats=stats)
                except BaseException:
                    # A failed log write must not leave the producer waiting on this pipe.
                    if child.returncode is None:
                        try:
                            os.killpg(child.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    raise
    finally:
        if handle:
            handle.close()
    elapsed = time.monotonic() - t0
    if args.status_only:
        label = "FAILED" if capture.code else "ok"
        print(f"{label} (exit {capture.code}, {elapsed:.1f}s, output suppressed)")
    else:
        print(stats.format(capture.code, elapsed, log, args.tail, folded))
    return capture.code


def cmd_audit(args) -> int:
    sys.path.insert(0, str(ROOT / "scripts" / "automation"))
    import context_audit
    extra = ["--days", str(args.days)] + (["--json"] if args.json else [])
    return context_audit.main(extra)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ctx.py", description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="sub", required=True)
    refs = sub.add_parser("refs", help="count matching lines by file in this Git worktree")
    refs.add_argument("terms", nargs="+")
    modes = refs.add_mutually_exclusive_group()
    modes.add_argument("--limit", type=int, default=20, help="show the first N files (default 20)")
    modes.add_argument("--counts", action="store_true",
                       help="JSON file and line counts per literal. Exit 1 if any are missing.")
    modes.add_argument("--min-files", type=int, metavar="N", help="JSON list of terms in at least N files")
    modes.add_argument("--min-lines", type=int, metavar="N", help="JSON list of terms on at least N lines")
    modes.add_argument("--missing", action="store_true", help="JSON list of terms with no matches")
    refs.set_defaults(fn=cmd_refs)
    o = sub.add_parser("outline", help="declarations with line ranges")
    o.add_argument("files", nargs="+")
    o.set_defaults(fn=cmd_outline)
    d = sub.add_parser("def", help="print named definitions")
    d.add_argument("file")
    d.add_argument("names", nargs="+")
    d.add_argument("--also", action="append", nargs="+", default=[], metavar="ITEM",
                   help="add FILE NAME [NAME...] in order, repeat for more files")
    d.add_argument("--max-lines", type=int, default=150)
    d.set_defaults(fn=cmd_def)
    r = sub.add_parser("run", help="run quietly, keep a filtered log by default")
    r.add_argument("--no-log", action="store_true", help="do not save command output")
    r.add_argument("--status-only", action="store_true", help="discard both streams, report only status and duration")
    r.add_argument("--tail", type=int, default=15)
    r.add_argument("--max-errors", type=int, default=12)
    r.add_argument("--timeout", type=int, default=3600)
    r.add_argument("command", nargs=argparse.REMAINDER)
    r.set_defaults(fn=cmd_run)
    if (ROOT / "scripts/automation/context_audit.py").is_file():
        a = sub.add_parser("audit", help="context audit of local Claude Code and Codex logs")
        a.add_argument("--days", type=int, default=7)
        a.add_argument("--json", action="store_true")
        a.set_defaults(fn=cmd_audit)
    args = ap.parse_args(argv)
    if args.sub == "run" and (args.tail < 0 or args.max_errors < 0 or args.timeout < 1):
        ap.error("tail and max-errors must be nonnegative, and timeout must be positive")
    if args.sub == "def":
        if args.max_lines < 1:
            ap.error("max-lines must be positive")
        if any(len(group) < 2 for group in args.also):
            ap.error("--also requires a file and at least one name")
    return args.fn(args)


def _interrupt_run(signum, frame):
    raise KeyboardInterrupt(signum)


if __name__ == "__main__":
    import signal
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # 'ctx.py def ... | head' should stop quietly
    if sys.argv[1:2] == ["run"]:
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, _interrupt_run)
    try:
        sys.exit(main())
    except KeyboardInterrupt as exc:
        sys.exit(128 + (exc.args[0] if exc.args else signal.SIGINT))
