# ayuna-claudio

A marketplace of Ayuna plugins for Claude Code.

| Plugin | What it does |
|---|---|
| [ayuna-claudev](plugins/ayuna-claudev/README.md) | Routes work to subagents on suitably priced models |

```
claude plugin marketplace add ayunaoss/ayuna-claudio
cd ~ && claude plugin install ayuna-claudev@ayuna-claudio         # not inside a project that already uses it
claude plugin enable ayuna-claudev@ayuna-claudio --scope local    # in the root of each project that should use it
```

Keep the `--scope`: without it, `enable` turns the plugin on in every project.

Each plugin has its own folder under `plugins/`, with its own version, changelog and tests, and an entry in
`.claude-plugin/marketplace.json`. MIT licensed.
