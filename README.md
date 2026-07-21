# jj-stacked

A tool for managing stacked pull requests when using [Jujutsu (jj)](https://github.com/martinvonz/jj) with GitHub.

## Problem

When working with stacked branches in Jujutsu, each PR should target the previous branch in the stack rather than `main`. Manually updating PR base branches is tedious and error-prone, especially as the stack evolves.

## Solution

`jj_stacked_prs.py` offers to create missing regular or draft PRs and
automatically updates GitHub PR target branches based on your local jj bookmark
relationships. For a stack of bookmarks A → B → C, it ensures:

- local bookmarks whose branches already exist on GitHub can get a regular or
  draft PR
- B's PR targets A (if A has a PR) or `main` (if not)
- C's PR targets B (if B has a PR) or the nearest ancestor with a PR

## Installation

1. Clone this repository
2. Ensure dependencies are available:
   - [Jujutsu](https://github.com/martinvonz/jj) (v0.37.0+)
   - [GitHub CLI](https://cli.github.com/) (authenticated)
   - Python 3.9+

Alternatively, with [Nix](https://nixos.org/), the flake provides Python,
Jujutsu, and the GitHub CLI at runtime:

```bash
nix run . -- --dry-run
```

Arguments after `--` are forwarded to `jj-stacked-prs`. The GitHub CLI must
still be authenticated (for example, with `gh auth login`), and the command
must be run in a jj repository with a GitHub remote.

## Usage

Run from any jj repository with a GitHub remote:

```bash
# Preview PR creation and base-branch updates
./jj_stacked_prs.py --dry-run

# Interactively create regular or draft PRs, then update target branches
./jj_stacked_prs.py

# Verbose output
./jj_stacked_prs.py --verbose

# Run through Nix (arguments after -- are passed to the tool)
nix run . -- --verbose --dry-run
```

Both normal and dry-run operation are interactive. For each eligible bookmark,
the command shows its branch, proposed title, and computed base, then accepts
`y`/`yes` for a regular, ready-for-review PR, `d`/`draft` for a draft PR, or
`n`/`no` to skip it (case-insensitively). Invalid answers are prompted again.
End-of-file stops any remaining creation prompts cleanly; existing PRs are
still checked for base-branch updates.

`--dry-run` asks the same questions but never invokes a mutating `gh` command.
Accepted regular and draft PRs are simulated identically as the command walks
the stack, so later proposed PRs and updates show the bases they would have if
all accepted changes were applied.

## Example

```
Bookmarks:     main ← feature-a ← feature-b ← feature-c
PRs exist for:        feature-a   feature-b   feature-c

Result:
  feature-a PR → targets main
  feature-b PR → targets feature-a
  feature-c PR → targets feature-b
```

If you later close the PR for `feature-a`:

```
Result:
  feature-b PR → targets main
  feature-c PR → targets feature-b
```

On the next run, `feature-a` is eligible for a new PR because its previous PR
was closed without merging. If a regular or draft PR is created, it becomes the
base for `feature-b` again before existing PRs are retargeted.

## PR Creation Eligibility

A bookmark is offered for PR creation when all of the following are true:

- it is a local jj bookmark and a branch with the same name exists in the
  current GitHub repository
- it is not the repository's default branch
- its tip is not behind the local default-branch bookmark
- it has no open or merged PR

A branch with only closed PRs is eligible for a new PR. Remote-only GitHub
branches and local-only bookmarks are ignored, and the tool never pushes a
bookmark. Prompts are ordered ancestor-first, with alphabetical ordering used
for unrelated bookmarks.

"Behind" means that the bookmark tip is a strict ancestor of the local bookmark
whose name matches GitHub's default branch. Bookmarks at the same commit as the
default branch, ahead of it, or diverged from it remain eligible. If the GitHub
default branch has no matching local bookmark, behind-default filtering is
disabled for that run.

Open PRs for behind-default bookmarks are left untouched and cannot be used as
stacked bases. Ancestry traversal still passes through their commits, so an
eligible descendant falls back to the nearest non-ignored PR bookmark or the
default branch.

The PR title is the first line of the bookmark tip commit's description. The
remaining lines become the body after surrounding blank lines are removed;
internal formatting is preserved. A bookmark with a blank first line is skipped
with a warning.

Each accepted PR is created non-interactively through `gh` with an explicit
head, base, title, and body. The `y` choice creates a regular PR, while `d` adds
`--draft` to create a draft PR. Both types use the nearest ancestor with an open
PR or a PR successfully created earlier in the run as their base, falling back
to the repository default branch. A failed creation is reported and processing
continues, but that branch is not used as a base for descendants.

## How It Works

1. Queries jj for local bookmarks, tip commit descriptions, and commit ancestry
2. Fetches all GitHub branches, the default branch, and PRs in every state
3. Excludes bookmarks strictly behind the local default branch
4. Offers eligible bookmarks for PR creation in ancestor-first order
5. For each accepted PR and existing open PR, traverses ancestors with BFS
   to find the nearest bookmark with an open PR
6. Updates existing open PRs whose current base differs from the computed target

## License

MIT
