"""Spawn guard and subagent hooks.

pre_agent      PreToolUse on Agent: model map, effort floors and overrides, caps, task budget, depth, Fable fallback.
pre_write      PreToolUse on Write/Edit inside tierwise agents: planner writes only plans, readers only reports.
pre_handback   PreToolUse on SubagentHandback: the report contract.
subagent_stop  SubagentStop: log the model that actually ran, tally Fable output, record reviews, detect a
               planner that hit the Fable limit.
stop_failure   StopFailure: the same for an agent that safeguards, a usage limit or an API error ended; Claude Code
               raises no SubagentStop then.
subagent_start SubagentStart: tell an isolated agent which commit holds the task's code.
Each returns the hook's JSON output, or None for no output.
"""
import json
import os
import re
import time
from datetime import datetime

from .common import (EFFORTS, changed_files, git, git_root, ledger, load_config, load_state, locked_state, main_root,
                     max_effort, mdir, short, task_active, tier_at_least, untracked, week_key)
from .flow import LIMIT_TEXT, REVIEW_EFFORT, failure, mark_turn, open_task_for_edit

POLICY = {
    "scout": {"models": ["haiku"], "efforts": ["low", "medium"], "writes": ".tierwise/reports/"},
    "analyst": {"models": ["sonnet"], "efforts": ["medium", "high"], "writes": ".tierwise/reports/"},
    "planner": {"models": ["fable", "opus"], "efforts": ["high", "xhigh", "max"], "writes": ".tierwise/plans/"},
    "builder": {"models": ["sonnet", "haiku", "opus"], "efforts": ["low", "medium", "high"]},
    "debugger": {"models": ["opus"], "efforts": ["high", "xhigh"]},
    "reviewer": {"models": ["opus"], "efforts": ["medium", "high", "xhigh"], "writes": ".tierwise/reports/"},
    "security-reviewer": {"models": ["opus"], "efforts": ["high", "xhigh"], "writes": ".tierwise/reports/"},
    "principal": {"models": ["fable", "opus"], "efforts": ["xhigh", "max"]},
}
REVIEW_KIND = {"reviewer": "code", "security-reviewer": "security", "principal": "principal"}
# Effort each agent's definition pins; the guard adds an effort to the call only when it must differ.
PINNED_EFFORT = {"scout": "low", "analyst": "high", "planner": "xhigh", "builder": "medium", "debugger": "xhigh",
                 "reviewer": "high", "security-reviewer": "high", "principal": "xhigh"}
# Built-in agent types that inherit the main session's model (Opus or Fable prices) for work tierwise routes cheaper.
# Superpowers' subagent-driven-development, requesting-code-review and dispatching-parallel-agents use them.
BUILTIN_INHERITORS = {"Explore", "general-purpose", "Plan"}
REPORT_FIELDS = ["STATUS", "CHANGED", "CHECKS", "RISKS", "REPORT"]
STATUSES = {"done", "partial", "blocked", "failed"}
MAX_REPORT_CHARS = 1500
# Spawns that escalate a task; past caps.taskBudgetUsd, which is off unless the user sets it, they wait for the user. Scouts, analysts, builders and
# reviewers stay allowed: the cap stops escalation, not verification.
BUDGET_CAPPED = {"planner", "principal", "debugger"}


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": f"tierwise: {reason}"}}


def rewrite(tool_input, updates, note):
    # No permissionDecision: the user's permission rules still decide whether the call runs.
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {**tool_input, **updates},
                                   "additionalContext": f"tierwise: {note}"}}


def _fable_exhausted(state):
    return state.get("fable", {}).get("exhausted") == week_key()


