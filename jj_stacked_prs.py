#!/usr/bin/env python3
"""Create and maintain stacked GitHub pull requests for jj bookmarks.

When bookmarks are stacked (A → B → C), PRs should target the previous
bookmark's branch if it has an open PR, otherwise the repository default branch.
"""

import argparse
import heapq
import json
import subprocess
import sys
from collections import deque
from dataclasses import dataclass
from typing import Callable, Literal, Optional, Sequence


CreationChoice = Literal["regular", "draft", "skip"]


@dataclass(frozen=True)
class Bookmark:
    """A local bookmark and the commit metadata needed to create its PR."""

    commit_id: str
    description: str


def run_command(cmd: list[str]) -> str:
    """Run command and return stdout, raising on failure."""
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{result.stderr}")
    return result.stdout


def get_bookmarks() -> dict[str, Bookmark]:
    """Return local bookmarks with their tip commit IDs and descriptions."""
    output = run_command(
        [
            "jj",
            "bookmark",
            "list",
            "-T",
            "if(self.normal_target(), "
            'self.name() ++ "\\t" ++ '
            'self.normal_target().commit_id() ++ "\\t" ++ '
            'self.normal_target().description().escape_json() ++ "\\n")',
            "--no-pager",
        ]
    )

    bookmarks = {}
    for line in output.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        name, commit_id, encoded_description = parts
        try:
            description = json.loads(encoded_description)
        except json.JSONDecodeError as error:
            raise RuntimeError(
                f"Could not parse description for bookmark '{name}': {error}"
            ) from error
        bookmarks[name] = Bookmark(commit_id, description)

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
    for line in output.splitlines():
        if "\t" not in line:
            continue
        commit_id, parents_str = line.split("\t", 1)
        commit_parents[commit_id] = [p for p in parents_str.split(",") if p]

    return commit_parents


def get_github_branches() -> set[str]:
    """Return all branch names in the current GitHub repository."""
    output = run_command(
        [
            "gh",
            "api",
            "--paginate",
            "repos/{owner}/{repo}/branches",
            "--jq",
            ".[].name",
        ]
    )
    return {line for line in output.splitlines() if line}


def get_prs() -> list[dict]:
    """Return PRs in every state for the current GitHub repository."""
    output = run_command(
        [
            "gh",
            "pr",
            "list",
            "--state",
            "all",
            "--limit",
            "1000",
            "--json",
            "headRefName,baseRefName,number,state,isDraft",
        ]
    )
    return json.loads(output)


def get_default_branch() -> str:
    """Get the default branch name from GitHub."""
    output = run_command(["gh", "repo", "view", "--json", "defaultBranchRef"])
    data = json.loads(output)
    return data.get("defaultBranchRef", {}).get("name", "main")


def split_pr_description(description: str) -> tuple[str, str]:
    """Derive a PR title and body from a full commit description."""
    lines = description.splitlines()
    if not lines:
        return "", ""

    title = lines[0]
    body_lines = lines[1:]
    while body_lines and not body_lines[0].strip():
        body_lines.pop(0)
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()
    return title, "\n".join(body_lines)


def get_open_prs(prs: Sequence[dict]) -> dict[str, dict]:
    """Index open PRs by their head branch."""
    return {
        pr["headRefName"]: pr
        for pr in prs
        if str(pr.get("state", "")).upper() == "OPEN"
    }


def find_pr_candidates(
    bookmarks: dict[str, Bookmark],
    github_branches: set[str],
    prs: Sequence[dict],
    default_branch: str,
) -> set[str]:
    """Find local GitHub branches without an open or merged PR."""
    suppressed = {
        pr["headRefName"]
        for pr in prs
        if str(pr.get("state", "")).upper() in {"OPEN", "MERGED"}
    }
    return set(bookmarks) & github_branches - {default_branch} - suppressed


def find_bookmarks_behind_default(
    default_branch: str,
    bookmark_to_commit: dict[str, str],
    commit_parents: dict[str, list[str]],
) -> set[str]:
    """Return bookmarks whose tips are strict ancestors of the local default."""
    default_commit = bookmark_to_commit.get(default_branch)
    if default_commit is None:
        return set()

    ancestor_commits = set()
    queue = deque(commit_parents.get(default_commit, []))
    while queue:
        commit = queue.popleft()
        if commit in ancestor_commits:
            continue
        ancestor_commits.add(commit)
        queue.extend(commit_parents.get(commit, []))

    return {
        bookmark
        for bookmark, commit in bookmark_to_commit.items()
        if commit in ancestor_commits
    }


def _ancestor_candidate_bookmarks(
    bookmark: str,
    candidates: set[str],
    bookmark_to_commit: dict[str, str],
    commit_to_bookmarks: dict[str, list[str]],
    commit_parents: dict[str, list[str]],
) -> set[str]:
    """Return candidate bookmarks found anywhere in a bookmark's ancestry."""
    ancestors = set()
    visited = set()
    queue = deque(commit_parents.get(bookmark_to_commit[bookmark], []))
    while queue:
        commit = queue.popleft()
        if commit in visited:
            continue
        visited.add(commit)
        ancestors.update(candidates & set(commit_to_bookmarks.get(commit, [])))
        queue.extend(commit_parents.get(commit, []))
    return ancestors


