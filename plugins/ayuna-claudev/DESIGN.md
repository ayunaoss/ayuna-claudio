# Design notes

For maintainers: the reasons that the code does not show. The frozen surface is in `tests/test_contract.py`.

## Claude Code behaviour we depend on

- **`agent_id` vs `agent_type`.** `agent_id` marks a call from inside a subagent. `agent_type` is also set on
  the main thread of a `--agent X` session, so `agent_type` without `agent_id` means the user chose that agent,
  which may have no Agent tool. Neither is enforced against.
- **Agent tool lists.** Adding Bash to an agent makes Claude Code drop Grep and Glob. `fast-scout` therefore
  has exactly `Read, Grep, Glob`.
- **`defaultEnabled` lives on the marketplace entry.** In `plugin.json` it also disables `--plugin-dir` loads.
  Another marketplace listing this plugin needs the field on its entry too.
- **Model rewrite is a fallback.** Auto mode refuses an Agent call whose input a hook changed, once; the retry
  succeeds. So the budget and quality protocol asks the model to pass `model` and `effort` itself, and the
  rewrite catches the calls where it does not.
- **Protocol wording.** Sonnet and Opus ignored a plain "you are the orchestrator, delegate the rest" in
  advisory mode, even on large tasks. They delegated once the text said the user turned this on, that it takes
  precedence over guidance to limit subagents, and gave a concrete threshold (one or two tool calls, decided
  before the first call). Re-check with live models before rewording those lines; no test here can.

## Choices

- **Native plugin scopes** decide on or off per project. Our own switch would leave agents, command and hooks
  loaded in projects that never asked for them.
- **Fail open.** The hook is a guardrail, not a sandbox: a bug or an unparsable command must not stop work.
- **The command is not model-invocable,** so the model does not switch off its own guard by accident; a shell call
  to the script still can. Its `allowed-tools`
  rule names this script only; a broad Python rule would pre-approve any Python for that turn.

## Verification

- **A marker file, not the transcript.** PreToolUse already sees each edit and shell call, so an edit creates
  `<data>/unchecked/<hash of agent_id>`, a check removes it, and finding it at the end means the work is
  unchecked. The transcript's format is not documented and it can lag behind. When an agent is
  sent back, its marker says "sent" for good: a marker that new edits could renew made an agent loop 15 times
  in a test.
- **Two places to catch the end.** In auto mode an agent reports through the `SubagentHandback` tool, where only a
  PreToolUse denial comes in time. In other modes `SubagentStop` does it.
- **No extra reviewing agent.** In our benchmark every builder ran its tests, and the one missed requirement passed
  them: code that depended on the change was overlooked. Hence the instructions to look for dependent code and
  to read the diff, which cost far less than a second model reading everything again.
  They have a price: in one budget run the review found two missed requirements, and fixing them took the task from
  about $0.20 to $1.02.
- **The reminder on each prompt** exists because one benchmark run ignored the protocol given at session start. It
  is left out for our own command, where the hook runs before `off` is saved and would contradict it, and when a
  subagent reports back, which also arrives as a prompt.
- **The architect is described as a last resort,** in the protocol and in its own description, because a run that
  picked it for an ordinary feature cost over five times as much. Re-check tier choice with live models before
  rewording either.

## Project key

Settings are keyed on git's common directory, without a trailing `/.git`. A `.git` file is followed to its git
directory and then through that directory's `commondir`, as git does, so subfolders and every kind of worktree
(normal, bare hub, separate git dir) share one key; a submodule is keyed on its own `.git/modules/<name>`. A
`.git` file that leads nowhere is ignored. A repository at or above the home directory (dotfiles) counts only
when launched in it, or every folder below would share one setting. No subprocess: the hook runs on each
matching tool call. The file name is the first 16 hex of SHA-256 of the key. Changing any of this orphans
saved settings.

## Running the script

`python3 -I` ignores `PYTHONPATH` and the user's site packages, so a project's own `random.py` cannot break the
hook. The command passes the project path and its arguments through a quoted heredoc, so neither is ever
parsed as shell code. Only this plugin's agents are rewritten: a user's own `Explore` replaces the built-in one
and must keep its model.

## Settings schema

`{"version": 1, "project": <key>, "routing": {"mode": ..., "enforcement": ...}}`

Unknown top-level keys, unknown keys in `routing` and a higher `version` survive a save, so an older release
never destroys a newer one's settings. An unknown value reads as the default and is rewritten only when the
user sets that key. A document or `routing` that is not an object is replaced.

## Python

3.10 is the minimum. `tests/test_contract.py` checks syntax with `ast.parse(feature_version=(3, 10))`, which is
best effort and says nothing about library calls.
