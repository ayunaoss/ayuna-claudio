# ayuna-claudev

A Claude Code plugin that keeps the main thread as an orchestrator and sends other work to three subagents,
each with its own model and effort. At session start the main thread receives a short routing protocol; a
hook sets the tier models for the current mode, has agents check their edits and, if you turn enforcement on,
blocks project edits and broad searches there.

## Does it save money?

With Opus as the main model, yes: about half. With Sonnet as the main model, not dependably.

| Main model and mode | Cost of three tasks | Compared with the same model alone | Runs |
|---|---|---|---|
| Opus alone | $3.86 | | 3 |
| Opus, `normal` | $1.68 | **56% less** | 8 |
| Sonnet alone | $1.12 | | 5 |
| Sonnet, `normal` | $1.55 | 38% more; about the same without one run that picked the wrong tier | 8 |
| Sonnet, `budget` | $1.06 | 5% less, varying widely | 8 |

- **Working on Opus?** Use `normal`. This is where the plugin pays off.
- **Working on Sonnet?** Choosing Sonnet is already most of the saving. `budget` usually cost less ($0.18 to $0.32 a task),
  but one run did not delegate ($0.50) and one had its work sent back for two missed requirements ($1.02).
- **Checking costs money.** That $1.02 run ended with better code than the cheap ones. Verification trades some of the
  saving for quality.
- **Small jobs** can cost more when delegated, so the protocol keeps work of one or two tool calls on the main thread.

**Quality** was about the same in every setup. No run broke the project's own tests, and each missed at most two of
24 to 30 hidden tests. An independent reviewer scored 15 of the patches without knowing their origin: setups with
the plugin averaged 6.5 to 7.2 out of 10, those without it 6.7. Every setup, Opus alone included, wrote at least one
patch with a defect the tests did not catch, so review the result as you would any other.

**How this was measured:** real sessions in December 2026 (Opus 5.5, Sonnet 5.5, Haiku 5.5) on three medium-sized
features with clearly stated requirements in one Python project, Python-Markdown. The table adds up the average cost of
each task, counting every run. It is a small sample, with one to three runs per task (four in one case), and the runs
span the versions made during development, so expect other numbers on your work. The wrong-tier run sent a feature to
the Opus architect and cost $2.30 instead of about $0.45. The protocol was tightened after it and this has not recurred, but
nothing makes it impossible.

## Requirements

- Claude Code 2.1.339 or later.
- `python3` 3.10 or later on PATH. Tested on 3.12 and 3.13; 3.10 is the declared minimum, checked for syntax only.
- Linux (tested). macOS and WSL should work but have not been tested. Native Windows is not supported.

## Install

The plugin is off until you enable it for a project. Where it is not enabled it adds nothing: no agents,
command, hooks or protocol.

```
claude plugin marketplace add ayunaoss/ayuna-claudio
```

Run `enable` and `disable` from the project's root folder, and always with `--scope`. After installing, Claude
Code suggests an `enable` command without a scope: that one turns the plugin on in every project.

### Global, enabled per project (recommended)

```
cd ~ && claude plugin install ayuna-claudev@ayuna-claudio          # once; stays off
claude plugin enable ayuna-claudev@ayuna-claudio --scope local     # in each project; or --scope project
```

Install from a folder where the plugin is not already enabled, such as your home folder. Run inside a project
that enables it, Claude Code's global install turns it on in every project. To undo that:

```
claude plugin disable ayuna-claudev@ayuna-claudio --scope user
```

Turn it off again in one project (use the scope you enabled it with):

```
claude plugin disable ayuna-claudev@ayuna-claudio --scope local
```

### Single project only

Installing does not enable it, so both commands are needed. Use `local` or `project` in both.

```
claude plugin install ayuna-claudev@ayuna-claudio --scope local
claude plugin enable ayuna-claudev@ayuna-claudio --scope local
```

Turn it off with the `disable` command above.

### Which scope

| Scope | Written to | Who gets it | Subfolder launch | Git worktrees |
|---|---|---|---|---|
| `local` | `.claude/settings.local.json` | just you | enabled | enabled |
| `project` | `.claude/settings.json` (commit it) | you and teammates | **not** enabled | enabled, once committed |

Teammates need the marketplace added; if the plugin then does not load, they also run the `install` command
with `--scope project`.

### Uninstall

Once a project has used the plugin, Claude Code also keeps an installation record for that project, and
removing only the global one leaves the plugin running there. In each project that uses it, then once globally:

```
claude plugin uninstall ayuna-claudev@ayuna-claudio --scope local     # or project
claude plugin uninstall ayuna-claudev@ayuna-claudio --scope user
```

Removing the last installation also deletes the saved settings.

To try the plugin without installing: `claude --plugin-dir plugins/ayuna-claudev`.

## Tiers and modes

Model / effort per mode:

| Agent | Used for | normal | budget | quality |
|---|---|---|---|---|
| `ayuna-claudev:fast-scout` | exploration, callers, summaries, logs | haiku / low | haiku / low | sonnet / low |
| `ayuna-claudev:medium-builder` | scoped features, refactors, tests, bug fixes | sonnet / medium | haiku / high | opus / medium |
| `ayuna-claudev:heavy-architect` | design, hard debugging, security, migrations | opus / high | sonnet / high | opus / xhigh |