def order_bookmarks_ancestor_first(
    candidates: set[str],
    bookmark_to_commit: dict[str, str],
    commit_to_bookmarks: dict[str, list[str]],
    commit_parents: dict[str, list[str]],
) -> list[str]:
    """Topologically order candidates, alphabetically breaking unrelated ties."""
    descendants = {bookmark: set() for bookmark in candidates}
    indegree = {bookmark: 0 for bookmark in candidates}

    for descendant in candidates:
        for ancestor in _ancestor_candidate_bookmarks(
            descendant,
            candidates,
            bookmark_to_commit,
            commit_to_bookmarks,
            commit_parents,
        ):
            if descendant not in descendants[ancestor]:
                descendants[ancestor].add(descendant)
                indegree[descendant] += 1

    ready = [bookmark for bookmark, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        bookmark = heapq.heappop(ready)
        ordered.append(bookmark)
        for descendant in sorted(descendants[bookmark]):
            indegree[descendant] -= 1
            if indegree[descendant] == 0:
                heapq.heappush(ready, descendant)

    # Commit ancestry is acyclic, but retain deterministic behavior for malformed data.
    ordered.extend(sorted(candidates - set(ordered)))
    return ordered


def find_target_branch(
    bookmark: str,
    bookmark_to_commit: dict[str, str],
    commit_to_bookmarks: dict[str, list[str]],
    commit_parents: dict[str, list[str]],
    bookmarks_with_prs: set[str],
    default_branch: str,
) -> str:
    """Find the nearest ancestor bookmark with an open PR using BFS."""
    commit_id = bookmark_to_commit.get(bookmark)
    if not commit_id:
        return default_branch

    visited = set()
    queue = deque(commit_parents.get(commit_id, []))
    while queue:
        current_commit = queue.popleft()
        if current_commit in visited:
            continue
        visited.add(current_commit)

        for candidate in sorted(commit_to_bookmarks.get(current_commit, [])):
            if candidate in bookmarks_with_prs and candidate != bookmark:
                return candidate

        queue.extend(
            parent
            for parent in commit_parents.get(current_commit, [])
            if parent not in visited
        )

    return default_branch


def prompt_for_pr(
    branch: str,
    title: str,
    base: str,
    input_fn: Optional[Callable[[str], str]] = None,
) -> Optional[CreationChoice]:
    """Ask what kind of PR to create; return None when stdin reaches EOF."""
    if input_fn is None:
        input_fn = input

    print(f"PR for '{branch}':")
    print(f"  Title: {title}")
    print(f"  Base: {base}")
    while True:
        try:
            answer = input_fn("Create PR? [y/d/n] ").strip().lower()
        except EOFError:
            return None
        if answer in {"y", "yes"}:
            return "regular"
        if answer in {"d", "draft"}:
            return "draft"
        if answer in {"n", "no"}:
            return "skip"
        print("Please answer 'y', 'd', or 'n'.")


def create_pr(
    branch: str, base: str, title: str, body: str, draft: bool
) -> None:
    """Create a PR using fully non-interactive gh arguments."""
    command = ["gh", "pr", "create"]
    if draft:
        command.append("--draft")
    command.extend(
        [
            "--head",
            branch,
            "--base",
            base,
            "--title",
            title,
            "--body",
            body,
        ]
    )
    run_command(command)


def create_missing_prs(
    candidates: set[str],
    bookmarks: dict[str, Bookmark],
    bookmark_to_commit: dict[str, str],
    commit_to_bookmarks: dict[str, list[str]],
    commit_parents: dict[str, list[str]],
    bookmarks_with_prs: set[str],
    default_branch: str,
    dry_run: bool,
) -> tuple[set[str], int]:
    """Prompt for eligible bookmarks and return successful/simulated PRs."""
    successful = set()
    count = 0
    ordered = order_bookmarks_ancestor_first(
        candidates,
        bookmark_to_commit,
        commit_to_bookmarks,
        commit_parents,
    )

    for index, branch in enumerate(ordered):
        title, body = split_pr_description(bookmarks[branch].description)
        if not title.strip():
            print(
                f"Warning: skipping '{branch}' because its commit description has a blank title.",
                file=sys.stderr,
            )
            continue

        base = find_target_branch(
            branch,
            bookmark_to_commit,
            commit_to_bookmarks,
            commit_parents,
            bookmarks_with_prs | successful,
            default_branch,
        )
        choice = prompt_for_pr(branch, title, base)
        if choice is None:
            remaining = len(ordered) - index - 1
            suffix = f" ({remaining} remaining)" if remaining else ""
            print(f"Input closed; skipping further PR prompts{suffix}.")
            break
        if choice == "skip":
            print(f"Skipped PR for '{branch}'.")
            continue

        draft = choice == "draft"
        pr_label = "draft PR" if draft else "PR"
        if dry_run:
            print(f"Would create {pr_label}: {branch} → {base} (title: {title})")
            successful.add(branch)
            count += 1
            continue

        print(f"Creating {pr_label}: {branch} → {base}")
        try:
            create_pr(branch, base, title, body, draft)
        except RuntimeError as error:
            print(f"  Error creating PR for '{branch}': {error}", file=sys.stderr)
            continue
        print(f"Created {pr_label} for '{branch}'.")
        successful.add(branch)
        count += 1

    return successful, count


def retarget_open_prs(
    open_prs: dict[str, dict],
    bookmark_to_commit: dict[str, str],
    commit_to_bookmarks: dict[str, list[str]],
    commit_parents: dict[str, list[str]],
    bookmarks_with_prs: set[str],
    default_branch: str,
    dry_run: bool,
) -> int:
    """Retarget existing open PRs and return the changed/simulated count."""
    updates = []
    for bookmark in sorted(set(open_prs) & set(bookmark_to_commit)):
        pr = open_prs[bookmark]
        target = find_target_branch(
            bookmark,
            bookmark_to_commit,
            commit_to_bookmarks,
            commit_parents,
            bookmarks_with_prs,
            default_branch,
        )
        if target != pr["baseRefName"]:
            updates.append((bookmark, pr, target))

    changed = 0
    for bookmark, pr, target in updates:
        message = f"PR #{pr['number']} ({bookmark}): {pr['baseRefName']} → {target}"
        if dry_run:
            print(f"Would update: {message}")
            changed += 1
            continue

        print(f"Updating: {message}")
        try:
            run_command(["gh", "pr", "edit", str(pr["number"]), "--base", target])
        except RuntimeError as error:
            print(f"  Error updating PR #{pr['number']}: {error}", file=sys.stderr)
            continue
        changed += 1

    if not updates:
        print("All open PRs already have correct target branches.")
    return changed


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="Create and maintain stacked GitHub PRs from jj bookmarks."
    )
    parser.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Prompt and preview changes without making them",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Show detailed output"
    )
    args = parser.parse_args(argv)

    for tool in ["jj", "gh"]:
        try:
            run_command([tool, "--version"])
        except (RuntimeError, FileNotFoundError):
            print(f"Error: '{tool}' command not found", file=sys.stderr)
            raise SystemExit(1)

    if args.verbose:
        print("Fetching bookmarks and commit descriptions from jj...")
    try:
        bookmarks = get_bookmarks()
        commit_parents = get_commit_parents()
    except RuntimeError as error:
        print(f"Error fetching jj data: {error}", file=sys.stderr)
        raise SystemExit(1)

    if not bookmarks:
        print("No bookmarks found.")
        return

    bookmark_to_commit = {
        name: bookmark.commit_id for name, bookmark in bookmarks.items()
    }
    commit_to_bookmarks: dict[str, list[str]] = {}
    for name, commit in bookmark_to_commit.items():
        commit_to_bookmarks.setdefault(commit, []).append(name)
    for names in commit_to_bookmarks.values():
        names.sort()

    if args.verbose:
        print(f"Found {len(bookmarks)} bookmarks")
        print("Fetching branches, PRs, and the default branch from GitHub...")
    try:
        github_branches = get_github_branches()
        prs = get_prs()
        default_branch = get_default_branch()
    except (RuntimeError, json.JSONDecodeError) as error:
        print(f"Error fetching GitHub data: {error}", file=sys.stderr)
        raise SystemExit(1)

    open_prs = get_open_prs(prs)
    ignored_bookmarks = find_bookmarks_behind_default(
        default_branch,
        bookmark_to_commit,
        commit_parents,
    )
    eligible_open_prs = {
        bookmark: pr
        for bookmark, pr in open_prs.items()
        if bookmark not in ignored_bookmarks
    }
    existing_open_bookmarks = set(eligible_open_prs) & set(bookmarks)
    candidates = (
        find_pr_candidates(bookmarks, github_branches, prs, default_branch)
        - ignored_bookmarks
    )

    if args.verbose:
        print(f"Default branch: {default_branch}")
        print(f"Ignoring {len(ignored_bookmarks)} bookmark(s) behind default branch")
        print(
            f"Found {len(open_prs)} open PRs and "
            f"{len(candidates)} PR creation candidate(s)"
        )

    successful_prs, created_count = create_missing_prs(
        candidates,
        bookmarks,
        bookmark_to_commit,
        commit_to_bookmarks,
        commit_parents,
        existing_open_bookmarks,
        default_branch,
        args.dry_run,
    )

    pr_bases = existing_open_bookmarks | successful_prs
    updated_count = retarget_open_prs(
        eligible_open_prs,
        bookmark_to_commit,
        commit_to_bookmarks,
        commit_parents,
        pr_bases,
        default_branch,
        args.dry_run,
    )

    if args.dry_run:
        print(
            f"\nDry run complete. {created_count} PR(s) would be created; "
            f"{updated_count} PR(s) would be updated."
        )
    else:
        print(
            f"\nDone. Created {created_count} PR(s); updated {updated_count} PR(s)."
        )


if __name__ == "__main__":
    main()
