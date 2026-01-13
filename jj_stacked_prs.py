#!/usr/bin/env python3
"""Update GitHub PR target branches based on jj bookmark relationships.

When bookmarks are stacked (A → B → C), PRs should target the previous
bookmark's branch if it has a PR, otherwise target the default branch (main).
"""

import argparse
import json
import subprocess
import sys
from collections import deque


def run_command(cmd: list[str]) -> str:
    """Run command and return stdout, raising on failure."""
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{result.stderr}")
    return result.stdout


def get_bookmarks() -> dict[str, str]:
    """Return {bookmark_name: commit_id} for all local bookmarks."""
    output = run_command(
        [
            "jj",
            "bookmark",
            "list",
            "-T",
            'if(self.normal_target(), self.name() ++ "\\t" ++ self.normal_target().commit_id() ++ "\\n")',
            "--no-pager",
        ]
    )

    bookmarks = {}
    for line in output.strip().split("\n"):
        if not line or "\t" not in line:
            continue
        name, commit_id = line.split("\t", 1)
        bookmarks[name] = commit_id

    return bookmarks


def get_commit_parents() -> dict[str, list[str]]:
    """Return {commit_id: [parent_commit_ids]} for commits in bookmark ancestry."""
    output = run_command(
        [
            "jj",
            "log",
            "-r",
            "::bookmarks()",
            "-T",
            'commit_id ++ "\\t" ++ parents.map(|p| p.commit_id()).join(",") ++ "\\n"',
            "--no-graph",
            "--no-pager",
        ]
    )

    commit_parents = {}
    for line in output.strip().split("\n"):
        if not line or "\t" not in line:
            continue
        commit_id, parents_str = line.split("\t", 1)
        parents = [p for p in parents_str.split(",") if p]
        commit_parents[commit_id] = parents

    return commit_parents


def get_open_prs() -> dict[str, dict]:
    """Return {head_branch: {number, baseRefName}} for open PRs."""
    output = run_command(
        [
            "gh",
            "pr",
            "list",
            "--state",
            "open",
            "--json",
            "headRefName,baseRefName,number",
        ]
    )

    prs = json.loads(output)
    return {pr["headRefName"]: pr for pr in prs}


def get_default_branch() -> str:
    """Get the default branch name from GitHub."""
    output = run_command(["gh", "repo", "view", "--json", "defaultBranchRef"])
    data = json.loads(output)
    return data.get("defaultBranchRef", {}).get("name", "main")


def find_target_branch(
    bookmark: str,
    bookmark_to_commit: dict[str, str],
    commit_to_bookmarks: dict[str, list[str]],
    commit_parents: dict[str, list[str]],
    bookmarks_with_prs: set[str],
    default_branch: str,
) -> str:
    """Find the target branch for a bookmark's PR using BFS ancestor traversal.

    Returns the nearest ancestor bookmark that has a PR, or the default branch.
    """
    commit_id = bookmark_to_commit.get(bookmark)
    if not commit_id:
        return default_branch

    # BFS through parent commits
    visited = set()
    queue = deque()

    # Start with parents of the bookmark's commit
    for parent in commit_parents.get(commit_id, []):
        queue.append(parent)

    while queue:
        current_commit = queue.popleft()

        if current_commit in visited:
            continue
        visited.add(current_commit)

        # Check if any bookmark on this commit has a PR
        for bm in commit_to_bookmarks.get(current_commit, []):
            if bm in bookmarks_with_prs and bm != bookmark:
                return bm

        # Add parents to queue
        for parent in commit_parents.get(current_commit, []):
            if parent not in visited:
                queue.append(parent)

    return default_branch


def main():
    parser = argparse.ArgumentParser(
        description="Update GitHub PR target branches based on jj bookmark relationships."
    )
    parser.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Show what would be updated without making changes",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Show detailed output"
    )
    args = parser.parse_args()

    # Check tools are available
    for tool in ["jj", "gh"]:
        try:
            run_command([tool, "--version"])
        except (RuntimeError, FileNotFoundError):
            print(f"Error: '{tool}' command not found", file=sys.stderr)
            sys.exit(1)

    # Gather data from jj
    if args.verbose:
        print("Fetching bookmarks from jj...")
    bookmark_to_commit = get_bookmarks()

    if not bookmark_to_commit:
        print("No bookmarks found.")
        return

    if args.verbose:
        print(f"Found {len(bookmark_to_commit)} bookmarks")

    # Build reverse mapping: commit -> bookmarks
    commit_to_bookmarks: dict[str, list[str]] = {}
    for bm, commit in bookmark_to_commit.items():
        commit_to_bookmarks.setdefault(commit, []).append(bm)

    # Get commit ancestry graph
    if args.verbose:
        print("Building commit ancestry graph...")
    commit_parents = get_commit_parents()

    # Gather data from GitHub
    if args.verbose:
        print("Fetching open PRs from GitHub...")
    try:
        open_prs = get_open_prs()
    except RuntimeError as e:
        print(f"Error fetching PRs: {e}", file=sys.stderr)
        sys.exit(1)

    if not open_prs:
        print("No open PRs found.")
        return

    if args.verbose:
        print(f"Found {len(open_prs)} open PRs")

    # Get default branch
    try:
        default_branch = get_default_branch()
    except RuntimeError:
        default_branch = "main"

    if args.verbose:
        print(f"Default branch: {default_branch}")

    # Find bookmarks that have PRs
    bookmarks_with_prs = set(open_prs.keys()) & set(bookmark_to_commit.keys())

    if not bookmarks_with_prs:
        print("No bookmarks have associated PRs.")
        return

    # Compute and apply updates
    updates = []
    for bookmark in bookmarks_with_prs:
        pr = open_prs[bookmark]
        current_base = pr["baseRefName"]

        target = find_target_branch(
            bookmark,
            bookmark_to_commit,
            commit_to_bookmarks,
            commit_parents,
            bookmarks_with_prs,
            default_branch,
        )

        if target != current_base:
            updates.append(
                {
                    "bookmark": bookmark,
                    "pr_number": pr["number"],
                    "current_base": current_base,
                    "new_base": target,
                }
            )

    if not updates:
        print("All PRs already have correct target branches.")
        return

    # Apply updates
    for update in updates:
        msg = f"PR #{update['pr_number']} ({update['bookmark']}): {update['current_base']} → {update['new_base']}"

        if args.dry_run:
            print(f"Would update: {msg}")
        else:
            print(f"Updating: {msg}")
            try:
                run_command(
                    [
                        "gh",
                        "pr",
                        "edit",
                        str(update["pr_number"]),
                        "--base",
                        update["new_base"],
                    ]
                )
            except RuntimeError as e:
                print(f"  Error: {e}", file=sys.stderr)

    if args.dry_run:
        print(f"\nDry run complete. {len(updates)} PR(s) would be updated.")
    else:
        print(f"\nDone. Updated {len(updates)} PR(s).")


if __name__ == "__main__":
    main()
