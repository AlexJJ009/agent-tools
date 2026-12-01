# Isolation Policy

## Decision Matrix

| Situation | Mode | Reason |
|---|---|---|
| One task, clean checkout, no protected running process | branch | No second working directory is needed |
| Dirty checkout and a different task must start | worktree | Preserve the current index and files |
| Two agents or developers use different branches concurrently | worktree | Each task needs its own working directory |
| Long test, service, build, or training run must keep its checkout | worktree | `git switch` would change files under the process |
| Local PR review or urgent hotfix during active work | worktree | Keep both candidates available |
| Different trusted users share one Unix account and Git repository | worktree | Directory isolation helps, but is not a security boundary |
| Untrusted users or different Unix ownership domains | unsupported guidance | v1 does not create clones; worktrees share Git metadata, refs, config, and hooks |

## Mental Model

A branch is a movable ref. It does not create another filesystem workspace.
A linked worktree adds a working directory with its own `HEAD` and index while
sharing the repository's object database and most refs/configuration.

Use worktrees when changing the current checkout would destroy or disturb useful
state. Do not use them as a ritual for every feature branch.

## Default Layout

Path precedence is:

1. explicit `--root`;
2. repository `.agent-wt.json` `worktree_root`;
3. user/machine config (`$XDG_CONFIG_HOME/agent-wt/config.json` on Unix or
   `%LOCALAPPDATA%/agent-wt/config.json` on Win11);
4. `AGENT_WT_ROOT` environment policy;
5. the external sibling default below.

The default layout is:

```text
<repo-parent>/_worktrees/<repo>/<branch-slug>
<repo-parent>/_artifacts/<repo>/<branch-slug>
<repo-parent>/_cache/<tool>
```

This layout stays outside the repository, normally remains on the same mounted
filesystem, and groups managed workspaces without making recursive project tools
scan sibling worktrees.

Use a data-volume override on servers whose repository lives on a constrained
root filesystem. Reject low-space creation instead of silently falling back to
`/tmp`.

`create` records the artifact root in the worktree's own `config.worktree`
(key `agent-wt.artifactRoot`, written with `git config --file`, so the
repository-wide `extensions.worktreeConfig` switch is left alone). `agent-wt
artifact-dir` reads it back from any subdirectory; for worktrees created
earlier it falls back to the registry row and then to the layout above. It
never returns a path inside `_worktrees/`.

## Lifecycle and Cleanup

`agent-wt remove <branch|path|slug>` deletes the worktree, its local branch,
its artifact root, and its registry row together. Before touching anything it
checks every guard and reports all failures at once:

| Guard | Blocks when |
|---|---|
| `process_cwd` | another process's working directory is inside the worktree (Linux `/proc`) |
| `caller_cwd` | the `agent-wt` process itself runs inside the worktree |
| `dirty_worktree` | `git status --porcelain` is not empty |
| `unmerged_commits` | the worktree `HEAD` is not an ancestor of `--base` |
| `unarchived_artifacts` | the artifact root holds `backlog-*.md`, `ADR*.md`, or `*.patch` (skipped with `--keep-artifacts`) |

`--force` overrides these guards. It never allows removing the primary
checkout, or deleting an artifact root that is a file, is named `main`,
`master`, the `--base` branch or `_*`, is shared with another live worktree,
or is not shaped `_artifacts/<repo>/<slug>` with no `..` and no symlinked
`_artifacts`, `<repo>` or `<slug>` component. A symlinked `_artifacts` layout
is rejected; put `_worktrees` on the data volume instead.

A bare target such as `codex-b` matches a branch, worktree root, or slug
exactly; only an explicit path (absolute, `./`, `~`, or containing a
separator) may select the worktree that contains it.

`agent-wt prune` reports by default; `--apply` deletes. It drops registry rows
of this repository whose worktree is gone, and deletes artifact directories
that belong to such a row or to a local branch merged into `--base` and not
checked out. A worktree deleted with `rm -rf` counts as gone even while Git
still lists it as prunable. It silently skips active worktrees' roots,
`main`/`master`, the `--base` branch, and `_`-prefixed directories; it keeps
and lists unregistered ad-hoc directories (`untracked_artifacts`) and
directories holding durable records (`blocked_artifacts`, unless `--force`).
A failed deletion is reported in `failed_artifacts`, keeps its registry row,
and makes the command exit 1.

`agent-wt doctor` fails when an `_artifacts` directory sits inside a
`_worktrees` root and warns about stale registry rows.

## Safety Boundary

The CLI does not provide:

- Unix permission or secret isolation;
- container or process isolation;
- automatic cleanup without an explicit `remove` or `prune --apply`;
- protection from shared Git ref/config mutations;
- proof that two dependency trees are byte-identical.

For untrusted users, stop with unsupported guidance; a human may provision
separately owned clones outside this v1 tool. Use containers for runtime
isolation and lockfile-aware package managers for dependency reproducibility.
