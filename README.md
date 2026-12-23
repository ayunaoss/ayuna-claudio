# ayuna-claudio

A marketplace of Ayuna plugins for Claude Code.

| Plugin | What it does |
|---|---|
| [ayuna-claudev](plugins/ayuna-claudev/README.md) | Routes work to subagents on suitably priced models |

```
claude plugin marketplace add <path-or-repo>
claude plugin install ayuna-claudev@ayuna-claudio
claude plugin enable ayuna-claudev@ayuna-claudio --scope local   # run in each project that should use it
```

Each plugin has its own folder under `plugins/`, with its own version, changelog and tests, and an entry in
`.claude-plugin/marketplace.json`. MIT licensed.
