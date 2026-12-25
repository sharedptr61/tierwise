"""bin/check-compressed: what a shortened memory file must keep."""
import glob
import os
import random
import unittest

from helpers import BIN, PLUGIN, RepoTest
from mlib.compressed import problems

ORIGINAL = """---
name: rules
# a frontmatter comment
---
Project rules
=============

Please always make sure that you run `npm
test` before you commit, at most three times.

- Install first:
  ```bash
  # not a heading
  npm ci
  ```
- Wait for 30 seconds, and keep 1,000 log lines.
- See https://example.com/docs. The guide is in [setup](docs/setup.md).

## Release

Use version 3.10 and never 3.9.
"""
SHORT = """---
name: rules
# a frontmatter comment
---
# Project rules

Run `npm test` before commit, max 3 times.

1. Install first:
```bash
# not a heading
npm ci
```
2. Wait 30 seconds; keep 1000 log lines.
3. See [docs](https://example.com/docs), [setup](docs/setup.md).

## Release

Version 3.10, never 3.9.
"""


class Problems(unittest.TestCase):
    def test_a_faithful_compression_passes(self):
        self.assertEqual(problems(ORIGINAL, SHORT), [])

    def test_each_lost_or_changed_item_is_named(self):
        for old, new, expected in [
            ("npm ci", "npm i", "lost or changed code block: # not a heading"),
            ("```bash", "```sh", "lost or changed code block"),
            ("`npm test`", "`npm run test`", "lost or changed inline code: npm test"),
            ("com/docs", "com/doc", "lost or changed link: https://example.com/docs"),
            ("com/docs", "com/docs-old", "lost or changed link: https://example.com/docs"),
            ("[setup](docs/setup.md)", "the setup guide", "lost or changed link: docs/setup.md"),
            ("## Release", "## Releases", "lost or changed heading: ## Release"),
            ("## Release", "### Release", "lost or changed heading: ## Release"),
            ("30 seconds", "60 seconds", "new number: 60 (line 14)"),
            ("3.10", "3.1", "new number: 3.1 "),
            ("1000", "10000", "new number: 10000"),
            ("max 3", "max 5", "new number: 5 "),
        ]:
            with self.subTest(new=new):
                self.assertIn(old, SHORT)
                self.assertTrue(any(p.startswith(expected) for p in problems(ORIGINAL, SHORT.replace(old, new))),
                                problems(ORIGINAL, SHORT.replace(old, new)))
        for before, after, target in [("[setup]: docs/setup.md", "[setup]: docs/other.md", "docs/setup.md"),
                                      ("Read @docs/setup.md.", "Read the docs.", "docs/setup.md")]:
            self.assertEqual(problems(before, after), [f"lost or changed link: {target}"])
        self.assertEqual(problems("Keep this.\n", " \n"), ["the compressed file is empty"])
        self.assertEqual(problems("# A\n\n# A\n", "# A\n"), ["lost or changed heading: # A"])

    def test_numbers_the_original_has_in_another_form_pass(self):
        for before, after in [("twenty-one days", "21 days"), ("two hundred and fifty", "250"),
                              ("five thousand", "5,000"), ("twice", "2x"), ("1_000", "1,000"), ("a dozen", "12"),
                              ("the third one", "3rd"), ("v4.0.1", "4.0.1"),
                              ("It takes at most\n30. That is all.", "Max 30."), ("- a\n- b\n- c", "1. a\n2. b\n3. c")]:
            with self.subTest(before=before):
                self.assertEqual(problems(before, after), [])

    def test_a_footnote_is_not_a_link(self):
        self.assertEqual(problems("[^1]: Please note, Linux only.", "[^1]: Linux only."), [])

    def test_list_numbering_does_not_hide_a_new_number(self):
        items = "".join(f"{i}. item\n" for i in range(1, 6))
        self.assertEqual(problems("9" * 5000 + ". x", "9" * 5000 + ". x"), [])
        self.assertEqual(problems(items + "\nkeep ten backups\n", items + "\nkeep 5 backups\n"), ["new number: 5 (line 7)"])

    def test_code_is_not_read_as_prose(self):
        nested = "````md\n```\ninner\n```\n````\n"
        self.assertEqual(problems(nested, nested), [])
        self.assertTrue(problems(nested, nested.replace("inner", "other")))
        for item in ("- ", "1. ", "> - "):  # a fence that opens on the list item's own line
            pad = ">   " if item[0] == ">" else " " * len(item)
            text = f"{item}```bash\n{pad}npm ci\n{pad}```\n\n## Next\n\n```\nmake deploy\n```\n"
            self.assertEqual(problems(text, "```bash\nnpm ci\n```\n## Next\n```\nmake deploy\n```\n"), [], item)
            self.assertTrue(problems(text, text.replace("npm ci", "npm i")), item)
            self.assertTrue(problems(text, text.replace("make deploy", "make ship")), item)
        stray = "- a stray ` here\n- run `make`\n"
        self.assertEqual(problems(stray, stray.replace("`make`", "`ship`")), ["lost or changed inline code: make"])

    def test_any_text_passes_against_itself_and_a_dropped_item_is_seen(self):
        for path in glob.glob(os.path.join(PLUGIN, "**", "*.md"), recursive=True):
            with open(path) as f:
                text = f.read()
            self.assertEqual(problems(text, text), [], path)
        rng = random.Random(0)
        for i in range(300):
            unique = [f"## Part {i}", f"Run `cmd-{i}` now.", f"See https://e.org/{i}.", f"```\nblock {i}\n```"]
            filler = ["- a rule", "Plain words.", "1. one\n2. two", "| a | b |", "> quoted", "stray ` tick", "    indented"]
            parts = unique + [rng.choice(filler) for _ in range(rng.randrange(8))]
            rng.shuffle(parts)
            self.assertEqual(problems("\n\n".join(parts), "\n\n".join(parts)), [], parts)
            gone = rng.choice(unique)
            self.assertTrue(problems("\n\n".join(parts), "\n\n".join(p for p in parts if p != gone)), (gone, parts))


class Cli(RepoTest):
    def test_check_compressed_exit_codes(self):
        a, b = self.write("a.md", ORIGINAL.replace("\n", "\r\n")), self.write("b.md", SHORT)
        self.assertEqual(self.script("check-compressed", a, b)[:2], (0, "check-compressed: ok\n"))
        self.write("b.md", SHORT.replace("30", "45"))
        code, out, _ = self.script("check-compressed", a, b)
        self.assertEqual((code, out), (1, "new number: 45 (line 14)\ncheck-compressed: 1 problem\n"))
        with open(os.path.join(self.root, "latin.md"), "wb") as f:
            f.write(b"\xff\xfe\xe9")
        for args in ((a,), (a, "missing.md"), (a, "app"), (a, "latin.md")):
            code, out, err = self.script("check-compressed", *args)
            self.assertEqual((code, out), (2, ""), args)
            self.assertTrue(err)
        self.assertTrue(os.access(os.path.join(BIN, "check-compressed"), os.X_OK))


if __name__ == "__main__":
    unittest.main()
