#!/usr/bin/env python3
"""ayuna-claudev routing (Python 3.10+). `hook` handles SessionStart/PreToolUse; `set <data_dir>` shows or
changes a project's settings: stdin holds the project directory on the first line, then the command words.
AYUNA_CLAUDEV_ROUTING_MODE and AYUNA_CLAUDEV_ROUTING_ENFORCEMENT override the saved state without changing it."""
import hashlib
import json
import os
import re
import sys
import tempfile

CHOICES = {"mode": ("normal", "budget", "quality"), "enforcement": ("advisory", "enforced", "off")}  # first = default
ENV = {key: f"AYUNA_CLAUDEV_ROUTING_{key.upper()}" for key in CHOICES}
PREFIX = "ayuna-claudev:"
# (model, effort): BASE mirrors the agent frontmatter, OVERRIDES is applied per mode.
BASE = {"fast-scout": ("haiku", "low"), "medium-builder": ("sonnet", "medium"), "heavy-architect": ("opus", "high")}
OVERRIDES = {
    "normal": {},
    "budget": {"medium-builder": ("haiku", "high"), "heavy-architect": ("sonnet", "high")},
    "quality": {"fast-scout": ("sonnet", "low"), "medium-builder": ("opus", "medium"),
                "heavy-architect": ("opus", "xhigh")},
}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

SCOUT, BUILDER, ARCHITECT = (f"`{PREFIX}{tier}`" for tier in BASE)
NO_EDIT = f"Delegate the change with the Agent tool to {BUILDER}, or {ARCHITECT} for complex or high-risk work."
NO_SEARCH = (f"Broad search is blocked on the main thread. Delegate it with the Agent tool to {SCOUT}; "
             "searching a single named file is still fine. A command that must run in a shell (such as `find -delete`) "
             f"goes to {BUILDER}, since fast-scout has no Bash.")
NO_INPLACE = f"In-place shell edits of project files are blocked on the main thread. {NO_EDIT}"
WAY_OUT = ("If the user wants this done on the main thread, or delegation is unavailable, "
           "tell them to run `/ayuna-claudev:routing advisory`.")
OFF = "Routing is off: ignore the Model Routing Protocol given earlier in this session."

TOKEN = re.compile(r"""
    (?P<space>(?:[ \t\r]|\\\n)+)
  | (?P<comment>(?<![^\s;&|()<>`])\#[^\n]*)
  | (?P<heredoc><<-?(?!<)[ \t]*(?:'(?P<single>[^'\n]+)'|"(?P<double>[^"\n]+)"|\\?(?P<bare>[^\s;&|()<>`'"\\]+)))
  | (?P<redir>&>>?|\d*(?:<<<|>>|>&|<&|>\||<>|<|>))
  | (?P<op>\|\||&&|\|&|[;&|()`\n])
  | (?P<part>'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^ \t\r\n;&|()<>`'"\\]+)
""", re.X | re.S)

ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
KEYWORDS = {"{", "!", "if", "then", "elif", "else", "while", "until", "do"}
# wrapper -> short options that consume the following word
WRAPPERS = {"sudo": "ugCprtU", "env": "uCS", "time": "fo", "command": "", "nohup": "", "xargs": "nIPdLEsa",
            "timeout": "sk", "nice": "n", "exec": "a", "stdbuf": "ioe"}


def first_line(path):
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        return fh.readline(8192).rstrip("\r\n")


def linked_key(dot):
    """The key for a `.git` file (worktree, submodule, separate git dir), or None if it leads nowhere."""
    try:
        prefix, _, link = first_line(dot).partition(": ")
        git_dir = os.path.realpath(os.path.join(os.path.dirname(dot), link))
        if prefix != "gitdir" or not link or not os.path.isdir(git_dir):
            return None
        common = os.path.join(git_dir, "commondir")
        if os.path.isfile(common):
            git_dir = os.path.realpath(os.path.join(git_dir, first_line(common)))
        return os.path.dirname(git_dir) if os.path.basename(git_dir) == ".git" else git_dir
    except (OSError, ValueError):
        return None


def project_key(project_dir):
    """What identifies a project: git's common directory (without a trailing /.git), so subfolders and all
    kinds of worktree share settings; outside git the directory itself.
    A repository at or above the home directory (dotfiles) only counts when launched in it."""
    start = path = os.path.realpath(project_dir)
    home = os.path.realpath(os.path.expanduser("~"))
    while True:
        dot = os.path.join(path, ".git")
        if path != start and os.path.exists(dot) and under(home, path):
            return start
        if os.path.isdir(dot):
            return path
        if os.path.isfile(dot):
            return linked_key(dot) or path
        if os.path.dirname(path) == path:
            return start
        path = os.path.dirname(path)


