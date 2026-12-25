"""The savings history: one file per session, split by week and project, never counted twice."""
import json
import os
import stat
import unittest
from unittest import mock

from helpers import RepoTest
from mlib import history

W51, W52 = 1766145600 + 0, 1766750400  # Friday 19 and 26 December 2025


def entry(cost, id="s-1234567", root="/w/shop", opus=None, comparable=True):
    low, high = opus or (cost, cost * 2)
    return {"id": id, "root": root, "cost": cost, "tokens": 1000, "requests": (int(abs(cost) * 10) if abs(cost) < 1e6 else 1),
            "comparable": comparable, "opus": [low, high], "fable": [low * 2, high * 2]}


class History(RepoTest):
    def record(self, e, at=W52):
        with mock.patch("time.time", return_value=at):
            return history.record(e)

    def rows(self, by="week", **kw):
        with mock.patch("time.time", return_value=W52):
            return {r["name"]: r for r in history.summarise(**kw)[by]}

    def test_totals_are_split_by_week_and_project_and_never_counted_twice(self):
        self.record(entry(1.0), W51)
        self.record(entry(1.0), W51)                      # the same totals again add nothing
        self.record(entry(3.0), W52)                      # $2 more, a week later
        self.record(entry(4.5, root="/w/site"), W52)      # the same session moves to another project
        self.record(entry(10.0, id="s-7654321"), W52)
        weeks, projects = self.rows(), self.rows("project")
        self.assertEqual({k: round(r["cost"], 6) for k, r in weeks.items()}, {"2025-W51": 1.0, "2025-W52": 13.5})
        self.assertEqual({k: round(r["cost"], 6) for k, r in projects.items()}, {"shop": 13.0, "site": 1.5})
        self.assertEqual((weeks["2025-W51"]["sessions"], weeks["2025-W52"]["sessions"]), (1, 2))
        self.assertEqual((projects["shop"]["sessions"], projects["site"]["sessions"]), (2, 1))
        self.assertAlmostEqual(sum(r["opus"][1] for r in weeks.values()), 29.0)

    def test_a_session_whose_tally_starts_again_keeps_what_it_had(self):
        self.record(entry(5.0))
        self.record(entry(1.0))
        self.assertAlmostEqual(self.rows()["2025-W52"]["cost"], 6.0)

    def test_a_session_with_an_unknown_model_is_measured_but_not_compared(self):
        self.record(entry(5.0, opus=(4.0, 6.0)))
        self.record(entry(7.0, id="s-7654321", comparable=False))
        row = self.rows()["2025-W52"]
        self.assertEqual((row["cost"], row["compared"], row["opus"]), (12.0, 5.0, [4.0, 6.0]))
        text = self.report()
        self.assertIn("1 of 2 sessions used a model Tierwise does not recognise", text)
        self.assertIn("from 25% more to 17% less", text)

    def report(self, *args):
        with mock.patch("time.time", return_value=W52):
            return history.report(history.summarise(*args))

    def test_the_report_names_weeks_projects_and_what_is_estimated(self):
        self.record(entry(1.0, opus=(2.0, 4.0)), W51)
        self.record(entry(4.0, opus=(3.0, 9.0)), W52)
        text = self.report()
        for part in ("2025-W51", "15 Dec", "2025-W52", "22 Dec", "shop", "$1.00", "saves 50–75%", "from 200% more to 40% less",
                     "Total", "$4.00", "estimate", "not a bill"):
            self.assertIn(part, text)

    def test_a_range_and_a_project_can_be_chosen(self):
        self.record(entry(1.0), W51)
        self.record(entry(3.0), W52)
        self.record(entry(9.0, id="s-7654321", root="/w/site"), W52)
        self.assertEqual(list(self.rows(weeks=1)), ["2025-W52"])
        self.assertEqual(list(self.rows("project", project="site")), ["site"])
        self.assertEqual(list(self.rows("project", project="/w/shop")), ["shop"])
        self.assertIn("No sessions recorded", self.report(8, "nowhere"))

    def test_two_projects_of_one_name_are_told_apart(self):
        self.record(entry(1.0, root="/a/shop"))
        self.record(entry(2.0, id="s-7654321", root="/b/shop"))
        self.assertEqual(sorted(self.rows("project")), ["a/shop", "b/shop"])

    def test_bad_input_and_damaged_files_change_nothing(self):
        self.record(entry(2.0))
        for bad in [{}, [], None, entry(1.0, id="../../etc/x"), entry(float("nan")), entry(float("inf")), entry(-1.0),
                    {**entry(9.0), "cost": "9"}, {**entry(9.0), "cost": True}, {**entry(9.0), "opus": [1]},
                    {**entry(9.0), "root": ""}, {**entry(9.0), "root": 5}]:
            with self.subTest(str(bad)[:60]):
                self.assertFalse(self.record(bad))
        for name, text in [("broken.json", "{"), ("list.json", "[]"), ("old.json", '{"v": 0}'), ("odd.json", '{"v": 1, "weeks": 5}'),
                           ("odd2.json", '{"v": 1, "weeks": {"2025-W52": {"/w/x": {"cost": "a"}}}}')]:
            with open(os.path.join(history.folder(), name), "w") as f:
                f.write(text)
        self.assertEqual({k: r["cost"] for k, r in self.rows().items()}, {"2025-W52": 2.0})

    def test_only_the_user_can_read_it_and_it_stays_out_of_projects(self):
        self.record(entry(1.0))
        self.assertTrue(history.folder().startswith(os.environ["CLAUDE_CONFIG_DIR"]))
        for path, mode in [(history.folder(), 0o700), (os.path.join(history.folder(), "s-1234567.json"), 0o600)]:
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), mode)

    def test_a_folder_that_cannot_be_written_is_no_crash(self):
        os.makedirs(os.environ["CLAUDE_CONFIG_DIR"])
        with open(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "tierwise"), "w") as f:
            f.write("")
        self.assertFalse(self.record(entry(1.0)))

    def test_the_script_records_and_reports(self):
        code, _, err = self.script("savings", "--record", stdin=json.dumps(entry(2.0, root=self.root)))
        self.assertEqual((code, err), (0, ""))
        code, out, _ = self.script("savings")
        self.assertEqual(code, 0)
        self.assertIn("$2.00", out)
        code, out, _ = self.script("savings", "--json")
        self.assertEqual(json.loads(out)["project"][0]["name"], "repo")
        for bad in (["--weeks", "0"], ["--weeks", "x"], ["--nope"]):
            self.assertEqual(self.script("savings", *bad)[0], 2)


if __name__ == "__main__":
    unittest.main()