def task_usage(root, task_id):
    """List-price dollars the task has used so far, from .tierwise/usage.json (the mod keeps it); None if unknown."""
    try:
        with open(mdir(root, "usage.json")) as f:
            used = json.load(f)[task_id]["cost"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return float(used) if isinstance(used, (int, float)) and not isinstance(used, bool) else None


def over_budget(root, task, caps):
    """(used, cap) when the task's usage is at or past caps.taskBudgetUsd, else None (also with no cap or no file)."""
    cap = caps.get("taskBudgetUsd")
    if cap is None or isinstance(cap, bool) or not isinstance(cap, (int, float)) or not task.get("id"):
        return None
    used = task_usage(root, task["id"])
    return (used, cap) if used is not None and used >= cap else None


def pre_agent(inp):
    ti = inp.get("tool_input") or {}
    target = ti.get("subagent_type") or ""
    caller = inp.get("agent_type") or ""
    root = main_root(inp.get("cwd") or ".")
    state = load_state(root) if root else {}
    if root and not caller:
        collect_failed(root, inp)  # a dead builder must not hold a slot, nor a planner without credits be tried again
        state = load_state(root)
    active = task_active(state)

    if caller.startswith("tierwise:"):
        return deny("tierwise agents do not spawn agents; delegation depth stays at one. Report back instead.")
    if target == "caveman:cavecrew-builder" and active:
        return deny("use tierwise:builder, which pins its model and effort; cavecrew-builder inherits Opus.")
    if target in BUILTIN_INHERITORS and root and os.path.isdir(os.path.join(root, ".tierwise")) and \
            not load_config(root).get("allowBuiltinAgents"):
        return deny(f"the built-in {target} agent runs on your main model's prices. Send the same prompt to the "
                    f"tierwise agent for the job: {suggest_agent(ti)}. (tierwise:scout for lookups and exploration, "
                    "tierwise:analyst for explanations and impact maps, tierwise:builder for an implementation unit, "
                    "tierwise:reviewer for a review, tierwise:planner for a plan.)")
    if not target.startswith("tierwise:"):
        return None
    name = short(target)
    pol = POLICY.get(name)
    if pol is None:
        return None
    cfg = load_config(root) if root else load_config(None)
    task = state.get("task") or {}
    tier = task.get("tier") if active else (state.get("card") or {}).get("tier") or "R1"
    counters = task.get("counters", {})
    caps = cfg["caps"]
    model, effort = ti.get("model"), ti.get("effort")
    updates, notes = {}, []

    # Budget (per task): checked first, so a capped spawn is never asked to be re-issued.
    if active and root and name in BUDGET_CAPPED:
        over = over_budget(root, task, caps)
        if over:
            return deny(f"task budget reached: this task has used ${over[0]:.2f} of its ${over[1]:.2f} "
                        "(caps.taskBudgetUsd; list-price equivalent: on a subscription this is usage of your limits, "
                        f"not a bill). Do not spawn {name}. Stop and ask the user whether to continue, with what is "
                        "done and what is left; they can raise caps.taskBudgetUsd in .claude/tierwise.json. Scouts, "
                        "analysts, builders and reviewers are still allowed: the cap stops escalation, not "
                        "verification.")

    # Haiku locates; it does not judge. Research, evaluation and recommendations go to the analyst (Sonnet).
    if name == "scout" and SCOUT_JUDGMENT.search(ti.get("prompt") or ""):
        return deny("tierwise:scout (Haiku) locates and digests; this brief asks for judgment "
                    f"(\"{SCOUT_JUDGMENT.search(ti.get('prompt') or '').group(0)}\"). Send it to tierwise:analyst, "
                    "or split it: the scout finds the files, the analyst weighs them.")

    # Models
    if name in ("planner", "principal") and model in (None, "fable") and _fable_exhausted(state):
        updates["model"] = cfg["planner"].get("fallbackModel", "opus")
        notes.append(f"Fable is not available this week; {name} runs on {updates['model']} instead")
    elif model and model not in pol["models"]:
        return deny(f"{name} runs on {' or '.join(pol['models'])}, not {model}.")
    if name == "builder":
        m = model or "sonnet"
        if tier == "R3" and m != "opus":
            updates["model"] = "opus"
            notes.append("at R3 builders run on Opus")
        elif m == "haiku" and tier_at_least(tier, "R2"):
            return deny(f"no Haiku edits at {tier}; use the default (Sonnet).")

    # Efforts
    if name in ("reviewer", "security-reviewer"):
        floor = REVIEW_EFFORT.get(tier, "high") if name == "reviewer" else max_effort(REVIEW_EFFORT.get(tier), "high")
        if effort is None or EFFORTS.index(effort) < EFFORTS.index(floor):
            updates["effort"] = floor
            if effort:
                notes.append(f"{name} effort raised to {floor} for {tier}; reviews are never lowered")
    if name == "planner" and effort is None and "effort" not in updates:
        replan = active and counters.get("planner", 0) >= 1
        want = cfg["planner"].get("replanEffort", "max") if replan else \
            (state.get("card") or {}).get("plannerEffort") or cfg["planner"].get("effort", "xhigh")
        if want != PINNED_EFFORT["planner"]:
            updates["effort"] = want
            notes.append(f"planner at {want}" + (" for a replan" if replan else ""))
    if name == "principal" and effort == "max" and task.get("rung", 0) < 4 and state.get("effortOverride") != "max":
        updates["effort"] = "xhigh"
        notes.append("principal runs at max only on the last debugging rung; using xhigh")
    # Past the calls planned for Fable the work goes on, on Opus: a cap must not stop the user's task. In auto mode the
    # call stays as it is, because correcting it would show the user an error.
    cap = {"planner": caps.get("replansPerTask", 1), "principal": caps.get("principalCallsPerTask", 2)}.get(name)
    used = counters.get(name, 0) - (name == "planner")  # the first plan is no replan
    if active and isinstance(cap, (int, float)) and used >= cap and model in (None, "fable") and \
            "model" not in updates and inp.get("permission_mode") != "auto":
        updates["model"] = cfg["planner"].get("fallbackModel", "opus")
        notes.append(f"{name} call {counters.get(name, 0) + 1} of this task runs on {updates['model']}")
    final_effort = updates.get("effort", effort)
    if final_effort and final_effort not in pol["efforts"]:
        return deny(f"{name} effort must be one of {', '.join(pol['efforts'])}, not {final_effort}.")

    # In auto mode a hook may not change a call's input after auto mode reviewed it (Claude Code refuses
    # the call), so the guard names the exact fix and the caller re-issues it. Nothing is counted yet.
    if updates and inp.get("permission_mode") == "auto":
        fix = ", ".join(f"{k}: {v}" for k, v in updates.items())
        return deny(f"re-issue this Agent call with {fix}" + (f" ({'; '.join(notes)})" if notes else "") +
                    ". Same subagent_type and prompt.")

    # Caps (per task)
    if active:
        running = (state.get("inflight") or {}).get("builder", 0)
        if name == "builder" and running >= caps.get("parallelBuilders", 3):
            return deny(f"{running} builders already running (cap {caps.get('parallelBuilders', 3)}); wait for one.")
        with locked_state(root) as s:
            c = s["task"].setdefault("counters", {})
            c[name] = c.get(name, 0) + 1
            if name == "builder":
                s.setdefault("inflight", {})["builder"] = s.get("inflight", {}).get("builder", 0) + 1
    if name in ISOLATED and root and os.path.isdir(os.path.join(root, ".tierwise")):
        # The checkout this session works in, which may itself be a linked worktree: see subagent_start.
        source = git_root(inp.get("cwd") or ".") if name == "builder" or ti.get("isolation") == "worktree" else None
        with locked_state(root) as s:
            s.setdefault("spawnedFrom", {})[name] = source
    if root:
        ledger(root, f"spawn {target} model={updates.get('model', model or 'pinned')} "
                     f"effort={updates.get('effort', effort or 'pinned')}{' · ' + '; '.join(notes) if notes else ''}")
    return rewrite(ti, updates, "; ".join(notes) or "input adjusted") if updates else None


ISOLATED = ("builder", "debugger")  # agents that work, or may be asked to work, in a git worktree of their own


def start_note(source):
    """What an agent in a new worktree must know about the code in `source`; None without a commit there."""
    code, out, _ = git(source, "rev-parse", "--verify", "HEAD")
    if code != 0:
        return None
    head, new = out.strip(), untracked(source)
    changed = changed_files(source, head, new)
    dirty = changed + [f for f in changed_files(source, head) if f not in changed]  # old copies matter most
    lines = [
        f"[tierwise] The task's code is commit {head}, checked out in {source}. Claude Code may have started your "
        "worktree from the remote's default branch, which lacks commits that were not pushed. If you have already "
        "committed in this worktree, skip this. Otherwise run this in your worktree before your first change:",
        f"git merge --ff-only {head}",
        "- It fast-forwards or says \"Already up to date\": go on.",
        "- It refuses because the branches diverged: your branch is new, so nothing is lost by moving it. With no "
        f"changes of your own, run `git switch -C <your branch> {head}`.",
        "- Anything else, or that fails too: report `blocked` with the output. Never use `reset --hard` or force.",
    ]
    if dirty:
        more = f" and {len(dirty) - 10} more" if len(dirty) > 10 else ""
        lines.append(f"Not committed there, so missing from your worktree: {', '.join(map(repr, dirty[:10]))}{more}. "
                     "If your unit needs one of them, report `blocked` and name it.")
    return "\n".join(lines)


def subagent_start(inp):
    agent = inp.get("agent_type") or ""
    name = short(agent)
    if not agent.startswith("tierwise:") or name not in ISOLATED:
        return None
    try:
        root = main_root(inp.get("cwd") or ".")
        if not root:
            return None
        source = (load_state(root).get("spawnedFrom") or {}).get(name)
        if not source or not os.path.isdir(source):
            source = root if name == "builder" else None
        text = start_note(source) if source else None
    except Exception:  # a missing note must never stop an agent
        return None
    return {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": text}} if text else None


def suggest_agent(tool_input):
    """The tierwise agent a built-in agent's job most likely belongs to, from its description and prompt."""
    text = f"{tool_input.get('description', '')} {tool_input.get('prompt', '')}".lower()
    if re.search(r"\breview|audit|critique|second opinion|check (the|this) (diff|change|code)", text):
        return "tierwise:reviewer"
    if re.search(r"\bplan\b|design the|architecture for", text) and tool_input.get("subagent_type") == "Plan":
        return "tierwise:planner"
    if re.search(r"\b(find|search|locate|where|list|explore|look for|grep|inventory|which files)\b", text):
        return "tierwise:scout"
    if re.search(r"\b(explain|how does|understand|impact|map)\b", text):
        return "tierwise:analyst"
    return "tierwise:scout" if tool_input.get("subagent_type") == "Explore" else "tierwise:builder"


def r3_plan_first(inp):
    """At R3 the main session edits nothing until tierwise:planner has written the plan (unless the user said no plan)."""
    root = main_root(inp.get("cwd") or ".")
    state = load_state(root) if root else {}
    task = state.get("task") or {}
    if not task_active(state) or task.get("tier") != "R3" or task.get("plan") or \
            task.get("noPlan") == "R3" or not task.get("needsPlan", (state.get("card") or {}).get("plan")):
        return None
    ti = inp.get("tool_input") or {}
    path = ti.get("file_path") or ti.get("notebook_path") or ""
    rel = os.path.relpath(os.path.abspath(os.path.join(inp.get("cwd") or ".", path)), root)
    if rel.startswith(".tierwise" + os.sep) or rel == ".tierwise":
        return None
    return deny("R3 task: the plan comes first (threat model, rollback, irreversible steps). Spawn tierwise:planner; "
                "your edits are allowed once its plan is written. If the user said no plan, say so in your next "
                "prompt to tierwise.")


def open_task(inp):
    cwd = inp.get("cwd") or "."
    root = main_root(cwd)
    ti = inp.get("tool_input") or {}
    folder, name = os.path.split(os.path.join(cwd, ti.get("file_path") or ti.get("notebook_path") or ""))
    if not root or git_root(cwd) != root:
        return None  # in a linked worktree the base would be the wrong commit
    state = load_state(root)
    if task_active(state) and state["task"].get("phase") != "verified" and not state["task"].get("byEdit"):
        return None
    rel = os.path.relpath(os.path.join(os.path.realpath(folder), name), os.path.realpath(root))
    if rel.split(os.sep)[0] in ("..", ".", ".git", ".tierwise") or rel == os.path.join(".claude", "tierwise.json"):
        return None
    return open_task_for_edit(root, [rel]) if git(root, "check-ignore", "-q", "--", rel)[0] != 0 else None


def pre_write(inp):
    caller = inp.get("agent_type") or ""
    if not caller:
        note = open_task(inp)
        out = r3_plan_first(inp)
        if note:
            out = out or {"hookSpecificOutput": {"hookEventName": "PreToolUse"}}
            out["hookSpecificOutput"]["additionalContext"] = note
        return out
    name = short(caller) if caller.startswith("tierwise:") else None
    allowed = POLICY.get(name, {}).get("writes") if name else None
    if not allowed:
        return None
    ti = inp.get("tool_input") or {}
    path = ti.get("file_path") or ti.get("notebook_path") or ti.get("path") or ""
    cwd = inp.get("cwd") or "."
    root = git_root(cwd) or cwd
    rel = os.path.relpath(os.path.abspath(os.path.join(cwd, path)), root)
    if rel.startswith(allowed) and ".." not in rel.split(os.sep):
        return None
    return deny(f"{name} may write only under {allowed} (tried {rel}).")


# Read-only agents may run commands that read (git diff/log/show/status, grep, tests); never ones that change
# the working tree, the index, refs or files. Checked on each segment of a compound command.
SCOUT_JUDGMENT = re.compile(
    r"\b(?:evaluate|evaluation|assess(?:ment)?|recommend\w*|research|which (?:is|would be) better|pros and cons|"
    r"trade-?offs?|judge|rank (?:them|these|the)|should we|decide|best approach|review (?:the|this) (?:design|code))\b",
    re.I)
READ_ONLY_AGENTS = {"scout", "analyst", "reviewer", "security-reviewer"}
MUTATING = re.compile(
    r"^\s*(?:sudo\s+)?(?:git\s+(?:-C\s+\S+\s+)?(?:stash|checkout|switch|reset|restore|commit|push|pull|merge|rebase|"
    r"cherry-pick|revert|clean|rm|mv|apply|am|add|tag|worktree\s+(?:add|remove|prune)|branch\s+-[dDmM]|"
    r"update-ref|config\s+(?!--get|-l|--list))|rm|mv|cp|chmod|chown|truncate|dd|mkfs|tee|"
    r"pip3?\s+install|npm\s+(?:install|i|ci|uninstall)|yarn\s+add|sed\s+-i|perl\s+-p?i)\b")
REDIRECT = re.compile(r"(?<![0-9&])>>?\s*(?!/dev/null|&)\S")


# A command of the main session that may write a file: a redirect into one, an editor, or a script given inline.
MAY_WRITE = re.compile(r"(?<![0-9&])>{1,2}[ \t]*(?!&|/dev/)[^\s>]|\btee\b|\b(?:sed|perl)\b[^|;\n]*\s-\w*i|"
                       r"\b(?:python[\d.]*|node|ruby|perl)\s+-(?:\s|c|e|$)|\b(?:python[\d.]*|node|bash|sh)\s*<<|"
                       r"(?:^|[;&|\n]\s*)(?:cp|mv|install|patch|truncate|dd)\b|\bgit\s+apply\b", re.M)


def pre_bash(inp):
    caller = inp.get("agent_type") or ""
    if not caller:
        command = (inp.get("tool_input") or {}).get("command") or ""
        root = main_root(inp.get("cwd") or ".") if MAY_WRITE.search(command[:4000]) else None
        if root and git_root(inp.get("cwd") or ".") == root:
            mark_turn(root, command)
        return None
    if short(caller) not in READ_ONLY_AGENTS or not caller.startswith("tierwise:"):
        return None
    cmd = (inp.get("tool_input") or {}).get("command") or ""
    for part in re.split(r"&&|\|\||;|\||\n|\$\(|`", cmd):
        if MUTATING.search(part) or REDIRECT.search(part):
            return deny(f"{short(caller)} is read-only: `{part.strip()[:80]}` would change files, the index or git "
                        "state. Read the diff with `git diff` / `git show <rev>:<path>` instead, and write findings "
                        "only to your report file.")
    return None


def report_status(message):
    """The first word of a report's STATUS line, in lower case; "" when there is none."""
    m = re.search(r"(?m)^\s*\**STATUS\**\s*:[\s*]*([A-Za-z]*)", message or "")
    return m.group(1).lower() if m else ""


def check_report(message):
    """Problems with a hand-back report, or [] when it meets the contract."""
    problems = []
    fields = {}
    for line in (message or "").splitlines():
        m = re.match(r"\s*\**([A-Z]+)\**\s*:\s*\**\s*(.*)", line)
        if m and m.group(1) in REPORT_FIELDS:
            fields[m.group(1)] = m.group(2).strip()
    absent = [f for f in REPORT_FIELDS if f not in fields]
    if absent:
        problems.append(f"missing field(s): {', '.join(absent)}")
    status = report_status(message)
    if "STATUS" in fields and status not in STATUSES:
        problems.append(f"STATUS must start with one of {', '.join(sorted(STATUSES))}")
    if len(message or "") > MAX_REPORT_CHARS:
        problems.append(f"report is {len(message)} characters; keep it under {MAX_REPORT_CHARS} and put detail in "
                        "the REPORT file")
    return problems


def pre_handback(inp):
    caller = inp.get("agent_type") or ""
    if not caller.startswith("tierwise:"):
        return None
    problems = check_report((inp.get("tool_input") or {}).get("message", ""))
    if not problems:
        return None
    return deny("report rejected: " + "; ".join(problems) + ". Resend it in this form:\nSTATUS: done|partial|"
                "blocked|failed — one line\nCHANGED: files, or none\nCHECKS: what ran and the result\nRISKS: open "
                "risks, or none\nREPORT: path of the full report under .tierwise/reports/, or none")


def clean_model_id(model):
    """A model ID safe to write on one ledger line; it comes from the API or a gateway."""
    return re.sub(r"[^\w.:/@\[\]-]", "?", str(model))[:200]


def row_time(row):
    """When a transcript row was written, in seconds since the epoch; None when it does not say."""
    try:  # Python before 3.11 does not read the Z
        return datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError):
        return None


def read_transcript(path, seen=0):
    """What a subagent's transcript says: the model launched, the models that answered, output tokens, its report and any errors.

    `handback` means a report that Claude Code accepted, `status` its first word and `reported` when it was sent. A hook
    can refuse a report; `refused` counts those. `error` is the message the run ended on, None when it did not fail.

    `seen` is the size already read at the agent's last stop: a resumed agent keeps its transcript, and its earlier
    output, report and errors must not count again. The models are those of the whole run."""
    info = {"launched": None, "models": [], "output": 0, "handback": False, "reported": None, "errors": [], "end": seen,
            "status": "", "refused": 0, "error": None, "responses": 0}
    waiting = {}  # reports sent, until Claude Code's answer to the call
    counted = {}  # output tokens already counted, per response id
    try:
        with open(path, "rb") as f:
            if seen > os.path.getsize(path):
                seen = 0  # not the file that was read before
            end = 0
            for line in f:
                new = end >= seen
                end += len(line)
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                info["end"] = end  # a row still being written is read at the next stop
                attached = row.get("attachment")
                if not info["launched"] and isinstance(attached, dict) and attached.get("type") == "model":
                    launched = (attached.get("identity") or {}).get("modelId")
                    info["launched"] = clean_model_id(launched) if launched else None
                msg = row.get("message") or {}
                if not isinstance(msg, dict):
                    continue
                if row.get("type") == "user":
                    for block in msg.get("content") if isinstance(msg.get("content"), list) else []:
                        sent = waiting.pop(block.get("tool_use_id"), None) if isinstance(block, dict) else None
                        if sent and (block.get("is_error") or re.search(r'"success\\*":\s*false', json.dumps(block))):
                            info["refused"] += 1
                        elif sent:
                            info.update(sent)
                if row.get("type") != "assistant":
                    continue
                model = msg.get("model")
                if model and model != "<synthetic>":
                    if clean_model_id(model) not in info["models"]:
                        info["models"].append(clean_model_id(model))
                    if new:
                        info["error"], info["responses"] = None, info["responses"] + 1  # it went on after an error
                # One row per content block, each repeating the response's usage: count a response once.
                out, mid = (msg.get("usage") or {}).get("output_tokens", 0) or 0, msg.get("id")
                if new:
                    info["output"] += max(0, out - counted.get(mid, 0)) if mid else out
                if mid:
                    counted[mid] = max(out, counted.get(mid, 0))
                for block in (msg.get("content") or []) if new else []:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and \
                            block.get("name") == "SubagentHandback":
                        message = (block.get("input") or {}).get("message", "")
                        waiting[block.get("id")] = {"handback": True, "reported": row_time(row), "message": message,
                                                    "status": report_status(message)}
                    if isinstance(block, dict) and block.get("type") == "text" and row.get("isApiErrorMessage"):
                        info["errors"].append(block.get("text", "")[:300])
                        info["error"] = block.get("text", "")[:2000]
    except OSError:
        pass
    for sent in waiting.values():  # no answer on record yet: judge the report as the hand-back hook would
        if check_report(sent["message"]):
            info["refused"] += 1
        else:
            info.update(sent)
    return info


# The same reading of a model ID as MODEL in hooks/savings.js: family, major, minor; a date is not a version.
MODEL_VERSION = re.compile(r"(fable|mythos|opus|sonnet|haiku)-(\d{1,2})(?!\d)(?:[-.]([1-9]\d?)(?!\d))?")


def model_version(model):
    """What tells one model from another: its family and version, or the whole ID when it names none."""
    m = re.search("claude-" + MODEL_VERSION.pattern, model) or MODEL_VERSION.search(model)
    return m.groups() if m else model


def model_notes(name, models, launched=None):
    """What the ledger points out about the models an agent ran on (distinct IDs, in order of first use).

    `launched` is the model it was started on: a run moved on its first request has no response from it."""
    notes = []
    if not models:
        return notes
    if name in ("planner", "principal") and not any("fable" in m for m in models):
        notes.append("did not run on Fable")
    # shortcut: names Opus 5, revisit when Opus 6 ships
    if name in ("reviewer", "security-reviewer") and not any("opus-5" in m for m in models):
        notes.append("did not run on Opus 5.x (safety classifier, or a pinned version?)")
    ran = {}  # one ID per version: claude-haiku-4-5 and claude-haiku-4-5-20251001 are the same model
    for model in ([launched] if launched else []) + models:
        ran.setdefault(model_version(model), model)
    if len(ran) > 1:
        # Claude Code re-runs a flagged request on an older model, and the agent stays on it.
        notes.append(f"re-routed from {' to '.join(ran.values())} (safety classifier, or a usage limit?)")
    return notes


def review_note(info, stopped):
    """Why an agent's run left no review that counts."""
    if stopped:
        return stopped
    if info["handback"]:
        return {"text": f"it reported `{info['status'] or 'no status'}`, so the review is not finished"}
    if info["refused"]:
        return {"text": "its report was refused and never sent again in the required form"}
    return {"text": "it ended without a report"}


# Limits that keep Fable away for longer than a few hours; a five-hour or per-minute limit does not.
FABLE_GONE = re.compile(r"(?i)fable (?:[\d.]+ )?(?:limit|requires)|usage credits|weekly limit")


def stop_failure(inp):
    """An agent that Claude Code ended on an error. The main session's own errors are Claude Code's to explain."""
    agent_id, main = inp.get("agent_id") or "", inp.get("transcript_path") or ""
    if not agent_id or not (inp.get("agent_type") or "").startswith("tierwise:"):
        return None
    own = f"agent-{agent_id}.jsonl"
    path = main if os.path.basename(main) == own else os.path.join(os.path.splitext(main)[0], "subagents", own)
    return subagent_stop({**inp, "agent_transcript_path": path},
                         failed=failure(inp.get("last_assistant_message"), inp.get("error")))


def collect_failed(root, inp):
    """Take in agents that ended on an error without any hook saying so, from this session's agent transcripts."""
    folder = os.path.join(os.path.splitext(inp.get("transcript_path") or "")[0], "subagents")
    if not os.path.isdir(folder) or not os.path.isdir(mdir(root)):
        return
    read = load_state(root).get("transcripts") or {}
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        try:
            if not name.endswith(".jsonl") or os.path.getsize(path) <= read.get(path, [0])[0]:
                continue
            with open(path[:-6] + ".meta.json") as f:
                agent = json.load(f).get("agentType") or ""
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - 100_000))
                last = json.loads(f.read().splitlines()[-1])
        except (OSError, ValueError, IndexError, AttributeError):
            continue
        if agent.startswith("tierwise:") and isinstance(last, dict) and last.get("isApiErrorMessage"):
            info = read_transcript(path, read.get(path, [0])[0])
            subagent_stop({"cwd": root, "agent_type": agent, "agent_transcript_path": path},
                          failed={**failure(info["error"], last.get("error")), "at": row_time(last)})