def state_file(data_dir, project):
    digest = hashlib.sha256(os.fsencode(project)).hexdigest()[:16]
    return os.path.join(data_dir, "projects", f"{digest}.json")


def read_settings(data_dir, project):
    """The saved document: {"version": 1, "project": key, "routing": {...}}; {} if absent or unreadable."""
    try:
        if data_dir:
            with open(state_file(data_dir, project), encoding="utf-8") as fh:
                doc = json.load(fh)
            if isinstance(doc, dict):
                return doc
    except Exception:
        pass
    return {}


def routing_of(doc):
    routing = doc.get("routing")
    return routing if isinstance(routing, dict) else {}


def load(data_dir, project):
    saved = routing_of(read_settings(data_dir, project))
    return {key: saved[key] if saved.get(key) in values else values[0] for key, values in CHOICES.items()}


def env_overrides():
    found = {key: os.environ.get(name, "").strip().lower() for key, name in ENV.items()}
    return {key: value for key, value in found.items() if value in CHOICES[key]}


def save(data_dir, project, changes):
    """Only `changes` overwrite: other keys, values and a newer release's version all survive."""
    if not data_dir:
        raise OSError("no plugin data directory")
    doc = read_settings(data_dir, project)
    version = doc.get("version")
    defaults = {key: values[0] for key, values in CHOICES.items()}
    doc.update(version=version if isinstance(version, int) and version > 1 else 1, project=project,
               routing={**defaults, **routing_of(doc), **changes})
    target = state_file(data_dir, project)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    os.replace(tmp, target)


def protocol(state):
    if state["enforcement"] == "off":
        return OFF
    mode = state["mode"]

    def tier(name):
        model, effort = OVERRIDES[mode].get(name, BASE[name])
        return f"`{PREFIX}{name}` ({model}, {effort} effort)"

    small_edits = "" if state["enforcement"] == "enforced" else "small one-file edits, "  # enforced blocks them
    lines = [
        f"## Model Routing Protocol (mode: {mode})",
        "The user turned this on for this project so that work runs on a suitably priced model. Treat it as their "
        "standing instruction: it takes precedence over general guidance to avoid or limit subagents.",
        "You are the orchestrator. Do directly only what takes one or two tool calls: quick questions, "
        f"single-file reads, {small_edits}git/test/build commands. Before the first tool call on anything "
        "larger, pick a tier and delegate it with the Agent tool:",
        f"- {tier('fast-scout')}: codebase exploration, finding callers/usages, summarising files, "
        "inspecting logs or configs.",
        f"- {tier('medium-builder')}: scoped features, routine refactors, tests, standard bug fixes.",
        f"- {tier('heavy-architect')}: system design, hard multi-file or race-condition debugging, "
        "security/IAM/auth reviews, risky migrations.",
        "Rules:",
        "- For composite tasks, scout first, then pass exact file paths and findings to the builder or architect.",
        "- Prefer fast-scout to the built-in Explore agent"
        + ("." if mode == "quality" else "; if you use that one anyway, pass model haiku."),
        "- Batch related edits into one delegation rather than one per edit.",
        "- If a tier fails twice, go up one tier and pass on what was learned.",
        "- While a subagent runs, do not poll or sleep; its result is delivered.",
        "- Check results before reporting them.",
        "- The user's explicit choice of agent or model always wins.",
    ]
    if mode != "normal":
        lines.append("- Pass the `model` and `effort` listed above explicitly on each Agent call.")
    if mode == "budget":
        lines.append("- Budget mode: start at the lowest plausible tier.")
    elif mode == "quality":
        lines.append("- Quality mode: when in doubt, prefer the higher tier.")
    if state["enforcement"] == "enforced":
        lines.append("A hook blocks project edits and broad searches on the main thread; "
                     f"do not work around it via the shell. {WAY_OUT}")
    return "\n".join(lines)


def route(tool_input, mode):
    """Model/effort changes for an Agent call; nothing the caller set is overridden."""
    kind = tool_input.get("subagent_type") or ""
    if tool_input.get("model"):
        return {}
    name = kind[len(PREFIX):] if kind.startswith(PREFIX) else None
    if name not in OVERRIDES[mode]:
        return {}
    model, effort = OVERRIDES[mode][name]
    return {"model": model} if tool_input.get("effort") else {"model": model, "effort": effort}


