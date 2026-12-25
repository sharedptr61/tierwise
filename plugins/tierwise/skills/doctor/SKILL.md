---
name: doctor
description: Check that Tierwise can do its work in this project - versions, hooks, configuration, model access, test commands and missing scanners - and say how to fix what is wrong. The user runs /tierwise:doctor; it changes nothing.
disable-model-invocation: true
---

# Tierwise doctor

1. Show the user the commands under `checks` in `.claude/tierwise.json`: the next step runs them. Commands that are not `"confirmed": true` are not run.
2. Run `python3 ${CLAUDE_SKILL_DIR}/../../bin/doctor --run --models` in the project, with a timeout of ten minutes. It runs the project's own check commands and sends each model one tiny request (about $0.01 in all). If the user asked for a quick or free check, leave both flags out.
3. Give the user the result, problems first: what is wrong, what that means for their work, and the fix it names. Keep warnings to one line each. Do not list what is fine; say how many checks passed.
4. If every model failed the same way, the cause is likely the network, the sandbox or the sign-in, not the models: say so.
5. Change nothing yourself. Offer to edit `.claude/tierwise.json` where that is the fix, and wait for a yes. Never install a scanner or sign in for the user.
