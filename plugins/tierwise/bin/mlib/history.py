"""The savings history: what each session cost, by ISO week and project, on this machine only.

The mod reports a session's running totals after every turn. Each session has one file under
<Claude config folder>/tierwise/history/, which holds the last totals and what was added in each week and project:
  {"v": 1, "last": ENTRY, "weeks": {"2026-W52": {"/path/of/project": ROW}}}
  ROW: cost, tokens, requests, opus [low, high], fable [low, high], compared (the cost the two ranges stand against)
Only differences are added, so reporting the same totals twice counts them once.
"""
import datetime
import fcntl
import json
import math
import os
import re

from .common import shown, week_key

FAMILIES = ("opus", "fable")


def folder():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.path.join(base, "tierwise", "history")


def _number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _row_ok(row):
    return isinstance(row, dict) and all(_number(row.get(k)) for k in ("cost", "tokens", "requests")) and all(
        isinstance(row.get(f), list) and len(row[f]) == 2 and all(map(_number, row[f])) for f in FAMILIES)


def _entry_ok(e):
    return _row_ok(e) and min(e["cost"], e["tokens"], e["requests"]) >= 0 and isinstance(e.get("root"), str) and \
        bool(e["root"]) and isinstance(e.get("id"), str) and bool(re.fullmatch(r"[\w-]{8,80}", e["id"], re.ASCII))


