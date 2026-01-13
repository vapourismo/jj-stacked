# CLAUDE.md

## Project Overview

jj-stacked is a tool for managing stacked pull requests when using Jujutsu (jj) with GitHub.

## Main Script

`jj_stacked_prs.py` - Updates GitHub PR target branches based on jj bookmark relationships.

### Usage

```bash
# Preview changes without applying them
./jj_stacked_prs.py --dry-run

# Update PR target branches
./jj_stacked_prs.py

# Verbose output
./jj_stacked_prs.py -v --dry-run
```

### How It Works

1. Fetches local jj bookmarks and their commit IDs
2. Builds the commit ancestry graph using `jj log`
3. Fetches open PRs from GitHub using `gh pr list`
4. For each bookmark with a PR, traverses ancestors (BFS) to find the nearest bookmark that also has a PR
5. Updates PRs whose current base differs from the computed target

### Example

Given bookmarks A → B → C (B is child of A, C is child of B):
- PRs exist for B and C (not A): B targets `main`, C targets B
- If PR created for A: B's target updates to A

## Dependencies

- `jj` (Jujutsu) - version 0.37.0 or later
- `gh` (GitHub CLI) - authenticated with repo access
- Python 3.9+

## Key Commands Reference

```bash
# Get bookmarks with commit IDs
jj bookmark list -T 'if(self.normal_target(), self.name() ++ "\t" ++ self.normal_target().commit_id() ++ "\n")' --no-pager

# Get commit ancestry graph
jj log -r '::bookmarks()' -T 'commit_id ++ "\t" ++ parents.map(|p| p.commit_id()).join(",") ++ "\n"' --no-graph --no-pager

# List open PRs
gh pr list --state open --json headRefName,baseRefName,number

# Update PR base branch
gh pr edit <number> --base <branch>
```
