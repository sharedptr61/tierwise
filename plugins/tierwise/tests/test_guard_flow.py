import json
from unittest import mock
import os
import re
import subprocess
import time
import unittest

from helpers import RepoTest
from mlib import flow, guard
from mlib.common import load_config, load_state, locked_state, week_key
from mlib.route import route
from mlib.common import default_config


def decision(out):
    return (out or {}).get("hookSpecificOutput", {}).get("permissionDecision")


def updated(out):
    return (out or {}).get("hookSpecificOutput", {}).get("updatedInput")


REPORT = "STATUS: done\nCHANGED: none\nCHECKS: none\nRISKS: none\nREPORT: none"


class GuardBase(RepoTest):
    def start(self, prompt="Add a CSV exporter to app/core.py", tier=None):
        r = route(prompt, load_config(self.root))
        if tier:
            r["tier"] = tier
        flow.record_route(self.root, r, prompt, "test")
        return load_state(self.root)

    def spawn(self, subagent, caller=None, permission_mode="default", cwd=None, **ti):
        inp = {"cwd": cwd or self.root, "tool_name": "Agent", "permission_mode": permission_mode,
               "tool_input": {"subagent_type": subagent, "prompt": "go", "description": "d", **ti}}
        if caller:
            inp["agent_type"] = caller
        return guard.pre_agent(inp)