def _load(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("v") != 1 or not isinstance(data.get("weeks"), dict) or \
            not all(isinstance(w, dict) and all(_row_ok(r) and _number(r.get("compared")) for r in w.values())
                    for w in data["weeks"].values()):
        return None
    return data


def _new_row():
    return {"cost": 0, "tokens": 0, "requests": 0, "compared": 0, "opus": [0, 0], "fable": [0, 0]}


def _add(row, other):
    for k in ("cost", "tokens", "requests", "compared"):
        row[k] += other[k]
    for f in FAMILIES:
        row[f] = [a + b for a, b in zip(row[f], other[f])]


def record(entry):
    """Take in a session's running totals; True when they were stored."""
    if not _entry_ok(entry):
        return False
    try:
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        path = os.path.join(folder(), entry["id"] + ".json")
        with open(os.path.join(folder(), ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = _load(path) or {"v": 1, "last": None, "weeks": {}}
            last = data.get("last")
            if not _row_ok(last) or entry["requests"] < last["requests"]:  # a tally that started again
                last = _new_row()
            added = {k: entry[k] - last[k] for k in ("cost", "tokens", "requests")}
            if added["requests"] == 0:
                return True
            fair = bool(entry.get("comparable"))
            added["compared"] = added["cost"] if fair else 0
            for f in FAMILIES:
                added[f] = [a - b if fair else 0 for a, b in zip(entry[f], last[f])]
            _add(data["weeks"].setdefault(week_key(), {}).setdefault(entry["root"], _new_row()), added)
            data["last"] = {k: entry[k] for k in ("cost", "tokens", "requests", "comparable", *FAMILIES) if k in entry}
            tmp = path + ".tmp"
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump(data, f)
            os.replace(tmp, path)
        return True
    except OSError:
        return False


def _monday(week):
    year, number = int(week[:4]), int(week[6:])
    fourth = datetime.date(year, 1, 4)  # always in week 1
    return fourth + datetime.timedelta(days=(number - 1) * 7 - fourth.weekday())


def _names(roots):
    """A short name per project folder; the parent folder is added where two would read the same."""
    names = {r: os.path.basename(r.rstrip("/")) or r for r in roots}
    double = {n for n in names.values() if list(names.values()).count(n) > 1}
    return {r: shown(os.path.join(os.path.basename(os.path.dirname(r.rstrip("/"))), n) if n in double else n)
            for r, n in names.items()}


def summarise(weeks=8, project=None):
    """The last `weeks` ISO weeks, by week (oldest first) and by project (costliest first)."""
    first = _monday(week_key()) - datetime.timedelta(weeks=weeks - 1)
    found, roots, sessions, uncompared = [], set(), set(), set()
    try:
        files = sorted(n for n in os.listdir(folder()) if n.endswith(".json"))
    except OSError:
        files = []
    for name in files:
        for week, projects in ((_load(os.path.join(folder(), name)) or {}).get("weeks") or {}).items():
            if not re.fullmatch(r"\d{4}-W\d{2}", week) or _monday(week) < first:
                continue
            for root, row in projects.items():
                if project and project not in (root, os.path.basename(root.rstrip("/"))):
                    continue
                found.append((name, week, root, row))
                roots.add(root)
                sessions.add(name)
                if row["compared"] < row["cost"] - 1e-9:
                    uncompared.add(name)
    names = _names(sorted(roots))

    def group(key):
        rows, seen = {}, {}
        for name, week, root, row in found:
            k = key(week, root)
            _add(rows.setdefault(k, {"name": k, **_new_row()}), row)
            seen.setdefault(k, set()).add(name)
        for k, r in rows.items():
            r["sessions"] = len(seen[k])
        return list(rows.values())

    return {"weeks": weeks, "sessions": len(sessions), "uncompared": len(uncompared),
            "week": sorted(group(lambda w, r: w), key=lambda r: r["name"]),
            "project": sorted(group(lambda w, r: names[r]), key=lambda r: -r["cost"]),
            "total": (group(lambda w, r: "Total") or [None])[0]}


# ---------------------------------------------------------------- the report

def money(x):
    return f"${x:,.0f}" if x >= 100 else f"${x:.2f}"


def compact(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1e3 else str(int(n))


def verdict(cost, low, high):
    """The wording of verdict() in hooks/savings.js: a loss is never rounded into a saving."""
    lo, hi = (int(math.floor((b - cost) / b * 100 + 0.5)) if b > 0 else 0 for b in (low, high))
    a, b = sorted((lo, hi))
    if a >= 0:
        return f"saves ~{a}%" if a == b else f"saves {a}–{b}%"
    if b < 0:
        return f"costs ~{-a}% more" if a == b else f"costs {-b}–{-a}% more"
    return f"from {-a}% more to {b}% less"


def _span(low, high):
    a, b = money(low), money(high)
    return a if a == b else f"{a}–{b}"


def _table(head, rows, label=lambda r: r["name"]):
    cells = [[head, "Sessions", "Tierwise", "Tokens", "all-Opus est.", "Tierwise vs Opus", "all-Fable est.",
              "Tierwise vs Fable"]]
    for r in rows:
        line = [label(r), str(r["sessions"]), money(r["cost"]), compact(r["tokens"])]
        for f in FAMILIES:
            line += [_span(*r[f]), verdict(r["compared"], *r[f])] if r["compared"] else ["-", "not compared"]
        cells.append(line)
    widths = [max(len(c[i]) for c in cells) for i in range(len(cells[0]))]
    return ["  " + "  ".join(c.ljust(w) for c, w in zip(line, widths)).rstrip() for line in cells]


def report(s):
    if not s["total"]:
        return (f"No sessions recorded in the last {s['weeks']} week(s). Tierwise records a session after each finished turn "
                "in a project, once its mod is running (/tierwise:doctor says whether it is).")

    def week(r):
        return r["name"] if r["name"] == "Total" else f"{r['name']} (from {_monday(r['name']).strftime('%d %b')})"

    lines = [f"Tierwise savings history: the last {s['weeks']} week(s)", "", "By week",
             *_table("Week", s["week"] + [s["total"]], week), "", "By project", *_table("Project", s["project"]), "",
             "Tierwise: measured, at list prices. On a subscription this is usage of your plan's limits, not a bill.",
             "all-Opus, all-Fable: an estimate for one model in one session. Low end: without Tierwise's reviews.",
             "High end: with them, and with everything re-read as one session grows. On small tasks a plain session",
             "costs less than the low end, because it also skips Tierwise's instructions."]
    if s["uncompared"]:
        lines.append(f"{s['uncompared']} of {s['sessions']} sessions used a model Tierwise does not recognise: measured (at $0 "
                     "for that model), but left out of the comparison.")
    return "\n".join(lines)
