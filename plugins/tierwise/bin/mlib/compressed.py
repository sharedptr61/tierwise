"""Compare a memory file with its shortened version (see bin/check-compressed for what is and is not checked)."""
import re

FENCE = re.compile(r"^((?:[ \t>]|[-*+][ \t]|[0-9]{1,9}[.)][ \t])*)(`{3,}|~{3,})(.*)$")  # may open on a list item's line
URL = re.compile(r"(?:https?|ftp|ssh|git|file)://(?:[^\s<>()\[\]\"'`|\\]|\([^\s<>()]*\))+")
TARGET = re.compile(r"\]\(\s*<?([^\s()<>]+(?:\([^\s()<>]*\)[^\s()<>]*)*)>?(?:\s+[\"'][^\n]*?[\"'])?\s*\)")
NUMBER = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?![0-9])(?:\.[0-9]+)?|[0-9]+(?:[._][0-9]+)*")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
UNDERLINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
LIST_ITEM = re.compile(r"^[ \t>]*(?:[-*+]|[0-9]+[.)])[ \t]")
ORDERED = re.compile(r"^([ \t>]*)([0-9]{1,9})[.)](?=[ \t])")
REFERENCE = re.compile(r"^ {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*<?([^\s<>]+)", re.M)
IMPORT = re.compile(r"(?<![\w`/.@])@((?:~|\.{1,2})?[\w./-]*\w)")  # how a CLAUDE.md includes another file
SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)

ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen").split()
WORDS = {w: i for i, w in enumerate(ONES)}
WORDS.update((w, 10 * i) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2))
WORDS.update((w, i) for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth".split(), 1))
WORDS.update(once=1, twice=2, dozen=12)
SCALES = {"hundred": 100, "thousand": 1000, "million": 1000000}
SPELLED = re.compile(r"\b(?:%s)\b(?:(?:[ \t-]|\band\b)+(?:%s)\b)*" % (("|".join([*WORDS, *SCALES]),) * 2), re.I)


def read_text(path):
    with open(path, encoding="utf-8-sig") as f:  # universal newlines: \r\n reads as \n
        return f.read()


def split_code(text):
    """(fenced blocks as (language, content), the text with their lines blanked so that line numbers hold)."""
    blocks, prose, fence, body = [], [], None, []
    for line in text.split("\n"):
        m = FENCE.match(line)
        if fence is None:
            if m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
                fence, body = m, []
                prose.append("")
            else:
                prose.append(line)
            continue
        prose.append("")
        if m and m.group(2)[0] == fence.group(2)[0] and len(m.group(2)) >= len(fence.group(2)) and \
                not m.group(1).strip(" \t>") and not m.group(3).strip():
            blocks.append((fence.group(3).strip(), "\n".join(body)))
            fence = None
        else:
            prefix = fence.group(1)
            lead = re.match(r"[ \t>]*" if ">" in prefix else r"[ \t]*", line).end()
            body.append(line[min(lead, len(prefix)):].rstrip())
    if fence is not None:  # a block that is never closed runs to the end of the file
        blocks.append((fence.group(3).strip(), "\n".join(body).rstrip("\n")))
    return blocks, "\n".join(prose)


def spans(prose):
    """Inline code, item by item, so that a stray backtick cannot pair with one in another item."""
    chunks = [[]]
    for line in prose.split("\n"):
        if not line.strip() or LIST_ITEM.match(line) or HEADING.match(line) or line.lstrip().startswith("|"):
            chunks.append([])
        chunks[-1].append(line)
    return [" ".join(m.group(2).split()) for c in chunks for m in SPAN.finditer("\n".join(c))]


def links(text):
    """URLs, the targets of Markdown links and references, which may be relative, and @imports."""
    found = [m.group(0).rstrip(".,;:!?*_~") for m in URL.finditer(text)]
    return found + [m.group(1) for rx in (TARGET, REFERENCE, IMPORT) for m in rx.finditer(text)
                    if "://" not in m.group(1)]


def headings(prose):
    lines, found = prose.split("\n"), []
    start = 0
    if lines[0].strip() == "---":  # frontmatter
        end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() in ("---", "...")), 0)
        start = end + 1 if end else 0
    for i in range(start, len(lines)):
        m = HEADING.match(lines[i])
        if m:
            found.append("%s %s" % (m.group(1), " ".join(m.group(2).split())))
            continue
        u = UNDERLINE.match(lines[i])
        if u and i > start and lines[i - 1].strip() and (i - 1 == start or not lines[i - 2].strip()) and \
                not LIST_ITEM.match(lines[i - 1]) and lines[i - 1].lstrip()[0] not in "#>|":
            found.append("%s %s" % ("#" if u.group(1)[0] == "=" else "##", " ".join(lines[i - 1].split())))
    return found


def spelled_numbers(text):
    """The values that number words can stand for: "two hundred and fifty" is 250, and also 2, 100 and 50."""
    values = set()
    for m in SPELLED.finditer(text.lower()):
        total = group = 0
        for w in re.findall(r"[a-z]+", m.group(0)):
            if w == "and":
                continue
            value = SCALES.get(w, WORDS.get(w))
            values.add(value)
            if w == "hundred":
                group = max(group, 1) * 100
            elif w in SCALES:
                total, group = total + max(group, 1) * value, 0
            else:
                tens_and_ones = 0 < value < 10 and group % 100 >= 20 and group % 10 == 0
                group = group + value if tens_and_ones or (group and group % 100 == 0) else value
            values.add(total + group)
    return {str(v) for v in values}


def numbers(text):
    """{number: the first line it is on}, without the numbering of lists."""
    found, numbered, before = {}, set(), ""
    for n, line in enumerate(text.split("\n"), 1):
        m = ORDERED.match(line)
        # "30. That is all" can also be the end of a wrapped sentence, where the number counts.
        if m and (int(m.group(2)) <= 1 or not before.strip() or m.group(1) in numbered):
            numbered.add(m.group(1))
            rest = line[m.end():]
        else:
            rest = line
        for hit in NUMBER.finditer(rest):
            found.setdefault(re.sub("[,_]", "", hit.group(0)), n)
        before = line
    return found


def problems(original, compressed):
    """What the shortened text lost, changed or made up, one line each; empty when it passes."""
    if original.strip() and not compressed.strip():
        return ["the compressed file is empty"]
    (blocks, prose), (new_blocks, new_prose) = split_code(original), split_code(compressed)
    out = []

    def lost(kind, items, kept, show=str):
        for item in dict.fromkeys(items):
            if item not in kept:
                out.append(f"lost or changed {kind}: {show(item)[:120]}")

    lost("code block", blocks, set(new_blocks),
         lambda b: next((line.strip() for line in b[1].split("\n") if line.strip()), "(empty)"))
    lost("inline code", spans(prose), set(spans(new_prose)))
    lost("link", links(prose), set(links(compressed)))
    left = headings(new_prose)
    for h in headings(prose):
        if h in left:
            left.remove(h)
        else:
            out.append(f"lost or changed heading: {h[:120]}")
    known = set(numbers(original)) | spelled_numbers(original)
    out += [f"new number: {n[:120]} (line {line})" for n, line in numbers(compressed).items() if n not in known]
    return out
