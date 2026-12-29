# Changelog

All notable changes to Tierwise are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [1.2.1] - 2026-12-29

### Fixed
- Tierwise no longer stops a task because of its cost. A default budget of $25 per task made it refuse the planner, the principal and the debugger, and told Claude to stop and ask you. `caps.taskBudgetUsd` is now off unless you set it.
- More replans or principal calls than planned no longer stop the work: they run on Opus instead of Fable (in auto mode they stay on Fable, because a hook may not change a call there).
- The review of a change that only deletes files counts. Before, the gate asked for it again and again, up to eight times.
- A review that a usage limit cut short is started again when the session goes on, up to three times. Before, it stayed open.
- No more notices about usage limits or weekly Fable use. The ledger still records them; `caps.fableWeeklyOutputTokensWarn` is off unless you set it.
- The same notice is shown once, not at every stop, and missing scanners are named once per project. The ledger and `/tierwise:doctor` always name them.
- Claude is told never to pause, ask or shorten the work because of cost or usage. When a check keeps failing, it goes on with everything else and gives the diagnosis in its final report. New check commands are confirmed there too, without a stop.

## [1.2.0] - 2026-12-25

### Added
- `/tierwise:doctor` checks the setup and says how to fix what it finds: versions, hooks, the mod, `.claude/tierwise.json`, test commands that cannot start, missing scanners, and which models your account can use. It changes nothing. `bin/doctor` runs the same checks from a terminal.
- `/tierwise-savings history` shows what Tierwise measured by week and by project, against all-Opus and all-Fable. `bin/savings` prints the same. The figures are kept in `~/.claude/tierwise/history/` on your computer, one small file per session.
- When one of its agents is stopped by Claude's safeguards or a usage limit, Tierwise says so in plain words: who stopped it, that it is not a finding about your code, the request ID, and what to do next. When the session itself is stopped by the safeguards, a short notice says that it was not Tierwise.
- The status line compares the session with all-Opus and all-Fable, your main model's family first. The savings panel sets Tierwise and both estimates side by side in a table: cost, tokens and result.
- A builder is told, when it starts, which commit holds the task's code, how to bring its worktree there, and which files are not committed. Claude Code starts worktrees from the remote's default branch, so a builder could work without your unpushed commits.
- `bin/check-compressed`: `/tierwise:compress-memory` now checks that code blocks, inline code, links and headings survived and that no number is new, before it replaces the file.

### Fixed
- Only an accepted review counts. Before, a reviewer whose report was refused, or that reported `partial`, `blocked` or `failed`, was recorded as having reviewed the code. A reviewer that did not finish is asked for once more; after that, or at a usage limit, the gate tells you instead of asking Claude to try again.
- An agent that dies on an API error frees its place and is written to the ledger. Before, it left no trace, and a dead builder could count against the limit of three.
- The reviewer sees your whole request, and what you added later in the task. Before, the review package cut it off after 200 characters, so reviewers could not check the rest.
- The estimate no longer claims a saving on small tasks that a plain session would do for less. Its low end now leaves out Tierwise's own reviews, the principal's included, and a range that crosses zero is shown as "from 23% more to 10% less".
- Without Fable access, the planner that takes over on Opus runs at the effort the card names, no longer always at `max`, and the failed start does not use up the task's one replan or one of its principal calls.
- "Implement it" after a talk about a high-risk change keeps that change's risk tier. Before, the go-ahead started a normal-risk task, without the plan and the security review.
- At the highest risk tier, "yes" or another short reply no longer lifts the rule that the plan comes first, and "no plan" holds for the whole task, up to the risk it was said about. A planner that wrote no new plan does not lift it either.
- After the gate gives up on a task, the next request takes over its unreviewed changes and its risk tier. Before, they were never reviewed.
- A change to files of the highest risk (`risk.R3`) gets that tier's reviews, however harmless the request sounded. "Implement it" after a question about a risky change is rated like the question.
- At the highest risk tier the routing card and the skills name Opus for builders. Before, Claude started them without a model and you saw "R3 core logic is not delegated below Opus". Such a call is now moved to Opus; in auto mode, where a hook may not change a call, it is sent back once with the fix.
- When Claude edits a file and no task is open, for example after "sounds good, go for it", the edit opens one, also when a shell command made it (a file counts when the command names it). Before, such changes got no checks and no reviews.
- A five-hour usage limit no longer rules Fable out for the rest of the week.
- In a session inside a linked git worktree, the review package holds the task's request and all its commits, and the planner's plan is recorded. Before, all three were missing.
- `git checkout` and "bring the commit into this checkout" no longer rate a task as highest risk, as a shop's checkout does.
- A setting of the wrong type in `.claude/tierwise.json` is reported, and the defaults are used, instead of stopping the hooks with an error.
- File names outside ASCII (`ölçüm.py`) are no longer missed by the finish gate, the secret scan and the review package.
- The secret scan reads all added text. Before, an added line starting with `++ `, or a carriage return, form feed or Unicode line separator inside a line, could hide a credential after it.
- A file name with a line break or bytes that are not UTF-8 is checked, scanned and rated by risk like any other, and names and content in a review package cannot pose as its sections.
- The review package shows every new file. Before, a new file was left out when its name appeared anywhere in the diff, and one over 200,000 bytes was left out without a word.
- The review package refuses a base that is not a commit. Before, a mistyped or pruned base gave an empty diff to review.
- A new symbolic link is named in the review package, not followed.
- No saving is stated for a session that used a model Tierwise does not recognise, which counts as $0.

