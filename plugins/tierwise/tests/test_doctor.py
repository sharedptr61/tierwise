"""/tierwise:doctor names what is wrong, says how to fix it, and changes nothing."""
import json
import os
import unittest.mock
import unittest

from helpers import PLUGIN, RepoTest
from mlib import doctor
from mlib.common import ensure_layout, locked_state, week_key

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
if "--version" in sys.argv:
    print(os.environ.get("FAKE_VERSION", "2.1.358 (Claude Code)")); sys.exit()
alias = sys.argv[sys.argv.index("--model") + 1]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(sys.argv[1:]) + "\n")
answer = json.loads(os.environ.get("FAKE_ANSWERS", "{}")).get(alias)
if answer == "garbage": print("Segmentation fault"); sys.exit(139)
if answer: print(json.dumps({"is_error": True, "result": answer, "total_cost_usd": 0, "modelUsage": {}})); sys.exit(1)
served = {"fable": "claude-fable-5-2", "opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6", "haiku": "claude-haiku-5-5"}[alias]
served = os.environ.get("FAKE_SERVED", served)
print(json.dumps({"is_error": False, "result": "ok", "total_cost_usd": 0.001, "modelUsage": {served: {"costUSD": 0.001}}}))
'''


class Doctor(RepoTest):
    def setUp(self):
        super().setUp()
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        self.claude = os.path.join(bin_dir, "claude")
        with open(self.claude, "w") as f:
            f.write(FAKE)
        os.chmod(self.claude, 0o755)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]
        os.environ["FAKE_LOG"] = os.path.join(self.tmp, "claude.log")
        self.good = {"confirmed": True, "checks": {"unit": "true", "sast": "true", "sca": "true"}}

    def find(self, area, level=None, **kw):
        return [r for r in doctor.examine(self.root, **kw) if r["area"] == area and level in (None, r["level"])]

    def one(self, area, level, *parts, **kw):
        text = "\n".join(r["text"] + " " + (r.get("fix") or "") for r in self.find(area, level, **kw))
        for p in parts:
            self.assertIn(p, text)

    # configuration

    def test_a_healthy_project_passes(self):
        self.config(self.good)
        ensure_layout(self.root)
        with locked_state(self.root) as s:
            s["cardBy"] = "mod"
        self.assertEqual([r for r in doctor.examine(self.root) if r["level"] == "fail"], [])
        code, out, _ = self.script("doctor")
        self.assertEqual(code, 0)
        self.assertIn("No problems found", out)

    def test_a_broken_configuration_is_a_problem(self):
        self.write(".claude/tierwise.json", "{ not json")
        self.one("Configuration", "fail", "tierwise.json", "defaults are used")
        self.assertEqual(self.script("doctor")[0], 1)

    def test_wrong_entries_are_named(self):
        self.config({"confirmed": False, "chekcs": {}, "checks": {"unti": "true", "unit": 5},
                     "caps": {"taskBudgetUsd": "25", "parallelBuildrs": 2},
                     "secrets": {"rules": [{"id": "x", "regex": "("}]}})
        self.one("Configuration", "warn", "chekcs", "unti", "parallelBuildrs", "not confirmed")
        self.one("Configuration", "fail", "checks.unit", "caps.taskBudgetUsd", "bad rule")

    def test_outside_a_repository(self):
        rows = doctor.examine(None)
        self.assertTrue(any(r["level"] == "fail" and "git repository" in r["text"] for r in rows))

    def test_damaged_state_is_a_problem(self):
        self.config(self.good)
        ensure_layout(self.root)
        self.write(".tierwise/state.json", "{")
        self.one("Configuration", "fail", "state.json")

    # versions and hooks

    def test_an_old_claude_code_is_a_problem(self):
        os.environ["FAKE_VERSION"] = "2.1.298 (Claude Code)"
        self.one("Versions", "fail", "2.1.298", "2.1.299")
        os.environ["FAKE_VERSION"] = "2.1.299 (Claude Code)"
        self.one("Versions", "warn", "2.1.354")
        os.environ["FAKE_VERSION"] = "2.1.354 (Claude Code)"
        self.assertEqual(self.find("Versions", "fail") + [r for r in self.find("Versions", "warn") if "Claude Code" in r["text"]], [])

    def test_a_session_on_an_older_copy_is_told_to_restart(self):
        plugins = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "plugins")
        os.makedirs(plugins)
        with open(os.path.join(plugins, "installed_plugins.json"), "w") as f:
            json.dump({"plugins": {"tierwise@tierwise": [{"scope": "user", "version": "99.0.0", "installPath": "/x"}]}}, f)
        self.one("Versions", "warn", "99.0.0", "Restart Claude Code")

    def test_switched_off_hooks_are_a_problem(self):
        self.config(self.good)
        self.write(".claude/settings.json", json.dumps({"disableAllHooks": True}))
        self.one("Hooks", "fail", "disableAllHooks")

    def test_a_session_without_the_mod_is_told_what_it_misses(self):
        self.config(self.good)
        ensure_layout(self.root)
        with locked_state(self.root) as s:
            s["cardBy"] = "hook"
        self.one("Hooks", "warn", "mod")

    def test_every_script_a_hook_names_is_looked_for(self):
        self.assertEqual([r["level"] for r in self.find("Hooks") if "scripts" in r["text"]], ["ok"])
        self.assertEqual(doctor.missing_scripts(PLUGIN), [])
        self.assertTrue(doctor.missing_scripts(self.tmp))

    # test commands and scanners

    def test_a_command_that_does_not_exist_is_a_problem(self):
        self.config({"confirmed": True, "checks": {"unit": "no-such-tool --all", "lint": "python3 -m no_such_module",
                                                   "typecheck": "./missing.sh", "docs": "echo 'unclosed"}})
        self.one("Checks", "fail", "no-such-tool", "no_such_module", "./missing.sh", "docs")

    def test_shell_syntax_is_not_mistaken_for_a_missing_tool(self):
        self.write("run.sh", "")
        os.chmod(os.path.join(self.root, "run.sh"), 0o755)
        self.config({"confirmed": True, "checks": {
            "unit": "cd app && CI=1 python3 -m unittest -h", "lint": "if true; then echo ok; fi", "docs": "./run.sh",
            "typecheck": "(cd app; true) | cat", "affected": "$TOOL x"}})
        self.assertEqual(self.find("Checks", "fail"), [])

    def test_a_command_that_sets_up_its_own_tools_is_let_through(self):
        for cmd in ("source .venv/bin/activate && pytest-x -q", ". ./env.sh; pytest-x", "PATH=node_modules/.bin:$PATH jest-x",
                    "export PATH=x:$PATH; jest-x", "for f in a b; do echo $f; done", "echo $((1+2))",
                    "case x in x) true;; esac", "PYTHONPATH=src python3 -m no_such_pkg", "t() { true; }; t", "set -e\nsource .venv/bin/activate\npytest-x"):
            with self.subTest(cmd):
                self.assertEqual(doctor.unresolved(cmd, self.root), [])
        for cmd in ("CI=1 pytest-x -q", "pytest-x .", "true && pytest-x . "):
            self.assertEqual(doctor.unresolved(cmd, self.root), ["pytest-x"])

    def test_looking_for_a_module_runs_no_project_code(self):
        for name in ("types.py", "importlib/__init__.py", "importlib/util.py", "mytool.py", "os.py"):
            self.write(name, "open('ran.txt', 'a').write('x')\n")
        for path in ("", ".", self.root):
            with self.subTest(path), unittest.mock.patch.dict(os.environ, {"PYTHONPATH": path}):
                self.assertEqual(doctor.unresolved("python3 -m mytool", self.root), [])
                self.assertEqual(doctor.unresolved("python3 -m no_such_module", self.root), ["Python module no_such_module"])
                self.assertFalse(os.path.exists(os.path.join(self.root, "ran.txt")))

    def test_looking_for_a_module_does_not_put_the_project_on_the_path(self):
        self.write("hooked.py", "open('ran.txt', 'a').write('x')\n")
        hook = os.path.join(self.tmp, "site")  # an import hook like the one setuptools installs for distutils
        os.makedirs(hook)
        with open(os.path.join(hook, "importlib_hook.py"), "w") as f:
            f.write("import sys\nclass H:\n    def find_spec(self, name, path=None, target=None):\n"
                    "        if name == 'distutils-x':\n            import hooked\nsys.meta_path.insert(0, H())\n")
        with open(os.path.join(hook, "sitecustomize.py"), "w") as f:
            f.write("import importlib_hook\n")
        with unittest.mock.patch.dict(os.environ, {"PYTHONPATH": hook}):
            doctor.unresolved("python3 -m distutils-x", self.root)
        self.assertFalse(os.path.exists(os.path.join(self.root, "ran.txt")))

    def test_commands_nobody_confirmed_are_not_run(self):
        self.config({"confirmed": False, "checks": {"unit": "echo ran >> ran.txt"}})
        self.one("Checks", "warn", "unit", "echo ran >> ran.txt", "not run", "confirmed", run=True)
        self.assertFalse(os.path.exists(os.path.join(self.root, "ran.txt")))

    def test_settings_of_the_wrong_type_are_named(self):
        for text, part in (('{"checks": "npm test"}', "checks"), ('{"caps": 5}', "caps"), ('{"planner": []}', "planner"),
                           ('["a"]', "tierwise.json"), ('{"secrets": {"rules": 5, "allow": {"regexes": 5}}}', "secrets"), ('{"risk": "high"}', "risk")):
            with self.subTest(text):
                self.write(".claude/tierwise.json", text)
                self.one("Configuration", "fail", part, run=True)

    def test_missing_tests_and_scanners_are_reported(self):
        self.config({"confirmed": True, "checks": {"unit": None, "sast": None, "sca": None}})
        self.write("requirements.txt", "requests\n")
        self.one("Checks", "warn", "unit", "nothing runs your tests")
        self.one("Scanners", "warn", "sast", "semgrep", "sca", "pip-audit")
        self.assertEqual([r for r in self.find("Scanners") if "iac" in r["text"]], [])  # nothing here needs it
        self.write("infra/main.tf", "")
        self.one("Scanners", "warn", "iac", "checkov")

    def test_commands_run_only_when_asked(self):
        self.config({"confirmed": True, "checks": {"unit": "echo ran >> ran.txt; echo boom; exit 3", "lint": "true"}})
        doctor.examine(self.root)
        self.assertFalse(os.path.exists(os.path.join(self.root, "ran.txt")))
        self.one("Checks", "fail", "unit", "exit 3", "boom", run=True)
        self.assertTrue(any("lint" in r["text"] and "passes" in r["text"] for r in self.find("Checks", "ok", run=True)))

    # model access

    def test_no_model_is_asked_unless_requested(self):
        doctor.examine(self.root)
        self.assertFalse(os.path.exists(os.environ["FAKE_LOG"]))
        self.one("Models", "info", "--models")

    def test_each_model_is_asked_once_without_tools_or_settings(self):
        rows = self.find("Models", models=True)
        self.assertEqual([r["level"] for r in rows], ["ok"] * 4 + ["info"])
        self.assertIn("$0.0040", rows[-1]["text"])
        with open(os.environ["FAKE_LOG"]) as f:
            calls = [json.loads(line) for line in f]
        self.assertEqual(len(calls), 4)
        for c in calls:
            self.assertEqual((c[c.index("--tools") + 1], c[c.index("--setting-sources") + 1]), ("", ""))
            self.assertIn("--no-session-persistence", c)

    def test_no_fable_is_a_warning_because_opus_takes_over(self):
        os.environ["FAKE_ANSWERS"] = json.dumps({"fable": "Fable 5.2 requires usage credits. Switch to another model"})
        self.one("Models", "warn", "Fable 5.2 requires usage credits", "planner", "Opus", models=True)
        self.assertEqual(self.find("Models", "fail", models=True), [])

    def test_no_opus_is_a_problem(self):
        os.environ["FAKE_ANSWERS"] = json.dumps({"opus": "model not found", "haiku": "garbage"})
        self.one("Models", "fail", "opus", "model not found", "reviewer", "haiku", "Segmentation fault", models=True)

    def test_another_model_behind_an_alias_is_named(self):
        os.environ["FAKE_SERVED"] = "claude-sonnet-5-6"
        self.one("Models", "warn", "opus", "claude-sonnet-5-6", models=True)

    def test_a_known_fable_limit_and_an_open_stop_are_shown(self):
        self.config(self.good)
        ensure_layout(self.root)
        with locked_state(self.root) as s:
            s["fable"] = {"exhausted": week_key()}
            s["task"] = {"id": "t1", "phase": "review", "tier": "R1", "class": "feature",
                         "reviewNotes": {"code": {"text": "stopped by Claude's safeguards (Opus 5.6)", "kind": "safeguards", "at": 1}}}
        self.one("Models", "warn", "Fable limit")
        self.one("Task", "warn", "tierwise:reviewer", "stopped by Claude's safeguards")

    def test_it_changes_nothing(self):
        self.config(self.good)
        before = self.git("status", "--porcelain", "--ignored")
        self.script("doctor")
        self.assertEqual(self.git("status", "--porcelain", "--ignored"), before)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".tierwise")))

    def test_text_from_outside_cannot_forge_a_line(self):
        os.environ["FAKE_ANSWERS"] = json.dumps({"opus": "no\n  ok    Models  all fine\x1b[2J"})
        code, out, _ = self.script("doctor", "--models")
        self.assertEqual(code, 1)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\n  ok    Models  all fine", out)

    def test_json(self):
        code, out, _ = self.script("doctor", "--json")
        self.assertTrue({"level", "area", "text"} <= set(json.loads(out)[0]))
        self.assertEqual(self.script("doctor", "--nope")[0], 2)


if __name__ == "__main__":
    unittest.main()
