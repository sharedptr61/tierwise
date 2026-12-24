# Changelog

All notable changes to Tierwise are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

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

[1.1.1]: https://github.com/sharedptr61/tierwise/releases/tag/v1.1.1
[1.1.0]: https://github.com/sharedptr61/tierwise/commit/d1c1728c83ec94684713d81358924be5594d3fc2
[1.0.2]: https://github.com/sharedptr61/tierwise/releases/tag/v1.0.2
[1.0.1]: https://github.com/sharedptr61/tierwise/releases/tag/v1.0.1
[1.0.0]: https://github.com/sharedptr61/tierwise/releases/tag/v1.0.0
