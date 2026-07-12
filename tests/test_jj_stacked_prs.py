import contextlib
import io
import unittest
from unittest.mock import call, patch

import jj_stacked_prs as stacked


def bookmarks(**items):
    return {
        name: stacked.Bookmark(commit_id, description)
        for name, (commit_id, description) in items.items()
    }


class DescriptionTests(unittest.TestCase):
    def test_get_bookmarks_parses_multiline_unicode_and_blank_descriptions(self):
        output = 'feature\tc1\t"Título ✨\\n\\nBody π\\n"\nblank\tc2\t""\n'
        with patch.object(stacked, "run_command", return_value=output) as run:
            result = stacked.get_bookmarks()

        self.assertEqual(
            result["feature"], stacked.Bookmark("c1", "Título ✨\n\nBody π\n")
        )
        self.assertEqual(result["blank"], stacked.Bookmark("c2", ""))
        self.assertIn("escape_json()", run.call_args.args[0][4])

    def test_description_uses_first_line_and_trims_only_surrounding_blank_lines(self):
        title, body = stacked.split_pr_description(
            "Unicode ✨\n\n  \nFirst\n\n  indented  \n\n"
        )
        self.assertEqual(title, "Unicode ✨")
        self.assertEqual(body, "First\n\n  indented  ")

    def test_blank_descriptions_have_no_title_or_body(self):
        self.assertEqual(stacked.split_pr_description(""), ("", ""))
        self.assertEqual(stacked.split_pr_description("\nbody"), ("", "body"))


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.bookmarks = bookmarks(
            main=("c0", "Main"),
            local=("c1", "Local"),
            open=("c2", "Open"),
            merged=("c3", "Merged"),
            closed=("c4", "Closed"),
            fresh=("c5", "Fresh"),
        )

    def test_candidates_intersect_local_and_github_and_exclude_default(self):
        github = {"main", "open", "merged", "closed", "fresh", "remote"}
        prs = [
            {"headRefName": "open", "state": "OPEN"},
            {"headRefName": "merged", "state": "MERGED"},
            {"headRefName": "closed", "state": "CLOSED"},
        ]
        self.assertEqual(
            stacked.find_draft_candidates(self.bookmarks, github, prs, "main"),
            {"closed", "fresh"},
        )

    def test_any_open_or_merged_pr_suppresses_branch_but_closed_only_does_not(self):
        github = {"closed-then-open", "closed-only"}
        bms = bookmarks(
            **{
                "closed-then-open": ("c1", "One"),
                "closed-only": ("c2", "Two"),
            }
        )
        prs = [
            {"headRefName": "closed-then-open", "state": "CLOSED"},
            {"headRefName": "closed-then-open", "state": "OPEN"},
            {"headRefName": "closed-only", "state": "CLOSED"},
        ]
        self.assertEqual(
            stacked.find_draft_candidates(bms, github, prs, "main"),
            {"closed-only"},
        )


