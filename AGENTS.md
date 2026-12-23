# Working on SaneProcess

Read [the guide](README.md) and [the compatibility notes](CONTRIBUTING.md). Before editing, identify affected client modes and look for existing tests. Run `./scripts/verify.sh` from this checkout. Test installs in an empty disposable project with a separate home directory.

Keep setup offline and project-scoped. Never run target code to decide if an install succeeded. Keep commands, session content and private settings out of examples and test reports.
