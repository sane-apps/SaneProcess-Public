# Security and privacy

Review a checkout before running its scripts. Use a trusted shell, PATH, Ruby installation and project directory. Installing a hook adds executable code to your project. Review changes before trusting that project in a coding client.

## What runs

- Setup reads supplied templates and checks the target paths. For Claude, it parses project settings as JSON and runs two synthetic decisions against the source guard. It never runs the target project's commands to verify setup.
- The Claude guard receives a tool request on standard input. It checks common shell commands and edits locally. It sends no network requests and stores no prompt log. A refusal returns exit status 2 with a short explanation.
- The guard is a check on recognizable requests. It cannot contain arbitrary programs, control clients that ignore hooks or replace OS permissions, review, backups or sandboxing. It does not interpret arbitrary scripts, shell expansions, aliases or tool plugins. Use your normal access controls.
- The instructions and skill are guidance for the agent. Their presence does not prove a particular client loaded them.
- The context helper reads the local files you select. The reference search runs Git on tracked text. Its results include file names. The run command executes the command you supply with your permissions. Its output can contain sensitive information. Use `--no-log` to avoid a saved copy and check what is visible before sharing a summary.
- Repeated runs preserve existing instructions. Setup refuses symbolic links at managed paths. Run setup in a quiet project. Avoid concurrently changing its directories.

## Reporting a security issue

Send a private report to [SaneApps support](mailto:hi@saneapps.com) with the affected version, expected behavior and a small synthetic example. Omit credentials, customer data and private logs. Please keep unresolved security details out of public issues.