class OrderingAndPromptTests(unittest.TestCase):
    def test_orders_ancestors_first_and_uses_alphabetical_ready_order(self):
        commits = {"z-parent": "c1", "a-child": "c2", "b-other": "d1"}
        reverse = {"c1": ["z-parent"], "c2": ["a-child"], "d1": ["b-other"]}
        parents = {"c1": ["root"], "c2": ["c1"], "d1": ["root"], "root": []}
        self.assertEqual(
            stacked.order_bookmarks_ancestor_first(
                set(commits), commits, reverse, parents
            ),
            ["b-other", "z-parent", "a-child"],
        )

    def test_prompt_retries_invalid_input_and_is_case_insensitive(self):
        answers = iter(["maybe", " YeS "])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = stacked.prompt_for_draft(
                "feature", "Title", "main", lambda _: next(answers)
            )
        self.assertTrue(result)
        self.assertIn("Please answer 'y' or 'n'.", output.getvalue())

    def test_prompt_returns_none_on_eof(self):
        def eof(_):
            raise EOFError

        self.assertIsNone(stacked.prompt_for_draft("feature", "Title", "main", eof))


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.bookmarks = bookmarks(
            parent=("c1", "Parent title\n\nParent body"),
            child=("c2", "Child title\n\nChild body"),
        )
        self.commits = {name: bm.commit_id for name, bm in self.bookmarks.items()}
        self.reverse = {"c1": ["parent"], "c2": ["child"]}
        self.parents = {"c1": ["root"], "c2": ["c1"], "root": []}

    @patch("builtins.input", side_effect=["y", "y"])
    @patch.object(stacked, "create_draft_pr")
    def test_accepted_drafts_use_dynamic_stacked_bases_and_exact_arguments(
        self, create, _input
    ):
        successful, count = stacked.create_missing_drafts(
            {"child", "parent"},
            self.bookmarks,
            self.commits,
            self.reverse,
            self.parents,
            set(),
            "main",
            False,
        )
        self.assertEqual(successful, {"parent", "child"})
        self.assertEqual(count, 2)
        self.assertEqual(
            create.call_args_list,
            [
                call("parent", "main", "Parent title", "Parent body"),
                call("child", "parent", "Child title", "Child body"),
            ],
        )

    @patch("builtins.input", side_effect=["n", "y"])
    @patch.object(stacked, "create_draft_pr")
    def test_declined_parent_is_not_a_descendant_base(self, create, _input):
        successful, count = stacked.create_missing_drafts(
            {"parent", "child"},
            self.bookmarks,
            self.commits,
            self.reverse,
            self.parents,
            set(),
            "main",
            False,
        )
        self.assertEqual(successful, {"child"})
        self.assertEqual(count, 1)
        create.assert_called_once_with("child", "main", "Child title", "Child body")

    @patch("builtins.input", side_effect=["y", "y"])
    @patch.object(
        stacked,
        "create_draft_pr",
        side_effect=[RuntimeError("creation failed"), None],
    )
    def test_failed_creation_continues_and_does_not_become_base(self, create, _input):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            successful, count = stacked.create_missing_drafts(
                {"parent", "child"},
                self.bookmarks,
                self.commits,
                self.reverse,
                self.parents,
                set(),
                "main",
                False,
            )
        self.assertEqual(successful, {"child"})
        self.assertEqual(count, 1)
        self.assertEqual(
            create.call_args_list[1], call("child", "main", "Child title", "Child body")
        )
        self.assertIn("creation failed", stderr.getvalue())

    @patch("builtins.input", side_effect=["yes", "YES"])
    @patch.object(stacked, "create_draft_pr")
    def test_dry_run_simulates_bases_without_mutating(self, create, _input):
        successful, count = stacked.create_missing_drafts(
            {"parent", "child"},
            self.bookmarks,
            self.commits,
            self.reverse,
            self.parents,
            set(),
            "main",
            True,
        )
        self.assertEqual(successful, {"parent", "child"})
        self.assertEqual(count, 2)
        create.assert_not_called()

    @patch("builtins.input", side_effect=EOFError)
    @patch.object(stacked, "create_draft_pr")
    def test_eof_stops_all_remaining_prompts(self, create, user_input):
        successful, count = stacked.create_missing_drafts(
            {"parent", "child"},
            self.bookmarks,
            self.commits,
            self.reverse,
            self.parents,
            set(),
            "main",
            False,
        )
        self.assertEqual((successful, count), (set(), 0))
        self.assertEqual(user_input.call_count, 1)
        create.assert_not_called()

    @patch("builtins.input")
    def test_blank_title_is_warned_and_not_prompted(self, user_input):
        bms = bookmarks(blank=("c1", "\nBody"))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = stacked.create_missing_drafts(
                {"blank"},
                bms,
                {"blank": "c1"},
                {"c1": ["blank"]},
                {"c1": []},
                set(),
                "main",
                False,
            )
        self.assertEqual(result, (set(), 0))
        user_input.assert_not_called()
        self.assertIn("blank title", stderr.getvalue())

    @patch.object(stacked, "run_command")
    def test_create_command_contains_all_noninteractive_arguments(self, run):
        stacked.create_draft_pr("branch", "base", "Title", "Body\ntext")
        run.assert_called_once_with(
            [
                "gh",
                "pr",
                "create",
                "--draft",
                "--head",
                "branch",
                "--base",
                "base",
                "--title",
                "Title",
                "--body",
                "Body\ntext",
            ]
        )


