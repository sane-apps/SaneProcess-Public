# SaneProcess

Give a coding agent a small set of project rules, a way to find affected files and a check it can run before calling a change complete.

Start with one Markdown file. Add a skill when a change touches multiple workflows. Claude Code users can also install a local guard against common destructive commands and sensitive edits. No account, model key, daemon or hosted runner is required.

## Try it without touching your project

Use Bash on macOS or Linux. The generic setup needs only standard shell tools. Review the checkout before running scripts. The example creates a temporary project.

```bash
git clone --depth 1 https://github.com/sane-apps/SaneProcess-Public.git
cd SaneProcess-Public
demo="$(mktemp -d)"
./scripts/init.sh --client generic --target "$demo" --dry-run
./scripts/init.sh --client generic --target "$demo"
./scripts/init.sh --client generic --target "$demo" --check
cat "$demo/AGENTS.md"
```

The check should print `Verified generic project files.` Run the install again and it should add zero files. The demo directory contains only [the instructions](templates/AGENTS_TEMPLATE.md). The [measurements](DESIGN.md#measurements) include a comparison with the previous installer using the same file.

## Use it in a project

From this checkout, replace the example path and review the preview. Omit `--dry-run` to install. Use `--check` to compare the installed files with this copy.

```bash
./scripts/init.sh --target "/path/to/your project" --client codex --dry-run
```

| Choose | What it adds alongside `AGENTS.md` |
| --- | --- |
| `--client generic` | Nothing else |
| `--client codex` or `--client cursor` | [The change skill](skills/sane-change/SKILL.md) in `.agents/skills/` |
| `--client grok` | The same skill in `.grok/skills/` for the CLI and `.agents/skills/` for the editor |
| `--client claude` | A `CLAUDE.md` import, the skill in `.claude/skills/`, a Ruby guard and project settings |
| `--client all` | The three skill locations and Claude setup |

Without a target, setup uses the current directory. Choose a project directory. Setup refuses the home directory and common client configuration roots. Without a client, it selects `all` for compatibility. Use `--interactive` to choose. Only Claude and all require Ruby with JSON. No package manager runs. Setup leaves home-directory settings, Git hooks and project dependencies alone.

## A first task

Try asking your agent to trace a change before editing.

> We want to rename a configuration flag. Find every reader, writer, default and test. Show what happens to existing configurations. Reproduce the old behavior, then make the smallest compatible change and run the relevant checks.

The instructions ask for evidence and the [skill](skills/sane-change/SKILL.md) gives the agent a process for shared changes. Skill discovery depends on the client. Check its skill list for `sane-change`. You can also read the file directly.

### Get context without pasting a whole file

These optional helpers run from the checkout with Python 3.9 or newer. Try them here first.

```bash
python3 scripts/ctx.py refs cmd_outline cmd_def
python3 scripts/ctx.py refs --counts -- cmd_outline cmd_def cmd_refs
python3 scripts/ctx.py outline scripts/ctx.py
python3 scripts/ctx.py def scripts/ctx.py cmd_outline --also scripts/ctx_test.py CtxTest.setUp --max-lines 18
python3 scripts/ctx.py run --no-log -- python3 -IB scripts/ctx_test.py
```

- `refs` asks Git for literal matches across tracked text in the current worktree. It returns counts by file. Dynamic calls, generated files, submodules and untracked code need a separate check.
- For several names, `refs --counts -- NAME...` searches once and gives each name its own pair of file and line counts in JSON. It returns 1 if any name is missing and 2 if the search fails. Run plain `refs` on a name to see its files.
- To get just the names, use `refs --min-files 3 -- NAME...`, `--min-lines 10` or `--missing`. The minimum is inclusive. The JSON array lists each selected name once in argument order. An empty array is a success. Exit 2 means no reliable answer.
- `outline` and `def` show source ranges in Python, Ruby, Swift, JavaScript, TypeScript, shell and Markdown. The ranges are navigation hints. Check the source when syntax is unusual.
- To read definitions across files, repeat `--also FILE NAME [NAME...]`. Each group prints in order. `--max-lines` applies to each definition. A missing name returns 1. A missing file returns 2 even if a later lookup succeeds.
- `run` executes a trusted command, folds repeated output and passes through its exit status. Supply arguments separately. A single command string runs in Bash. The default timeout is one hour. Timeout returns 124.
- By default `run` saves a private, filtered log under `outputs/ctx-run/`. It masks common credential fields and email addresses, replaces lines over 1,048,576 characters with a notice and marks counts above 4,096 distinct errors with a plus sign. Review before sharing. The default directory keeps up to 200 logs for seven days. Set `CTX_LOG_DIR` to manage retention yourself.
- Use `run --no-log -- CMD` for a summary without a log. For sensitive checks, `run --status-only -- CMD` discards both output streams and prints only the outcome, time and exit code.

From another repository, run these commands using the absolute path to `scripts/ctx.py`. They work without installing any client files.

### What the Claude guard checks

The [registration](templates/claude-settings.json) runs one [local check](scripts/guard.rb) before selected shell and edit tools. It can block recursive removal, hard resets, forced pushes, attempts to skip Git hooks and direct edits to common credential paths. It distinguishes many quoted examples from real commands. It cannot understand every script or replace a sandbox.

Review the generated files before trusting the project. Check your client's hook list after loading it. The installer verifies files and configuration. Confirm the client's live permissions separately. No startup cleanup, remote build, formatter or telemetry runs.

## Existing files and recovery

- Setup preserves custom instructions. If you see `KEEP`, review and merge the suggested template yourself. The check looks for the complete template on separate lines in files under 1 MiB. Review its meaning in context, including any Markdown examples or comments.
- If Claude settings already exist, setup checks for the exact project hook. To use both configurations, add the single `PreToolUse` entry from [the template](templates/claude-settings.json) to your existing list and run setup again. Preserve your permissions and other hooks.
- A conflicting skill or guard stops setup before new files are added. Review differences and move aside only files you intend to replace. No overwrite flag is needed or supported.
- If installation stops during a write, rerun the same command. Each new file is linked into place only when complete. Settings are added last. Use a local filesystem that supports hard links.
- To uninstall, remove only the SaneProcess entry from Claude settings first. Review the paths printed as `ADDED` and remove only files you installed and have not customized. Keep any existing project instructions and settings.

Run `./scripts/verify.sh` to test this distribution. See [contributing](CONTRIBUTING.md), [design and measurements](DESIGN.md), [security](SECURITY.md) and the [MIT license](LICENSE).
