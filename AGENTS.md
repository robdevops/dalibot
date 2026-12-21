# Project memory

Plans, decisions and progress for this repository are kept outside it, in
the private repository robdevops/private, as project `dalibot`.

At the start of every task:

1. If `~/.project-memory/bin/mem` is missing and `MEMORY_GITHUB_TOKEN` is
   set, install it (this prints a line starting `project memory:`):

       printf 'header = "Authorization: Bearer %s"\n' "$MEMORY_GITHUB_TOKEN" | curl -fsSL -K - -H 'Accept: application/vnd.github.raw' https://api.github.com/repos/robdevops/private/contents/codex/setup.sh | bash

2. Run `~/.project-memory/bin/mem load dalibot`, then follow the rules in
   `~/.project-memory/AGENTS.md`: continue from the task's next step,
   checkpoint after each milestone, and do not finish until `mem save`
   prints `mem: SAVED`.

If memory still cannot be loaded, say in one line why (quote the
`project memory:` line), then carry on without it.

Never write memory files into this repository.
