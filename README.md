# jj-stacked

A tool for managing stacked pull requests when using [Jujutsu (jj)](https://github.com/martinvonz/jj) with GitHub.

## Problem

When working with stacked branches in Jujutsu, each PR should target the previous branch in the stack rather than `main`. Manually updating PR base branches is tedious and error-prone, especially as the stack evolves.

## Solution

`jj_stacked_prs.py` automatically updates GitHub PR target branches based on your local jj bookmark relationships. For a stack of bookmarks A → B → C, it ensures:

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
# Preview what would be updated
./jj_stacked_prs.py --dry-run

# Update PR target branches
./jj_stacked_prs.py

# Verbose output
./jj_stacked_prs.py --verbose

# Run through Nix (arguments after -- are passed to the tool)
nix run . -- --verbose --dry-run
```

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

## How It Works

1. Queries jj for local bookmarks and their commit ancestry
2. Fetches open PRs from GitHub
3. For each bookmark with a PR, traverses ancestors to find the nearest bookmark that also has a PR
4. Updates PRs whose current base differs from the computed target

## License

MIT
