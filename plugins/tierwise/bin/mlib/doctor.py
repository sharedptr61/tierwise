"""What /tierwise:doctor looks at. It reads, and reports; it changes no file and installs nothing.

examine() returns rows {"level", "area", "text", "fix"}; level is ok, info, warn (works, with less) or fail (a problem).
Two parts run only when asked: the project's own check commands, and one tiny request per model.
"""
import concurrent.futures
import json
import os
import re
import shlex
import shutil
import sys

from . import checks as C
from .common import (PLUGIN_ROOT, config_path, default_config, git_names, load_config, load_state, mdir, run, task_active,
                     week_key)
from .flow import REVIEW_AGENT

CLAUDE_MIN, CLAUDE_FULL = (2, 1, 299), (2, 1, 354)
MODELS = {  # alias: the agents that need it
    "fable": "planner, principal", "opus": "main session, reviewer, security-reviewer, debugger",
    "sonnet": "builder, analyst", "haiku": "scout, unclear prompts"}
SCANNERS = {"sast": "code", "sca": "manifest", "iac": "iac"}  # check: the kind of file that calls for it
EXTRA_KEYS = {"syntax", "secrets"}  # allowed in tierwise.json beside the template's own keys


def _clean(text, size=300):
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())[:size]


def row(level, area, text, fix=None):
    return {"level": level, "area": area, "text": _clean(text), **({"fix": _clean(fix)} if fix else {})}


