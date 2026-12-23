---
name: routing
description: Show or change the ayuna-claudev routing mode and enforcement level for this project.
argument-hint: "[normal|budget|quality] [advisory|enforced|off]"
disable-model-invocation: true
allowed-tools: Bash(python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/router.py" set *)
---
```!
python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/router.py" set "${CLAUDE_PLUGIN_DATA}" <<'AYUNA_END'
${CLAUDE_PROJECT_DIR}
$ARGUMENTS
AYUNA_END
```

Tell the user the result (mode, enforcement and project, or why nothing changed) in one line, follow the printed protocol from now on, and do nothing else.
