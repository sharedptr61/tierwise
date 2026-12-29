"""Task lifecycle: recording routes, starting tasks, the completion gate."""
import hashlib
import json
import os
import re
import time

from . import checks as C
from .route import EDIT_VERBS
from .common import (PLUGIN_ROOT, config_path, changed_files, git_root, ensure_layout, ledger, load_config, load_state, locked_state,
                     max_tier, mdir, now_iso, paths_tier, prompt_hash, snapshot, task_active, tier_at_least)

REQUIRED_REVIEWS = {"R0": [], "R1": ["code"], "R2": ["code", "security"], "R3": ["principal", "security"]}
# When Fable wrote the code, an R3 code review goes to Opus (tierwise:reviewer at xhigh), never Fable reviewing itself.
REQUIRED_REVIEWS_FABLE_AUTHOR = {**REQUIRED_REVIEWS, "R3": ["code", "security"]}
# security-guidance passes this value to the API as a model ID with a claude.ai sign-in; an alias is not accepted there.
SG_REVIEW_MODEL = "claude-sonnet-5-6"
REVIEW_AGENT = {"code": "tierwise:reviewer", "security": "tierwise:security-reviewer", "principal": "tierwise:principal"}
REVIEW_EFFORT = {"R1": "medium", "R2": "high", "R3": "xhigh"}

RUNG_ACTION = {
    1: "Retry yourself under the tierwise:debug skill (effort high): read the digest and the log, one hypothesis at a "
       "time.",
    2: "Write a failure dossier (templates/dossier.md, saved under .tierwise/briefs/) and spawn tierwise:debugger "
       "(Opus, xhigh) with it.",
    3: "Spawn tierwise:principal (Fable, xhigh) with the dossier. If the failure shows the plan is wrong, replan with "
       "tierwise:planner instead of climbing.",
    4: "Last attempt: spawn tierwise:principal with effort: max.",
    5: "Leave this check, go on with everything that does not depend on it, and put the diagnosis in the final report.",
}
# Failures that are not a debugging problem: the block message says what to do, and the ladder does not climb.
NO_LADDER_ACTION = {
    "syntax": "Fix the file named in the syntax failure above.",
    "secrets": "Remove the secret, or allowlist it in .claude/tierwise.json under secrets.allow if it is not one.",
}


def sg_installed():
    """Whether the security-guidance plugin is enabled in the user's settings (read-only check)."""
    path = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude")), "settings.json")
    try:
        with open(path) as f:
            enabled = json.load(f).get("enabledPlugins", {})
    except (OSError, ValueError):
        return None
    return any(k.startswith("security-guidance@") and v for k, v in enabled.items())


def sg_env_set(root):
    """Whether the project already sets SECURITY_REVIEW_MODEL for security-guidance (read-only)."""
    for name in ("settings.json", "settings.local.json"):
        try:
            with open(os.path.join(root, ".claude", name)) as f:
                if json.load(f).get("env", {}).get("SECURITY_REVIEW_MODEL") is not None:
                    return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def ensure_config(root):
    """Write .claude/tierwise.json from auto-detection when the project has none. Returns a note, or None.

    Tierwise never changes Claude Code's settings files. When security-guidance is installed and the project
    does not choose a model for its end-of-turn review, the note suggests one for the user to add.
    """
    path = config_path(root)
    if os.path.exists(path):
        return None
    found = C.detect(root)
    cfg = {"confirmed": False, "checks": found}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    listed = ", ".join(f"{k}: `{v}`" for k, v in sorted(found.items())) or "nothing detected"
    # Bedrock takes inference-profile IDs: a plain ID there would switch the review off.
    bedrock = os.environ.get("CLAUDE_CODE_USE_BEDROCK") or os.environ.get("CLAUDE_CODE_USE_MANTLE")
    suggest = sg_installed() and not sg_env_set(root) and not bedrock
    return (f"Tierwise wrote .claude/tierwise.json from auto-detection ({listed}). Name these check commands "
            "in your final report and ask the user there to confirm or correct them; do not stop the work for it. Once "
            "they confirm, set \"confirmed\": true."
            + (f" Also tell the user, once, that security-guidance's end-of-turn review can run on Sonnet if they add "
               f"\"env\": {{\"SECURITY_REVIEW_MODEL\": \"{SG_REVIEW_MODEL}\"}} to .claude/settings.local.json "
               "(\"claude-sonnet-5-5\" if their organization has not enabled Sonnet 5.6: security-guidance does not "
               "replace a pinned model that is unavailable, so no review would run); "
               "Tierwise does not change settings files itself." if suggest else ""))