def _json(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


# ---------------------------------------------------------------- versions, hooks

def _dotted(v):
    return ".".join(map(str, v))


def versions():
    rows = []
    mine = _json(os.path.join(PLUGIN_ROOT, ".claude-plugin", "plugin.json")).get("version", "unknown")
    plugins = _json(os.path.join(_config_dir(), "plugins", "installed_plugins.json")).get("plugins")
    found = [e.get("version") for k, es in (plugins.items() if isinstance(plugins, dict) else [])
             if k.startswith("tierwise@") and isinstance(es, list) for e in es if isinstance(e, dict)]
    def parts(v):
        return tuple(map(int, re.findall(r"\d+", str(v))))

    if found and parts(mine) > max(map(parts, found)):
        rows.append(row("info", "Versions", f"Tierwise {mine}, newer than the installed {found[0]}: a copy under development"))
    elif found and mine not in found:
        rows.append(row("warn", "Versions", f"this session runs Tierwise {mine}, but {found[0]} is installed",
                        "Restart Claude Code, or run /reload-plugins."))
    else:
        rows.append(row("ok", "Versions", f"Tierwise {mine}"))
    code, out, _ = run(["claude", "--version"], timeout=20)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if code != 0 or not m:
        rows.append(row("warn", "Versions", "the claude command was not found, so its version is unknown"))
    else:
        have = tuple(map(int, m.groups()))
        if have < CLAUDE_MIN:
            rows.append(row("fail", "Versions", f"Claude Code {_dotted(have)} is too old: Tierwise needs {_dotted(CLAUDE_MIN)}",
                            "Run `claude update`."))
        elif have < CLAUDE_FULL:
            rows.append(row("warn", "Versions", f"Claude Code {_dotted(have)}: Opus 5.6 and Sonnet 5.6 need "
                                                f"{_dotted(CLAUDE_FULL)}", "Run `claude update`."))
        else:
            rows.append(row("ok", "Versions", f"Claude Code {_dotted(have)}"))
    rows.append(row("ok", "Versions", f"Python {sys.version.split()[0]}"))
    if not shutil.which("node"):
        rows.append(row("warn", "Versions", "node was not found, so changed JavaScript is not checked for syntax errors"))
    return rows


def missing_scripts(plugin):
    """Scripts the hooks call that are not there, or the hooks file itself."""
    try:
        with open(os.path.join(plugin, "hooks", "hooks.json")) as f:
            names = set(re.findall(r"/bin/([\w-]+)", f.read()))
    except OSError:
        return ["hooks/hooks.json"]
    return sorted(f"bin/{n}" for n in names if not os.path.isfile(os.path.join(plugin, "bin", n)))


def hooks(root, state):
    gone = missing_scripts(PLUGIN_ROOT)
    rows = [row("fail", "Hooks", f"scripts are missing from the plugin: {', '.join(gone)}", "Install Tierwise again.")
            if gone else row("ok", "Hooks", "all hook scripts are in place")]
    places = [os.path.join(_config_dir(), "settings.json")]
    places += [os.path.join(root, ".claude", n) for n in ("settings.json", "settings.local.json")] if root else []
    for path in places:
        if _json(path).get("disableAllHooks") is True:
            rows.append(row("fail", "Hooks", f"disableAllHooks is on in {path}: no routing, no guard, no finish gate",
                            "Remove that line."))
    by = state.get("cardBy")
    if by == "mod":
        rows.append(row("ok", "Hooks", "the mod routed the last prompt"))
    elif by:
        rows.append(row("warn", "Hooks", "the mod did not route the last prompt, so this project has no effort control per "
                        "prompt, no savings figures and no task budget", "Restart Claude Code and allow Tierwise's mod when asked."))
    elif root:
        rows.append(row("info", "Hooks", "no prompt has been routed in this project yet"))
    return rows


# ---------------------------------------------------------------- configuration

def configuration(root, cfg):
    path, area = config_path(root), "Configuration"
    if cfg.get("_error"):
        return [row("fail", area, f"{cfg['_error']}; the defaults are used", "Correct the file.")]
    rows, base = [], default_config()
    if not os.path.exists(path):
        rows.append(row("info", area, "no .claude/tierwise.json yet: it is written at the first code task"))
    own = _json(path)
    for key in sorted(set(own) - set(base) - EXTRA_KEYS):
        rows.append(row("warn", area, f"unknown key {key} has no effect"))
    checks = own.get("checks") if isinstance(own.get("checks"), dict) else {}
    for key, cmd in sorted(checks.items()):
        if key not in base["checks"] and key != "integration":
            rows.append(row("warn", area, f"checks.{key} is no standard check: it runs only when a plan names it"))
        if cmd is not None and not isinstance(cmd, str):
            rows.append(row("fail", area, f"checks.{key} must be a command in quotes, or null"))
    caps = own.get("caps") if isinstance(own.get("caps"), dict) else {}
    for key, value in sorted(caps.items()):
        if key not in base["caps"]:
            rows.append(row("warn", area, f"unknown key caps.{key} has no effect"))
        elif isinstance(value, bool) or not isinstance(value, (int, float)) and not (value is None and key in (
                "taskBudgetUsd", "fableWeeklyOutputTokensWarn", "replansPerTask", "principalCallsPerTask")):
            rows.append(row("fail", area, f"caps.{key} must be a number"))
    for problem in C._secret_rules(cfg)[1] + C._secret_allow(cfg)[2]:
        rows.append(row("fail", area, problem))
    if own and own.get("confirmed") is not True:
        rows.append(row("warn", area, "the detected commands are not confirmed",
                        'Check them in .claude/tierwise.json, then set "confirmed": true.'))
    state = mdir(root, "state.json")
    if os.path.exists(state):
        try:
            with open(state) as f:
                json.load(f)
        except (OSError, ValueError) as e:
            rows.append(row("fail", area, f".tierwise/state.json cannot be read ({e}), so no task is checked at the end",
                            "Move the file away; Tierwise starts a new one."))
    if os.path.isdir(mdir(root)) and not os.access(mdir(root), os.W_OK):
        rows.append(row("fail", area, ".tierwise/ is not writable, so nothing can be recorded"))
    return rows or [row("ok", area, ".claude/tierwise.json is valid")]


# ---------------------------------------------------------------- the project's commands

_WORDS = set("if then else elif fi for while until do done case esac in { } ! time function select".split())
_BUILTINS = set(". : [ [[ cd command echo eval exec exit export false printf pwd read return set shift source test trap true "
                "type ulimit umask unset wait".split())


# A virtual environment, a changed PATH, a function, a loop variable, arithmetic: what starts is known only by running it.
_OWN_SETUP = re.compile(r"(?:^|[;&|(\n]|\b(?:then|do|else)\b)\s*(?:source|\.|for|case|select|function|alias|eval)\s|\b(?:PYTHON)?PATH=|\(\(|\w\s*\(\)")

# Run in the project, but with nothing imported from it: neither its own types.py nor what an import hook asks for.
_LOOK = ("import sys, os; here = os.getcwd(); "
         "sys.path = [p for p in sys.path if p and os.path.abspath(p) != here]; "
         "import importlib.util, importlib.machinery as m; name = sys.argv[1].split('.')[0]; "
         "sys.exit(not (m.PathFinder.find_spec(name, [here, *filter(None, sys.argv[2].split(os.pathsep))]) or "
         "importlib.util.find_spec(name)))")


def unresolved(cmd, root):
    """Programs a shell command starts that are not there; a shell error as text. Anything uncertain is let through."""
    code, _, err = run(["bash", "-n", "-c", cmd], timeout=10)
    if code != 0:
        return [f"not valid shell: {err.strip().splitlines()[-1] if err.strip() else 'syntax error'}"]
    if _OWN_SETUP.search(cmd):
        return []
    lexer = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    gone, start, moved = [], True, False
    try:
        words = list(lexer)
    except ValueError:
        return []
    for i, word in enumerate(words):
        if re.fullmatch(r"[();<>|&]+", word):
            start = "<" not in word and ">" not in word
            continue
        if not start or word in _WORDS or re.match(r"\w+=", word):
            continue
        start = False
        moved = moved or word == "cd"
        if word in _BUILTINS or re.search(r"[$`*?~]", word):
            continue
        if "/" in word:
            if not moved and not os.path.exists(os.path.join(root, word)):
                gone.append(word)
        elif not shutil.which(word):
            gone.append(word)
        elif re.fullmatch(r"python[\d.]*", word) and words[i + 1:i + 2] == ["-m"] and i + 2 < len(words) and not moved:
            # PYTHONPATH is searched too, but not set: it may name the project, whose os.py would run as Python starts.
            if run(["env", "-u", "PYTHONPATH", word, "-c", _LOOK, words[i + 2], os.environ.get("PYTHONPATH", "")], cwd=root, timeout=20)[0] == 1:
                gone.append(f"Python module {words[i + 2]}")
    return gone


def commands(root, cfg, execute):
    rows, runnable, area = [], [], "Checks"
    kinds = C.file_kinds(git_names(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"))
    found = C.detect(root)
    for cid, cmd in (cfg.get("checks") or {}).items():
        if cid in C.BUILTIN_CMDS:
            continue
        where = "Scanners" if cid in SCANNERS else area
        if isinstance(cmd, str) and cmd.strip():
            gone = unresolved(cmd, root)
            if gone:
                rows.append(row("fail", where, f"{cid}: `{cmd}` cannot run: {', '.join(gone)}",
                                "Install it, or correct the command in .claude/tierwise.json."))
            else:
                runnable.append((cid, cmd, where))
        elif cmd is None and cid == "unit" and "code" in kinds:
            rows.append(row("warn", area, "unit: no command is set, so nothing runs your tests at the end of a task",
                            f"Set checks.unit in .claude/tierwise.json{', for example ' + found['unit'] if 'unit' in found else ''}."))
        elif cmd is None and SCANNERS.get(cid) in kinds:
            rows.append(row("warn", "Scanners", f"{cid}: no scanner is set, so this check is reported as not run",
                            f"Set checks.{cid} to `{found[cid]}`." if cid in found else f"Use {C.TOOLS_TO_SUGGEST[cid]}."))
    timeout = (cfg.get("caps") or {}).get("checkTimeoutSeconds", 300)
    timeout = timeout if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) else 300
    for cid, cmd, where in runnable:
        if not execute:
            rows.append(row("ok", where, f"{cid}: `{cmd}` can start (not run)"))
            continue
        if cfg.get("confirmed") is not True:
            rows.append(row("warn", where, f"{cid}: `{cmd}` was not run: nobody has confirmed the commands yet",
                            'Read them in .claude/tierwise.json, then set "confirmed": true.'))
            continue
        code, out, err = run(["bash", "-c", cmd], cwd=root, timeout=timeout)
        last = ([x for x in (out + "\n" + err).splitlines() if x.strip()] or [""])[-1]
        rows.append(row("ok", where, f"{cid}: `{cmd}` passes") if code == 0 else
                    row("fail", where, f"{cid}: `{cmd}` fails (exit {code}): {last}"))
    return rows


# ---------------------------------------------------------------- models

def ask(alias):
    """One request to a model, with no tools, settings or saved session: (answer as a dict, error text or None)."""
    code, out, err = run(["claude", "-p", "Reply with the single word ok.", "--model", alias, "--output-format", "json",
                          "--system-prompt", "Answer briefly.", "--tools", "", "--setting-sources", "",
                          "--strict-mcp-config", "--no-session-persistence"], timeout=90)
    try:
        answer = json.loads(out)
        if not isinstance(answer, dict):
            raise ValueError
    except ValueError:
        return {}, (out.strip() or err.strip() or f"no answer (exit {code})").splitlines()[-1]
    return answer, str(answer.get("result") or f"exit {code}") if answer.get("is_error") or code else None


def models(state, live):
    area, rows = "Models", []
    if (state.get("fable") or {}).get("exhausted") == week_key():
        rows.append(row("warn", area, "a Fable limit was reached this week: planner and principal run on Opus until next week"))
    if not live:
        return rows + [row("info", area, "access was not tested; `doctor --models` sends each model one tiny request")]
    total = 0.0
    with concurrent.futures.ThreadPoolExecutor(len(MODELS)) as pool:
        answers = list(pool.map(ask, MODELS))
    for (alias, agents), (answer, error) in zip(MODELS.items(), answers):
        cost = answer.get("total_cost_usd")
        total += cost if isinstance(cost, (int, float)) else 0
        served = list(answer.get("modelUsage") or {})
        if error and alias == "fable":
            rows.append(row("warn", area, f"fable: not available ({_clean(error, 160)}). It is used by {agents}; Opus takes "
                            "over after the first refusal"))
        elif error:
            rows.append(row("fail", area, f"{alias}: not available ({_clean(error, 160)}). It is used by {agents}"))
        elif not any(alias in m for m in served):
            rows.append(row("warn", area, f"{alias}: answered by {', '.join(served) or 'an unnamed model'}. It is used by {agents}",
                            f"Check ANTHROPIC_DEFAULT_{alias.upper()}_MODEL and your provider's settings."))
        else:
            rows.append(row("ok", area, f"{alias}: {', '.join(served)}"))
    return rows + [row("info", area, f"these requests used ${total:.4f} at list prices")]


def task(state):
    if not task_active(state):
        return []
    t = state["task"]
    rows = [row("info", "Task", f"open: {t.get('id')} · {t.get('class')} · {t.get('tier')} · phase {t.get('phase')}")]
    for kind, note in sorted((t.get("reviewNotes") or {}).items()):
        if kind in REVIEW_AGENT:
            rows.append(row("warn", "Task", f"{REVIEW_AGENT[kind]}: {note.get('text')}; its review does not count"))
    return rows


def examine(root, run=False, models=False):  # noqa: A002  (the names of the command's own flags)
    state = load_state(root) if root else {}
    state = state if isinstance(state, dict) else {}
    rows = versions() + hooks(root, state)
    if root:
        cfg = load_config(root)
        rows += configuration(root, cfg) + commands(root, cfg, run)
    else:
        rows.append(row("fail", "Configuration", "this folder is not in a git repository, so no task is tracked or checked",
                        "Run `git init`, or open a project that has one."))
    return rows + _models(state, models) + task(state)


_models = models


def report(rows):
    lines, area = ["Tierwise doctor"], None
    for r in sorted(rows, key=lambda r: [x["area"] for x in rows].index(r["area"])):
        if r["area"] != area:
            area = r["area"]
            lines += ["", area]
        lines.append(f"  {r['level']:<4}  {r['text']}" + (f"\n        -> {r['fix']}" if r.get("fix") else ""))
    fails, warns = (sum(r["level"] == x for r in rows) for x in ("fail", "warn"))
    end = f"{fails} problem(s), {warns} warning(s)." if fails else \
        "No problems found" + (f", {warns} warning(s)." if warns else ".")
    return "\n".join([*lines, "", end])
