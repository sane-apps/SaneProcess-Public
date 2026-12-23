# Contributing

Run `./scripts/verify.sh` from a trusted checkout. The suite uses Bash, Git, Python 3.9 or newer and Ruby with JSON. It runs locally in temporary projects. There is no dependency installation or external test account.

## Where to look

| Change | Code | What to exercise |
| --- | --- | --- |
| Setup and existing files | [Installer](scripts/init.sh), [Claude registration check](scripts/check_claude.rb) | [First run, repeat, missing dependencies, conflicts and recovery](scripts/init_test.py) |
| Shell and edit decisions | [Guard](scripts/guard.rb), [command parser](scripts/hooks/core/command_words.rb), [payload reader](scripts/hooks/core/hook_payload.rb) | [Allowed and refused requests](scripts/guard_test.rb), then the installed hook |
| Source navigation and check output | [Context helper](scripts/ctx.py) | [Source ranges, file references, logs and exit codes](scripts/ctx_test.py) |
| Agent guidance | [Instructions](templates/AGENTS_TEMPLATE.md), [skill](skills/sane-change/SKILL.md) | Reread the installed files. Check that examples work outside this checkout. |

## Compatibility

Keep the installer usable with Bash 3.2. Generic, Codex, Grok and Cursor setup must work without Ruby, Python, a package manager or a model. The Claude adapter uses Ruby and JSON. Context commands use Python's standard library. The reference search also needs Git.

Setup plans every requested path before making changes, adds complete files without overwriting, then registers the hook last. Interrupted work can leave complete files behind. A rerun checks them and adds only the missing files. Keep those guarantees when adding an adapter.

Use a regression test that fails on the previous behavior. Keep examples synthetic and reproducible. Never paste private prompts, secrets or full session logs into a report. For performance work, report the machine, workload, number of trials and whether the two outputs match. Label differences in functionality and keep failed runs separate.

For a normal bug report, share the command with sensitive arguments removed, the client mode, the platform and the smallest reproducer. For security reports, see [SECURITY.md](SECURITY.md).