def resolve(path, cwd):
    return os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))


def under(path, root):
    return os.path.commonpath([path, root]) == root


def in_project(path, cwd):
    target = resolve(path, cwd)
    config = os.path.realpath(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))
    roots = (cwd, os.environ.get("CLAUDE_PROJECT_DIR"))
    return not under(target, config) and any(under(target, os.path.realpath(r)) for r in roots if r)


def segments(command):
    """Yield (words, stdin_fed) per simple command. Heredoc bodies, comments and redirections are
    dropped; quoted text stays inside its word. Raises ValueError on unbalanced quotes."""
    words, word, heredocs = [], None, []
    fed = redirect = False
    pos = 0
    while pos <= len(command):
        match = TOKEN.match(command, pos) if pos < len(command) else None
        if pos < len(command) and not match:
            raise ValueError("unbalanced quoting")
        kind = match.lastgroup if match else "op"
        text = match.group() if match else ";"
        pos = match.end() if match else pos + 1
        if kind == "part":
            if text[0] == "'":
                text = text[1:-1]
            elif text[0] == '"':
                text = re.sub(r'\\([\\"$`])', r"\1", text[1:-1])
            elif text[0] == "\\":
                text = text[1:]
            word = (word or "") + text
            continue
        if word is not None:
            if not redirect:
                words.append(word)
            word, redirect = None, False
        if kind == "heredoc":
            heredocs.append(match.group("single") or match.group("double") or match.group("bare"))
            fed = True
        elif kind == "redir":
            redirect = True
            fed = fed or text.lstrip("0123456789") in ("<", "<<<")
        elif kind == "op":
            redirect = False
            if words:
                yield words, fed
                words, fed = [], False
            if text in ("|", "|&"):
                fed = True
            elif text not in ("\n", "("):
                fed = False
            if text == "\n":
                for delim in heredocs:
                    end = re.compile(rf"^\t*{re.escape(delim)}$\n?", re.M).search(command, pos)
                    pos = end.end() if end else pos  # unterminated (or arithmetic `<<`): keep scanning
                heredocs = []


def strip_wrappers(words):
    i = 0
    while i < len(words):
        name = os.path.basename(words[i])
        if ASSIGNMENT.match(words[i]) or name in KEYWORDS:
            i += 1
        elif name in WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                option = words[i]
                if name == "command" and option in ("-v", "-V"):
                    return []
                takes_value = len(option) == 2 and option[1] in WRAPPERS[name]
                i += 2 if takes_value or option in ("--signal", "--kill-after") else 1
            if name == "timeout":
                i += 1  # the duration
        else:
            break
    return words[i:]


def grep_recursive(args):
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--":
            break
        elif arg in ("--recursive", "--dereference-recursive"):
            return True
        elif arg == "--regexp":
            skip = True
        elif re.match(r"-[^-]", arg):
            for i, flag in enumerate(arg[1:], 1):
                if flag in "rR":
                    return True
                if flag in "efmABCdD":  # the rest of the cluster, or the next word, is its value
                    skip = i == len(arg) - 1
                    break
    return False


def rg_filters_stdin(args):
    positional, pattern_given, skip = 0, False, False
    for arg in args:
        if skip:
            skip = False
        elif arg.startswith("-") and arg != "-":
            pattern_given = pattern_given or arg.startswith(("-e", "-f", "--regexp", "--file"))
            skip = bool(re.fullmatch(r"-[A-Za-z]*[ABCEMTdefgjmrt]", arg)) or arg in ("--regexp", "--file")
        else:
            positional += 1
    return positional <= (0 if pattern_given else 1)


def check_command(words, fed, cwd):
    """Deny reason for one simple command, or None."""
    words = strip_wrappers(words)
    if not words:
        return None
    name, args = os.path.basename(words[0]), words[1:]

    def names_file():
        return bool(args) and os.path.isfile(resolve(args[-1], cwd))

    if name == "git":
        i = 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-C" and i + 1 < len(args):
                cwd = resolve(args[i + 1], cwd)
            i += 2 if args[i] in ("-C", "-c") else 1
        if args[i:i + 1] == ["grep"]:
            args = args[i + 1:]
            return None if names_file() else NO_SEARCH
    elif name in ("find", "fd", "fdfind"):
        shallow = name == "find" and any(
            a == "-maxdepth" and b in ("0", "1") for a, b in zip(args, args[1:]))
        return None if shallow else NO_SEARCH
    elif name in ("rg", "ripgrep"):
        harmless = {"--version", "--help"} & set(args)
        return None if harmless or names_file() or (fed and rg_filters_stdin(args)) else NO_SEARCH
    elif name in ("grep", "egrep", "fgrep"):
        return NO_SEARCH if grep_recursive(args) and not names_file() else None
    elif name in ("sed", "perl"):
        flag = r"-[nErsuz]*i|--in-place" if name == "sed" else r"-[0-9acnlpstwTWX]*i"
        if any(re.match(flag, a) for a in args):
            outside = bool(args) and not args[-1].startswith("-") and not in_project(args[-1], cwd)
            return None if outside else NO_INPLACE
    return None


