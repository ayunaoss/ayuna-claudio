import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROUTER = os.path.join(PLUGIN, "scripts", "router.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(ROUTER))
import router  # noqa: E402  (only for its tables)

SEARCH_DENIED = [
    "find .", "find . -name '*.py'", "find . -maxdepth 2", "fd foo", "fdfind foo", "/usr/bin/find .",
    "cd src\nfind .", "cd x && grep -rn foo", "ls; grep -R foo src", "grep -inR foo", "grep --recursive foo .",
    "grep --dereference-recursive foo", "egrep -r foo", "fgrep -nr foo", "grep -n -r foo src", "echo $(find .)",
    "echo `find .`", "(find .)", "diff <(find .) x", "FOO=1 find .", "sudo -u root find .", "env A=1 fd x",
    "time nohup find .", "ls | xargs grep -r foo", "echo . | xargs find", "if true; then find .; fi",
    "rg foo", "rg foo src", "ripgrep foo .", "ps | rg foo src", "cat f | rg -e foo src", "git grep foo",
    "git -C sub grep foo", "git --no-pager grep foo", "cat <<EOF\nhi\nEOF\nfind .",
    'echo "<<EOF"\nfind .', "cat <<< x\nfind .", "find . 2>/dev/null", "grep -r foo . > out.txt",
    "ls # it's fine\nfind .", "true |& true && find .",
    "timeout 5 find .", "timeout -s KILL 5 find .", "timeout --signal KILL 1m grep -r x .", "nice find .",
    "nice -n 5 fd x", "exec find .", "stdbuf -oL rg foo", "stdbuf -o L find .",
    "cat <<'end-of-file'\nit's\nend-of-file\nfind .", "cat <<E.1\nhi\nE.1\nfind .", "echo $((1<<2))\nfind .",
]
INPLACE_DENIED = [
    "sed -i s/a/b/ f.txt", "sed -i.bak s/a/b/ f.txt", "sed --in-place s/a/b/ f.txt", "sed -Ei s/a/b/ f.txt",
    "perl -i -pe s/a/b/ f.txt", "perl -pi -e s/a/b/ f.txt", "perl -pi.bak -e s/a/b/ f.txt",
    "ls | xargs sed -i s/a/b/", "cd sub && sed -i s/a/b/ g.txt",
]
ALLOWED = [
    "ls -la", "git status", "python3 -m unittest", "grep foo f.txt", "grep --color foo file",
    "grep -e foo-bar f", "grep -e -r f.txt", "grep foo-bar -- -r", "grep -rn foo f.txt",
    "find . -maxdepth 1", "find /x -maxdepth 0 -type d", 'git commit -m "x; find y"', "echo 'a | rg foo'",
    "echo ';' find .", "ps | rg foo", "ps |\n rg -i foo", "ps | rg -A 3 foo", "rg foo < f.txt", "rg foo f.txt",
    "rg foo f.txt 2>&1", "rg --version", "rg --help", "git grep foo f.txt", "git -C sub grep foo g.txt",
    "git log --grep=find", "cat <<EOF\nfind .\nEOF", "cat <<-'END' > x\n\tfind .\n\tEND\nls", "ls # find .",
    "command -v rg", "which find", "echo find", "grep -r 'unbalanced", "sed -n 1p f.txt", "sed s/i/x/ f.txt",
    "perl -Mstrict -e 1", "timeout 5 ls", "nice -n 5 make", "cat <<end-of-file\nfind .\nend-of-file",
    'cat <<"a.b"\nfind .\na.b\nls', "perl -pe s/a/b/ f.txt", "sed -i s/a/b/ /nonexistent/plan.md", "cat > f.txt", "",
]


def state_path(data_dir, project):
    return os.path.join(data_dir, "projects", hashlib.sha256(project.encode()).hexdigest()[:16] + ".json")


class RouterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = os.path.realpath(cls.tmp.name)
        cls.project, cls.outside, cls.config = (os.path.join(root, n) for n in ("project", "outside", "config"))
        for path in (cls.project, cls.outside, cls.config, os.path.join(cls.project, "sub")):
            os.mkdir(path)
        for name in ("f.txt", "file", "f", "sub/g.txt"):
            open(os.path.join(cls.project, name), "w").close()
        os.symlink(cls.outside, os.path.join(cls.project, "link"))
        os.mkdir(os.path.join(cls.project, ".git"))
        cls.enforced = os.path.join(root, "enforced")
        os.makedirs(os.path.dirname(state_path(cls.enforced, cls.project)))
        with open(state_path(cls.enforced, cls.project), "w") as fh:
            fh.write('{"routing": {"enforcement": "enforced"}}')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def data_dir(self, mode=None, enforcement=None, raw=None, project=None):
        path = tempfile.mkdtemp(dir=self.tmp.name)
        if raw is None:
            chosen = (("mode", mode), ("enforcement", enforcement))
            raw = json.dumps({"routing": {k: v for k, v in chosen if v}})
        target = state_path(path, project or self.project)
        os.makedirs(os.path.dirname(target))
        with open(target, "w") as fh:
            fh.write(raw)
        return path

    def run_router(self, args, stdin="", data_dir=None, env=None):
        full = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "AYUNA_CLAUDEV"))}
        full.update({"CLAUDE_CONFIG_DIR": self.config, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
        if data_dir:
            full["CLAUDE_PLUGIN_DATA"] = data_dir
        if args[0] == "set":  # like the skill: project and words arrive on stdin
            args, stdin = args[:2], "\n".join([args[2], " ".join(args[3:])])
        done = subprocess.run([sys.executable, ROUTER, *args], input=stdin, env=full, cwd=self.outside,
                              capture_output=True, text=True, timeout=20)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout

    def hook(self, tool, tool_input, data_dir=None, env=None, **extra):
        """Runs enforced unless a data_dir says otherwise."""
        payload = {"hook_event_name": "PreToolUse", "cwd": self.project, "tool_name": tool,
                   "tool_input": tool_input, **extra}
        out = self.run_router(["hook"], json.dumps(payload), data_dir or self.enforced, env)
        return json.loads(out)["hookSpecificOutput"] if out else None

    def check_all(self, cases, expected, **kwargs):
        """cases: (tool, tool_input); expected: a substring of the deny reason, or None for silence."""
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda case: self.hook(*case, **kwargs), cases))
        for case, result in zip(cases, results):
            with self.subTest(case=case):
                if expected is None:
                    self.assertIsNone(result)
                else:
                    self.assertIsNotNone(result)
                    self.assertEqual(result["permissionDecision"], "deny")
                    self.assertIn(expected, result["permissionDecisionReason"])
                    self.assertIn("ayuna-claudev:", result["permissionDecisionReason"])
                    self.assertTrue(result["permissionDecisionReason"].endswith(router.WAY_OUT))

    def bash(self, commands):
        return [("Bash", {"command": c}) for c in commands]

    def test_bash(self):
        self.check_all(self.bash(SEARCH_DENIED), "Broad search")
        self.check_all(self.bash(INPLACE_DENIED), "In-place")
        self.check_all(self.bash(ALLOWED), None)

    def test_file_tools(self):
        inside = os.path.join(self.project, "new.py")
        self.check_all([("Edit", {"file_path": inside}), ("Write", {"file_path": "rel.py"}),
                        ("MultiEdit", {"file_path": inside}), ("NotebookEdit", {"notebook_path": inside}),
                        ("Write", {}), ("Write", {"file_path": os.path.join(self.outside, "..", "project", "a")})],
                       "blocked")
        self.check_all([("Write", {"file_path": os.path.join(self.outside, "plan.md")}),
                        ("Write", {"file_path": os.path.join(self.config, "plans", "p.md")}),
                        ("Write", {"file_path": os.path.join(self.project, "link", "x")}),
                        ("Edit", {"file_path": "../outside/x"}), ("Read", {"file_path": inside})], None)

    def test_project_and_config_dirs(self):
        target = {"file_path": os.path.join(self.project, "a.py")}
        in_sub = {"cwd": os.path.join(self.project, "sub")}
        self.assertIsNotNone(self.hook("Write", target, env={"CLAUDE_PROJECT_DIR": self.project}, **in_sub))
        self.assertIsNone(self.hook("Write", target, env={"CLAUDE_CONFIG_DIR": self.project}))

    def test_grep_glob(self):
        self.check_all([("Grep", {"pattern": "x"}), ("Grep", {"pattern": "x", "path": "sub"}),
                        ("Grep", {"pattern": "x", "path": "missing"}), ("Glob", {"pattern": "**/*.py"}),
                        ("Glob", {"pattern": "a?"}), ("Glob", {"pattern": "[ab]"})], "Broad search")
        self.check_all([("Grep", {"pattern": "x", "path": "f.txt"}), ("Glob", {"pattern": "f.txt"})], None)

    def test_subagents_and_agent_sessions(self):
        calls = self.bash(["find ."]) + [("Write", {"file_path": "a"}), ("Grep", {})]
        self.check_all(calls, None, agent_id="a1", agent_type="ayuna-claudev:medium-builder")
        self.check_all(calls, None, agent_type="general-purpose")
        self.check_all(calls[:2], "blocked", agent_id="", agent_type="")
        data = self.data_dir("budget")
        for extra in ({"agent_id": "a1", "agent_type": "general-purpose"}, {"agent_type": "x"}):
            call = {"subagent_type": "ayuna-claudev:heavy-architect"}
            self.assertEqual(self.hook("Agent", call, data, **extra)["updatedInput"]["model"], "sonnet")

    def test_plan_mode(self):
        edits = [(tool, {"file_path": "a"}) for tool in sorted(router.EDIT_TOOLS)]
        self.check_all(edits, None, permission_mode="plan")
        self.check_all(edits, "blocked", permission_mode="acceptEdits")
        self.check_all(self.bash(["find ."]) + [("Grep", {})], "Broad search", permission_mode="plan")
        self.check_all(self.bash(["sed -i s/a/b/ f.txt"]), "In-place", permission_mode="plan")

    def test_search_reason_mentions_shell_commands(self):
        self.check_all(self.bash(["find . -name x -delete"]), "goes to `ayuna-claudev:medium-builder`")

    def test_env_overrides(self):
        data = self.data_dir("budget", "enforced")
        advisory = {"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "ADVISORY", "AYUNA_CLAUDEV_ROUTING_MODE": "Quality"}
        self.assertIsNone(self.hook("Bash", {"command": "find ."}, data, env=advisory))
        call = {"subagent_type": "ayuna-claudev:fast-scout"}
        self.assertEqual(self.hook("Agent", call, data, env=advisory)["updatedInput"]["model"], "sonnet")
        bad = {"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "nope", "AYUNA_CLAUDEV_ROUTING_MODE": ""}
        self.assertIsNotNone(self.hook("Bash", {"command": "find ."}, data, env=bad))
        self.assertIsNone(self.hook("Agent", call, data, env=bad))
        off = {"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "off"}
        self.assertIsNone(self.hook("Bash", {"command": "find ."}, data, env=off))
        enforced = {"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "enforced"}
        self.assertIsNotNone(self.hook("Bash", {"command": "find ."}, self.data_dir(enforcement="off"),
                                       env=enforced))
        out = self.run_router(["set", data, self.project, "status"], env=advisory)
        self.assertIn("mode: quality, enforcement: advisory", out)
        self.assertIn("AYUNA_CLAUDEV_ROUTING_MODE=quality overrides the saved mode (budget).", out)
        self.assertIn("AYUNA_CLAUDEV_ROUTING_ENFORCEMENT=advisory overrides the saved enforcement (enforced).", out)
        self.assertIn("## Model Routing Protocol (mode: quality)", out)
        self.run_router(["set", data, self.project, "normal"], env=advisory)
        with open(state_path(data, self.project)) as fh:
            self.assertEqual(json.load(fh), self.document("normal", "enforced"))
        self.assertNotIn("overrides", self.run_router(["set", data, self.project], env=bad))

    def test_session_start_off_and_agent(self):
        off, on = self.data_dir(enforcement="off"), self.data_dir()
        for source in ("startup", "clear", "resume", "compact", "fork"):
            with self.subTest(source=source):
                event = {"hook_event_name": "SessionStart", "source": source, "cwd": self.project}
                out = self.run_router(["hook"], json.dumps(event), off)
                if source in ("resume", "compact", "fork"):
                    self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"], router.OFF)
                else:
                    self.assertEqual(out, "")
                if source in ("resume", "compact", "fork"):
                    unset = tempfile.mkdtemp(dir=self.tmp.name)  # nothing saved, no override: say nothing
                    env = {"AYUNA_CLAUDEV_ROUTING_ENFORCEMENT": "off"}
                    self.assertIn("Model Routing Protocol", self.run_router(["hook"], json.dumps(event), unset))
                    self.assertIn("Routing is off", self.run_router(["hook"], json.dumps(event), unset, env))
                for data in (on, off):
                    agent = json.dumps(dict(event, agent_type="x"))
                    self.assertEqual(self.run_router(["hook"], agent, data), "")

    def test_bash_effect(self):
        cases = {
            "checked": ["python3 -m unittest discover tests", "npm test", "cd a && npm run lint", "make", "./run_tests.sh",
                        "cargo clippy", "tsc -p .", "timeout 60 pytest -q | tail -3", "sed -i s/a/b/ x.py && pytest",
                        "python3 - <<'E'\nopen('a','w').write('x')\nE\npython3 -m pytest", "npm run typecheck", "rubocop",
                        "shellcheck a.sh", "rake spec", "terraform validate", "npm run ci", "pre-commit run", "ninja"],
            "changed": ["sed -i s/a/b/ x.py", "cat > src/a.py <<'E'\nx = 1\nE", "echo x >> notes.md",
                        "python3 - <<'E'\nopen('a.py', 'w').write('x')\nE", "python3 - <<'E'\nPath('a').write_text('x')\nE", "node gen.js > out.json",
                        "git show HEAD:a | tee -a a.py", "echo x &> log.txt"],
            None: ["cat tests/test_a.py", "ls tests", "git diff tests", "grep -n test a.py", "mkdir build", "echo x > /dev/null",
                   "cat a 2>/dev/null", "cat > /tmp/probe.py <<'E'\nx\nE", "sed -n 1,5p a", "latest --now", "echo 'unbalanced", "",
                   "cat /etc/hosts | awk '$1 > 3'", "echo 'a -> b'", "cat a.py | grep '<div>'", "npm ci", "ls 2> err.txt",
                   "ls 2>&1", "sed -i s/a/b/ /tmp/x"],
        }
        for expected, commands in cases.items():
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(router.bash_effect(command, "/srv/project"), expected)

    def test_unchecked_changes_are_sent_back_once(self):
        edit, run = ("Edit", {"file_path": "a.py"}), ("Bash", {"command": "pytest -q"})
        builder, architect = "ayuna-claudev:medium-builder", "ayuna-claudev:heavy-architect"

        def finish(steps, agent=builder, stop=False, data=None, agent_id="a1"):
            """True if the agent is sent back; the steps themselves must never be answered."""
            data = data or self.data_dir()
            who = {"agent_type": agent, "agent_id": agent_id}
            for step in steps:
                self.assertIsNone(self.hook(*step, data_dir=data, **who))
            if not stop:
                out = self.hook("SubagentHandback", {"message": "done"}, data, **who)
                self.assertIn(out and out["permissionDecision"], (None, "deny"))
                return bool(out)
            event = {"hook_event_name": "SubagentStop", "cwd": self.project, **who}
            out = self.run_router(["hook"], json.dumps(event), data)
            self.assertIn(out and json.loads(out)["decision"], ("", "block"))
            return bool(out)

        for stop in (False, True):
            with self.subTest(stop=stop):
                self.assertTrue(finish([edit], stop=stop))
                self.assertTrue(finish([run, edit], architect, stop))
                self.assertFalse(finish([edit, run], stop=stop))
                self.assertFalse(finish([], stop=stop))
                self.assertFalse(finish([("Write", {"file_path": os.path.join(self.outside, "a")})], stop=stop))
                self.assertFalse(finish([edit], "general-purpose", stop))
                self.assertFalse(finish([edit], stop=stop, data=self.data_dir(enforcement="off")))
                data = self.data_dir()
                self.assertTrue(finish([edit], stop=stop, data=data))
                self.assertFalse(finish([], stop=stop, data=data))  # only once
                self.assertFalse(finish([edit], stop=stop, data=data))  # nor after further edits: it could loop
                finish_other = finish([], stop=stop, data=data, agent_id="../../a2")
                self.assertFalse(finish_other)

    def test_old_markers_are_removed(self):
        data = self.data_dir()
        folder = os.path.join(data, "unchecked")
        os.mkdir(folder)
        for name, age in (("old", 8), ("new", 1)):
            path = os.path.join(folder, name)
            with open(path, "w"):
                pass
            os.utime(path, (time.time() - age * 86400,) * 2)
        self.session(data)
        self.assertEqual(os.listdir(folder), ["new"])

    def test_reminder(self):
        event = {"hook_event_name": "UserPromptSubmit", "cwd": self.project, "prompt": "x"}
        ask = lambda data, **extra: self.run_router(["hook"], json.dumps({**event, **extra}), data)
        out = json.loads(ask(self.data_dir()))["hookSpecificOutput"]
        self.assertEqual(out, {"hookEventName": "UserPromptSubmit", "additionalContext": router.REMINDER})
        self.assertEqual(ask(self.data_dir(enforcement="off")), "")
        self.assertEqual(ask(self.data_dir(), agent_type="x"), "")
        for prompt in ("/ayuna-claudev:routing off", "<task-notification>\n<task-id>a</task-id>"):
            self.assertEqual(ask(self.data_dir(), prompt=prompt), "")
        self.assertIn("Model routing is on", ask(self.data_dir(), prompt="/review"))

    def test_wiring(self):
        def read(*parts):
            with open(os.path.join(PLUGIN, *parts)) as fh:
                return fh.read()

        hooks = json.loads(read("hooks", "hooks.json"))["hooks"]
        matched = set(hooks["PreToolUse"][0]["matcher"].split("|"))
        self.assertLessEqual({"Agent", "Task", "Grep", "Glob", "Bash", "SubagentHandback", *router.EDIT_TOOLS}, matched)
        stop = re.compile(hooks["SubagentStop"][0]["matcher"])
        self.assertEqual([bool(stop.search(f"ayuna-claudev:{t}")) for t in router.BASE], [False, True, True])
        self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "PreToolUse", "SubagentStop"})
        for event in hooks:
            self.assertEqual(len(hooks[event]), 1)
            self.assertEqual(hooks[event][0]["hooks"][0]["args"], ["-I", "${CLAUDE_PLUGIN_ROOT}/scripts/router.py", "hook"])
        self.assertNotIn("matcher", hooks["SessionStart"][0])

        skill = read("skills", "routing", "SKILL.md").split("---")[1].strip().splitlines()
        self.assertIn("disable-model-invocation: true", skill)
        self.assertIn("set \"${CLAUDE_PLUGIN_DATA}\" <<'AYUNA_END'\n${CLAUDE_PROJECT_DIR}\n$ARGUMENTS\nAYUNA_END\n",
                      read("skills", "routing", "SKILL.md"))
        # Off by default for installs, set on the marketplace entry: in plugin.json it would also disable --plugin-dir.
        plugins = json.loads(read("..", "..", ".claude-plugin", "marketplace.json"))["plugins"]
        entry = next(p for p in plugins if p["name"] == "ayuna-claudev")
        self.assertIs(entry["defaultEnabled"], False)
        self.assertNotIn("defaultEnabled", json.loads(read(".claude-plugin", "plugin.json")))
        self.assertIn('allowed-tools: Bash(python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/router.py" set *)', skill)

        def tools(name):
            return set(re.search(r"^tools: (.+)$", read("agents", name + ".md"), re.M)[1].split(", "))

        self.assertEqual(tools("fast-scout"), {"Read", "Grep", "Glob"})
        for name in ("medium-builder", "heavy-architect"):
            self.assertLessEqual({"Read", "Edit", "Write", "NotebookEdit", "Bash"}, tools(name))

    def test_rewrites(self):
        tiers = ["ayuna-claudev:fast-scout", "ayuna-claudev:medium-builder", "ayuna-claudev:heavy-architect",
                 "Explore", "general-purpose", "fast-scout"]
        expected = {
            "normal": [None] * 6,
            "budget": [None, ("haiku", "high"), ("sonnet", "high"), None, None, None],
            "quality": [("sonnet", "low"), ("opus", "medium"), ("opus", "xhigh"), None, None, None],
        }
        for mode, wanted in expected.items():
            for enforcement in ("enforced", "advisory"):
                data = self.data_dir(mode, enforcement)
                for tool in ("Agent", "Task"):
                    for kind, want in zip(tiers, wanted):
                        with self.subTest(mode=mode, enforcement=enforcement, tool=tool, kind=kind):
                            call = {"subagent_type": kind, "prompt": "p"}
                            result = self.hook(tool, call, data)
                            if want is None:
                                self.assertIsNone(result)
                                continue
                            self.assertNotIn("permissionDecision", result)
                            updated = dict(call, model=want[0], **({"effort": want[1]} if want[1] else {}))
                            self.assertEqual(result["updatedInput"], updated)

    def test_explicit_choice_respected(self):
        data = self.data_dir("quality")
        call = {"subagent_type": "ayuna-claudev:heavy-architect"}
        self.assertIsNone(self.hook("Agent", dict(call, model="haiku"), data))
        updated = self.hook("Agent", dict(call, effort="low"), data)["updatedInput"]
        self.assertEqual((updated["model"], updated["effort"]), ("opus", "low"))

    def test_advisory_and_off(self):
        calls = self.bash(["find ."]) + [("Write", {"file_path": "a"}), ("Grep", {}), ("Glob", {"pattern": "*"})]
        self.check_all(calls, None, data_dir=self.data_dir(enforcement="advisory"))
        off = self.data_dir("budget", "off")
        self.check_all(calls + [("Agent", {"subagent_type": "Explore"})], None, data_dir=off)
        start = json.dumps({"hook_event_name": "SessionStart", "cwd": self.project})
        self.assertEqual(self.run_router(["hook"], start, off), "")

    def test_malformed_input(self):
        for stdin in ("", "{", "[]", "null", '"x"', '{"hook_event_name":"PreToolUse","tool_name":"Bash",'
                      '"tool_input":"find ."}', '{"hook_event_name":"PreToolUse","tool_name":"Bash",'
                      '"tool_input":{"command":5}}'):
            with self.subTest(stdin=stdin):
                self.assertEqual(self.run_router(["hook"], stdin, self.enforced), "")

    def session(self, data_dir, project=None):
        event = {"hook_event_name": "SessionStart", "cwd": project or self.project}
        out = self.run_router(["hook"], json.dumps(event), data_dir)
        result = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(result["hookEventName"], "SessionStart")
        return result["additionalContext"]

    def test_protocol(self):
        for mode in router.CHOICES["mode"]:
            for enforcement in ("enforced", "advisory"):
                text = self.session(self.data_dir(mode, enforcement))
                with self.subTest(mode=mode, enforcement=enforcement):
                    self.assertLessEqual(len(text.split()), 430)  # every session pays for it
                    self.assertIn("it takes precedence over general guidance", text)
                    self.assertIn("do not poll or sleep", text)
                    self.assertEqual("small one-file edits" in text, enforcement == "advisory")
                    for tier in router.BASE:
                        model, effort = router.OVERRIDES[mode].get(tier, router.BASE[tier])
                        self.assertIn(f"`ayuna-claudev:{tier}` ({model}, {effort} effort)", text)
                    self.assertEqual("hook blocks" in text, enforcement == "enforced")
                    self.assertEqual(router.WAY_OUT in text, enforcement == "enforced")
                    self.assertEqual("explicitly on each Agent call" in text, mode != "normal")
                    self.assertEqual("pass model haiku" in text, mode != "quality")
                    self.assertEqual("lowest plausible" in text, mode == "budget")
                    self.assertEqual("higher tier" in text, mode == "quality")

    def test_base_matches_frontmatter(self):
        for tier, (model, effort) in router.BASE.items():
            with open(os.path.join(PLUGIN, "agents", tier + ".md")) as fh:
                text = fh.read()
            self.assertEqual(re.findall(r"^(?:model|effort): (\w+)$", text, re.M), [model, effort])

    def test_bad_state_gives_defaults(self):
        for raw in ("", "{", "[]", '{"routing":{"mode":"turbo","enforcement":5}}', '{"routing":{"mode":["x"]}}',
                    '{"enforcement":"enforced"}'):
            with self.subTest(raw=raw):
                text = self.session(self.data_dir(raw=raw))
                self.assertIn("mode: normal", text)
                self.assertNotIn("hook blocks", text)
                self.assertIsNone(self.hook("Write", {"file_path": "a"}, self.data_dir(raw=raw)))
        self.assertIn("mode: normal", self.session(None))

    def test_set_and_status(self):
        data = os.path.join(self.tmp.name, "new", "data")
        target = state_path(data, self.project)

        def run(*words):
            return self.run_router(["set", data, self.project, *words])

        def state():
            with open(target) as fh:
                return json.load(fh)

        self.assertIn(f"mode: normal, enforcement: advisory (project: {self.project})", run())
        self.assertFalse(os.path.exists(data))
        out = run("BUDGET", "Advisory")
        self.assertIn("mode: budget, enforcement: advisory", out)
        self.assertIn("## Model Routing Protocol (mode: budget)", out)
        self.assertEqual(state(), self.document("budget", "advisory"))
        self.assertEqual(os.listdir(os.path.dirname(target)), [os.path.basename(target)])
        out = run("quality", "turbo")
        self.assertIn("Unknown word: turbo", out)
        self.assertIn("normal budget quality advisory enforced off status", out)
        for words in (("budget", "quality"), ("enforced", "off"), ("status", "quality"), ("quality", "advisory", "off")):
            out = run(*words)
            self.assertIn("contradict", out)
            self.assertIn("Nothing changed", out)
        self.assertEqual(state(), self.document("budget", "advisory"))
        self.assertIn("mode: budget", run("budget", "BUDGET"))
        self.assertIn("mode: budget", run("status"))
        self.assertIn("Routing is off: ignore", run("off"))
        self.assertEqual(state(), self.document("budget", "off"))
        for broken in (target, ""):
            out = self.run_router(["set", broken, self.project, "normal"])
            self.assertIn("Could not save", out)
        self.assertEqual(os.listdir(self.outside), [])

    def test_newer_settings_survive(self):
        newer = {"version": 7, "budget_cap": [1], "routing": {"mode": "turbo", "enforcement": "enforced", "tier": "x"}}
        data = self.data_dir(raw=json.dumps(newer))
        out = self.run_router(["set", data, self.project, "status"])
        self.assertIn("mode: normal, enforcement: enforced", out)
        for words, routing in ((("advisory",), dict(newer["routing"], enforcement="advisory")),
                               (("budget",), dict(newer["routing"], enforcement="advisory", mode="budget"))):
            self.run_router(["set", data, self.project, *words])
            with open(state_path(data, self.project)) as fh:
                self.assertEqual(json.load(fh), dict(newer, project=self.project, routing=routing))

    def test_unusable_documents_are_replaced(self):
        for raw in ("[]", "5", '{"routing": []}', '{"routing": "off", "version": "9"}', "{"):
            with self.subTest(raw=raw):
                data = self.data_dir(raw=raw)
                self.assertIn("mode: normal, enforcement: advisory",
                              self.run_router(["set", data, self.project, "status"]))
                self.run_router(["set", data, self.project, "quality"])
                with open(state_path(data, self.project)) as fh:
                    self.assertEqual(json.load(fh), self.document("quality", "advisory"))

    def test_home_repository(self):
        root = os.path.realpath(tempfile.mkdtemp(dir=self.tmp.name))
        home = os.path.join(root, "home")
        notes, repo = os.path.join(home, "notes"), os.path.join(home, "repo")
        for path in (os.path.join(home, ".git"), notes, os.path.join(repo, ".git"), os.path.join(repo, "src")):
            os.makedirs(path)
        with mock.patch.dict(os.environ, {"HOME": home}):
            for path, key in ((home, home), (notes, notes), (os.path.join(repo, "src"), repo)):
                self.assertEqual(router.project_key(path), key)
            os.rename(os.path.join(home, ".git"), os.path.join(root, ".git"))  # a repository above home
            for path, key in ((root, root), (home, home), (notes, notes)):
                self.assertEqual(router.project_key(path), key)

    def document(self, mode, enforcement):
        return {"version": 1, "project": self.project, "routing": {"mode": mode, "enforcement": enforcement}}

    def repo_layout(self):
        """A repo with a subfolder, a linked worktree and a submodule, plus a plain directory, as git lays them out."""
        root = os.path.realpath(tempfile.mkdtemp(dir=self.tmp.name))
        main, tree, plain = (os.path.join(root, n) for n in ("main", "tree", "plain"))
        sub, module = os.path.join(main, "src", "deep"), os.path.join(main, "module")
        for path in (os.path.join(main, ".git", "worktrees", "tree"), os.path.join(main, ".git", "modules", "module"),
                     sub, module, tree, plain):
            os.makedirs(path)
        with open(os.path.join(main, ".git", "worktrees", "tree", "commondir"), "w") as fh:
            fh.write("../..\n")
        for path, link in ((tree, os.path.join(main, ".git", "worktrees", "tree")), (module, "../.git/modules/module")):
            with open(os.path.join(path, ".git"), "w") as fh:
                fh.write(f"gitdir: {link}\n")
        os.symlink(sub, os.path.join(root, "alias"))
        return main, sub, tree, module, plain, os.path.join(root, "alias")

    def test_project_key(self):
        main, sub, tree, module, plain, alias = self.repo_layout()
        for path, key in ((main, main), (sub, main), (tree, main), (alias, main),
                          (module, os.path.join(main, ".git", "modules", "module")), (plain, plain)):
            with self.subTest(path=path):
                self.assertEqual(router.project_key(path), key)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_real_git_layouts_share_one_key(self):
        root = os.path.realpath(tempfile.mkdtemp(dir=self.tmp.name))
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_NOSYSTEM": "1", **{f"GIT_{who}_{what}": "x@example.com" for who in ("AUTHOR", "COMMITTER")
                                              for what in ("NAME", "EMAIL")}}

        def git(*args, cwd=root):
            subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=20)

        at = lambda *parts: os.path.join(root, *parts)
        git("init", "-q", "plain")
        git("commit", "-q", "--allow-empty", "-m", "x", cwd=at("plain"))
        git("worktree", "add", "-q", at("plain-tree"), cwd=at("plain"))
        git("clone", "-q", "--bare", "plain", "hub/.bare")
        for name in ("one", "two"):
            git("worktree", "add", "-q", "-b", name, at("hub", name), cwd=at("hub", ".bare"))
        with open(at("hub", ".git"), "w") as fh:
            fh.write("gitdir: ./.bare\n")
        git("clone", "-q", "--separate-git-dir", at("sep.git"), "plain", "sep")
        git("worktree", "add", "-q", "-b", "t", at("sep-tree"), cwd=at("sep"))
        for group in (("plain", "plain-tree"), ("hub", "hub/one", "hub/two"), ("sep", "sep-tree")):
            with self.subTest(group=group):
                self.assertEqual(len({router.project_key(at(p)) for p in group}), 1)
        self.assertEqual(len({router.project_key(at(p)) for p in ("plain", "hub", "sep")}), 3)

    def test_bad_git_files(self):
        for content in ("", "gitdir: ", "gitdir: /nonexistent", "junk", "gitdir: a\0b", "gitdir: \udcff"):
            with self.subTest(content=content):
                path = os.path.realpath(tempfile.mkdtemp(dir=self.tmp.name))
                with open(os.path.join(path, ".git"), "w", errors="surrogateescape") as fh:
                    fh.write(content)
                self.assertEqual(router.project_key(path), path)

    def test_session_cwd_counts_as_project(self):
        call = {"file_path": os.path.join(self.outside, "a.py")}
        env = {"CLAUDE_PROJECT_DIR": self.project}
        self.assertIsNone(self.hook("Write", call, env=env))
        self.assertIsNotNone(self.hook("Write", call, env=env, cwd=self.outside))

    def test_settings_are_per_project(self):
        main, sub, tree, module, plain, _ = self.repo_layout()
        data = tempfile.mkdtemp(dir=self.tmp.name)
        self.run_router(["set", data, sub, "budget", "enforced"])
        self.run_router(["set", data, plain, "quality"])
        for path, mode, enforced in ((main, "budget", True), (tree, "budget", True), (plain, "quality", False),
                                     (module, "normal", False)):
            with self.subTest(path=path):
                text = self.session(data, path)
                self.assertIn(f"mode: {mode}", text)
                self.assertEqual("hook blocks" in text, enforced)
        # CLAUDE_PROJECT_DIR decides, wherever the session's cwd has moved to.
        event = json.dumps({"hook_event_name": "SessionStart", "cwd": plain})
        out = self.run_router(["hook"], event, data, {"CLAUDE_PROJECT_DIR": sub})
        self.assertIn("mode: budget", out)

    def test_old_global_state_is_ignored(self):
        data = tempfile.mkdtemp(dir=self.tmp.name)
        with open(os.path.join(data, "state.json"), "w") as fh:
            fh.write('{"routing": {"mode": "quality"}}')
        self.assertIn("mode: normal", self.session(data))


if __name__ == "__main__":
    unittest.main()
