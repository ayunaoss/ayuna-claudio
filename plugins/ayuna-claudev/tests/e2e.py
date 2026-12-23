#!/usr/bin/env python3
"""End to end: the real `claude` CLI, with this plugin, against a scripted mock Messages API on localhost.
A prompt holding SCRIPT:<json list of [tool, input]> is played back one tool call per turn."""
import hashlib
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(PLUGIN))
ID = "ayuna-claudev@ayuna-claudio"
MAX_REQUESTS = 60
IDS = itertools.count(1)
BODIES = {"fast-scout": "Locate the requested files", "medium-builder": "Implement the requested change cleanly",
          "heavy-architect": "Reason thoroughly about edge cases"}


def texts(content):
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in content if b.get("type") == "text"]


def script_of(messages):
    for message in messages:
        if message["role"] == "user":
            for text in texts(message["content"]):
                if "SCRIPT:" in text:
                    return json.JSONDecoder().raw_decode(text[text.index("SCRIPT:") + 7:])[0]
    return []


class Mock(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send(self, body, ctype="application/json"):
        data = body.encode()
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.send("{}")

    def do_HEAD(self):
        self.send("")

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or "{}")
        if not self.path.startswith("/v1/messages"):
            return self.send("{}")
        if "count_tokens" in self.path:
            return self.send('{"input_tokens":10}')
        with self.server.lock:
            self.server.requests.append(req)
            count = len(self.server.requests)
        steps = script_of(req["messages"])
        if not steps and req.get("tools"):
            steps = self.server.script
        done = sum(b.get("type") == "tool_use" for m in req["messages"]
                   if m["role"] == "assistant" and isinstance(m["content"], list) for b in m["content"])
        number = next(IDS)
        if req.get("tools") and done < len(steps) and count <= MAX_REQUESTS:
            name, tool_input = steps[done]
            block = {"type": "tool_use", "id": f"toolu_mock{number}", "name": name, "input": tool_input}
            start, stop = {**block, "input": {}}, "tool_use"
            delta = {"type": "input_json_delta", "partial_json": json.dumps(tool_input)}
        else:
            block = {"type": "text", "text": "DONE"}
            start, stop = {"type": "text", "text": ""}, "end_turn"
            delta = {"type": "text_delta", "text": "DONE"}
        msg = {"id": f"msg_mock{number}", "type": "message", "role": "assistant", "model": req["model"],
               "content": [block], "stop_reason": stop, "stop_sequence": None,
               "usage": {"input_tokens": 1, "output_tokens": 1}}
        if not req.get("stream"):
            return self.send(json.dumps(msg))
        events = [
            {"type": "message_start", "message": {**msg, "content": [], "stop_reason": None}},
            {"type": "content_block_start", "index": 0, "content_block": start},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
             "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        ]
        self.send("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events), "text/event-stream")


def clean_env(cfg, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "AYUNA_CLAUDEV", "GIT_"))}
    env.update(CLAUDE_CONFIG_DIR=cfg, PYTHONDONTWRITEBYTECODE="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return {**env, **extra}


def state_path(cfg, data_name, project):
    digest = hashlib.sha256(os.path.realpath(project).encode()).hexdigest()[:16]
    return os.path.join(cfg, "plugins", "data", data_name, "projects", digest + ".json")


class Run:
    """One `claude -p` run. Loads the plugin with --plugin-dir unless `installed`."""

    def __init__(self, root, prompt, state=None, args=(), env=None, script=(), installed=False, cwd=None):
        self.cfg, self.work = os.path.join(root, "cfg"), os.path.join(root, "work")
        self.state_file = state_path(self.cfg, "ayuna-claudev-inline", self.work)
        os.makedirs(self.cfg, exist_ok=True)
        os.makedirs(self.work, exist_ok=True)
        if state:
            os.makedirs(os.path.dirname(self.state_file))
            with open(self.state_file, "w") as fh:
                json.dump({"version": 1, "routing": state}, fh)
        self.prompt = prompt(self.work) if callable(prompt) else prompt
        self.args, self.env, self.script = args, env or {}, list(script)
        self.plugin = [] if installed else ["--plugin-dir", PLUGIN]
        self.cwd = cwd or self.work

    def execute(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        server.requests, server.lock, server.script = [], threading.Lock(), self.script
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = clean_env(self.cfg, ANTHROPIC_API_KEY="dummy",
                        ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_address[1]}", **self.env)
        try:
            done = subprocess.run(["claude", "-p", *self.plugin, *self.args], input=self.prompt,
                                  cwd=self.cwd, env=env, capture_output=True, text=True, timeout=45)
        finally:
            server.shutdown()
            server.server_close()
        self.requests = server.requests
        check(done.returncode == 0, f"claude exit {done.returncode}: {done.stderr or done.stdout}")
        check(0 < len(self.requests) < MAX_REQUESTS, f"{len(self.requests)} requests")
        return self


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def system_of(req):
    return "\n".join(texts(req.get("system", "")))


def first_user(req):
    return "\n".join(t for m in req["messages"][:1] for t in texts(m["content"]))


def seen(req):
    """(model, effort) of a request."""
    return req["model"], (req.get("output_config") or {}).get("effort")


def tier_requests(run, tier):
    found = [r for r in run.requests if BODIES[tier] in system_of(r)]
    check(found, f"no request from {tier}")
    return found


def agent(kind, prompt):
    return ["Agent", {"subagent_type": kind, "description": "d", "prompt": prompt}]


def tiers_scenario(root, mode, expected):
    """expected: tier -> (model family, effort)."""
    calls = [agent(f"ayuna-claudev:{t}", f"go {t}") for t in BODIES]
    run = Run(root, "SCRIPT:" + json.dumps(calls), {"mode": mode, "enforcement": "enforced"})
    run.execute()
    main = run.requests[0]
    check(f"Model Routing Protocol (mode: {mode})" in json.dumps(main), "protocol missing on main thread")
    for name, (family, effort) in expected.items():
        for req in tier_requests(run, name):
            model, level = seen(req)
            check(family in model, f"{name}: model {model}, wanted {family}")
            check(level == effort, f"{name}: effort {level}, wanted {effort}")
    tools = {t["name"] for t in tier_requests(run, "fast-scout")[0]["tools"]}
    check({"Grep", "Glob"} <= tools, f"fast-scout tools: {tools}")
    return "; ".join(f"{n}={'/'.join(str(x) for x in seen(r))}" for n, r in
                     [(t, tier_requests(run, t)[0]) for t in BODIES])


def normal(root):
    return tiers_scenario(root, "normal", {"fast-scout": ("haiku", "low"), "medium-builder": ("sonnet", "medium"),
                                           "heavy-architect": ("opus", "high")})


def budget(root):
    return tiers_scenario(root, "budget", {"fast-scout": ("haiku", "low"), "medium-builder": ("haiku", "high"),
                                           "heavy-architect": ("sonnet", "high")})


def quality(root):
    return tiers_scenario(root, "quality", {"fast-scout": ("sonnet", "low"), "medium-builder": ("opus", "medium"),
                                            "heavy-architect": ("opus", "xhigh")})


def tool_results(req):
    return [json.dumps(b) for m in req["messages"] if isinstance(m["content"], list)
            for b in m["content"] if b.get("type") == "tool_result"]


def enforced(root):
    def prompt(work):
        def write(name):
            return ["Write", {"file_path": os.path.join(work, name), "content": "x\n"}]
        builder = "SCRIPT:" + json.dumps([write("by_builder.txt")])
        return "SCRIPT:" + json.dumps([["Bash", {"command": "grep -rn x ."}], write("by_main.txt"),
                                       agent("ayuna-claudev:medium-builder", builder)])

    run = Run(root, prompt, ENFORCED, args=ACCEPT)
    run.execute()
    results = max((tool_results(r) for r in run.requests
                   if not any(body in system_of(r) for body in BODIES.values())), key=len)
    check("Broad search is blocked" in results[0], f"grep not denied: {results[0]}")
    check("is blocked on the main thread" in results[1], f"write not denied: {results[1]}")
    check(not os.path.exists(os.path.join(run.work, "by_main.txt")), "main-thread file was created")
    tier_requests(run, "medium-builder")
    check(os.path.exists(os.path.join(run.work, "by_builder.txt")), "builder's write failed")


def command(root):
    """Launched from a subfolder, the setting is filed under the repository root."""
    work = os.path.join(root, "work")
    subprocess.run(["git", "init", "-q", work], check=True, env=clean_env(root), timeout=20)
    os.mkdir(os.path.join(work, "sub"))
    run = Run(root, "/ayuna-claudev:routing budget advisory", cwd=os.path.join(work, "sub")).execute()
    with open(run.state_file) as fh:
        state = json.load(fh)
    wanted = {"version": 1, "project": os.path.realpath(work),
              "routing": {"mode": "budget", "enforcement": "advisory"}}
    check(state == wanted, f"state: {state}")
    sent = json.dumps([r["messages"] for r in run.requests])
    check(f"mode: budget, enforcement: advisory (project: {os.path.realpath(work)})" in sent,
          "command output did not reach the model")
    check("Model Routing Protocol (mode: budget)" in sent, "new protocol did not reach the model")


class Installed:
    """The plugin installed from this repo's marketplace into an isolated config, with two git projects."""

    def __init__(self, root, scope):
        root = os.path.realpath(root)
        self.root, self.cfg = root, os.path.join(root, "cfg")
        self.a, self.b, self.tree = (os.path.join(root, n) for n in ("a", "b", "tree"))
        self.sub = os.path.join(self.a, "sub")
        for path in (self.cfg, self.sub, self.b):
            os.makedirs(path)
        for path in (self.a, self.b):
            self.call(path, "git", "init", "-q")
        self.plugin(self.a, "marketplace", "add", REPO)
        self.plugin(self.a, "install", ID, "--scope", scope)

    def call(self, cwd, *command):
        done = subprocess.run(command, cwd=cwd, env=clean_env(self.cfg), capture_output=True, text=True, timeout=30)
        check(done.returncode == 0, f"{command}: {done.stdout}{done.stderr}")
        return done.stdout

    def plugin(self, cwd, *args):
        return self.call(cwd, "claude", "plugin", *args)

    def enabled(self, cwd):
        return any(p["enabled"] for p in json.loads(self.plugin(cwd, "list", "--json")) if p["id"] == ID)

    def add_worktree(self):
        self.call(self.a, "git", "add", "-A")
        self.call(self.a, "git", "commit", "-qm", "x", "--allow-empty")
        self.call(self.a, "git", "worktree", "add", "-q", self.tree)

    def session(self, cwd):
        """Everything a session started in cwd sends to the API."""
        return json.dumps(Run(self.root, "hello", installed=True, cwd=cwd).execute().requests)


def scope_scenario(root, install, enable):
    setup = Installed(root, install)
    check(not setup.enabled(setup.a) and not setup.enabled(setup.b), "enabled straight after install")
    setup.plugin(setup.a, "enable", ID, "--scope", enable)
    setup.add_worktree()
    seen_in = {name: setup.enabled(path) for name, path in
               (("a", setup.a), ("b", setup.b), ("worktree", setup.tree), ("sub", setup.sub))}
    # Subfolders differ by scope: project settings are only read from the launch directory.
    wanted = {"a": True, "b": False, "worktree": True, "sub": enable == "local"}
    check(seen_in == wanted, f"enabled: {seen_in}, wanted {wanted}")
    for name, path in (("a", setup.a), ("b", setup.b), ("worktree", setup.tree), ("sub", setup.sub)):
        sent = setup.session(path)
        if wanted[name]:
            check("Model Routing Protocol" in sent, f"{name}: no protocol")
        else:
            check("ayuna-claudev:" not in sent and "Model Routing Protocol" not in sent, f"{name}: plugin leaked")
    setup.plugin(setup.a, "disable", ID, "--scope", enable)
    check(not setup.enabled(setup.a), "still enabled after disable")
    check("ayuna-claudev:" not in setup.session(setup.a), "plugin still loads after disable")


def install_user_project(root):
    scope_scenario(root, "user", "project")


def install_user_local(root):
    scope_scenario(root, "user", "local")


def install_project(root):
    scope_scenario(root, "project", "project")


def install_local(root):
    scope_scenario(root, "local", "local")


ACCEPT = ("--permission-mode", "acceptEdits")
ENFORCED = {"mode": "normal", "enforcement": "enforced"}


def put(work, name, content):
    with open(os.path.join(work, name), "w") as fh:
        fh.write(content)
    return os.path.join(work, name)


def read(run, name):
    path = os.path.join(run.work, name)
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return fh.read()


def write_call(work, name="by_main.txt"):
    return "SCRIPT:" + json.dumps([["Write", {"file_path": os.path.join(work, name), "content": "x\n"}]])


def results_of(run):
    return max((tool_results(r) for r in run.requests), key=len)


def agent_session(root):
    run = Run(root, write_call, ENFORCED, args=("--agent", "ayuna-claudev:medium-builder", *ACCEPT))
    run.execute()
    check(BODIES["medium-builder"] in system_of(run.requests[0]), "--agent was not applied")
    check(read(run, "by_main.txt") == "x\n", f"write refused: {results_of(run)}")
    check("Model Routing Protocol" not in json.dumps(run.requests), "protocol sent to an --agent session")


def builder_edits(root):
    notebook = {"nbformat": 4, "nbformat_minor": 5, "metadata": {},
                "cells": [{"id": "c1", "cell_type": "code", "metadata": {}, "source": "old = 1",
                           "outputs": [], "execution_count": None}]}

    def prompt(work):
        code, book = put(work, "a.py", "old = 1\n"), put(work, "n.ipynb", json.dumps(notebook))
        inner = [["Read", {"file_path": code}],
                 ["Edit", {"file_path": code, "old_string": "old", "new_string": "new"}],
                 ["Read", {"file_path": book}],
                 ["NotebookEdit", {"notebook_path": book, "cell_id": "c1", "new_source": "new = 2"}]]
        return "SCRIPT:" + json.dumps([agent("ayuna-claudev:medium-builder", "SCRIPT:" + json.dumps(inner))])

    run = Run(root, prompt, ENFORCED, args=ACCEPT)
    run.execute()
    results = max((tool_results(r) for r in tier_requests(run, "medium-builder")), key=len)
    check(read(run, "a.py") == "new = 1\n", f"Edit failed: {results}")
    check("new = 2" in read(run, "n.ipynb"), f"NotebookEdit failed: {results}")


def default_advisory(root):
    run = Run(root, write_call, args=ACCEPT)
    run.execute()
    check(read(run, "by_main.txt") == "x\n", f"write refused by default: {results_of(run)}")


def env_override(root):
    run = Run(root, write_call, ENFORCED, args=ACCEPT, env={"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "advisory"})
    run.execute()
    check(read(run, "by_main.txt") == "x\n", f"write refused: {results_of(run)}")


def project_env(root):
    run = Run(root, write_call, ENFORCED, args=ACCEPT)
    os.mkdir(os.path.join(run.work, ".claude"))
    put(run.work, ".claude/settings.json", json.dumps({"env": {"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "advisory"}}))
    run.execute()
    check(read(run, "by_main.txt") == "x\n", f"write refused: {results_of(run)}")


def own_explore(root):
    """A user's own Explore agent replaces the built-in one and must keep its model."""
    run = Run(root, "SCRIPT:" + json.dumps([agent("Explore", "look")]))
    os.makedirs(os.path.join(run.work, ".claude", "agents"))
    put(run.work, ".claude/agents/Explore.md",
        "---\nname: Explore\ndescription: Mine.\nmodel: opus\n---\nOWN-EXPLORE-BODY\n")
    run.execute()
    found = [seen(r)[0] for r in run.requests if "OWN-EXPLORE-BODY" in system_of(r)]
    check(found and all("opus" in model for model in found), f"own Explore ran on {found}")


def odd_path(root):
    """A project path is data, never shell code, and the settings land on that exact project."""
    odd = os.path.join(root, "a$(touch pwned)`touch pwned2`")
    os.mkdir(odd)
    run = Run(root, "/ayuna-claudev:routing budget", args=("--permission-mode", "acceptEdits"), cwd=odd)
    run.execute()
    check("mode: budget" in json.dumps(run.requests[0]["messages"]), "command did not run")
    check(os.listdir(odd) == [], f"path was executed: {os.listdir(odd)}")
    saved = os.path.dirname(state_path(run.cfg, "ayuna-claudev-inline", odd))
    check(os.listdir(saved) == [os.path.basename(state_path(run.cfg, "ayuna-claudev-inline", odd))],
          "saved for another project")


def global_install_inside_project(root):
    """Claude Code turns a user-scope install on everywhere when run where the plugin is already enabled.
    The README's repair must work."""
    setup = Installed(root, "local")
    setup.plugin(setup.a, "enable", ID, "--scope", "local")
    setup.plugin(setup.a, "install", ID)
    if setup.enabled(setup.b):
        setup.plugin(setup.a, "disable", ID, "--scope", "user")
    check(setup.enabled(setup.a) and not setup.enabled(setup.b), "the documented repair does not work")


def uninstall(root):
    """The README's uninstall order leaves nothing behind."""
    setup = Installed(root, "user")
    setup.plugin(setup.a, "enable", ID, "--scope", "local")
    setup.session(setup.a)
    if '"local"' in setup.plugin(setup.a, "list", "--json"):
        setup.plugin(setup.a, "uninstall", ID, "--scope", "local")
    setup.plugin(setup.a, "uninstall", ID, "--scope", "user")
    check("ayuna-claudev:" not in setup.session(setup.a), "plugin still loads after uninstall")


def skill_grant(root):
    """The mode command must not pre-approve other Python for the rest of its turn."""
    code = "open('by_python.txt', 'w').write('x')"
    run = Run(root, "/ayuna-claudev:routing status", script=[["Bash", {"command": f'python3 -c "{code}"'}]])
    run.execute()
    check("mode: normal, enforcement: advisory" in json.dumps(run.requests[0]["messages"]), "skill did not run")
    results = results_of(run)
    check(results and '"is_error": true' in results[0], f"python3 -c was not refused: {results}")
    check(read(run, "by_python.txt") is None, "python3 -c wrote a file")


def verification(root):
    """A builder that edits and stops without a check is sent back once; one that checked is left alone."""
    for name, extra, wanted in (("skips", [], 1), ("checks", [["Bash", {"command": "make --version"}]], 0),
                                ("off", [], 0)):
        def prompt(work):
            inner = [["Write", {"file_path": os.path.join(work, "a.py"), "content": "x = 1\n"}], *extra]
            return "SCRIPT:" + json.dumps([agent("ayuna-claudev:medium-builder", "SCRIPT:" + json.dumps(inner))])

        state = {"mode": "normal", "enforcement": "off"} if name == "off" else None
        run = Run(os.path.join(root, name), prompt, state, args=(*ACCEPT, "--allowedTools", "Bash(make:*)"))
        run.execute()
        check(read(run, "a.py") == "x = 1\n", f"{name}: the builder did not write")
        last = max((json.dumps(r["messages"]) for r in tier_requests(run, "medium-builder")), key=len)
        found = last.count("Stop hook feedback")
        check(found == wanted, f"{name}: sent back {found} times, wanted {wanted}")


def reminder(root):
    """Each prompt carries the reminder, except the command that may be turning routing off."""
    for name, prompt, wanted in (("plain", "hello", True), ("off", "/ayuna-claudev:routing off", False)):
        run = Run(os.path.join(root, name), prompt)
        run.execute()
        sent = json.dumps(run.requests[0]["messages"])
        check(("Model routing is on for this project" in sent) == wanted, f"{name}: reminder sent: {not wanted}")
        check(wanted or "Routing is off: ignore" in sent, "the command did not run")


def nested(root):
    inner = "SCRIPT:" + json.dumps([agent("ayuna-claudev:heavy-architect", "go deeper")])
    run = Run(root, "SCRIPT:" + json.dumps([agent("general-purpose", inner)]),
              {"mode": "budget", "enforcement": "enforced"})
    run.execute()
    for req in tier_requests(run, "heavy-architect"):
        model, effort = seen(req)
        check("sonnet" in model and effort == "high", f"nested architect ran on {model}/{effort}")


def attempt(scenario):
    with tempfile.TemporaryDirectory() as root:
        try:
            return scenario.__name__, True, scenario(root) or ""
        except Exception as error:
            return scenario.__name__, False, f"{type(error).__name__}: {error}"


if __name__ == "__main__":
    if not shutil.which("claude"):
        print("SKIP: `claude` is not on PATH")
        sys.exit(0)
    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(attempt, (normal, budget, quality, enforced, command, default_advisory,
                                        agent_session, builder_edits, env_override, project_env, skill_grant, nested, verification, reminder,
                                        own_explore, odd_path, global_install_inside_project, uninstall,
                                        install_user_project, install_user_local, install_project, install_local)))
    for name, passed, note in outcomes:
        print(f"{'PASS' if passed else 'FAIL'} {name} {note}")
    sys.exit(0 if all(passed for _, passed, _ in outcomes) else 1)