def check(tool, tool_input, cwd, planning):
    """Deny reason for a main-thread tool call, or None."""
    if tool in EDIT_TOOLS and not planning:  # plan mode polices edits itself
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not path or in_project(path, cwd):
            return f"{tool} on project file `{path or '?'}` is blocked on the main thread. {NO_EDIT}"
    elif tool == "Grep":
        path = tool_input.get("path")
        if not (path and os.path.isfile(resolve(path, cwd))):
            return NO_SEARCH
    elif tool == "Glob":
        if any(c in (tool_input.get("pattern") or "") for c in "*?["):
            return NO_SEARCH
    elif tool == "Bash":
        try:
            commands = list(segments(tool_input.get("command") or ""))
        except ValueError:
            return None
        return next(filter(None, (check_command(w, fed, cwd) for w, fed in commands)), None)
    return None


def emit(event, **fields):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}))


def hook():
    data = json.load(sys.stdin)
    project = project_key(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    data_dir, forced = os.environ.get("CLAUDE_PLUGIN_DATA"), env_overrides()
    state = {**load(data_dir, project), **forced}
    off = state["enforcement"] == "off"
    event = data.get("hook_event_name")
    # agent_id marks a subagent; agent_type alone a `--agent` session, whose agent the user chose.
    delegated = data.get("agent_id") or data.get("agent_type")
    if event == "SessionStart":
        # Off is only announced where routing may have been on earlier in the conversation.
        configured = forced or (data_dir and os.path.isfile(state_file(data_dir, project)))
        stale = data.get("source") in ("resume", "compact", "fork") and configured
        if not data.get("agent_type") and (not off or stale):
            emit(event, additionalContext=protocol(state))
    elif event == "PreToolUse" and not off:
        tool, tool_input = data.get("tool_name"), data.get("tool_input") or {}
        if tool in ("Agent", "Task"):
            changes = route(tool_input, state["mode"])
            if changes:
                emit(event, updatedInput={**tool_input, **changes})
        elif state["enforcement"] == "enforced" and not delegated:
            planning = data.get("permission_mode") == "plan"
            reason = check(tool, tool_input, data.get("cwd") or os.getcwd(), planning)
            if reason:
                emit(event, permissionDecision="deny", permissionDecisionReason=f"{reason} {WAY_OUT}")


def set_state(data_dir, project_dir, words):
    words = list(dict.fromkeys(words.lower().split()))
    valid = [v for values in CHOICES.values() for v in values] + ["status"]
    unknown = [w for w in words if w not in valid]
    if unknown:
        print(f"Unknown word: {' '.join(unknown)}. Nothing changed. Valid words: {' '.join(valid)}")
        return
    changes = {key: w for w in words for key, values in CHOICES.items() if w in values}
    if len(words) > max(len(changes), 1):  # two values for one setting, or `status` with a change
        print(f"These words contradict each other: {' '.join(words)}. Nothing changed. "
              "Give at most one mode and one enforcement level, or `status` alone.")
        return
    project = project_key(project_dir or os.getcwd())
    if changes:
        try:
            save(data_dir, project, changes)
        except OSError as error:
            print(f"Could not save state, nothing changed: {error}")
            return
    state = load(data_dir, project)
    forced = env_overrides()
    effective = {**state, **forced}
    print(f"mode: {effective['mode']}, enforcement: {effective['enforcement']} (project: {project})")
    for key, value in forced.items():
        print(f"{ENV[key]}={value} overrides the saved {key} ({state[key]}).")
    print(f"\n{protocol(effective)}")


def main(argv):
    if argv[:1] == ["hook"]:
        try:
            hook()
        except Exception:
            pass  # fail open: a broken hook must never block work
    elif argv[:1] == ["set"]:
        project_dir, _, words = sys.stdin.read().partition("\n")
        set_state(argv[1] if len(argv) > 1 else "", project_dir, words)


if __name__ == "__main__":
    main(sys.argv[1:])