def subagent_stop(inp, failed=None):
    """Take in an agent's end. `failed` says why Claude Code ended it, when it did (see failure())."""
    agent = inp.get("agent_type") or ""
    if not agent.startswith("tierwise:"):
        return None
    root = main_root(inp.get("cwd") or ".")  # a builder runs in its own worktree
    if not root or not os.path.isdir(os.path.join(root, ".tierwise")):
        return None
    name = short(agent)
    path = inp.get("agent_transcript_path") or ""
    known = (load_state(root).get("transcripts") or {}).get(path, [0])
    info = read_transcript(path, known[0])
    if failed and len(known) > 2 and not info["responses"]:
        with locked_state(root) as s:  # this end is on record: only its last row was written after the hook ran
            s["transcripts"][path][0] = info["end"]
        return None
    if not failed and info["error"] and not info["handback"]:
        failed = failure(info["error"])
    effort = (inp.get("effort") or {}).get("level") if isinstance(inp.get("effort"), dict) else inp.get("effort")
    fable_out = info["output"] if any("fable" in m for m in info["models"]) else 0
    message = None
    cfg = load_config(root)
    at = (failed or {}).get("at") or time.time()
    with locked_state(root) as s:
        read = s.setdefault("transcripts", {})
        if read.get(path, [0])[0] != known[0]:
            return None  # another hook took this end in after the state was read above
        started = row_time({"timestamp": (s.get("task") or {}).get("started")}) if task_active(s) else None
        if started and at < started - 1:  # the task's start has whole seconds
            read[path] = [info["end"], time.time(), "failed"]
            return None  # it belongs to an earlier task, and ended without any hook saying so
        read[path] = [info["end"], time.time()] + (["failed"] if failed else [])
        for old in sorted(read, key=lambda p: read[p][1])[:-200]:  # the state file does not keep insertion order
            del read[old]
        if name == "builder":
            inflight = s.setdefault("inflight", {})
            inflight["builder"] = max(0, inflight.get("builder", 0) - 1)
        fab = s.setdefault("fable", {})
        if fab.get("week") != week_key():
            fab.clear()
            fab["week"], fab["output"] = week_key(), 0
        before = fab.get("output", 0)
        fab["output"] = before + fable_out
        warn_at = cfg["caps"].get("fableWeeklyOutputTokensWarn")  # off unless the user sets it
        if isinstance(warn_at, (int, float)) and before < warn_at <= fab["output"]:
            message = (f"tierwise: Fable output this week is {fab['output']:,} tokens, past the warning level "
                       f"({warn_at:,}). Plans may soon fall back to Opus.")
        limited = LIMIT_TEXT.search(" ".join(info["errors"])) or (failed or {}).get("kind") == "limit"
        if name in ("planner", "principal") and not info["handback"] and limited:
            gone = FABLE_GONE.search(" ".join([*info["errors"], (failed or {}).get("text", "")]))
            if gone and week_key(at) == week_key():
                fab["exhausted"] = week_key()
            counters = (s.get("task") or {}).get("counters") or {}
            if counters.get(name):
                counters[name] -= 1  # it did no work, so the call on the other model is not a replan or a second opinion
        if name in REVIEW_KIND and task_active(s):
            reviews, kind = s["task"].setdefault("reviews", {}), REVIEW_KIND[name]
            notes = s["task"].setdefault("reviewNotes", {})
            if info["reported"] and info["status"] == "done":
                # The report's own time: code changed after it was not reviewed, however late the agent stops.
                reviews[kind] = max(reviews.get(kind) or 0, info["reported"])
                notes.pop(kind, None)
            else:
                note, before = review_note(info, failed), notes.get(kind) or {}
                kept = [] if before.get("kind") == "limit" != note.get("kind") else before.get("tries", [])
                tries = kept + [at]  # a limit says nothing about the reviewer
                notes[kind] = {**note, "at": at, "tries": tries, "times": len(tries)}
        if name == "planner" and info["handback"] and info["status"] == "done" and task_active(s):
            # A session in a linked worktree has its planner write there, not in the main checkout.
            folders = {os.path.join(r, ".tierwise", "plans") for r in (root, git_root(inp.get("cwd") or ".") or root)}
            plans = sorted((os.path.join(d, p) for d in folders if os.path.isdir(d) for p in os.listdir(d)
                            if p.endswith(".md")), key=os.path.getmtime)
            # An older file is another task's plan.
            plans = [p for p in plans if os.path.getmtime(p) >= (started or 0) - 1]
            if plans:
                s["task"]["plan"] = os.path.relpath(plans[-1], root)
                s["task"]["phase"] = "plan"
    ran = ", ".join(info["models"]) or "unknown model"
    notes = model_notes(name, info["models"], info["launched"])
    surprise = f" · NOTE: {'; '.join(notes)}" if notes else ""
    ledger(root, f"return {agent} ran on {ran} · effort {effort or '?'} · {info['output']:,} output tokens · "
                 f"{'report delivered' if info['handback'] else 'NO report'}"
                 f"{' · ' + failed['text'] if failed else ''}{surprise}")
    return {"systemMessage": message} if message else None
