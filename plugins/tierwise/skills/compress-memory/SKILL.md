---
name: compress-memory
description: Shorten a project memory file such as CLAUDE.md so it costs fewer tokens on every request, keeping every instruction and exact value. The user runs /tierwise:compress-memory <path>. Done in this session; nothing is sent anywhere else.
disable-model-invocation: true
---

# Compress a memory file

Only for a prose file the user names (`.md`, `.txt`, or an extensionless rules file), never for code or configuration.

1. Copy the original to `.tierwise/backups/<name>.<date>.md` first, and say where.
2. Rewrite the prose shorter: drop filler, hedging and repetition, merge duplicate bullets, keep one example per pattern, prefer imperative sentences. Write it to `.tierwise/backups/<name>.<date>.draft.md`, not over the file.
3. Keep exactly as they are: code blocks and inline code, commands, paths, URLs, names, versions, numbers, environment variables, headings, list nesting, tables and frontmatter. Keep every rule; a rule may get shorter, never weaker.
4. Run `python3 ${CLAUDE_SKILL_DIR}/../../bin/check-compressed <file> <draft>`. Exit 1: put back what it names and run it again. Exit 2: stop and say why. It cannot see a dropped number, an unfenced code block or a weakened rule, so compare those yourself.
5. Show the user the size before and after (characters) and the three most important cuts, then replace the file. While the check fails, never replace it unless the user has seen the line it reports and says it is right.
6. If any instruction became ambiguous, restore that passage from the backup.

Tell the user how to restore the backup.
