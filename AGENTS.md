# Project memory

Plans, decisions and progress for this repository are kept outside it, in
the private repository robdevops/private, as project `dalibot`.

At the start of every task run `~/.project-memory/bin/mem load dalibot`,
then follow the rules in `~/.project-memory/AGENTS.md`: continue from the
task's next step, checkpoint after each milestone, and do not finish until
`mem save` prints `mem: SAVED`. If `~/.project-memory` is missing, say in one
line that project memory is not set up in this Codex environment, then carry
on without it.

Never write memory files into this repository.