class WorkflowTests(unittest.TestCase):
    @staticmethod
    def command_fixture(prs, branches=("main", "parent", "child")):
        calls = []

        def run(cmd):
            calls.append(cmd)
            if cmd in (["jj", "--version"], ["gh", "--version"]):
                return "version\n"
            if cmd[:3] == ["jj", "bookmark", "list"]:
                return (
                    'main\tc0\t"Main"\n'
                    'parent\tc1\t"Parent title\\n\\nParent body\\n"\n'
                    'child\tc2\t"Child title\\n"\n'
                )
            if cmd[:2] == ["jj", "log"]:
                return "c2\tc1\nc1\tc0\nc0\t\n"
            if cmd[:3] == ["gh", "api", "--paginate"]:
                return "\n".join(branches) + "\n"
            if cmd[:3] == ["gh", "pr", "list"]:
                return stacked.json.dumps(prs)
            if cmd[:3] == ["gh", "repo", "view"]:
                return '{"defaultBranchRef":{"name":"main"}}'
            if cmd[:3] in (["gh", "pr", "create"], ["gh", "pr", "edit"]):
                return ""
            raise AssertionError(f"Unexpected command: {cmd}")

        return calls, run

    @patch("builtins.input", return_value="y")
    def test_creates_draft_when_no_open_prs_exist(self, _input):
        calls, run = self.command_fixture([], branches=("main", "parent"))
        with patch.object(stacked, "run_command", side_effect=run):
            stacked.main([])
        creates = [cmd for cmd in calls if cmd[:3] == ["gh", "pr", "create"]]
        self.assertEqual(len(creates), 1)
        self.assertEqual(creates[0][5:9], ["parent", "--base", "main", "--title"])

    @patch("builtins.input", return_value="yes")
    def test_parent_draft_is_created_before_existing_child_is_retargeted(self, _input):
        prs = [
            {
                "headRefName": "child",
                "baseRefName": "main",
                "number": 7,
                "state": "OPEN",
                "isDraft": False,
            }
        ]
        calls, run = self.command_fixture(prs)
        with patch.object(stacked, "run_command", side_effect=run):
            stacked.main([])
        create_index = next(
            i for i, cmd in enumerate(calls) if cmd[:3] == ["gh", "pr", "create"]
        )
        edit_index = next(
            i for i, cmd in enumerate(calls) if cmd[:3] == ["gh", "pr", "edit"]
        )
        self.assertLess(create_index, edit_index)
        self.assertEqual(
            calls[edit_index], ["gh", "pr", "edit", "7", "--base", "parent"]
        )

    @patch("builtins.input", return_value="y")
    def test_full_dry_run_invokes_no_create_or_edit_commands(self, _input):
        prs = [
            {
                "headRefName": "child",
                "baseRefName": "main",
                "number": 7,
                "state": "OPEN",
                "isDraft": False,
            }
        ]
        calls, run = self.command_fixture(prs)
        output = io.StringIO()
        with patch.object(stacked, "run_command", side_effect=run):
            with contextlib.redirect_stdout(output):
                stacked.main(["--dry-run"])
        self.assertFalse(any(cmd[:3] == ["gh", "pr", "create"] for cmd in calls))
        self.assertFalse(any(cmd[:3] == ["gh", "pr", "edit"] for cmd in calls))
        self.assertIn("1 draft PR(s) would be created", output.getvalue())
        self.assertIn("1 PR(s) would be updated", output.getvalue())


if __name__ == "__main__":
    unittest.main()