class PreAgent(GuardBase):
    def test_other_agents_pass_untouched(self):
        self.start()
        self.assertIsNone(self.spawn("some-plugin:agent"))
        self.assertIsNone(self.spawn("fork"))

    def test_builtin_agents_are_sent_to_tierwise_agents(self):
        self.assertIsNone(self.spawn("Explore"))  # project not set up for tierwise yet
        self.start()
        out = self.spawn("Explore", description="find the CSV writer")
        self.assertEqual(decision(out), "deny")
        self.assertIn("for the job: tierwise:scout", out["hookSpecificOutput"]["permissionDecisionReason"])
        out = self.spawn("general-purpose", description="Review the diff for task 2")
        self.assertIn("for the job: tierwise:reviewer", out["hookSpecificOutput"]["permissionDecisionReason"])
        out = self.spawn("general-purpose", description="Implement task 3: CSV escaping")
        self.assertIn("for the job: tierwise:builder", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.config({"allowBuiltinAgents": True})
        self.assertIsNone(self.spawn("general-purpose", description="anything"))

    def test_wrong_model_denied(self):
        self.start()
        out = self.spawn("tierwise:security-reviewer", model="fable")
        self.assertEqual(decision(out), "deny")
        self.assertIn("opus", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_reviewer_effort_floor_by_tier(self):
        self.start(tier="R3")
        out = self.spawn("tierwise:reviewer", effort="medium")
        self.assertEqual(updated(out)["effort"], "xhigh")
        self.assertIsNone(decision(out))  # permissions stay the user's
        self.assertEqual(updated(self.spawn("tierwise:security-reviewer"))["effort"], "xhigh")

    def test_auto_mode_gets_a_fix_to_reissue_not_a_rewrite(self):
        self.start(tier="R2")
        out = self.spawn("tierwise:reviewer", effort="medium", permission_mode="auto")
        self.assertEqual(decision(out), "deny")
        self.assertIn("re-issue this Agent call with effort: high", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.spawn("tierwise:reviewer", effort="high", permission_mode="auto"))
        self.assertEqual(load_state(self.root)["task"]["counters"]["reviewer"], 1)  # only the call that ran

    def test_r1_reviewer_gets_medium(self):
        self.start(tier="R1")
        self.assertEqual(updated(self.spawn("tierwise:reviewer"))["effort"], "medium")

    def test_builder_below_opus_denied_at_r3(self):
        self.start(tier="R3")
        self.assertEqual(decision(self.spawn("tierwise:builder")), "deny")
        self.assertIsNone(self.spawn("tierwise:builder", model="opus"))

    def test_haiku_builder_denied_at_r2(self):
        self.start(tier="R2")
        self.assertEqual(decision(self.spawn("tierwise:builder", model="haiku")), "deny")

    def test_parallel_builder_cap(self):
        self.start(tier="R1")
        for _ in range(3):
            self.assertIsNone(self.spawn("tierwise:builder"))
        self.assertEqual(decision(self.spawn("tierwise:builder")), "deny")
        guard.subagent_stop({"cwd": self.root, "agent_type": "tierwise:builder", "agent_transcript_path": "/none"})
        self.assertIsNone(self.spawn("tierwise:builder"))

    def test_replan_cap_and_replan_at_max(self):
        self.start()
        self.assertIsNone(self.spawn("tierwise:planner"))  # first plan at its pinned xhigh
        self.assertEqual(updated(self.spawn("tierwise:planner"))["effort"], "max")  # the one replan allowed
        self.assertEqual(decision(self.spawn("tierwise:planner")), "deny")

    def test_replan_in_auto_mode_asks_for_max(self):
        self.start()
        self.spawn("tierwise:planner", permission_mode="auto")
        out = self.spawn("tierwise:planner", permission_mode="auto")
        self.assertIn("re-issue this Agent call with effort: max", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.spawn("tierwise:planner", effort="max", permission_mode="auto"))

    def test_principal_max_only_on_last_rung(self):
        self.start()
        self.assertEqual(updated(self.spawn("tierwise:principal", effort="max"))["effort"], "xhigh")
        with locked_state(self.root) as s:
            s["task"]["rung"] = 4
        self.assertIsNone(self.spawn("tierwise:principal", effort="max"))
        self.assertEqual(decision(self.spawn("tierwise:principal")), "deny")  # cap of two

    def test_fable_exhausted_routes_planner_to_opus_at_the_cards_effort(self):
        for tier, effort in (("R1", None), ("R3", "max")):  # None: the agent's own pinned xhigh
            with self.subTest(tier):
                self.start(tier=tier)
                with locked_state(self.root) as s:
                    s["fable"] = {"week": week_key(), "output": 0, "exhausted": week_key()}
                    s["card"] = {"plannerEffort": effort or "xhigh"}
                up = updated(self.spawn("tierwise:planner"))
                self.assertEqual((up["model"], up.get("effort")), ("opus", effort))

    def test_planner_effort_from_card(self):
        self.start("Add a CSV exporter to app/core.py")
        self.assertIsNone(self.spawn("tierwise:planner"))  # R1 feature: xhigh, the pinned level
        self.start("Rotate the payment signing keys in billing/keys.py")  # R3 task: max
        self.assertEqual(updated(self.spawn("tierwise:planner"))["effort"], "max")

    def test_planner_effort_from_config(self):
        self.config({"planner": {"effort": "high"}})
        self.start()
        self.assertEqual(updated(self.spawn("tierwise:planner"))["effort"], "high")

    def test_depth_one(self):
        self.start()
        self.assertEqual(decision(self.spawn("tierwise:scout", caller="tierwise:builder")), "deny")

    def test_cavecrew_builder_denied_during_task(self):
        self.assertIsNone(self.spawn("caveman:cavecrew-builder"))  # no task yet
        self.start()
        self.assertEqual(decision(self.spawn("caveman:cavecrew-builder")), "deny")

    def test_spawns_are_logged(self):
        self.start()
        self.spawn("tierwise:scout")
        with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
            self.assertIn("spawn tierwise:scout", f.read())


class PreWriteAndHandback(GuardBase):
    def write_by(self, agent, path):
        return guard.pre_write({"cwd": self.root, "agent_type": agent, "tool_input": {"file_path": path}})

    def test_planner_writes_only_plans(self):
        self.assertIsNone(self.write_by("tierwise:planner", ".tierwise/plans/p.md"))
        self.assertEqual(decision(self.write_by("tierwise:planner", "app/core.py")), "deny")
        self.assertEqual(decision(self.write_by("tierwise:planner", ".tierwise/plans/../../app/x.py")), "deny")
        self.assertIsNone(self.write_by("tierwise:planner", os.path.join(self.root, ".tierwise/plans/q.md")))

    def test_readers_write_only_reports(self):
        self.assertIsNone(self.write_by("tierwise:reviewer", ".tierwise/reports/r.md"))
        self.assertEqual(decision(self.write_by("tierwise:scout", "app/core.py")), "deny")

    def test_builder_and_main_session_unrestricted(self):
        self.assertIsNone(self.write_by("tierwise:builder", "app/core.py"))
        self.assertIsNone(guard.pre_write({"cwd": self.root, "tool_input": {"file_path": "app/core.py"}}))

    def test_report_contract(self):
        good = "STATUS: done\nCHANGED: app/core.py\nCHECKS: unit pass\nRISKS: none\nREPORT: none"
        self.assertEqual(guard.check_report(good), [])
        self.assertEqual(guard.check_report("**STATUS:** done\n**CHANGED:** none\n**CHECKS:** none\n"
                                            "**RISKS:** none\n**REPORT:** none"), [])
        self.assertIn("missing field(s): CHANGED, CHECKS, RISKS, REPORT", guard.check_report("STATUS: done")[0])
        self.assertTrue(any("STATUS must" in p for p in guard.check_report(good.replace("done", "great"))))
        self.assertTrue(any("characters" in p for p in guard.check_report(good + "x" * 2000)))
        out = guard.pre_handback({"agent_type": "tierwise:scout", "tool_input": {"message": "PONG"}})
        self.assertEqual(decision(out), "deny")
        self.assertIsNone(guard.pre_handback({"agent_type": "other:agent", "tool_input": {"message": "PONG"}}))


class ReadOnlyBash(GuardBase):
    def bash(self, agent, command):
        return guard.pre_bash({"cwd": self.root, "agent_type": agent, "tool_input": {"command": command}})

    def test_reviewers_may_read(self):
        for cmd in ("git diff HEAD", "git log --oneline -5", "git show HEAD~1:app/core.py", "git status --short",
                    "grep -rn add app/", "python3 -m unittest discover -q", "git -C /x diff", "cat app/core.py 2>/dev/null",
                    "python3 -m pytest -q > /dev/null 2>&1", "git config --get user.name"):
            self.assertIsNone(self.bash("tierwise:reviewer", cmd), cmd)

    def test_reviewers_may_not_change_state(self):
        for cmd in ("git stash", "git stash && python3 -m unittest && git stash pop", "git checkout HEAD~1 -- app/core.py",
                    "git reset --hard", "git commit -am x", "rm -rf build", "echo x > app/core.py", "sed -i s/a/b/ f.py",
                    "python3 -m unittest; git restore .", "cat a | tee out.txt", "git -C /x stash", "pip install requests"):
            self.assertEqual(decision(self.bash("tierwise:reviewer", cmd)), "deny", cmd)
        self.assertEqual(decision(self.bash("tierwise:security-reviewer", "git stash")), "deny")

    def test_builders_and_main_session_are_not_limited(self):
        self.assertIsNone(self.bash("tierwise:builder", "git commit -am 'unit 1'"))
        self.assertIsNone(self.bash("", "git stash"))
        self.assertIsNone(self.bash("other:agent", "rm -rf x"))


class R3PlanFirst(GuardBase):
    def edit_main(self, path):
        return guard.pre_write({"cwd": self.root, "tool_input": {"file_path": path}})

    def test_r3_edits_wait_for_the_plan(self):
        self.start("Split the orders table and migrate the data in db/migrations/0002.sql")
        self.assertEqual(decision(self.edit_main("db/migrations/0002.sql")), "deny")
        self.assertIsNone(self.edit_main(".tierwise/briefs/planner.md"))  # briefs for the planner are fine
        with locked_state(self.root) as s:
            s["task"]["plan"] = ".tierwise/plans/t-split.md"
        self.assertIsNone(self.edit_main("db/migrations/0002.sql"))

    def test_user_can_say_no_plan_and_lower_tiers_are_free(self):
        self.start("Split the orders table and migrate the data, no plan")
        self.assertIsNone(self.edit_main("db/migrations/0002.sql"))
        with locked_state(self.root) as s:
            s["task"]["phase"] = "verified"  # an unfinished R3 task would pass its tier on
        self.start("Add a CSV exporter to app/core.py")
        self.assertIsNone(self.edit_main("app/core.py"))


def stamp(ago=0):
    """A transcript row's time, as Claude Code writes it."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - ago)) + ".250Z"


class SubagentStop(GuardBase):
    def transcript(self, model, out_tokens, handback=True, error=None, then=None, launched=None):
        rows = [{"type": "attachment", "attachment": {"type": "model", "identity": {"modelId": launched}}}] \
            if launched else []
        rows += [{"type": "assistant", "message": {"model": model, "usage": {"output_tokens": out_tokens},
                                                  "content": [{"type": "text", "text": "thinking"}]}}]
        if handback:
            rows.append({"type": "assistant", "timestamp": stamp(),
                         "message": {"model": then or model, "usage": {"output_tokens": 5},
                                                          "content": [
                {"type": "tool_use", "name": "SubagentHandback", "input": {"message": REPORT}}]}})
        if error:
            rows.append({"type": "assistant", "isApiErrorMessage": True,
                         "message": {"model": "<synthetic>", "content": [{"type": "text", "text": error}]}})
        path = os.path.join(self.tmp, f"t{time.time()}.jsonl")
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        return path

    def stop(self, agent, path):
        return guard.subagent_stop({"cwd": self.root, "agent_type": agent, "agent_transcript_path": path,
                                    "effort": {"level": "max"}})

    def test_logs_model_and_records_review(self):
        self.start()
        self.stop("tierwise:reviewer", self.transcript("claude-opus-5-5", 100))
        st = load_state(self.root)
        self.assertIn("code", st["task"]["reviews"])
        with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
            log = f.read()
        self.assertIn("return tierwise:reviewer ran on claude-opus-5-5 · effort max · 105 output tokens", log)

    def test_fable_tally_and_warning(self):
        self.config({"caps": {"fableWeeklyOutputTokensWarn": 1000}})
        self.start()
        self.assertIsNone(self.stop("tierwise:principal", self.transcript("claude-fable-5-2", 600)))
        out = self.stop("tierwise:principal", self.transcript("claude-fable-5-2", 600))
        self.assertIn("past the warning level", out["systemMessage"])
        self.assertEqual(load_state(self.root)["fable"]["output"], 1210)

    def test_planner_on_fable_limit_marks_exhausted(self):
        self.start()
        out = self.stop("tierwise:planner", self.transcript("claude-fable-5-2", 10, handback=False,
                                                           error="Fable limit reached · continuing uses usage credits"))
        self.assertIn("runs on opus", out["systemMessage"])
        self.assertEqual(load_state(self.root)["fable"]["exhausted"], week_key())

    def test_planner_report_records_plan(self):
        self.start()
        self.write(".tierwise/plans/t-x.md", "# plan\n")
        self.stop("tierwise:planner", self.transcript("claude-fable-5-2", 10))
        self.assertEqual(load_state(self.root)["task"]["plan"], ".tierwise/plans/t-x.md")

    def test_a_plan_written_in_a_linked_worktree_is_recorded(self):
        self.start(tier="R3")
        tree = os.path.join(self.tmp, "tree")
        self.git("worktree", "add", "-q", "-b", "side", tree)
        plan = os.path.join(tree, ".tierwise", "plans", "p.md")
        os.makedirs(os.path.dirname(plan))
        with open(plan, "w") as f:
            f.write("# plan\n")
        guard.subagent_stop({"cwd": tree, "agent_type": "tierwise:planner",
                             "agent_transcript_path": self.transcript("claude-fable-5-2", 10)})
        recorded = load_state(self.root)["task"]["plan"]
        self.assertEqual(os.path.realpath(os.path.join(self.root, recorded)), os.path.realpath(plan))

    def test_off_fable_planner_is_flagged(self):
        self.start()
        self.stop("tierwise:planner", self.transcript("claude-opus-4-8", 10))
        with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
            self.assertIn("did not run on Fable", f.read())

    def test_the_return_note_says_when_the_model_changed(self):
        moved = "re-routed from {} to {} (safety classifier, or a usage limit?)".format
        off_opus = "did not run on Opus 5.x (safety classifier, or a pinned version?)"
        o56, o48, f52 = "claude-opus-5-6", "claude-opus-4-8", "claude-fable-5-2"
        s56, s5 = "claude-sonnet-5-6", "claude-sonnet-5"
        self.start()
        for agent, first, then, note in [
            ("security-reviewer", o56, o48, moved(o56, o48)),
            ("planner", f52, o48, moved(f52, o48)),
            ("builder", s56, s5, moved(s56, s5)),
            ("security-reviewer", o48, None, off_opus),
            ("reviewer", o48, None, off_opus),
            ("planner", o56, o48, "did not run on Fable; " + moved(o56, o48)),
            ("security-reviewer", o56, None, None),
            ("security-reviewer", "claude-opus-5-5", None, None),
            ("security-reviewer", "claude-opus-5", None, None),
            ("planner", "claude-fable-5-1", None, None),
        ]:
            with self.subTest(agent=agent, first=first, then=then):
                self.stop(f"tierwise:{agent}", self.transcript(first, 10, then=then))
                with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
                    last = f.read().splitlines()[-1]
                self.assertEqual(last.partition(" · NOTE: ")[2], note or "")

    def last_note(self, agent, path):
        self.stop(f"tierwise:{agent}", path)
        with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
            return f.read().splitlines()[-1].partition(" · NOTE: ")[2]

    def test_a_run_moved_on_its_first_request_is_noted(self):
        # Claude Code then writes no response row for the launch model, only its `model` attachment.
        self.start()
        o56, o5, f52 = "claude-opus-5-6", "claude-opus-5", "claude-fable-5-2"
        why = "(safety classifier, or a usage limit?)"
        self.assertEqual(self.last_note("security-reviewer", self.transcript(o5, 10, launched=o56)),
                         f"re-routed from {o56} to {o5} {why}")
        self.assertEqual(self.last_note("planner", self.transcript(o56, 10, launched=f52)),
                         f"did not run on Fable; re-routed from {f52} to {o56} {why}")
        self.assertEqual(load_state(self.root)["fable"]["output"], 0)  # Opus output is not Fable's
        self.assertEqual(self.last_note("reviewer", self.transcript(o56, 10, launched=o56)), "")

    def test_a_response_written_as_several_rows_is_counted_once(self):
        # Claude Code writes one row per content block, each repeating the response's usage.
        rows = [("m1", 40), ("m1", 100), ("m1", 100), ("m2", 7), (None, 3), (None, 3)]
        path = os.path.join(self.tmp, "blocks.jsonl")
        with open(path, "w") as f:
            for mid, out in rows:
                f.write(json.dumps({"type": "assistant", "message": {
                    "id": mid, "model": "claude-fable-5-2", "usage": {"output_tokens": out}, "content": []}}) + "\n")
        self.assertEqual(guard.read_transcript(path)["output"], 113)  # 100 + 7, and rows with no id each count

    def test_a_resumed_agent_counts_only_what_is_new(self):
        self.start()
        path = self.transcript("claude-fable-5-2", 100)
        self.stop("tierwise:principal", path)
        self.assertEqual(load_state(self.root)["fable"]["output"], 105)
        with locked_state(self.root) as s:
            s["task"]["reviews"] = {}
        with open(path, "a") as f:  # resumed, then stopped without a report
            f.write("\n" + json.dumps({"type": "assistant", "message": {
                "model": "claude-opus-5-6", "usage": {"output_tokens": 7}, "content": []}}) + "\n")
        self.assertIn("re-routed from claude-fable-5-2 to claude-opus-5-6", self.last_note("principal", path))
        st = load_state(self.root)
        self.assertEqual(st["fable"]["output"], 112)
        self.assertEqual(st["task"]["reviews"], {})  # the earlier report is not a review of the new code
        with open(path, "a") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": stamp(), "message": {"model": "claude-fable-5-2", "content": [
                {"type": "tool_use", "name": "SubagentHandback", "input": {"message": REPORT}}]}}) + "\n")
        self.stop("tierwise:principal", path)
        self.assertIn("principal", load_state(self.root)["task"]["reviews"])

    def test_a_half_written_last_row_is_read_at_the_next_stop(self):
        path = self.transcript("claude-opus-5-6", 100)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text[:-20])
        first = guard.read_transcript(path)
        self.assertEqual((first["output"], first["handback"]), (100, False))
        with open(path, "w") as f:
            f.write(text)
        second = guard.read_transcript(path, first["end"])
        self.assertEqual((second["output"], second["handback"]), (5, True))

    def test_the_oldest_read_positions_are_dropped_first(self):
        self.start()
        with locked_state(self.root) as s:
            s["transcripts"] = {f"/z/{i:03d}": [1, 1000 + i] for i in range(200)}
        path = self.transcript("claude-opus-5-6", 10)  # sorts before every /z path in the saved state
        self.stop("tierwise:reviewer", path)
        self.stop("tierwise:reviewer", self.transcript("claude-opus-5-6", 10))
        kept = load_state(self.root)["transcripts"]
        self.assertEqual(len(kept), 200)
        self.assertIn(path, kept)
        self.assertNotIn("/z/000", kept)

    def test_a_review_counts_from_its_report_not_from_the_stop(self):
        self.start()
        for when, expected in [("2026-01-02T03:04:05.500Z", 1767323045.5), (None, None), ("soon", None)]:
            with self.subTest(when=when):
                with locked_state(self.root) as s:
                    s["task"]["reviews"] = {}
                    s["transcripts"] = {}  # even with no stored read position
                path = os.path.join(self.tmp, "report.jsonl")
                with open(path, "w") as f:
                    f.write(json.dumps({"type": "assistant", "timestamp": when, "message": {
                        "model": "claude-opus-5-6", "content": [
                            {"type": "tool_use", "name": "SubagentHandback", "input": {"message": REPORT}}]}}) + "\n")
                self.stop("tierwise:security-reviewer", path)
                self.assertEqual(load_state(self.root)["task"]["reviews"].get("security"), expected)

    def test_two_forms_of_one_model_id_are_not_a_re_route(self):
        self.start()
        for launched, ran in [("claude-haiku-4-5", "claude-haiku-4-5-20251001"),
                              ("claude-sonnet-5-6[1m]", "claude-sonnet-5-6"),
                              ("us.anthropic.claude-opus-4-20250514-v1:0", "claude-opus-4-0")]:
            with self.subTest(launched=launched):
                self.assertEqual(self.last_note("builder", self.transcript(ran, 10, launched=launched)), "")
                self.assertEqual(self.last_note("builder", self.transcript(launched, 10, then=ran)), "")
        for launched, ran in [("claude-opus-5-5", "claude-opus-5"), ("my-route-a", "my-route-b")]:
            with self.subTest(launched=launched):
                self.assertIn("re-routed", self.last_note("builder", self.transcript(ran, 10, launched=launched)))

    def test_a_model_id_cannot_forge_ledger_lines(self):
        self.start()
        self.stop("tierwise:builder", self.transcript("claude-sonnet-5-6\n- forged: review done\x1b[2J", 10))
        with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
            log = f.read()
        self.assertNotIn("\n- forged", log)
        self.assertNotIn("\x1b", log)


class Worktrees(GuardBase):
    """Builders run in their own git worktree; tierwise's state stays in the main checkout."""

    def add_worktree(self):
        path = os.path.join(self.tmp, "wt")
        self.git("worktree", "add", "-q", "-b", "unit-1", path)
        return os.path.realpath(path)

    def test_main_root_from_a_worktree(self):
        from mlib.common import git_root, main_root
        wt = self.add_worktree()
        self.assertEqual(main_root(wt), self.root)
        self.assertEqual(git_root(wt), wt)
        self.assertEqual(main_root(self.root), self.root)
        self.assertIsNone(main_root(self.tmp))

    def test_builder_return_from_a_worktree_is_logged_and_frees_its_slot(self):
        self.start(tier="R1")
        for _ in range(3):
            self.assertIsNone(self.spawn("tierwise:builder"))
        wt = self.add_worktree()
        guard.subagent_stop({"cwd": wt, "agent_type": "tierwise:builder", "agent_transcript_path": "/none"})
        self.assertEqual(load_state(self.root)["inflight"]["builder"], 2)
        with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
            self.assertIn("return tierwise:builder", f.read())
        self.assertFalse(os.path.exists(os.path.join(wt, ".tierwise")))

    def test_gate_checks_the_worktree_and_logs_in_the_main_checkout(self):
        self.config({"checks": {"unit": "test -f PASS"}})
        self.start(tier="R0")
        wt = self.add_worktree()
        with open(os.path.join(wt, "README.md"), "w") as f:
            f.write("# changed in the worktree\n")
        out = flow.gate(self.root, {"cwd": wt})
        self.assertIsNotNone(out)  # the change in the worktree was seen
        self.assertIn("checks pass (secrets)", out["systemMessage"])
        self.assertTrue(os.path.isdir(os.path.join(self.root, ".tierwise", "reports", "checks")))
        self.assertFalse(os.path.exists(os.path.join(wt, ".tierwise")))

    def note(self, agent="tierwise:builder", cwd=None):
        out = guard.subagent_start({"cwd": cwd or self.root, "agent_type": agent, "agent_id": "a"})
        return out and out["hookSpecificOutput"]["additionalContext"]

    def commit(self, root, rel="app/new.py"):
        with open(os.path.join(root, rel), "a") as f:
            f.write("# more\n")
        self.git("-C", root, "add", "-A")
        self.git("-C", root, "commit", "-qm", "more")
        return self.git("-C", root, "rev-parse", "HEAD").strip()

    def test_a_builder_is_told_the_commit_and_what_its_worktree_lacks(self):
        wt = self.add_worktree()
        head = self.commit(self.root)
        self.assertNotIn("Not committed", self.note())
        self.write("README.md", "# edited\n")
        self.write("app/brand_new.py", "N = 1\n")
        for cwd in (self.root, wt):
            note = self.note(cwd=cwd)
            self.assertIn(f"git merge --ff-only {head}", note)
            self.assertIn("already committed", note)
            for name in ("README.md", "app/brand_new.py"):
                self.assertIn(name, note)
        for i in range(12):
            self.write(f".cache/{i:02d}", "x\n")
        self.assertIn("'README.md', '.cache/00'", self.note())  # changed files first: the worktree has old copies
        self.assertIn("and 4 more", self.note())

    def test_the_commands_in_the_note_bring_the_worktree_to_the_commit(self):
        wt = self.add_worktree()
        head = self.commit(self.root)
        def run(cmd):
            return subprocess.run(cmd, shell=True, cwd=wt, capture_output=True, text=True).returncode
        def commands():
            lines = self.note().splitlines()
            merge = next(l for l in lines if l.startswith("git merge"))
            switch = re.search(r"`(git switch -C [^`]+)`", self.note()).group(1)
            return merge, switch.replace("<your branch>", "unit-1")
        merge, _ = commands()
        self.assertEqual(run(merge), 0)
        self.assertEqual(self.git("-C", wt, "rev-parse", "HEAD").strip(), head)
        # The remote's branch moved on while the task's branch did not: the histories diverge.
        self.commit(wt, "app/mainline.py")
        head = self.commit(self.root)
        merge, switch = commands()
        self.assertNotEqual(run(merge), 0)
        self.assertEqual(run(switch), 0)
        self.assertEqual(self.git("-C", wt, "rev-parse", "HEAD").strip(), head)
        self.assertEqual(self.git("-C", wt, "branch", "--show-current").strip(), "unit-1")

    def test_a_session_in_its_own_worktree_hands_over_its_own_commit(self):
        os.makedirs(os.path.join(self.root, ".tierwise"), exist_ok=True)
        wt = self.add_worktree()
        head = self.commit(wt)
        self.assertIsNone(self.spawn("tierwise:builder", cwd=wt))  # no task needed
        self.assertIn(head, self.note())
        self.spawn("tierwise:builder")  # then one from the main checkout
        self.assertNotIn(head, self.note())

    def test_only_isolated_agents_get_the_note(self):
        self.start()
        for agent in ("tierwise:scout", "tierwise:reviewer", "Explore", "tierwise:debugger"):
            self.assertIsNone(self.note(agent), agent)
        self.spawn("tierwise:debugger", isolation="worktree")
        self.assertIn("git merge", self.note("tierwise:debugger"))
        self.spawn("tierwise:debugger")
        self.assertIsNone(self.note("tierwise:debugger"))

    def test_the_start_hook_never_stops_a_builder(self):
        self.assertIsNone(self.note(cwd=self.tmp))
        with mock.patch.object(guard, "main_root", side_effect=OSError("boom")):
            self.assertIsNone(self.note())
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        self.git("-C", empty, "init", "-q")
        self.assertIsNone(self.note(cwd=empty))


class Gate(GuardBase):
    def setUp(self):
        super().setUp()
        self.config({"checks": {"unit": "test -f PASS"}})

    def gate(self, **inp):
        return flow.gate(self.root, {"cwd": self.root, **inp})

    def test_no_task_no_gate(self):
        self.assertIsNone(self.gate())

    def test_a_file_with_a_name_outside_ascii_is_checked(self):
        self.write("app/ölçüm.py", "A = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "two")
        self.start(tier="R0")
        self.write("app/ölçüm.py", "def broken(:\n")
        self.assertIn("FAIL syntax", self.gate()["reason"])

    def test_a_file_name_that_is_not_utf8_is_checked(self):
        self.start(tier="R0")
        with open(os.path.join(os.fsencode(self.root), b"app/caf\xe9.py"), "w") as f:
            f.write("def broken(:\n")
        reason = self.gate()["reason"]
        self.assertIn("FAIL syntax", reason)
        self.assertIn("caf\\udce9.py", reason)

    def test_no_changes_no_gate(self):
        self.start()
        self.assertIsNone(self.gate())

    def test_failing_check_blocks_and_climbs_the_ladder(self):
        self.start(tier="R1")
        self.write("app/core.py", "def add(a, b):\n    return a * b\n")
        out = self.gate()
        self.assertEqual(out["decision"], "block")
        self.assertIn("FAIL unit", out["reason"])
        self.assertIn("Ladder rung 1", out["reason"])
        self.assertEqual(load_state(self.root)["effortFloor"], "high")
        self.touch_change(2)
        self.assertIn("Ladder rung 2", self.gate(stop_hook_active=True)["reason"])

    def touch_change(self, n):
        self.write("app/core.py", f"def add(a, b):\n    return a * b  # attempt {n}\n")
        t = time.time() + n
        os.utime(os.path.join(self.root, "app/core.py"), (t, t))

    def test_stop_without_a_new_change_is_released_not_looped(self):
        self.start(tier="R1")
        self.touch_change(1)
        self.assertEqual(self.gate()["decision"], "block")
        out = self.gate(stop_hook_active=True)  # e.g. the session is asking the user a question
        self.assertNotIn("decision", out)
        self.assertIn("checks still fail (unit)", out["systemMessage"])
        self.assertIn("not verified", out["systemMessage"])
        st = load_state(self.root)["task"]
        self.assertEqual((st["phase"], st["rung"]), ("verify", 1))  # the ladder did not climb

    def test_missing_review_is_never_verified(self):
        self.start(tier="R2")
        self.write("PASS", "")
        self.touch_change(1)
        self.write("app/core.py", "def add(a, b):\n    return a + b\n")
        self.assertEqual(self.gate()["decision"], "block")
        out = self.gate()
        self.assertIn("tierwise:reviewer: it has not run", out["systemMessage"])
        self.assertIn("tierwise:security-reviewer: it has not run", out["systemMessage"])
        self.assertEqual(load_state(self.root)["task"]["phase"], "review")

    def test_pass_then_review_then_verified(self):
        self.start(tier="R1")
        self.write("app/core.py", "def add(a, b):\n    return a + b  # ok\n")
        self.write("PASS", "")
        out = self.gate()
        self.assertEqual(out["decision"], "block")
        self.assertIn("tierwise:reviewer at medium", out["reason"])
        with locked_state(self.root) as s:
            s["task"]["reviews"]["code"] = time.time() + 1
        out = self.gate()
        self.assertNotIn("decision", out)
        self.assertIn("checks pass", out["systemMessage"])
        self.assertEqual(load_state(self.root)["task"]["phase"], "verified")
        self.assertIsNone(self.gate())  # nothing changed since the pass

    def test_r0_needs_no_review(self):
        self.start("Fix typo in README.md", tier="R0")
        self.write("README.md", "# demo, fixed\n")
        self.config({"checks": {"docs": "true"}})
        out = self.gate()
        self.assertIn("checks pass", out["systemMessage"])

    def test_defers_while_tierwise_agents_run(self):
        self.start()
        self.write("app/core.py", "x = 1\n")
        running = [{"type": "subagent", "status": "running", "agent_type": "tierwise:builder"}]
        self.assertIsNone(self.gate(background_tasks=running))
        other = [{"type": "shell", "status": "running"}]
        self.assertEqual(self.gate(background_tasks=other)["decision"], "block")

    def test_gives_up_at_rung_five_and_tells_user(self):
        self.start()
        for n in range(1, 5):
            self.touch_change(n)
            self.assertEqual(self.gate()["decision"], "block")
        self.touch_change(5)
        out = self.gate()
        self.assertNotIn("decision", out)
        self.assertIn("ladder or the gate cap is exhausted", out["systemMessage"])
        self.assertEqual(load_state(self.root)["task"]["phase"], "blocked")

    def test_secret_in_change_blocks(self):
        self.start(tier="R1")
        self.write("PASS", "")
        self.write("app/core.py", 'TOKEN = "ghp_' + "a" * 36 + '"\n')
        out = self.gate()
        self.assertIn("FAIL secrets", out["reason"])

    def test_record_route_continues_task_and_raises_tier(self):
        st = self.start("Add a CSV exporter to app/core.py")
        tid = st["task"]["id"]
        self.write("app/core.py", "def add(a, b):\n    return a + b + 0\n")  # work in progress keeps its task
        flow.record_route(self.root, route("Also update billing/charge.py to log exports", default_config()),
                          "also", "test")
        st = load_state(self.root)
        self.assertEqual((st["task"]["id"], st["task"]["tier"]), (tid, "R3"))

    def test_a_task_with_no_changes_gives_way_to_the_next(self):
        first = self.start("Rename add to plus in app/core.py")["task"]["id"]
        time.sleep(1.1)  # task ids carry the second
        second = self.start("Fix the crash in app/core.py")["task"]
        self.assertNotEqual(second["id"], first)
        self.assertEqual(second["class"], "local-fix")
        with open(os.path.join(self.root, ".tierwise", "ledger.md")) as f:
            self.assertIn(f"task {first} replaced", f.read())
        self.write("app/core.py", "x = 2\n")
        third = self.start("Add a CSV exporter to app/core.py")["task"]
        self.assertEqual(third["id"], second["id"])  # work in progress keeps its task

    def first_task_note(self, sg, env=None):
        os.remove(os.path.join(self.root, ".claude", "tierwise.json"))
        r = route("Add a CSV exporter to app/core.py", default_config())
        with mock.patch.object(flow, "sg_installed", return_value=sg), mock.patch.dict(os.environ, env or {}):
            if not env:
                os.environ.pop("CLAUDE_CODE_USE_BEDROCK", None)
                os.environ.pop("CLAUDE_CODE_USE_MANTLE", None)
            notes = flow.record_route(self.root, r, "p", "test")
        self.assertTrue(os.path.exists(os.path.join(self.root, ".claude", "tierwise.json")))
        self.assertIn("confirm", notes[0])
        return notes[0]

    def test_first_task_writes_its_config_and_never_claude_settings(self):
        for sg in (True, False):
            self.first_task_note(sg)
            self.assertFalse(os.path.exists(os.path.join(self.root, ".claude", "settings.local.json")), sg)

    def test_suggests_the_review_model_only_to_security_guidance_users(self):
        note = self.first_task_note(True)
        self.assertIn('"SECURITY_REVIEW_MODEL": "claude-sonnet-5-6"', note)
        self.assertIn('"claude-sonnet-5-5" if their organization has not enabled Sonnet 5.6', note)
        self.assertNotIn("SECURITY_REVIEW_MODEL", self.first_task_note(False))
        # Bedrock takes another form of the ID, and a wrong one switches the review off.
        for provider in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_MANTLE"):
            self.assertNotIn("SECURITY_REVIEW_MODEL", self.first_task_note(True, {provider: "1"}))
        self.write(".claude/settings.local.json", json.dumps({"env": {"SECURITY_REVIEW_MODEL": "claude-opus-5-5"}}))
        self.assertNotIn("SECURITY_REVIEW_MODEL", self.first_task_note(True))  # the user's own choice stands
        self.assertIsNone(flow.ensure_config(self.root))  # nothing more once a project is configured

    def transcript_of(self, model):
        path = os.path.join(self.tmp, f"main-{model}.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"type": "user", "message": {"content": "x"}}) + "\n")
            f.write(json.dumps({"type": "assistant", "message": {"model": model, "content": []}}) + "\n")
        return path

    def test_main_model_from_transcript(self):
        self.assertEqual(flow.main_model(self.transcript_of("claude-fable-5-2")), "claude-fable-5-2")
        self.assertIsNone(flow.main_model("/nonexistent"))
        self.assertIsNone(flow.main_model(None))

    def test_r3_code_by_fable_is_reviewed_by_opus(self):
        self.start(tier="R3")
        self.write("PASS", "")
        self.write("app/core.py", "def add(a, b):\n    return a + b  # r3\n")
        out = self.gate(transcript_path=self.transcript_of("claude-fable-5-2"))
        self.assertIn("tierwise:reviewer at xhigh", out["reason"])
        self.assertIn("Fable wrote this code, so Opus reviews it", out["reason"])
        self.assertNotIn("tierwise:principal", out["reason"])
        with locked_state(self.root) as s:
            s["task"]["reviews"].update(principal=time.time() + 1, security=time.time() + 1)
        out = self.gate(transcript_path=self.transcript_of("claude-fable-5-2"))
        self.assertIn("tierwise:reviewer: it has not run on this change", out["systemMessage"])  # principal does not count

    def test_r3_code_by_opus_is_reviewed_by_the_principal(self):
        self.start(tier="R3")
        self.write("PASS", "")
        self.write("app/core.py", "def add(a, b):\n    return a + b  # r3\n")
        out = self.gate(transcript_path=self.transcript_of("claude-opus-5-5"))
        self.assertIn("tierwise:principal at xhigh", out["reason"])
        with locked_state(self.root) as s:
            s["task"]["reviews"].update(principal=time.time() + 1, security=time.time() + 1)
        self.assertIn("checks pass", self.gate(transcript_path=self.transcript_of("claude-opus-5-5"))["systemMessage"])


if __name__ == "__main__":
    unittest.main()
