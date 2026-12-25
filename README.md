<p align="center">
  <img src="docs/assets/banner.svg" alt="Tierwise: 70% lower cost and 2.0× faster than all-Fable, 19/19 hidden tests passed in every run, research score 84/100, level with all-Opus" width="100%">
</p>

<p align="center">
  <b>The right model for every step of your Claude Code work.</b><br>
  Fable for plans and hard judgement · Opus for security-sensitive code and review · Sonnet and Haiku for the volume
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <img alt="Version 1.2.0" src="https://img.shields.io/badge/version-1.2.0-blue">
  <img alt="Platform: Ubuntu" src="https://img.shields.io/badge/platform-Ubuntu-E95420?logo=ubuntu&logoColor=white">
  <img alt="Claude Code 2.1.299+" src="https://img.shields.io/badge/Claude%20Code-2.1.299%2B-orange">
  <img alt="Python 3.8+" src="https://img.shields.io/badge/python-3.8%2B-informational">
</p>

---

Running every agent on the strongest model is expensive and slow, and most of the work does not need it. **Tierwise is a Claude Code plugin that gives each step to the model it actually needs**, enforces that routing every time an agent is started, and refuses to call a change finished until its checks pass.

In a head-to-head evaluation on the same research and build jobs, Tierwise did the work for **70% less than running everything on Fable and 7% less than running everything on Opus**, finished **twice as fast as all-Fable**, passed **all 19 hidden acceptance tests in every run**, and matched all-Opus on research quality in blind judging. Those were large jobs with many agents. **On small tasks Tierwise costs more than plain Opus**, because it adds an independent review: [see below](#evaluation-honestly).

## Performance

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/glance-dark.svg">
  <img src="docs/assets/glance-light.svg" alt="Cost per job: Tierwise $10.66, all-Opus $11.44, all-Fable $35.34. Time per job: 29.8, 33.3 and 60.5 minutes. Research quality: 83.7, 83.0 and 91.0. Build quality: 67.2%, 75.0% and 60.8%." width="100%">
</picture>

| Per job | Tierwise | All-Opus | All-Fable |
| --- | ---: | ---: | ---: |
| API cost | **$10.66** | $11.44 | $35.34 |
| Time | **29.8 min** | 33.3 min | 60.5 min |
| Hidden acceptance tests | **19/19 in all 3 runs** | 19/19 | 18/19 |
| Research quality (blind, of 100) | 83.7 | 83.0 | **91.0** |
| Build quality (blind, % of max) | 67.2% | **75.0%** | 60.8% |

Tierwise figures are the average of three runs; all-Opus and all-Fable were run once each. Same jobs, prompts, starting code and hidden tests for all three. Measured in November 2026 on Opus 5.5, Sonnet 5.5, Haiku 5.5 and Fable 5.2; not repeated on Opus 5.6 and Sonnet 5.6, whose list prices are the same. [Method, data and limits →](docs/evaluation.md)

## Savings

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/savings-dark.svg">
  <img src="docs/assets/savings-light.svg" alt="One user: work that costs $200 on all-Fable costs $60.33 with Tierwise, saving $139.67 (69.8%); waiting time falls from 5 h 42 min to 2 h 49 min, saving 2 h 53 min (50.6%)." width="100%">
</picture>

For a user who spends **$200 on API usage** for this kind of work, from the measured per-job cost and time:

| Each user, $200 baseline | vs all-Fable | vs all-Opus |
| --- | ---: | ---: |
| Same work with Tierwise costs | **$60.33** | $186.36 |
| Saved | **$139.67 (69.8%)** | $13.64 (6.8%) |
| Work the same $200 pays for | **3.32×** | 1.07× |
| Waiting time saved | **2 h 53 min (50.6%)** | 1 h 01 min (10.5%) |

| At scale (each user with their own $200) | 1,000 users | 2,000 users |
| --- | ---: | ---: |
| API spend saved vs all-Fable | **$139,670** | **$279,340** |
| Waiting time saved vs all-Fable | **2,883 h** (360 working days) | **5,767 h** (721 working days) |
| API spend saved vs all-Opus | $13,640 | $27,280 |
| Waiting time saved vs all-Opus | 1,017 h (127 working days) | 2,033 h (254 working days) |

Scaled figures are projections: the measured per-user figures multiplied, assuming similar work. Waiting time is how long the agents run, not time spent writing requests or reviewing results. Costs are list-price equivalents; on a subscription they are usage of your plan's limits. Every calculation is shown in [docs/evaluation.md](docs/evaluation.md).

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/flow-dark.svg">
  <img src="docs/assets/flow-light.svg" alt="How Tierwise routes a task. 1: classify the task by rules, with Haiku only as a tie-break. 2: rate the risk from R0 (docs and tests) to R3 (auth, secrets, payments, migrations, infrastructure). Questions use a Haiku scout for lookups and the Opus main session answers; trivial edits and local fixes stay in the Opus main session; features, bulk work, investigations and high-risk tasks get a Fable plan (reviewed by Opus at R2 and above), then Sonnet builders, Haiku for mechanical bulk work at low risk, and Opus for R3 core logic. 5: a gate runs syntax, secret, test and type checks before anything can finish. 6: reviews by tier: Opus reviewer at R1, Opus reviewer and security reviewer at R2, Opus security reviewer and Fable principal at R3. When checks fail the same way again, a debugging ladder climbs from a retry to an Opus debugger, a Fable principal, and finally asks you. A guard checks every agent start." width="100%">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/mix-dark.svg">
  <img src="docs/assets/mix-light.svg" alt="Tierwise spend per job by model: Opus $7.01 (66%), Fable $2.75 (26%), Sonnet $0.89 (8%), Haiku $0.01." width="100%">
</picture>

Your main session stays on Opus, so its prompt cache is never thrown away. Everything else is handed to subagents with a pinned model and effort:

| Work | Agent | Model |
| --- | --- | --- |
| Plans and replans | `tierwise:planner` | Fable |
| Escalation and high-risk diff review | `tierwise:principal` | Fable |
| Code review, security review, fresh-context debugging | `tierwise:reviewer`, `tierwise:security-reviewer`, `tierwise:debugger` | Opus |
| Building specified units (Opus for high-risk code) | `tierwise:builder` | Sonnet |
| Explanations, impact maps, triage | `tierwise:analyst` | Sonnet |
| Lookups and log digests | `tierwise:scout` | Haiku |

1. **Route.** Each prompt gets a routing card: the kind of task, a risk tier (R0–R3), whether it needs a plan, the effort, the agents, tests and security checks. Anything touching auth, secrets, payments, migrations or infrastructure is rated highest risk.
2. **Enforce.** A guard checks every agent start: the right model and effort, review floors by risk, caps on expensive escalations, and nothing below Opus for high-risk code. Haiku is kept to finding things; judgement goes to Sonnet or above.
3. **Verify.** When the session tries to finish, a gate runs the checks the change needs: syntax, a built-in secret scan, your tests, type checks, dependency and static analysis where configured. It blocks with a short digest while they fail, and escalates through a debugging ladder only when the same failure repeats.
4. **Measure.** Every request is priced from the usage the API reports. The status line and `/tierwise-savings` show what the session cost against doing it all on Opus and all on Fable.

## Install

In Claude Code:

```
/plugin marketplace add sharedptr61/tierwise
/plugin install tierwise@tierwise
```

Then run `/reload-plugins` or restart. The first time, Claude Code asks whether to run Tierwise's mod (in-process code that sets effort per prompt and measures cost); Tierwise also works without it, with coarser effort control.

**Requirements:** Claude Code 2.1.299 or later (2.1.354 or later for Opus 5.6 and Sonnet 5.6; see [Supported models](plugins/tierwise/README.md#supported-models)), Python 3.8+, git; projects must be git repositories. Install or update Claude Code with the native installer described in [Claude Code's setup guide](https://code.claude.com/docs/en/setup); the npm package can lag behind the required version.

**Platform:** Ubuntu (22.04 and 24.04 LTS). macOS and Windows are not supported in this release; support is planned once they have been tested.

**Recommended companion:** Anthropic's [security-guidance](https://github.com/anthropics/claude-plugins-official) plugin adds per-edit security warnings and an end-of-turn security review; Tierwise's security reviewer reads its project rules too. Install it with `/plugin install security-guidance@claude-plugins-official`.

## Use

Work as you normally would. Each prompt gets its routing card; Tierwise starts the right agents, runs the checks, and keeps its state in `.tierwise/` in your project (excluded from git).

| Command | What it does |
| --- | --- |
| `/tierwise-savings` | Measured cost by model and agent, against all-Opus and all-Fable estimates |
| `/tierwise-savings history` | The same by week and by project; `--weeks N` and `--project NAME` narrow it |
| `/tierwise:doctor` | Checks the setup: versions, hooks, test commands, scanners and the models your account can use |
| `/tierwise:commit-message` | A conventional commit message for the staged change |
| `/tierwise:debt` | Lists every `shortcut:` comment with its limit and upgrade trigger |
| `/tierwise:terse` | Short replies until you say "normal mode" |
| `/tierwise:compress-memory <file>` | Shortens a CLAUDE.md, with a backup and a check that code, links and headings survived and no number is new |

Per-project settings live in `.claude/tierwise.json`, written from auto-detection the first time and confirmed with you once. See the [plugin reference](plugins/tierwise/README.md) for every option.

## Privacy

Tierwise itself sends nothing to any third party. Routing rules, the secret and syntax checks, cost measurement and the ledger all run locally. Its only model calls go through your own Claude Code session: the agents it starts, and a short Haiku classification when a prompt's routing is unclear. Checks you configure run as those tools normally do (for example, `npm audit` and `pip-audit` query their vulnerability databases). Static analysis runs Semgrep only with your project's own rules and with metrics switched off.

**What Tierwise writes in your project:** `.claude/tierwise.json` (its settings), `.tierwise/` (task state, plans, reports and a ledger; the task state and the review packages contain your request, so that reviewers can check the work against it), and one line in `.git/info/exclude` so `.tierwise/` stays out of git. **Outside your project** it writes only the savings history, `~/.claude/tierwise/history/`: dates, project paths, token counts and costs, no prompts and no code, readable only by you. It never changes Claude Code's own settings files. Agents read these files as part of your Claude Code session; Tierwise sends them nowhere else. Delete either folder at any time to clear it. Every hook, script and model call Tierwise makes is listed in [What runs on your machine](plugins/tierwise/README.md#what-runs-on-your-machine).

## Evaluation, honestly

- **Research:** Tierwise scored level with all-Opus (83.7 vs 83.0) but below all-Fable (91.0), which both judges ranked first.
- **Builds:** Tierwise averaged ahead of all-Fable (67.2% vs 60.8%) and behind all-Opus (75.0%). Quality varied between runs: the top-scoring build of the whole panel was a Tierwise run, while the other two scored below all-Opus.
- **Against all-Opus the saving is small and varies:** 7% on average, between 0.4% and 13% in the three runs. The large saving is against all-Fable.
- **Small tasks cost more, not less.** On three small coding tasks (December 2026, Opus 5.6) plain Opus and Tierwise both passed all 21 hidden tests, but plain Opus cost $0.67 in total and Tierwise $1.56, and Tierwise took 2.7 minutes instead of 1.1. The difference pays for independent reviews and Tierwise's instructions. For quick, low-risk edits, plain Claude Code is cheaper.
- **Scope:** the large-job measurements cover multi-agent research and build workflows with Tierwise's model routing. Three Tierwise runs and one run each of the alternatives is a small sample.

Full method, every number and the raw data: [docs/evaluation.md](docs/evaluation.md) · [evals/workflow-arms/evaluation.json](evals/workflow-arms/evaluation.json) · interactive report: [docs/report.html](docs/report.html) (open locally in a browser).

## Development

```
python3 -m unittest discover -s plugins/tierwise/tests   # Python tests
claude plugin test plugins/tierwise                       # mod tests
claude plugin validate --strict .                         # manifests
python3 docs/assets/make_charts.py                        # redraw the charts from the data
python3 docs/assets/make_flowchart.py                     # redraw the routing flowchart
python3 docs/assets/make_overview.py                      # render the overview images (needs Chromium or Chrome)
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: [SECURITY.md](SECURITY.md). Release history: [CHANGELOG.md](CHANGELOG.md).

## Credits

Tierwise's process skills were shaped by ideas from [Superpowers](https://github.com/obra/superpowers) by Jesse Vincent, [Caveman](https://github.com/JuliusBrussee/caveman) by Julius Brussee and Ponytail by Dietrich Gebert; its checks draw on SWE-agent, Gitleaks and Agentless. All of Tierwise is written from scratch; no code or text from them is included. Details in [docs/inventory.md](docs/inventory.md).

## License

[MIT](LICENSE) © 2026 Onur Aktas
