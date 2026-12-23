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
- **The command is not model-invocable,** so the model cannot switch off its own guard. Its `allowed-tools`
  rule names this script only; a broad Python rule would pre-approve any Python for that turn.

## Project key

Settings are keyed on the main repository root, so subfolders and worktrees share them: a `.git` directory, or
a `.git` file pointing into `<main>/.git/worktrees/`. Submodules stand alone. A repository at or above the home
directory (dotfiles) counts only when launched in it, or every folder below would share one setting. No
subprocess: the hook runs on each matching tool call. The file name is the first 16 hex of SHA-256 of the key.

## Settings schema

`{"version": 1, "project": <key>, "routing": {"mode": ..., "enforcement": ...}}`

Unknown top-level keys, unknown keys in `routing` and a higher `version` survive a save, so an older release
never destroys a newer one's settings. An unknown value reads as the default and is rewritten only when the
user sets that key. A document or `routing` that is not an object is replaced.

## Python

3.8 is the minimum. `tests/test_contract.py` checks syntax with `ast.parse(feature_version=(3, 8))`, which is
best effort and says nothing about library calls.
