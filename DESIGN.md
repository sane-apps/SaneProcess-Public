# Design notes

## Keep the first read small

[OpenAI’s harness engineering report](https://openai.com/index/harness-engineering/) recommends a short starting point and checks an agent can run. [Anthropic’s long-running agent work](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) emphasizes incremental changes and testing the user’s outcome. Those choices shaped the short instructions, the optional change checklist and the tests that run the actual installer in disposable projects.

The [Agent Skills specification](https://agentskills.io/specification) separates a skill’s name and description from its full instructions. [Codex](https://developers.openai.com/codex/skills/), [Claude Code](https://code.claude.com/docs/en/skills), the [Grok CLI](https://docs.grok.com/build/features/skills-plugins-marketplaces) and the [editor](https://docs.grok.com/build/agents-window/skills) have different discovery paths. The installer uses one source for the skill. The [Claude hook protocol](https://code.claude.com/docs/en/hooks) allows a local check to stop a request before the tool runs.

## Spend context on evidence

[Aider limits its repository map](https://aider.chat/docs/repomap.html) to help agents navigate large projects. SaneProcess uses explicit reference counts, outlines and named definitions. The lookup tools use no model and keep no index to go stale. A single invocation reads each requested source once, tracks ranges that can still contain a declaration and indexes Ruby closing lines by indentation.

More context can hurt. The authors of [Evaluating AGENTS.md](https://arxiv.org/abs/2602.11988) found that extra instructions could increase the work agents performed. [HarnessTax](https://arxiv.org/abs/2612.05657) studied how repeated tool definitions, prompts and accumulated context affect costs. Neither study measures this project. Keep instructions that change decisions and test them on your own tasks.

## Know what the checks prove

- Setup checks the entire file plan first, validates structured settings as data and refuses redirected destinations. It stages complete files adjacent to the destination and links them without replacing custom files.
- The Claude guard is local, stateless and limited to recognizable actions. It does not execute the proposed command. A zero exit status means that this guard found no reason to block the action.
- The test suite inspects installed files and invokes the installed hook using synthetic input. It tests interruption, reinstallation and both decisions. It does not send a task to a paid coding service.
- A shorter prompt or fewer output bytes do not establish a lower model bill. Measure task success, retries and actual usage together.

## Measurements

On 23 December 2026, generic setup took **9.3 ms** for a single 583-byte instructions file. The previous installer took **195.0 ms** with the same template. The new path avoids Ruby, package checks and client discovery. Both wrote the same relative path and identical bytes.

| Workload | Previous | This edition | Speedup |
| --- | ---: | ---: | ---: |
| Generic installation, matched file | 195.0 ms | 9.3 ms | 20.9× |
| Outline a generated Python file with 3,000 functions | 1,003.5 ms | 78.0 ms | 12.9× |
| Find one definition in the same file | 478.7 ms | 61.6 ms | 7.8× |
| Outline a 7,077-line Ruby file | 85.7 ms | 70.6 ms | 1.2× |
| Find a definition in a 4,423-line Ruby file | 59.7 ms | 49.8 ms | 1.2× |
| Outline the 743-line command parser | 52.0 ms | 50.2 ms | 1.04× |

Each row reports the median of 21 fresh processes per version on the same Linux host, alternating order after one warm-up pair. Tests used Ubuntu 24.04, Python 3.12.3 and Ruby 3.2.3 with the old dependency available. The timer covers process startup and execution. Tests checked exit status and both output streams for each lookup. The old installer's dependency checks produced different terminal output. Median child CPU for matched setup went from 195.5 to 9.6 ms.

The old default instructions used 2,468 bytes. The new version uses 583, a 76% reduction. Actual model costs depend on client behavior, caching and the task. No model was called in the benchmark. Claude installation changed scope from 113 files to seven and is excluded from the table. The previous implementation is outside this distribution.

To reproduce the large input and check the new helper locally, run these commands from the checkout.

```bash
work="$(mktemp -d)"
python3 -IB -c 'for i in range(3000): print(f"def f{i}():\n    return {i}\n")' > "$work/generated.py"
time python3 -IB scripts/ctx.py outline "$work/generated.py" > "$work/outline.txt"
time python3 -IB scripts/ctx.py def "$work/generated.py" f2900
```

Small lookups often spend more time starting Python than scanning the file. Measure your own projects before estimating time or cost savings.
