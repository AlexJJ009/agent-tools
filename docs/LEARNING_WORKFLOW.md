# Learning and writing skills

Six skills carry the learning and writing methods: `task-routing`,
`academic-writing`, `teaching-reconstruction`, `teaching-dag-builder`,
`retrieval-practice` and `learning-artifact-compiler`. They are
plain skills: instructions and reference files with no CLI, hooks, background
service or stored state. Each session works from the user's request and the
conversation; when a session resumes, the user restates the context
([ADR 0012](decisions/0012-retire-workflow-runtime.md)).

## Ownership

Agent Core provides stable user and collaboration context. The Main Agent selects
the current activity from the latest request, exclusions and source scope
(`task-routing`); learning uses the teaching orchestrator and its domain
methods, while ordinary code investigation stays delivery. Code learning covers
problem solving, task decomposition, module decoupling, architecture and
ownership, control flow and engineering trade-offs. Paper learning retains
motivation, problem, contribution, assumptions and experimental evidence. Both use
one shared writing contract and one practice owner. See
[the ownership decision](decisions/0009-learning-domain-ownership.md).

`learning-artifact-compiler` writes or revises a requested standalone learning
document. It can work from inspected sources without a previous teaching session
or completed exercises. It writes the finished note to the destination the user
named. Full initial drafts and substantial feedback-driven revisions are supported;
small interactive units are an option, not a requirement. Retention and practice
normally focus on up to three abilities per learning session, without limiting the
document's coverage. Material review, reading progress, actual attempts and
selected retention remain separate.

Practice follow-through is an Agent instruction, not a background service. Nothing
schedules review, delivers notifications, captures answers or synchronizes
calendar events; existing queues remain with their owning project.

Paper library work (Zotero, formal close reading, ZotLit notes) belongs to the
ReadPapers tooling repository; Agent Tools carries no ReadPapers contract,
template or validator ([ADR 0013](decisions/0013-retire-evidence-anchor-and-readpapers-v1.md)).

## Writing contract

W1-W9 are maintained at `shared/writing/reader-facing-contract.md`.
`academic-writing` supports direct
draft, revision and argument review without teaching state.

## Installation

`scripts/install.sh` symlinks `~/.local/lib/agent-tools` directly to the
repository checkout so all 20 shipped skills (including these six learning and
writing skills) are exposed at `~/.local/lib/agent-tools/skills/<name>`, and
`scripts/install_skills.py` links them into `~/.agents/skills/<name>` (and
`~/.claude/skills/<name>` when `~/.claude` exists or `--claude-code` is used;
`--no-learning-skills` skips skill linking).

The linker repoints discovery links owned by Agent Tools, removes owned links to
retired skills, replaces byte-identical plain skill directories with symlinks,
backs up locally modified plain directories to `~/.agent-tools-backups/`, and
preserves foreign symlinks.
