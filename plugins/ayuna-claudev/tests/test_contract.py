"""The frozen 1.x public contract. Every value is written out here on purpose: never derive one from the code.
A failure means users of an earlier release would break, so it needs a major version. Adding words, env vars,
agents or settings keys is fine; models, efforts, protocol wording and denial text are not covered."""
import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest

PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANGED = "public contract changed: needs a major version"
MODES = ("normal", "budget", "quality")
ENFORCEMENT = ("advisory", "enforced", "off")
MODE_VAR, ENFORCEMENT_VAR = "AYUNA_CLAUDEV_ROUTING_MODE", "AYUNA_CLAUDEV_ROUTING_ENFORCEMENT"
AGENTS = ("fast-scout", "medium-builder", "heavy-architect")
EXAMPLE_PROJECT, EXAMPLE_FILE = "/nonexistent/example/project", "83302bd1b175ab23.json"


def read(*parts):
    with open(os.path.join(PLUGIN, *parts), encoding="utf-8") as fh:
        return fh.read()


def frontmatter(*parts):
    return read(*parts).split("---")[1].strip().splitlines()


class ContractTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.realpath(tmp.name)
        self.data, self.project = os.path.join(root, "data"), os.path.join(root, "project")
        os.makedirs(os.path.join(self.project, ".git"))

    def same(self, actual, frozen):
        self.assertEqual(actual, frozen, CHANGED)

    def router(self, args, stdin="", env=None):
        full = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "AYUNA_CLAUDEV"))}
        full.update({"CLAUDE_PLUGIN_DATA": self.data, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
        done = subprocess.run([sys.executable, os.path.join(PLUGIN, "scripts", "router.py"), *args], input=stdin,
                              env=full, capture_output=True, text=True, timeout=20)
        self.same((done.returncode, done.stderr), (0, ""))
        return done.stdout

    def command(self, *words, project=None, env=None):
        """The skill's call: returns (mode, enforcement) as reported."""
        out = self.router(["set", self.data], "\n".join([project or self.project, " ".join(words)]), env)
        self.assertRegex(out, r"^mode: \w+, enforcement: \w+", CHANGED)
        first = out.splitlines()[0].split()
        return first[1].rstrip(","), first[3]

    def pre_tool(self, tool, tool_input, env=None):
        event = {"hook_event_name": "PreToolUse", "cwd": self.project, "tool_name": tool, "tool_input": tool_input}
        out = self.router(["hook"], json.dumps(event), env)
        return json.loads(out)["hookSpecificOutput"] if out else {}

    def blocks_project_writes(self, env=None):
        return self.pre_tool("Write", {"file_path": "a.py"}, env).get("permissionDecision") == "deny"

    def settings_file(self, project=None):
        digest = hashlib.sha256((project or self.project).encode()).hexdigest()[:16]
        return os.path.join(self.data, "projects", digest + ".json")

    def put(self, document):
        os.makedirs(os.path.dirname(self.settings_file()), exist_ok=True)
        with open(self.settings_file(), "w") as fh:
            json.dump(document, fh)

    def saved(self, path=None):
        with open(path or self.settings_file()) as fh:
            return json.load(fh)

    def test_names(self):
        market = json.loads(read("..", "..", ".claude-plugin", "marketplace.json"))
        manifest = json.loads(read(".claude-plugin", "plugin.json"))
        entry = next((p for p in market["plugins"] if p["name"] == "ayuna-claudev"), {})
        self.same(market["name"], "ayuna-claudio")
        self.same(manifest["name"], "ayuna-claudev")
        self.same(manifest["version"].split(".")[0], "1")
        self.same(entry.get("defaultEnabled"), False)
        for agent in AGENTS:
            self.assertTrue(os.path.isfile(os.path.join(PLUGIN, "agents", agent + ".md")), CHANGED)
            self.assertIn("name: " + agent, frontmatter("agents", agent + ".md"), CHANGED)
        self.assertTrue(os.path.isfile(os.path.join(PLUGIN, "skills", "routing", "SKILL.md")), CHANGED)
        skill = frontmatter("skills", "routing", "SKILL.md")
        self.assertIn("name: routing", skill, CHANGED)
        self.assertIn("disable-model-invocation: true", skill, CHANGED)

    def test_defaults(self):
        self.same(self.command(), ("normal", "advisory"))
        self.same(self.command("status"), ("normal", "advisory"))
        self.assertFalse(self.blocks_project_writes(), CHANGED)

    def test_words(self):
        for mode in MODES:
            self.same(self.command(mode.upper())[0], mode)
        for level in ENFORCEMENT:
            self.same(self.command(level)[1], level)
        self.same(self.command("budget", "enforced"), ("budget", "enforced"))
        for words in ("normal quality", "advisory off", "status normal"):
            self.assertIn("Nothing changed", self.router(["set", self.data], f"{self.project}\n{words}"), CHANGED)
        self.same(self.command("status"), ("budget", "enforced"))

    def test_env_over_saved_over_default(self):
        self.command("budget", "enforced")
        self.assertTrue(self.blocks_project_writes(), CHANGED)
        env = {MODE_VAR: "quality", ENFORCEMENT_VAR: "ADVISORY"}
        self.same(self.command("status", env=env), ("quality", "advisory"))
        self.assertFalse(self.blocks_project_writes(env), CHANGED)
        self.same(self.command("status", env={MODE_VAR: "bogus", ENFORCEMENT_VAR: ""}), ("budget", "enforced"))
        self.same(self.saved()["routing"], {"mode": "budget", "enforcement": "enforced"})

    def test_settings_path_and_schema(self):
        self.command("quality", project=EXAMPLE_PROJECT)
        path = os.path.join(self.data, "projects", EXAMPLE_FILE)
        self.assertTrue(os.path.isfile(path), CHANGED)
        self.same(self.saved(path), {"version": 1, "project": EXAMPLE_PROJECT,
                                     "routing": {"mode": "quality", "enforcement": "advisory"}})

    def test_repository_shares_one_setting(self):
        sub = os.path.join(self.project, "sub")
        os.mkdir(sub)
        self.command("budget", project=sub)
        self.same(self.saved()["project"], self.project)

    def test_reads_a_version_1_file(self):
        self.put({"version": 1, "project": self.project, "routing": {"mode": "quality", "enforcement": "enforced"}})
        self.same(self.command("status"), ("quality", "enforced"))
        self.assertTrue(self.blocks_project_writes(), CHANGED)

    def test_newer_content_is_preserved(self):
        newer = {"version": 2, "project": self.project, "other": {"a": 1},
                 "routing": {"mode": "turbo", "enforcement": "enforced", "extra": True}}
        self.put(newer)
        self.same(self.command("status"), ("normal", "enforced"))
        self.command("off")
        self.same(self.saved(), dict(newer, routing={"mode": "turbo", "enforcement": "off", "extra": True}))

    def test_explicit_model_is_never_overridden(self):
        for mode in MODES:
            self.command(mode)
            for kind in ["Explore"] + ["ayuna-claudev:" + agent for agent in AGENTS]:
                call = {"subagent_type": kind, "model": "opus", "effort": "max"}
                self.same(self.pre_tool("Agent", call), {})

    def test_errors_let_the_call_through(self):
        self.command("enforced")
        head = '{"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": '
        for stdin in ("", "{", "[]", "null", head + '"find ."}', head + '{"command": 5}}', head + '{}, "cwd": 5}'):
            with self.subTest(stdin=stdin):
                self.same(self.router(["hook"], stdin), "")

    def test_minimum_python_syntax(self):
        """Syntax only, and best effort: it says nothing about library calls."""
        for folder, _, names in os.walk(PLUGIN):
            for name in names:
                if name.endswith(".py"):
                    with self.subTest(file=name):
                        ast.parse(read(folder, name), name, feature_version=(3, 10))


if __name__ == "__main__":
    unittest.main()