def new_task_id():
    """t<date>-<time>-<milliseconds>: two tasks started within the same second still get different ids."""
    now = time.time()
    return time.strftime("t%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"


def failure_signature(result):
    """What a failing check said, with numbers (line numbers, timings, counts, addresses) masked: the same
    failure seen again has the same signature, a different failure a different one."""
    text = re.sub(r"0x[0-9a-fA-F]+|\d+(?:\.\d+)?", "#", result.get("digest") or "")
    return hashlib.sha1(text.encode()).hexdigest()[:12]


PROMPT_CHARS = 20_000  # of the user's request, kept in state.json for the reviewers
LATER_PROMPTS, LATER_CHARS = 20, 4_000  # and of what was said around it


def kept(text, size):
    """The text, or its start and a note of how much was left out."""
    text = text or ""
    return text if len(text) <= size else f"{text[:size]}\n[cut here: {len(text) - size:,} more characters in the session]"


def add_prompt(task, prompt):
    """Keep what the user said after the task began: it can change what a reviewer has to check."""
    later = task.setdefault("laterPrompts", [])
    text = kept(prompt, LATER_CHARS)
    if text.strip() and text != (later[-1] if later else kept(task.get("prompt"), LATER_CHARS)):
        later.append(text)
        if len(later) > LATER_PROMPTS:
            task["laterDropped"] = task.get("laterDropped", 0) + len(later) - LATER_PROMPTS
            del later[:-LATER_PROMPTS]


# "Implement it", "yes, go ahead", "option 2": the prompt gets its meaning from what was asked before. Either it is nothing
# but a clear yes ("ok" and "great" may only acknowledge an answer), or a clause of it starts with an instruction about
# "it"; "create X and add it to Y" speaks for itself.
_YES = (r"(?:yes|yep|yeah|ok|okay|sure|great|good|perfect|sounds good|please|go ahead|do so|do (?:it|that|this)|proceed|"
        r"go for it|let'?s go|thanks|thank you|with|the|implementation|option \w+|now|then|and|no plan|don'?t make a plan)")
GO_AHEAD = re.compile(
    r"(?i)^(?=.*\b(?:yes|yep|yeah|sure|go ahead|go for it|let'?s go|do so|do (?:it|that|this)|proceed|option \w+)\b)"
    rf"\W*{_YES}(?:\W+{_YES})*\W*$|"
    r"(?:^|[.,;:!\n]|\bgo ahead and)\s*(?:(?:yes|ok|okay|great|please|then|now|just|can you|could you)[\s,]+)*"
    r"(?:implement|add|build|do|make|change|create|write|fix|apply|use|enable|introduce|support|integrate) "
    r"(?:it|this|that|these|those|them)\b(?=\s*(?:$|[.,;:!?)]|(?:so|and|then|now|please|to|with|as|in|for|using|first|next|the way|like|exactly)\b))")
QUESTION_SECONDS = 3600
# "Did the deploy work?" and "how does the login work?" ask how things are. Every other question may lead to a change.
ASKS_FACTS = re.compile(r"(?i)^\W*(?:did|does(?! it make sense)|was|were|has|had|why(?! not| don'?t))\b")
# These rules only guess; what they miss is still rated by the files it changes, at the edit and at the gate.
ASKS_TO_SEE = re.compile(r"(?i)^\W*(?:who|when|where|how (?:is|are)|explain|describe|show|list|find|summari[sz]e|how does|"
                         r"(?:is|are) (?:the|our|my)|what does|can you see)\b")


def proposed_tier(prompt, r):
    """The tier a question lends to the work it may lead to."""
    text = prompt or ""
    seen = ASKS_TO_SEE.search(text) and not EDIT_VERBS.search(text) and not re.search(r"(?i)\bshould\b", text)
    return "R0" if seen or ASKS_FACTS.search(text) else r["tier"]


def question_before(state, prompt):
    """The question of the last hour that this prompt answers or acts on, if it does."""
    asked = state.get("question")
    fresh = asked and time.time() - asked["at"] <= QUESTION_SECONDS
    return asked if fresh and GO_AHEAD.search((prompt or "")[:2000]) else None


def plan_rule(r, tier, before):
    """needsPlan: at R3 the plan comes first. noPlan: the tier up to which the user said there need not be one."""
    skip = before.get("noPlan")
    if r.get("noPlan"):
        skip = max_tier(skip, tier)
    elif r.get("wantsPlan"):
        skip = None
    return {"needsPlan": bool(r["plan"] or before.get("needsPlan")), "noPlan": skip}


def mark_turn(root, command):
    """Before a shell command that may write, when no task is open: remember the tree and what the command names."""
    state = load_state(root)
    if task_active(state) and state["task"].get("phase") != "verified":
        return
    ensure_layout(root)  # keeps .tierwise/ out of git before the command itself may commit
    fresh = None if state.get("turn") else snapshot(root)
    command = C.mask_secrets(command, load_config(root))
    with locked_state(root) as s:
        turn = s.setdefault("turn", {"base": fresh[0], "untracked": fresh[1], "names": []} if fresh else state["turn"])
        turn["names"] = sorted({*turn["names"], *re.findall(r"[\w.@+-]+", command)})


def shell_changes(root, turn):
    """The files the session's commands changed: changed since mark_turn, and named by one of the commands.

    A pull, a commit, or a file the user saves meanwhile is not the session's change.
    shortcut: misses files a script writes without the command naming them, revisit if that proves common."""
    return [f for f in changed_files(root, turn["base"], turn["untracked"])
            if os.path.basename(f) in turn["names"] and f not in turn["untracked"]]


def unseen_edits(root, state):
    """Whether the task on record has edits that no gate has passed."""
    t = state["task"] if task_active(state) else {}
    files = changed_files(root, t.get("base"), t.get("untracked", [])) if t else []
    if files and t.get("phase") == "verified":  # an edit was asked for, and was not declined
        return bool(t.get("edited")) and last_change_time(root, files, t.get("gone")) > state.get("verification", {}).get("changedAt", 0)
    return bool(files)


def open_task_for_edit(root, files, turn=None):
    """The session edits a file and no task is open: open one, so the checks and reviews run however it was agreed.

    A finished task goes on for its own risk; an edit of higher risk opens a new one. `turn` is the tree before
    the edits, when a shell command made them and they are seen only at the end. Returns a note for the session."""
    now = load_state(root)
    last = now.get("question") or {}
    if last and time.time() - last["at"] > QUESTION_SECONDS:
        last = {}
    cfg = load_config(root)
    by_path = paths_tier(files, cfg) or "R1"
    # A note or a test is not held; the question then waits for the first edit of the code.
    risky = last.get("tier") == "R3" and by_path != "R0"
    tier = "R3" if risky else by_path

    def covered(s):
        t = s["task"] if task_active(s) else {}
        if t.get("phase") == "verified":
            return not risky and tier_at_least(t.get("tier"), tier)
        return t and not (risky and t.get("byEdit") and t.get("tier") == "R0")  # its tests were written first

    if covered(now):
        if now["task"].get("phase") == "verified" and not now["task"].get("edited"):
            with locked_state(root) as s:
                s["task"]["edited"] = True  # until the gate passes again
        return None
    ensure_layout(root)
    note = ensure_config(root)
    marked = turn or now.get("turn")  # commands of this turn may have changed files already
    fresh = (marked["base"], marked["untracked"]) if marked else snapshot(root)
    with locked_state(root) as s:
        if covered(s):
            return note
        t = s["task"] if task_active(s) else {}
        # Edits that no gate has seen yet belong to the new task, or nobody would review them.
        unseen = unseen_edits(root, s)
        base, untracked = (t.get("base"), t.get("untracked", [])) if unseen else fresh
        said = [*t.get("earlierPrompts", []), t.get("prompt"), *t.get("laterPrompts", [])] if unseen else []
        talk = last.get("talk", [])
        asked = [last.get("prompt")] if last.get("prompt") not in talk else []  # older than the talk kept with it
        said = [p for p in dict.fromkeys([*said, *asked, *talk]) if p] or [""]
        if risky:
            s.pop("question", None)  # answered
        s["task"] = {"id": new_task_id(), "class": "local-fix", "tier": max_tier(tier, t.get("tier")) if unseen else tier,
                     "phase": "route", "base": base, "untracked": untracked, "started": now_iso(), "prompt": said[-1],
                     "plan": None, "needsPlan": risky, "noPlan": "R3" if turn else last.get("noPlan"), "byEdit": True,
                     "authorModel": t.get("authorModel") if unseen else None, "counters": {}, "attempts": {},
                     "earlierPrompts": said[:-1][-LATER_PROMPTS:], "earlierDropped": max(0, len(said) - 1 - LATER_PROMPTS),
                     "rung": 0, "gateBlocks": 0, "reviews": {}}
        s["inflight"] = {}
        ledger(root, f"task {s['task']['id']} started: local-fix · {s['task']['tier']} · by an edit, no request had opened one")
    return note


def record_route(root, r, prompt, by):
    """Write the route to state.json; start a task when the prompt changes code. Returns extra notes."""
    notes = []
    ensure_layout(root)
    asked = question_before(load_state(root), prompt)
    if r.get("startsTask"):
        note = ensure_config(root)
        if note:
            notes.append(note)
    cfg = load_config(root)
    said = C.mask_secrets(prompt, cfg)  # what is written to disk
    with locked_state(root) as s:
        if task_active(s) and "needsPlan" not in s["task"]:  # opened by Tierwise 1.1.1, which kept this on the card
            s["task"]["needsPlan"] = bool((s.get("card") or {}).get("plan"))
        s["card"] = {k: r[k] for k in ("class", "tier", "plan", "residentEffort", "plannerEffort", "source")}
        s["cardHash"], s["cardBy"], s["cardAt"] = prompt_hash(prompt), by, time.time()
        s["effortOverride"] = r.get("effortOverride")
        last = s.pop("question", None)
        turn = s.get("turn")  # left by an interrupted turn: its changes belong to the next task
        rated = max_tier(r["tier"], asked["tier"] if asked else None)
        if r.get("startsTask"):
            t = s.get("task") or {}
            untouched = task_active(s) and t.get("phase") == "route" and not changed_files(
                root, t.get("base"), t.get("untracked", []))
            if untouched:
                ledger(root, f"task {t['id']} replaced: nothing had changed when a new task was routed")
            if not task_active(s) or untouched or t.get("phase") in ("verified", "blocked"):
                # The gate gave up on a blocked task: its changes are still unreviewed, so the next task takes them over.
                gave_up = t.get("phase") in ("verified", "blocked") and unseen_edits(root, s)
                # Nothing was changed for an untouched request, so this prompt may add to it, or replace it.
                from_before = t if (untouched and (t.get("needsPlan") or not t.get("byEdit"))) or gave_up else {}
                if not from_before and asked:
                    from_before = {"prompt": asked["prompt"], "noPlan": asked.get("noPlan")}
                base, untracked = (t.get("base"), t.get("untracked", [])) if gave_up else (
                    turn["base"], turn["untracked"]) if turn and shell_changes(root, turn) else snapshot(root)
                s.pop("turn", None)
                earlier = [*from_before.get("earlierPrompts", []), from_before.get("prompt") or "",
                           *from_before.get("laterPrompts", [])]
                earlier = [p for p in earlier if p]
                dropped = max(0, len(earlier) - LATER_PROMPTS)  # never the first: it is usually the request itself
                if dropped:
                    earlier = earlier[:1] + earlier[dropped + 1:]
                dropped += from_before.get("earlierDropped", 0) + from_before.get("laterDropped", 0)
                # "Implement it" after a talk about a login is still a login: the risk stays until that task is done.
                tier = max_tier(from_before.get("tier"), rated)
                if tier != r["tier"]:
                    if tier == "R3" and not r.get("effortOverride"):
                        s["card"]["plannerEffort"] = cfg["planner"].get("effortR3", "max")
                    notes.append(f"[tierwise] This task stays {tier}, as rated from what was asked before: follow the "
                                 f"{tier} rules for plan and reviews. If the new request has nothing to do with it, tell "
                                 "the user, who can ask you to end the old task with `state close`.")
                s["task"] = {"id": new_task_id(), "class": r["class"], "tier": tier,
                             "phase": "route", "base": base, "untracked": untracked, "started": now_iso(),
                             "prompt": kept(said, PROMPT_CHARS), "plan": t.get("plan") if gave_up and t["phase"] == "blocked" else None,
                             **plan_rule(r, tier, from_before), "authorModel": t.get("authorModel") if gave_up else None,
                             "counters": {}, "attempts": {},
                             "earlierPrompts": earlier, "earlierDropped": dropped,
                             "rung": 0, "gateBlocks": 0, "reviews": {}}
                s["inflight"] = {}
                ledger(root, f"task {s['task']['id']} started: {r['class']} · {tier} · by {by} "
                             f"({r['source']}) · \"{said[:80]}\"")
            else:
                t["tier"] = max_tier(t["tier"], rated)  # the prompt can raise the tier, never lower it
                t.update(plan_rule(r, t["tier"], t))
                add_prompt(t, said)
                ledger(root, f"task {t['id']} continues: prompt routed {r['class']} · {r['tier']}")
        elif task_active(s):
            t = s["task"]
            if asked and asked["tier"] == "R3" and t.get("tier") != "R3" \
                    and t.get("phase") != "verified":  # "yes" to "should we add a login?"
                t["tier"], t["needsPlan"], last = "R3", True, None  # answered
                notes.append("[tierwise] This task is now R3, as rated from the question just agreed to: follow the R3 rules "
                             "for plan and reviews.")
            t.update(plan_rule(r, t.get("tier"), t))
            add_prompt(s["task"], said)
        if not r.get("startsTask"):
            # The riskiest question of the last hour counts: more talk about it does not make the work safer.
            tier = proposed_tier(prompt, r)
            keep = last and time.time() - last["at"] <= QUESTION_SECONDS and tier != "R3" and last["tier"] == "R3"
            talk = ((last or {}).get("talk") or [])[-4:] + [kept(said, LATER_CHARS)]
            s["question"] = {**last, "talk": talk} if keep else {
                "talk": talk, "tier": tier, "prompt": kept(said, LATER_CHARS), "at": time.time()}
            if r.get("noPlan"):
                s["question"]["noPlan"] = "R3"
    return notes


# ---------------------------------------------------------------- agents that were stopped

LIMIT_TEXT = re.compile(r"(?i)fable (?:[\d.]+ )?limit|usage credits|weekly limit|rate.?limit|limit reached|hit your .{0,20}limit|"
                        r"credit balance")


def failure(text, error=None):
    """Why Claude Code ended an agent, from its error message: {"kind", "text"}. The text is one clean line."""
    text = text or ""

    def clean(s, size):
        return "".join(c if c.isprintable() else " " for c in s)[:size].strip()

    if "safeguards flagged" in text:
        model = re.search(r"([\w. ]{1,40})'s safeguards flagged", text)
        category = re.search(r"Details:\s*`?\[([\w-]{1,60})\]", text)
        request = re.search(r"\breq_\w{1,60}", text)
        facts = [clean(model.group(1), 40)] if model else []
        facts += [f"category: {category.group(1).replace('_', ' ')}"] if category else []
        facts += [f"request {request.group(0)}"] if request else []
        return {"kind": "safeguards", "text": "stopped by Claude's safeguards" + (f" ({', '.join(facts)})" if facts else "")}
    first = clean(text.strip().split("\n")[0], 200) or clean(str(error or "no details given"), 60)
    if LIMIT_TEXT.search(text) or error in ("rate_limit", "billing_error"):
        return {"kind": "limit", "text": f"stopped by a usage limit ({first})"}
    return {"kind": "error", "text": f"stopped by an API error ({first})"}


def runnable(note):
    """Whether starting this reviewer again can help: not after two tries that did not count, or three at a limit.

    A session that reaches the gate can work, so the limit that ended the reviewer has most likely been reset."""
    return not note or note.get("times", 1) < (3 if note.get("kind") == "limit" else 2)


def advice(note):
    """What an agent's stop means, and what to do about it."""
    times = note.get("times", 1)
    if not note.get("kind"):
        return ("Decide whether to try again or to review the change yourself." if times > 1 else "Continue that reviewer with SendMessage and ask it to finish. STATUS says whether the "
                "review itself is finished; anything it cannot verify belongs under RISKS.")
    if note["kind"] == "safeguards":
        # The way to record a review by hand goes to the user only (times > 1 never blocks), not to the session.
        return ("It was stopped by Anthropic's safety system, not by Tierwise, and this is not a finding about your code. " +
                (f"It has been stopped {times} times on this change, so another try is unlikely to help. You can report it "
                 "with /feedback, giving the request ID, or review the change yourself and then ask Claude to record that "
                 "with `state record-review {kind}`." if times > 1 else
                 "This can happen with safe, normal work: run it once more. If it is stopped again, tell the user."))
    if note["kind"] == "limit":
        return "Start it again now. Do not wait, ask the user, or comment on usage."
    return "Run it again; if the error repeats, check the connection and https://status.claude.com."


def ended(note):
    """How a reviewer ended, without the usage limit: that is no news for the session, which would pass it on."""
    return "it did not finish" if note.get("kind") == "limit" else note["text"]


def review_gap(task, kind, changed_at, for_user=False):
    """Why the review of this kind does not count. The user is not told about usage limits: Claude Code shows them."""
    note = (task.get("reviewNotes") or {}).get(kind)
    agent = REVIEW_AGENT[kind]
    if for_user and note and note.get("kind") == "limit":
        return f"{agent}: it did not finish; .tierwise/ledger.md says why. Ask Claude to run it when you want it."
    if note and note.get("at", 0) >= changed_at:
        return f"{agent}: {ended(note)}. {advice(note).replace('{kind}', kind)}".strip()
    if (task.get("reviews") or {}).get(kind):
        return f"{agent}: the code changed after its review."
    return f"{agent}: it has not run on this change."


# ---------------------------------------------------------------- the gate

def _news(root, key, value):
    """Whether the user has not been told this yet: the same notice at every stop is noise."""
    with locked_state(root) as s:
        told = s.setdefault("told", {})
        new, told[key] = told.get(key) != value, value
    return new


def last_change_time(root, files, gone=None):
    """When these files last changed. `gone`: deleted files and the time the gate first saw them missing."""
    gone = gone or {}

    def changed(path):
        while not os.path.lexists(path):  # deleted: its nearest folder that is left changed at that moment
            path = os.path.dirname(path)
        return os.lstat(path).st_mtime

    return max((gone.get(f) if f in gone and not os.path.lexists(os.path.join(root, f)) else
                changed(os.path.join(root, f)) for f in files), default=time.time())


def main_model(transcript_path):
    """The model of the main session's latest response, read from the end of its transcript; None if unknown."""
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 2_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        model = (row.get("message") or {}).get("model") if row.get("type") == "assistant" else None
        if model and model != "<synthetic>":
            return model
    return None


def missing_reviews(task, changed_at):
    done = task.get("reviews", {})
    fable_author = "fable" in (task.get("authorModel") or "")
    need = []
    for kind in (REQUIRED_REVIEWS_FABLE_AUTHOR if fable_author else REQUIRED_REVIEWS).get(task.get("tier", "R1"), []):
        ts = done.get(kind)
        if kind == "code" and not fable_author and done.get("principal", 0) >= changed_at:
            continue
        if not ts or ts < changed_at:
            need.append(kind)
    return need


def gate(root, inp):
    """The Stop hook: run the selected checks; block while they fail or required reviews are missing."""
    state = load_state(root)
    turn = state.get("turn")
    if turn and git_root(inp.get("cwd") or root) == root:
        in_shell = shell_changes(root, turn)
        if in_shell:
            open_task_for_edit(root, in_shell, turn)
    if turn:
        with locked_state(root) as s:
            s.pop("turn", None)
        state = load_state(root)
    if not task_active(state):
        return None
    task = state["task"]
    running = [t for t in (inp.get("background_tasks") or [])
               if t.get("status") == "running" and str(t.get("agent_type", "")).startswith("tierwise:")]
    if running:
        ledger(root, f"gate deferred: {len(running)} tierwise agent(s) still running")
        return None
    work = git_root(inp.get("cwd") or root) or root  # the session may work in its own worktree
    files = changed_files(work, task.get("base"), task.get("untracked", []))
    if not files:
        return None
    missing = [f for f in files if not os.path.lexists(os.path.join(work, f))]
    if missing or task.get("gone"):
        # A deleted file has no time of its own, and its folder changes with every file a check writes there.
        gone = {f: (task.get("gone") or {}).get(f) or last_change_time(work, [f]) for f in missing}
        with locked_state(root) as s:
            s["task"]["gone"] = task["gone"] = gone
    changed_at = last_change_time(work, files, task.get("gone"))
    if task.get("phase") == "verified" and not task.get("edited") and changed_at <= state.get("verification", {}).get("changedAt", 0):
        return None  # nothing changed since the last pass
    cfg = load_config(root)
    # A change to files of the highest risk gets that tier's reviews, however harmless the request sounded.
    by_files = paths_tier(files, cfg)
    if task.get("byEdit") and by_files != "R3" and not tier_at_least(task["tier"], by_files or "R0"):
        task["tier"] = by_files  # opened for its first file, but others followed
        with locked_state(root) as s:
            s["task"]["tier"] = by_files
    if task["tier"] != "R3" and by_files == "R3":
        ledger(root, f"task {task['id']}: tier {task['tier']} -> R3, because of the files it changed")
        with locked_state(root) as s:
            s["task"].update(tier="R3", noPlan="R3")  # the code exists: a plan first would only bar its fixes
        task["tier"] = "R3"
    selected = C.select(cfg, files, task["tier"], task["class"], C.plan_checks(root, task.get("plan")))
    results, logdir = C.run_selected(work, selected, task.get("base"), files,
                                     timeout=cfg["caps"].get("checkTimeoutSeconds", 300), log_root=root)
    failed = [r["id"] for r in results if r["status"] == "fail"]  # "skipped" is neither a pass nor a failure
    laddered = [c for c in failed if c not in NO_LADDER_ACTION]
    missing_tools = [r["id"] for r in results if r["status"] == "missing"]
    text = C.summary(results)
    cap = cfg["caps"].get("gateBlocksPerTask", 8)

    author = main_model(inp.get("transcript_path"))
    with locked_state(root) as s:
        t = s["task"]
        if author and "fable" in author:
            t["authorModel"] = author  # once Fable has written code in this task, the rule holds for the task
        elif author and not t.get("authorModel"):
            t["authorModel"] = author
        s["verification"] = {"status": "fail" if failed else "pass", "at": now_iso(), "failed": failed,
                             "missing": missing_tools, "logs": os.path.relpath(logdir, root), "files": len(files),
                             "changedAt": changed_at}
        # A new attempt is a stop after the code changed. A stop with nothing changed since the last block
        # (the session is asking the user something, or giving up) is let through with a message, not looped.
        new_attempt = changed_at != t.get("lastBlockChangedAt")
        escalated = None
        if laddered and new_attempt:
            old_rung = t["rung"]
            seen = t.setdefault("signatures", {})
            for cid in laddered:
                # The ladder climbs on a failure seen before. A failure never seen for this check is progress
                # (the last one is fixed, a new one surfaced): it restarts at one attempt instead of escalating.
                sig = failure_signature(next(r for r in results if r["id"] == cid))
                if sig in seen.get(cid, []):
                    t["attempts"][cid] = t["attempts"].get(cid, 0) + 1
                else:
                    t["attempts"][cid] = 1
                    seen[cid] = (seen.get(cid, []) + [sig])[-20:]
            t["rung"] = min(5, max(t["attempts"][c] for c in laddered))
            if t["rung"] > old_rung:
                escalated = (old_rung, t["rung"])
        elif not failed:
            t["attempts"], t["rung"], t["signatures"] = {}, 0, {}
        s["effortFloor"] = "high" if laddered and t["rung"] >= 1 else None
        notes = {k: n for k, n in (t.get("reviewNotes") or {}).items() if n.get("at", 0) >= changed_at}
        for n in notes.values():  # only tries on the code as it is now
            n["tries"] = [x for x in n.get("tries", []) if x >= changed_at] or [n["at"]]
            n["times"] = len(n["tries"])
        if t.get("reviewNotes"):
            t["reviewNotes"] = notes  # what happened to a review of older code no longer matters
        still_open = missing_reviews(t, changed_at)
        need = [] if failed else still_open
        # A reviewer that ran since the last block without a review that counts is asked for once more.
        ask = [k for k in need if runnable(notes.get(k))]
        retry = any(k in notes and notes[k]["at"] > t.get("lastBlockAt", 0) for k in ask)
        capped = t["gateBlocks"] >= cap or (laddered and t["rung"] >= 5)
        if (failed or ask) and (new_attempt or retry) and not capped:
            t["gateBlocks"] += 1
            t["lastBlockAt"] = time.time()
            t["lastBlockChangedAt"] = changed_at
            t["phase"], outcome = ("verify" if failed else "review"), "block"
        elif failed or need:
            t["phase"], outcome = ("blocked" if capped else "verify" if failed else "review"), "release"
        else:
            t["phase"], t["gateBlocks"], outcome = "verified", 0, "pass"
            t.pop("edited", None)
        rung, tier, phase = t["rung"], t["tier"], t["phase"]
        task_id = t["id"]
        fable_author = "fable" in (t.get("authorModel") or "")
        gaps = [review_gap(t, k, changed_at, for_user=True) for k in need]
        noted = [review_gap(t, k, changed_at) for k in ask if k in notes]
        stuck = [f"{REVIEW_AGENT[k]}: {ended(notes[k])}. Do not start it again; say so in your report." for k in need if k not in ask]

    if escalated:
        ledger(root, f"ladder: task {task_id} rung {escalated[0]} -> {escalated[1]} on {', '.join(laddered)}: "
                     f"{RUNG_ACTION[escalated[1]].split('. ')[0].rstrip('.')}.")
    ledger(root, f"gate: {'FAIL ' + ', '.join(failed) if failed else 'checks pass'}"
                 f"{' · missing tools ' + ', '.join(missing_tools) if missing_tools else ''}"
                 f"{' · reviews needed ' + ', '.join(need) if need else ''} · phase {phase}")
    if outcome == "block" and failed:
        todo = [f"{NO_LADDER_ACTION[c]}" for c in failed if c in NO_LADDER_ACTION]
        if laddered:
            todo.append(f"Ladder rung {rung}: {RUNG_ACTION[rung]}")
        return {"decision": "block", "reason": f"tierwise gate: required checks fail.\n{text}\n\n" + "\n".join(todo)}
    if outcome == "block":
        how = "; ".join(f"{REVIEW_AGENT[k]} at {REVIEW_EFFORT.get(tier, 'high') if k != 'principal' else 'xhigh'}"
                        for k in ask)
        return {"decision": "block", "reason": (
            f"tierwise gate: checks pass ({', '.join(r['id'] for r in results if r['status'] == 'pass')}). "
            f"{tier} needs these reviews of the current diff before completion: {how}"
            f"{' (Fable wrote this code, so Opus reviews it, not the principal)' if fable_author and tier == 'R3' else ''}"
            ". Build the package with "
            f"`python3 {PLUGIN_ROOT}/bin/review-package` and give each reviewer only its path, "
            f"{'all in one message, ' if len(ask) > 1 else ''}in the foreground (run_in_background: false). "
            "You need no further skill for this. "
            "Confirm each finding against the code before fixing; then the checks run again."
            + "".join(f"\nThe last try did not count. {g}" for g in noted)
            + "".join(f"\n{g}" for g in stuck))}
    if outcome == "release":
        why = f"checks still fail ({', '.join(failed)})." if failed else "a required review is missing.\n" + "\n".join(gaps)
        tail = (" The debugging ladder or the gate cap is exhausted; the diagnosis is in .tierwise/ledger.md."
                if phase == "blocked" else " Tierwise does not ask Claude to try again; the task is not verified."
                if not failed and not ask else " Nothing changed since the last block, so tierwise is not blocking "
                "again; the task is not verified.")
        if failed and still_open:
            why += f" Reviews still open: {', '.join(REVIEW_AGENT[k] for k in still_open)}."
        said = f"tierwise: {why}{'' if failed else chr(10)}{tail if failed else tail.strip()}" + (f"\n{text}" if failed else "")
        return {"systemMessage": said} if _news(root, "release", [task_id, changed_at, failed, gaps]) else None
    msg = f"tierwise: checks pass ({', '.join(r['id'] for r in results if r['status'] == 'pass')})."
    known = load_state(root).get("told", {}).get("missing", [])
    if set(missing_tools) - set(known):  # each is named once; the ledger and the doctor always name them
        _news(root, "missing", sorted({*known, *missing_tools}))
        msg += f" Not run, no tool configured: {', '.join(missing_tools)}."
    if tier == "R3":
        msg += " R3 change: please review and sign off before merging or running anything irreversible."
    return {"systemMessage": msg}