A `model` set explicitly on an Agent call is never overridden (nor is its effort), and neither is an explicit `effort`.
The models also apply to Agent calls made by subagents. Other agents, including `Explore`, are never changed; the
protocol only asks for haiku when the built-in `Explore` is used in normal or budget mode.

In budget and quality mode under auto permission mode, an Agent call whose input the hook changed is refused once ("a hook changed this
call's input after auto mode reviewed it"); Claude then retries with `model` and `effort` set, which succeeds.
The budget and quality protocol asks for both up front to avoid the extra round.

Delegated agents have only the tools listed in their definition, so no MCP tools or skills.

## Verification and escalation

Cheaper models only pay off if their work holds up, so the plugin asks for three checks:

1. **The agent checks itself.** The builder looks for everything that depends on what it changes and tests each
   requirement. If the builder or architect changed files but ran no test, build or lint after its last edit, a
   hook sends it back. An agent is sent back at most once, so this cannot loop.
2. **The main thread reviews.** The protocol has it read the diff, not only the agent's report, against each
   requirement.
3. **Failed work escalates.** The same agent gets the exact failure once. If it fails again or reports
   `BLOCKED:`, the next tier up takes over with what was tried. If the architect fails too, Claude stops and tells
   you what is unresolved.

Only the send-back is enforced by a hook; the rest are instructions, which Claude can miss. All of it applies in
`advisory` and `enforced`, and none of it in `off`.

## Enforcement

- `advisory` (default): protocol, a one-line reminder with each prompt, model rewrites and verification; nothing
  is denied on the main thread.
- `enforced`: the hook denies, on the main thread only, edits to files inside the project (except
  under the Claude config dir), Grep over anything but a single file, wildcard Glob, and in Bash: `find`, `fd`,
  recursive `grep`, `rg`, `git grep` and `sed -i` / `perl -i`. In plan mode the edit-tool check is skipped.
  Every denial tells you the way out: `/ayuna-claudev:routing advisory`.
- `off`: no reminder, rewrites, verification or denials; a resumed or compacted session is told to ignore the earlier protocol.

Subagents are not restricted. Sessions started with `--agent` are not enforced and get no protocol, because
you chose that agent. For the edit check, "project" means the directory Claude Code was launched in
and the session's current directory.

If you turn on `enforced`, override it with `advisory` for headless runs and for sessions where the Agent tool
is disabled or denied. It also stops other plugins and skills from editing project files on the main thread.

## Command

```
/ayuna-claudev:routing [normal|budget|quality] [advisory|enforced|off]
```

Give at most one mode and one enforcement level; contradictory words change nothing. With no argument, or
`status` alone, it shows the current settings and which project they belong to. The model cannot invoke it.

Settings are per project, stored in the plugin's data directory (not in your repository). A repository's
subfolders and worktrees (bare layouts included) share one setting; a submodule has its own; outside git it is the launch folder. A
repository at or above your home folder counts only when you launch in it. A
change affects other open sessions of the same project immediately, without telling them.

### Environment overrides

`AYUNA_CLAUDEV_ROUTING_MODE` and `AYUNA_CLAUDEV_ROUTING_ENFORCEMENT` take the same values as the command and win over the saved
settings, which they do not change. The command shows when one is in effect.

- Per run: `AYUNA_CLAUDEV_ROUTING_ENFORCEMENT=advisory claude -p ...`
- Per project, in `.claude/settings.json`: `{"env": {"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "advisory"}}`

## Tips

- A plugin cannot set the main thread's model. Use `/model sonnet`, or `"model": "sonnet"` in settings.

## Known gaps

The hook is a guardrail, not a sandbox.

- Shell redirection (`cat > file`, `tee`) and other ways of writing files are not blocked.
- Searches hidden from the parser are not seen: `"$(find .)"` inside quotes, `bash -c '...'`, scripts, aliases.
- Relative paths are resolved against the session's working directory; a `cd` within the command is not followed.
- In-place `sed`/`perl` and single-file searches are judged by the last argument only.
- A command with unbalanced quotes, or any error in the hook itself, is allowed through.
- With `python3` missing, nothing is enforced.
- Verification recognises checks and shell edits by their names and usual forms. An unusual test command or an edit
  that was refused can cause one needless send-back; a refused check counts as run; and files changed by a custom
  script are not noticed.
- The model cannot invoke the routing command, but a shell call to the script behind it can change the setting:
  without a prompt during the turn in which you run the command, or whenever permissions are skipped.

## Compatibility

This plugin uses semantic versioning.

Stable within a major version: the plugin, marketplace, agent and command names; command words; environment
variables and their precedence over saved settings; saved settings; defaults; off until enabled; an explicit
`model` or `effort` wins; any internal error lets the call through.

May change in minor releases: the models and efforts behind tiers and modes, protocol wording, denial text,
the reminder, how verification and the send-back work, agent prompts and tool lists, the minimum Claude Code and Python versions, exactly which shell commands `enforced` catches, and the files under `scripts/` and `tests/`. New command words,
environment variables and settings keys may be added.

See [CHANGELOG.md](CHANGELOG.md); maintainers, see [DESIGN.md](DESIGN.md). MIT licensed.

## Tests

```
python3 -m unittest discover -s plugins/ayuna-claudev/tests
python3 plugins/ayuna-claudev/tests/e2e.py
```

`e2e.py` runs the real `claude` CLI against a mock API on localhost (no login, no cost); it is skipped if
`claude` is not on PATH.