### Changed
- `tierwise:finish` never deletes files that were never committed, treats no answer as "keep", and lists deferred findings in the pull request.
- `tierwise:execute` starts a branch before the first commit on `main` or `master`, unless you asked for the work there, and runs the plan's closing checks before the final review.
- Small tasks use fewer instructions: `tierwise:execute` is loaded only once a plan exists, and `tierwise:orchestrate` only before planning or handing out work. The reviews themselves are the same.
- `.tierwise/` is readable only by you, and credentials the secret scan recognises are removed from requests before they are stored there.
- A reviewer that finds nothing, or only minor points, puts its verdict in its report and writes no separate file.
- `tierwise:brainstorm` proposes a design in its first message, does not ask for a purpose that is evident, and takes a change shown whole in one message as its own design.
- Plans name the function or section to change instead of line numbers. Reviewers try the values just below and just above every limit. Builders never change global git configuration. A scout's "No match" is checked once before it is relied on.

## [1.1.1] - 2026-12-24

### Fixed
- The ledger and the weekly Fable tally count each response's output tokens once. Before, a response with several content blocks was counted once per block, so the `caps.fableWeeklyOutputTokensWarn` warning came too early. Costs were not affected.
- A resumed agent counts only for what it did since it last stopped. Before, its earlier output was added to the weekly Fable tally again, and a reviewer resumed without delivering a new report was recorded as having reviewed the current code.

## [1.1.0] - 2026-12-24

### Added
- Opus 5.6 (`claude-opus-5-6`) and Sonnet 5.6 (`claude-sonnet-5-6`). Tierwise's agents reach them through Claude Code's aliases, with Claude Code 2.1.354 or later.
- The savings panel names each model version, and says when a version has no listed price or a model is not recognised.
- "Supported models" in the plugin README.

### Fixed
- Every version is priced at its own list price. Before, a family had one price: Haiku 4.5 was counted at as little as a tenth of its price, older Opus, Fable and Sonnet versions too low, and Mythos at $0. On those models a task now reaches `caps.taskBudgetUsd` sooner.
- A session that Claude Code moves to another version part way, for example after a safety flag, keeps a correct one-model estimate.
- The ledger notes every agent run that changed model part way. Before, a review that started on Opus 5.x and was moved to Opus 4.8 was not noted.
- The security-guidance model suggestion is no longer made on Amazon Bedrock, which takes another form of model ID.
- Model IDs are cleaned before they are written to the ledger.

### Changed
- The model suggested for security-guidance's end-of-turn review is `claude-sonnet-5-6`, or `claude-sonnet-5-5` where Sonnet 5.6 is not enabled. A model you already set is left alone.
- The savings panel of a session that is open during the update starts again from zero.

## [1.0.2] - 2026-11-27

### Fixed
- The orchestrate skill now looks for the routing card under the exact prefix Tierwise prints, `[tierwise] route:`.
- Skill and agent descriptions that contain quotation marks are written as quoted YAML text.

### Added
- "What runs on your machine" in the plugin README: every hook, the commands the gate runs, and what the mod runs, reads, writes and sends.
- The routing flowchart on the homepage, and overview images in `docs/assets/overview/`.

### Changed
- The README links to Claude Code's setup guide instead of showing an install command.

## [1.0.1] - 2026-11-27

### Changed
- Tierwise never changes Claude Code's settings files. It used to set `SECURITY_REVIEW_MODEL` in a project's `.claude/settings.local.json` when security-guidance was installed; it now suggests the setting once, for you to add.
- The README lists everything Tierwise writes and stores in a project.

## [1.0.0] - 2026-11-27

First public release.

### Added
- Per-prompt routing card: task class, risk tier R0–R3, plan decision, effort, agents, tests and security checks.
- Eight pinned-model agents: planner and principal (Fable), reviewer, security reviewer and debugger (Opus), builder and analyst (Sonnet), scout (Haiku).
- Spawn guard: model and effort policy, review effort floors by risk, escalation caps, nothing below Opus for high-risk code, research and judgement kept off Haiku, a per-task usage cap.
- Completion gate: built-in syntax check and secret scan (entropy filter, custom rules, allowlist), the project's tests, type checks, dependency and static analysis where configured; a debugging ladder that escalates only on a repeated failure; an audit line in the ledger for every escalation.
- Cost measurement for every request, a status line and the `/tierwise-savings` panel against all-Opus and all-Fable estimates.
- Process skills written for Tierwise: brainstorm, test-driven development, root-cause debugging, plan execution, finishing a branch, plus terse replies, commit messages, a shortcut ledger and CLAUDE.md compression on request.
- Evaluation against all-Opus and all-Fable with hidden acceptance tests and blind judging (`docs/evaluation.md`).

### Platform
- Supported on Ubuntu 22.04 and 24.04 LTS, tested in CI with Python 3.8, 3.10 and 3.12. Developed with Claude Code 2.1.332.
- macOS and Windows are not supported in this release.

[1.2.1]: https://github.com/sharedptr61/tierwise/releases/tag/v1.2.1
[1.2.0]: https://github.com/sharedptr61/tierwise/releases/tag/v1.2.0
[1.1.1]: https://github.com/sharedptr61/tierwise/releases/tag/v1.1.1
[1.1.0]: https://github.com/sharedptr61/tierwise/commit/d1c1728c83ec94684713d81358924be5594d3fc2
[1.0.2]: https://github.com/sharedptr61/tierwise/releases/tag/v1.0.2
[1.0.1]: https://github.com/sharedptr61/tierwise/releases/tag/v1.0.1
[1.0.0]: https://github.com/sharedptr61/tierwise/releases/tag/v1.0.0
